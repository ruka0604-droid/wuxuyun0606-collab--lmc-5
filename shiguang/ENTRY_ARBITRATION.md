# 拾光 V0.5.7 消息入口冻结与投递授权仲裁

**交付沈知衡审查、云岫独立复验。仅限单可信宿主、单用户域的 POSIX 隔离原型。暂缓整合和完整双端联调。**

分支 `shiguang/entry-freeze` 基于 `shiguang/v0.5.7-receipts` 的 `9bb9c67455f393b42e64975a1f8cef7c6a2e2efa`。首轮实现和 35 项新测试固定在 `a106f0cf2624aba6eee81dd17ba2eb43bdaee40a`。复查后补充了部分信封保护和第 36 项测试，最终代码固定在 `9bf2ba38503310ddfa6f9f97e01db1b1713de751`。未引入语义分支，未更改 `shiguang_selection.py`、`assess` 或原有测试。语义分支 eaa3d0a 的验收数字不适用于此基线。

## 1. 结论与设计边界

旧版在取得队列锁之前执行 `assess`。两条原始并发断言在指定基线上均失败，旧票可以在解析未完成时写入。新实现先持久受理，再锁外解析。另一个句柄在解析阻塞期间即可得到 invalid，内存端为零行。反向顺序中，领取方可以完成已赢得的调用，后来的受理不能把送达说成撤回。

**核心取舍有三项。**

1. 可靠性优先。单宿主独占锁覆盖领取、内存端调用和本地收尾。解析期间其他主题可以进展。接收端调用若卡死，其他操作也会等待，不能把这个临界区直接搬到网络传输。
2. 入口不保存待解析正文。宿主必须保有原始信封，重试时原样提供。宿主丢失正文、解析超时、身份冲突均不自动解冻。旧接口的 skip 会同时表示转述和未识别意图，现有候选在此情况下保持冻结。代价是明确无关的消息也可能要人工核对，旧无干预投递测试存在回归。
3. 需要独立可信宿主状态。预先发放放行凭证，开始受理时先消耗它。后续存储写满、异常或进程退出不依赖异常处理器再补写停发标记。代价是部分故障会隔离整个用户域。没有自动修复或自动补投。

## 2. 持久顺序和故障边界

每个用户域有独立密钥、绑定、守卫、队列、策略、回执及宿主目录。所有写入者都必须运行本版代码并使用同一个守卫和同一宿主目录。旧程序不认识冻结状态，禁止混跑。演练从全新私有临时目录开始。

| 顺序点 | 宿主执行 | 中断时的约束 |
|---|---|---|
| 撤下放行凭证 | 持有原跨进程 flock，读取已存在的 32 字节 permit，先截短为零并 fsync，再打开队列 | 空、缺失、权限不符或与加密账本不匹配均禁止领取。未完成受理不可返回成功 |
| 受理提交 | 验证策略和宿主代际，登记事件并冻结。提交 SQLite、策略和加密宿主账本，更新随机 permit 并同步，发布守卫后才返回 | 账本和 permit 均持久后即使 ACK 丢失也可查询。中间不一致则隔离 |
| 解析和复核 | 在锁外执行原解析。重新持锁检查事件修订、进程身份、恢复代际、策略版本、冻结集合、候选和顺序状态 | 迟到结果不能移除新冻结。已有顺序批次竞争且无在用批准时允许重新取得视图并重新解析，最多四轮。没有自动发送 |
| 领取 | 同一把独占锁下检查当前授权、相关冻结、可信时钟下界和容量。原回执账本 pending 和修订见证同步成功才算领取 | 一经领取就不能再走新写入。即使随后死在调用之前，缺少可核验原端结果也只允许对账 |
| 出站和实际调用 | 越过本地发送检查点，持久标记 calling。仅内存模拟接收端在进入 write_fact 后、事实事务前回调更新为 called 并复查时间 | calling 无法证明函数已经进入。called 无法证明事实已提交。回调失败不能继续写入 |
| 结果 | 核对原端身份、代际、请求、载荷、版本和证明，之后完成本地队列及回执收尾 | 接收端已提交但 ACK 丢失时只核对同一请求，错端或无证明均未知 |

