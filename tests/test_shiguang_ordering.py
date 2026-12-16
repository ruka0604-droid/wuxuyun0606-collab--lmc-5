"""V0.5.3 host ordering. No real messages, credentials or file-backed receiver."""
from concurrent.futures import ThreadPoolExecutor
import os
import secrets
import sys
from threading import Barrier

import pytest

if os.name != "posix" or sys.version_info < (3, 11):
    pytest.skip("POSIX review lab", allow_module_level=True)
pytest.importorskip("cryptography")
from lmc5.shiguang import ShiguangStore
import lmc5.shiguang_queue as mod


@pytest.fixture
def lab(tmp_path):
    opts = dict(key=secrets.token_bytes(32), binding=secrets.token_bytes(16),
                clock=lambda: 1000)
    folder = tmp_path / "case"
    q = mod.ReviewQueue.create(folder, **opts)
    with ShiguangStore(":memory:") as receiver:
        receiver.init()
        yield q, lambda: mod.ReviewQueue(folder, **opts), receiver


def turn(q, eid="a", seq=None, text="我喜欢画画", slot="art", source="operit", **kw):
    return q.observe(source=source, role="user", turn_id=eid, text=text,
                     slot=slot, sequence=seq, **kw)


def start(q, count=1):
    assert turn(q, "fix", 7, "刚才说反了").action == "retract"
    assert turn(q).action == "pause"
    if count == 2:
        assert turn(q, "b", text="我喜欢看书", source="chatgpt").action == "pause"


def once(q, db, item):
    assert item.action == "review" and item.ticket
    assert q.deliver_demo(item.ticket, db).action == "invalid"
    assert q.decide(item.ticket, approve=True).action == "ready"
    assert q.deliver_demo(item.ticket, db).action == "sent"
    assert q.deliver_demo(item.ticket, db).action == "invalid"


A, B = ("operit", "a"), ("chatgpt", "b")


@pytest.mark.parametrize("change", [
    dict(eid="new", text="我喜欢画画。"), dict(source="chatgpt"),
    dict(eid="new", text="我爱散步"), dict(base_id=20), dict(slot="other"),
    dict(eid="new", text="我喜欢画画", source="chatgpt"),
])
def test_cannot_displace_or_jump_over_pending(lab, change):
    q, reopen, db = lab
    start(q)
    snapshot = q._policy.load()
    for number in (8, 1000):
        assert turn(reopen(), seq=number, **change).action == "conflict"
    after = q._policy.load()
    for field in ("sequence", "seen", "waiting"):
        assert after[field] == snapshot[field]
    assert not q.items()
    once(q, db, turn(q, seq=8))
    assert turn(q, "different", 8).action == "stale"
    assert turn(q, "different", 9, "我爱散步").action == "review"


@pytest.mark.parametrize("bad, action", [
    ({A: 8}, "conflict"), ({A: 8, B: 8}, "conflict"),
    ({A: 8, ("operit", "b"): 9}, "conflict"),
    ({A: 8, B: 9, ("operit", "x"): 10}, "conflict"), ({A: 7, B: 9}, "stale"),
])
def test_invalid_plan_leaves_whole_set_unassigned(lab, bad, action):
    q, reopen, _ = lab
    start(q, 2)
    assert q.bind_order("art", bad).action == action
    assert turn(reopen(), seq=8).action == "pause"
    assert all(r["order"] is None for r in q._policy.load()["waiting"].values())
    assert q.bind_order("art", {A: 9, B: 8}).action == "bound"


def test_multiple_pending_host_order_survives_db_restore(lab):
    q, reopen, db = lab
    start(q, 2)
    before = q._path.read_bytes()
    assert turn(q, seq=9).action == "pause"
    assert q.bind_order("art", {A: 9, B: 8}).action == "bound"
    q._path.write_bytes(before)
    q = reopen()
    assert q.bind_order("art", {A: 8, B: 9}).action == "conflict"
    assert q.bind_order("art", {A: 9, B: 8}).action == "bound"
    assert turn(q, seq=8).action == "conflict"
    assert turn(q, seq=9).action == "pause"
    assert turn(q, "new", text="我爱散步").action == "pause"
    assert turn(q, "new", 100, "我爱散步").action == "conflict"
    assert turn(q, "b", 8, "我喜欢看书。", source="chatgpt").action == "conflict"
    assert q._policy.load()["sequence"]["art"] == 7
    first = turn(q, "b", 8, "我喜欢看书", source="chatgpt")
    assert first.action == "review"
    assert q.decide(first.ticket, approve=True).action == "pause"
    assert turn(q, seq=10).action == "conflict"
    once(q, db, turn(q, seq=9))
    assert db.current_fact("lab.art").content == "我喜欢画画"
    assert not q.items()
    assert turn(q, "new", 100, "我爱散步").action == "review"


def test_concurrent_opposite_plans_cannot_mix(lab):
    q, reopen, _ = lab
    start(q, 2)
    plans = [{A: 8, B: 9}, {A: 9, B: 8}]
    gate = Barrier(2, timeout=5)

    def claim(plan):
        gate.wait()
        return reopen().bind_order("art", plan).action

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(claim, plans))
    assert sorted(results) == ["bound", "conflict"]
    winner = plans[results.index("bound")]
    waiting = reopen()._policy.load()["waiting"]
    assert {k: waiting[":".join(k)]["order"] for k in winner} == winner


