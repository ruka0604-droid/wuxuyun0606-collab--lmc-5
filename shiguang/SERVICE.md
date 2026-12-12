# 拾光 V0.2 本机记忆服务

本版用 Streamable HTTP 提供四个 MCP 工具。两个客户端可在同一台机器上共享一份 SQLite 记忆。服务只监听 `127.0.0.1`。测试中的 `operit` 和 `chatgpt` 是两组凭据的名称，两端均由 Python MCP 客户端模拟。真实应用的接入、远程授权、聊天记录导入与自动同步尚未启用。

## 本地复测

已在 Linux、Python 3.12.16、SQLite 3.53.1 和 MCP Python SDK 1.29.0 上测试。服务需要 Python 3.10 以上、SQLite FTS5 和 POSIX 文件权限。以下命令从这个分支的仓库根目录运行。基础版 LMC-5 保留原来的安装方式。

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[shiguang,dev]' psycopg2-binary
python -m pytest tests/test_shiguang_service.py -q
python -m pytest tests -q
```

测试使用临时目录、新生成的凭据、随机本机端口和虚构数据。测试结束会关闭服务。psycopg2-binary 仅用于原项目的可选测试，拾光本机运行不需要 PostgreSQL。若服务测试显示跳过，请检查 Python 版本和 shiguang 可选依赖。

## 启动一份独立数据库

在已安装依赖的环境里，首次使用执行初始化。再次初始化会拒绝覆盖已有文件。

```sh
python -m lmc5.shiguang_service init
python -m lmc5.shiguang_service serve
```

保持终端开启。按 Ctrl+C 停止，重启只执行 serve。默认端点为 `http://127.0.0.1:8765/mcp`，可用 `serve --port 8877` 修改端口。手机上的 127.0.0.1 指向手机自身，无法直接连接电脑上的这个地址。

- 默认目录为 `~/.local/share/shiguang`。使用 `--home` 时，init 和 serve 要指定同一目录。每位所有者使用独立目录和独立服务端口。
- 目录权限为 700。凭据文件 `shiguang-clients.json` 与数据库 `memory.sqlite` 权限为 600。请使用私有目录，保留在代码仓库外。
- 在支持 Streamable HTTP 的本机客户端里设置端点和请求头 `Authorization: Bearer <该客户端的密钥>`。只给对应客户端一把密钥。服务按密钥标记来源，两把密钥都有完整读写权限。密钥名称无法证明调用者是真实应用。
- 凭据和 SQLite 文件在磁盘上以明文保存。仅用虚构数据测试。不要公开端口、把密钥放在 URL 中、上传数据库或发送凭据截图。检测常见密钥格式只能减少误写。
- 本版没有云端部署、OAuth 登录、磁盘加密和自动备份。后续接入远程客户端前需单独解决这些问题。

## 工具约定

| 工具 | 输入 | 用途 |
| --- | --- | --- |
| memory_get | fact_key | 获取当前记录。不存在时 record 为 null |
| memory_write | fact_key、title、content、request_id、base_id | 新建或更新，返回 saved_id、created 与当前记录 current |
| memory_search | query、limit | 检索有效记忆，默认 5 条。会更新上游命中次数，不保存查询追踪 |
| memory_history | fact_key、limit、before_id | 由新到旧返回历次版本，默认 10 条。下一页传回 next_before_id，值为 null 表示结束 |

事实键最多 120 个字符，用小写英文字母或数字开头，可包含点、短横线和下划线。请求编号使用 8 至 100 位英文字母、数字、短横线或下划线，建议使用 UUID。标题最长 120 字，正文 4096 字，查询词 200 字，每页最多 20 条。历史包含已被替换的旧值，不能把整页都当作当前偏好。

### 两个客户端如何修改同一条记忆

1. 甲调用 memory_get 查询 `demo.tea`。首次返回空值时，调用 memory_write，参数示例如下。

```json
{
  "fact_key": "demo.tea",
  "title": "虚构茶单",
  "content": "红茶",
  "request_id": "demo-request-001",
  "base_id": null
}
```

2. 乙从 memory_get 读取当前 id。要改成绿茶，保持事实键，填入刚读到的 id 作为 base_id，生成新的请求编号。
3. 甲使用旧版本写入会收到 `conflict_read_current_and_review`。重新读取，核对新决定后再提交。禁止自动覆盖。
4. 若甲因网络重试而原样重发首次请求，服务返回原始 saved_id 与最新 current。相同编号但不同参数会被拒绝。两端的请求编号分开管理。
5. 明确决定改回红茶时，使用最新 base_id 和新编号。通过 memory_history 可看到红茶、绿茶、红茶三次决定及来源。相同内容的连续提交不会产生新版本。

## 验收记录

[集成测试](../tests/test_shiguang_service.py)覆盖 7 项，包含文件权限与重复初始化、拒绝相同凭据、HTTP 授权与来源检查、双客户端交换及进程重启、参数校验、并发写入和跨目录隔离。两端冲突用两次并发调用复测。完整 tests 目录共 210 项通过，包含这 7 项。

[服务实现](../src/lmc5/shiguang_service.py) · [第一阶段数据层验证](README.md)
