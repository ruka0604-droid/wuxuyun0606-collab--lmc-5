# 拾光 V0.3 · 2026-12-15 交接

基于 V0.2 `5e322ef`，分支 `shiguang/phase3-recovery`。此前 Operit 写入与 ChatGPT 只读回读两条虚构记录已跨端通过，首次搜索异常待查。本轮仅做模拟，无正式库操作、部署或客户端权限变更。

## 复测

使用 POSIX、Python 3.11+、支持 FTS5 和 serialize/deserialize 的 SQLite。新建虚拟环境后在仓库根目录运行。仅装基础依赖会跳过可选服务测试。

```sh
python -m pip install -e '.[shiguang,dev]'
PYTHONPATH=src python -m pytest tests/test_shiguang_backup.py -q
PYTHONPATH=src python -m pytest tests -q
```

本轮 Python 3.13.5、SQLite 3.46.1、cryptography 51.0.1，全套 214 项通过，含新增 4 项。测试使用临时目录和随机口令。

- 开启 WAL 并关闭自动检查点。两条虚构事实，其中一条经历 A→B→A。移除临时原机后仅留下一个加密包，在空 HOME 和新进程中用口令恢复。共享已装好的解释器、依赖及源码，尚未模拟重装系统。
- 逐列对比 memories 与 shiguang_requests，4 行版本中含 2 行历史。检查当前版本、重试去重、恢复后第一次本地检索、新凭据与旧凭据不相交。此检索没有经过跨端链路。
- 错口令、截断、尾部追加、头部改动均未创建目标。已有目录与备份拒绝覆盖。请求引用断裂时拒绝备份。另测命令入口全流程，交互口令在测试中替代输入。

## 仅供隔离演练

下例在空白测试工作目录运行，首行只创建空的测试服务目录，不启动服务。已有虚构样本库时跳过首行并替换源路径。备份和目标均须使用新路径。

```sh
python -m lmc5.shiguang_service init --home ./demo-source
python -m lmc5.shiguang_backup backup ./demo.sgbak ./demo-source
python -m lmc5.shiguang_backup verify ./demo.sgbak
python -m lmc5.shiguang_backup restore ./demo.sgbak ./demo-restored
```

终端隐式输入独立长口令，至少 12 字符。口令须另行保管，遗失无法恢复。新环境安装同版程序及依赖后，仅需加密包和口令执行最后一行，无需原机或旧客户端凭据。预期三次 OK 和相同的总行数、历史行数。新目录内生成全新凭据，客户端需另行重新配对。不要上传口令、数据库或凭据。

## 实现与边界

- 只读打开指定 SQLite，用在线备份 API 复制到内存。发现 WAL 头的序列化快照无法直接 deserialize，现仅对内存副本 VACUUM 后复验。检查 SQLite 结构、外键、关键表和重复当前版本。尚未逐条验证全文索引与正文一致性。
- SGBAK v1 依次存放 6 字节格式标识（SGBAK 后接 0x01）、16 字节随机盐、12 字节随机 nonce、密文及 16 字节认证标签。scrypt 参数 N=131072、r=8、p=1，UTF-8 口令派生 32 字节密钥。AES-256-GCM 认证整个头部和快照。整库内存处理，上限 64 MiB，需额外内存。仅备份数据库，不打包服务配置。仅恢复自有可信来源备份。
- 恢复前验证认证标签和数据库，再新建 0700 目录，以硬链接排他发布 0600 文件并逐字节回读数据库。目标文件系统需支持硬链接。恢复后数据库为明文。中途磁盘故障仍可能留下不完整目录，勿启动该目录，保留原包并改用新路径。
- 下一步用独立离线虚拟环境验证依赖重装，模拟磁盘写满和中断，完善整目录原子发布与失败提示。另用纯虚构样本追踪首次搜索的客户端、服务和索引结果。随后再进入 Termux 阶段。
