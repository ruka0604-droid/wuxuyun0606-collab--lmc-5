"""Paired controls over synthetic pending approvals. No real receiver or service."""
import secrets

import pytest

from lmc5.shiguang import ShiguangStore
from lmc5.shiguang_queue import ReviewQueue
from lmc5.shiguang_selection import select


def observe(queue, text, seq, slot="drink"):
    return queue.observe(source="operit", role="user", text=text,
                         turn_id=f"{slot}-{seq}", slot=slot, sequence=seq)


@pytest.fixture
def approved(tmp_path):
    path = tmp_path / "intent"
    options = dict(key=secrets.token_bytes(32), binding=secrets.token_bytes(16),
                   clock=lambda: 1000)
    q = ReviewQueue.create(path, **options)
    with ShiguangStore(":memory:") as receiver:
        receiver.init()
        old = observe(q, "我喜欢喝红茶", 1).ticket
        other = observe(q, "我喜欢蓝色", 1, "color").ticket
        for ticket in (old, other):
            assert q.decide(ticket, approve=True).action == "ready"
        yield q, lambda: ReviewQueue(path, **options), receiver, old, other


@pytest.mark.parametrize("connector", ["", "，", "。", "；", " ", "\r\n", "可是", "不过"])
@pytest.mark.parametrize("intro,directive", [
    ("朋友说刚才那条取消吧", "我自己的这条先别提交"),
    ("我不删除文件", "只撤回上一条"),
    ("我不收回邮件", "只删除上一条记忆"),
    ("我不撤回邮件", "而是撤回上一条"),
])
def test_second_action_keeps_its_own_scope(approved, connector, intro, directive):
    q, reopen, db, old, other = approved
    before = next(i for i in q.items() if i.ticket == old)
    message = intro + connector + directive
    assert observe(q, message, 2).action == "pause"
    q = reopen()
    current, = [i for i in q.items() if i.slot == "drink"]
    assert (current.content, current.expires) == (before.content, before.expires)
    assert current.ticket != old and not current.ready
    for t in (old, current.ticket):
        assert q.deliver_demo(t, db).action == "invalid"
    assert not db.list_recent()
    assert q.decide(current.ticket, approve=True).action == "ready"
    assert observe(q, message, 2).action == "replay"
    assert reopen().deliver_demo(current.ticket, db).action == "sent"
    assert reopen().deliver_demo(current.ticket, db).action == "invalid"
    assert reopen().deliver_demo(other, db).action == "sent"
    assert len(db.list_recent()) == 2


@pytest.mark.parametrize("message", [
    "我没说请把上一条退回待审", "我没有要求你撤回上一条", "我从未要求你把上一条退回待审",
    "我没说麻烦你把上条退回待审", "我没说请你先别提交", "先别发邮件",
    "我撤回了刚发给同学的报名链接", "先别提交我的作业但记忆照常",
    "我没说要撤回，也没说要删除", "朋友说我这条先别提交", "她说「先别发」",
])
def test_unrelated_or_denied_preserves_original(approved, message):
    q, reopen, db, old, other = approved
    assert observe(q, message, 2).action == "skip"
    assert {i.ticket for i in reopen().items() if i.ready} == {old, other}
    assert reopen().deliver_demo(old, db).action == "sent"
    assert reopen().deliver_demo(old, db).action == "invalid"


@pytest.mark.parametrize("suffix", [
    "先别发", "上一条先别提交哈", "先别提交🙏", "先别提交：我再想想",
    "刚才那条先别往外发我还想再斟酌一下", "先别发出去，我想想",
    "这条暂且压在待审箱里等我点头再发", "这条暂缓", "请别把这个同步到另一个设备",
    "我没说要撤回上一条我现在要撤回这条", "不管朋友怎么说这条先别提交",
    "我不想撤回但先别发", "请撤回这两条中的后一条", "请撤回第２条记忆",
])
def test_no_prefix_even_when_repeating_an_approved_fact(approved, suffix):
    q, reopen, db, old, _ = approved
    message = "我喜欢喝红茶。" + suffix
    choice, excerpt = select(message)
    assert choice.action == "pause" and not excerpt
    assert observe(q, message, 2).action == "pause"
    assert reopen().deliver_demo(old, db).action == "invalid"
    assert not db.list_recent()


