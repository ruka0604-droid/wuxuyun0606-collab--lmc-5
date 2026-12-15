"""Run with python3 -m unittest discover -s tests in this directory. No real credentials."""
import base64
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import secrets
import sqlite3
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import beacon as b
import bridge
import pairing


def file_module(file):
    spec = importlib.util.spec_from_file_location("installer", file)
    obj = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(obj)
    return obj


class Beacon(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.state = self.home/"status"
        self.patch(b, "STATE", self.state)
        self.patch(b, "ROOT", self.home/"拾光灯塔")
        self.patch(b,"RUN",self.home)
        self.patch(b,"LOCK",self.home/"service.lock")
        self.patch(b,"STOP",self.home/"stop")
        self.patch(pairing,"CONFIG",self.home/"private/pairing.json")
        self.patch(pairing,"TOOL",Path("/no-real-keyring"))

    def patch(self, obj, attr, value):
        m = mock.patch.object(obj, attr, value)
        m.start()
        self.addCleanup(m.stop)

    def test_manifest(self):
        manifest = json.loads(Path("extension/manifest.json").read_text())
        self.assertEqual(set(manifest["permissions"]), {"alarms","nativeMessaging"})
        self.assertNotIn("host_permissions",manifest)
        public = base64.b64decode(manifest["key"])
        sha = hashlib.sha256(public).hexdigest()[:32]
        extension = sha.translate(str.maketrans("0123456789abcdef","abcdefghijklmnop"))
        self.assertEqual(b.ORIGIN,"chrome-extension://"+extension+"/")
        for path in manifest["icons"].values():
            self.assertTrue(Path("extension",path).exists())

    def test_framing(self):
        with mock.patch.object(b,"dispatch",return_value=b.snapshot("start")) as func:
            msg = b'{"op":"start"}'
            wire = struct.pack("=I",len(msg))+msg
            out = io.BytesIO()
            self.assertEqual(b.native(b.ORIGIN,io.BytesIO(wire),out),0)
            result = out.getvalue()
            self.assertEqual(struct.unpack("=I",result[:4])[0],len(result)-4)
            self.assertEqual(json.loads(result[4:]),b.snapshot("start"))
            func.assert_called_once_with("start")
            self.assertEqual(b.native("bad",io.BytesIO(wire),out),1)
            for m in (b'{}',b'{"op":"write"}',b'{"op":"start","url":"bad"}',b'[]',b'x'*129):
                self.assertEqual(b.native(b.ORIGIN,io.BytesIO(struct.pack("=I",len(m))+m),out),1)
            self.assertEqual(b.native(b.ORIGIN,io.BytesIO(wire[:-1]),out),1)
            self.assertEqual(func.call_count,1)

    def test_fixed_commands(self):
        with mock.patch.object(b,"spawn") as spawn:
            self.assertEqual(b.dispatch("status")["state"],"off")
            self.assertEqual(b.dispatch("start")["state"],"start")
            self.assertEqual(b.dispatch("stop")["state"],"off")
            self.assertEqual(b.dispatch("write")["state"],"failed")
            spawn.assert_called_once()

    def test_already_running(self):
        with b.LOCK.open("a") as fd, mock.patch.object(b,"spawn") as spawn:
            b.fcntl.flock(fd,b.fcntl.LOCK_EX)
            b.report("online",True,123)
            self.assertEqual(b.dispatch("start"),b.snapshot("online",True,123))
            os.utime(self.state,(1,1))
            self.assertEqual(b.dispatch("status")["state"],"stalled")
            self.assertEqual(b.dispatch("stop")["state"],"stopping")
            self.assertTrue(b.STOP.exists())
            spawn.assert_not_called()
        self.assertEqual(b.dispatch("status")["state"],"off")

    def test_untrusted_status(self):
        self.state.write_text('{"state":"online","key":"synthetic","seen":"hidden"}')
        self.assertEqual(b.state_now(True),b.snapshot("online"))
        self.assertEqual(b.dispatch("status"),b.snapshot("off"))
        self.state.write_text('{"state":"never-return-me"}')
        self.assertEqual(b.state_now(True),b.snapshot("stalled"))

    def test_failed_start(self):
        b.report("proxy")
        self.assertEqual(b.dispatch("status")["state"],"proxy")
        with mock.patch.object(b,"spawn",side_effect=OSError):
            self.assertEqual(b.dispatch("start")["state"],"manager")

    def test_private_location(self):
        self.home.chmod(0o755)
        self.assertEqual(b.dispatch("start")["state"],"manager")
        self.assertFalse(b.LOCK.exists())

    def test_desktop_keyring(self):
        with mock.patch.object(subprocess,"run") as run:
            run.return_value.stdout = b"(['org.freedesktop.Notifications'],)"
            self.assertIs(pairing.desktop_keyring(),False)
            run.return_value.stdout = b"(['org.freedesktop.secrets'],)"
            self.assertIs(pairing.desktop_keyring(),True)
            run.side_effect = FileNotFoundError()
            self.assertIsNone(pairing.desktop_keyring())

    def test_direct_libsecret(self):
        data = secrets.token_bytes(24)
        with mock.patch.object(pairing,"child",side_effect=[b"",data,data]) as child:
            pairing.save("native",data)
            self.assertEqual(pairing.load(),data)
            self.assertEqual(child.call_count,3)
            self.assertNotIn(data,pairing.CONFIG.read_bytes())

    def test_no_downgrade(self):
        with mock.patch.object(pairing,"child",side_effect=ValueError):
            with self.assertRaises(ValueError):
                pairing.save("native",b"synthetic")
            self.assertFalse(pairing.CONFIG.exists())

    def test_vault(self):
        phrase=secrets.token_urlsafe(20)
        data=secrets.token_urlsafe(30).encode()
        self.patch(pairing,"PY",Path(sys.executable))
        pairing.save("vault",data,phrase)
        body=pairing.CONFIG.read_bytes()
        self.assertFalse(pairing.CONFIG.stat().st_mode & 0o077)
        self.assertNotIn(phrase.encode(),body)
        self.assertNotIn(data,body)
        original=pairing.child
        for password in (phrase,phrase+"wrong"):
            def stub(operation,*args,**kwargs):
                if operation=="prompt":
                    return password.encode()
                return original(operation,*args,**kwargs)
            with mock.patch.object(pairing,"child",side_effect=stub):
                if password==phrase:
                    self.assertEqual(pairing.load(),data)
                else:
                    with self.assertRaises(subprocess.CalledProcessError):
                        pairing.load()
        with self.assertRaises(subprocess.CalledProcessError):
            pairing.vault("open",phrase,b"X"*100)
        pairing.forget()
        self.assertFalse(pairing.CONFIG.exists())

    def test_keyring_roundtrip(self):
        tid = "tunnel_"+"a"*32
        token = "sk-"+secrets.token_urlsafe(24)
        self.assertTrue(b.valid(tid,token,7890))
        for bad in ["", "sk-admin-"+token, token+" ", "sk-123"]:
            self.assertFalse(b.valid(tid,bad,7890))
        self.assertFalse(b.valid(tid,token,8765))
        self.assertFalse(b.valid(tid,token,65536))
        inst = file_module("__main__.py")
        packet = json.dumps([tid,token,7890]).encode()
        with mock.patch.object(sys.stdin,"isatty",return_value=True), \
             mock.patch.object(sys.stderr,"isatty",return_value=True), \
             mock.patch("builtins.input",return_value=""), \
             mock.patch("getpass.getpass",side_effect=[tid,token]), \
             mock.patch.object(subprocess,"run",return_value=subprocess.CompletedProcess([],0,packet)) as cmd, \
             mock.patch("sys.stdout",new_callable=io.StringIO) as log:
            inst.store(["tool"],False)
            self.assertEqual(cmd.call_count,2)
            self.assertEqual(cmd.call_args_list[0].kwargs['input'],packet)
            for call in cmd.call_args_list:
                self.assertNotIn(token,str(call.args))
            self.assertNotIn(token,log.getvalue())

    def test_install_and_remove(self):
        self.patch(b,"HOME",self.home)
        inst = file_module("__main__.py")
        files = {b.ROOT/"beacon.py":b"native", b.ROOT/"extension/manifest.json":b"{}",
                 inst.HOSTFILE:b"{}"}
        data = b"0000"+json.dumps(b.snapshot("off")).encode()
        with mock.patch.object(subprocess,"run",return_value=subprocess.CompletedProcess([],0,data)):
            inst.check_paths(files)
            inst.install(files)
            inst.check_paths(files)
            inst.install(files)
        self.assertTrue(os.access(b.ROOT/"beacon.py",os.X_OK))
        other = b.ROOT/"untouched"
        other.write_text("mine")
        inst.remove(files)
        self.assertEqual(other.read_text(),"mine")
        self.assertTrue(all(not p.exists() for p in files))

    def test_reject_existing(self):
        inst = file_module("__main__.py")
        f=self.home/"existing"
        f.write_text("mine")
        with self.assertRaises(SystemExit):
            inst.check_paths({f:b"other"})
        self.assertEqual(f.read_text(),"mine")

    def test_busy_lock(self):
        self.patch(b,"prereqs",lambda:True)
        self.patch(b,"BIN",self.home/"mock")
        b.BIN.touch()
        with b.BIN.open("rb") as x:
            b.fcntl.flock(x,b.fcntl.LOCK_EX)
            self.assertEqual(b.supervise(self.home),"busy")
        self.patch(b,"ready",lambda port:True)
        self.assertEqual(b.supervise(self.home),"busy")

    def test_health(self):
        f=self.home/"health"
        f.write_text("http://example.invalid:8080/")
        with mock.patch.object(b.http.client,"HTTPConnection") as client:
            self.assertEqual(b.status_http(f),"connect")
            client.assert_not_called()
            f.write_text("http://127.0.0.1:19876/")
            response = client.return_value.getresponse.return_value
            response.status=200
            for code,expected in [(401,"auth"),(429,"limited"),(404,"auth"),(500,"connect")]:
                response.read.return_value=json.dumps({"status":"degraded","details":{"http_status":code}})
                self.assertEqual(b.status_http(f),expected)
            response.read.return_value=b'{"components":{"control-plane":{"status":"ok"}}}'
            self.assertEqual(b.status_http(f),"online")

    def test_two_allowed_records(self):
        db=self.home/"demo"
        conn=sqlite3.connect(db)
        conn.execute("CREATE TABLE memories(id, fact_key, source, title,content,status,active_fact)")
        for key,i in {**bridge.CASES,"other":3}.items():
            conn.execute("INSERT INTO memories VALUES(?,?,'operit','fiction','demo','current',1)",(i,key))
        conn.commit()
        db.chmod(0o600)
        initial=db.read_bytes()
        self.assertEqual(set(bridge.records(db)),set(bridge.CASES))
        self.assertEqual(initial,db.read_bytes())
        conn.execute("UPDATE memories SET id=123 WHERE id=2")
        conn.commit()
        conn.close()
        with self.assertRaises(ValueError):
            bridge.records(db)