def test_concurrent_variant_and_original(lab):
    q, reopen, db = lab
    start(q)
    gate = Barrier(2, timeout=5)

    def claim(eid):
        gate.wait()
        return turn(reopen(), eid, 8, "我喜欢画画" if eid == "a" else "我喜欢画画。")

    with ThreadPoolExecutor(max_workers=2) as pool:
        original, variant = pool.map(claim, ("a", "variant"))
    assert variant.action in {"conflict", "stale"}
    once(q, db, original)
    assert turn(q, seq=9).action == "replay"


def test_withdraw_full_queue_preserves_other_waiters_and_seen(lab, monkeypatch):
    q, reopen, db = lab
    monkeypatch.setattr(mod, "_MAX_EVENTS", 5)
    start(q, 2)
    assert turn(q, "fix2", 5, "刚才说反了", "fruit").action == "retract"
    assert turn(q, "pear", text="我喜欢吃梨", slot="fruit").action == "pause"
    with pytest.raises(OverflowError, match="event limit"):
        turn(q, "fresh", text="我喜欢蓝色", slot="color")
    snapshot = q._path.read_bytes()
    seen = q._policy.load()["seen"]
    assert q.withdraw("art").action == "veto"
    assert q.withdraw("art").action == "veto"
    q._path.write_bytes(snapshot)
    q = reopen()
    assert turn(q, seq=8).action == "skip"
    assert turn(q, "new", 9).action == "skip"
    assert turn(q, seq=100, slot="changed").action == "replay"
    state = q._policy.load()
    assert state["seen"] == seen and len(state["retired"]) == 2
    assert list(state["waiting"]) == ["operit:pear"]
    once(q, db, turn(q, "fresh", text="我喜欢蓝色", slot="color"))
    once(q, db, turn(q, "pear", 6, "我喜欢吃梨", "fruit"))
    assert db.current_fact("lab.art") is None


def test_discard_is_not_mute_and_does_not_reissue_bound_numbers(lab):
    q, reopen, db = lab
    start(q, 2)
    assert q.bind_order("art", {A: 8, B: 10}).action == "bound"
    assert q.discard_waiting("art").action == "discarded"
    q = reopen()
    assert turn(q, seq=11).action == "replay"
    assert turn(q, "b", 12, "我喜欢看书", source="chatgpt").action == "replay"
    assert turn(q, "new", 10, "我爱散步").action == "stale"
    once(q, db, turn(q, "new", 11, "我爱散步"))


def test_retirement_space_reserved_before_admission(lab, monkeypatch):
    q, reopen, db = lab
    monkeypatch.setattr(mod, "_MAX_RETIRED", 1)
    start(q)
    with pytest.raises(OverflowError, match="waiting history"):
        turn(q, "b", text="我喜欢看书")
    assert reopen().withdraw("art").action == "veto"
    assert turn(q, seq=8).action == "skip"
    once(q, db, turn(q, "fresh", 1, "我喜欢蓝色", "color"))


def test_no_approval_during_unresolved_order(lab):
    q, reopen, db = lab
    old = turn(q, "ready", 7, "我喜欢看书")
    assert q.decide(old.ticket, approve=True).action == "ready"
    assert turn(q).action == "pause"
    assert q.deliver_demo(old.ticket, db).action == "invalid"
    p, = q.items()
    assert q.decide(p.ticket, approve=True).action == "pause"
    assert turn(q, "control", 8, "刚才说反了").action == "pause"
    assert q._policy.load()["sequence"]["art"] == 7
    assert reopen().withdraw("art").action == "veto"
    assert not q.items() and not db.list_recent()


def test_capacity_boundary_with_bulk_fixture(lab):
    """Build a full encrypted fixture in one commit. Not a throughput test."""
    q, reopen, db = lab
    start(q)
    with q._edit() as state:
        waiting = state["waiting"]
        for i in range(mod._MAX_EVENTS - 2):
            waiting[f"operit:fixture{i}"] = dict(slot="art", identity=f"{i:064x}", order=None)
        assert len(waiting) + len(state["seen"]) == 8192
    with pytest.raises(OverflowError, match="event limit"):
        turn(q, "fresh", 1, "我喜欢蓝色", "color")
    assert reopen().withdraw("art").action == "veto"
    assert not q._policy.load()["waiting"]
    assert len(q._policy.load()["retired"]) == 8191
    assert turn(q, "fixture0", 9).action == "skip"
    assert turn(q, "fixture8189", 9, slot="color").action == "replay"
    once(q, db, turn(q, "fresh", 1, "我喜欢蓝色", "color"))


