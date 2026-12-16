"""Offline V0.5.2 acceptance. Only fictitious turns, no host keys or live storage."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import pytest

if os.name != "posix" or sys.version_info < (3, 11):
    pytest.skip("POSIX offline review", allow_module_level=True)
pytest.importorskip("cryptography")
from cryptography.exceptions import InvalidTag
from lmc5.shiguang import ShiguangStore
from lmc5.shiguang_queue import ReviewQueue
from lmc5.shiguang_selection import SelectionLab


@pytest.fixture
def case(tmp_path):
    opts = dict(key=secrets.token_bytes(32), binding=secrets.token_bytes(16),
                clock=lambda: 5000)
    folder = tmp_path / "trial"
    q = ReviewQueue.create(folder, **opts)
    with ShiguangStore(":memory:") as db:
        db.init()
        yield q, db, lambda: ReviewQueue(folder, **opts), opts


def turn(q, text="我一直喜欢画画", slot="art", eid=None, **meta):
    return q.observe(role="user", source="chatgpt", turn_id=eid or secrets.token_hex(8),
                     text=text, slot=slot, **meta)


def approve(q, item):
    assert item.action == "review"
    assert q.decide(item.ticket, approve=True).action == "ready"
    return item.ticket


def once(q, db, ticket):
    assert q.deliver_demo(ticket, db).action == "sent"
    assert q.deliver_demo(ticket, db).action == "invalid"
    assert len(db.list_recent()) == 1


@pytest.mark.parametrize("text", [
    "朋友说：“别保存他的画。”但我收回那句。",
    "她说「我收回刚才的话」，不过我也想撤销上句。",
    "我收回前面那句。朋友说：“别记他的事。”",
    "他说：“老师说‘我说错了’。”我也说反了。",
    '同学说:"别存他的资料",我现在要取消那条。',
    "同学说：“别记他的茶单。但我收回那句。",
    "我说“我收回”是认真的。",
])
def test_mixed_or_incomplete_quote_invalidates_old_ticket(case, text):
    q, db, reopen, _ = case
    old = approve(q, turn(q))
    assert turn(q, text).action == "pause"
    assert reopen().deliver_demo(old, db).action == "invalid"
    assert q.decide(old, approve=True).action == "invalid"
    assert not db.list_recent()
    fresh, = q.items()
    assert not fresh.ready and fresh.ticket != old
    assert q.decide(fresh.ticket, approve=True).action == "ready"
    once(q, db, fresh.ticket)
    with SelectionLab() as lab:
        t = turn(lab).ticket
        assert turn(lab, text).action == "pause"
        assert lab.decide(t, approve=True).action == "invalid"


@pytest.mark.parametrize("text", [
    "同学说：“别记他的茶单。”", '老师说:"我收回之前的话"。',
    "她说「我收回刚才的话」，但我不想撤销上句。",
    "朋友说：“我说错了。”我没有要求撤回这条。",
    "她说：“老师说‘我收回那句’。”",
])
def test_quote_only_or_negated_keeps_decision(case, text):
    q, db, _, _ = case
    ticket = approve(q, turn(q))
    assert turn(q, text).action == "skip"
    once(q, db, ticket)


@pytest.mark.parametrize("restore_guard", [False, True])
def test_old_queue_preserves_restrictions_and_unrelated_activity(case, restore_guard):
    q, db, reopen, _ = case
    old = approve(q, turn(q))
    previous = q._path.read_bytes()
    marker = q._guard.path.read_bytes()
    q.withdraw("art")
    turn(q, "我爱散步", "walk", eid="prior")
    turn(q, "刚才说反了", "walk")
    turn(q, "我喜欢吃苹果", "fruit", sequence=20)
    turn(q, "刚才说反了", "drink")
    q._path.write_bytes(previous)
    if restore_guard:
        q._guard.path.write_bytes(marker)
    q = reopen()
    assert q.deliver_demo(old, db).action == "invalid"
    assert turn(q, "我更喜欢画画", sequence=99).action == "skip"
    assert turn(q, "我爱散步", "walk", eid="prior").action == "replay"
    assert turn(q, "我爱散步", "walk", eid="other").action == "skip"
    assert turn(q, "我喜欢吃梨", "fruit", sequence=19).action == "stale"
    assert turn(q, "我喜欢喝白茶", "drink").action == "pause"
    assert not q.items()
    once(q, db, approve(q, turn(q, "我喜欢蓝色", "color")))
    assert turn(reopen(), "我喜欢水彩画").action == "skip"


def test_new_host_after_restore(case):
    q, _, _, opts = case
    original = q._path.read_bytes()
    q.withdraw("art")
    q._path.write_bytes(original)
    code = """
