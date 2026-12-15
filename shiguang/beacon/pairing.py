"""Debian desktop Secret Service and a passphrase-protected offline alternative."""
import base64
import ctypes as ct
import json
import os
from pathlib import Path
import resource
import subprocess
import sys
import tempfile

HOME = Path.home()
TOOL = Path("/usr/bin/secret-tool")
PY = HOME / ".local/opt/shiguang/v0.2-1c355a2154e1/bin/python"
CONFIG = HOME / ".local/share/shiguang-beacon/pairing.json"
ATTRS = ["application", "cn.shiguang.beacon", "profile", "readonly-r3"]
LABEL = "拾光灯塔 · 只读试连"
MAGIC = b"Shiguang-Beacon-1"


def native_secret(operation, data):
    # Bind the fixed signatures; the single schema never includes secret values.
    lib = ct.CDLL("libsecret-1.so.0")
    ptr, string, integer = ct.c_void_p, ct.c_char_p, ct.c_int

    def function(name, result, *args):
        fn = getattr(lib, "secret_" + name)
        fn.argtypes = list(args)
        fn.restype = result
        return fn

    schema = function("schema_new", ptr, string, integer)(
        b"cn.shiguang.beacon", 0, b"application", 0, b"profile", 0, None)
    if not schema:
        raise RuntimeError
    attrs = [s.encode() for s in ATTRS] + [None]
    try:
        if operation == "store":
            put = function("password_store_sync", integer, ptr, string, string, string, ptr, ptr)
            if not put(schema, None, LABEL.encode(), data, None, None, *attrs):
                raise RuntimeError
            return b""
        if operation == "lookup":
            get = function("password_lookup_sync", ptr, ptr, ptr, ptr)
            result = get(schema, None, None, *attrs)
            if not result:
                raise RuntimeError
            try:
                return ct.string_at(result)
            finally:
                function("password_free", None, ptr)(result)
        if operation == "clear":
            clear = function("password_clear_sync", integer, ptr, ptr, ptr)
            if not clear(schema, None, None, *attrs):
                raise RuntimeError
            return b""
        raise ValueError
    finally:
        function("schema_unref", None, ptr)(schema)


def crypt(operation, password, data):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
    if not isinstance(password, str) or len(password.strip()) < 12:
        raise ValueError
    if operation == "seal":
        salt, nonce = os.urandom(16), os.urandom(12)
    elif operation == "open" and 44 < len(data) <= 8192:
        salt, nonce, data = data[:16], data[16:28], data[28:]
    else:
        raise ValueError
    key = Scrypt(salt=salt, length=32, n=2**17, r=8, p=1).derive(password.encode())
    if operation == "seal":
        return salt + nonce + AESGCM(key).encrypt(nonce, data, MAGIC)
    return AESGCM(key).decrypt(nonce, data, MAGIC)


def dialog(probe):
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        raise RuntimeError
    title = "拾光灯塔 · 解锁本机配对"
    label = "输入你设置的灯塔口令（不是隧道密钥）"
    for exe in ("/usr/bin/zenity", "/usr/bin/yad"):
        if os.access(exe, os.X_OK):
            if probe:
                return b"ok"
            return subprocess.run([exe, "--entry", "--hide-text", "--title="+title, "--text="+label],
                                  capture_output=True, check=True).stdout.rstrip(b"\n")
    try:
        import gi
        gi.require_version("Gtk", "3.0")
        from gi.repository import Gtk
        if not Gtk.init_check()[0]:
            raise RuntimeError
    except Exception:
        from tkinter import Tk, simpledialog
        window = Tk()
        window.withdraw()
        try:
            if probe:
                return b"ok"
            return (simpledialog.askstring(title, label, show="*", parent=window) or "").encode()
        finally:
            window.destroy()
    if probe:
        return b"ok"
    box = Gtk.Dialog(title=title)
    box.set_border_width(14)
    box.add_buttons("取消", Gtk.ResponseType.CANCEL, "解锁", Gtk.ResponseType.OK)
    box.set_default_response(Gtk.ResponseType.OK)
    field = Gtk.Entry()
    field.set_visibility(False)
    field.set_activates_default(True)
    area = box.get_content_area()
    area.set_spacing(10)
    area.add(Gtk.Label(label=label))
    area.add(field)
    box.show_all()
    try:
        return field.get_text().encode() if box.run() == Gtk.ResponseType.OK else b""
    finally:
        box.destroy()


