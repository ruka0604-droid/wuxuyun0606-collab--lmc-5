"""Fictional input only. No real host, account, credentials or persisted receiver."""
import errno
import json
import os
from pathlib import Path
import secrets
import signal
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest

if os.name != "posix" or sys.version_info < (3, 11):
    pytest.skip("POSIX lab", allow_module_level=True)
pytest.importorskip("cryptography")
from cryptography.exceptions import InvalidTag

from lmc5.shiguang import ShiguangStore
from lmc5.shiguang_queue import ReviewQueue


@pytest.fixture
def opts():
    return dict(key=secrets.token_bytes(32), binding=secrets.token_bytes(16),
                clock=lambda: 1000)


@pytest.fixture
def q(tmp_path, opts):
    return ReviewQueue.create(tmp_path / "q", **opts)


@pytest.fixture
def db():
    with ShiguangStore(":memory:") as receiver:
        receiver.init()
        yield receiver


def offer(q, text="我喜欢吃星星果", slot="fruit", source="chatgpt", role="user",
          event=None, base_id=None):
    return q.observe(source=source, role=role, turn_id=event or secrets.token_hex(8),
                     slot=slot, text=text, base_id=base_id)


def confirm(q, **kwargs):
    result = offer(q, **kwargs)
    assert result.action == "review"
    assert q.decide(result.ticket, approve=True).action == "ready"
    return result.ticket


@pytest.mark.parametrize("phrase", [
    "那句收回", "算了不记", "刚刚那句作废", "别\u200b记",
    "请别把刚才" + "看见花朵时的一小段" * 10 + "记入档案",
    "请勿留存", "这件事我不希望你记下", "我喜欢喝红茶。请把那句收回",
])
def test_veto_before_delivery(q, opts, tmp_path, db, phrase):
    ticket = confirm(q, event="a")
    other = offer(q, "我喜欢画画", "art")
    assert offer(q, phrase, event="a").action == "veto"
    new = ReviewQueue(tmp_path / "q", **opts)
    assert new.deliver_demo(ticket, db).action == "invalid"
    assert new.decide(ticket, approve=True).action == "invalid"
    assert offer(new, source="operit").action == "skip"
    assert offer(new, event="a").action == "skip"
    assert [p.ticket for p in new.items()] == [other.ticket]
    assert db.current_fact("lab.fruit") is None


@pytest.mark.parametrize("phrase", [
    "我特别喜欢写日记", "我喜欢把纸张分别存放", "我们第一次到了别人的记忆馆",
    "我不喜欢写日记", "我喜欢在告别时留下照片", "我们第一次学会了区分不同类别的记录",
])
def test_not_a_veto(q, phrase):
    assert offer(q, phrase).action == "review"


@pytest.mark.parametrize("phrase", [
    "上句我说错了", "刚才说反了", "刚刚说错了", "只是随口一说", "开玩笑的",
])
def test_correction_withdraws_approval_but_allows_new_turn(q, db, phrase):
    old = confirm(q, event="x")
    assert offer(q, phrase, event="y").action == "retract"
    assert q.deliver_demo(old, db).action == "invalid"
    assert offer(q, event="x").action == "replay"
    new = offer(q, "我喜欢吃青云果")
    assert offer(q, phrase, event="y").action == "replay"
    assert q.items()[0].ticket == new.ticket


@pytest.mark.parametrize("phrase", [
    "同事说我们第一次拿了奖", "我喜欢喝红茶，不过仅今天如此",
    "我喜欢喝绿茶，其实是替朋友举的例子", "朋友说我们第一次看见火山",
    "今天我很开心", "我很幸福", "我喜欢画画吗？", "我喜欢喝红茶。我的验证码是样例",
    "我喜欢听音乐。密码是虚构的", "如果我喜欢画画", "我喜欢蓝色。我喜欢白色。",
])
def test_noise_never_queued(q, phrase):
    assert offer(q, phrase).action in {"skip", "block"}
    assert not q.items()


