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
import threading

ORIGIN = "chrome-extension://enlacpmacdlgifieaoeegomhpcocnlhb/"
HOST = "cn.shiguang.beacon"
HOME = Path.home()
ROOT = HOME / "拾光灯塔"
PY = HOME / ".local/opt/shiguang/v0.2-1c355a2154e1/bin/python"
BIN = HOME / ".local/opt/shiguang-tunnel-v0.0.23/tunnel-client"
DATA = HOME / ".local/share/shiguang"
RUN = HOME / ".local/share/shiguang-beacon"
STATE = RUN / "status"
LOCK = RUN / "service.lock"
STOP = RUN / "stop"
STATES = {"off", "start", "unlock", "connect", "online", "reconnect", "proxy", "config",
          "auth", "limited", "busy", "missing", "fixture", "failed", "manager", "stopping", "stalled"}


def snapshot(code, local=False, seen=0):
    return {"state": code, "local": local, "seen": seen}


def report(code, local=False, seen=0):
    tmp = STATE.with_suffix(".new")
    tmp.write_text(json.dumps(snapshot(code, local, seen)))
    tmp.replace(STATE)


def setup_run():
    RUN.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = RUN.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("Private run directory required")


def session_env():
    # The desktop unlock dialog and Secret Service need the logged-in user's session.
    keys = ("DISPLAY","WAYLAND_DISPLAY","XDG_RUNTIME_DIR","DBUS_SESSION_BUS_ADDRESS",
            "XAUTHORITY","XDG_CURRENT_DESKTOP","XDG_SESSION_TYPE","XDG_CONFIG_HOME")
    return dict({k:os.environ[k] for k in keys if k in os.environ},
                HOME=str(HOME), PATH=os.defpath, LANG="C.UTF-8")


def spawn(lock):
    subprocess.Popen(["/usr/bin/python3", "-I", "-B", str(ROOT/"beacon.py"),
                      "--service", str(lock.fileno())],
                     cwd=ROOT, env=session_env(), start_new_session=True,
                     pass_fds=(lock.fileno(),), stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def state_now(running):
    if not STATE.is_file():
        return snapshot("start" if running else "off")
    try:
        data = json.loads(STATE.read_text())
        code = data.get("state")
        age = time.time() - STATE.stat().st_mtime
        if not running:
            if age < 300 and code in ("config","proxy","auth","busy","missing","fixture","failed"):
                return snapshot(code)
            return snapshot("off")
        if STOP.exists():
            return snapshot("stopping")
        if code not in STATES or age > (160 if code == "unlock" else 35):
            return snapshot("stalled")
        seen = data.get("seen")
        return snapshot(code, data.get("local") is True, seen if type(seen) is int else 0)
    except (OSError, ValueError, TypeError, AttributeError):
        return snapshot("stalled" if running else "off")


def dispatch(op):
    if op not in ("status","start","stop"):
        return snapshot("failed")
    try:
        setup_run()
        # Serialize actions, and hand a separate lifetime lock to the worker.
        # No PID file is trusted and no unrelated process is signalled.
        with (RUN/"action.lock").open("a") as action, LOCK.open("a") as lock:
            fcntl.flock(action, fcntl.LOCK_EX)
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                if op == "stop":
                    STOP.touch(mode=0o600)
                    return snapshot("stopping")
                return state_now(True)
            if op == "stop":
                STOP.unlink(missing_ok=True)
                STATE.unlink(missing_ok=True)
                return snapshot("off")
            if op == "start":
                STOP.unlink(missing_ok=True)
                report("start")
                spawn(lock)
                return snapshot("start")
            return state_now(False)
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
    sys.path.insert(0, str(ROOT))
    import pairing
    data = json.loads(pairing.load())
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


def watch_stop():
    while not STOP.exists():
        time.sleep(.25)
    os.kill(os.getpid(), signal.SIGTERM)


def service():
    def stop(*_):
        raise SystemExit(0)
    signal.signal(signal.SIGTERM, stop)
    threading.Thread(target=watch_stop, daemon=True).start()
    try:
        for attempt in range(3):
            report("start")
            try:
                with tempfile.TemporaryDirectory(prefix="shiguang-", dir="/tmp") as folder:
                    error = supervise(Path(folder))
                report(error)
                return 0
            except Exception:
                if attempt == 2:
                    report("failed")
                    return 1
                report("reconnect")
                time.sleep(6 * (attempt + 1))
    finally:
        if STOP.exists():
            report("off")


def inherited(fd):
    actual = os.fstat(fd)
    if not os.path.samestat(actual, LOCK.stat()) or not stat.S_ISREG(actual.st_mode):
        return 1
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    os.set_inheritable(fd, False)
    return service()


if __name__ == "__main__":
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    if len(sys.argv) == 3 and sys.argv[1] == "--service":
        sys.exit(inherited(int(sys.argv[2])))
    sys.exit(native(sys.argv[1] if len(sys.argv) == 2 else "", sys.stdin.buffer, sys.stdout.buffer))
