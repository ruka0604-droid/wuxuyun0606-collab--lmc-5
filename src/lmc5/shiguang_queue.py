"""Opt-in encrypted offline review simulation. Synthetic events only.

One host-controlled queue per user/device. Caller holds a random 32-byte key
and a stable 16-byte binding outside the private queue directory. No listener,
key file, production writer, automatic approval or remote transport.
"""
from __future__ import annotations

import json
import os
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
import re
import secrets
import sqlite3
import stat
import time

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .shiguang import FactConflict, ShiguangStore
from .shiguang_selection import Choice, select

_FILE = "review-lab.sqlite"
_MAGIC = b"shiguang/review-lab/v1\0"
_MAX_BYTES = 2**21
_MAX_EVENTS = 8192
_MAX_SLOTS = 256
_TTL = 900
_DAY = 24 * 60 * 60
_DURABLE = re.compile(r"一直|每(?:周|年|个月)|长期|从小|多年来|始终|平时|通常|至今|以后")
_TRANSIENT = re.compile(r"^(?:今天|刚才|现在|此刻)?我(?:今天|刚才|现在|此刻)?(?:很|特别|好|有点)?"
                        r"(?:开心|幸福|感动|安心|难过|激动|高兴)[呀啊啦了]*$")
_CONTEXT = re.compile(r"因为|每当|一想起|每次|对我很重要|终于|第一次|首次|至今|还记得")
_RETRACT = re.compile(r"我说错了|说反了|开玩笑的|随口一说|(?:刚才|刚刚|上句|前面|之前|上一句).{0,12}说错")


def assess(text, *, role):
    """Classify priority for a human review queue. Strength never grants consent."""
    choice, excerpt = select(text, role=role)
    if (role == "user" and choice.action in {"skip", "suggest"} and isinstance(text, str)
            and len(text) <= 2048 and _RETRACT.search(text)):
        return Choice("retract", "撤销前一次提议，等待重新表述"), "", ""
    if not excerpt:
        return choice, "", ""
    if _TRANSIENT.fullmatch(excerpt):
        return Choice("skip", "只有一时情绪，缺少事件背景"), "", ""
    if choice.category == "change":
        cue = "观点出现变化"
    elif choice.category == "agreement":
        cue = "影响以后的约定"
    elif _DURABLE.search(excerpt):
        cue = "有长期或重复线索"
    elif _CONTEXT.search(excerpt):
        cue = "有具体经历或重要性线索"
    elif choice.category == "project":
        cue = "有明确研发结果"
    else:
        cue = "单次陈述"
    return choice, excerpt, cue


@dataclass(frozen=True)
class Item:
    ticket: str
    slot: str
    source: str
    category: str
    title: str
    content: str = field(repr=False)
    base_id: int | None
    cue: str
    expires: int
    ready: bool
    repeated: bool

    @property
    def priority(self):
        return "优先核对" if self.repeated or self.cue != "单次陈述" else "普通核对"


def _topic(slot):
    if not isinstance(slot, str) or not re.fullmatch(r"[a-z][a-z0-9_.-]{0,63}", slot):
        raise ValueError("expected opaque topic ID")


def _time(clock):
    now = clock()
    if type(now) not in (float, int) or not 0 <= now < 2**53:
        raise ValueError("invalid clock")
    return int(now)


