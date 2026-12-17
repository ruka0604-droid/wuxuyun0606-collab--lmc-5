"""V0.5.7 synthetic receipt contracts. No external clients or disk receivers."""
import os
import secrets
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from hashlib import sha256
from threading import Barrier

import pytest

if os.name != "posix":
    pytest.skip("POSIX review lab", allow_module_level=True)
pytest.importorskip("cryptography")

from lmc5 import shiguang_receipts as receipts
from lmc5.shiguang import ShiguangStore
from lmc5.shiguang_queue import ReviewQueue


@contextmanager
def receiver():
    with ShiguangStore(":memory:") as db:
        db.init()
        yield db


@pytest.fixture
def lab(tmp_path):
    now = [1000]
    opts = dict(key=secrets.token_bytes(32), binding=secrets.token_bytes(16), clock=lambda: now[0])
    path = tmp_path / "demo"
    q = ReviewQueue.create(path, **opts)
    with receiver() as db:
        yield q, lambda: ReviewQueue(path, **opts), db, now


def ready(q, slot="drink", base=None):
    text = "我喜欢喝红茶" if slot == "drink" else "我喜欢蓝色"
    result = q.observe(role="user", source="operit", slot=slot, text=text,
                       turn_id=secrets.token_hex(8), base_id=base)
    assert result.action == "review"
    assert q.decide(result.ticket, approve=True).action == "ready"
    return result.ticket


def counts(db):
    return tuple(db.conn.execute(f"SELECT COUNT(*) FROM main.{table}").fetchone()[0]
                 for table in ("memories", "shiguang_requests", "demo_proofs"))


def files(q):
    return tuple(sha256(path.read_bytes()).digest() for path in (
        q._path, q._guard.path, q._policy.path, q._receipts.data.path, q._receipts.head.path)
        if path.exists())


def check(q, t, db, action, *, withdrawal=False):
    before = files(q), counts(db), db.conn.total_changes
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(db, "write_fact", forbidden)
        patch.setattr(q, "_edit", forbidden)
        for _ in range(2):
            reply = q.check_receipt(t, db, for_withdrawal=withdrawal)
            assert reply.action == action
            assert before == (files(q), counts(db), db.conn.total_changes)
    return reply.version


def forbidden(*args, **kwargs):
    pytest.fail("unexpected mutation or retry")


def fault(*args, **kwargs):
    raise OSError("synthetic interruption")


def interrupt(q, db, t, point="seal"):
    original = db.write_fact

    def lost_reply(**data):
        original(**data)
        fault()

    with pytest.MonkeyPatch.context() as patch:
        if point == "before":
            patch.setattr(db, "write_fact", fault)
        elif point == "ack":
            patch.setattr(db, "write_fact", lost_reply)
        elif point == "publish":
            patch.setattr(q._guard, "publish", fault)
        elif point == "policy":
            patch.setattr(q._policy, "save", fault)
        elif point == "seal":
            patch.setattr(q, "_seal", fault)
        else:
            raise AssertionError("unknown injection point")
        with pytest.raises(OSError, match="synthetic interruption"):
            q.deliver_demo(t, db)


@pytest.mark.parametrize("point", ["before", "ack", "seal", "policy", "publish"])
def test_cut_points(lab, point):
    q, reopen, db, _ = lab
    t = ready(q)
    interrupt(q, db, t, point)
    committed = point != "before"
    assert counts(db) == ((1, 1, 1) if committed else (0, 0, 0))
    status = "delivered" if committed else "uncertain"
    version = check(reopen(), t, db, status)
    assert version == (1 if committed else None)
    if point == "policy":
        with pytest.raises(ValueError, match="isolate queue"):
            reopen().deliver_demo(t, db)
    else:
        assert reopen().cancel(t).action == "uncertain"
        assert reopen().decide(t, approve=True).action == "invalid"
        db.write_fact = forbidden
        result = reopen().deliver_demo(t, db)
        assert result.action == ("reconciled" if committed else "uncertain")
        assert result.version == version
        assert q.deliver_demo(t, db).action == ("invalid" if committed else "uncertain")
    assert check(reopen(), t, db, status) == version


