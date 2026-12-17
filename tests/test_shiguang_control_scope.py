"""Developer probes for scope and delivery state. No live transport."""
import secrets

import pytest

pytest.importorskip("cryptography")
from lmc5.shiguang import ShiguangStore
from lmc5.shiguang_queue import ReviewQueue
from lmc5.shiguang_selection import select


@pytest.fixture
def case(tmp_path):
    opts = dict(key=secrets.token_bytes(32), binding=secrets.token_bytes(16), clock=lambda: 10)
    folder = tmp_path / "demo"
    q = ReviewQueue.create(folder, **opts)
    with ShiguangStore(":memory:") as db:
        db.init()
        yield q, lambda: ReviewQueue(folder, **opts), db


def turn(q, text, eid, seq=None, slot="drink"):
    return q.observe(source="chatgpt", role="user", slot=slot, text=text,
                     turn_id=eid, sequence=seq)


def ready(q, seq=None):
    t = turn(q, "我喜欢喝绿茶", "offer", seq).ticket
    assert q.decide(t, approve=True).action == "ready"
    return t


@pytest.mark.parametrize("text", [
    "把这条退回待审核列表。", "请把它搁一搁。", "上一条暂时不要提交到记忆库。",
    "先别投递上一条。", "把那条缓一缓吧。", "先不取消这条，但先别提交。",
    "她说上一条取消吧，我现在想先搁一搁。", "说明书里有一行：取消上一条。但我先不提交。",
    "我撤回了给朋友的邮件。不过上一条请暂缓投递。", "先别提交但不要撤回。",
    "我没有说要取消上一条，现在请退回待审。", "第二条先去掉。",
])
@pytest.mark.parametrize("ordered", [True, False])
def test_hold_rotates_without_losing_content(case, text, ordered):
    q, reopen, db = case
    old = ready(q, 1 if ordered else None)
    before, = q.items()
    seq = 2 if ordered else None
    assert turn(q, text, "hold", seq).action == "pause"
    q = reopen()
    new, = q.items()
    assert new.ticket != old and not new.ready
    assert (new.content, new.expires) == (before.content, before.expires)
    assert q.deliver_demo(old, db).action == "invalid"
    assert q.deliver_demo(new.ticket, db).action == "invalid"
    assert not db.list_recent()
    assert q.decide(new.ticket, approve=True).action == "ready"
    assert turn(q, text, "hold", seq).action == "replay"
    assert reopen().deliver_demo(new.ticket, db).action == "sent"
    assert reopen().deliver_demo(new.ticket, db).action == "invalid"
    assert len(db.list_recent()) == 1


@pytest.mark.parametrize("text", [
    "她撤回了上一条。", "同事说，先别提交。", "文档中写着：第二条先去掉。",
    "书里的例句是：退回待审。", "角色说『先把它搁一搁。』",
    "我把给同事的邀请撤回了。", "我刚撤回了寄给朋友的邮件。", "作业先别提交。",
    "我不撤回这条。", "我先不撤回上一条。", "我没说要先别提交。",
    "我没有说要把上一条退回待审。", "不用退回待审。", "我不打算把它搁一搁。",
])
def test_preserve_exact_ticket(case, text):
    q, reopen, db = case
    old = ready(q)
    assert turn(q, text, "reported").action == "skip"
    item, = reopen().items()
    assert item.ticket == old and item.ready
    assert reopen().deliver_demo(old, db).action == "sent"


@pytest.mark.parametrize("text", [
    "先别提交。我喜欢喝红茶。", "我喜欢喝红茶，先把它放一放。",
    "我喜欢喝红茶。上一条退回待审。", "我喜欢喝红茶；别提交上一条。",
])
def test_no_excerpt_in_either_direction(text):
    choice, excerpt = select(text)
    assert choice.action == "pause" and not excerpt
    assert select(text, role="assistant")[0].action == "skip"


def test_position_is_not_a_ticket(case):
    q, reopen, _ = case
    a = turn(q, "我喜欢喝红茶", "a")
    b = turn(q, "我喜欢喝白茶", "b")
    c = turn(q, "我喜欢蓝色", "c", slot="color")
    assert turn(q, "请先去掉第２条。", "n").action == "pause"
    items = reopen().items()
    assert len(items) == 3
    assert {i.ticket for i in items}.isdisjoint({a.ticket, b.ticket})
    assert {i.ticket for i in items if i.slot == "color"} == {c.ticket}


def test_hold_after_interrupted_delivery_requires_receipt(case, monkeypatch):
    q, reopen, db = case
    ticket = ready(q)

    def interrupt(_):
        raise OSError("fixture")

    monkeypatch.setattr(q, "_seal", interrupt)
    with pytest.raises(OSError):
        q.deliver_demo(ticket, db)
    q = reopen()
    assert turn(q, "这条先别提交。", "hold").action == "uncertain"
    assert q.cancel(ticket).action == "uncertain"
    with ShiguangStore(":memory:") as other:
        other.init()
        assert q.deliver_demo(ticket, other).action == "uncertain"
        assert not other.list_recent()
    assert reopen().deliver_demo(ticket, db).action == "reconciled"
    assert len(db.list_recent()) == 1


def test_retract_is_not_receiver_deletion(case):
    q, _, db = case
    ticket = ready(q)
    assert q.deliver_demo(ticket, db).action == "sent"
    result = turn(q, "取消上一条。", "late")
    assert result.action == "retract" and "另走删除" in result.reason
    assert q.cancel(ticket).action == "invalid"
    assert len(db.list_recent()) == 1


@pytest.mark.parametrize("text,action", [
    ("先不要把它提交。", "pause"),
    ("我不想让你提交上一条。", "pause"),
    ("先别提交。别记了。", "veto"),
    ("第二条不要了。", "pause"),
    ("第二条先别去掉。", "skip"),
    ("不要去掉第二句。", "skip"),
    ("她撤回了上一条，但请先别把这条提交。", "pause"),
])
def test_operation_and_negation(text, action):
    result, excerpt = select(text)
    assert result.action == action and not excerpt
