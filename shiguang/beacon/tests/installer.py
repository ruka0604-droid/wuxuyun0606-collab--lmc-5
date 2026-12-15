"""Isolated CLI walkthrough with a fake credential store and fake user manager only."""
from pathlib import Path
import os
import pexpect
import secrets
import subprocess
import tempfile
import zipfile

with tempfile.TemporaryDirectory() as tmp:
    root=Path(tmp)
    env=dict(PATH=os.defpath, HOME=tmp, LANG="C.UTF-8")
    os.umask(0o077)
    app=root/".local/opt/shiguang/v0.2-1c355a2154e1"
    binary=root/".local/opt/shiguang-tunnel-v0.0.23/tunnel-client"
    data=root/".local/share/shiguang"
    for path in [app/"bin/python",app/"CHECKED",binary,data/"memory.sqlite",data/"shiguang-clients.json"]:
        path.parent.mkdir(exist_ok=True,parents=True)
        path.write_bytes(b"fixture")
        path.chmod(0o700)
    secret=root/"fake-secret"
    ctl=root/"fake-ctl"
    secret.write_text("""#!/bin/sh
case "$1" in
store) cat > "$HOME/fake-item";;
lookup) cat "$HOME/fake-item";;
clear) rm "$HOME/fake-item";;
esac
""")
    ctl.write_text("""#!/bin/sh
case "$*" in
*LoadState*) echo loaded;;
*ActiveState*) echo inactive;;
esac
""")
    for exe in (secret,ctl):
        exe.chmod(0o700)
    pack=root/"trial.zip"
    with zipfile.ZipFile(pack,"w") as z:
        for path in [Path("__main__.py"), Path("shiguang-beacon.service"),*Path("extension").glob("*"),Path("bridge.py")]:
            z.write(path)
        z.writestr("beacon.py",Path("beacon.py").read_text().replace("/usr/bin/systemctl",str(ctl)).replace("/usr/bin/secret-tool",str(secret)))
    base=["/usr/bin/python3","-I",str(pack)]
    def run(*args):
        return subprocess.run([*base,*args],env=env,cwd=root,check=True,capture_output=True)
    run("--check")
    for options in ([],["--pair"]):
        child=pexpect.spawn(base[0],base[1:]+options,env=env,cwd=tmp,timeout=12,encoding="utf-8")
        if not options:
            child.expect("其他输入退出 > ")
            child.sendline("1")
        child.expect("7890.*> ")
        child.sendline("")
        child.expect("隧道 ID（隐藏）> ")
        tid="tunnel_"+secrets.token_hex(16)
        child.sendline(tid)
        child.expect("运行密钥（隐藏）> ")
        token="sk-"+secrets.token_urlsafe(30)
        child.sendline(token)
        child.expect(pexpect.EOF)
        assert token not in child.before
        child.close()
        assert child.exitstatus==0,child.exitstatus
        for f in root.rglob("*"):
            if f.is_file() and f.name!="fake-item":
                assert token.encode() not in f.read_bytes()
    assert (root/"拾光灯塔/extension/manifest.json").is_file()
    run("--remove")
    assert not (root/"拾光灯塔").exists()
    assert (root/"fake-item").exists()
    assert (data/"memory.sqlite").read_bytes()==b"fixture"
    print("PASS zip check, install, native status, re-pair, uninstall and fixture preservation")
