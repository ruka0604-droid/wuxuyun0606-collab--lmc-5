"""Install the Shiguang Chrome pilot for the current Debian desktop user."""
import argparse
import getpass
import json
import os
from pathlib import Path
import resource
import subprocess
import sys
import time
import warnings
import zipfile

# -I doesn't put the current directory on sys.path when running from source.
if not zipfile.is_zipfile(sys.argv[0]):
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import beacon as b
import pairing

HOSTFILE = b.HOME/".config/google-chrome/NativeMessagingHosts"/(b.HOST+".json")


def require(cond, msg):
    if not cond:
        raise SystemExit(msg)


def preflight():
    require(os.getuid() != 0, "请用自己的普通账户运行，不要使用 sudo。")
    require(sys.platform == "linux" and sys.version_info >= (3,11), "需要 Debian 13 的系统 Python。")
    print("✓ 独立后台模式，不需要 systemd 用户服务。")
    try:
        ok = b.prereqs()
    except (OSError, ValueError):
        ok = False
    require(ok, "未找到配套的 V0.2、tunnel-client 0.0.23 或原数据库，请检查旧版本。")
    print("✓ 找到已验证的拾光环境和原有数据文件。")
    methods = pairing.providers()
    if "tool" in methods:
        print("✓ 找到钥匙环命令工具。")
    elif "native" in methods:
        print("✓ 找到桌面钥匙环接口 libsecret，不需要 secret-tool。")
    else:
        print("· 未找到钥匙环接口。")
    if methods:
        service = pairing.desktop_keyring()
        if service is False:
            print("· 未发现可用的桌面钥匙环服务。")
            methods = []
        elif service is None:
            print("· 暂时无法确认桌面钥匙环服务，配对时再核验。")
        else:
            print("✓ 检测到桌面钥匙环服务，配对时会验证存取。")
    alternate = pairing.vault_ready()
    print("✓ 可用本机口令加密配对。" if alternate else "· 本机口令模式暂不可用，请在桌面终端检查图形输入和加密组件。")
    require(methods or alternate, "没有可用的凭据保存方式。请保留以上检查结果，不要输入密钥。")
    if not methods:
        print("  安装将采用本机加密模式，启动时需要输入自设口令。")
    if b.ready(8765):
        print("提示：旧服务仍在运行。首次点击灯塔前，请在原来的两个终端分别按 Ctrl+C。")
    return methods, alternate


def store(methods, alternate, force_vault=False):
    require(sys.stdin.isatty() and sys.stderr.isatty(), "请打开普通交互终端，不能重定向输入。")
    if force_vault:
        require(alternate,"请检查桌面弹窗和加密组件。")
    print("仅连接自己的 FlClash。两项隐藏输入只在本机使用。按 Ctrl+C 取消。")
    raw = input("FlClash 混合端口（默认 7890，回车沿用）> ").strip() or "7890"
    require(raw.isdecimal() and len(raw) <= 5, "端口格式不正确。")
    port = int(raw)
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        tid = getpass.getpass("1/2  Shiguang-Private 完整隧道 ID（隐藏）> ").strip()
        key = getpass.getpass("2/2  Shiguang-Tunnel 受限运行密钥（隐藏）> ").strip()
    require(b.valid(tid, key, port), "格式不正确。请核对端口、隧道 ID 和受限运行密钥。")
    data = json.dumps([tid,key,port]).encode()
    if methods and not force_vault:
        try:
            pairing.save(methods[0],data)
        except Exception:
            print("钥匙环未通过存取验证，若写入后回读失败，钥匙环里可能已经存在配对项。")
            require(alternate, "已停止。请解锁桌面钥匙环后重试。没有创建明文配置。")
            require(input("改用本机加密文件？输入 2 同意，其他输入退出 > ").strip()=="2","已取消。")
        else:
            print("✓ 已通过本机钥匙环回读检查。")
            return
    print("本机加密模式。启动时需要输入自设的灯塔口令，建议使用独立长口令。")
    with warnings.catch_warnings():
        warnings.simplefilter("error",getpass.GetPassWarning)
        password=getpass.getpass("设置灯塔口令（至少 12 个字符，隐藏）> ")
        require(len(password.strip())>=12, "灯塔口令太短，未保存。")
        require(getpass.getpass("再次输入灯塔口令（隐藏）> ")==password,"口令不一致，未保存。")
    pairing.save("vault",data,password)
    print("✓ 本机加密配置已通过解密验证，请记住灯塔口令。")


def payload():
    files = {}
    with zipfile.ZipFile(sys.argv[0]) as z:
        for name in z.namelist():
            if name in ("beacon.py","bridge.py","pairing.py") or name.startswith("extension/"):
                require(".." not in Path(name).parts and not name.endswith("/"), "压缩包目录无效。")
                files[b.ROOT/name] = z.read(name)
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


def stop():
    for _ in range(80):
        state = b.dispatch("stop")["state"]
        if state == "off":
            print("✓ 灯塔后台已停止。")
            return
        require(state == "stopping", "无法确认后台状态，请先检查目录权限。")
        time.sleep(.2)
    raise SystemExit("尚未确认后台停止。请稍后重试。")


def remove(files):
    stop()
    for path in files:
        path.unlink(missing_ok=True)
    for path in (b.ROOT/"extension",b.ROOT):
        try:
            path.rmdir()
        except OSError:
            pass
    print("已移除本版本的控制组件。请在 Chrome 扩展管理页移除拾光。")
    print("原有服务程序、记忆库和钥匙环均保留。如需清除专用配对项，请使用 --forget。")


def main():
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_CORE, (0,0))
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    for name in ("check","pair","remove","forget","stop","status"):
        mode.add_argument("--"+name,action="store_true")
    parser.add_argument("--vault", action="store_true",help="使用口令加密配对文件")
    args = parser.parse_args()
    require(os.getuid()!=0,"请不要使用 sudo。")
    if args.stop:
        stop()
        return
    if args.status:
        print("灯塔状态",b.dispatch("status")["state"])
        return
    if args.forget:
        require(input("清除当前灯塔配对项，输入 DELETE 确认 > ")=="DELETE","已取消。")
        stop()
        pairing.forget()
        print("当前配置已清除。曾更换保存方式时，请检查系统钥匙环是否仍有旧配对项。")
        return
    files = payload()
    check_paths(files)
    if args.remove:
        remove(files)
        return
    methods, alternate = preflight()
    if args.check:
        print("检查结束，未读取隧道凭据，未安装或启动服务。")
        return
    require(b.dispatch("status")["state"] in ("off","failed","config","proxy","missing","busy","auth","fixture"),
            "请先停止灯塔后台，再进行安装或配对。")
    if args.pair:
        require(all(path.is_file() for path in files), "请先完成安装。")
        store(methods, alternate, args.vault)
        print("配对已更新，下次启动时生效。")
        return
    print("将为当前用户安装拾光灯塔 0.4.2 并设置配对项。不会设为开机自动启动。")
    require(input("输入 1 并回车继续，其他输入退出 > ").strip()=="1","已取消。")
    store(methods, alternate, args.vault)
    install(files)


if __name__=="__main__":
    try:
        main()
    except (KeyboardInterrupt,EOFError,getpass.GetPassWarning):
        sys.exit("操作已取消。未打印配对信息。")
    except Exception as exc:
        sys.exit("操作未完成（"+type(exc).__name__+"）。请核对运行环境与权限。已保存的配对项可用 --forget 清除。")
