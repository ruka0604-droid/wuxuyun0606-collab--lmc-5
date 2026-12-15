#!/usr/bin/python3 -I
"""User service and fixed-command native messaging host. No shell or browser data."""
import fcntl
import http.client
import json
import os
from pathlib import Path
import re
import resource
import shutil
import stat
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time

ORIGIN = "chrome-extension://enlacpmacdlgifieaoeegomhpcocnlhb/"
HOST = "cn.shiguang.beacon"
UNIT = "shiguang-beacon.service"
HOME = Path.home()
ROOT = HOME / "拾光灯塔"
PY = HOME / ".local/opt/shiguang/v0.2-1c355a2154e1/bin/python"
BIN = HOME / ".local/opt/shiguang-tunnel-v0.0.23/tunnel-client"
DATA = HOME / ".local/share/shiguang"
TOOL = "/usr/bin/secret-tool"
CTL = "/usr/bin/systemctl"
ATTRS = ["application", HOST, "profile", "readonly-r3"]
STATE = Path("/run/user") / str(os.getuid()) / "shiguang-beacon/status"
STATES = {"off", "start", "unlock", "connect", "online", "reconnect", "proxy", "config",
          "auth", "limited", "busy", "missing", "fixture", "failed", "manager", "stopping"}


def snapshot(code, local=False, seen=0):
    return {"state": code, "local": local, "seen": seen}


def report(code, local=False, seen=0):
    tmp = STATE.with_suffix(".new")
    tmp.write_text(json.dumps(snapshot(code, local, seen)))
    tmp.replace(STATE)


def manager(*args):
    return subprocess.run([CTL, "--user", *args, UNIT], capture_output=True,
                          timeout=6, text=True)


def dispatch(op):
    if op not in ("status", "start", "stop"):
        return snapshot("failed")
    try:
        if op == "stop":
            result = manager("stop", "--no-block")
            return snapshot("manager" if result.returncode else "stopping")
        result = manager("show", "-p", "ActiveState", "--value")
        if result.returncode:
            return snapshot("manager")
        mode = result.stdout.strip()
        if mode in ("inactive", "failed"):
            if op == "start":
                if manager("start", "--no-block").returncode:
                    return snapshot("manager")
                return snapshot("start")
            return snapshot("off" if mode == "inactive" else "failed")
        if mode == "deactivating":
            return snapshot("stopping")
        if mode not in ("active", "activating", "reloading"):
            return snapshot("manager")
        if not STATE.is_file():
            return snapshot("start")
        s = json.loads(STATE.read_text())
        if s.get("state") not in STATES or time.time() - STATE.stat().st_mtime > (85 if s.get("state") == "unlock" else 30):
            return snapshot("failed")
        if op == "start" and s["state"] in ("proxy","auth","busy","missing","fixture","config","failed"):
            return snapshot("manager" if manager("restart","--no-block").returncode else "start")
        seen = s.get("seen")
        return snapshot(s["state"], s.get("local") is True, seen if type(seen) is int else 0)
    except Exception:
        return snapshot("manager")


def native(origin, stream, out):
    if origin != ORIGIN:
        return 1
    try:
        length, = struct.unpack("=I", stream.read(4))
        if not 1 <= length <= 128:
            return 1
        raw = stream.read(length)
        if len(raw) != length:
            return 1
        obj = json.loads(raw)
        if not isinstance(obj, dict) or set(obj) != {"op"} or obj["op"] not in ("start","stop","status"):
            return 1
        msg = json.dumps(dispatch(obj["op"])).encode()
        out.write(struct.pack("=I", len(msg)) + msg)
        out.flush()
        return 0
    except Exception:
        return 1


def valid(tid, key, port):
    return (isinstance(tid, str) and re.fullmatch(r"tunnel_[a-z0-9]{32}", tid)
            and isinstance(key, str) and key.startswith("sk-") and not key.startswith("sk-admin")
            and key.isascii() and key.isprintable() and " " not in key and 20 <= len(key) <= 1024
            and type(port) is int and 1 <= port <= 65535 and port != 8765)


def lookup():
    got = subprocess.run([TOOL, "lookup", *ATTRS], capture_output=True, timeout=75, check=True)
    data = json.loads(got.stdout)
    if not isinstance(data, list) or len(data) != 3 or not valid(*data):
        raise ValueError
    return data


def ready(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=.5):
            return True
    except OSError:
        return False


