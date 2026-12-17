"""Isolated synthetic receipt recovery. No transport, disk receiver or fixed keys."""
import os
import secrets
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from threading import Barrier

import pytest

if os.name != "posix":
    pytest.skip("POSIX review lab", allow_module_level=True)
pytest.importorskip("cryptography")

from lmc5 import shiguang_receipts as receipts
from lmc5.shiguang import ShiguangStore
from lmc5.shiguang_queue import ReceiptCapacityError, ReviewQueue


@pytest.fixture
def lab(tmp_path):
    now = [1000]
    opts = dict(key=secrets.token_bytes(32), binding=secrets.token_bytes(16), clock=lambda: now[0])
    path = tmp_path / "queue"
    q = ReviewQueue.create(path, **opts)
    with ShiguangStore(":memory:") as db:
        db.init()
        yield q, lambda: ReviewQueue(path, **opts), db, now


def prepare(q, slot, *, approve=True, overnight=False):
    text = {"tea": "我喜欢喝绿茶", "color": "我喜欢绿色", "food": "我喜欢吃苹果"}[slot]
    result = q.observe(source="operit", role="user", turn_id=slot, slot=slot, text=text)
    assert result.action == "review"
    if approve:
        decision = q.decide(result.ticket, approve=True, hold_overnight=overnight)
        assert decision.action == "ready"
    return next(i for i in q.items() if i.slot == slot)


def fail(*args, **kwargs):
    raise OSError("synthetic interruption")


def fresh(before, after):
    assert before.ticket != after.ticket
    assert not after.ready and not after.uncertain
    assert after.expires == before.expires
    assert (after.slot, after.content, after.base_id) == (before.slot, before.content, before.base_id)


def snapshot(q, db):
    files = (q._path, q._guard.path, q._policy.path, q._receipts.data.path, q._receipts.head.path)
    return tuple(sha256(f.read_bytes()).digest() for f in files), db.conn.total_changes


@pytest.mark.parametrize("overnight", [False, True])
def test_full_rotates_only_refused_ticket_and_pins_expiry(lab, monkeypatch, overnight):
    q, reopen, db, now = lab
    a = prepare(q, "tea")
    assert q.deliver_demo(a.ticket, db).action == "sent"
    b = prepare(q, "color", overnight=overnight)
    c = prepare(q, "food")
    now[0] += 400
    before = q._receipts.data.path.read_bytes(), db.conn.total_changes
    with monkeypatch.context() as patch:
        patch.setattr(receipts, "MAX_ENTRIES", 1)
        patch.setattr(db, "write_fact", fail)
        with pytest.raises(ReceiptCapacityError) as error:
            q.deliver_demo(b.ticket, db)
        assert isinstance(error.value, OverflowError) and error.value.code == "receipt_full"
        assert b.ticket not in str(error.value) and b.content not in str(error.value)
        q = reopen()
        items = {i.slot: i for i in q.items()}
        fresh(b, items["color"])
        assert items["food"] == c
        assert q.check_receipt(a.ticket, db).action == "delivered"
        assert q.check_receipt(b.ticket, db).action == "uncertain"
        assert before == (q._receipts.data.path.read_bytes(), db.conn.total_changes)
    new = items["color"].ticket
    assert q.decide(b.ticket, approve=True).action == "invalid"
    for t in (b.ticket, new):
        assert q.deliver_demo(t, db).action == "invalid"
    assert q.decide(new, approve=True, hold_overnight=True).action == "ready"
    assert next(i for i in reopen().items() if i.slot == "color").expires == b.expires
    assert q.deliver_demo(new, db).action == "sent"
    assert q.deliver_demo(new, db).action == "invalid"
    assert len(db.list_recent()) == 2


