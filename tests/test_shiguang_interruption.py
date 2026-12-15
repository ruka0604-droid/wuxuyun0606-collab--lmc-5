"""Isolated Linux recovery drills. No real disk exhaustion or machine shutdown."""
from concurrent.futures import ThreadPoolExecutor
import errno
import os
from pathlib import Path
import secrets
import signal
import subprocess
import sys
import threading

import pytest

if not sys.platform.startswith("linux") or sys.version_info < (3, 11):
    pytest.skip("Linux recovery drill", allow_module_level=True)
pytest.importorskip("mcp")
pytest.importorskip("cryptography")
from lmc5 import shiguang_backup as b
from lmc5.shiguang import ShiguangStore
from lmc5.shiguang_service import initialize, LocalClients, DATABASE, KEY_FILE, STAGING_PREFIX


class TestSecret(str):
    __test__ = False

    def __repr__(self):
        return "<synthetic passphrase>"


@pytest.fixture
def drill(tmp_path):
    old, archive, out = (tmp_path / n for n in ("old", "saved", "new"))
    initialize(old)
    with ShiguangStore(old / DATABASE) as db:
        db.write_fact(fact_key="demo", title="虚构", content="蓝灯塔",
                      source="fixture", request_id="fixture-01", base_id=None)
    secret = TestSecret(secrets.token_urlsafe(24))
    assert b.backup(old, archive, secret) == (1, 0)
    original = {p: p.read_bytes() for p in [archive, *old.iterdir()]}
    yield archive, secret, out
    for p, data in original.items():
        assert p.read_bytes() == data


def complete(out):
    assert out.stat().st_mode & 0o777 == 0o700
    assert set(out.iterdir()) == {out / DATABASE, out / KEY_FILE}
    LocalClients(out)
    with ShiguangStore(out / DATABASE) as db:
        assert db.current_fact("demo").content == "蓝灯塔"


CHILD = """
import os, signal, sys
from pathlib import Path
from lmc5 import shiguang_backup as b

point = sys.argv[1]
def stop(*args, **kwargs):
    os.kill(os.getpid(), signal.SIGKILL)

if point == 'before_directory':
    b.tempfile.mkdtemp = stop
elif point == 'db_sync':
    b.os.fsync = stop
elif point == 'before_keys':
    b._create_credentials = stop
elif point == 'before_publish':
    b._rename_exclusive = stop
elif point == 'after_publish':
    b._sync_parent = stop
elif point == 'backup_partial':
    real = b.tempfile.NamedTemporaryFile
    def wrap(**kw):
        tmp = real(**kw)
        def partial(data):
            tmp.file.write(data[:len(data)//2])
            tmp.file.flush()
            stop()
        tmp.write = partial
        return tmp
    b.tempfile.NamedTemporaryFile = wrap
    b.backup(Path('old'), Path('new'), sys.stdin.read())
    sys.exit(3)
b.recover(Path('saved'), sys.stdin.read(), Path('new'))
"""


@pytest.mark.parametrize("point", ["before_directory", "db_sync", "before_keys",
                                   "before_publish", "after_publish", "backup_partial"])
def test_kill(drill, point):
    archive, secret, out = drill
    result = subprocess.run(
        [sys.executable, "-c", CHILD, point], cwd=out.parent, input=secret, text=True,
        env={"HOME": str(out.parent), "PYTHONPATH": str(Path(b.__file__).resolve().parents[1])},
        timeout=30)
    assert result.returncode == -signal.SIGKILL
    if point == "after_publish":
        complete(out)
        with pytest.raises(FileExistsError):
            b.recover(archive, secret, out)
        return
    assert not out.exists()
    for stage in out.parent.glob(STAGING_PREFIX + "*"):
        assert stage.stat().st_mode & 0o077 == 0
        with pytest.raises(ValueError, match="temporary"):
            LocalClients(stage)
    if point == "backup_partial":
        assert b.backup(out.parent / "old", out, secret) == (1, 0)
        assert b.recover(out, secret) == (1, 0)
    else:
        assert b.recover(archive, secret, out) == (1, 0)
        complete(out)