def test_withdraw_racing_completion_never_leaves_live_candidate(lab):
    q, reopen, db = lab
    start(q)
    gate = Barrier(2, timeout=5)

    def act(complete):
        gate.wait()
        return turn(reopen(), seq=8) if complete else reopen().withdraw("art")

    with ThreadPoolExecutor(max_workers=2) as pool:
        result, stopped = pool.map(act, (True, False))
    assert result.action in {"review", "skip"} and stopped.action == "veto"
    assert not q.items() and not q._policy.load()["waiting"]
    assert q.decide(result.ticket, approve=True).action == "invalid"
    assert turn(q, seq=9).action == "skip"
    once(q, db, turn(q, "fresh", 1, "我喜欢蓝色", "color"))


def test_unpublished_order_plan_is_quarantined(lab, monkeypatch):
    q, reopen, db = lab
    start(q, 2)

    def fault(*args):
        raise OSError("fixture persistence failure")

    monkeypatch.setattr(q._policy, "save", fault)
    with pytest.raises(OSError):
        q.bind_order("art", {A: 8, B: 9})
    with pytest.raises(ValueError, match="host policy behind database"):
        turn(reopen(), seq=8)
    assert not db.list_recent()


@pytest.mark.parametrize("other", [("operit", "b"), ("chatgpt", "a")])
@pytest.mark.parametrize("restore", [False, True])
def test_same_text_distinct_events_order_then_merge(lab, other, restore):
    q, reopen, db = lab
    start(q)
    snapshot = q._path.read_bytes()
    source, eid = other
    for _ in range(2):
        assert turn(q, eid, source=source).action == "pause"
    assert q.bind_order("art", {A: 9}).action == "conflict"
    assert q.bind_order("art", {A: 9, other: 8}).action == "bound"
    if restore:
        q._path.write_bytes(snapshot)
    q = reopen()
    assert turn(q, seq=8).action == "conflict"
    assert turn(q, seq=9).action == "pause"
    assert turn(q, "third", 8).action == "conflict"
    assert turn(q, eid, 8, "我喜欢画画。", source=source).action == "conflict"
    assert not q.items()
    first = turn(q, eid, 8, source=source)
    assert first.action == "review"
    assert q.decide(first.ticket, approve=True).action == "pause"
    assert turn(q, eid, 9, source=source).action == "replay"
    assert turn(q, seq=9, base_id=1).action == "conflict"
    q._clock = lambda: 1100
    second = turn(q, seq=9)
    assert second.action == "duplicate" and second.ticket == first.ticket
    proposal, = q.items()
    assert proposal.repeated and not proposal.ready and proposal.expires == 1900
    assert proposal.source == source
    assert turn(q, "third", 9).action == "stale"
    once(q, db, first)
    assert turn(q, seq=10).action == "replay"
    assert turn(q, eid, 10, source=source).action == "replay"
    assert not q.items() and len(db.list_recent()) == 1


def test_concurrent_equal_text_registration_and_retry(lab):
    q, reopen, db = lab
    assert turn(q, "fix", text="刚才说反了").action == "retract"
    gate = Barrier(4, timeout=5)

    def register(eid):
        gate.wait()
        return turn(reopen(), eid).action

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert list(pool.map(register, ["a", "b", "b", "a"])) == ["pause"] * 4
    assert q.bind_order("art", {A: 8, ("operit", "b"): 10}).action == "bound"
    first = turn(q, seq=8)
    assert turn(q, "b", 10).action == "duplicate"
    once(q, db, first)


def test_same_input_does_not_bypass_frozen_batch(lab):
    q, _, db = lab
    start(q)
    assert q.bind_order("art", {A: 8}).action == "bound"
    assert turn(q, "later").action == "pause"
    assert turn(q, "later", 8).action == "conflict"
    first = turn(q, seq=8)
    assert turn(q, "later", 9).action == "duplicate"
    once(q, db, first)


def test_same_text_different_base_versions_remain_separate(lab):
    q, _, db = lab
    start(q)
    assert turn(q, "b", base_id=3).action == "pause"
    assert q.bind_order("art", {A: 8, ("operit", "b"): 9}).action == "bound"
    first = turn(q, seq=8)
    assert turn(q, "b", 9, base_id=3).action == "review"
    assert {p.base_id for p in q.items()} == {None, 3}
    once(q, db, first)
    assert not q.items()


@pytest.mark.parametrize("mute", [False, True])
def test_same_text_partial_resolution_cannot_restore_abandoned_id(lab, mute):
    q, reopen, db = lab
    start(q)
    assert turn(q, "b").action == "pause"
    assert q.bind_order("art", {A: 8, ("operit", "b"): 9}).action == "bound"
    first = turn(q, seq=8)
    assert first.action == "review"
    snapshot = q._path.read_bytes()
    if mute:
        assert q.withdraw("art").action == "veto"
    else:
        assert q.discard_waiting("art").action == "discarded"
    q._path.write_bytes(snapshot)
    q = reopen()
    assert q.decide(first.ticket, approve=True).action == "invalid"
    assert turn(q, "b", 10, slot="other").action == "replay"
    if mute:
        assert turn(q, "b", 10).action == "skip"
        once(q, db, turn(q, "fresh", 10, "我喜欢蓝色", "color"))
    else:
        assert turn(q, "b", 10).action == "replay"
        assert turn(q, "fresh", 9).action == "stale"
        once(q, db, turn(q, "fresh", 10))
