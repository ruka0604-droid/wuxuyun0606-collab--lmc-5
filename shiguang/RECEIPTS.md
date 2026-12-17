# 拾光 V0.5.7　独立回执与故障恢复

**交付沈知衡审查，待云岫独立复验。完整双端模拟联调继续暂缓。**

本次开发在 `shiguang/v0.5.7-receipts` 完成，基线为 `shiguang/v0.5.6-control-scope` 的 `734b4579b909ec0d8e76c572386d30060aaf831d`，实现和测试提交为 `e17fa102c62c6c3d25431e004ce0d5f7ccaf4e48`。本文是独立的交接补充。旧版说明、语义模块及原独立脚本保持原样。仅适用于单宿主 POSIX 隔离演练，使用虚构输入、临时私有目录、随机密钥和内存接收端。

## 一、先看结果

V0.5.6 在候选仍存活时可凭原票尝试对账，原端有回执时可以恢复。候选被清除后对账入口也会消失，错库预置相同编号也可能误报成功。本次增加独立加密凭证和原端版本证明。即使候选已清理，仍可在凭证期限内核对，前提是宿主保有票号和可验证的原接收端。缺少证据时不能补写。

| 同一断言，按开发自测计 | 基线 | 本次 |
|---|---:|---:|
| 上轮 test_review.py 重点 9 项 | 1 过，8 败 | 9 过 |
| 上轮 test_review.py 完整 45 项，含上述 9 项 | 12 过，33 败 | 20 过，25 败 |
| 原 V0.5.1 至 V0.5.5 独立历史 62 项 | 62 过 | 62 过 |
| 原 V0.5.6 新增 13 项 | 6 过，7 败 | 6 过，7 败 |
| 仓库原七模块，限内存接收端 | 362 过 | 362 过 |
| 本次新增 test_shiguang_receipts.py | 基线没有新接口 | 46 过 |

按原脚本顺序比较，45 项中的第 24 至 31 项由失败变通过，其他位置未变化。两组旧脚本仍有红项。原 45 项剩余失败分布为 19 项语言或候选范围、4 项控制事件登记与重试、1 项整套旧快照、1 项入口解析竞态。原 13 项中的 7 项语言问题原样保留。不要把各组相加成一个验收通过率。

仓库七模块另有一项会创建磁盘接收端的负控，未执行。其余涉及磁盘库、服务、备份的四个模块未跑。没有复跑上轮全库 402 项，也未改动任何旧测试。原独立包不进仓库。

### 重点故障对照

| 故障或操作 | V0.5.6 实测 | V0.5.7 实测 |
|---|---|---|
| 接收端先提交，队列封装失败，直接重开 | 可核对 | 保持可核对 |
| 随后到期、时钟回拨、停收、只恢复旧队列、恢复再中断，分别测试 | 五项原票均失去核对能力 | 五项均可返回 uncertain，原端 reconciled，仍为一行 |
| 错库同编号异载荷 | 错库 reconciled，原端 invalid | 错库 uncertain，原端 reconciled |
| 策略已保存，校验标记发布前失败 | 重试 invalid | 原端 reconciled，仍为一行 |
| 另一个主题已批准 | 无关候选被清除 | 保留未过期候选，换票、清批准，需人工重批 |

这 9 项是上一轮的加强断言。全部继续经旧接口执行。新增 46 项另测只读入口、同号同载荷及整库复制、库代际与版本异常、候选与回执不同期限、接收端事务回滚、并发、凭证损坏与容量等。开发复测不构成独立验收。

## 二、接口和调用边界

新增 `ReviewQueue.check_receipt(ticket, receiver, *, for_withdrawal=False) -> Choice`。可信宿主保管原票，禁止从自然语言提取票号执行。不要把票号、记忆正文、密钥或接收端凭据写入日志。传入最初使用的同一内存接收端。原票即使失效，仍可作为查询索引。示例假设 q、ticket 和 receiver 由隔离演练宿主提供。

```python
status = q.check_receipt(ticket, receiver)
if status.action == "delivered":
    assert status.version is not None
    withdrawal = q.check_receipt(ticket, receiver, for_withdrawal=True)
    assert withdrawal.action == "deletion_required"
    assert withdrawal.version == status.version
```

