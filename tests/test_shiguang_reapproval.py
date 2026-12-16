"""V0.5.1 acceptance: each refusal is paired with a viable new decision."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
from threading import Barrier

import pytest

if os.name != "posix" or sys.version_info < (3, 11):
    pytest.skip("POSIX review lab", allow_module_level=True)
pytest.importorskip("cryptography")
from lmc5.shiguang import ShiguangStore
from lmc5.shiguang_selection import SelectionLab
from lmc5.shiguang_queue import ReviewQueue, assess


@pytest.fixture
def lab(tmp_path):
    now = [1000]
    opts = dict(key=secrets.token_bytes(32), binding=secrets.token_bytes(16), clock=lambda: now[0])
    root = tmp_path / "lab"
    queue = ReviewQueue.create(root, **opts)
    with ShiguangStore(":memory:") as target:
        target.init()
        yield queue, target, now, lambda: ReviewQueue(root, **opts), opts


def offer(q, text="我一直喜欢喝红茶", slot="drink", source="operit", **kwargs):
    return q.observe(source=source, role="user", slot=slot, text=text,
                     turn_id=kwargs.pop("turn_id", secrets.token_hex(8)), **kwargs)


def ready(q, **kwargs):
    result = offer(q, **kwargs)
    assert result.action == "review"
    assert q.decide(result.ticket, approve=True).action == "ready"
    return result.ticket


def positive(q, db):
    ticket = ready(q, slot="hobby", text="我一直喜欢画画")
    assert q.deliver_demo(ticket, db).action == "sent"
    assert q.deliver_demo(ticket, db).action == "invalid"
    assert db.current_fact("lab.hobby").content == "我一直喜欢画画"
    assert len(db.list_recent()) == 1


@pytest.mark.parametrize("text", ["更正一下，我刚才弄反了。", "刚才说反了。",
                                  "我喜欢喝红茶。其实不是这样。"])
def test_shared_correction(lab, text):
    q, db, _, reopen, _ = lab
    t = ready(q)
    assert offer(q, text).action == "retract"
    assert reopen().deliver_demo(t, db).action == "invalid"
    assert q.decide(t, approve=True).action == "invalid"
    assert not q.items()
    with SelectionLab() as session:
        old = offer(session).ticket
        assert offer(session, text).action == "retract"
        assert session.decide(old, approve=True).action == "invalid"
        assert session.current("drink") is None
    positive(q, db)


@pytest.mark.parametrize("text", ["同学说：“别记他的茶单。”", "我没有要求删除这条。",
                                  "我从未要求撤回这条。"])
def test_report_does_not_change_candidate_or_mute(lab, text):
    q, db, _, reopen, _ = lab
    ticket = ready(q)
    assert offer(q, text).action == "skip"
    p, = reopen().items()
    assert p.ticket == ticket and p.ready
    assert q.decide(ticket, approve=False).action == "rejected"
    assert offer(q, "我喜欢喝绿茶").action == "review"
    with SelectionLab() as session:
        old = offer(session).ticket
        assert offer(session, text).action == "skip"
        assert session.pending()[0].ticket == old


def test_extract_and_sensitive():
    assert assess("我爱散步。", role="user")[0].category == "preference"
    assert assess("我很珍惜那张去心理门诊的挂号单。", role="user")[0].action == "block"
    assert not assess("我喜欢喝红茶。其实不是这样。", role="user")[1]


@pytest.mark.parametrize("text", ["我说过别记吗？", "我喜欢喝红茶。" + "甲" * 2100 + "别记",
                                  "同学说“别记”。但是我也想更正。"])
def test_uncertainty_needs_fresh_review(lab, text):
    q, db, _, _, _ = lab
    t = ready(q)
    assert offer(q, text).action == "pause"
    p, = q.items()
    assert not p.ready and p.ticket != t
    assert q.deliver_demo(t, db).action == "invalid"
    assert q.deliver_demo(p.ticket, db).action == "invalid"
    assert q.decide(p.ticket, approve=True).action == "ready"
    assert q.deliver_demo(p.ticket, db).action == "sent"


@pytest.mark.parametrize("operation", ["withdraw", "reject", "expire", "expire_then_back", "sent"])
@pytest.mark.parametrize("restore_guard", [False, True])
def test_replaced_snapshot(lab, operation, restore_guard):
    q, db, now, reopen, _ = lab
    ticket = ready(q)
    before = q._path.read_bytes()
    guard = q._guard.path.read_bytes()
    if operation == "withdraw":
        q.withdraw("drink")
    elif operation == "reject":
        q.decide(ticket, approve=False)
    elif operation == "sent":
        assert q.deliver_demo(ticket, db).action == "sent"
    else:
        now[0] = 1900
        assert not q.items()
        if operation == "expire_then_back":
            now[0] = 1499
    q._path.write_bytes(before)
    if restore_guard:
        q._guard.path.write_bytes(guard)
    back = reopen()
    assert back.deliver_demo(ticket, db).action == "invalid"
    assert back.decide(ticket, approve=True).action == "invalid"
    assert not back.items()
    if operation != "sent":
        positive(back, db)
    else:
        assert len(db.list_recent()) == 1


@pytest.mark.parametrize("operation", ["withdraw", "clock", "reject", "checkpoint"])
def test_durable_stop_even_when_cleanup_fails(lab, operation, monkeypatch):
    q, db, now, reopen, _ = lab
    t = ready(q)

    def fail(*_):
        raise sqlite3.OperationalError("synthetic storage failure")

    with monkeypatch.context() as patch:
        if operation == "checkpoint":
            patch.setattr(q._guard, "publish", fail)
        else:
            patch.setattr(q, "_seal", fail)
        with pytest.raises(sqlite3.OperationalError):
            if operation == "clock":
                now[0] = 999
                q.items()
            elif operation == "reject":
                q.decide(t, approve=False)
            else:
                q.withdraw("drink")
    now[0] = 1001
    assert reopen().deliver_demo(t, db).action == "invalid"
    assert q.decide(t, approve=True).action == "invalid"
    positive(q, db)


def test_sqlite_capacity(lab, monkeypatch):
    q, db, _, reopen, _ = lab
    t = ready(q)
    connect = q._connect

    def limited():
        conn = connect()
        n = conn.execute("PRAGMA page_count").fetchone()[0]
        conn.execute(f"PRAGMA max_page_count={n}")
        return conn

    with monkeypatch.context() as patch:
        patch.setattr(q, "_connect", limited)
        with pytest.raises(sqlite3.OperationalError) as error:
            for i in range(80):
                offer(q, "我喜欢" + "甲" * 110, slot=f"test{i}")
        assert error.value.sqlite_errorcode == sqlite3.SQLITE_FULL
    assert reopen().deliver_demo(t, db).action == "invalid"
    assert all(item.slot != f"test{i}" and not item.ready for item in q.items())
    positive(q, db)


def test_delayed_turn_after_correction(lab):
    q, db, _, _, _ = lab
    assert offer(q, "刚才说反了。", turn_id="turn-002").action == "retract"
    assert offer(q, turn_id="turn-001").action == "pause"
    assert not q.items()
    positive(q, db)


def test_sequence_is_host_supplied_not_parsed_from_id(lab):
    q, db, _, reopen, _ = lab
    assert offer(q, "刚才说反了。", sequence=4).action == "retract"
    assert offer(q, turn_id="turn-9999", sequence=2).action == "stale"
    assert not q.items()
    t = ready(q, sequence=7, text="我喜欢喝绿茶")
    assert offer(reopen(), sequence=6, source="chatgpt").action == "stale"
    assert q.deliver_demo(t, db).action == "sent"
    assert db.current_fact("lab.drink").content == "我喜欢喝绿茶"


def test_unordered_alternatives_need_choice(lab):
    q, db, _, reopen, _ = lab
    t = ready(q, text="我一直喜欢喝绿茶", turn_id="turn-002")
    assert offer(q, turn_id="turn-001").action == "review"
    assert q.deliver_demo(t, db).action == "invalid"
    items = reopen().items()
    assert {p.content for p in items} == {"我一直喜欢喝绿茶", "我一直喜欢喝红茶"}
    assert not any(p.ready for p in items)
    chosen = next(p for p in items if "绿" in p.content)
    assert q.decide(chosen.ticket, approve=True).action == "ready"
    assert q.deliver_demo(chosen.ticket, db).action == "sent"
    assert db.current_fact("lab.drink").content == chosen.content
    assert not q.items()


def test_lost_ack_is_read_only(lab, monkeypatch):
    q, db, _, reopen, _ = lab
    t = ready(q)
    def fail(*_):
        raise OSError("simulated acknowledgement loss")
    with monkeypatch.context() as patch:
        patch.setattr(q, "_seal", fail)
        with pytest.raises(OSError):
            q.deliver_demo(t, db)
    with ShiguangStore(":memory:") as other:
        other.init()
        assert reopen().deliver_demo(t, other).action == "uncertain"
        assert not other.list_recent()
    assert q.decide(t, approve=True).action == "invalid"
    monkeypatch.setattr(db, "write_fact", fail)
    assert q.deliver_demo(t, db).action == "reconciled"
    assert len(db.list_recent()) == 1 and not q.items()


def test_race(lab):
    q, _, _, reopen, _ = lab
    t = ready(q)
    barrier = Barrier(2, timeout=5)
    def send(_):
        with ShiguangStore(":memory:") as db:
            db.init()
            barrier.wait()
            return reopen().deliver_demo(t, db).action
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(send, range(2))) == ["invalid", "sent"]


@pytest.mark.parametrize("mode", ["restart", "kill_during_withdraw"])
def test_real_process_boundary(lab, mode):
    q, db, _, reopen, opts = lab
    t = ready(q)
    child = """
