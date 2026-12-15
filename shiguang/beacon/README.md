# 拾光 · 铃兰灯塔 0.4.1

Debian 13 x86_64 桌面 Google Chrome 120+ 的个人试用版。沿用本机拾光 V0.2 和 tunnel-client 0.0.23。此版本用于两条虚构记录的只读联调，尚未开放私人记忆、备份管理、写入或手机同步。关机或退出桌面会话后请重新启动。关闭浏览器不会主动关闭用户服务。

## 第一次使用

1. 请保留原有文件和 ZIP，不要解压。先停止之前的隧道终端，再停止本机服务终端，各按一次 Ctrl+C。启动自己的 FlClash，确认混合端口，之前为 7890。
2. 在下载文件夹打开普通终端。先运行下面的检查命令。它检查用户级 systemd、原有程序和文件权限、钥匙环工具是否存在，不取出密钥，不启动程序。

```sh
/usr/bin/python3 -I Shiguang-Beacon-0.4.1.zip --check
```

3. 如果提示缺少 secret-tool，可通过 Debian 软件管理器安装 libsecret-tools。还需要可用的桌面 Secret Service 和已解锁的个人钥匙环。没有钥匙环时不会改存明文。请勿用 sudo 运行本安装包。检查通过后运行以下命令。

```sh
/usr/bin/python3 -I Shiguang-Beacon-0.4.1.zip
```

4. 输入 1 确认。核对代理端口后，在两个隐藏提示下依次粘贴原 Shiguang-Private 隧道 ID 和 Shiguang-Tunnel 的受限运行密钥。不要粘贴管理员密钥或数据库钥匙。请勿发给任何人。程序会更新本机钥匙环的专用配对项，随后做一次本地控制程序检查。
5. 打开 Chrome 的 `chrome://extensions`，开启开发者模式，选择「加载已解压的扩展程序」。目录选取窗口按 Ctrl+L，粘贴安装器最后显示的目录（家目录下的「拾光灯塔/extension」）。该目录由安装程序生成，无需手动解压。核对扩展 ID 为 `enlacpmacdlgifieaoeegomhpcocnlhb`。将灯塔固定在工具栏。
6. 点一次图标即可启动。若钥匙环已锁定，按系统提示解锁。连接过程中保持网络和 FlClash 开启。看到「灯塔已点亮」后，回到 ChatGPT 发起一次真实读取，观察面板的「本次最近命中」是否更新。请核对 ChatGPT 收到的结果。使用「停止拾光」结束本次服务。

控制连接正常只代表客户端报告在线。命中时间表示只读工具在本机找到了记录，不能证明 ChatGPT 已收到回包。面板关闭时图标可能延迟约一分钟更新。手动停止之后再点工具栏图标会重新启动。不会在开机或打开浏览器时自动启动。遇到 429 先等待，不反复点启动。端口占用时只提示，不会终止其他程序。

## 配对与移除

更换运行密钥或端口时，先停止灯塔，再使用 `--pair`。卸载时，先在面板停止，再从 Chrome 移除扩展，然后使用 `--remove`。卸载只移除本版本文件，保留原程序、数据库和配对项。需要忘记专用配对项时，另运行 `--forget` 并按提示确认。请在钥匙环中复核清除结果。清除本机副本不会在服务端吊销密钥。

```sh
/usr/bin/python3 -I Shiguang-Beacon-0.4.1.zip --pair
/usr/bin/python3 -I Shiguang-Beacon-0.4.1.zip --remove
/usr/bin/python3 -I Shiguang-Beacon-0.4.1.zip --forget
```

请按需要单独执行。遇到问题可保留已脱敏的状态提示。首次试用失败时，先停止灯塔或运行 `systemctl --user stop shiguang-beacon.service`，仍可按原方法使用两个终端。勿同时启动两套程序。

## 实现和限制

- 使用标准 Google Chrome 用户路径 `~/.config/google-chrome/NativeMessagingHosts` 与 `~/.config/systemd/user/shiguang-beacon.service`。自定义配置路径、沙箱封装版浏览器或组织策略可能影响加载。首次注册使用 Native Messaging 和 alarms 权限，未申请网页读取权限。仅允许指定扩展来源和 start、status、stop 三个操作。Chrome 端不接收钥匙、隧道 ID 或记录正文。
- 用户级 systemd 进程在启动时从 Secret Service 取出配对信息。仅在执行期间传给隧道客户端的环境，桥接进程进入 SDK 前清除相关变量。不要将运行中的系统环境或日志交给他人。同一用户的其他程序仍可能接触进程环境。本版不改变原 V0.2 本地凭据与 SQLite 的明文存储方式。
- 配套服务继续监听 127.0.0.1:8765。新版只读桥直接用 mode=ro 打开原 SQLite 并设置 query_only，按键、ID、来源、当前版本检查限定两条记录。任一项不符即拒绝，搜索仅在两条结果内做字面筛选。严禁在正式库或含有私人数据的环境中试用。不改变本机 V0.2 的原有权限。
- 重连沿用客户端机制，进程异常退出由用户服务限次重启。认证失败、原进程占用及环境错误保留提示约 30 秒。没有系统级常驻安装。
- 已通过隔离的 12 项单元测试、面板和后台脚本模拟、安装配对与卸载模拟、systemd 单元静态检查。真实 V0.2 服务和 stdio MCP 桥使用临时库与模拟隧道联调，核对只读工具、第三条记录不可见和停止释放端口。Chrome 实际加载、用户 systemd 会话、真实钥匙环、网络断开重连和真实隧道跨端读回均待验收。旧版 R3 的跨端联调已在电脑开机后完成 8 次成功读取，不能替代本版验收。

## 开发复测

从本目录运行。集成演练需要已安装拾光依赖的 Python、空闲的本机 8765 端口、独立的测试会话。演练只使用生成的模拟数据。安装器演练需要 pexpect。图标已随包提供，重建图标才需要 sharp。

```sh
python3 -m unittest discover -s tests
node tests/ui.cjs
python3 tests/installer.py
systemd-analyze --user verify "$PWD/shiguang-beacon.service"
PYTHONPATH="$PWD:$PWD/../../src" python3 tests/drill.py
python3 pack.py
```