| action | 含义与宿主动作 |
|---|---|
| not_sent | 有确定的未写入证据，例如队列处理时审批已过期，或接收端明确拒绝且无既存同号映射。仅针对这一请求。 |
| withdrawn | 未发送就已由显式按票取消或主题停收清除。 |
| uncertain | 尚无可核实结果。包括没有查询凭证、接收端不可用、错端、代际不符、证据冲突、结果未返回、凭证过期。保留现场，不补写。 |
| delivered | 原端已核实，version 是该请求对应的历史版本。相同内容未追加新版本时也可能成立。 |
| deletion_required | 传入 for_withdrawal=True 且已核实送达，必须另走删除流程。此接口不删除数据。 |
| isolated | 本地凭证、时间或锁等不可用或完整性校验失败。停止投递，保留文件核查。 |

只读入口用只读文件描述符和共享锁，读取独立凭证。它不进入队列编辑事务，不写接收端，不修改批准，不标记已处理，不延长期限。若从未登记发送，单纯查询不会检查或消费当前批准，可能返回 uncertain。审批过期由后续队列操作处理。查不到不等于从未发送。

**旧接口兼容**　deliver_demo 仍可消费有效的明确批准，不能用于一般状态轮询。存在中断登记时，它只读核验接收端，并在本地完成收尾，成功一次返回 reconciled，再次投递 invalid。正常送达仍返回 sent，重复 invalid。check_receipt 在有效期内可反复查询。cancel 对未完成登记返回 uncertain，即使候选已消失。正常已完成票取消仍为 invalid，不能据此断言未送达。withdraw 继续停收和清理候选，保留待查凭证。文本 retract、veto 不能充当接收端删除证明。

## 三、实现与恢复不变量

- `src/lmc5/shiguang_receipts.py` 新增凭证、接收端身份和证明。索引为稳定请求编号的 SHA-256。编号仍由原票按 queue-lab 前缀派生。凭证保存状态、期限、目标身份和代际、规范化载荷摘要，完成后保存版本。确定未写入的记录仅需状态和期限。不存原票、原文、审批权限或密钥。
- `shiguang_queue.py` 在原独占锁内先登记 pending，两个凭证文件均持久化后重新检查期限和时钟，再允许调用一次 write_fact。若登记抛错，绝不调用接收端。接收端返回后先核实证明，再提交队列、策略并发布校验标记，最后持久化终态。前面任一步中断，仍有待核对凭证，或明确隔离。恢复时有登记的票不能再次发送。
- `shiguang.py` 保持 write_fact 签名及原摘要格式。仅内存演练端在 init 创建 demo_generation 和 demo_proofs。原进程持有随机身份、代际及证明密钥。每次新请求在事务内更新修订号，提交后在接收端对象固定最新修订。队列请求的版本证明和事实、请求映射同一事务写入。HMAC 绑定目标、编号、摘要、版本及事实行的稳定字段。允许合法历史版本，拒绝同号异载荷、错库同号同内容、版本改指及行内容变动。仅复制内存库不能复制宿主身份。未改磁盘库架构。
- `shiguang_guard.py` 为查询增加共享只读锁。查询不发布校验标记。原独占锁继续串行化取消和发送。
- `shiguang_policy.py` 提取通用加密文件读写，沿用私有权限、随机 nonce、文件同步、原子替换和父目录同步。策略与凭证使用各自的附加认证数据。
- `tests/test_shiguang_receipts.py` 新增 46 项。检查查询前后五个本地文件的摘要、三表行数和 SQLite total_changes，阻断可能的 write_fact 和队列编辑调用。测试还覆盖错端零 SQL、同一请求历史版本、证明写入失败整笔回滚、发送前时钟变化、两次恢复中断及 12 轮显式撤回与投递竞态。

**存储与期限**　队列格式提升至 v5。宿主在私有父目录保存队列外的 .review-guard、.review-policy、.review-receipts 和 .review-revision 文件，名称带队列目录前缀。凭证快照和独立随机修订见证使用 AES-GCM、不同的认证域和每次新生成的 12 字节 nonce。文件权限 0600。凭证快照和见证之间没有多文件原子提交。只回退其中一个文件或两次发布之间中断会使两者不匹配，须隔离，不得删文件重建以继续发送。

原型暂定凭证自登记起 7 天，最多 4096 条，单文件密文上限 2 MiB。候选默认 900 秒，原显式隔夜规则不变。查询不过期续命。超期凭证在读取时不可见，下一次成功的队列编辑清理文件，不提供后台擦除或物理擦除保证。容量满时拒绝新发送，不淘汰未过期证据。显式取消仍可进行，容量不足时可能不保存新的未发送证明，后续查询只能返回未知。保留策略为演练默认值，正式使用前须单独评审。

