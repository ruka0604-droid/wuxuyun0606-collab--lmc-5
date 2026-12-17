# 拾光 V0.5.7 回执候选恢复返工与复验交接

交付沈知衡审查、云岫独立复验。限单宿主 POSIX 隔离演练。**建议复验本专项，继续暂缓完整 V0.6.0 双端联调。**

- 原研发分支 `shiguang/v0.5.7-receipts`。返工基线 `a61edf7a43bd3a03d24c03d16610e8dea96d3b63`，实现与回归测试 `b6208b5efffa7fe79d38d2b89becdda13e749e8d`。本交接文档另行提交。
- 原始验收包 `Shiguang-V0.5.7-Independent-Acceptance.zip` 的 SHA-256 为 `86e730c9639ee59799723364d2720a2be6991699cb22027acb59e43e6d059856`。已核对包内清单。附件脚本、仓库旧测试、语义解析、消息入口及旧交接说明均保留原样。
- 仅用虚构事件、临时私有队列目录、随机密钥和内存接收端。下文为开发自测。原回执验证协议及接收端身份约束见 [首次交接](RECEIPTS.md)。

## 一、故障复现与改动

| 原始用例 | a61edf7 的观察 | 修复后观察 |
|---|---|---|
| `test_capacity` | 一条真实演练回执加 4095 条合成证据，登记拒绝，重开丢失另一主题候选 | 仍抛出兼容 OverflowError 的容量异常。原回执可查，另一主题原票无效，保留待审候选，接收端一行 |
| `test_second_send_failure_retains_other_topics_pending_fresh_approval` | A 写入后封装中断，尝试 B 又封装中断。仅调用接收端一次，B 消失 | A 可核对。B 和未批的 C 换票保留，期限不变。B 旧票无效，人工重批新票再投递后共两行 |
| `test_read_clock` | 同一实例在七日边界查到未知，回拨一秒又显示送达 | 同一实例仍未知，旧票不能发送，接收端一行。跨实例限制见下文 |

**根因。** 旧守卫在进入投递接口时就写入参数票据的摘要。登记前容量拒绝和恢复中已经失效的旧票都可能留下这个标记。第二次封装失败还会覆盖第一次未完成的投递标记，恢复器据此把没有凭证的 B 当作可能已发送。旧查询每次直接使用宿主墙钟过滤，仅读取时没有任何已过期的时间记录。

**写入顺序。** `shiguang_guard.py` 和 `shiguang_queue.py` 在原独占锁内区分下列阶段。`items()` 会提交队列维护，不能当成只读查询。

1. 先认证队列和宿主策略。正常的列表维护和投递预检用 P 标记，HMAC 绑定队列上下文和操作前的 epoch。只接受匹配当前代或上一代的 P，覆盖封装前失败和策略已提交、守卫发布前失败。策略落后数据库仍隔离。恢复时若已有 D，列表维护或投递预检不覆盖它。
2. `shiguang_receipts.py` 在同一锁内判断有效凭证数量，登记时仍保留硬上限。满 4096 条时只给被拒候选换票并清批准，保留原期限。队列、策略和检查点提交成功后才抛 `ReceiptCapacityError`。不挤掉旧证据，不虚构未发送回执。封装、介质或保存失败会传播原错误，宿主不得宣称换票已成功。单文件 2 MiB 限制未变。
3. 有容量时先落盘 pending 和修订见证，再同步 D 加实际票据摘要，然后复查时间，最后才可调用接收端。中断后先看独立凭证。pending 只能核对，不能重批或补写。明确无关且尚未到期的候选换票去批准。普通变更仍用 D 加全零摘要，防止忽略可能中断的撤回。检测到时钟回退或快照不可信时先持久标记失效，清理再次中断也不恢复旧批准。
4. 恢复换票及满载换票的候选带 `expiry_fixed=True`。重批仍须主动调用 `decide`，即使指定隔夜也沿用原截止时间。正常新候选的首次隔夜审批规则不变。没有自动重发路径。

## 二、宿主处理

```python
from lmc5.shiguang_queue import ReceiptCapacityError

# 仅对用户本次明确批准的票执行一次。host、q、ticket、receiver 由隔离宿主提供。
try:
    outcome = q.deliver_demo(ticket, receiver)
except ReceiptCapacityError as exc:
    host.show_capacity_notice(exc.code, str(exc))
    # 保留原截止时间，待用户主动刷新列表、选择新票并重新批准。
else:
    host.show_outcome(outcome)

# 如需查证，保管原票并只调用查询接口。未知结果不得触发补写。
status = q.check_receipt(ticket, receiver, for_withdrawal=True)
```

