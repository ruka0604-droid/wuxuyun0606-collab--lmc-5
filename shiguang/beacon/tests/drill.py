"""Run from the beacon directory with a clean Shiguang environment. Linux only."""
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import struct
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
    # Substitute the secret provider only. No tunnel key is written to the installation.
    (root/"pairing.py").write_text("def load(): return "+repr(setup))
    host = root/"beacon.py"
    host.chmod(0o700)
    env = {"HOME":str(home),"PATH":os.defpath,"LANG":"C.UTF-8"}
    def request(op):
        msg=json.dumps({"op":op}).encode()
        result=subprocess.run([host,b.ORIGIN],input=struct.pack("=I",len(msg))+msg,
                              cwd=root,env=env,capture_output=True,check=True,timeout=10)
        assert not result.stderr
        assert testkey.encode() not in result.stdout
        assert struct.unpack("=I",result.stdout[:4])[0]==len(result.stdout)-4
        return json.loads(result.stdout[4:])

    try:
        assert request("status")["state"]=="off"
        assert request("start")["state"]=="start"
        for _ in range(90):
            state=request("status")
            if state["state"]=="online" and state["seen"]:
                break
            assert state["state"] in ("start","unlock","connect","online","reconnect"),state
            time.sleep(.22)
        else:
            raise RuntimeError(state["state"])
        assert b.ready(8765) and state["local"]
        assert request("start")["state"]=="online"
        assert testkey not in (home/".local/share/shiguang-beacon/status").read_text()
        assert not (home/"error.txt").exists()
    finally:
        assert request("stop")["state"] in ("off","stopping")
        for _ in range(50):
            if request("status")["state"]=="off":
                break
            time.sleep(.2)
        else:
            raise RuntimeError("stop timed out")
    assert not b.ready(8765)
    print("PASS host handoff, independent service, MCP, mock tunnel, duplicate start, stop")