**故障约束**　队列 SQLite 已提交但策略文件落后时，原队列继续隔离。若独立凭证、锁和原接收端完好，check_receipt 仍可核对，查询成功也不解除隔离。凭证待核对期间丢失原接收端或证明密钥，只能保留未知。恢复中断后，能辨认发送尝试时保留其他主题未过期候选并换票去批准。与发送无关的中断仍保留旧版保守处理。队列回退或时钟倒退仍清空不可信候选。

**可信状态与剩余风险**　这里的原端身份只在同一进程和同一内存连接生命周期有效。重开队列不等于重启接收端。时限依赖可信宿主时钟。凭证快照和见证同时回退无法只靠本地验证新鲜度，整套旧文件恢复也仍可能丢失停收状态。未来需要外部可信代际、原端独立身份与密钥托管、稳定请求索引、恢复隔离流程和删除确认接口。未实现新消息入口冻结、语义解析、跨端同步、整套备份、真实断电验证、生产密钥、正式写入和接收端删除。

**升级与回退**　v1 至 v4 不自动读取或迁移。保留原队列及其宿主文件，在全新私有目录使用新的随机 32 字节密钥和 16 字节绑定运行 v5。禁止导入旧票或沿用批准。若回退代码，应暂停发送并将 v5 整套状态独立保管，保留原端做只读对账。旧代码只在新的隔离演练目录使用，不以恢复旧数据库重新激活任何授权。

## 四、给独立复验方的操作步骤

环境为 Linux、Python 3.12.14、SQLite 3.53.1（FTS5）、pytest 9.2.0、cryptography 50.0.0。使用两个独立工作树，分别固定基线和本分支。上轮复验包解压后把 PACK 指向包含 test_review.py 的目录。原脚本 SHA-256 为 `bcffd1ae5b3948b0e98701a39f00435fabd94a0d8113db6f48cccf03c98dfa5f`。在包内运行 `sha256sum --quiet -c MANIFEST.sha256`。勿用上轮 run.sh 直接验收新分支，该入口会校验旧提交。

在各工作树根目录分别运行。下列 Bash 函数仅输出计数和进度，保留 pytest 退出码。不要开启详细输出、打印局部变量或收集原始失败正文。测试组相互独立，红项也应逐组记录。

```bash
export PYTHONPATH="$PWD/src" PYTHONDONTWRITEBYTECODE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1
export PACK=/path/to/Shiguang-Review
git rev-parse HEAD
receipt_checks() {
    python -m pytest -p no:cacheprovider --disable-warnings --tb=no -q --no-header "$@" 2>&1 |
        awk '/^[.FsExX ]+\[ *[0-9]+%\]$|^[0-9]+ .* in [0-9.]+s/ {print}'
    return "${PIPESTATUS[0]}"
}
receipt_checks "$PACK/test_review.py" -k 'ledger_survives or wrong_payload_receipt or after_policy_before_publish or unrelated_approved_candidate'
receipt_checks "$PACK/test_review.py"
receipt_checks "$PACK"/original/test_v05[1-5]*.py
receipt_checks "$PACK/original/test_v056_independent.py"
receipt_checks tests/test_shiguang_{control_scope,ordering,policy,queue,reapproval,selection,withdrawal}.py --deselect tests/test_shiguang_queue.py::test_no_disk_receiver
# 仅 V0.5.7
receipt_checks tests/test_shiguang_receipts.py
```

### 两版脱敏日志

以下是实际运行的分组摘要。1 表示存在失败断言。保留失败组，不计为通过。重点与完整 45 项有重叠。

```text
734b4579
focus     .FFFFFFFF    8 failed, 1 passed, 36 deselected in 0.63s     exit 1
review    33 failed, 12 passed in 4.28s                               exit 1
history   62 passed in 6.20s                                          exit 0
lang      .FFFF..FFF...    7 failed, 6 passed in 0.79s                exit 1
repo      362 passed, 1 deselected in 22.22s                          exit 0

e17fa102
focus     .........    9 passed, 36 deselected in 0.61s               exit 0
review    25 failed, 20 passed in 5.43s                               exit 1
history   62 passed in 5.99s                                          exit 0
lang      .FFFF..FFF...    7 failed, 6 passed in 0.82s                exit 1
repo      362 passed, 1 deselected in 22.90s                          exit 0
receipts  46 passed in 3.05s                                          exit 0
```

请额外盲测故障点组合、只读查询与取消竞争、跨宿主错库、过期边界及凭证容量。核对最终行数、旧票是否失效和重复查询前后状态。错误接收端不得得到请求内容。任何无法证明的成功、未送达或撤回都应阻断放行。请单独记录已复现、静态发现和未验证项。