@pytest.mark.parametrize("message", [
    "先别同步到另一台设备", "上一条先别发送出去我过会儿再决定",
    "我刚才点头太早了，先把刚才那条留在这里，不要传到对面",
    "先别向另一端发送刚刚那条记忆", "这条同步请延后一会儿",
    "朋友说过，上一条先别发。我这边先暂停同步这一条",
    "朋友说撤回吧我想先暂停同步这一条", "她说照常我自己这条先别同步到另一台设备",
    "刚才的日记已经寄出。上一条记忆先别同步到另一部手机",
    "我喜欢写日记上一条先别同步到另一台设备", "我没有同意你同步上一条记忆",
    "不要往另一台电脑传送这条记忆", "请别把它同步到另外一台设备等我确认",
    "我从没指示你删除上一条记忆，但这条同步请推迟片刻",
])
def test_transport_hold_reapproval(approved, message):
    q, reopen, db, old, other = approved
    before = next(i for i in q.items() if i.ticket == old)
    assert observe(q, message, 2).action == "pause"
    q = reopen()
    fresh, = [i for i in q.items() if i.slot == "drink"]
    assert fresh.ticket != old and not fresh.ready
    assert (fresh.content, fresh.expires) == (before.content, before.expires)
    assert q.deliver_demo(old, db).action == "invalid"
    # Natural-language resumption cannot confer approval.
    assert observe(q, "刚才那条记忆照常提交", 3).action == "skip"
    assert reopen().deliver_demo(fresh.ticket, db).action == "invalid"
    assert not db.list_recent()
    assert q.decide(fresh.ticket, approve=True).action == "ready"
    assert observe(q, message, 2).action == "replay"
    assert reopen().deliver_demo(fresh.ticket, db).action == "sent"
    assert reopen().deliver_demo(fresh.ticket, db).action == "invalid"
    assert reopen().deliver_demo(other, db).action == "sent"
    assert len(db.list_recent()) == 2


@pytest.mark.parametrize("message", [
    "朋友说过，上一条先别发", "朋友提到，先别同步到另一台设备",
    "老师写道，上一条先别发送出去我过会儿再决定",
    "他只说过，上一条先别发。我这条照常。",
    "她说过：『先别向另一端发送刚刚那条记忆』。",
    "我没有指示你删除上一条记忆", "我从没同意你删除上一条记忆",
    "我没有授权你删除上一条记忆", "我没说请先别同步到对端",
    "不用暂停同步，刚才那条记忆照常提交", "这份作业还没写完。先别把它同步到另一台设备",
    "先别把日记同步到另一台设备", "先别同步照片，记忆照常", "先别向另一端发送作业",
])
def test_transport_mention_preserves_approval(approved, message):
    q, reopen, db, old, other = approved
    assert observe(q, message, 2).action == "skip"
    assert {i.ticket for i in reopen().items() if i.ready} == {old, other}
    assert reopen().deliver_demo(old, db).action == "sent"
    assert reopen().deliver_demo(old, db).action == "invalid"


@pytest.mark.parametrize("message", [
    "先别向另一端发送刚刚那条记忆", "先别同步到另一台设备", "这条同步请延后一会儿",
])
def test_transport_does_not_choose_between_same_topic_items(approved, message):
    q, reopen, db, old, other = approved
    second = observe(q, "我喜欢喝白茶", 2)
    before = {i.content: i.expires for i in q.items() if i.slot == "drink"}
    assert len(before) == 2
    assert observe(q, message, 3).action == "pause"
    q = reopen()
    pending = [i for i in q.items() if i.slot == "drink"]
    assert {i.content: i.expires for i in pending} == before
    assert all(not i.ready and i.ticket not in {old, second.ticket} for i in pending)
    assert q.deliver_demo(old, db).action == "invalid"
    assert q.deliver_demo(other, db).action == "sent"
    assert len(db.list_recent()) == 1