@pytest.mark.parametrize("fault", ["seal", "publish", "reserve"])
def test_preflight_fault_does_not_claim_durable_capacity_result(lab, monkeypatch, fault):
    q, reopen, db, now = lab
    item = prepare(q, "tea")
    with monkeypatch.context() as patch:
        if fault == "reserve":
            patch.setattr(q._receipts.data, "store", fail)
        else:
            patch.setattr(receipts, "MAX_ENTRIES", 0)
            if fault == "seal":
                patch.setattr(q, "_seal", fail)
            else:
                patch.setattr(q._guard, "publish", fail)
        with pytest.raises(OSError):
            q.deliver_demo(item.ticket, db)
    now[0] += 100
    q = reopen()
    candidate, = q.items()
    fresh(item, candidate)
    assert [n.code for n in q.last_recovery] == ["rekeyed"]
    assert q.deliver_demo(item.ticket, db).action == "invalid"
    now[0] = item.expires
    assert not q.items()
    assert [n.code for n in q.last_recovery] == ["expired"]
    assert not db.list_recent()


def test_mixed_repeated_interruptions_preserve_first_dispatch(lab, monkeypatch):
    q, reopen, db, now = lab
    a = prepare(q, "tea")
    b = prepare(q, "color")
    c = prepare(q, "food", approve=False)
    with monkeypatch.context() as patch:
        patch.setattr(q, "_seal", fail)
        with pytest.raises(OSError):
            q.deliver_demo(a.ticket, db)
        first = q._guard.path.read_bytes()
        now[0] += 300
        patch.setattr(db, "write_fact", lambda **kw: pytest.fail("unexpected retry"))
        for ticket in (b.ticket, None, c.ticket, a.ticket, b.ticket):
            with pytest.raises(OSError):
                q.items() if ticket is None else q.deliver_demo(ticket, db)
            assert q._guard.path.read_bytes() == first
    q = reopen()
    items = {i.slot: i for i in q.items()}
    assert {n.slot: n.code for n in q.last_recovery} == {
        "tea": "pending", "color": "rekeyed", "food": "rekeyed"}
    fresh(b, items["color"])
    fresh(c, items["food"])
    assert not items["tea"].ready and items["tea"].uncertain
    assert q.check_receipt(a.ticket, db, for_withdrawal=True).action == "deletion_required"
    assert q.decide(a.ticket, approve=True).action == "invalid"
    assert q.deliver_demo(a.ticket, db).action == "reconciled"
    for t in (a.ticket, b.ticket, c.ticket, items["color"].ticket):
        assert q.deliver_demo(t, db).action == "invalid"
    assert len(db.list_recent()) == 1
    assert q.decide(items["color"].ticket, approve=True).action == "ready"
    assert q.deliver_demo(items["color"].ticket, db).action == "sent"
    assert len(db.list_recent()) == 2


def test_dispatch_without_evidence_cannot_become_a_new_proposal(lab, monkeypatch):
    q, reopen, db, _ = lab
    a = prepare(q, "tea")
    b = prepare(q, "color")
    with monkeypatch.context() as patch:
        patch.setattr(q, "_seal", fail)
        with pytest.raises(OSError):
            q.deliver_demo(a.ticket, db)
        # Simulate loss of BOTH local receipt files, preserving the dispatch marker.
        q._receipts.save({})
        with pytest.raises(OSError):
            q.deliver_demo(b.ticket, db)
    q = reopen()
    candidate, = q.items()
    fresh(b, candidate)
    assert {n.slot: n.code for n in q.last_recovery} == {
        "tea": "missing_proof", "color": "rekeyed"}
    assert q.check_receipt(a.ticket, db).action == "uncertain"
    assert q.deliver_demo(a.ticket, db).action == "invalid"
    assert len(db.list_recent()) == 1


@pytest.mark.parametrize("cause", ["withdraw", "rewind", "damaged_marker"])
def test_fail_closed_even_after_second_failed_send(lab, monkeypatch, cause):
    q, reopen, db, now = lab
    a = prepare(q, "tea")
    b = prepare(q, "color")
    with monkeypatch.context() as patch:
        patch.setattr(q, "_seal", fail)
        with pytest.raises(OSError):
            if cause == "withdraw":
                q.withdraw("tea")
            elif cause == "rewind":
                now[0] -= 1
                q.items()
            else:
                q._guard.path.write_bytes(b"P" + bytes(32))
                q.items()
        now[0] = 1001
        with pytest.raises(OSError):
            q.deliver_demo(b.ticket, db)
    q = reopen()
    assert not q.items()
    code = "mutation_interrupted" if cause == "withdraw" else "unsafe_snapshot"
    assert [n.code for n in q.last_recovery] == [code, code]
    assert q.deliver_demo(a.ticket, db).action == "invalid"
    assert not db.list_recent()