@pytest.mark.parametrize("mode", ["expires", "rewind", "withdraw", "restore", "second"])
def test_candidate_lifetime_is_independent(lab, mode):
    q, reopen, db, now = lab
    before = q._path.read_bytes()
    t = ready(q)
    interrupt(q, db, t)
    if mode == "second":
        q._seal = fault
        with pytest.raises(OSError):
            q.items()
    else:
        assert reopen().cancel(t).action == "uncertain"
    if mode == "expires":
        now[0] += 900
    elif mode == "rewind":
        now[0] -= 1
    elif mode == "withdraw":
        assert reopen().withdraw("drink").action == "veto"
    elif mode == "restore":
        q._path.write_bytes(before)
    q = reopen()
    if mode != "second":
        assert not q.items()
    assert q.cancel(t).action == "uncertain"
    assert check(q, t, db, "delivered") == 1
    assert check(q, t, db, "deletion_required", withdrawal=True) == 1
    assert q.deliver_demo(t, db).action == "reconciled"
    assert q.deliver_demo(t, db).action == "invalid"
    assert not q.items()
    assert check(reopen(), t, db, "delivered") == 1
    assert counts(db) == (1, 1, 1)


@pytest.mark.parametrize("mode", ["empty", "same", "different", "clone"])
def test_wrong_receiver_never_proves_delivery(lab, mode):
    q, reopen, db, _ = lab
    t = ready(q)
    item, = q.items()
    interrupt(q, db, t, "ack")
    with receiver() as other:
        if mode == "clone":
            db.conn.backup(other.conn)
        elif mode != "empty":
            other.write_fact(request_id=receipts.request_id(t), source=item.source,
                             fact_key="lab.drink", base_id=None, thread=item.category,
                             title=item.title, content=item.content if mode == "same" else "我喜欢喝白茶")
        current = counts(other)
        check(reopen(), t, other, "uncertain")
        assert reopen().deliver_demo(t, other).action == "uncertain"
        assert current == counts(other)
    assert check(reopen(), t, db, "delivered") == 1
    assert reopen().deliver_demo(t, db).action == "reconciled"
    assert counts(db) == (1, 1, 1)


@pytest.mark.parametrize("damage", ["generation", "mapping", "row", "digest", "proof", "missing", "rollback"])
def test_inconsistent_or_rolled_back_evidence(lab, damage):
    q, reopen, db, _ = lab
    t = ready(q)
    interrupt(q, db, t, "ack")
    with receiver() as snap:
        db.conn.backup(snap.conn)
        manual(db)
        if damage == "rollback":
            snap.conn.backup(db.conn)
        else:
            sql = {
                "generation": "UPDATE demo_generation SET id='other'",
                "mapping": "UPDATE shiguang_requests SET memory_id=2",
                "row": "UPDATE memories SET title='changed' WHERE id=1",
                "digest": "UPDATE shiguang_requests SET payload_hash='mismatch'",
                "proof": "UPDATE demo_proofs SET mac=zeroblob(32)",
                "missing": "DELETE FROM shiguang_requests",
            }
            with db.conn:
                db.conn.execute(sql[damage])
        before = counts(db)
        check(reopen(), t, db, "uncertain")
        assert reopen().deliver_demo(t, db).action == "uncertain"
        assert counts(db) == before
        assert reopen().cancel(t).action == "uncertain"


def manual(db):
    return db.write_fact(request_id="fixture", source="chatgpt", fact_key="lab.drink",
                         base_id=1, title="偏好", content="我喜欢喝白茶")


def test_history_noop_and_conflict(lab):
    q, reopen, db, _ = lab
    first = ready(q)
    assert q.deliver_demo(first, db).action == "sent"
    same = ready(q, base=1)
    assert q.deliver_demo(same, db).version == 1
    stale = ready(q, base=1)
    manual(db)
    assert q.deliver_demo(stale, db).action == "conflict"
    check(q, stale, db, "not_sent")
    for t in (first, same):
        assert check(reopen(), t, db, "delivered") == 1
        assert q.cancel(t).action == "invalid"
        assert check(q, t, db, "deletion_required", withdrawal=True) == 1
        assert q.deliver_demo(t, db).action == "invalid"
    assert db.current_fact("lab.drink").id == 2
    assert counts(db) == (2, 3, 2)


@pytest.mark.parametrize("operation", ["cancel", "withdraw", "timeout"])
def test_definitive_negative_outcomes(lab, operation):
    q, reopen, db, now = lab
    t = ready(q)
    check(q, t, db, "uncertain")
    assert q.items()[0].ready
    if operation == "cancel":
        assert q.cancel(t).action == "rejected"
    elif operation == "withdraw":
        q.withdraw("drink")
    else:
        now[0] += 900
    assert q.deliver_demo(t, db).action == "invalid"
    check(reopen(), t, db, "not_sent" if operation == "timeout" else "withdrawn")
    check(q, secrets.token_hex(16), db, "uncertain")
    assert counts(db) == (0, 0, 0)