@pytest.mark.parametrize("role", ["assistant", "tool", "system", "unknown"])
def test_untrusted_speaker(q, role):
    old = confirm(q)
    assert offer(q, "别记了", role=role).action == "skip"
    assert offer(q, role=role).action == "skip"
    assert q.items()[0].ticket == old


@pytest.mark.parametrize("phrase,expected", [
    ("我们第一次看见紫色流星", "moment"), ("我从小就很怀念山里的小屋", "feeling"),
    ("我一直喜欢画画", "preference"), ("我们约好春天一起登山", "agreement"),
    ("我终于学会了做木船", "growth"), ("我改变了看法", "change"),
    ("海风项目联调已经通过", "project"),
])
def test_priority_is_not_consent(q, db, phrase, expected):
    first = offer(q)
    other = offer(q, phrase, slot="other")
    high, ordinary = q.items()
    assert high.ticket == other.ticket and high.priority == "优先核对"
    assert high.category == expected and ordinary.ticket == first.ticket
    assert not high.ready and q.deliver_demo(high.ticket, db).action == "invalid"


def test_repeat_is_not_consent_and_does_not_renew(q, tmp_path, opts, db):
    first = offer(q, event="a")
    other = ReviewQueue(tmp_path / "q", **dict(opts, clock=lambda: 1899))
    assert offer(other, event="a").action == "replay"
    assert offer(other, event="a", source="operit").action == "duplicate"
    p, = other.items()
    assert p.repeated and not p.ready and p.ticket == first.ticket
    assert p.priority == "优先核对" and p.expires == 1900
    assert other.decide(first.ticket, approve=True).action == "ready"
    expired = ReviewQueue(tmp_path / "q", **dict(opts, clock=lambda: 1900))
    assert expired.deliver_demo(first.ticket, db).action == "invalid"
    assert offer(expired, event="a").action == "replay"
    assert not expired.items()


def test_clock_rollback(q, tmp_path, opts, db):
    old = confirm(q)
    other = ReviewQueue(tmp_path / "q", **dict(opts, clock=lambda: 999))
    assert other.deliver_demo(old, db).action == "invalid"
    assert not q.items()


def test_changed_content_invalidates_approval(q, db):
    a = confirm(q)
    b = offer(q, "我偏爱风铃果", source="operit")
    assert q.deliver_demo(a, db).action == "invalid"
    assert q.deliver_demo(b.ticket, db).action == "invalid"
    assert db.current_fact("lab.fruit") is None
    assert q.decide(b.ticket, approve=False).action == "rejected"
    # Unordered alternatives are retained for review, never silently reinstated.
    remaining, = q.items()
    assert remaining.ticket != a and not remaining.ready
    assert remaining.content == "我喜欢吃星星果"
    assert q.deliver_demo(remaining.ticket, db).action == "invalid"
    assert q.decide(remaining.ticket, approve=False).action == "rejected"
    assert not q.items()


def test_delivery_conflict_and_history(q, db):
    a = q.deliver_demo(confirm(q), db).version
    assert a
    stale = confirm(q, text="我偏爱风铃果", base_id=a)
    b, _ = db.write_fact(request_id="manual", source="operit", fact_key="lab.fruit",
                         title="偏好", content="雪果", base_id=a)
    assert q.deliver_demo(stale, db).action == "conflict"
    assert not q.items() and db.current_fact("lab.fruit").id == b.id
    c = q.deliver_demo(confirm(q, base_id=b.id), db).version
    assert c > b.id > a
    assert db.get_memory(c).content == db.get_memory(a).content


def test_lost_ack_and_reopen(q, opts, tmp_path, db, monkeypatch):
    t = confirm(q)
    def fail(_):
        raise OSError(errno.ENOSPC, "synthetic failure")
    with monkeypatch.context() as patch:
        patch.setattr(q, "_seal", fail)
        with pytest.raises(OSError):
            q.deliver_demo(t, db)
    # Receiver committed, queue transaction did not. Preserve the request identity.
    row = db.current_fact("lab.fruit")
    new = ReviewQueue(tmp_path / "q", **opts)
    assert new.items()[0].ticket == t
    assert new.deliver_demo(t, db).version == row.id
    assert len(db.list_recent()) == 1 and not new.items()
    assert new.deliver_demo(t, db).action == "invalid"


