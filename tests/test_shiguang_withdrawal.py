"""Offline withdrawal acceptance. All database writes target synthetic memory."""
import os
import secrets
import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

if os.name != "posix" or sys.version_info < (3, 11):
    pytest.skip("POSIX review lab", allow_module_level=True)
pytest.importorskip("cryptography")
from lmc5.shiguang import ShiguangStore
from lmc5.shiguang_queue import ReviewQueue
from lmc5.shiguang_selection import SelectionLab, select


@pytest.fixture
def lab(tmp_path):
    now = [1000]
    opts = dict(key=secrets.token_bytes(32), binding=secrets.token_bytes(16),
                clock=lambda: now[0])
    folder = tmp_path / "trial"
    queue = ReviewQueue.create(folder, **opts)
    with ShiguangStore(":memory:") as db:
        db.init()
        yield queue, db, lambda: ReviewQueue(folder, **opts), now


def say(q, text="我喜欢喝红茶", *, source="operit", slot="drink", eid=None, **meta):
    return q.observe(role="user", source=source, turn_id=eid or secrets.token_hex(8),
                     text=text, slot=slot, **meta)


def approve(q, item):
    assert item.action == "review"
    assert q.decide(item.ticket, approve=True).action == "ready"
    return item.ticket


def once(q, db, ticket):
    assert q.deliver_demo(ticket, db).action == "sent"
    assert q.deliver_demo(ticket, db).action == "invalid"


@pytest.mark.parametrize("phrase", [
    "刚才那条取消吧", "前面那句不要了", "请把上一条从待审里拿掉", "取消上一条",
    "刚才那条，取消吧。", "我改变主意了，那句不要了", "取消我刚才的批准",
    "我想把刚才的那条从待审核列表中移除", "上一条的审批取消吧", "刚才那条我不要了",
    "请把刚才那一条撤销", "我刚才的那条消息就当没说过", "请从待审列表里移除上一条",
])
@pytest.mark.parametrize("ordered", [False, True])
def test_withdraw_one_then_allow_a_new_decision(lab, phrase, ordered):
    q, db, reopen, _ = lab
    old = approve(q, say(q, sequence=1 if ordered else None))
    other = approve(q, say(q, "我喜欢蓝色", slot="color"))
    assert say(q, phrase, source="chatgpt", sequence=2 if ordered else None).action == "retract"
    q = reopen()
    assert q.deliver_demo(old, db).action == "invalid"
    assert q.decide(old, approve=True).action == "invalid"
    assert db.current_fact("lab.drink") is None
    assert [p.ticket for p in q.items()] == [other]
    once(q, db, other)
    once(q, db, approve(q, say(q, "我喜欢喝绿茶", sequence=3 if ordered else None)))
    assert db.current_fact("lab.drink").content == "我喜欢喝绿茶"
    with SelectionLab() as memory:
        old = say(memory).ticket
        assert say(memory, phrase).action == "retract"
        assert not memory.pending()
        assert memory.decide(old, approve=True).action == "invalid"


@pytest.mark.parametrize("phrase", [
    "算了，不用管了。", "算了", "这条先算了吧", "不用管了", "取消吧",
    "刚才那条取消吗？", "如果我取消上一条呢", "第一条不要了", "你说的那条不要了",
    "朋友说：“刚才那条取消吧。”但我也想取消上一条。",
    "朋友说：“别记他的茶单。”前面那句不要了。", "刚才那条“取消吧",
    "我没有要取消上一条，但现在请把上一条从待审里拿掉。",
])
@pytest.mark.parametrize("ordered", [False, True])
def test_ambiguous_requires_fresh_review_not_mute(lab, phrase, ordered):
    q, db, reopen, now = lab
    old = approve(q, say(q, sequence=1 if ordered else None))
    now[0] += 100
    meta = dict(eid="ambiguous", sequence=2 if ordered else None)
    assert say(q, phrase, **meta).action == "pause"
    q = reopen()
    assert q.deliver_demo(old, db).action == "invalid"
    p, = q.items()
    assert p.ticket != old and not p.ready and p.expires == 1900
    assert q.deliver_demo(p.ticket, db).action == "invalid"
    assert not db.list_recent()
    assert q.decide(p.ticket, approve=True).action == "ready"
    assert say(q, phrase, **meta).action == "replay"
    once(q, db, p.ticket)


@pytest.mark.parametrize("phrase", [
    "我今天真开心", "她说，算了，不用管了。", "朋友说，刚才那条取消吧。",
    "同学说：“前面那句不要了。”", "老师说「她说‘刚才那条取消吧’。」",
    "我没说前面那句不要了", "我不想让你取消刚才那条", "刚才那条不用取消",
    "我没说要把上一条从待审里拿掉", "别取消上一条", "不是让你取消上一条",
    "我没有说刚才那条，取消吧", "我取消了明天的会议", "我取消上一条订单",
    "我算了三次", "取消今天的闹钟", "我说的是“刚才那条取消吧”这句话",
])
def test_unrelated_report_or_denial_keeps_valid_approval(lab, phrase):
    q, db, _, _ = lab
    old = approve(q, say(q))
    assert say(q, phrase).action == "skip"
    once(q, db, old)