import json,sys
from lmc5.shiguang_queue import ReviewQueue
key, binding = json.load(sys.stdin)
q = ReviewQueue("trial", key=bytes.fromhex(key), binding=bytes.fromhex(binding),
                clock=lambda: 5001)
r = q.observe(source="operit", role="user", slot="art", turn_id="again", text="我喜欢画画")
assert r.action == "skip" and not q.items()
"""
    subprocess.run([sys.executable, "-B", "-c", code], check=True, text=True,
                   cwd=q._path.parent.parent, timeout=15,
                   env={"PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")},
                   input=json.dumps([opts["key"].hex(), opts["binding"].hex()]))


@pytest.mark.parametrize("fault", ["missing", "mode", "changed", "old"])
def test_invalid_host_policy_stops_delivery(case, fault):
    q, db, reopen, _ = case
    path = q._policy.path
    previous = path.read_bytes()
    ticket = approve(q, turn(q))
    data = path.read_bytes()
    assert path.parent != q._path.parent
    assert path.stat().st_mode & 0o777 == 0o600
    for marker in ("art", "我一直喜欢画画", "chatgpt", ticket):
        assert marker.encode() not in data
    if fault == "missing":
        path.unlink()
    elif fault == "mode":
        path.chmod(0o644)
    elif fault == "changed":
        path.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
    else:
        path.write_bytes(previous)
    with pytest.raises((OSError, InvalidTag, ValueError)):
        reopen().deliver_demo(ticket, db)
    assert not db.list_recent()


def test_pause_resume_exact_turn_across_reopen_and_restore(case):
    q, db, reopen, _ = case
    initial = q._path.read_bytes()
    turn(q, "更正一下，我刚才弄反了")
    assert turn(q, eid="u").action == "pause"
    q._path.write_bytes(initial)
    q = reopen()
    assert turn(q, eid="u").action == "pause"
    assert turn(q, eid="u", slot="other", sequence=3).action == "conflict"
    assert turn(q, eid="u", base_id=5, sequence=3).action == "conflict"
    assert turn(q, "今天下雨了。我一直喜欢画画", eid="u", sequence=3).action == "conflict"
    assert turn(q, eid="new-id", sequence=3).action == "conflict"
    ticket = approve(q, turn(q, eid="u", sequence=3))
    once(q, db, ticket)
    assert turn(q, eid="u", sequence=4).action == "replay"
    assert turn(q, eid="new-id", sequence=2).action == "stale"


def test_resume_after_sequence_has_already_been_established(case):
    q, db, _, _ = case
    assert turn(q, "刚才说反了", sequence=42).action == "retract"
    assert turn(q, eid="m").action == "pause"
    assert turn(q, eid="m", sequence=41).action == "stale"
    once(q, db, approve(q, turn(q, eid="m", sequence=43)))


def test_concurrent_metadata_completion(case):
    q, db, reopen, _ = case
    turn(q, "刚才说反了")
    assert turn(q, eid="u").action == "pause"
    with ThreadPoolExecutor(max_workers=3) as pool:
        responses = list(pool.map(lambda _: turn(reopen(), eid="u", sequence=4), range(6)))
    assert sorted(r.action for r in responses) == ["replay"] * 5 + ["review"]
    once(q, db, approve(q, next(r for r in responses if r.action == "review")))


def test_pending_cannot_undo_host_withdrawal(case):
    q, _, reopen, _ = case
    turn(q, "刚才说反了")
    assert turn(q, eid="u").action == "pause"
    q.withdraw("art")
    assert turn(reopen(), eid="u", sequence=4).action == "skip"
    assert not q.items()


def test_policy_publish_interrupted(case, monkeypatch):
    q, db, reopen, _ = case
    old = approve(q, turn(q))
    def fail(*_):
        raise OSError("test policy save failed")
    with monkeypatch.context() as patch:
        patch.setattr(q._policy, "save", fail)
        with pytest.raises(OSError):
            q.withdraw("art")
    with pytest.raises(ValueError, match="isolate"):
        reopen().deliver_demo(old, db)
    assert not db.list_recent()
