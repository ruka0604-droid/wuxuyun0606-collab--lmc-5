"""Disposable fixtures only. The recovery process receives no source path or client keys."""
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
import tempfile

import pytest

if os.name != "posix" or not hasattr(sqlite3.Connection, "deserialize"):
    pytest.skip("Requires POSIX and SQLite serialization", allow_module_level=True)
pytest.importorskip("mcp")
pytest.importorskip("cryptography")
from cryptography.exceptions import InvalidTag

from lmc5.shiguang import ShiguangStore
from lmc5.shiguang_backup import backup, recover
from lmc5.shiguang_service import DATABASE, KEY_FILE, LocalClients, initialize


def rows(store):
    return [list(map(tuple, store.conn.execute(f"SELECT * FROM {table} ORDER BY 1")))
            for table in ("memories", "shiguang_requests")]


def test_lost_computer(tmp_path):
    archive = tmp_path / "only.sgbak"
    password = secrets.token_urlsafe(24)
    with tempfile.TemporaryDirectory(dir=tmp_path) as folder:
        old = Path(folder) / "模拟原机"
        initialize(old)
        clients = LocalClients(old).digests
        with ShiguangStore(old / DATABASE) as db:
            db.conn.execute("PRAGMA journal_mode=WAL")
            db.conn.execute("PRAGMA wal_autocheckpoint=0")
            base = None
            for i, color in enumerate(["青色", "紫色", "青色"]):
                request = dict(source="fixture", title="虚构风筝", content=color,
                               fact_key="kite", base_id=base, request_id=f"fixture-{i}")
                base = db.write_fact(**request)[0].id
            db.write_fact(source="fixture", title="虚构星球", content="星砂岛",
                          fact_key="planet", base_id=None, request_id="fixture-3")
            expected = rows(db)
            assert (old / (DATABASE + "-wal")).stat().st_size > 0
            assert backup(old, archive, password) == (4, 2)
            assert rows(db) == expected
            assert "星砂岛".encode() not in archive.read_bytes()
            assert archive.stat().st_mode & 0o777 == 0o600

    assert not old.exists() and list(tmp_path.iterdir()) == [archive]
    new = tmp_path / "fresh"
    code = """import sys
from pathlib import Path
from lmc5.shiguang_backup import recover
assert recover(Path('only.sgbak'), sys.stdin.read(), Path('fresh')) == (4, 2)
"""
    subprocess.run([sys.executable, "-c", code], cwd=tmp_path, check=True,
                   input=password, text=True, env={"HOME": str(tmp_path),
                   "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")})
    assert set(clients.values()).isdisjoint(LocalClients(new).digests.values())
    with ShiguangStore(new / DATABASE) as db:
        assert rows(db) == expected
        assert db.current_fact("kite").id == base
        assert db.current_fact("planet").content == "星砂岛"
        assert db.write_fact(**request)[1] is False
        assert rows(db) == expected
        hits = db.recall_hits("星砂岛", limit=5, trace=False)
        assert [hit.record.fact_key for hit in hits] == ["planet"]


def test_reject_damage_and_overwrite(tmp_path):
    old, out, archive = (tmp_path / name for name in ("old", "new", "copy.sgbak"))
    initialize(old)
    password = secrets.token_urlsafe(24)
    backup(old, archive, password)
    data = archive.read_bytes()
    assert recover(archive, password) == (0, 0)
    with pytest.raises(InvalidTag):
        recover(archive, password + "x", out)
    damaged = tmp_path / "damaged"
    for blob in (data[:-1], data + b"x", data[:30] + bytes([data[30] ^ 1]) + data[31:]):
        damaged.write_bytes(blob)
        with pytest.raises(InvalidTag):
            recover(damaged, password, out)
    assert not out.exists()
    before = {p.name: p.read_bytes() for p in old.iterdir()}
    with pytest.raises(FileExistsError):
        recover(archive, password, old)
    with pytest.raises(FileExistsError):
        backup(old, archive, password)
    assert archive.read_bytes() == data
    assert {p.name: p.read_bytes() for p in old.iterdir()} == before


def test_invalid_request_reference(tmp_path):
    home = tmp_path / "source"
    initialize(home)
    with ShiguangStore(home / DATABASE) as db:
        db.conn.execute("PRAGMA foreign_keys=OFF")
        db.conn.execute("INSERT INTO shiguang_requests VALUES ('fixture-1','bad',987)")
        db.conn.commit()
    dest = tmp_path / "reject.sgbak"
    with pytest.raises(ValueError, match="integrity"):
        backup(home, dest, secrets.token_urlsafe(24))
    assert not dest.exists()


def test_cli_roundtrip(tmp_path, monkeypatch, capsys):
    from lmc5 import shiguang_backup as cli

    old, new, file = (tmp_path / name for name in ("old", "new", "archive"))
    initialize(old)
    password = secrets.token_urlsafe(24)
    monkeypatch.setattr(cli, "getpass", lambda _: password)
    for args in (["backup", file, old], ["verify", file], ["restore", file, new]):
        monkeypatch.setattr(sys, "argv", ["sg", *map(str, args)])
        cli.main()
        result = capsys.readouterr()
        assert result.out == f"{args[0]} OK: rows=0, superseded=0\n"
        assert not result.err
    LocalClients(new)