容量异常的 `code` 是 `receipt_full`。仅该异常说明这次未调用接收端且换票已提交。旧票查询仍可能为 `uncertain`。其他存储错误须保留现场排查。验证原端送达时撤回查询返回 `deletion_required`，须独立处理删除。

在首次恢复操作成功后立即读取同一实例、同一线程的 `q.last_recovery`。它是本次恢复决定的元组，每条含不透明主题 `slot`、`code` 和 `reason`。下一次编辑开始会清空它，失败编辑不报告恢复成功。它没有持久审计能力，同主题多候选须重新人工选择。不要记录票据、密钥或候选正文。

| code | 宿主动作 |
|---|---|
| rekeyed | 在列表核对新候选及原截止时间，等待明确重批 |
| pending、closed | 只查原端凭证，不重新发送 |
| missing_proof | 有发送风险且凭证缺失，隔离人工查证，禁止据此重建重发 |
| mutation_interrupted | 无法排除撤回，原批准内容不再展示，须先确认用户当前意愿 |
| expired、unsafe_snapshot | 不恢复过期或不可信内容。核实时间和宿主状态后，仅按用户新的独立请求重新建立候选 |

**兼容和回退。** 继续读原 v5 格式，新增可选候选字段默认关闭。原 D 标记按保守规则读取，旧版已覆盖的证据无法推回，已丢候选不从历史重新生成。旧实现不了解新字段及 P、X 标记，禁止混跑或对同一目录就地降级。回退时先停投递，隔离保存整套队列和宿主文件，留住原内存端用于查证。旧版仅在新建隔离目录演练，禁止导入旧批准。

## 三、七日边界的结论

`check_receipt` 用实例内加锁的最大已观察时间过滤凭证，兼容投递入口的 pending 对账也检查该下界。查询不进入队列编辑，不推进审批时钟，不写文件或接收端。新增测试逐项比较五个文件的摘要和 SQLite total_changes，覆盖送达、待核对、撤回及未发送。

| 过期后回拨一秒 | 已验证的结果 |
|---|---|
| 同一实例已读到过期 | 仍为 uncertain。错误的时钟快进也可能在该实例提前隐藏回执 |
| 只读后重开，或到期清理封装失败后重开 | 新实例没有前一实例的内存时间下界，可能再次核实 delivered。附件的失败清理对照原样通过，旧票仍无效 |
| 到期清理成功持久化后重开 | 凭证已清除，回拨仍未知 |

因此只能承诺同一查询实例内的可见性限制。若产品需要跨进程或跨重启的不可逆过期，宿主须提供不能被队列快照一并回退的可信时间下界，或在可信时间执行可审计的持久清理并确认完成。单凭只读接口和可回拨时钟不能证明这一性质。

## 四、独立复跑

Linux，Python 3.12.14，SQLite 3.53.1，cryptography 50.0.0，pytest 9.2.0。先在独立工作树分别固定上述两个提交。PACK 指向已解压、含 REVIEW.md 的目录，PYTHON 指向已安装依赖的隔离解释器。每个工作树从仓库根目录用 Bash 运行。只输出进度、计数和退出码，以免失败正文泄露测试内容。

```bash
export PACK=/absolute/path/to/acceptance
export PYTHON=/absolute/path/to/venv/bin/python
(cd "$PACK" && sha256sum --quiet -c SHA256SUMS) || exit 2
git rev-parse HEAD
export PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$PWD/src"
PY=${PYTHON:-python3}
pack="$PACK"
logs=$(mktemp -d)
mkdir -p "$logs"
failed=0
group(){
    local name=$1
    shift
    local rc=0
    "$PY" -m pytest -p no:cacheprovider --disable-warnings --tb=no -q --no-header "$@" 2>&1 | awk '/^[.FsExX ]+\[ *[0-9]+%\]$|^[0-9]+ .* in [0-9.]+s/ {print}' > "$logs/$name.log"
    rc=${PIPESTATUS[0]}
    echo "exit $rc" >> "$logs/$name.log"
    echo "$name"; cat "$logs/$name.log"
    if ((rc)); then failed=1; fi
}
group cross "$pack/tests/handoff/test_cross.py"
group new "$pack/tests/test_receipt_independent.py"
group pair "$pack/tests/test_pair_independent.py"
group focus "$pack/tests/handoff/test_review.py" -k 'ledger_survives or wrong_payload_receipt or after_policy_before_publish or unrelated_approved_candidate'
group review "$pack/tests/handoff/test_review.py"
group history "$pack"/tests/history/test_*.py
group lang "$pack/tests/handoff/test_v056_independent.py"
group repo tests/test_shiguang_{control_scope,ordering,policy,queue,reapproval,selection,withdrawal}.py --deselect tests/test_shiguang_queue.py::test_no_disk_receiver
if [[ -f tests/test_shiguang_receipts.py ]]; then group receipts tests/test_shiguang_receipts.py; fi
if [[ -f tests/test_shiguang_receipt_recovery.py ]]; then group recovery tests/test_shiguang_receipt_recovery.py; fi
echo "suite exit $failed"
```

