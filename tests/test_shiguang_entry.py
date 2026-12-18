"""Host arbitration fault matrix. Synthetic only, never a disk receiver."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import errno
import os
import secrets
from threading import Event

import pytest

if os.name != "posix":
    pytest.skip("POSIX review lab", allow_module_level=True)
pytest.importorskip("cryptography")

from lmc5 import shiguang_entry as gate
from lmc5 import shiguang_queue as queue
from lmc5.shiguang import ShiguangStore
from lmc5.shiguang_queue import ReviewQueue


@contextmanager
def memory():
    with ShiguangStore(":memory:") as db:
        db.init()
        yield db


@pytest.fixture
def lab(tmp_path):
    now = [1000]
    opts = dict(key=secrets.token_bytes(32), binding=secrets.token_bytes(16),
                host_directory=tmp_path / "witness", clock=lambda: now[0])
    path = tmp_path / "queue"
    q = ReviewQueue.create(path, **opts)
    with memory() as db:
        yield q, lambda: ReviewQueue(path, **opts), db, now


def event(eid="hold", slot="tea", text="上一条先别提交", seq=None):
    return dict(source="operit", role="user", turn_id=eid, slot=slot, text=text, sequence=seq)


def ready(q, slot="tea", seq=None):
    text = "我喜欢喝绿茶" if slot == "tea" else "我喜欢绿色"
    proposal = q.observe(**event("offer_" + slot, slot, text, seq))
    assert proposal.action == "review"
    assert q.decide(proposal.ticket, approve=True).action == "ready"
    return proposal.ticket


def status(q, eid="hold"):
    return q.entry_status(source="operit", turn_id=eid).action


def fail(*args, **kwargs):
    raise OSError(errno.ENOSPC, "synthetic full")


def child(fn, code):
    pid = os.fork()
    if not pid:
        try:
            fn()
        except BaseException:
            os._exit(99)
        os._exit(0)
    assert os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == code


def test_accepted_before_parser_and_other_topic_remains_live(lab, monkeypatch):
    q, reopen, db, _ = lab
    a, b = ready(q), ready(q, "color")
    entered, release = Event(), Event()
    other = reopen()
    original = other.accept_entry

    def stop_after_commit(**message):
        token = original(**message)
        entered.set()
        assert release.wait(10)
        return token

    monkeypatch.setattr(other, "accept_entry", stop_after_commit)
    with ThreadPoolExecutor(1) as pool:
        worker = pool.submit(other.observe, **event())
        try:
            assert entered.wait(10)
            assert status(q) == "pending"
            assert q.deliver_demo(a, db).action == "invalid"
            assert q.decide(a, approve=True).action == "pause"
            assert not db.list_recent()
            assert q.deliver_demo(b, db).action == "sent"
        finally:
            release.set()
        assert worker.result(10).action == "pause"
    assert status(q) == "resolved"
    assert len(db.list_recent()) == 1
    item, = q.items()
    assert not item.ready and not item.frozen and item.ticket != a


def test_claim_first_orders_admission_after_call(lab, monkeypatch):
    q, reopen, db, _ = lab
    a = ready(q)
    claimed, started, accepted = Event(), Event(), Event()
    original = q._guard.dispatch

    def pause_after_claim(fd, ticket):
        assert q._receipts.open(1000).get(ticket)["status"] == "pending"
        claimed.set()
        assert started.wait(10)
        assert not accepted.is_set()
        original(fd, ticket)

    def accept():
        assert claimed.wait(10)
        started.set()
        token = reopen().accept_entry(**event())
        accepted.set()
        return token

    monkeypatch.setattr(q._guard, "dispatch", pause_after_claim)
    with ThreadPoolExecutor(1) as pool:
        waiting = pool.submit(accept)
        sent = q.deliver_demo(a, db)
        assert waiting.result(10).action == "accepted"
    assert sent.action == "sent" and len(db.list_recent()) == 1
    assert q.check_receipt(a, db, for_withdrawal=True).action == "deletion_required"
    assert q.deliver_demo(a, db).action == "invalid"


def test_lost_admission_ack_and_event_replay(lab, monkeypatch):
    q, reopen, db, _ = lab
    a = ready(q)
    original = q._entry.publish_admission

    def lost(host):
        original(host)
        raise OSError("lost acknowledgement")

    with monkeypatch.context() as patch:
        patch.setattr(q._entry, "publish_admission", lost)
        with pytest.raises(OSError, match="acknowledgement"):
            q.accept_entry(**event())
    other = reopen()
    assert status(other) == "pending"
    assert other.deliver_demo(a, db).action == "invalid"
    token = other.accept_entry(**event())
    assert token == other.accept_entry(**event())
    assert len(other._entry.load()["pending"]) == 1
    assert other.observe(**event()).action == "pause"
    item, = other.items()
    assert other.decide(item.ticket, approve=True).action == "ready"
    assert other.observe(**event()).action == "replay"
    assert other.deliver_demo(item.ticket, db).action == "sent"
    assert len(db.list_recent()) == 1


@pytest.mark.parametrize("point", ["before_sql", "seal", "enospc", "limit"])
def test_failed_registration_fails_closed_after_storage_returns(lab, monkeypatch, point):
    q, reopen, db, _ = lab
    a = ready(q)
    other = reopen()
    with monkeypatch.context() as patch:
        if point == "before_sql":
            patch.setattr(q, "_connect", fail)
        elif point == "seal":
            patch.setattr(q, "_seal", fail)
        elif point == "enospc":
            patch.setattr(q._entry.live, "store", fail)
        else:
            patch.setattr(gate, "MAX_PENDING", 0)
        with pytest.raises((OSError, OverflowError)):
            q.accept_entry(**event())
    assert status(other) == "isolated"
    for handle in (other, reopen()):
        assert handle.deliver_demo(a, db).action == "invalid"
    assert not db.list_recent()
    assert q._entry.permit.stat().st_size == 0


def test_exit_on_failed_admission_before_exception_handler(lab):
    q, reopen, db, _ = lab
    ticket = ready(q)
    alive = reopen()

    def crash():
        def full():
            # No handler or second write can run.
            assert q._entry.permit.stat().st_size == 0
            os._exit(71)
        q._connect = full
        q.accept_entry(**event())

    def restarted():
        fresh = reopen()
        with memory() as target:
            assert fresh.deliver_demo(ticket, target).action == "invalid"
            assert status(fresh) == "isolated"
            assert not target.list_recent()

    child(crash, 71)
    assert alive.deliver_demo(ticket, db).action == "invalid"
    assert status(alive) == "isolated" and not db.list_recent()
    child(restarted, 0)


@pytest.mark.parametrize("where,phase,count", [
    ("claimed", "claimed", 0), ("crossing", "calling", 0),
    ("entered", "called", 0), ("committed", "called", 1)])
def test_claim_call_receipt_are_distinct(lab, monkeypatch, where, phase, count):
    q, reopen, db, _ = lab
    ticket = ready(q)
    original = db.write_fact
    calls = []

    def call(**data):
        if where == "crossing":
            fail()
        calls.append(True)
        original(**data)
        fail()

    with monkeypatch.context() as patch:
        patch.setattr(db, "write_fact", call)
        if where == "claimed":
            patch.setattr(q._guard, "dispatch", fail)
        if where == "entered":
            patch.setattr(db, "current_fact", fail)
        with pytest.raises(OSError):
            q.deliver_demo(ticket, db)
    got = reopen().delivery_state(ticket, db)
    assert got.phase == phase
    assert got.receipt == ("delivered" if count else "uncertain")
    assert len(db.list_recent()) == count
    assert len(calls) == int(where in {"entered", "committed"})
    monkeypatch.setattr(db, "write_fact", lambda **kw: pytest.fail("unexpected retry"))
    assert reopen().cancel(ticket).action == "uncertain"
    assert reopen().decide(ticket, approve=True).action == "invalid"
    assert reopen().deliver_demo(ticket, db).action == ("reconciled" if count else "uncertain")
    assert reopen().deliver_demo(ticket, db).action != "sent"
    assert len(db.list_recent()) == count


def test_overlapping_freezes_only_fresh_explicit_release_preserves_ticket(lab):
    q, reopen, db, _ = lab
    a = ready(q)
    other = ready(q, "color")
    one = event("one", text="虚构引语甲")
    two = event("two", text="虚构引语乙")
    old = q.accept_entry(**one)
    second = q.accept_entry(**two)
    assert q.confirm_unrelated(old).action == "stale"
    assert q.confirm_unrelated(q.accept_entry(**one)).action == "resolved"
    assert q.confirm_unrelated(second).action == "stale"
    q = reopen()
    assert status(q, "one") == "resolved" and status(q, "two") == "pending"
    assert q.deliver_demo(a, db).action == "invalid"
    assert q.deliver_demo(other, db).action == "sent"
    assert q.confirm_unrelated(q.accept_entry(**two)).action == "resolved"
    assert q.deliver_demo(a, db).action == "sent"
    assert len(db.list_recent()) == 2


def test_parse_timeout_restart_and_stale_authority(lab, monkeypatch):
    q, reopen, db, _ = lab
    a = ready(q)
    token = q.accept_entry(**event())
    with monkeypatch.context() as patch:
        patch.setattr(queue, "assess", lambda *a, **k: (_ for _ in ()).throw(TimeoutError()))
        with pytest.raises(TimeoutError):
            q.observe(**event())

    def restarted():
        new = reopen()
        assert status(new) == "pending"
        item, = new.items()
        assert item.frozen and not item.ready and item.ticket != a
        assert new.confirm_unrelated(token).action == "stale"
        assert new.decide(item.ticket, approve=True).action == "pause"

    child(restarted, 0)
    assert status(q) == "pending"
    assert q.confirm_unrelated(token).action == "stale"
    assert q.deliver_demo(a, db).action == "invalid"
    assert not db.list_recent()


def test_generic_skip_cannot_reopen_or_renew_approval(lab):
    q, reopen, db, _ = lab
    a = ready(q)
    msg = event(text="这条先别上传到另一端我晚点再确认")
    original, = q.items()
    for _ in range(2):
        assert q.observe(**msg).action == "skip"
        current, = reopen().items()
        assert current.frozen and current.ticket == a and current.expires == original.expires
        assert q.deliver_demo(a, db).action == "invalid"
    assert status(q) == "pending" and not db.list_recent()


def test_late_parser_cannot_undo_manual_decision_and_new_grant(lab, monkeypatch):
    q, reopen, db, _ = lab
    old = ready(q)
    entered, release = Event(), Event()
    original = queue.assess

    def blocked(*args, **kw):
        entered.set()
        assert release.wait(10)
        return original(*args, **kw)

    monkeypatch.setattr(queue, "assess", blocked)
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(reopen().observe, **event())
        try:
            assert entered.wait(10)
            assert q.cancel(old).action == "rejected"
            assert q.confirm_unrelated(q.accept_entry(**event())).action == "resolved"
            monkeypatch.setattr(queue, "assess", original)
            fresh = q.observe(**event("fresh", text="我喜欢喝红茶")).ticket
            assert q.decide(fresh, approve=True).action == "ready"
        finally:
            release.set()
        assert pending.result(10).action == "replay"
    assert q.deliver_demo(fresh, db).action == "sent"
    assert len(db.list_recent()) == 1


def test_unknown_scope_binding_is_one_way_and_policy_version_matters(lab, monkeypatch):
    q, reopen, db, _ = lab
    a, b = ready(q, seq=4), ready(q, "color")
    unknown = q.accept_entry(**event(slot=None))
    for ticket in (a, b):
        assert reopen().deliver_demo(ticket, db).action == "invalid"
    assert q.accept_entry(**event(text="我喜欢喝红茶", seq=5)).action == "conflict"
    assert q.accept_entry(**event(seq=3)).action == "stale"
    assert q.deliver_demo(b, db).action == "invalid"
    bound = q.accept_entry(**event(seq=5))
    assert bound.action == "accepted" and bound != unknown
    assert q.confirm_unrelated(unknown).action == "stale"
    assert q.accept_entry(**event(slot="color", seq=5)).action == "conflict"
    assert q.accept_entry(**event(seq=6)).action == "conflict"
    assert q.deliver_demo(b, db).action == "sent"
    monkeypatch.setattr(gate, "POLICY_VERSION", gate.POLICY_VERSION + 1)
    assert q.confirm_unrelated(bound).action == "stale"
    assert q.deliver_demo(a, db).action == "invalid"
    assert q.observe(**event(seq=5)).action == "pause"
    assert q.deliver_demo(a, db).action == "invalid"


def test_expiry_during_freeze_does_not_resurrect(lab):
    q, reopen, db, now = lab
    a = ready(q)
    token = q.accept_entry(**event())
    now[0] += 900
    assert q.confirm_unrelated(token).action == "stale"
    assert not q.items()
    assert status(reopen()) == "pending"
    assert q.confirm_unrelated(q.accept_entry(**event())).action == "resolved"
    assert q.deliver_demo(a, db).action == "invalid"
    assert not db.list_recent()


def test_empty_queue_control_consumes_sequence_and_replay(lab):
    q, reopen, db, _ = lab
    assert q.observe(**event(seq=5)).action == "skip"
    assert status(q) == "resolved"
    assert q.observe(**event("late", text="我喜欢喝红茶", seq=3)).action == "stale"
    a = ready(q, seq=6)
    assert reopen().observe(**event(seq=5)).action == "skip"
    assert q.deliver_demo(a, db).action == "sent"


@pytest.mark.parametrize("damage", ["missing", "rollback", "journal", "clock"])
def test_trusted_permit_required_even_after_restart(lab, damage):
    q, reopen, db, now = lab
    old = ready(q)
    paths = (q._path, q._policy.path, q._guard.path, q._receipts.data.path,
             q._receipts.head.path, q._entry.live.path)
    image = {p: p.read_bytes() for p in paths}
    now[0] += 100
    q.withdraw("tea")
    if damage == "missing":
        q._entry.permit.unlink()
    elif damage == "journal":
        q._entry.live.path.write_bytes(image[q._entry.live.path])
    elif damage == "rollback":
        for path, data in image.items():
            path.write_bytes(data)
        now[0] -= 101
    else:
        now[0] -= 1

    def restarted():
        x = reopen()
        if damage != "clock":
            assert status(x) == "isolated"
        with memory() as target:
            assert x.deliver_demo(old, target).action == "invalid"
            assert not target.list_recent()

    child(restarted, 0)
    assert reopen().deliver_demo(old, db).action == "invalid"
    if damage == "clock":
        p = q.observe(**event("other", "color", "我喜欢绿色"))
        assert q.decide(p.ticket, approve=True).action == "pause"
        now[0] += 1
        assert q.decide(p.ticket, approve=True).action == "ready"
        assert q.deliver_demo(p.ticket, db).action == "sent"


def test_only_keyed_identity_is_retained_and_receipts_do_not_thaw(lab):
    q, reopen, db, _ = lab
    delivered = ready(q)
    assert q.deliver_demo(delivered, db).action == "sent"
    other = ready(q, "color")
    msg = event("fictional-opaque-name", slot=None, text="虚构未决内容不落盘")
    token = q.accept_entry(**msg)
    files = (q._entry.live.path, q._entry.permit)
    before = [p.read_bytes() for p in files]
    for path in files:
        assert path.stat().st_mode & 0o777 == 0o600
    for value in (msg["turn_id"], msg["text"], other, delivered):
        assert value not in repr(token) and value not in str(q._entry.load())
        assert all(value.encode() not in data for data in before)
    assert reopen().check_receipt(delivered, db).action == "delivered"
    assert q.delivery_state(delivered, db).receipt == "delivered"
    assert [p.read_bytes() for p in files] == before
    assert q.deliver_demo(other, db).action == "invalid"


def test_other_process_does_not_inherit_unclaimed_approval(lab):
    q, reopen, db, _ = lab

    ticket = ready(q)
    assert q.delivery_state(ticket, db).phase == "unclaimed"

    def restart():
        fresh = reopen()
        with memory() as target:
            assert fresh.deliver_demo(ticket, target).action == "invalid"
            assert not target.list_recent()

    child(restart, 0)
    assert not db.list_recent()


def test_process_dies_after_durable_claim(lab):
    q, reopen, db, _ = lab

    def owner():
        with memory() as receiver:
            ticket = ready(q)
            q._guard.dispatch = lambda *args: os._exit(75)
            q.deliver_demo(ticket, receiver)

    child(owner, 75)
    item, = reopen().items()
    assert item.uncertain and not item.ready
    assert q.delivery_state(item.ticket, db) == gate.DeliveryState("claimed", "uncertain")
    assert q.cancel(item.ticket).action == "uncertain"
    assert q.deliver_demo(item.ticket, db).action == "uncertain"
    assert not db.list_recent()


def test_missing_sequence_can_be_bound_once_without_new_approval(lab):
    q, reopen, db, _ = lab
    first = ready(q, seq=4)
    message = event(text="刚才那条取消吧")
    assert q.observe(**message).action == "pause"
    item, = q.items()
    assert item.frozen and not item.ready
    assert q.observe(**message).action == "pause"
    assert q.items()[0].ticket == item.ticket
    assert q.decide(item.ticket, approve=True).action == "pause"
    assert q.accept_entry(**dict(message, sequence=4)).action == "stale"
    assert q.observe(**dict(message, sequence=5)).action == "retract"
    assert status(reopen()) == "resolved"
    assert not q.items()
    assert q.deliver_demo(first, db).action == "invalid"
    assert not db.list_recent()


def test_frozen_domain_not_shared_by_other_binding(lab, tmp_path):
    q, _, db, _ = lab
    ticket = ready(q)
    q.accept_entry(**event(slot=None))
    other = ReviewQueue.create(tmp_path / "other", key=secrets.token_bytes(32),
                               binding=secrets.token_bytes(16), clock=lambda: 1000)
    assert other.deliver_demo(ready(other), db).action == "sent"
    assert q.deliver_demo(ticket, db).action == "invalid"
    assert len(db.list_recent()) == 1


def test_permit_cut_after_journal_replacement_blocks_all_writers(lab, monkeypatch):
    q, reopen, db, _ = lab
    ticket = ready(q)
    with monkeypatch.context() as patch:
        patch.setattr(q._entry, "_issue", fail)
        with pytest.raises(OSError):
            q.accept_entry(**event())
    assert status(reopen()) == "isolated"
    assert q.deliver_demo(ticket, db).action == "invalid"
    assert not db.list_recent()


def test_clock_jump_at_receiver_entry_never_publishes_a_fact(lab, monkeypatch):
    q, reopen, db, now = lab
    ticket = ready(q)
    write = db.write_fact

    def delayed(**data):
        now[0] += 900
        return write(**data)

    monkeypatch.setattr(db, "write_fact", delayed)
    with pytest.raises(ValueError, match="clock changed"):
        q.deliver_demo(ticket, db)
    assert reopen().delivery_state(ticket, db) == gate.DeliveryState("called", "uncertain")
    assert q.deliver_demo(ticket, db).action == "uncertain"
    assert not db.list_recent()


def test_explicit_host_hold_resolves_ambiguous_skip_without_reviving_ticket(lab):
    q, reopen, db, now = lab
    old = ready(q)
    before, = q.items()
    msg = event(text="这条记忆先只留在本机，另一端等我点头再发")
    assert q.observe(**msg).action == "skip"
    token = q.accept_entry(**msg)
    now[0] += 100
    assert q.hold_entry(token).action == "pause"
    item, = reopen().items()
    assert item.ticket != old and not item.ready and not item.frozen
    assert item.expires == before.expires and item.content == before.content
    assert q.deliver_demo(old, db).action == "invalid"
    assert q.deliver_demo(item.ticket, db).action == "invalid"
    assert q.decide(item.ticket, approve=True, hold_overnight=True).action == "ready"
    assert q.items()[0].expires == before.expires
    assert q.confirm_unrelated(token).action == "stale"
    assert q.deliver_demo(item.ticket, db).action == "sent"


def test_duplicate_event_cannot_supply_another_payload_or_order(lab):
    q, reopen, db, _ = lab
    old = ready(q)
    replacement = event("offer_tea", text="我喜欢喝白茶", seq=8)
    collision = q.accept_entry(**replacement)
    assert collision.action == "conflict"
    assert status(q, "offer_tea") == "conflict"
    assert q.observe(**replacement).action == "conflict"
    assert reopen().deliver_demo(old, db).action == "invalid"
    assert q.confirm_unrelated(collision).action == "resolved"
    assert q.observe(**replacement).action == "replay"
    assert q.deliver_demo(old, db).action == "sent"


def test_only_fresh_manual_confirmation_can_release_report(lab):
    q, reopen, db, _ = lab
    old = ready(q)
    msg = event(text="同事说，先别提交。")
    assert q.observe(**msg).action == "skip"
    assert reopen().deliver_demo(old, db).action == "invalid"
    assert q.confirm_unrelated(q.accept_entry(**msg)).action == "resolved"
    assert q.observe(**msg).action == "replay"
    assert q.deliver_demo(old, db).action == "sent"


def test_supplemental_order_cannot_borrow_reserved_position(lab):
    q, _, db, _ = lab
    ticket = ready(q, seq=1)
    q.accept_entry(**event("a", seq=2))
    q.accept_entry(**event("b"))
    assert q.accept_entry(**event("b", seq=2)).action == "conflict"
    assert status(q, "b") == "pending"
    assert q.accept_entry(**event("b", seq=3)).action == "accepted"
    assert q.deliver_demo(ticket, db).action == "invalid"
    assert not db.list_recent()


def test_competing_parser_cannot_take_prior_order_reservation(lab, monkeypatch):
    q, reopen, db, _ = lab
    assert q.observe(**event("fix", text="刚才说反了", seq=7)).action == "retract"
    first = event("a", text="我喜欢喝绿茶")
    assert q.observe(**first).action == "pause"
    assert q.bind_order("tea", {("operit", "a"): 8}).action == "bound"
    variant = event("b", text="我喜欢喝白茶", seq=8)
    entered, release = Event(), Event()
    original = queue.assess

    def delayed(text, **opts):
        if text == variant["text"]:
            entered.set()
            assert release.wait(10)
        return original(text, **opts)

    monkeypatch.setattr(queue, "assess", delayed)
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(reopen().observe, **variant)
        try:
            assert entered.wait(10)
            chosen = q.observe(**dict(first, sequence=8))
            assert chosen.action == "review"
            assert q.decide(chosen.ticket, approve=True).action == "pause"
        finally:
            release.set()
        assert pending.result(10).action in {"stale", "conflict"}
    assert q.decide(chosen.ticket, approve=True).action == "ready"
    assert q.deliver_demo(chosen.ticket, db).action == "sent"


def test_matching_excerpt_cannot_release_the_rest_of_an_envelope(lab):
    q, reopen, db, _ = lab
    a = ready(q, seq=1)
    msg = event(text="我喜欢喝绿茶。先别提交哈", seq=2)
    assert q.observe(**msg).action == "pause"
    assert status(q) == "pending"
    assert reopen().deliver_demo(a, db).action == "invalid"
    assert not db.list_recent()
    assert q.hold_entry(q.accept_entry(**msg)).action == "pause"
    item, = reopen().items()
    assert item.ticket != a and not item.ready and not item.frozen
    assert q.deliver_demo(a, db).action == "invalid"