@pytest.mark.parametrize("text", [
    "我喜欢喝绿茶。算了，不用管了。", "我喜欢喝绿茶，还是算了吧。",
    "我喜欢喝绿茶。前面那句不要了。", "我喜欢喝绿茶。请把上一条从待审里拿掉。",
    "算了，不用管了。我喜欢喝红茶。", "我喜欢喝红茶。刚才那条取消吧。",
])
def test_change_of_mind_in_same_turn_does_not_save_prefix(lab, text):
    q, _, _, _ = lab
    assert select(text)[1] == ""
    say(q, text)
    assert not q.items()
    with SelectionLab() as memory:
        memory.allow_new_preference("drink", True)
        say(memory, text)
        assert not memory.pending() and not memory.history("drink")
        assert say(memory).action == "review"


def test_choose_ticket_after_multiple_candidates(lab):
    q, db, _, _ = lab
    a = say(q)
    b = say(q, "我喜欢喝绿茶")
    assert say(q, "刚才那条取消吧", eid="stop").action == "pause"
    assert len(q.items()) == 2
    for p in q.items():
        assert not p.ready and p.ticket not in (a.ticket, b.ticket)
        if "红茶" in p.content:
            assert q.cancel(p.ticket).action == "rejected"
    assert say(q, "刚才那条取消吧", eid="stop").action == "replay"
    remaining, = q.items()
    assert remaining.content == "我喜欢喝绿茶"
    assert q.decide(remaining.ticket, approve=True).action == "ready"
    once(q, db, remaining.ticket)


def test_cancel_ticket_reopen_and_restore(lab):
    q, db, reopen, _ = lab
    old = approve(q, say(q))
    snapshot = q._path.read_bytes()
    assert q.cancel(old).action == "rejected"
    assert q.cancel(old).action == "invalid"
    q._path.write_bytes(snapshot)
    q = reopen()
    assert not q.items() and q.deliver_demo(old, db).action == "invalid"
    new = approve(q, say(q))
    assert new != old
    once(q, db, new)
    assert q.cancel(new).action == "invalid"
    assert len(db.list_recent()) == 1


def test_cancel_expired_and_invalid(lab):
    q, db, _, now = lab
    with SelectionLab(clock=lambda: now[0]) as memory:
        p = say(memory)
        old = approve(q, say(q))
        now[0] += 900
        assert memory.cancel(p.ticket).action == q.cancel(old).action == "invalid"
        assert q.cancel(None).action == "invalid"
        assert not db.list_recent()


def test_cancel_must_not_claim_success_after_uncertain_commit(lab, monkeypatch):
    q, db, reopen, _ = lab
    old = approve(q, say(q))

    def fail(_):
        raise OSError("simulated missing receipt")

    with monkeypatch.context() as patch:
        patch.setattr(q, "_seal", fail)
        with pytest.raises(OSError):
            q.deliver_demo(old, db)
    q = reopen()
    assert q.cancel(old).action == "uncertain"
    assert say(q, "前面那句不要了").action == "uncertain"
    assert q.deliver_demo(old, db).action == "reconciled"
    assert len(db.list_recent()) == 1


def test_cancel_and_send_serialize(lab):
    q, _, reopen, _ = lab
    old = approve(q, say(q))
    gate = Barrier(2, timeout=5)

    def cancel():
        gate.wait()
        return reopen().cancel(old).action

    def send():
        with ShiguangStore(":memory:") as db:
            db.init()
            gate.wait()
            return reopen().deliver_demo(old, db).action, len(db.list_recent())

    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = pool.submit(cancel)
        sent, count = pool.submit(send).result()
        assert (pending.result(), sent, count) in {
            ("rejected", "invalid", 0), ("invalid", "sent", 1)}
    assert not q.items()


@pytest.mark.parametrize("phrase", ["撤回上一条", "那句收回", "请删除前面那条", "刚才那条取消吧"])
def test_no_text_selects_between_competing_tickets(lab, phrase):
    q, _, _, _ = lab
    with SelectionLab() as session:
        for target in (q, session):
            original = {say(target).ticket, say(target, "我喜欢喝白茶").ticket}
            assert say(target, phrase, eid="which").action == "pause"
            current = target.items if target is q else session.pending
            tickets = {p.ticket for p in current()}
            assert len(tickets) == 2 and not original.intersection(tickets)
            assert target.cancel(next(iter(tickets))).action == "rejected"
            assert say(target, phrase, eid="which").action == "replay"
            assert len(current()) == 1


@pytest.mark.parametrize("phrase", ["刚才那条取消吧", "算了，不用管了。", "别记了"])
def test_replayed_control_does_not_remove_next_offer(lab, phrase):
    q, _, _, _ = lab
    with SelectionLab() as session:
        for target in (q, session):
            previous = say(target)
            assert say(target, phrase, eid="ctrl").action in {"veto", "retract", "pause"}
            assert target.decide(previous.ticket, approve=True).action == "invalid"
            fresh = say(target, "我喜欢喝白茶")
            assert say(target, phrase, eid="ctrl").action == "replay"
            assert target.decide(fresh.ticket, approve=True).action in {"ready", "saved"}


def test_unordered_withdrawal_after_sequenced_offer_is_conservative(lab):
    q, db, _, _ = lab
    old = approve(q, say(q, sequence=10))
    assert say(q, "刚才那条取消吧", sequence=9).action == "stale"
    assert say(q, "刚才那条取消吧", eid="stop").action == "pause"
    assert q.deliver_demo(old, db).action == "invalid"
    assert say(q, "刚才那条取消吧", eid="stop", sequence=11).action == "retract"
    assert not q.items()
    once(q, db, approve(q, say(q, "我喜欢喝白茶", sequence=12)))