def prereqs():
    for p in (PY.parent.parent, BIN.parent, BIN, DATA, DATA/"memory.sqlite",
              DATA/"shiguang-clients.json"):
        info = p.lstat()
        kind = stat.S_ISDIR if p in (PY.parent.parent, BIN.parent, DATA) else stat.S_ISREG
        if not kind(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError
    return (PY.parent.parent/"CHECKED").is_file() and os.access(PY, os.X_OK) and os.access(BIN, os.X_OK)


def status_http(urlfile):
    try:
        m = re.fullmatch(r"http://127[.]0[.]0[.]1:([0-9]{1,5})(?:/(?:healthz|readyz)?)?",
                         urlfile.read_text().strip())
        if not m:
            return "connect"
        def get(endpoint):
            c = http.client.HTTPConnection("127.0.0.1", int(m[1]), timeout=2)
            try:
                c.request("GET", endpoint)
                res = c.getresponse()
                return res.status, res.read(131072)
            finally:
                c.close()
        ok = get("/readyz")[0] == 200
        status, body = get("/health/control-plane")
        obj = json.loads(body)
        cp = obj.get("components", {}).get("control-plane", obj)
        code = (cp.get("details") or {}).get("http_status")
        if code in (401, 403, 404):
            return "auth"
        if code == 429:
            return "limited"
        if ok and status == 200 and cp.get("status") == "ok":
            return "online"
    except Exception:
        pass
    return "connect"


def launch(tmp, tid, key, port):
    bridge = tmp/"bridge.py"
    shutil.copyfile(ROOT/"bridge.py", bridge)
    cmd = "/usr/bin/python3 -I -B " + str(bridge)
    env = {"HOME":str(HOME), "PATH":os.defpath, "LANG":"C.UTF-8",
           "CONTROL_PLANE_TUNNEL_ID":tid, "CONTROL_PLANE_API_KEY":key,
           "XDG_CONFIG_HOME":str(tmp), "CONTROL_PLANE_HTTP_PROXY":f"http://127.0.0.1:{port}"}
    return subprocess.Popen([str(BIN), "run", "--mcp.command", cmd, "--control-plane.poll-channel=main",
                             "--health.listen-addr", "127.0.0.1:0", "--health.url-file", str(tmp/"health.url"),
                             "--admin-ui.enabled=false", "--log.format=json", "--log.level=warn"],
                            cwd=tmp, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)


def finish(p):
    if p is not None and p.poll() is None:
        p.terminate()
        try:
            p.wait(timeout=3)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()


def supervise(tmp):
    try:
        if not prereqs():
            return "missing"
        lock = BIN.open("rb")
    except Exception:
        return "missing"
    with lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return "busy"
        if ready(8765):
            return "busy"
        try:
            sys.path.insert(0, str(ROOT))
            from bridge import records
            records(DATA/"memory.sqlite")
        except Exception:
            return "fixture"
        report("unlock")
        try:
            tid, key, port = lookup()
        except Exception:
            return "config"
        if not ready(port):
            return "proxy"
        report("start")
        local = tunnel = None
        try:
            local = subprocess.Popen([str(PY), "-I", "-B", "-m", "lmc5.shiguang_service", "serve"],
                                     cwd=tmp, env={"HOME":str(HOME), "PATH":os.defpath, "LANG":"C.UTF-8"},
                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            for _ in range(150):
                if local.poll() is not None:
                    return "failed"
                if ready(8765):
                    break
                time.sleep(.1)
            else:
                return "failed"
            report("connect", True)
            tunnel = launch(tmp, tid, key, port)
            del tid, key
            was_online = False
            while True:
                if local.poll() is not None or not ready(8765):
                    raise RuntimeError
                state = status_http(tmp/"health.url")
                if state == "auth":
                    return "auth"
                if tunnel.poll() is not None:
                    raise RuntimeError
                if state == "online":
                    was_online = True
                elif state == "connect" and was_online:
                    state = "reconnect"
                marker = tmp/"read.ok"
                report(state, True, int(marker.stat().st_mtime) if marker.exists() else 0)
                time.sleep(3)
        finally:
            finish(tunnel)
            finish(local)


def service():
    def stop(*_):
        raise SystemExit(0)
    signal.signal(signal.SIGTERM, stop)
    report("start")
    with tempfile.TemporaryDirectory(prefix="shiguang-", dir="/tmp") as folder:
        error = supervise(Path(folder))
    # Keep an actionable reason visible briefly. Do not retry bad credentials.
    for _ in range(15):
        report(error)
        time.sleep(2)
    return 0


if __name__ == "__main__":
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    if len(sys.argv) == 2 and sys.argv[1] == "--service":
        sys.exit(service())
    sys.exit(native(sys.argv[1] if len(sys.argv) == 2 else "", sys.stdin.buffer, sys.stdout.buffer))
