"""Install the Shiguang Chrome pilot for the current Debian desktop user."""
import argparse
import getpass
import json
import os
from pathlib import Path
import resource
import subprocess
import sys
import tempfile
import warnings
import zipfile

# -I doesn't put the current directory on sys.path when running from source.
if not zipfile.is_zipfile(sys.argv[0]):
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import beacon as b

HOSTFILE = b.HOME/".config/google-chrome/NativeMessagingHosts"/(b.HOST+".json")
UNITFILE = b.HOME/".config/systemd/user"/b.UNIT


def require(cond, msg):
    if not cond:
        raise SystemExit(msg)


def ctl(*args):
    proc = subprocess.run([b.CTL, "--user", *args], capture_output=True, timeout=18)
    require(proc.returncode == 0, "无法操作用户级 systemd。请在登录桌面的普通终端运行。")
    return proc.stdout.decode().strip()


def preflight():
    require(os.getuid() != 0, "请用自己的普通账户运行，不要使用 sudo。")
    require(sys.platform == "linux" and sys.version_info >= (3,11), "需要 Debian 13 的系统 Python。")
    ctl("show", "-p", "Version")
    print("✓ 当前用户的后台管理服务可用。")
    try:
        ok = b.prereqs()
    except (OSError, ValueError):
        ok = False
    require(ok, "未找到配套的 V0.2、tunnel-client 0.0.23 或原数据库，请检查旧版本。")
    print("✓ 找到已验证的拾光环境和原有数据文件。")
    require(Path(b.TOOL).is_file(), "缺少 secret-tool。请安装 Debian 软件包 libsecret-tools 后重试。")
    print("✓ 已找到钥匙环工具。实际存取会在配对时验证。")
    if b.ready(8765):
        print("提示：旧服务仍在运行。首次点击灯塔之前，请在旧的两个终端分别按 Ctrl+C。")


def store():
    require(sys.stdin.isatty() and sys.stderr.isatty(), "请打开普通交互终端，不能重定向输入。")
    print("仅连接自己的 FlClash。两项隐藏输入只在本机使用。按 Ctrl+C 取消。")
    raw = input("FlClash 混合端口（默认 7890，回车沿用）> ").strip() or "7890"
    require(raw.isdecimal() and len(raw) <= 5, "端口格式不正确。")
    port = int(raw)
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        tid = getpass.getpass("1/2  Shiguang-Private 完整隧道 ID（隐藏）> ").strip()
        key = getpass.getpass("2/2  Shiguang-Tunnel 受限运行密钥（隐藏）> ").strip()
    require(b.valid(tid, key, port), "格式不正确。请核对端口、隧道 ID 和受限运行密钥。")
    data = [tid,key,port]
    try:
        subprocess.run([b.TOOL, "store", "--label=拾光灯塔 · 只读试连", *b.ATTRS],
                       input=json.dumps(data).encode(), capture_output=True, timeout=100, check=True)
        require(b.lookup() == data, "钥匙环回读不一致，请重新配对。")
    except Exception:
        raise SystemExit("钥匙环未完成存取。请确认桌面 Secret Service 已启动并解锁，未写入明文配置。")
    print("✓ 已通过本机钥匙环回读检查。")


def payload():
    files = {}
    with zipfile.ZipFile(sys.argv[0]) as z:
        for name in z.namelist():
            if name in ("beacon.py","bridge.py") or name.startswith("extension/"):
                require(".." not in Path(name).parts and not name.endswith("/"), "压缩包目录无效。")
                files[b.ROOT/name] = z.read(name)
        files[UNITFILE] = z.read(b.UNIT)
    manifest = dict(name=b.HOST, description="Shiguang Beacon", type="stdio",
                    path=str(b.ROOT/"beacon.py"), allowed_origins=[b.ORIGIN])
    files[HOSTFILE] = (json.dumps(manifest,ensure_ascii=False,indent=2)+"\n").encode()
    return files