def test_storage_error_before_approval(q, monkeypatch, db):
    ticket = offer(q).ticket
    def fail(_):
        raise OSError(errno.ENOSPC, "synthetic failure")
    with monkeypatch.context() as patch:
        patch.setattr(q, "_seal", fail)
        with pytest.raises(OSError):
            q.decide(ticket, approve=True)
    assert not q.items()[0].ready
    assert q.deliver_demo(ticket, db).action == "invalid"


def test_two_instances_no_clobber(q, opts, tmp_path):
    def insert(i):
        other = ReviewQueue(tmp_path / "q", **opts)
        return offer(other, slot=f"fruit{i}").ticket
    with ThreadPoolExecutor(max_workers=4) as pool:
        tickets = set(pool.map(insert, range(24)))
    assert len(tickets) == 24 and {p.ticket for p in q.items()} == tickets


def test_two_instances_replay(q, opts, tmp_path):
    def insert(_):
        return offer(ReviewQueue(tmp_path / "q", **opts), event="same").action
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(insert, range(12)))
    assert results.count("review") == 1 and results.count("replay") == 11
    assert len(q.items()) == 1


def test_no_plaintext_or_reused_nonce(q, tmp_path, opts):
    t = confirm(q, event="fictitious_event_97")
    p, = q.items()
    assert p.content not in repr(p)
    path = tmp_path / "q" / "review-lab.sqlite"
    for marker in (p.content, p.content.encode("unicode_escape").decode(), t,
                   "fictitious_event_97", "chatgpt", "fruit"):
        assert marker.encode() not in path.read_bytes()
    assert opts["key"] not in path.read_bytes()
    assert path.stat().st_mode & 0o777 == 0o600
    assert path.parent.stat().st_mode & 0o777 == 0o700
    with closing(sqlite3.connect(path)) as conn:
        def nonce():
            return conn.execute("SELECT body FROM sealed").fetchone()[0][:12]
        before = nonce()
        q.items()
        assert nonce() != before


@pytest.mark.parametrize("field,size", [("binding", 16), ("key", 32)])
def test_wrong_context(q, opts, tmp_path, field, size):
    t = confirm(q)
    other = ReviewQueue(tmp_path / "q", **dict(opts, **{field: secrets.token_bytes(size)}))
    with pytest.raises(InvalidTag):
        other.items()
    assert q.items()[0].ticket == t


@pytest.mark.parametrize("damage", ["bit", "short", "remove"])
def test_tamper_no_silent_reset(q, damage):
    confirm(q)
    with closing(sqlite3.connect(q._path)) as db, db:
        data = db.execute("SELECT body FROM sealed").fetchone()[0]
        if damage == "remove":
            db.execute("DELETE FROM sealed")
        else:
            data = data[:12] if damage == "short" else data[:-1] + bytes([data[-1] ^ 1])
            db.execute("UPDATE sealed SET body=?", (data,))
    damaged = q._path.read_bytes()
    with pytest.raises((ValueError, InvalidTag)):
        q.items()
    assert damaged == q._path.read_bytes()


def test_file_guards(q, opts, tmp_path):
    with pytest.raises(FileExistsError):
        ReviewQueue.create(tmp_path / "q", **opts)
    with pytest.raises(FileNotFoundError):
        ReviewQueue(tmp_path / "absent", **opts).items()
    q._path.chmod(0o644)
    with pytest.raises(PermissionError):
        q.items()
    q._path.chmod(0o600)
    saved = q._path.rename(tmp_path / "saved")
    q._path.symlink_to(saved)
    with pytest.raises(PermissionError):
        q.items()