### 两版分组结果

| 测试组 | a61edf7 | b6208b5 |
|---|---:|---:|
| cross 原四项加强断言 | 2 过 2 败 | 4 过 |
| new 云岫新增独立回执 | 5 过 1 败 | 6 过 |
| pair 两个确定顺序对照，仅在本回执分支运行 | 2 过 | 2 过 |
| focus 原回执重点，包含在 review 内 | 9 过 | 9 过 |
| review 上轮完整 45 项 | 20 过 25 败 | 20 过 25 败 |
| history 历史 62 项 | 62 过 | 62 过 |
| lang V0.5.6 的 13 项 | 6 过 7 败 | 6 过 7 败 |
| repo 仓库七模块，限内存接收端 | 362 过，1 未选 | 362 过，1 未选 |
| receipts 原回执协议 | 46 过 | 46 过 |
| recovery 本轮新增 | 未提供 | 17 过 |

原 45 项和 13 项的失败位置与基线一致，两版分组脚本总退出码均为 1。旧验收已将这些问题归为语义及控制范围、事件登记与重试、联合快照恢复、消息入口时序。本轮只对照失败位置，未重新验收语义分支。测试组有交集，不能相加。唯一未选的七模块用例 `test_no_disk_receiver` 会创建磁盘接收端，超出本轮隔离边界，保留原断言。

### 脱敏日志

```text
a61edf7
cross      2 failed, 2 passed in 0.48s   exit 1 FF..
new        1 failed, 5 passed in 0.60s   exit 1 .F....
pair       2 passed in 0.21s   exit 0
focus      9 passed, 36 deselected in 0.79s   exit 0
review     25 failed, 20 passed in 4.64s   exit 1 .FFFFFFFFFFFFFF..FFFFF..........F...FFFF....F
history    62 passed in 5.78s   exit 0
lang       7 failed, 6 passed in 0.82s   exit 1 .FFFF..FFF...
repo       362 passed, 1 deselected in 20.58s   exit 0
receipts   46 passed in 2.98s   exit 0

b6208b5
cross      4 passed in 0.64s   exit 0 ....
new        6 passed in 0.83s   exit 0 ......
pair       2 passed in 0.34s   exit 0
focus      9 passed, 36 deselected in 0.95s   exit 0
review     25 failed, 20 passed in 8.04s   exit 1 .FFFFFFFFFFFFFF..FFFFF..........F...FFFF....F
history    62 passed in 9.43s   exit 0
lang       7 failed, 6 passed in 1.06s   exit 1 .FFFF..FFF...
repo       362 passed, 1 deselected in 29.58s   exit 0
receipts   46 passed in 4.30s   exit 0
recovery   17 passed in 2.29s   exit 0

```

### 请独立复验的边界

- 复跑原容量和双中断用例，改变中断次序、交替使用不同队列实例，再在原到期秒尝试审批。核对原票及未批新票均无写入，只有有效新审批能新增一次。
- 分别中断凭证写入、发送标记同步、队列封装、策略提交后发布。区分换票成功、仅可查证和必须隔离，核对中断后再撤回的优先级。并发使用同一张票触发满载，最多一次成功换票。
- 分别在读到过期、清理失败、清理成功后回拨，对照同实例和新实例。记录接收端调用次数、行数和查询前后文件摘要。不要将“未知”解释为“未发送”。
- 本轮未验证真实掉电、整套宿主与凭证共同回滚的防护、可信外部时间、真实删除、磁盘接收端、跨进程接收端、网络或正式双端联调。暂不放行完整 V0.6.0。