@pytest.mark.parametrize("point", ["mkdir", "db_sync", "partial_keys", "key_sync",
                                   "dir_sync", "rename", "parent_sync"])
def test_no_space(drill, point, monkeypatch):
    archive, secret, out = drill

    def full(*args, **kwargs):
        raise OSError(errno.ENOSPC, "injected full disk")

    def partial(keys):
        keys.write_bytes(b"{")
        full()

    with monkeypatch.context() as patch:
        if point == "mkdir":
            patch.setattr(b.tempfile, "mkdtemp", full)
        elif point == "partial_keys":
            patch.setattr(b, "_create_credentials", partial)
        elif point == "rename":
            patch.setattr(b, "_rename_exclusive", full)
        else:
            real = os.fsync
            calls = 0

            def sync(fd):
                nonlocal calls
                calls += 1
                if calls == ["db_sync", "key_sync", "dir_sync", "parent_sync"].index(point) + 1:
                    full()
                real(fd)

            patch.setattr(os, "fsync", sync)
        with pytest.raises(OSError) as error:
            b.recover(archive, secret, out)
    assert not list(out.parent.glob(STAGING_PREFIX + "*"))
    if point == "parent_sync":
        assert isinstance(error.value, b.DurabilityError)
    else:
        assert error.value.errno == errno.ENOSPC and not out.exists()
        b.recover(archive, secret, out)
    complete(out)


def test_two_publishers(drill, monkeypatch):
    archive, secret, out = drill
    gate = threading.Barrier(2, timeout=20)
    rename = b._rename_exclusive

    def ready(stage, dest):
        gate.wait()
        rename(stage, dest)

    def restore(_):
        try:
            return b.recover(archive, secret, out)
        except FileExistsError:
            return None

    monkeypatch.setattr(b, "_rename_exclusive", ready)
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(restore, range(2)))
    assert results.count((1, 0)) == results.count(None) == 1
    assert not list(out.parent.glob(STAGING_PREFIX + "*"))
    complete(out)


def test_empty_dir_created_during_restore(drill, monkeypatch):
    archive, secret, out = drill
    rename = b._rename_exclusive

    def competitor(stage, dest):
        dest.mkdir()
        rename(stage, dest)

    monkeypatch.setattr(b, "_rename_exclusive", competitor)
    with pytest.raises(FileExistsError):
        b.recover(archive, secret, out)
    assert list(out.iterdir()) == []


def test_bad_keys_not_published(drill, monkeypatch):
    archive, secret, out = drill
    monkeypatch.setattr(b, "_create_credentials", lambda path: path.write_text("{}"))
    with pytest.raises(ValueError):
        b.recover(archive, secret, out)
    assert not out.exists()
    assert not list(out.parent.glob(STAGING_PREFIX + "*"))


@pytest.mark.parametrize("code", [errno.ENOTSUP, errno.ENOSPC])
def test_archive_link_failure(drill, monkeypatch, code):
    archive, secret, out = drill
    initial = set(out.parent.iterdir())

    def unavailable(*args):
        raise OSError(code, "injected failure")

    monkeypatch.setattr(os, "link", unavailable)
    with pytest.raises(OSError) as error:
        b.backup(archive.parent / "old", out, secret)
    assert error.value.errno == code
    assert set(out.parent.iterdir()) == initial


def test_cli_out_of_space(drill, monkeypatch, capsys):
    archive, secret, out = drill

    def full(path):
        raise OSError(errno.ENOSPC, "injected")

    monkeypatch.setattr(b, "_create_credentials", full)
    monkeypatch.setattr(b, "getpass", lambda _: secret)
    monkeypatch.setattr(sys, "argv", ["sg", "restore", str(archive), str(out)])
    with pytest.raises(SystemExit) as error:
        b.main()
    result = capsys.readouterr()
    assert error.value.code == 2 and not result.out and "Storage full" in result.err
    assert secret not in result.err and not out.exists()