def helper(operation):
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    try:
        raw = sys.stdin.buffer.read(65536)
        if operation in ("open", "seal"):
            password, b64 = json.loads(raw)
            result = crypt(operation, password, base64.b64decode(b64, validate=True))
        elif operation in ("prompt", "probe"):
            result = dialog(operation == "probe")
        elif operation == "crypto-check":
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM
            from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
            result = b"ok"
        else:
            result = native_secret(operation, raw)
        sys.stdout.buffer.write(result)
    except Exception:
        raise SystemExit(1)


def child(operation, data=b"", timeout=100):
    exe = PY if operation in ("seal", "open", "crypto-check") else "/usr/bin/python3"
    code = "import sys; sys.path.insert(0,sys.argv[1]); import pairing; pairing.helper(sys.argv[2])"
    return subprocess.run([exe, "-I", "-B", "-c", code, str(Path(__file__).parent), operation],
                          input=data, capture_output=True, timeout=timeout, check=True).stdout


def keyring(kind, operation, data=b""):
    if kind == "native":
        return child(operation, data)
    if kind != "tool" or operation not in ("store","lookup","clear"):
        raise ValueError
    label = ["--label="+LABEL] if operation == "store" else []
    return subprocess.run([TOOL, operation, *label, *ATTRS], input=data, capture_output=True,
                          timeout=100, check=True).stdout.rstrip(b"\n")


def desktop_keyring():
    """Detect a running or activatable Secret Service without unlocking or reading items."""
    try:
        for method in ("ListNames", "ListActivatableNames"):
            answer = subprocess.run(
                ["/usr/bin/gdbus", "call", "--session", "--dest", "org.freedesktop.DBus",
                 "--object-path", "/org/freedesktop/DBus",
                 "--method", "org.freedesktop.DBus." + method],
                capture_output=True, timeout=3, check=True)
            if b"'org.freedesktop.secrets'" in answer.stdout:
                return True
        return False
    except (OSError, subprocess.SubprocessError):
        return None


def providers():
    available = []
    if os.access(TOOL, os.X_OK):
        available.append("tool")
    try:
        ct.CDLL("libsecret-1.so.0")
        available.append("native")
    except OSError:
        pass
    return available


def vault_ready():
    try:
        return child("crypto-check", timeout=10) == child("probe", timeout=10) == b"ok"
    except Exception:
        return False


def vault(operation, password, data):
    return child(operation, json.dumps([password,base64.b64encode(data).decode()]).encode())


def private(path, directory=False):
    import stat
    s = path.lstat()
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    if not kind(s.st_mode) or s.st_uid != os.getuid() or s.st_mode & 0o077:
        raise ValueError


def config():
    private(CONFIG.parent, True)
    private(CONFIG)
    obj = json.loads(CONFIG.read_bytes())
    if obj["kind"] not in ("tool", "native", "vault"):
        raise ValueError
    return obj


def publish(obj):
    CONFIG.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    private(CONFIG.parent, True)
    if os.path.lexists(CONFIG):
        config()
    with tempfile.NamedTemporaryFile(dir=CONFIG.parent, delete=False) as f:
        try:
            f.write(json.dumps(obj).encode())
            f.flush()
            os.fsync(f.fileno())
            os.replace(f.name, CONFIG)
        finally:
            Path(f.name).unlink(missing_ok=True)


def save(kind, data, password=None):
    obj = {"kind":kind}
    if kind == "vault":
        blob = vault("seal",password,data)
        if vault("open",password,blob) != data:
            raise ValueError
        obj["blob"] = base64.b64encode(blob).decode()
    else:
        keyring(kind,"store",data)
        if keyring(kind,"lookup") != data:
            raise ValueError
    publish(obj)


def load():
    obj = config()
    if obj["kind"] == "vault":
        password = child("prompt",timeout=120).decode()
        return vault("open",password,base64.b64decode(obj["blob"],validate=True))
    return keyring(obj["kind"],"lookup")


def forget():
    kind = config()["kind"]
    if kind != "vault":
        keyring(kind,"clear")
    CONFIG.unlink()