@pytest.mark.parametrize("status", ["delivered", "pending", "withdrawn", "not_sent"])
def test_read_floor_is_local_and_does_not_publish_cleanup(lab, monkeypatch, status):
    q, reopen, db, now = lab
    a = prepare(q, "tea")
    if status == "pending":
        with monkeypatch.context() as patch:
            patch.setattr(q, "_seal", fail)
            with pytest.raises(OSError):
                q.deliver_demo(a.ticket, db)
    elif status == "withdrawn":
        assert q.cancel(a.ticket).action == "rejected"
    elif status == "not_sent":
        now[0] = a.expires
        assert not q.items()
    else:
        assert q.deliver_demo(a.ticket, db).action == "sent"
    before = snapshot(q, db)
    visible = "delivered" if status == "pending" else status
    now[0] += receipts.RETENTION - 1
    assert q.check_receipt(a.ticket, db).action == visible
    now[0] += 1
    assert q.check_receipt(a.ticket, db).action == "uncertain"
    now[0] -= 1
    assert q.check_receipt(a.ticket, db, for_withdrawal=True).action == "uncertain"
    assert reopen().check_receipt(a.ticket, db).action == visible
    assert snapshot(q, db) == before
    if status == "pending":
        assert q.deliver_demo(a.ticket, db).action == "uncertain"
    now[0] += 1
    q.items()
    now[0] -= 1
    assert reopen().check_receipt(a.ticket, db).action == "uncertain"
    assert reopen().deliver_demo(a.ticket, db).action == "invalid"
    assert db.conn.total_changes == before[1]


def test_full_racing_duplicate_has_one_rotation(lab, monkeypatch):
    q, reopen, db, _ = lab
    a = prepare(q, "tea")
    assert q.deliver_demo(a.ticket, db).action == "sent"
    b = prepare(q, "color")
    monkeypatch.setattr(receipts, "MAX_ENTRIES", 1)
    start = Barrier(2, timeout=10)

    def send(_):
        with ShiguangStore(":memory:") as receiver:
            receiver.init()
            start.wait()
            try:
                status = reopen().deliver_demo(b.ticket, receiver).action
            except ReceiptCapacityError as exc:
                status = exc.code
            assert not receiver.list_recent()
            return status

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(send, range(2))) == ["invalid", "receipt_full"]
    item, = q.items()
    fresh(b, item)
    assert q.check_receipt(a.ticket, db).action == "delivered"
    assert len(db.list_recent()) == 1


def test_dispatch_checkpoint_failure_never_retries_reserved_ticket(lab, monkeypatch):
    q, reopen, db, _ = lab
    a = prepare(q, "tea")
    b = prepare(q, "color")
    monkeypatch.setattr(q._guard, "dispatch", fail)
    monkeypatch.setattr(db, "write_fact", lambda **kw: pytest.fail("unexpected write"))
    with pytest.raises(OSError):
        q.deliver_demo(a.ticket, db)
    q = reopen()
    items = {i.slot: i for i in q.items()}
    fresh(b, items["color"])
    assert items["tea"].uncertain and not items["tea"].ready
    assert q.decide(a.ticket, approve=True).action == "invalid"
    assert q.deliver_demo(a.ticket, db).action == "uncertain"
    assert not db.list_recent()


def test_interrupted_withdrawal_overrides_earlier_send_recovery(lab, monkeypatch):
    q, reopen, db, _ = lab
    a = prepare(q, "tea")
    b = prepare(q, "color")
    monkeypatch.setattr(q, "_seal", fail)
    with pytest.raises(OSError):
        q.deliver_demo(a.ticket, db)
    with pytest.raises(OSError):
        q.withdraw("color")
    q = reopen()
    item, = q.items()
    assert item.slot == "tea" and item.uncertain
    assert {n.slot: n.code for n in q.last_recovery}["color"] == "mutation_interrupted"
    assert q.deliver_demo(b.ticket, db).action == "invalid"
    assert q.check_receipt(a.ticket, db).action == "delivered"
    assert len(db.list_recent()) == 1
