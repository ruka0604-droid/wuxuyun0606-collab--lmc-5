"""Debian 13 x86_64 with Python 3.13. Use only a trusted, locked local wheelhouse."""
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile

from lmc5.shiguang import ShiguangStore
from lmc5.shiguang_backup import backup
from lmc5.shiguang_service import DATABASE, LocalClients, initialize


def digest(db):
    rows = [[tuple(row) for row in db.conn.execute(f"SELECT * FROM {table} ORDER BY 1")]
            for table in ("memories", "shiguang_requests")]
    return hashlib.sha256(repr(rows).encode()).hexdigest()


def sample(root):
    secret = secrets.token_urlsafe(24)
    with tempfile.TemporaryDirectory(dir=root) as original:
        home = Path(original) / "fixture"
        initialize(home)
        previous = [v.hex() for v in LocalClients(home).digests.values()]
        with ShiguangStore(home / DATABASE) as db:
            db.conn.execute("PRAGMA journal_mode=WAL")
            db.conn.execute("PRAGMA wal_autocheckpoint=0")
            base = None
            for i, value in enumerate(["琥珀灯", "蓝灯", "琥珀灯", "星砂岛"]):
                base = db.write_fact(
                    request_id=f"fixture-{i}", fact_key="lamp" if i < 3 else "island",
                    source="fixture", title="虚构", content=value, base_id=base if i < 3 else None,
                )[0].id
            expected = digest(db)
            assert backup(home, root / "only.sgbak", secret) == (4, 2)
    assert not home.exists()
    return json.dumps([secret, expected, previous])


def verify():
    from lmc5.shiguang_backup import recover
    import lmc5

    assert Path(lmc5.__file__).is_relative_to(Path(sys.prefix))
    secret, expected, previous = json.load(sys.stdin)
    home = Path("new")
    assert recover(Path("only.sgbak"), secret, home) == (4, 2)
    assert set(previous).isdisjoint(v.hex() for v in LocalClients(home).digests.values())
    with ShiguangStore(home / DATABASE) as db:
        assert digest(db) == expected
        for key, term in [("island", "星砂岛"), ("lamp", "琥珀灯")]:
            hits = db.recall_hits(term, limit=5, trace=False)
            assert [hit.record.fact_key for hit in hits] == [key]
            assert db.current_fact(key).content == term
        assert not db.write_fact(source="fixture", title="虚构", content="星砂岛",
                                 fact_key="island", request_id="fixture-3", base_id=None)[1]
    print("PASS: new offline environment, rows, history, credentials, recall and replay")


def drill(wheelhouse):
    wheels = sorted(wheelhouse.resolve().glob("*.whl"))
    pip, = [p for p in wheels if p.name.startswith("pip-")]
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        evidence = sample(root)
        env = {"HOME": folder, "PATH": os.defpath, "LANG": "C.UTF-8",
               "PIP_CONFIG_FILE": os.devnull}

        def run(*args, data=None):
            subprocess.run(args, cwd=root, env=env, check=True, input=data, text=True)

        run("/usr/bin/python3.13", "-I", "-m", "venv", "--without-pip", "clean")
        py = root / "clean/bin/python"
        bootstrap = ("import runpy,sys;sys.path.insert(0,sys.argv.pop(1));"
                     "runpy.run_module('pip',run_name='__main__')")
        cmd = [py, "-I", "-B", "-c", bootstrap, pip, "--isolated",
               "--disable-pip-version-check", "--no-cache-dir"]
        run(*cmd, "install", "-q", "--no-index", "--no-compile", *wheels)
        run(*cmd, "check")
        site = root / "clean/lib/python3.13/site-packages/lmc5"
        site.mkdir()
        for path in (Path(__file__).resolve().parents[1] / "src/lmc5").glob("*.py"):
            shutil.copyfile(path, site / path.name)
        run(py, "-I", "-B", Path(__file__).resolve(), "--verify", data=evidence)


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) != 2:
        raise SystemExit("Use normal Python with the path to the verified wheelhouse")
    if sys.argv[1] == "--verify":
        verify()
    else:
        drill(Path(sys.argv[1]))