**保证的起点。** 原型依赖守卫可用、可信宿主能最先持久撤下 permit。消息仅到达前端、尚在等锁、或进程在任何可见状态改变前死亡，都没有成功受理的证据。若宿主连第一次截短也无法执行，其他进程无法仅凭未改变的旧文件判断曾有输入。宿主须在此边界之前保有可靠的上游输入序列，无法证明其连续性时应由外部授权服务撤销投递资格。默认同盘兄弟目录只能模拟独立状态，不能承诺双介质同时失效仍可用。实测覆盖独立凭证已撤下、队列尚未打开就直接退出的窗口。

**恢复。** `host_directory` 应指向队列恢复集之外、由可信宿主独占的新目录。默认使用队列外的 .entry-host 兄弟目录。放行同时依赖当前 permit、AES-GCM 认证账本、策略摘要和 epoch。还原单独旧队列沿用最新宿主策略，废弃旧批准。还原队列、策略、守卫、回执和入口账本但保留最新独立 permit 会隔离。若连 permit、宿主和时间源都可一起回滚，本地文件无法自证新鲜。缺可信锚时禁止从旧快照启动投递。实际部署需要不可回滚代际和可信时间下界。时钟低于已提交下界时阻断新审批和领取。只读回执可查不代表恢复了审批或发送。

**人工处理。** 登记失败应显示未确认或隔离，暂停该域。不要重建 permit、复制旧见证、改文件权限绕过校验或反复发起投递。保留现场和原内存端，在可信上游逐项核实缺口和已领取的请求。本原型未实现原地修复失配的宿主状态。只能在独立核对完成后另建空白演练域，禁止迁移旧批准。回退到 9bb9c67 同样只在全新域运行。

## 3. 接口契约

`ReviewQueue.create(directory, key=..., binding=..., clock=..., host_directory=...)` 创建新域。密钥为随机 32 字节，绑定为随机 16 字节。重开用 `ReviewQueue` 和相同参数。目录属当前用户且私有，文件权限 0600。入口只信任宿主认证的用户信封，禁止从消息文本提取身份、主题、顺序和授权。

| 接口 | 调用约定和结果 |
|---|---|
| `accept_entry(**envelope)` | 信封含 source、role、turn_id、slot、text，可选 base_id、sequence。只有返回 accepted 才可确认受理。返回的 Admission 不授予发送权。未知主题显式使用 slot=None，冻结整个用户域 |
| `entry_status(source=..., turn_id=...)` | 只读查询受理 ACK。pending、waiting、resolved、conflict、unknown、isolated。unknown 不表明此前没有发生调用 |
| `observe(**envelope)` | 保留原调用形态。内部先受理再解析，已受理时复用同一事件。若先单独受理，应按相同原始信封调用。skip 不足以确认无关，须检查 entry_status 和 Item.frozen |
| `confirm_unrelated(token)` | 仅可信宿主显式确认无关，释放这一项。若另一冻结、候选、顺序或代际发生变化，旧令牌返回 stale。重取原信封并重新核对。不会恢复已被轮换的旧票 |
| `hold_entry(token)` | 显式暂缓已绑定的主题。保留未发候选、原期限，换票清批准。若已有不确定项，须核对回执。未知范围和待补顺序不能据此解冻 |
| `items() / decide(...)` | ready 表示曾有批准，frozen 表示当前受阻。冻结时不能新增批准。items 会做队列维护，隔离时返回空并通过 last_recovery 报告原因。不可把空列表当作撤回证明 |
| `deliver_demo(ticket, receiver)` | 仅限可信宿主发起的一次显式内存投递。冻结或不可领取返回 invalid。已有 pending 只能核对，成功返回 reconciled，不新增事实。容量错误和存储异常沿用原回执约定 |
| `delivery_state(ticket, receiver)` | 独立只读。phase 为 unclaimed、claimed、calling、called、closed 或 unknown。receipt 为 uncertain、delivered、withdrawn、not_sent 或 isolated。只在已核实送达时提供 version。诊断状态不授予权限 |
| `check_receipt(..., for_withdrawal=True)` | 沿用原回执协议。已送达须走独立删除流程。没有凭证、调用不确定、回执过期或错端均禁止补写 |

示例中的两个决定互斥，必须由可信宿主取得显式选择。仅由宿主保管令牌，日志不记录信封、令牌、票据或密钥。

```python
ack = q.accept_entry(**envelope)
if ack.action == "accepted":
    result = q.observe(**envelope)
    state = q.entry_status(source=envelope["source"], turn_id=envelope["turn_id"])
    if state.action == "pending" and result.action == "skip":
        if user_decision == "unrelated":
            decision = q.confirm_unrelated(ack)
        elif user_decision == "hold":
            decision = q.hold_entry(ack)
        # 无决定时保持冻结。stale 时重新核对，禁止沿用这次决定。
```