import os, sys, json
from lmc5.shiguang import ShiguangStore
from lmc5.shiguang_queue import ReviewQueue
key, binding, ticket = json.load(sys.stdin)
q = ReviewQueue("lab", key=bytes.fromhex(key), binding=bytes.fromhex(binding), clock=lambda:1001)
if sys.argv[1] == "restart":
    with ShiguangStore(":memory:") as target:
        target.init()
        assert q.deliver_demo(ticket, target).action == "invalid"
        p, = q.items()
        assert p.ticket != ticket and not p.ready
        assert q.decide(p.ticket, approve=True).action == "ready"
        assert q.deliver_demo(p.ticket, target).action == "sent"
        assert q.deliver_demo(p.ticket, target).action == "invalid"
else:
    connect = q._connect
    def hooked():
        db = connect()
        db.create_function("early_exit", 0, lambda: os._exit(77))
        db.execute("CREATE TEMP TRIGGER cut AFTER UPDATE ON main.sealed BEGIN SELECT early_exit(); END")
        return db
    q._connect = hooked
    q.withdraw("drink")
"""
    proc = subprocess.run([sys.executable, "-B", "-c", child, mode],
                          cwd=q._path.parent.parent, input=json.dumps(
                              [opts["key"].hex(), opts["binding"].hex(), t]),
                          text=True, timeout=20,
                          env={"PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")})
    assert proc.returncode == (0 if mode == "restart" else 77)
    assert reopen().deliver_demo(t, db).action == "invalid"
    positive(q, db)


def test_legacy_envelope_not_accepted(lab):
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from contextlib import closing
    q, db, _, reopen, opts = lab
    ticket = ready(q)
    # Construct a v1 envelope under the same synthetic key and binding.
    with closing(sqlite3.connect(q._path)) as conn, conn:
        blob = conn.execute("SELECT body FROM sealed").fetchone()[0]
        box = AESGCM(opts["key"])
        raw = box.decrypt(blob[:12], blob[12:], q._aad)
        nonce = secrets.token_bytes(12)
        legacy = nonce + box.encrypt(nonce, raw, b"shiguang/review-lab/v1\0" + opts["binding"])
        conn.execute("UPDATE sealed SET body=?", (legacy,))
    with pytest.raises(InvalidTag):
        reopen().deliver_demo(ticket, db)
    assert not db.list_recent()


def test_checkpoint_missing_does_not_recreate(lab):
    q, db, _, reopen, _ = lab
    t = ready(q)
    guard = q._guard.path
    data = guard.read_bytes()
    guard.unlink()
    with pytest.raises(FileNotFoundError):
        reopen().deliver_demo(t, db)
    assert not guard.exists()
    guard.write_bytes(data)
    guard.chmod(0o600)
    assert q.deliver_demo(t, db).action == "invalid"
    positive(q, db)


def test_same_topic_after_rejection(lab):
    q, db, _, _, _ = lab
    old = ready(q)
    assert q.decide(old, approve=False).action == "rejected"
    fresh = ready(q)
    assert fresh != old
    assert q.deliver_demo(old, db).action == "invalid"
    assert q.deliver_demo(fresh, db).action == "sent"
    assert q.deliver_demo(fresh, db).action == "invalid"
    assert len(db.list_recent()) == 1


def test_reused_id_cannot_conceal_correction(lab):
    q, db, _, _, _ = lab
    old = ready(q, turn_id="same")
    assert offer(q, "我说错了", turn_id="same").action == "retract"
    assert q.deliver_demo(old, db).action == "invalid"
    assert not db.list_recent()
    positive(q, db)