def test_no_disk_receiver(q, tmp_path):
    t = confirm(q)
    with ShiguangStore(tmp_path / "fictional.sqlite") as disk:
        disk.init()
        with pytest.raises(ValueError):
            q.deliver_demo(t, disk)
        assert not disk.list_recent()
    assert q.items()[0].ready


def test_new_process_and_abrupt_exit(q, opts, tmp_path):
    child = """
import json, os, signal, sys
from lmc5.shiguang_queue import ReviewQueue
key, binding = json.load(sys.stdin)
q = ReviewQueue('q', key=bytes.fromhex(key), binding=bytes.fromhex(binding), clock=lambda:1000)
if sys.argv[1] == 'offer':
    q.observe(source='operit', turn_id='first', slot='art', role='user', text='我一直喜欢画画')
elif sys.argv[1] == 'interrupt':
    with q._connect() as db:
        db.execute('BEGIN IMMEDIATE')
        db.execute('UPDATE sealed SET body=zeroblob(300000)')
        os.kill(os.getpid(), signal.SIGKILL)
elif sys.argv[1] == 'withdraw':
    q.withdraw('art')
else:
    assert not q.items()
"""
    def run(mode):
        return subprocess.run(
            [sys.executable, "-B", "-c", child, mode], cwd=tmp_path,
            env={"PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")},
            input=json.dumps([opts["key"].hex(), opts["binding"].hex()]),
            text=True, timeout=20, capture_output=True)
    assert run("offer").returncode == 0
    p, = q.items()
    assert p.content == "我一直喜欢画画"
    assert run("interrupt").returncode == -signal.SIGKILL
    assert q.items() == (p,)
    assert run("withdraw").returncode == run("verify").returncode == 0
    assert offer(q, "我一直喜欢画画", "art").action == "skip"


def test_overnight_requires_explicit_action(q, tmp_path, opts, db):
    normal = confirm(q)
    explicit = offer(q, text="我一直喜欢画画", slot="hobby")
    t = explicit.ticket
    with pytest.raises(ValueError):
        q.decide(t, approve=True, hold_overnight="yes")
    assert q.decide(t, approve=True, hold_overnight=True).action == "ready"
    later = ReviewQueue(tmp_path / "q", **dict(opts, clock=lambda: 1000 + 43200))
    assert later.deliver_demo(normal, db).action == "invalid"
    assert later.deliver_demo(t, db).action == "sent"
    assert db.current_fact("lab.hobby").content == "我一直喜欢画画"
    assert db.current_fact("lab.fruit") is None


def test_overnight_expiry_is_bounded(q, tmp_path, opts, db):
    ticket = offer(q).ticket
    q.decide(ticket, approve=True, hold_overnight=True)
    near = ReviewQueue(tmp_path / "q", **dict(opts, clock=lambda: 1000 + 86399))
    assert offer(near, source="operit").action == "duplicate"
    near.decide(ticket, approve=True, hold_overnight=True)
    assert near.items()[0].expires == 1000 + 86400
    expired = ReviewQueue(tmp_path / "q", **dict(opts, clock=lambda: 1000 + 86400))
    assert expired.deliver_demo(ticket, db).action == "invalid"


def test_overnight_veto(q, opts, tmp_path, db):
    ticket = offer(q, event="initial").ticket
    q.decide(ticket, approve=True, hold_overnight=True)
    later = ReviewQueue(tmp_path / "q", **dict(opts, clock=lambda: 1000 + 36000))
    assert offer(later, "之前那句收回", source="operit").action == "veto"
    new = ReviewQueue(tmp_path / "q", **dict(opts, clock=lambda: 1000 + 72000))
    assert not new.items()
    assert new.deliver_demo(ticket, db).action == "invalid"
    assert not db.list_recent()


def test_approval_cannot_be_extended_afterwards(q, db):
    t = confirm(q)
    q.decide(t, approve=True, hold_overnight=True)
    assert q.items()[0].expires == 1900
    q.decide(t, approve=False)
    assert q.deliver_demo(t, db).action == "invalid"
