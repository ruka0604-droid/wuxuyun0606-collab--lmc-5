"""Run from the beacon directory with a clean Shiguang environment. Linux only."""
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time

import beacon as b
from lmc5.shiguang_service import initialize, DATABASE
from lmc5.shiguang import ShiguangStore

if b.ready(8765):
    sys.exit("Port 8765 in use. Do not run this drill alongside a live service.")
os.umask(0o077)
with tempfile.TemporaryDirectory() as folder, socket.socket() as proxy:
    home=Path(folder)
    root=home/"拾光灯塔"
    root.mkdir()
    for name in ("beacon.py","bridge.py"):
        shutil.copyfile(name,root/name)
    py=home/b.PY.relative_to(b.HOME)
    py.parent.parent.parent.mkdir(parents=True)
    # New isolated venv using the test interpreter’s installed dependencies.
    py.parent.parent.mkdir()
    (py.parent.parent/"CHECKED").touch()
    import venv
    venv.EnvBuilder(with_pip=False, symlinks=True).create(py.parent.parent)
    site=py.parent.parent / f"lib/python{sys.version_info.major}.{sys.version_info.minor}/site-packages"
    (site/"drill.pth").write_text(str(Path(sys.prefix)/site.relative_to(py.parent.parent))+"\n"+
                                  str(Path(sys.modules["lmc5"].__file__).resolve().parents[1])+"\n")
    binary=home/b.BIN.relative_to(b.HOME)
    binary.parent.mkdir(parents=True)
    shutil.copyfile("tests/fake_client.py",binary)
    binary.chmod(0o700)
    data=home/b.DATA.relative_to(b.HOME)
    initialize(data)
    with ShiguangStore(data/DATABASE) as db:
        for i,(key,content) in enumerate([("demo.usb.001","邮筒"),("fiction.linglan_island.lighthouse","铃兰岛"),("private","FICTITIOUS_PRIVATE")]):
            db.write_fact(source="operit",title="虚构",content=content,fact_key=key,
                          request_id=f"operit:demo-{i}",base_id=None)
    proxy.bind(("127.0.0.1",0))
    proxy.listen()
    testkey="sk-"+secrets.token_urlsafe(24)
    setup=json.dumps(["tunnel_"+"a"*32,testkey,proxy.getsockname()[1]])
    code="""import sys,pathlib,json
sys.path.insert(0, str(pathlib.Path.cwd()))
import beacon as b
b.STATE=b.HOME/'status'
config=json.loads(sys.stdin.read())
b.lookup=lambda:config
sys.exit(b.service())
"""
    child=subprocess.Popen(["/usr/bin/python3","-I","-B","-c",code],cwd=root,
                           env={"HOME":str(home),"PATH":os.defpath,"LANG":"C.UTF-8"},
                           stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
    child.stdin.write(setup)
    child.stdin.close()
    try:
        deadline=time.monotonic()+30
        while time.monotonic()<deadline:
            if (home/"error.txt").exists():
                print((home/"error.txt").read_text()[-800:])
                raise RuntimeError("Bridge drill failed")
            assert child.poll() is None, "Supervisor quit"
            if (home/"status").is_file():
                state=json.loads((home/"status").read_text())
                if state['state'] not in ['start','unlock','online','connect']:
                    raise RuntimeError(state['state'])
                if state['state']=='online'  and state['seen']:
                    break
            time.sleep(.25)
        else:
            raise RuntimeError(state['state'])
        assert b.ready(8765) and state["local"]
        assert testkey not in (home/"status").read_text()
    finally:
        child.terminate()
        child.wait(timeout=12)
        stdout,stderr=child.stdout.read(),child.stderr.read()
        assert testkey not in stdout+stderr
        if stderr:
            print(stderr[-800:])
    assert not b.ready(8765)
    print("PASS real service, stdio MCP tools, isolated fake tunnel, read marker, clean stop")
