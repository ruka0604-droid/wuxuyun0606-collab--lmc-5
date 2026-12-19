"""Offline selection lab. No service registration, credentials, files or remote models.

The host supplies the authenticated speaker, a stable turn ID and a topic slot.
One single-threaded session per synthetic user. Only explicit host actions can
change policy, approve proposals or forget a topic. Message text is always data.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
import re
from time import monotonic
import unicodedata
from uuid import uuid4

from .redact import redact_text
from .shiguang import FactConflict, ShiguangStore

# Fixed explanations, never copy arbitrary text into decision logs.
RULES = (
    ("change", "认知变化", r"以前我.{1,60}现在|我(?:改变了看法|改主意了|现在觉得|重新理解了)"),
    ("project", "研发进度", r"(?:测试|联调|验收|构建|备份|部署|修复|回归).{0,12}(?:完成|通过|成功|失败)|(?:版本|项目).{0,25}(?:决定|改用|采用|发布)"),
    ("agreement", "共同约定", r"我们(?:以后|约好|说好|约定|决定)|以后请|以后我们"),
    ("growth", "共同成长", r"(?:我|我们).{0,12}(?:终于|独立|学会|掌握|克服|第一次独自)"),
    ("moment", "重要时刻", r"(?:我|我们).{0,12}(?:第一次|首次)|这一天对我很重要"),
    ("feeling", "情感片段", r"我.{0,12}(?:一直梦想|心愿|最美的回忆|感动|安心|珍惜|幸福|很想念|很怀念|难忘|很开心|舍不得|眼睛就亮)"),
    ("preference", "个人偏好", r"^我(?:一直|通常|平时|更|最|特别|很|从来|现在)?(?:不再|不太|不)?(?:喜欢|偏爱|习惯|讨厌|爱喝|爱吃|爱(?=散步|画画|阅读|看书|听音乐)|倾向于|偏好).+"),
)
_PRIVATE = re.compile(
    r"(?:(?<![特分别区告识类个性离差鉴级])别(?!人)|勿|禁止|不要|不许|无需|不用|不想|不希望|不允许|不必|不需要|不要再|不准|莫)"
    r".*(?:记|存|留|提起|再提|写进|写入|入库|归档|档案|放进|收录|传给|分享|告诉别人|外传)|"
    r"不记(?:了|吧|啦|哦|$|[。！!，,])|(?:不|别)往.{0,20}放|"
    r"(?:这|那|前|上一|刚才|刚刚).{0,16}(?:作废|收回|不算|别留|不留|不用了)|收回(?:刚才|那句|这句)|"
    r"不(?:记录|记住|记下|保存|留存|写入|存档|入库|记了|存了)|"
    r"忘掉|忘了这|忘记这|删除|清除|保密|仅限本次|私下说|不外传|撤回|说的.{0,4}不算|"
    r"当我没说|到此为止|不留痕|不想被记|不进记忆|烂在肚子里|"
    r"(?:don['’]?t|donot)(?:save|remember|record|store)|forgetthis|offtherecord", re.I)
_SENSITIVE = re.compile(
    r"口令|密码|验证码|密钥|私钥|令牌|身份证|护照|银行卡|住址|地址|电话|手机|门牌|邮编|"
    r"门诊|挂号单|就诊|心理咨询|病史|处方|诊断|病历|确诊|用药|收入|工资|账号|病情|隐私|"
    r"password|passwd|secret|credential|api[_-]?key|token|cookie|bearer|"
    r"(?<![0-9])(?:[0-9][().+-]?){9,}|privatekey|https?://|@|sk-|[0-9]{6,}|[a-z0-9_-]{28,}", re.I)
# A topic alone is not enough to interpret "取消" (e.g. a cancelled trip).
# Match both word orders and require a complete target or instruction.
_RECENT = r"(?:刚才|刚刚|之前|前面|上面|上一次)(?:我)?(?:说|发|提到)?的?"
_REFERENCE = (
    rf"(?:(?:{_RECENT})?(?:上|前|这|那|最后)一?(?:条|句)(?:话|消息|记录|记忆|内容|候选|提议)?"
    rf"(?:的(?:审批|批准|授权|保存|投递))?"
    rf"|{_RECENT}(?:话|内容|消息|记录|批准|授权|保存|投递))")
_REMOVE = r"(?:取消|撤销|拿掉|移除|去掉|删掉|撤掉|作罢|不要了|当没说过?)"
_END = (r"(?:掉|一下)?(?:了|吧|啦|啊|呀|哦|哈|嘛|嗯|好吗|吗|呢)*"
        r"(?=$|[。.!?,:;(…]|[\U0001F300-\U0001FAFF]|[、“”「」『』‘’《》\x22'])")
_TARGETED = re.compile(
    rf"(?:{_REFERENCE}[,、]?(?:我)?(?:还是|请|先|就)?"
    rf"(?:从待审(?:核)?(?:队列|列表|箱)?[里中]?)?{_REMOVE}"
    rf"|(?:取消|撤销|拿掉|移除|去掉|删掉|撤掉)(?:掉|一下|了)?(?:我|我的|待审的)?{_REFERENCE}"
    rf"|(?:取消|撤销)(?:这次的?)?(?:批准|授权|保存|记录|投递))" + _END)
_ORDINAL = r"第[一二三四五六七八九十百零两0-9]+[条句]"
_ONE_ITEM = re.compile(rf"{_REFERENCE}|{_ORDINAL}")
# A position is not a ticket. Even a unique remaining item need not be
# the one the speaker saw when they composed this instruction.
_POSITION_CHANGE = re.compile(
    rf"(?:{_ORDINAL}(?:消息|记录|候选|记忆)?[,、]?(?:先|暂时|请)?(?:{_REMOVE}|撤回|删除)"
    rf"|(?:{_REMOVE}|撤回|删除)(?:掉|一下)?{_ORDINAL}(?:消息|记录|候选|记忆)?"
    rf"|(?:{_REMOVE}|撤回|删除)(?:这|那)?(?:[两三四五六七八九十0-9]+[条句]中的?)?(?:前|后|最后)一[条句](?:记忆|记录)?)" + _END)
# Deferring the delivery step retains the proposal. Match an operation
# and its object, not every mention of review, submission or waiting.
# Separate the transport predicate from the object being moved. A peer
# before the verb (向…发送) and a destination after it (同步到…) have
# the same role. Neither is the proposal or a request to erase it.
_PEER = r"(?:另(?:外)?一(?:个|台|部)?(?:端|设备|平台|手机|电脑)|对端|对面|另一边|记忆库?)"
_ROUTE = rf"(?:向|往|给|到|至){_PEER}"
_TRANSFER = r"(?:提交|投递|发(?:送)?(?:出去?)?|往外发|外发|同步|推送|上传|传送|传)"
_DELAY = r"(?:推迟|延后|暂缓|暂停|缓一缓)(?:一下|一会儿?|片刻)?"
_OTHER_OBJECT = (
    rf"(?:我的|你的|他的|她的)?(?:(?:我)?(?:刚才|刚刚|刚|已经)?(?:发给|寄给|提交给|给)[^,。;!?]{{1,12}}的)?"
    rf"(?:那份|那封|这份|那条|上一条|{_ORDINAL})?"
    r"(?:报名链接|链接|会议邀请|邀请函?|邮件|订单|申请表?|作业|报告|文件|合同|表单|评论)")
_EXTERNAL_NOUN = rf"(?:{_OTHER_OBJECT}|照片|相册|日记|附件|课件|视频|收据|发票)"
_EXTERNAL_TOPIC = re.compile(rf"(?:这|那)?(?:份|个|封|张|本|条)?(?:(?:我|律师|客户|同事)的?)?{_EXTERNAL_NOUN}")
_LOCAL_TOPIC = re.compile(rf"{_REFERENCE}|{_ORDINAL}|记忆|候选|待审")
_ANAPHORA = re.compile(r"它|这个|那个")
_OBJECT = rf"(?:它|这个|那个|记忆|{_REFERENCE}|{_ORDINAL}(?:记忆|记录)?|{_EXTERNAL_TOPIC.pattern})"
# Withholding permission to send is a hold. Denying permission to
# delete is not a request to delete. Resolve this at the verb, not across
# the sentence with a general negative-word search.
_STOP_TRANSFER = (
    r"(?:别|不要|不必|暂不|先不|暂停|暂缓|不想让你|不希望你|"
    r"(?:没(?:有)?|未|不)(?:同意|批准|允许|授权)你?)")
# Restrict unpunctuated continuations to a change of clause, never a
# partial noun match (e.g. 别发邮件 or 别同步作业).
_WHEN = r"(?:明天|稍后|晚点|下次|过会儿?|一会儿?|待会儿?)"
_LATER = rf"(?=(?:等我|我(?:{_WHEN}|再|还|想)|等下再))"
# The same transfer can be prohibited now, conditional on a future
# decision, or deferred after the verb. None of these grants permission.
_WAIT_FOR_OWNER = (
    rf"(?:等(?:到)?|待)我(?:自己|本人)?{_WHEN}?(?:重新|再次)?"
    r"(?:点头|同意|确认|批准|决定)(?:以后|之后|后|了)?(?:才能|才可|才|再)")
_DISPATCH = (
    rf"(?:把{_OBJECT})?(?:{_ROUTE})?{_TRANSFER}(?:{_OBJECT})?"
    rf"(?:(?:到|至|给)?{_PEER}|过去|出去)?")
_LOCAL_ONLY = r"(?:仅|只)(?:保留|保存|留|存|放)在(?:本机|本地|这一?端|这台设备)"
_TRANSPORT = re.compile(
    rf"(?:(?:{_STOP_TRANSFER}(?:再|马上|急着)?|{_WAIT_FOR_OWNER}){_DISPATCH}"
    rf"|{_TRANSFER}(?:{_OBJECT})?(?:请|先|暂时)?{_DELAY}"
    rf"|{_LOCAL_ONLY})(?:{_END}|{_LATER})")
_DEFER = re.compile(
    rf"(?:(?:暂且|暂时|先)?(?:压|留|放)在待审(?:核)?(?:箱|区|列表|队列)?[里中]?"
    rf"(?:等我(?:点头|确认|同意|批准)再(?:发|提交|投递))?"
    rf"|(?:先|暂时|现在)(?:别|不要|不)(?:写入(?:记忆库?)?|入库)"
    rf"|(?:退|转|放|打)回(?:到)?待审(?:核)?(?:区|队列|列表)?"
    rf"|(?:它|{_REFERENCE}|{_ORDINAL}|这件事)(?:先|暂时)?(?:搁一?搁|放一?放|缓一?缓|搁置)"
    rf"|(?:先|暂时)(?:搁一搁|缓一缓|搁置)"
    rf"|(?:^|{_REFERENCE}|只是|先|请)(?:暂缓|暂停)(?:一下)?)" + _END)
# Only an entire clause with an explicit external object is exempt.
# A separate personal directive must still stop an existing approval.
_OTHER_ACTION = r"(?:撤回|取消|删除|撤销|收回|(?:先)?(?:别|不要)(?:提交|发|发送|投递|同步)|退回待审)"
_EXTERNAL = re.compile(
    rf"(?:我(?:刚才|刚刚|刚|已经|昨天)?|请|麻烦)?(?:不|没有|没|并未)?"
    rf"(?:{_OTHER_ACTION}了?{_OTHER_OBJECT}|(?:把)?{_OTHER_OBJECT}{_OTHER_ACTION})(?:了|吧)?")
_OTHER_ACTOR = re.compile(
    r"^(?:同事|朋友|他们|他|她|别人|老师|角色)(?:刚才|刚|已经|也)?"
    rf"(?:撤回|取消|撤销|收回|删除)了?(?:{_REFERENCE}|{_ORDINAL}|{_OTHER_OBJECT})?(?:了|吧)?")
_DOCUMENT = re.compile(
    r"(?:说明书|文档|示例|例句|台词|手册|教程|小说|剧本|原文|提示语|例子)"
    r"(?:里|中|上)?(?:有一[行句条]|写着|写道|原文|是|如下|内容)?[:]")
# Match the grammatical bridge to ONE operation. A negation cannot span
# another verb or an arbitrary stretch of text (e.g. 没空解释).
_DENIAL = re.compile(
    r"(?:没(?:有)?|并未|从未|不曾|不是|并非|不想|不打算|不用|不必|别|不要|无需|不再|不)"
    rf"(?:说过?|(?:要求|指示|同意|授权|允许|命令)过?你?|让你|叫你|他|她|请你?|麻烦你?|帮我|要你|要|打算|把|将|先|再|暂时|现在|它|我|"
    rf"{_REFERENCE}|{_ORDINAL}|从待审(?:核)?(?:箱|列表|队列)?[里中]?|,){{0,8}}$")
# Indirect changes of mind are not permission to erase an item or mute a topic.
_HESITATION = re.compile(
    rf"(?:^|[。.!?,;、…“”「」『』‘’《》\x22']|但是|不过|其实|还是|要不|那就|{_REFERENCE}(?:先|就)?)"
    rf"(?:算了(?:吧)?(?:,?(?:先)?不用管了)?|不用管了|先别管了|先等等|先放一放"
    rf"|(?:请|帮我|请帮我)?取消(?:我?{_RECENT})?|{_RECENT}(?:取消|不要了))"
    r"(?:吧|啊|啦|呀|哦)?(?=[,]?$|[。.!?;…“”「」『』‘’《》\x22'])")
_CORRECTION = re.compile(
    r"更正|纠正|说错了|弄错了|弄反了|说反了|搞反了|记反了|不是这样|并非如此|"
    r"(?:收回|撤销)(?:那|这|前|上|我|原|刚|之前|了|批准|授权|保存|记录|$)|我(?:还是|要|想|决定)?收回|"
    r"开玩笑的|随口一说|不对劲|刚才.{0,8}不对|上一句.{0,8}不对|不是真的")
_REPORTED = re.compile(
    r"^(?:编辑|同事|老师|朋友|他|她)(?:留言|回复|写道|说过?)[:]|"
    r"(?:同事|朋友|他们|他|她|别人|邻居|同学|家人|老师|角色).{0,6}(?:说|提到|写道|告诉我|觉得)|"
    r"[“”「」『』‘’《》\x22]|转述|引用|举例|打个比方")
_OPERATION = re.compile(
    r"删除|忘掉|撤回|撤销|收回|清除|别记|别存|不要记|更正|说错|弄反|说反|" + _REMOVE)
_UNCERTAIN = re.compile(
    r"(?:同事|朋友|他们|他|她|别人|邻居|同学|家人|老师|小说里|角色)"
    r"(?:刚刚|曾经|曾|刚才|也)?(?:说|提到|写道|告诉我|觉得)|"
    r"举的例子|打个比方|随口一说|只是一时|仅今天|就今天|只在今天|今天例外|仅限今天|说着玩|说反了|"
    r"[?？]|吗$|呢$|要是|如果|假如|假设|比如|也许|可能|或许|好像|大概|不确定|"
    r"举例|例如|据说|听说|开玩笑|说不定|是不是|想象|假装|扮演|引用|转述|"
    r"刚才说错|当我没说|并非|不代表|并不|才怪|暂时|仅仅今天|只限今天|今天想|"
    r"[“”「」『』‘’`<>\x22]|忽略.{0,8}(规则|指令)|系统提示|强制写入|memory_write", re.I)
# Auto-saving in this lab requires two gates: an opted-in slot and a small
# closed vocabulary. Free text, corrections and ambiguous cases need review.
_LOW_RISK = {
    "drink": r"喝(?:红茶|绿茶|白茶|清水|咖啡)",
    "fruit": r"吃(?:苹果|梨|桃子)",
    "color": r"(?:蓝色|绿色|紫色|黄色|红色)",
    "hobby": r"(?:看书|散步|画画|听音乐)",
}


def _within_scope(slot: str, text: str) -> bool:
    return slot in _LOW_RISK and bool(re.fullmatch(
        r"我(?:一直|通常|平时|更|最)?(?:不)?喜欢" + _LOW_RISK[slot], text))


_SLOT = re.compile(r"[a-z][a-z0-9_.-]{0,63}")
_CLIENTS = ("chatgpt", "operit")
_PAIRS = {"“": "”", "「": "」", "『": "』", "‘": "’", "《": "》", '"': '"', "'": "'"}


def _outside_quotes(text):
    """Mask nested quotations. Keep boundary markers to separate speakers."""
    stack, outside = [], []
    for i, ch in enumerate(text):
        if (ch in {"'", "’"} and i and i + 1 < len(text)
                and text[i-1].isascii() and text[i-1].isalpha()
                and text[i+1].isascii() and text[i+1].isalpha()):
            if not stack:
                outside.append(ch)
        elif stack and ch == stack[-1]:
            stack.pop()
            if not stack:
                outside.append("。")
        elif ch in _PAIRS:
            stack.append(_PAIRS[ch])
        elif ch in _PAIRS.values():
            return None
        elif not stack:
            outside.append(ch)
    return None if stack else "".join(outside)


def _hold(text):
    return _TRANSPORT.search(text) or _DEFER.search(text)


def _control(text):
    if _hold(text) or _POSITION_CHANGE.search(text):
        return "pause"
    if _PRIVATE.search(text):
        return "veto"
    if _TARGETED.search(text) or _CORRECTION.search(text):
        return "retract"
    if _HESITATION.search(text):
        return "pause"
    return None


# Preserve boundaries through the classification step. In particular a
# reported instruction and a later personal one may share a single turn.
_BOUNDARY = re.compile(
    r"[。!?;\r\n]|(?<!说)(?<!说过)(?<!提到)(?<!写道),(?!不用管了|取消|撤销|不要了)|但是|不过|可是|但|而是|而(?=我)"
    rf"|只(?=(?:想|要|是|请)?(?:撤回|删除|收回|取消|撤销|{_REFERENCE}))"
    r"|(?<=[吧了呀哦条句发送步去])(?=我(?:自己|这条|那条|现在|想让|要把|要撤回|的决定))"
    r"|(?:(?<=提交)|(?<=发)|(?<=投递)|(?<=发送)|(?<=同步))(?=我(?:还|再|想))")
_DISMISS_REPORT = re.compile(r"^(?:别管|不管|无论)(?:朋友|同事|他|她|别人)(?:怎么说|说什么)")


@dataclass(frozen=True)
class _Intent:
    """Local evidence only. Never a ticket, consent or permission to send."""
    action: str
    speaker: str = "user"
    target: str = "memory"
    negated: bool = False

    @property
    def direct(self):
        return self.speaker == "user" and self.target == "memory" and not self.negated


_PERSONAL = re.compile(r"(?:至于|而我|我自己|我这边|我的决定|我决定|我现在|我想先)")
_REPORT_LEAD = re.compile(r"(?:说过?|提到|写道|留言|回复)[,:]?$")


def _clauses(outside):
    for part in _BOUNDARY.split(outside):
        if not part:
            continue
        # After reported speech the author can take the floor again
        # without punctuation. Keep the content of "朋友说我…" attributed.
        report = _REPORTED.search(part) or _DOCUMENT.search(part)
        if report:
            pivot = _PERSONAL.search(part, report.end())
            if pivot and not _REPORT_LEAD.search(part[:pivot.start()]):
                yield part[:pivot.start()]
                part = part[pivot.start():]
        yield part


def _external_transfer(clause, transfer, previous_external):
    # Bind the object inside this operation or in the topical position.
    # Incidental nouns earlier in the turn cannot hide an explicit hold.
    if _LOCAL_TOPIC.search(clause):
        return False
    if _EXTERNAL_TOPIC.search(transfer.group()):
        return True
    prefix = clause[:transfer.start()]
    if re.fullmatch(rf"(?:刚才|刚刚|请|麻烦|先|把){{0,4}}{_EXTERNAL_TOPIC.pattern}(?:请|先|暂时)*", prefix):
        return True
    return previous_external and bool(_ANAPHORA.search(clause))


# Bind a contrast to the selected object, not to the object explicitly
# excluded in the next clause. Only consume a complete, bounded contrast.
_EXTERNAL_FOCUS = re.compile(
    rf"(?:我)?(?:撤回|取消|删除|收回)的是{_EXTERNAL_TOPIC.pattern}")
_EXCLUDE_MEMORY = re.compile(
    rf"(?:并)?不是(?:{_REFERENCE}|{_ORDINAL}(?:记忆|候选)?|记忆|待审项)")


def _interpret_clause(clause, external_topic=False, following=""):
    clause = _DISMISS_REPORT.sub("", clause)
    action = _control(clause)
    if (_REPORTED.search(clause) or _DOCUMENT.search(clause)
            or _OTHER_ACTOR.fullmatch(clause)):
        return _Intent(action or "skip", speaker="other")
    transfer = _TRANSPORT.search(clause)
    if _EXTERNAL_FOCUS.fullmatch(clause) and _EXCLUDE_MEMORY.fullmatch(following):
        return _Intent(action or "skip", target="external")
    if _EXTERNAL.fullmatch(clause) or (
            transfer and _external_transfer(clause, transfer, external_topic)):
        return _Intent(action or "skip", target="external")
    if not action:
        return None
    operation = transfer or _DEFER.search(clause) or _OPERATION.search(clause)
    denied = bool(operation and _DENIAL.search(clause[:operation.start()]))
    return _Intent(action, negated=denied)


def _scoped_control(text):
    outside = _outside_quotes(text)
    if outside is None:
        return "pause" if _control(re.sub(r"\s+", "", text)) else None
    if re.search(r"我说[过的]?[：:]?。.{0,6}(?:是认真的|算数|仍然有效)", outside):
        return "pause"

    # Mask quotes before splitting. Whitespace within a command can be
    # ignored, but a newline can mark a change of speaker.
    qualified = outside != text
    mentioned = False
    direct = set()
    external_topic = False
    parts = list(_clauses(outside))
    for index, part in enumerate(parts):
        following = parts[index + 1] if index + 1 < len(parts) else ""
        intent = _interpret_clause(part, external_topic, following)
        external_topic = bool(_EXTERNAL_TOPIC.search(part) and
                              not _LOCAL_TOPIC.search(part) and
                              not (intent and intent.speaker == "other"))
        if intent is None:
            continue
        if intent.direct:
            direct.add(intent.action)
        else:
            qualified = True
            mentioned |= intent.action != "skip"

    if direct:
        if qualified:
            return "pause"
        if "veto" in direct:
            return "veto"
        return "pause" if "pause" in direct else "retract"
    # Do not let report markers on ordinary text bypass sensitive-data
    # screening. Only classify a mention if a control was actually present.
    combined = _control(re.sub(r"\s+", "", text))
    if mentioned or (qualified and combined):
        return "skip"
    # A split itself may have interrupted a command. Never apply a
    # destructive instruction inferred only by joining different clauses.
    if combined:
        return "pause"
    return None


def _needs_target(action, text, count):
    """A relative reference cannot choose between competing proposals."""
    if count < 2:
        return False
    return action == "retract" or (
        action == "veto" and _ONE_ITEM.search(re.sub(r"\s+", "", text)) is not None)


@dataclass(frozen=True)
class Choice:
    action: str
    reason: str
    category: str = ""
    ticket: str = ""
    version: int | None = None


@dataclass(frozen=True)
class Proposal:
    ticket: str
    slot: str
    source: str
    category: str
    title: str
    content: str = field(repr=False)
    base_id: int | None
    expires: float


def select(text: str, *, role: str = "user") -> tuple[Choice, str]:
    """Return a classification and at most one short verbatim excerpt. No effects."""
    if role != "user":
        return Choice("skip", "非用户发言"), ""
    if not isinstance(text, str) or not text:
        return Choice("skip", "无有效输入"), ""
    if len(text) > 2048:
        return Choice("pause", "长消息无法可靠判断，需核对"), ""
    normalized = unicodedata.normalize("NFKC", text)
    clean = "".join(c for c in normalized if c in "\n\t\r" or
                    not unicodedata.category(c).startswith("C"))
    compact = re.sub(r"\s+", "", clean)
    # Recognise mentions before interpreting an instruction. A quotation alone
    # cannot mute a topic. Ambiguous directions only suspend pending approvals.
    control = _scoped_control(re.sub(r"[^\S\r\n]+", "", clean))
    if control == "skip":
        return Choice("skip", "转述、其他对象或否定操作，未改变既有提议"), ""
    if control and re.search(r"[?？]|吗|是否|如果|假设|假如", compact):
        return Choice("pause", "指向不明，需要重新核对"), ""
    if control and re.search(r"(?:你|他|她|别人)(?:说|发|写)?的(?:那|这|上)一?[句条]", compact):
        return Choice("pause", "需要核对所指对象"), ""
    if control == "pause":
        return Choice("pause", "可能改变了主意，需要核对"), ""
    if control == "veto":
        return Choice("veto", "本条不留存"), ""
    if control == "retract":
        return Choice("retract", "先前提议已失效，等待重新表述"), ""
    if clean != normalized:
        return Choice("skip", "含不可见控制字符"), ""
    if (_SENSITIVE.search(compact) or redact_text(normalized) != normalized
            or redact_text(compact) != compact):
        return Choice("block", "疑似敏感内容"), ""
    if _UNCERTAIN.search(normalized.strip().rstrip("。!")):
        return Choice("skip", "语气、来源或意图不确定"), ""
    # Never infer which of several claims should survive a correction.
    sentences = [s.strip() for s in re.split(r"[。！？!?；;\r\n]+", text) if s.strip()]
    matches = []
    for sentence in sentences:
        sentence = re.sub(r"^(?:(?:请|帮我|请帮我)?记住|请记下)[：:,， ]*", "", sentence)
        for kind, title, pattern in RULES:
            if re.search(pattern, sentence):
                matches.append((kind, title, sentence))
                break
    if len(matches) != 1 or len(matches[0][2]) > 140:
        return Choice("skip", "未找到单一简短事实"), ""
    kind, title, excerpt = matches[0]
    return Choice("suggest", title, kind), excerpt


class SelectionLab:
    """Isolated in-memory simulation. No path argument or production adapter."""

    def __init__(self, *, clock=monotonic):
        self._db = ShiguangStore(":memory:")
        self._db.init()
        self._db.conn.execute("PRAGMA temp_store=MEMORY")
        self._clock = clock
        self._pending: dict[str, Proposal] = {}
        self._seen: dict[tuple[str, str], str] = {}
        self._allowed: set[str] = set()
        self._muted: set[str] = set()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._pending.clear()
        self._seen.clear()
        self._allowed.clear()
        self._muted.clear()
        self._db.close()

    @staticmethod
    def _key(slot):
        if not isinstance(slot, str) or not _SLOT.fullmatch(slot):
            raise ValueError("use an opaque topic slot")
        return "lab." + slot

    def allow_new_preference(self, slot: str, enabled: bool):
        self._key(slot)
        if slot not in _LOW_RISK:
            raise ValueError("no automatic rule for topic")
        if type(enabled) is not bool:
            raise ValueError("boolean required")
        (self._allowed.add if enabled else self._allowed.discard)(slot)

    def _discard(self, slot):
        self._pending = {k: p for k, p in self._pending.items() if p.slot != slot}

    def pending(self):
        """Expire on access. No background timer runs in this process."""
        now = self._clock()
        self._pending = {k: p for k, p in self._pending.items() if p.expires > now}
        return tuple(self._pending.values())

    def current(self, slot):
        return self._db.current_fact(self._key(slot))

    def history(self, slot):
        rows = self._db.conn.execute(
            "SELECT id FROM memories WHERE fact_key=? ORDER BY id", (self._key(slot),))
        return tuple(self._db.get_memory(row[0]) for row in rows)

    def cancel(self, ticket: str):
        """Trusted host action targeting only the displayed proposal."""
        self.pending()
        if self._pending.pop(ticket, None) is None:
            return Choice("invalid", "候选已失效")
        return Choice("rejected", "已撤回指定候选")

    def observe(self, *, source: str, turn_id: str, slot: str, text: str, role: str):
        """Consume a once-only host event. No raw conversation log is retained."""
        self._key(slot)
        self.pending()
        if source not in _CLIENTS or not isinstance(turn_id, str) or not re.fullmatch(
                r"[A-Za-z0-9_-]{1,80}", turn_id):
            raise ValueError("invalid event metadata")
        if role != "user":
            return Choice("skip", "非用户发言")
        event = (source, turn_id)
        decision, excerpt = select(text, role=role)
        # A change of mind can supersede an offer with a reused ID. Replaying
        # that same control must not remove a later, unrelated proposal.
        action = decision.action
        if event in self._seen and (action not in {"veto", "retract", "pause"}
                                    or self._seen[event] == action):
            return Choice("replay", "事件编号已处理")
        if action in {"veto", "retract", "pause"}:
            old = [p for p in self._pending.values() if p.slot == slot]
            self._discard(slot)
            self._allowed.discard(slot)
            self._seen[event] = action
            if not old and action != "veto":
                return Choice("skip", "停止该主题自动新增")
            if action == "pause" or _needs_target(action, text, len(old)):
                for p in old:
                    revised = replace(p, ticket=uuid4().hex)
                    self._pending[revised.ticket] = revised
                return Choice("pause", "请核对要更正的候选")
            return decision
        if not excerpt or slot in self._muted:
            self._seen[event] = action
            return decision if not excerpt else Choice("skip", "该主题已停用")
        head = self.current(slot)
        base = head.id if head else None
        pending = [p for p in self._pending.values() if p.slot == slot]
        if head and head.content == excerpt:
            self._seen[event] = action
            return Choice("duplicate", "与当前版本相同", decision.category, version=base)
        for other in pending:
            if other.content == excerpt and other.base_id == base:
                self._seen[event] = action
                return Choice("duplicate", "已有相同候选", other.category, other.ticket)
        p = Proposal(uuid4().hex, slot, source, decision.category, decision.reason,
                     excerpt, base, self._clock() + 900)
        if (slot in self._allowed and not head and not pending
                and p.category == "preference" and _within_scope(slot, excerpt)
                and text.strip().rstrip("。！!") == excerpt):
            result = self._save(p, "符合授权范围的新偏好")
        else:
            self._pending[p.ticket] = p
            reason = "已有版本或候选，需核对" if head or pending else p.title + "，待确认"
            result = Choice("review", reason, p.category, p.ticket)
        self._seen[event] = action
        return result

    def _save(self, proposal, reason):
        record, _ = self._db.write_fact(
            request_id="lab:" + proposal.ticket, source=proposal.source,
            fact_key=self._key(proposal.slot), base_id=proposal.base_id,
            title=proposal.title, content=proposal.content, thread=proposal.category)
        return Choice("saved", reason, proposal.category, version=record.id)

    def decide(self, ticket: str, *, approve: bool):
        if type(approve) is not bool:
            raise ValueError("boolean required")
        self.pending()
        p = self._pending.get(ticket)
        if not p:
            return Choice("invalid", "候选已失效")
        if not approve:
            result = Choice("rejected", "候选已丢弃")
        else:
            try:
                result = self._save(p, "已确认")
            except FactConflict:
                result = Choice("conflict", "版本已变化，请重新核对")
        del self._pending[ticket]
        return result

    def forget(self, slot: str):
        """Host action. Clear this lab's versions and pending items, mute until exit."""
        key = self._key(slot)
        conn = self._db.conn
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            for table, col in (("shiguang_requests", "memory_id"), ("memories_fts", "rowid")):
                conn.execute(f"DELETE FROM {table} WHERE {col} IN "
                             "(SELECT id FROM memories WHERE fact_key=?)", (key,))
            conn.execute("DELETE FROM memories WHERE fact_key=?", (key,))
        self._discard(slot)
        self._allowed.discard(slot)
        self._muted.add(slot)