**身份和保留。** 事件以域内 source 和 turn_id 的带密钥摘要索引，正文、角色和 base_id 另作带密钥摘要。未定范围和序号只能由可信宿主补全，已绑定不得改号、换主题或借用同批其他位置。旧 waiting 接管的批次仍使用原 bind_order 和完整身份核对。复用已消费的候选编号提交不同正文时，不能产生新候选。原同主题纠错兼容路径将冲突另行冻结，只允许限制原投递，不能取得原事件序号。多项冻结必须逐项解决。

不新增原文收件箱。入口只保存加密元数据和去重摘要，解析原文在调用期间由宿主提供，候选正文仍遵循既有 900 秒和显式隔夜期限。最多 256 项未决、8192 项未决与已完成记录合计，另有单文件 2 MiB 上限，先触及者生效。去重元数据保留至隔离域销毁，不按时间自动清空。失联的未决输入不会因超时消失。调用标记沿用七日回执期限，在后续编辑时清理。未实现物理擦除。

## 4. 实现清单

- `src/lmc5/shiguang_entry.py` 负责宿主凭证、事件冻结、修订和相关状态校验。
- `src/lmc5/shiguang_queue.py` 负责登记、锁外解析、显式人工决定、投递仲裁与状态查询。
- `src/lmc5/shiguang_receipts.py` 和 `src/lmc5/shiguang.py` 增加仅在演练内存端生效的调用入口见证，使用 ContextVar 绑定当前请求。未改正式存储结构。
- `tests/test_shiguang_entry.py` 提供 36 项隔离测试，使用同步事件、故障注入和子进程退出。没有真实用户数据、固定密钥、磁盘接收端或联网服务。

## 5. 测试证据与未通过项

环境为 Linux，Python 3.12.14，SQLite 3.53.1，cryptography 50.0.0，pytest 9.2.0。附件 `Shiguang-V0.5.7-Intent-Independent-Recheck.zip` SHA-256 为 `21175c3d236ad7f1af9b0f2b238fc935aab62c605914983f20787b43465cb2f7`，包内清单已核对。两条原并发断言所在脚本的摘要为

```text
bcffd1ae5b3948b0e98701a39f00435fabd94a0d8113db6f48cccf03c98dfa5f  tests/handoff/test_review.py
07350036ed5b721a08f483975ac526148fdd03dd35443f1c770d0966cabb105c  tests/test_semantic_f5d66e8_independent.py
```

| 组别 | 9bb9c67 | 9bf2ba3 |
|---|---:|---:|
| 两条原始入口竞态 | 0 过，2 败 | 2 过 |
| 本轮新增矩阵 | 没有此组 | 36 过 |
| 仓库回执协议 | 46 过 | 46 过 |
| 仓库候选恢复 | 17 过 | 17 过 |
| 原回执交叉对照 | 4 过 | 4 过 |
| 云岫独立回执 | 6 过 | 6 过 |
| 两个确定顺序，单跑回执基线代码 | 2 过 | 2 过 |
| 原回执重点，包含在 45 项内 | 9 过 | 9 过 |
| 上轮完整 45 项 | 20 过，25 败 | 40 过，5 败 |
| 历史独立 62 项 | 62 过 | 54 过，8 败 |
| 仓库七模块，1 项未选 | 362 过 | 323 过，39 败 |
| V0.5.6 原 13 项 | 6 过，7 败 | 5 过，8 败 |
| 原语义 20 项，入口另计 | 10 过，10 败 | 3 过，17 败 |
| 云岫新语义 17 项 | 7 过，10 败 | 3 过，14 败 |

各组有重叠。两版旧脚本都存在失败，整组退出码为 1。七模块均仅排除会创建磁盘接收端的 test_no_disk_receiver。未开展语义分支整合、整仓服务或正式接收端测试。

### 对失败的判断