def test_reservation_before_send_and_atomic_proof(lab):
    q, reopen, db, _ = lab
    t = ready(q)
    original = db.write_fact

    def observe(**data):
        assert reopen()._receipts.open(1000).get(t)["status"] == "pending"
        return original(**data)

    db.write_fact = observe
    db.conn.execute("""CREATE TRIGGER stop_proof BEFORE INSERT ON demo_proofs
                       BEGIN SELECT RAISE(ABORT, 'injected'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="injected"):
        q.deliver_demo(t, db)
    assert counts(db) == (0, 0, 0)
    check(reopen(), t, db, "uncertain")
    db.write_fact = forbidden
    assert reopen().deliver_demo(t, db).action == "uncertain"


@pytest.mark.parametrize("file", ["data", "head"])
def test_failed_reservation_never_writes(lab, file):
    q, reopen, db, _ = lab
    t = ready(q)
    getattr(q._receipts, file).store = fault
    db.write_fact = forbidden
    with pytest.raises(OSError):
        q.deliver_demo(t, db)
    assert counts(db) == (0, 0, 0)
    if file == "head":
        check(reopen(), t, db, "isolated")
        with pytest.raises(ValueError, match="isolate"):
            reopen().deliver_demo(t, db)
    else:
        assert reopen().deliver_demo(t, db).action == "invalid"


@pytest.mark.parametrize("damage", ["old", "old_head", "corrupt", "missing", "mode"])
def test_witness_isolation(lab, damage):
    q, reopen, db, _ = lab
    data, head = q._receipts.data.path, q._receipts.head.path
    original, marker = data.read_bytes(), head.read_bytes()
    t = ready(q)
    assert q.deliver_demo(t, db).action == "sent"
    if damage == "old":
        data.write_bytes(original)
    elif damage == "old_head":
        head.write_bytes(marker)
    elif damage == "corrupt":
        raw = data.read_bytes()
        data.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
    elif damage == "missing":
        data.unlink()
    else:
        data.chmod(0o644)
    check(reopen(), t, db, "isolated")
    assert counts(db) == (1, 1, 1)


def test_private_minimal_ledger_and_retention(lab):
    q, reopen, db, now = lab
    t = ready(q)
    assert q.deliver_demo(t, db).action == "sent"
    path = q._receipts.data.path
    assert path.parent != q._path.parent and path.stat().st_mode & 0o777 == 0o600
    assert t.encode() not in path.read_bytes()
    entry = q._receipts.open(now[0]).get(t)
    assert set(entry) == {"target", "payload", "status", "version", "until"}
    now[0] += receipts.RETENTION - 1
    check(reopen(), t, db, "delivered")
    now[0] += 1
    check(reopen(), t, db, "uncertain")
    q.items()
    assert not q._receipts.data.load()["entries"]
    assert q.deliver_demo(t, db).action == "invalid"


def test_long_outage_does_not_invent_negative(lab):
    q, reopen, db, now = lab
    t = ready(q)
    interrupt(q, db, t)
    now[0] += receipts.RETENTION + 1
    assert not reopen().items()
    check(q, t, db, "uncertain")
    assert q.deliver_demo(t, db).action == "invalid"
    assert counts(db) == (1, 1, 1)


def test_capacity_protects_prior_evidence(lab, monkeypatch):
    q, reopen, db, _ = lab
    monkeypatch.setattr(receipts, "MAX_ENTRIES", 1)
    t = ready(q)
    q.deliver_demo(t, db)
    other = ready(q, "color")
    db.write_fact = forbidden
    with pytest.raises(OverflowError):
        q.deliver_demo(other, db)
    assert check(reopen(), t, db, "delivered") == 1
    assert reopen().deliver_demo(other, db).action == "invalid"
    assert counts(db) == (1, 1, 1)


def test_racing_cancel_and_delivery(lab):
    q, reopen, _, _ = lab
    with ThreadPoolExecutor(1) as pool:
        for _ in range(12):
            with receiver() as db:
                t = ready(q)
                gate = Barrier(2, timeout=10)

                def cancel():
                    gate.wait()
                    return reopen().cancel(t).action

                future = pool.submit(cancel)
                gate.wait()
                sent = q.deliver_demo(t, db).action
                outcome = future.result(timeout=10)
                if outcome == "rejected":
                    assert sent == "invalid" and counts(db) == (0, 0, 0)
                    check(reopen(), t, db, "withdrawn")
                else:
                    assert outcome == "invalid" and sent == "sent"
                    assert counts(db) == (1, 1, 1)
                    check(reopen(), t, db, "delivered")
                assert q.deliver_demo(t, db).action == "invalid"


def test_other_topic_keeps_expiry_but_loses_approval(lab):
    q, reopen, db, now = lab
    other = ready(q, "color")
    first, = q.items()
    t = ready(q)
    interrupt(q, db, t)
    now[0] += 300
    q = reopen()
    item, = [i for i in q.items() if i.slot == "color"]
    assert item.expires == first.expires and not item.ready and item.ticket != other
    assert q.deliver_demo(other, db).action == "invalid"
    assert q.decide(item.ticket, approve=True).action == "ready"
    assert q.deliver_demo(item.ticket, db).action == "sent"
    assert check(q, t, db, "delivered") == 1
    assert check(q, item.ticket, db, "delivered") == 2
    assert counts(db) == (2, 2, 2)


@pytest.mark.parametrize("change", [-1, 900])
def test_clock_changes_during_reservation(lab, change):
    q, reopen, db, now = lab
    t = ready(q)
    save = q._receipts.save

    def delayed(entries):
        save(entries)
        now[0] = 1000 + change

    q._receipts.save = delayed
    db.write_fact = forbidden
    assert q.deliver_demo(t, db).action == "invalid"
    check(reopen(), t, db, "not_sent")
    assert not reopen().items() and counts(db) == (0, 0, 0)


def test_no_query_to_wrong_endpoint(lab):
    q, reopen, db, _ = lab
    t = ready(q)
    interrupt(q, db, t, "ack")
    with receiver() as other:
        statements = []
        other.conn.set_trace_callback(lambda _: statements.append(1))
        assert reopen().check_receipt(t, other).action == "uncertain"
        assert not statements
    assert check(q, t, db, "delivered") == 1


def test_receiver_transaction_and_closed_endpoint(lab):
    q, reopen, db, _ = lab
    t = ready(q)
    assert q.deliver_demo(t, db).action == "sent"
    db.conn.execute("BEGIN")
    check(reopen(), t, db, "uncertain")
    assert db.conn.in_transaction
    db.conn.rollback()
    check(q, t, db, "delivered")
    db.close()
    assert reopen().check_receipt(t, db).action == "uncertain"


def test_before_final_receipt_checkpoint(lab, monkeypatch):
    q, reopen, db, _ = lab
    t = ready(q)
    save = q._receipts.save
    calls = 0

    def interrupted(entries):
        nonlocal calls
        calls += 1
        if calls == 2:
            fault()
        save(entries)

    monkeypatch.setattr(q._receipts, "save", interrupted)
    with pytest.raises(OSError):
        q.deliver_demo(t, db)
    assert calls == 2 and counts(db) == (1, 1, 1)
    assert check(reopen(), t, db, "delivered") == 1
    db.write_fact = forbidden
    assert reopen().deliver_demo(t, db).action == "reconciled"


def test_old_format_not_migrated(lab):
    from cryptography.exceptions import InvalidTag

    q, reopen, db, _ = lab
    t = ready(q)
    with q._connect() as conn:
        blob = conn.execute("SELECT body FROM sealed").fetchone()[0]
        raw = q._box.decrypt(blob[:12], blob[12:], q._aad)
        nonce = secrets.token_bytes(12)
        legacy_aad = b"shiguang/review-lab/v4\0" + q._aad[-16:]
        legacy = nonce + q._box.encrypt(nonce, raw, legacy_aad)
        conn.execute("UPDATE sealed SET body=?", (legacy,))
    conn.close()
    before = files(q)
    with pytest.raises(InvalidTag):
        reopen().deliver_demo(t, db)
    assert before == files(q) and counts(db) == (0, 0, 0)


def test_unrelated_candidate_after_second_interruption(lab):
    q, reopen, db, _ = lab
    other = ready(q, "color")
    t = ready(q)
    interrupt(q, db, t)
    q._seal = fault
    with pytest.raises(OSError):
        q.items()
    items = reopen().items()
    item, = [i for i in items if i.slot == "color"]
    assert not item.ready and item.ticket != other
    assert reopen().deliver_demo(other, db).action == "invalid"
    assert check(reopen(), t, db, "delivered") == 1


def test_non_send_interruption_does_not_restore_approved_content(lab):
    q, reopen, db, _ = lab
    t = ready(q)
    q._seal = fault
    with pytest.raises(OSError):
        q.withdraw("drink")
    assert not reopen().items()
    assert reopen().deliver_demo(t, db).action == "invalid"
    check(reopen(), t, db, "uncertain")
