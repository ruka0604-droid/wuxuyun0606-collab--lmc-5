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