- **两个原始入口断言** 从 0/2 变为 2/2。新矩阵覆盖受理提交后、实际解析前的阻断和领取先行的反向对照。另在首轮代码上把原始两例、两个顺序点和三个补序竞争对照连续复跑五轮，每轮 7/7。不能据此推断无限并发或真实掉电安全。
- **原回执协议和候选恢复** 分别 46/46、17/17。云岫上轮独立回执 6 项及原交叉 4 项均保留。领取后直接退出的对照只得到 claimed 和 uncertain，接收端已提交后丢失应答的对照可核实同一版本，无自动补写。
- **首次实现发现另一条实写路径。** 原 test_stop 中的 same-prefix 会提取部分信封并命中旧候选，首轮得到 duplicate、sent、1 行。第二次提交增加结构性约束，有效批准存在且摘录没有覆盖完整信封时继续冻结。末轮同例为 pause、invalid、0 行，原 12 条 test_stop 均无写入。即使省略部分只有标点也可能增加人工核对，本轮不推断省略内容的语义。
- **本轮语义复验的三条高风险输入** 在本分支得到 skip、invalid、0 行，候选仍在。它们仍没有按原断言进入换票暂缓状态。测试仍计失败。另有将暂缓或外部对象解释为 veto 并清空候选的情况，冻结不能纠正错误删除。原 45 项中的无候选前缀、双候选和明确无关对照仍有失败。
- **兼容性代价** 见下方失败统计。旧接口把许多明确无关和未识别消息都标为 skip。原型选择不读取中文 reason 文案来决定授权，也不新增语言规则。现有候选遇到这种结果时需要手动确认，明确转述会增加操作。另有旧测试要求在时钟尚未追上可信下界时立即接受新批准，本轮保留停发约束。上述红项均未修改或标记为预期通过。

| 未通过的仓库或历史测试 | 项数 |
|---|---:|
| repo `test_preserve_exact_ticket` | 14 |
| repo `test_quote_only_or_negated_keeps_decision` | 5 |
| repo `test_replaced_snapshot` | 2 |
| repo `test_real_process_boundary` | 1 |
| repo `test_unrelated_report_or_denial_keeps_valid_approval` | 17 |
| history `test_denial_of_deletion_does_not_revoke` | 1 |
| history `test_quotation_alone_does_not_revoke` | 1 |
| history `test_old_database_only_snapshot_cannot_deliver` | 1 |
| history `test_report_denial_and_unrelated_action_keep_approval` | 5 |

七模块 39 项失败中，36 项要求明确无关消息后旧票立即可发，3 项要求在时钟低于此前下界时继续接受新授权。历史独立 8 项相应分为 7 项和 1 项。建议保留所有原断言，在引入可审计的无关确认和可信时间恢复方案后重新评估。

## 6. 交给云岫复验

在两个独立干净工作树分别固定 9bb9c67 和 9bf2ba3，使用同一套隔离依赖。交接包根目录的 `retest.sh` 从当前仓库加载代码，内含本轮与上一轮的原验收脚本，按组输出经筛选的日志。脚本保留失败退出码，不应把整组退出 1 解释为专项全部失败，也不能把它记为全绿。仓库外使用全新的私有临时目录。

```bash
export KIT=/absolute/path/to/unpacked-kit
export PYTHON=/absolute/path/to/venv/bin/python
(cd "$KIT" && sha256sum --quiet -c SHA256SUMS) || exit 2
git rev-parse HEAD
bash "$KIT/retest.sh"
```

只复跑本专项时，在最终代码的仓库根目录执行

```bash
export PYTHONPATH="$PWD/src" PYTHONDONTWRITEBYTECODE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1
"$PYTHON" -m pytest -p no:cacheprovider --tb=no -q \
    "$KIT/intent/tests/handoff/test_review.py::test_control_in_progress" \
    "$KIT/intent/tests/test_semantic_f5d66e8_independent.py::test_known_hold_after_registration_cannot_lose_to_send" \
    tests/test_shiguang_entry.py
```

**建议盲测** 混合未定主题与已绑定主题、附加顺序与重放、长时间超时后更换宿主、凭证截短与首次 fsync 之间退出、策略提交后凭证重发前掉电、接收端进入后时钟突变、错误端与原端交替对账。分别记录是否确认受理、是否领取、是否进入 write_fact、接收端行数和最终可核验证据。

**下一阶段条件** 先与语义负责人约定独立的“已核实无关”和“不确定”结构化信号，以及人工澄清、错删保护和无原文时的恢复流程。验证独立可信授权服务、可靠上游输入序列和启动代际，再考虑跨进程长期身份和真正的传输交接。当前实现不承诺全量回滚自检、网络恰好一次、真实删除、真机安全或完整双端联调。