class ReviewQueue:
    """SQLite serializes writers. Only a bounded authenticated blob reaches SQL."""

    def __init__(self, directory, *, key, binding, clock=time.time):
        if type(key) is not bytes or len(key) != 32:
            raise ValueError("expected a random 32-byte key")
        if type(binding) is not bytes or len(binding) != 16:
            raise ValueError("expected a 16-byte queue binding")
        self._path = Path(directory).absolute() / _FILE
        self._box = AESGCM(key)
        self._aad = _MAGIC + binding
        self._clock = clock

    @classmethod
    def create(cls, directory, **options):
        queue = cls(directory, **options)
        now = _time(queue._clock)
        queue._path.parent.mkdir(mode=0o700, exist_ok=False)
        fd = os.open(queue._path, os.O_RDWR | os.O_EXCL | os.O_CREAT, 0o600)
        os.close(fd)
        with closing(queue._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE sealed(id INTEGER PRIMARY KEY CHECK(id=1), body BLOB NOT NULL)")
            state = dict(now=now, items={}, seen={}, muted=[])
            db.execute("INSERT INTO sealed VALUES(1,?)", (queue._seal(state),))
        return queue

    def _connect(self):
        # Trusted private parent required. Do not follow a replaced leaf symlink.
        for path, kind in ((self._path.parent, stat.S_ISDIR), (self._path, stat.S_ISREG)):
            info = path.lstat()
            if (not kind(info.st_mode) or info.st_uid != os.geteuid()
                    or info.st_mode & 0o077 or (kind is stat.S_ISREG and info.st_nlink != 1)):
                raise PermissionError("private queue required")
        db = sqlite3.connect(self._path.as_uri() + "?mode=rw", uri=True, timeout=5)
        try:
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("PRAGMA temp_store=MEMORY")
            if db.execute("PRAGMA journal_mode").fetchone()[0] != "delete":
                raise ValueError("unexpected journal mode")
            return db
        except BaseException:
            db.close()
            raise

    def _seal(self, state):
        body = json.dumps(state, ensure_ascii=False, separators=(",", ":")).encode()
        if len(body) + 28 > _MAX_BYTES:
            raise OverflowError("offline queue full")
        nonce = secrets.token_bytes(12)
        return nonce + self._box.encrypt(nonce, body, self._aad)

    @contextmanager
    def _edit(self):
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT body FROM sealed WHERE id=1 AND length(body) BETWEEN 28 AND ?",
                             (_MAX_BYTES,)).fetchone()
            if not row or not isinstance(row[0], bytes):
                raise ValueError("invalid queue")
            blob = row[0]
            state = json.loads(self._box.decrypt(blob[:12], blob[12:], self._aad))
            now = _time(self._clock)
            if now < state["now"]:
                # An unreliable clock must not give an old approval extra life.
                state["items"].clear()
            state["now"] = now
            state["items"] = {s: p for s, p in state["items"].items() if p["expires"] > now}
            yield state
            db.execute("UPDATE sealed SET body=? WHERE id=1", (self._seal(state),))

    @staticmethod
    def _withdraw(state, slot):
        state["items"].pop(slot, None)
        if slot not in state["muted"]:
            state["muted"].append(slot)
        return Choice("veto", "该主题已暂停，未发送内容已撤回")

    def withdraw(self, slot):
        _topic(slot)
        with self._edit() as state:
            return self._withdraw(state, slot)

    def items(self):
        with self._edit() as state:
            items = [Item(**p) for p in state["items"].values()]
        return tuple(sorted(items, key=lambda p: (p.priority != "优先核对", p.expires)))

    def observe(self, *, source, role, turn_id, slot, text, base_id=None):
        """Only trusted host metadata. A later different claim cancels prior approval."""
        _topic(slot)
        if (source not in ("operit", "chatgpt") or not isinstance(turn_id, str)
                or not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", turn_id)
                or (base_id is not None and
                    (type(base_id) is not int or not 0 < base_id < 2**63))):
            raise ValueError("invalid event metadata")
        choice, excerpt, cue = assess(text, role=role)
        if not excerpt and choice.action not in {"veto", "retract"}:
            return choice
        event = source + ":" + turn_id
        with self._edit() as state:
            if choice.action == "veto":
                return self._withdraw(state, slot)
            if slot in state["muted"]:
                return Choice("skip", "主题已暂停")
            if event in state["seen"]:
                return Choice("replay", "已消费的事件编号")
            if choice.action == "retract":
                state["items"].pop(slot, None)
                if len(state["seen"]) < _MAX_EVENTS:
                    state["seen"][event] = 1
                return choice
            if len(state["seen"]) >= _MAX_EVENTS:
                raise OverflowError("event limit reached")
            old = state["items"].get(slot)
            if old is None and len(state["items"]) >= _MAX_SLOTS:
                raise OverflowError("topic limit reached")
            state["seen"][event] = 1
            if old and old["content"] == excerpt and old["base_id"] == base_id:
                old["repeated"] = True
                return Choice("duplicate", "重复提及，保留原到期时间", choice.category, old["ticket"])
            ticket = secrets.token_hex(16)
            state["items"][slot] = dict(
                ticket=ticket, slot=slot, source=source, category=choice.category,
                title=choice.reason, content=excerpt, base_id=base_id, cue=cue,
                expires=state["now"] + _TTL, ready=False, repeated=False)
            return Choice("review", "内容变化，需重新确认" if old else cue, choice.category, ticket)

    def decide(self, ticket, *, approve, hold_overnight=False):
        """A trusted action may explicitly hold an approved item for 24 hours."""
        if type(approve) is not bool or type(hold_overnight) is not bool:
            raise ValueError("boolean required")
        with self._edit() as state:
            p = next((p for p in state["items"].values() if p["ticket"] == ticket), None)
            if not p:
                return Choice("invalid", "候选已失效")
            if not approve:
                del state["items"][p["slot"]]
                return Choice("rejected", "已移除候选")
            if hold_overnight and not p["ready"]:
                p["expires"] = state["now"] + _DAY
            p["ready"] = True
            return Choice("ready", "已确认，等待模拟投递", p["category"], ticket)

    def deliver_demo(self, ticket, receiver: ShiguangStore):
        """Local in-memory receiver only. Stable request ID bridges a lost acknowledgement."""
        if type(receiver) is not ShiguangStore or any(
                row[2] for row in receiver.conn.execute("PRAGMA database_list")):
            raise ValueError("only an in-memory demo receiver is permitted")
        with self._edit() as state:
            p = next((p for p in state["items"].values() if p["ticket"] == ticket), None)
            if not p or not p["ready"]:
                return Choice("invalid", "无可投递的已确认项")
            try:
                record, created = receiver.write_fact(
                    source=p["source"], request_id="queue-lab:" + ticket,
                    fact_key="lab." + p["slot"], base_id=p["base_id"],
                    title=p["title"], content=p["content"], thread=p["category"])
            except FactConflict:
                del state["items"][p["slot"]]
                return Choice("conflict", "基准版本已变化，须重新读取并提议")
            del state["items"][p["slot"]]
            return Choice("sent", "模拟写入成功" if created else "无需新增版本",
                          p["category"], version=record.id)