def check_paths(files):
    require(not b.ROOT.is_symlink(), "安装目录不可为链接。")
    if b.ROOT.exists():
        require(b.ROOT.is_dir() and (b.ROOT/"beacon.py").is_file(), "家目录下已有同名项目，未覆盖。")
    for path, body in files.items():
        require(not path.is_symlink() and not path.parent.is_symlink(), "目标路径包含链接，未继续。")
        if path.exists():
            require(path.is_file() and path.read_bytes() == body, "已有不同文件，未覆盖："+str(path))


def install(files):
    added = []
    try:
        for path, body in files.items():
            if path.exists():
                continue
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with path.open("xb") as f:
                added.append(path)
                f.write(body)
                f.flush()
                os.fsync(f.fileno())
        (b.ROOT/"beacon.py").chmod(0o700)
        ctl("daemon-reload")
        require(ctl("show","-p","LoadState","--value",b.UNIT) == "loaded", "用户服务没有正常加载。")
        msg = b'{"op":"status"}'
        packet = b.struct.pack("=I", len(msg)) + msg
        proc = subprocess.run([b.ROOT/"beacon.py", b.ORIGIN],input=packet,
                              capture_output=True,timeout=12,check=True)
        reply = json.loads(proc.stdout[4:])
        require(reply["state"] in b.STATES - {"manager"}, "本地控制程序自检未通过。")
    except BaseException:
        for path in reversed(added):
            path.unlink(missing_ok=True)
        for directory in (b.ROOT/"extension", b.ROOT):
            try:
                directory.rmdir()
            except OSError:
                pass
        raise
    print("✓ 本地控制程序已安装并通过检查，尚未启动服务。")
    print("Chrome 打开 chrome://extensions ，开启开发者模式，选择「加载已解压的扩展程序」。")
    print("在选择目录窗口按 Ctrl+L，粘贴下一行路径，确认并固定灯塔图标。")
    print(b.ROOT/"extension")
    print("首次点击前请停止原有两个终端并保持 FlClash 开启。")


def remove(files):
    if UNITFILE.exists():
        ctl("stop", b.UNIT)
    for path in files:
        path.unlink(missing_ok=True)
    for path in (b.ROOT/"extension",b.ROOT):
        try:
            path.rmdir()
        except OSError:
            pass
    ctl("daemon-reload")
    print("已移除本版本的控制组件。请在 Chrome 扩展管理页移除拾光。")
    print("原有服务程序、记忆库和钥匙环均保留。如需清除专用配对项，请使用 --forget。")


def main():
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_CORE, (0,0))
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    for name in ("check","pair","remove","forget"):
        mode.add_argument("--"+name,action="store_true")
    args = parser.parse_args()
    require(os.getuid()!=0,"请不要使用 sudo。")
    if args.forget:
        require(input("只清除灯塔专用配对项，输入 DELETE 确认 > ")=="DELETE","已取消。")
        subprocess.run([b.TOOL,"clear",*b.ATTRS],capture_output=True,check=True,timeout=60)
        print("已请求清除已解锁的灯塔配对项。请在系统钥匙环中确认。")
        return
    if args.check:
        preflight()
        print("检查结束，未读取隧道凭据，未安装或启动。")
        return
    files = payload()
    check_paths(files)
    if args.remove:
        remove(files)
        return
    preflight()
    if args.pair:
        require(HOSTFILE.exists() and UNITFILE.exists(), "请先完成安装。")
        store()
        print("配对已更新，下次启动时生效。")
        return
    print("将为当前用户安装拾光灯塔 0.4.1 并设置配对项。不会设为开机自动启动。")
    require(input("输入 1 并回车继续，其他输入退出 > ").strip()=="1","已取消。")
    store()
    install(files)


if __name__=="__main__":
    try:
        main()
    except (KeyboardInterrupt,EOFError,getpass.GetPassWarning):
        sys.exit("操作已取消。未打印配对信息。")
    except Exception as exc:
        sys.exit("操作未完成（"+type(exc).__name__+"）。请核对运行环境与权限。已保存的钥匙环项可用 --forget 清除。")
