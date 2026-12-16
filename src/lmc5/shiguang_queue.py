"""Opt-in encrypted offline review simulation. Synthetic events only.

One host-controlled queue per user/device. Caller holds a random 32-byte key
and a stable 16-byte binding outside the private queue directory. No listener,
key file, production writer, automatic approval or remote transport.
"""
from __future__ import annotations

import json
from hashlib import sha256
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
from .shiguang_guard import Checkpoint
from .shiguang_policy import Policy

_FILE = "review-lab.sqlite"
_MAGIC = b"shiguang/review-lab/v3\0"
_MAX_BYTES = 2**21
_MAX_EVENTS = 8192
_MAX_SLOTS = 256
_TTL = 900
_DAY = 24 * 60 * 60
_DURABLE = re.compile(r"一直|每(?:周|年|个月)|长期|从小|多年来|始终|平时|通常|至今|以后")
_TRANSIENT = re.compile(r"^(?:今天|刚才|现在|此刻)?我(?:今天|刚才|现在|此刻)?(?:很|特别|好|有点)?"
                        r"(?:开心|幸福|感动|安心|难过|激动|高兴)[呀啊啦了]*$")
_CONTEXT = re.compile(r"因为|每当|一想起|每次|对我很重要|终于|第一次|首次|至今|还记得")