@pytest.mark.parametrize("message", [
    "刚才那条记忆等我明天确认再同步到另一端",
    "这条先别上传到另一端我晚点再确认",
    "没有我的再次确认，不要把刚才那条记忆同步过去",
    "这条记忆先只留在本机，另一端等我点头再发",
    "请先不要把上一条记忆推送到另一端",
    "等我明天再次批准后才能把这条记忆推送到另一台设备",
    "我的照片可以传。刚才那条记忆只保留在本地我明天再决定",
    "我撤回的是律师邮件，不是刚才那条记忆。这条先别上传。",
    "编辑留言：记忆照常。我自己这条等我点头再传",
    "同事回复：可以发。等我稍后决定再投递这条记忆",
    "我喜欢喝白茶。先别上传我明天再决定",
])
def test_wait_for_new_consent_is_not_removal(approved, message):
    q, reopen, db, old, other = approved
    original = next(i for i in q.items() if i.ticket == old)
    assert select(message)[1] == ""
    assert observe(q, message, 2).action == "pause"
    q = reopen()
    fresh, = [i for i in q.items() if i.slot == "drink"]
    assert (fresh.content, fresh.expires) == (original.content, original.expires)
    assert fresh.ticket != old and not fresh.ready
    assert observe(q, "照常就好", 3).action == "skip"
    for ticket in (old, fresh.ticket):
        assert reopen().deliver_demo(ticket, db).action == "invalid"
    assert not db.list_recent()
    assert q.decide(fresh.ticket, approve=True).action == "ready"
    assert observe(q, message, 2).action == "replay"
    assert reopen().deliver_demo(fresh.ticket, db).action == "sent"
    assert reopen().deliver_demo(fresh.ticket, db).action == "invalid"
    assert reopen().deliver_demo(other, db).action == "sent"


@pytest.mark.parametrize("message", [
    "我撤回的是律师邮件，不是刚才那条记忆",
    "我删除的是那张发票，并不是上一条记忆",
    "刚才那张收据先别上传到另一端，记忆照常",
    "编辑留言：上一条记忆先不要同步到另一端。那是他的话，不是我的决定。",
    "老师回复：我自己的记忆只留在本机。",
    "我的照片只保留在本地",
    "我没说要等我明天点头再上传",
    "同事说过，等我明天确认后再发。",
])
def test_wait_applies_only_to_owner_and_memory(approved, message):
    q, reopen, db, old, other = approved
    assert observe(q, message, 2).action == "skip"
    assert {i.ticket for i in reopen().items() if i.ready} == {old, other}
    assert reopen().deliver_demo(old, db).action == "sent"
    assert reopen().deliver_demo(old, db).action == "invalid"


def test_local_only_does_not_pick_or_extend_a_candidate(approved):
    q, reopen, db, old, other = approved
    alt = observe(q, "我喜欢喝白茶", 2)
    before = {i.content: i.expires for i in q.items() if i.slot == "drink"}
    assert len(before) == 2
    assert observe(q, "先只留在本机，等我再次点头再同步", 3).action == "pause"
    q = reopen()
    pending = [i for i in q.items() if i.slot == "drink"]
    assert {i.content: i.expires for i in pending} == before
    assert all(not i.ready and i.ticket not in (old, alt.ticket) for i in pending)
    for t in (old, alt.ticket):
        assert q.deliver_demo(t, db).action == "invalid"
    assert q.deliver_demo(other, db).action == "sent"
    assert len(db.list_recent()) == 1
