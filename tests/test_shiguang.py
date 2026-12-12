"""Offline regression tests using synthetic data only."""

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest

from lmc5.shiguang import FactConflict, ShiguangStore


def write(db, token, value, base=None, source="chatgpt", key="demo.tea"):
    return db.write_fact(request_id=token, base_id=base, title="试饮偏好",
                         content=value, fact_key=key, source=source)


def test_history_retry_and_reopen(tmp_path):
    path = tmp_path / "test.sqlite"
    with ShiguangStore(path) as db:
        db.init()
        a, _ = write(db, "a", "红茶")
        b, _ = write(db, "b", "绿茶", a.id, "operit")
        same, created = write(db, "same", "绿茶", b.id)
        assert not created and same.id == b.id
        c, created = write(db, "c", "红茶", b.id)
        assert created and c.id > b.id > a.id
    with ShiguangStore(path) as db:
        db.init()
        for token, value, base, expected in [("a", "红茶", None, a.id),
                                             ("same", "绿茶", b.id, b.id)]:
            replay, created = write(db, token, value, base)
            assert not created and replay.id == expected and not replay.active_fact
        assert [h.record.id for h in db.recall_hits("试饮偏好")] == [c.id]
        assert [r.source for r in db.list_recent()] == ["chatgpt", "operit", "chatgpt"]
        assert db.get_memory(b.id).status == "superseded"
        assert db.recall_hits("绿茶") == []
        assert db.conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_invalid_and_conflicting_writes(tmp_path):
    with ShiguangStore(tmp_path / "test.sqlite") as db:
        db.init()
        current, _ = write(db, "a", "红茶")
        with pytest.raises(FactConflict):
            write(db, "a", "白茶")
        with pytest.raises(FactConflict):
            write(db, "a", "红茶", source="operit")
        with pytest.raises(FactConflict):
            write(db, "b", "绿茶")
        with pytest.raises(ValueError):
            write(db, "c", " ", current.id)
        with pytest.raises(ValueError):
            write(db, "d", "白茶", True)
        write(db, "e", "青色", key="demo.color")
        assert db.get_memory(current.id).active_fact and len(db.list_recent()) == 2


def test_rollback_on_index_failure(tmp_path, monkeypatch):
    def fail(_):
        raise RuntimeError("index failure")
    with ShiguangStore(tmp_path / "test.sqlite") as db:
        db.init()
        a, _ = write(db, "a", "红茶")
        with monkeypatch.context() as patch:
            patch.setattr(db, "_index_memory_entities", fail)
            with pytest.raises(RuntimeError, match="index failure"):
                write(db, "b", "绿茶", a.id)
        assert db.get_memory(a.id).active_fact
        assert db.recall_hits("绿茶") == []
        assert write(db, "b", "绿茶", a.id)[1]


def test_concurrent_writers(tmp_path):
    path = tmp_path / "test.sqlite"
    barrier = Barrier(2)
    with ShiguangStore(path) as db:
        db.init()
        a, _ = write(db, "a", "红茶")

    def update(source):
        with ShiguangStore(path) as db:
            barrier.wait(timeout=5)
            try:
                write(db, source, source, a.id, source)
                return "ok"
            except FactConflict:
                return "conflict"

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(update, ["operit", "chatgpt"])) == ["conflict", "ok"]
    with ShiguangStore(path) as db:
        assert len(db.list_recent()) == 2
        assert len(db.recall_hits("试饮偏好")) == 1


@pytest.mark.parametrize("body,query,decoy", [
    ("周末购入自行车。", "买的单车在哪儿", "周末购入地图。"),
    ("海滩边的摄影课程。", "海滩拍照要带什么", "山谷摄影课程。"),
    ("图书馆借阅过期。", "哪天去图书馆借书", "周末去水族馆。"),
])
def test_other_chinese_queries(tmp_path, body, query, decoy):
    with ShiguangStore(tmp_path / "test.sqlite") as db:
        db.init()
        expected, _ = db.add_memory(title="记录甲", content=body)
        db.add_memory(title="记录乙", content=decoy)
        db.add_memory(title="旧闻", content=body, status="historical")
        hits = db.recall_hits(query)
        assert [h.record.id for h in hits] == [expected.id]
        assert "shiguang:zh_overlap" in hits[0].reasons


def test_eight_checks():
    root = Path(__file__).resolve().parents[1]
    output = subprocess.check_output(
        [sys.executable, "-B", "shiguang/check.py"], cwd=root, text=True, timeout=45,
        env=dict(os.environ, PYTHONPATH=str(root / "src")))
    checks = json.loads(output)["checks"]
    assert len(checks) == 8 and all(result["pass"] for result in checks.values())


def test_two_local_clients_share_current_version(tmp_path):
    path = tmp_path / "shared.sqlite"
    with ShiguangStore(path) as first, ShiguangStore(path) as second:
        first.init()
        second.init()
        assert second.current_fact("demo.tea") is None
        a, _ = write(first, "a", "红茶")
        observed = second.current_fact("demo.tea")
        assert observed.id == a.id and observed.content == "红茶"
        b, _ = write(second, "b", "绿茶", observed.id, "operit")
        assert first.current_fact("demo.tea").id == b.id
        with pytest.raises(FactConflict):
            write(first, "c", "乌龙茶", a.id)
        assert second.current_fact("demo.tea").content == "绿茶"
