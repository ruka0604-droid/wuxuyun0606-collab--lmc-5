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
from threading import Lock, local

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .shiguang import FactConflict, ShiguangStore
from .shiguang_selection import Choice, _needs_target, select
from .shiguang_guard import Checkpoint
from .shiguang_entry import (Admission, DeliveryState, EntryGate, EntryIsolated,
                             frozen)
from .shiguang_policy import Policy
from .shiguang_receipts import (ReceiptLedger, payload_hash, record_invocation, request_id,
                                verified_version)

_FILE = "review-lab.sqlite"
_MAGIC = b"shiguang/review-lab/v5\0"
_MAX_BYTES = 2**21
_MAX_EVENTS = 8192
_MAX_RETIRED = 8192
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
    expiry_fixed: bool = False
    frozen: bool = False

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


def _event(source, turn_id):
    if (source not in ("operit", "chatgpt") or not isinstance(turn_id, str)
            or not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", turn_id)):
        raise ValueError("invalid event identity")
    return source + ":" + turn_id


def _pending(state, slot):
    return {event: entry for event, entry in state["waiting"].items()
            if entry["slot"] == slot}


def _retire(state, slot):
    # Each waiter reserved one retirement record at registration. Removing
    # work never requires free event capacity or deleting replay history.
    for event, entry in _pending(state, slot).items():
        del state["waiting"][event]
        state["retired"].append(sha256(event.encode()).hexdigest())
        if entry["order"] is not None:
            state["sequence"][slot] = max(entry["order"], state["sequence"].get(slot, 0))


class ReceiptCapacityError(OverflowError):
    """Reported only after the unsent candidate has been durably rekeyed."""

    code = "receipt_full"

    def __init__(self):
        super().__init__("回执已满，本次未发送。候选已换票，须在原期限内重新审批")


@dataclass(frozen=True)
class RecoveryNotice:
    slot: str = field(repr=False)
    code: str
    reason: str


class ReviewQueue:
    """SQLite serializes writers. Only a bounded authenticated blob reaches SQL."""

    def __init__(self, directory, *, key, binding, clock=time.time, host_directory=None):
        if type(key) is not bytes or len(key) != 32:
            raise ValueError("expected a random 32-byte key")
        if type(binding) is not bytes or len(binding) != 16:
            raise ValueError("expected a 16-byte queue binding")
        self._path = Path(directory).absolute() / _FILE
        self._box = AESGCM(key)
        self._aad = _MAGIC + binding
        self._clock = clock
        self._read_lock = Lock()
        self._read_floor = 0
        self._recovery = local()
        self._guard = Checkpoint(self._path.parent, key + binding)
        self._policy = Policy(self._guard.path, self._box, self._aad)
        root = (Path(host_directory).absolute() if host_directory is not None
                else self._guard.path.with_suffix(".entry-host"))
        if self._path.parent in root.parents:
            raise ValueError("entry host must be outside the queue restore set")
        self._entry = EntryGate(root, self._box, self._aad, key)
        self._receipts = ReceiptLedger(self._guard.path, self._box, self._aad)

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
                         blocked={}, sequence={}, barrier=[], waiting={}, retired=[], epoch=0)
            blob = queue._seal(state)
            db.execute("INSERT INTO sealed VALUES(1,?)", (blob,))
        queue._policy.save(state, blob, create=True)
        queue._receipts.save({}, create=True)
        queue._entry.create(blob, now)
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

    @property
    def last_recovery(self):
        """Recovery decisions after a successful edit, local to this thread and handle."""
        return getattr(self._recovery, "notices", ())

    def _recover_items(self, state, book, mode, interrupted, now, notices, host):
        pending = {}
        for p in state["items"].values():
            ticket = p["ticket"]
            evidence = book.get(ticket)
            if not evidence and self._entry.digest(request_id(ticket)) in host["calls"]:
                notices.append(RecoveryNotice(p["slot"], "missing_proof",
                                              "已越过出站边界但缺少凭证，禁止补写"))
                continue
            if mode == "interrupted" and p["ready"] and not evidence:
                if interrupted == bytes(32):
                    notices.append(RecoveryNotice(p["slot"], "mutation_interrupted",
                                                  "操作中断，无法排除撤回，须人工核对"))
                    continue
                if sha256(ticket.encode()).digest() == interrupted:
                    notices.append(RecoveryNotice(p["slot"], "missing_proof",
                                                  "可能已发送但缺少凭证，禁止补写"))
                    continue
            if p["expires"] <= now:
                if not evidence and not p["uncertain"]:
                    book.unsent(ticket)
                notices.append(RecoveryNotice(p["slot"], "expired", "候选已到期，不能恢复"))
                continue
            if evidence:
                if evidence["status"] != "pending":
                    notices.append(RecoveryNotice(p["slot"], "closed", "已有终态回执，请查原票"))
                    continue
                p.update(ready=False, uncertain=True)
                notices.append(RecoveryNotice(p["slot"], "pending", "仅可核对原回执，禁止重发"))
            elif p["uncertain"]:
                notices.append(RecoveryNotice(p["slot"], "missing_proof",
                                              "缺少待核对凭证，保留隔离状态，禁止补写"))
            elif mode != "current":
                p.update(ready=False, ticket=secrets.token_hex(16))
                if mode in ("interrupted", "preflight"):
                    p["expiry_fixed"] = True
                notices.append(RecoveryNotice(p["slot"], "rekeyed", "已换票，须在原期限内重新审批"))
            pending[p["ticket"]] = p
        state["items"] = pending

    def _load(self, db, host):
        row = db.execute("SELECT body FROM sealed WHERE id=1 AND length(body) BETWEEN 28 AND ?",
                         (_MAX_BYTES,)).fetchone()
        if not row or not isinstance(row[0], bytes):
            raise ValueError("invalid queue")
        blob = row[0]
        state = json.loads(self._box.decrypt(blob[:12], blob[12:], self._aad))
        restored = self._policy.recover(state, blob)
        self._entry.verify(host, self._policy.load())
        return state, blob, restored

    @contextmanager
    def _edit(self, *, passive=False, receipts=False, admission=False, registering=False):
        notices = []
        self._recovery.notices = ()
        with self._guard.locked() as guard:
            host = self._entry.load(admitting=registering)
            with closing(self._connect()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                state, blob, restored = self._load(db, host)
                mode, interrupted = self._guard.begin(
                    guard, blob, state["owner"], state["epoch"], passive=passive)
                now = _time(self._clock)
                state["owner"] = self._guard.owner
                if restored or mode != "current":
                    host["generation"] = secrets.token_hex(16)
                if restored or now < state["now"] or mode == "rollback":
                    # Persist the stop even if sealing the cleared queue fails.
                    if mode != "rollback":
                        self._guard.invalidate(guard)
                    reason = ("时钟回退，原期限不可信" if now < state["now"]
                              else "队列恢复或检查点不匹配，原候选不可信")
                    notices.extend(RecoveryNotice(p["slot"], "unsafe_snapshot", reason)
                                   for p in state["items"].values())
                    state["items"].clear()
                state["now"] = now
                book = self._receipts.open(now)
                self._recover_items(state, book, mode, interrupted, now, notices, host)
                if receipts:
                    yield state, book, guard, host
                elif admission:
                    yield state, host
                else:
                    yield state
                state["epoch"] += 1
                fresh = self._seal(state)
                if db.execute("UPDATE sealed SET body=? WHERE id=1", (fresh,)).rowcount != 1:
                    raise ValueError("invalid queue")
            self._policy.save(state, fresh)
            self._entry.checkpoint(host, state, fresh)
            self._guard.publish(guard, fresh)
            book.flush()
            self._recovery.notices = tuple(notices)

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
        with self._edit(receipts=True) as (state, book, _, host):
            for p in self._cancel(state, slot):
                if not p["uncertain"]:
                    book.unsent(p["ticket"], withdrawn=True)
            _retire(state, slot)
            for key, row in list(host["pending"].items()):
                if row["slot"] == slot:
                    self._entry.finish(host, key, "muted")
            if slot not in state["muted"]:
                state["muted"].append(slot)
            return Choice("veto", "已暂停该主题并清除未发送候选")

    def discard_waiting(self, slot):
        """Trusted host abandons the entire unresolved set without approving it."""
        _topic(slot)
        with self._edit() as state:
            _retire(state, slot)
            return Choice("discarded", "已放弃该主题的待补事件，保留重放保护")

    def bind_order(self, slot, assignments):
        """Trusted host binds every waiting (source, turn_id) to a distinct sequence.

        Registration already fixed each identity. No approval or delivery here.
        Reject partial or contradictory plans without changing any reservation.
        """
        _topic(slot)
        plan = {}
        for (source, turn_id), number in assignments.items():
            if type(number) is not int or not 0 < number < 2**63:
                raise ValueError("invalid sequence")
            plan[_event(source, turn_id)] = number
        with self._edit() as state:
            pending = _pending(state, slot)
            if (not pending or plan.keys() != pending.keys()
                    or len(set(plan.values())) != len(plan)
                    or any(row["order"] not in (None, plan[key])
                           for key, row in pending.items())):
                return Choice("conflict", "须完整且唯一地绑定全部待补事件，不可改号")
            if min(plan.values()) <= state["sequence"].get(slot, 0):
                return Choice("stale", "主题序号已过期")
            for key, row in pending.items():
                row["order"] = plan[key]
            return Choice("bound", "已绑定顺序，仍须按序核对原事件")

    def items(self):
        try:
            with self._edit(passive=True, admission=True) as (state, host):
                items = [Item(**p, frozen=frozen(host, p["slot"]) or state["now"] < host["floor"])
                         for p in state["items"].values()]
        except EntryIsolated:
            self._recovery.notices = (RecoveryNotice("", "isolated", "入口隔离，无法列出候选"),)
            return ()
        return tuple(sorted(items, key=lambda p: (p.priority != "优先核对", p.expires)))

    def accept_entry(self, *, source, role, turn_id, slot, text, base_id=None, sequence=None):
        """Durably freeze before parsing. A retry supplies its own original payload."""
        if slot is not None:
            _topic(slot)
        event = _event(source, turn_id)
        if role != "user" or not isinstance(text, str):
            raise ValueError("expected trusted user envelope")
        if any(n is not None and (type(n) is not int or not 0 < n < 2**63)
               for n in (base_id, sequence)):
            raise ValueError("invalid event metadata")
        with self._edit(passive=True, admission=True, registering=True) as (state, host):
            if slot in state["muted"]:
                return Admission("skip", self._entry.digest(event))
            if sha256(event.encode()).hexdigest() in state["retired"]:
                return Admission("replay", self._entry.digest(event))
            token = self._entry.register(
                host, state, self._guard.owner, self._entry.digest(event),
                self._entry.digest(role, base_id, text), slot, sequence)
        return token

    def entry_status(self, *, source, turn_id):
        """Read-only ACK lookup by authenticated source and stable event identity."""
        key = self._entry.digest(_event(source, turn_id))
        try:
            with self._guard.locked(readonly=True):
                host = self._entry.load()
                policy = self._policy.load()
                self._entry.verify(host, policy)
                if any(row.get("collision") == key for row in host["pending"].values()):
                    return Choice("conflict", "同一编号有内容冲突，等待核对")
                if key in host["pending"]:
                    return Choice("pending", "已受理，仍冻结")
                if key in host["done"]:
                    return Choice("resolved", host["done"][key]["outcome"])
                stable = _event(source, turn_id)
                if stable in policy["waiting"]:
                    return Choice("waiting", "已移交原顺序队列，仍须补序")
                if sha256(stable.encode()).hexdigest() in policy["retired"]:
                    return Choice("resolved", "retired")
                return Choice("unknown", "没有可核实的受理记录")
        except (EntryIsolated, OSError, InvalidTag, ValueError):
            return Choice("isolated", "入口不连续，须隔离核对")

    def confirm_unrelated(self, token):
        """Trusted host decision on this exact pending view, never an approval."""
        if type(token) is not Admission:
            raise ValueError("expected admission")
        with self._edit(admission=True) as (state, host):
            if not self._entry.current(host, state, token, self._guard.owner):
                return Choice("stale", "受理代际或候选已变化，请重新核对")
            self._entry.finish(host, token.event, "unrelated")
            return Choice("resolved", "已核实无关，只解除本事件")

    def hold_entry(self, token):
        """Explicit host hold of a bound scope. No inferred approval or resend."""
        if type(token) is not Admission:
            raise ValueError("expected admission")
        with self._edit(admission=True) as (state, host):
            if not self._entry.current(host, state, token, self._guard.owner):
                return Choice("stale", "受理代际或候选已变化，请重新核对")
            row = host["pending"][token.event]
            slot = row["slot"]
            if slot is None or row.get("needs_order"):
                return Choice("pause", "须先核清范围或顺序")
            uncertain = False
            for p in self._matching(state, slot):
                if p["uncertain"]:
                    uncertain = True
                else:
                    p["expiry_fixed"] = True
                    self._rotate(state, p)
            self._entry.finish(host, token.event, "hold")
            if uncertain:
                return Choice("uncertain", "已暂停待投递项，已领取项须查原端回执")
            return Choice("pause", "已暂停，须在原期限内重新审批")

    def observe(self, *, source, role, turn_id, slot, text, base_id=None, sequence=None):
        """Only the trusted envelope is accepted under lock. Parsing runs outside it."""
        if role != "user":
            return Choice("skip", "非用户发言")
        try:
            token = self.accept_entry(source=source, role=role, turn_id=turn_id, slot=slot,
                                      text=text, base_id=base_id, sequence=sequence)
        except EntryIsolated:
            return Choice("skip", "入口不连续，隔离停发，未确认受理")
        if token.action == "replay" and sequence is None and slot is not None:
            with self._guard.locked(readonly=True):
                if self._policy.load()["blocked"].get(self._fingerprint(slot, text)) == "veto":
                    return Choice("skip", "先前已拒绝留存")
        if token.action != "accepted" and not (token.action == "conflict" and token.revision):
            return Choice(token.action, "事件已处理或绑定信息不一致")
        if slot is None:
            return Choice("pause", "范围待核，冻结本用户域")
        for _ in range(4):
            result = self._resolve(token, source, role, turn_id, slot, text, base_id, sequence)
            if not isinstance(result, Admission):
                return result
            token = result
        return Choice("pause", "顺序仍在变化，事件保持冻结")

    def _resolve(self, token, source, role, turn_id, slot, text, base_id, sequence):
        choice, excerpt, cue = assess(text, role=role)
        event = _event(source, turn_id)
        identity = sha256(json.dumps([source, role, slot, base_id, text],
                                     separators=(",", ":")).encode()).hexdigest()
        with self._edit(admission=True) as (state, host):
            if slot in state["muted"]:
                if token.event in host["pending"]:
                    self._entry.finish(host, token.event, "skip")
                return Choice("skip", "主题已暂停")
            if token.event in host["done"]:
                return Choice("replay", "已消费的事件编号")
            if not self._entry.current(host, state, token, self._guard.owner):
                if excerpt and (slot in state["barrier"] or _pending(state, slot)
                                or slot in state["sequence"]):
                    fresh = self._entry.refresh_ordering(host, state, token, self._guard.owner, slot)
                    if fresh:
                        return fresh
                return Choice("pause", "解析结果已过时，须按原事件重新核对")
            # Matching an excerpt cannot account for the omitted part of the
            # envelope. In particular, a duplicate prefix must not unlock a grant.
            if (excerpt and excerpt != text
                    and any(p["ready"] for p in self._matching(state, slot))):
                return Choice("pause", "解析仅覆盖部分原消息，维持冻结，须人工核对")
            if not excerpt and choice.action not in {"veto", "retract", "pause"}:
                # A generic skip supplies no evidence that the user intended
                # to leave an existing approval intact.
                if self._matching(state, slot):
                    return Choice(choice.action, "未确认无关，保留本次冻结")
                if sequence is not None and not _pending(state, slot):
                    state["sequence"][slot] = max(sequence, state["sequence"].get(slot, 0))
                self._entry.finish(host, token.event, choice.action)
                return choice
            if token.event != self._entry.digest(event):
                if choice.action not in {"veto", "retract", "pause"}:
                    return Choice("conflict", "事件内容冲突，等待人工核对")
                # Keep the original event and sequence immutable.
                event = "variant:" + token.event
                sequence = None
            result = self._apply(state, source, slot, text, base_id, sequence, event,
                                 identity, choice, excerpt, cue)
            if (result.action == "pause" and not excerpt and sequence is None
                    and slot in state["sequence"]):
                host["pending"][token.event]["needs_order"] = True
                return result
            if result.action in {"conflict", "stale"} or (excerpt and result.action == "pause"):
                # The legacy ordering queue owns the supplemental-order protocol.
                host["pending"].pop(token.event)
                self._entry.changed(host, slot)
            else:
                self._entry.finish(host, token.event, result.action)
            return result

    def _apply(self, state, source, slot, text, base_id, sequence, event,
               identity, choice, excerpt, cue):
        if slot in state["muted"]:
            return Choice("skip", "主题已暂停")
        if sha256(event.encode()).hexdigest() in state["retired"]:
            return Choice("replay", "已放弃的事件编号")
        if (excerpt and sequence is None and
                state["blocked"].get(self._fingerprint(slot, excerpt)) == "veto"):
            return Choice("skip", "先前已拒绝留存")
        if event in state["seen"]:
            if (choice.action not in {"pause", "retract", "veto"} or
                    state["seen"][event] == choice.action):
                return Choice("replay", "已消费的事件编号")
        waiting = state["waiting"]
        if event in waiting and waiting[event]["identity"] != identity:
            return Choice("conflict", "补充顺序时事件内容或主题不一致")
        pending = _pending(state, slot)
        last = state["sequence"].get(slot)
        if last is not None and sequence is not None and sequence <= last:
            return Choice("stale", "主题序号已过期")
        old = self._matching(state, slot)
        # Only the original event can advance a topic with unresolved work.
        # The single-waiter shortcut binds and consumes under this same lock.
        if pending and sequence is not None and excerpt:
            if event not in pending:
                return Choice("conflict", "该主题仍有待补事件，请稍后重试新消息")
            assigned = pending[event]["order"]
            if assigned is None and len(pending) > 1:
                return Choice("pause", "多条消息待补，须先由宿主绑定完整顺序")
            if assigned is not None:
                if assigned != sequence:
                    return Choice("conflict", "事件与已分配的序号不符")
                if sequence != min(r["order"] for r in pending.values()):
                    return Choice("pause", "请先核对较早的事件")
        # A control received mid-batch cannot take a reserved number.
        unresolved_control = pending and not excerpt
        needs_order = (sequence is None and
                       (last is not None or (excerpt and slot in state["barrier"])))
        if (unresolved_control or choice.action == "pause" or needs_order
                or _needs_target(choice.action, text, len(old))):
            if needs_order and excerpt:
                # Registration is idempotent by event key, never by content.
                if event in waiting:
                    return Choice("pause", "等待可信顺序")
                if any(r["order"] is not None for r in pending.values()):
                    return Choice("pause", "请处理已绑定的顺序后重新提交新消息")
                if len(state["seen"]) + len(waiting) >= _MAX_EVENTS:
                    raise OverflowError("event limit reached")
                if len(state["retired"]) + len(waiting) >= _MAX_RETIRED:
                    raise OverflowError("waiting history limit reached")
                waiting[event] = dict(slot=slot, identity=identity, order=None)
            for p in old:
                if not p["uncertain"]:
                    self._rotate(state, p)
            if not excerpt and any(p["uncertain"] for p in old):
                return Choice("uncertain", "须核对原回执，不能确认撤回或补写")
            if unresolved_control:
                return Choice("pause", "有待补事件，请核对后明确放弃或停收")
            # A resolved pause has already invalidated the old tickets.
            # A transport retry must not undo a later manual reapproval.
            if not needs_order:
                if len(state["seen"]) + len(waiting) < _MAX_EVENTS:
                    state["seen"][event] = choice.action
                if sequence is not None:
                    state["sequence"][slot] = sequence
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
            if any(p["uncertain"] for p in old):
                return Choice("uncertain", "仅可核对既有回执，不能确认撤回已投递的内容")
            if not self._cancel(state, slot, choice.action) and sequence is None and slot not in state["barrier"]:
                state["barrier"].append(slot)
            if not old:
                return Choice(choice.action, "没有匹配的待投递票，若已投递须另走删除流程")
            return choice
        if self._fingerprint(slot, excerpt) in state["blocked"] and sequence is None:
            return Choice("skip", "先前已撤回的内容")
        # Merge only live proposals, after recording this event and its order.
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

    def cancel(self, ticket):
        """Host control for one live ticket, including one approved but not sent."""
        if not isinstance(ticket, str) or not re.fullmatch("[0-9a-f]{32}", ticket):
            return Choice("invalid", "无效票据")
        return self.decide(ticket, approve=False)

    def decide(self, ticket, *, approve, hold_overnight=False):
        """Only a host decision on a live ticket may authorise a write."""
        if type(approve) is not bool or type(hold_overnight) is not bool:
            raise ValueError("boolean required")
        with self._edit(receipts=True) as (state, book, _, host):
            p = state["items"].get(ticket)
            if not p:
                if not approve and isinstance(ticket, str) and (entry := book.get(ticket)):
                    if entry["status"] == "pending":
                        return Choice("uncertain", "回执待核对，不能确认撤回")
                return Choice("invalid", "候选已失效，若已送达须另走删除流程")
            if p["uncertain"]:
                return Choice("uncertain" if not approve else "invalid",
                              "回执待核对，不可再次授权或确认撤回")
            if not approve:
                del state["items"][ticket]
                book.unsent(ticket, withdrawn=True)
                return Choice("rejected", "已撤回指定的未投递候选")
            if state["now"] < host["floor"] or frozen(host, p["slot"]):
                return Choice("pause", "入口尚未核清或时钟回退，禁止批准")
            if _pending(state, p["slot"]):
                return Choice("pause", "请先处理该主题的待补事件")
            for other in self._matching(state, p["slot"]):
                if other is not p:
                    del state["items"][other["ticket"]]
            if hold_overnight and not p["ready"] and not p.get("expiry_fixed"):
                p["expires"] = state["now"] + _DAY
            p["ready"] = True
            return Choice("ready", "已确认，等待模拟投递", p["category"], ticket)

    def delivery_state(self, ticket, receiver):
        """Diagnostic only. Never use the absence of a receipt as permission to send."""
        if not isinstance(ticket, str) or not re.fullmatch("[0-9a-f]{32}", ticket):
            return DeliveryState("unknown", "uncertain")
        try:
            with self._guard.locked(readonly=True) as guard:
                with self._read_lock:
                    self._read_floor = max(self._read_floor, _time(self._clock))
                    entry = self._receipts.open(self._read_floor).get(ticket)
                if not entry:
                    host = self._entry.load()
                    self._entry.verify(host, self._policy.load())
                    until = host["unclaimed"].get(self._entry.digest(ticket), 0)
                    if (until > self._read_floor and host["floor"] <= self._read_floor
                            and self._entry.digest(request_id(ticket)) not in host["calls"]
                            and os.pread(guard, 34, 0) == b"C" + bytes.fromhex(host["digest"])):
                        return DeliveryState("unclaimed", "uncertain")
                    return DeliveryState("unknown", "uncertain")
                if entry["status"] in ("not_sent", "withdrawn"):
                    return DeliveryState("closed", entry["status"])
                if type(receiver) is ShiguangStore:
                    version = verified_version(receiver, ticket, entry)
                    if version is not None:
                        return DeliveryState("called", "delivered", version)
                host = self._entry.load()
                self._entry.verify(host, self._policy.load())
                mark = host["calls"].get(self._entry.digest(request_id(ticket)))
                return DeliveryState(mark["phase"] if mark else "claimed", "uncertain")
        except (InvalidTag, OSError, ValueError, KeyError, TypeError):
            return DeliveryState("unknown", "isolated")

    def check_receipt(self, ticket, receiver: ShiguangStore, *, for_withdrawal=False):
        """Pure lookup. No queue edit, grant consumption, receiver writes or retries."""
        if type(for_withdrawal) is not bool:
            raise ValueError("boolean required")
        unknown = Choice("uncertain", "无可验证回执，不能确认未送达或补写")
        if not isinstance(ticket, str) or not re.fullmatch("[0-9a-f]{32}", ticket):
            return unknown
        try:
            with self._guard.locked(readonly=True):
                # A read cannot durably advance host time or consume a grant.
                # Serialize the time observation and lookup on this handle.
                with self._read_lock:
                    self._read_floor = max(self._read_floor, _time(self._clock))
                    entry = self._receipts.open(self._read_floor).get(ticket)
                if not entry:
                    return unknown
                if entry["status"] == "withdrawn":
                    return Choice("withdrawn", "未投递已撤回")
                if entry["status"] == "not_sent":
                    return Choice("not_sent", "确认未发送")
                if type(receiver) is not ShiguangStore:
                    return unknown
                version = verified_version(receiver, ticket, entry)
                if version is None:
                    return unknown
                if for_withdrawal:
                    return Choice("deletion_required", "已送达，须另走删除流程", version=version)
                return Choice("delivered", "原端回执已核实", version=version)
        except (InvalidTag, OSError, ValueError, KeyError, TypeError):
            return Choice("isolated", "凭证不可核实，隔离并保留现场")

    def deliver_demo(self, ticket, receiver: ShiguangStore):
        """Send once or acknowledge an interrupted attempt. For reads use check_receipt."""
        if type(receiver) is not ShiguangStore or not _memory_only(receiver):
            raise ValueError("only an in-memory demo receiver is permitted")
        if not isinstance(ticket, str) or not re.fullmatch("[0-9a-f]{32}", ticket):
            return Choice("invalid", "无效票据")
        try:
            return self._deliver(ticket, receiver)
        except EntryIsolated:
            return Choice("invalid", "入口可信状态不可用，隔离停发，请独立查回执")

    def _deliver(self, ticket, receiver):
        with self._edit(passive=True, receipts=True) as (state, book, guard, host):
            p = state["items"].get(ticket)
            entry = book.get(ticket)
            if entry and entry["status"] == "pending":
                # Exclusive guard also excludes concurrent read-floor updates.
                if entry["until"] <= self._read_floor:
                    return Choice("uncertain", "查询已观察到回执过期，禁止补写")
                version = verified_version(receiver, ticket, entry)
                if version is None:
                    return Choice("uncertain", "未核实原回执，禁止补写")
                state["items"].pop(ticket, None)
                book.delivered(ticket, version)
                return Choice("reconciled", "已核对现有回执", p["category"] if p else "",
                              version=version)
            if entry or not p or not p["ready"] or p["uncertain"]:
                return Choice("invalid", "无可投递的已确认项")
            if state["now"] < host["floor"] or frozen(host, p["slot"]):
                return Choice("invalid", "入口尚未核清或时钟回退，禁止领取")
            if not book.full:
                return self._send(state, book, guard, host, p, receiver)
            p["expiry_fixed"] = True
            self._rotate(state, p)
        # Raising inside _edit would roll back the rotation. Storage failures
        # propagate separately and never claim that the new ticket is durable.
        raise ReceiptCapacityError()

    def _send(self, state, book, guard, host, p, receiver):
        ticket = p["ticket"]
        data = dict(source=p["source"], fact_key="lab." + p["slot"], base_id=p["base_id"],
                    title=p["title"], content=p["content"], thread=p["category"])
        target = receiver._demo_identity.target(receiver.conn)
        book.reserve(ticket, target, payload_hash(**data))
        self._guard.dispatch(guard, ticket)
        # The durable reservation may itself have outlived the grant.
        now = _time(self._clock)
        if now < state["now"] or now >= p["expires"]:
            book.refused(ticket)
            if now < state["now"]:
                self._guard.invalidate(guard)
                state["items"].clear()
            else:
                del state["items"][ticket]
            return Choice("invalid", "发送前审批已过期或时钟回退")
        rid = request_id(ticket)
        index = self._entry.digest(rid)
        host["calls"] = {k: v for k, v in host["calls"].items() if v["until"] > now}
        host["calls"][index] = dict(phase="calling", until=book.get(ticket)["until"])
        self._entry.publish_admission(host)

        def called():
            host["calls"][index]["phase"] = "called"
            self._entry.publish_admission(host)
            if not now <= _time(self._clock) < p["expires"]:
                raise ValueError("clock changed at demo receiver; check original receipt")

        try:
            with record_invocation(rid, called):
                record, created = receiver.write_fact(request_id=rid, **data)
        except FactConflict:
            existing = receiver.conn.execute(
                "SELECT 1 FROM main.shiguang_requests WHERE request_id=?",
                (request_id(ticket),)).fetchone()
            if existing is None:
                book.refused(ticket)
            del state["items"][ticket]
            return Choice("conflict", "版本或请求冲突，须重新读取并核对")
        version = verified_version(receiver, ticket, book.get(ticket))
        if version is None or version != record.id:
            p.update(ready=False, uncertain=True)
            return Choice("uncertain", "未核实原回执，禁止补写")
        book.delivered(ticket, version)
        del state["items"][ticket]
        return Choice("sent", "模拟写入成功" if created else "无需新增版本",
                      p["category"], version=version)


def _memory_only(receiver):
    try:
        return str(receiver.path) == ":memory:" and not any(
            row[2] for row in receiver.conn.execute("PRAGMA database_list"))
    except sqlite3.Error:
        return False