def assess(text, *, role):
    """Classify priority for a human review queue. Strength never grants consent."""
    choice, excerpt = select(text, role=role)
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
    uncertain: bool = False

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
        self._guard = Checkpoint(self._path.parent, key + binding)
        self._policy = Policy(self._guard.path, self._box, self._aad)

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
            state = dict(now=now, items={}, seen={}, muted=[], owner=queue._guard.owner,
                         blocked={}, sequence={}, barrier=[], waiting={}, epoch=0)
            blob = queue._seal(state)
            db.execute("INSERT INTO sealed VALUES(1,?)", (blob,))
        queue._policy.save(state, blob, create=True)
        queue._guard.create(blob)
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
    def _edit(self, attempted=None):
        with self._guard.locked() as guard, closing(self._connect()) as db:
            with db:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute("SELECT body FROM sealed WHERE id=1 AND length(body) BETWEEN 28 AND ?",
                                 (_MAX_BYTES,)).fetchone()
                if not row or not isinstance(row[0], bytes):
                    raise ValueError("invalid queue")
                blob = row[0]
                state = json.loads(self._box.decrypt(blob[:12], blob[12:], self._aad))
                restored = self._policy.recover(state, blob)
                mode, interrupted = self._guard.begin(guard, blob, state["owner"], attempted)
                now = _time(self._clock)
                state["owner"] = self._guard.owner
                if restored or now < state["now"] or mode == "rollback":
                    # Stale or withdrawn data must not be proposed again automatically.
                    state["items"].clear()
                state["now"] = now
                pending = {}
                for p in state["items"].values():
                    if p["expires"] <= now:
                        continue
                    if mode == "interrupted" and p["ready"]:
                        if sha256(p["ticket"].encode()).digest() != interrupted:
                            continue
                        # Only look up a receipt, never send to another receiver.
                        p.update(ready=False, uncertain=True)
                    elif mode != "current" and not p.get("uncertain"):
                        p.update(ready=False, ticket=secrets.token_hex(16))
                    pending[p["ticket"]] = p
                state["items"] = pending
                yield state
                state["epoch"] += 1
                fresh = self._seal(state)
                if db.execute("UPDATE sealed SET body=? WHERE id=1", (fresh,)).rowcount != 1:
                    raise ValueError("invalid queue")
            self._policy.save(state, fresh)
            self._guard.publish(guard, fresh)

    @staticmethod
    def _matching(state, slot):
        return [p for p in state["items"].values() if p["slot"] == slot]

    @staticmethod
    def _rotate(state, p):
        state["items"].pop(p["ticket"])
        p.update(ticket=secrets.token_hex(16), ready=False)
        state["items"][p["ticket"]] = p

    @staticmethod
    def _fingerprint(slot, text):
        return sha256((slot + "\\0" + text).encode()).hexdigest()

    def _cancel(self, state, slot, reason="veto"):
        matches = self._matching(state, slot)
        for p in matches:
            del state["items"][p["ticket"]]
            state["blocked"][self._fingerprint(slot, p["content"])] = reason
        return matches

    def withdraw(self, slot):
        """Only this trusted control mutes the entire topic persistently."""
        _topic(slot)
        with self._edit() as state:
            self._cancel(state, slot)
            if slot not in state["muted"]:
                state["muted"].append(slot)
            return Choice("veto", "已暂停该主题并清除未发送候选")

    def items(self):
        with self._edit() as state:
            items = [Item(**p) for p in state["items"].values()]
        return tuple(sorted(items, key=lambda p: (p.priority != "优先核对", p.expires)))

    def observe(self, *, source, role, turn_id, slot, text, base_id=None, sequence=None):
        """Optional sequence must come from one trusted ordering domain for this topic."""
        _topic(slot)
        if (source not in ("operit", "chatgpt") or not isinstance(turn_id, str)
                or not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", turn_id)
                or any(n is not None and (type(n) is not int or not 0 < n < 2**63)
                       for n in (base_id, sequence))):
            raise ValueError("invalid event metadata")
        choice, excerpt, cue = assess(text, role=role)
        if not excerpt and choice.action not in {"veto", "retract", "pause"}:
            return choice
        event = source + ":" + turn_id
        # Include the full input, not just its selected clause. No raw turn is retained.
        identity = sha256(json.dumps([source, role, slot, base_id, text],
                                     separators=(",", ":")).encode()).hexdigest()
        with self._edit() as state:
            if slot in state["muted"]:
                return Choice("skip", "主题已暂停")
            if (excerpt and sequence is None and
                    state["blocked"].get(self._fingerprint(slot, excerpt)) == "veto"):
                return Choice("skip", "先前已拒绝留存")
            if event in state["seen"] and choice.action != "veto":
                if (choice.action not in {"pause", "retract"} or
                        state["seen"][event] == choice.action):
                    return Choice("replay", "已消费的事件编号")
            waiting = state["waiting"]
            if event in waiting and waiting[event] != identity:
                return Choice("conflict", "补充顺序时事件内容或主题不一致")
            if event not in waiting and identity in waiting.values():
                return Choice("conflict", "请使用原事件编号补充顺序")
            last = state["sequence"].get(slot)
            if last is not None and sequence is not None and sequence <= last:
                return Choice("stale", "主题序号已过期")
            old = self._matching(state, slot)
            needs_order = (sequence is None and
                           (last is not None or (excerpt and slot in state["barrier"])))
            if (choice.action == "pause" or needs_order
                    or (choice.action == "retract" and len(old) > 1)):
                if needs_order and excerpt:
                    if event in waiting:
                        return Choice("pause", "等待可信顺序")
                    if len(state["seen"]) + len(waiting) >= _MAX_EVENTS:
                        raise OverflowError("event limit reached")
                    waiting[event] = identity
                for p in old:
                    if not p["uncertain"]:
                        self._rotate(state, p)
                return Choice("pause" if old or needs_order else "skip",
                              "有疑问或顺序不明，暂停并重新核对")
            if event not in waiting and len(state["seen"]) + len(waiting) >= _MAX_EVENTS and excerpt:
                raise OverflowError("event limit reached")
            if excerpt and any(p["uncertain"] for p in old):
                return Choice("pause", "需先核对接收端回执")
            waiting.pop(event, None)
            if len(state["seen"]) + len(waiting) < _MAX_EVENTS:
                state["seen"][event] = choice.action
            if sequence is not None:
                state["sequence"][slot] = sequence
            if choice.action in {"veto", "retract"}:
                if not self._cancel(state, slot, choice.action) and sequence is None and slot not in state["barrier"]:
                    state["barrier"].append(slot)
                return choice
            if self._fingerprint(slot, excerpt) in state["blocked"] and sequence is None:
                return Choice("skip", "先前已撤回的内容")
            for p in old:
                if p["content"] == excerpt and p["base_id"] == base_id:
                    p["repeated"] = True
                    return Choice("duplicate", "重复提及，保留原到期时间", choice.category, p["ticket"])
            if len(state["items"]) >= _MAX_SLOTS:
                raise OverflowError("candidate limit reached")
            # Unordered alternatives coexist. Neither inherits permission.
            for p in old:
                if p["ready"]:
                    self._rotate(state, p)
            ticket = secrets.token_hex(16)
            state["items"][ticket] = dict(
                ticket=ticket, slot=slot, source=source, category=choice.category,
                title=choice.reason, content=excerpt, base_id=base_id, cue=cue,
                expires=state["now"] + _TTL, ready=False, repeated=False, uncertain=False)
            return Choice("review", "同主题候选待选择" if old else cue, choice.category, ticket)

    def decide(self, ticket, *, approve, hold_overnight=False):
        """Only a host decision on a live ticket may authorise a write."""
        if type(approve) is not bool or type(hold_overnight) is not bool:
            raise ValueError("boolean required")
        with self._edit() as state:
            p = state["items"].get(ticket)
            if not p:
                return Choice("invalid", "候选已失效")
            if not approve:
                del state["items"][ticket]
                return Choice("rejected", "已移除候选")
            if p["uncertain"]:
                return Choice("invalid", "回执待核对，不可再次授权")
            for other in self._matching(state, p["slot"]):
                if other is not p:
                    del state["items"][other["ticket"]]
            if hold_overnight and not p["ready"]:
                p["expires"] = state["now"] + _DAY
            p["ready"] = True
            return Choice("ready", "已确认，等待模拟投递", p["category"], ticket)

    def deliver_demo(self, ticket, receiver: ShiguangStore):
        """An uncertain operation can only be reconciled by reading its existing receipt."""
        if type(receiver) is not ShiguangStore or any(
                row[2] for row in receiver.conn.execute("PRAGMA database_list")):
            raise ValueError("only an in-memory demo receiver is permitted")
        if not isinstance(ticket, str) or not re.fullmatch("[0-9a-f]{32}", ticket):
            return Choice("invalid", "无效票据")
        with self._edit(attempted=ticket) as state:
            p = state["items"].get(ticket)
            if p and p["uncertain"]:
                row = receiver.conn.execute(
                    "SELECT memory_id FROM shiguang_requests WHERE request_id=?",
                    ("queue-lab:" + ticket,)).fetchone()
                if row is None:
                    return Choice("uncertain", "未找到原回执，禁止补写")
                del state["items"][ticket]
                return Choice("reconciled", "已核对现有回执", p["category"], version=row[0])
            if not p or not p["ready"]:
                return Choice("invalid", "无可投递的已确认项")
            try:
                record, created = receiver.write_fact(
                    source=p["source"], request_id="queue-lab:" + ticket,
                    fact_key="lab." + p["slot"], base_id=p["base_id"],
                    title=p["title"], content=p["content"], thread=p["category"])
            except FactConflict:
                del state["items"][ticket]
                return Choice("conflict", "基准版本已变化，须重新读取并提议")
            del state["items"][ticket]
            return Choice("sent", "模拟写入成功" if created else "无需新增版本",
                          p["category"], version=record.id)
