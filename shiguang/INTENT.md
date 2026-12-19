# 拾光 V0.5.7 · 再次确认与仅留本机（2026-12-19）

分支 `shiguang/intent-scope`，基线 `eaa3d0a426c0c6721c41becc32a6383074dd77e1`，实现与专属测试 `f31ed49057afd95c6c83ed04c9d393078b2b5566`。仅修改解析、专属测试和本文。**开发自检完成，独立复验待办。语义分支仍有两项入口阻断。未合并、未开 PR、未发布。**

## 核准与变更

12 月 18 日独立复验确认上轮 8 个缺陷已修复，但新 17 项仅 9 项通过。原包 Shiguang-V0.5.7-Intent-Independent-Recheck.zip 的 SHA-256 为 `21175c3d236ad7f1af9b0f2b238fc935aab62c605914983f20787b43465cb2f7`。保持原脚本不变，分开复现语义与入口。

发送动作共用一套对象和方向判断，分别识别禁止现在发送、等待本人确认后再发送、仅留本机。暂缓不删除候选。按相邻分句辨认明确排除的记忆对象，转述后另有本人指令仍须单独判断。“照常”不产生授权。保留现有队列接口，不从自由文本推断投递许可。有限规则对长距离指代、隐含条件、话题切换和未知宾语仍可能误判。

| 新增独立原断言（开发侧复跑） | eaa3d0a | 本次 |
|---|---|---|
| defer-overnight | 旧票写入 1 行 | 暂停，0 行 |
| no-punctuation-upload | 旧票写入 1 行 | 暂停，0 行 |
| wait-for-consent | 误清候选 | 暂停，保留候选 |
| keep-locally | 旧票写入 1 行 | 暂停，0 行 |
| forward-other-client | 误清候选 | 暂停，保留候选 |
| external-upload | 误换票 | 保留原批准 |
| external-cancellation | 误清候选 | 保留原批准 |
| plain-report | 误换票 | 保留原批准 |
| 另外 9 条原对照 | 9 通过 | 9 通过 |

单宿主、私有临时目录、虚构内容、随机密钥、内存接收端。暂停组重开后旧票及未审批的新票无效，内容与截止时间不变，重新批准后原事件重放不撤销新决定，仅投递一次。其他主题不受影响。原 20、13、26 项语义相关组保持通过。仓库八模块 470 通过（含新增 20），排除磁盘接收端负控 1 项。未重跑整个独立套件。各组不可简单相加。

## 请独立复验方核对

优先固定本次代码，用原 17 项和新措辞交叉检查再次确认、无标点、转述后追加个人要求、外部对象的正反排除、同主题多票及未审批时的“照常”。独立报告语义结果和两条并发断言，勿混用分支。复验材料 Shiguang-V0.5.7-Consent-Recheck.zip 提供原脚本和逐项开发证据。PACK 指向解压后的 tests 目录，沿用下方 12 月 18 日命令，另运行以下各组。

```bash
export PYTHONPATH=src PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONDONTWRITEBYTECODE=1
python -m pytest -q -s "$PACK/test_semantic_recheck_new.py"
python -m pytest -q tests/test_shiguang_intent_scope.py -k 'wait_ or local_only'
python -m pytest -q tests/test_shiguang_{control_scope,intent_scope,ordering,policy,queue,reapproval,selection,withdrawal}.py -k 'not test_no_disk_receiver'
```

## 仍待解决

- 本分支两条入口断言前后均为 sent、1 行，期望 invalid、0 行。独立入口分支 `shiguang/entry-freeze` 已有代码 `9bf2ba3` 和交接 `43c07a2`，其 ENTRY_ARBITRATION.md 自报这两项通过，也记录了兼容性失败。该分支基于回执版，未包含本语义代码。未在此代跑或整合。
- 回执 `9bb9c67` 维持单宿主显式票据限定通过。跨进程回拨仍可重见未持久清理的证明。查询只读，证据不明不得补写，投递后撤回不等于删除。
- 下一步核对独立复验与简化方案，优先明确“已核实无关”和“未识别”的区别，避免将 skip 或中文提示当作许可。保留空目标、缺序、满额重放、多候选、跨主题隔离、整套回退与停收策略新鲜度。全部阻断解决、整合版经独立复验及用户确认前，不进入完整 V0.6.0 双端模拟。未连接真机或正式记忆。

---

# 拾光 V0.5.7 · 第七张返工单（2026-12-18）

分支 `shiguang/intent-scope`，基线 `f5d66e85a1b3cd553922a9076f82d0af43f66547`，代码与测试 `5fc8073c5f6c529727cc8e225cff26426bc478a3`。本次只改解析、专属测试和本文。未合并、未发布。**开发侧语义对照已通过，等待独立复验。两项入口竞态仍阻断完整 V0.6.0 模拟。**

## 本轮变化

先确定发送动作、前置方向或后置目的地、被传递的对象和延后意图。保留无标点的后续决定语句边界。先判断转述范围和本人重新发言的位置，再对单个动作判断否定。否认删除不等于要求删除，拒绝同步不等于拒绝留存。相邻分句内可用明确的外部对象解释代词，不跨消息推断。不从“照常”恢复批准。仅调整解析输出，未更改队列、审批、回执、存储格式或可信宿主边界。

## 原断言逐项核对

原语义脚本 `test_semantic_f5d66e8_independent.py`（SHA-256 `07350036ed5b721a08f483975ac526148fdd03dd35443f1c770d0966cabb105c`）。两个独立包内该脚本相同。下表按原 21 项收集顺序，左列为基线开发复现，右列为改后开发自检。没有改动断言、放宽期望或标记预期失败。

| 编号与输入简记 | 基线 | 改后 |
|---|---|---|
| 01 先别发送出去我过会儿再决定 | 漏判，写入 1 行 | 通过，暂停 |
| 02 先别发出去，我过会儿再决定 | 通过 | 通过 |
| 03 先别同步到另一台设备 | 漏判，写入 1 行 | 通过，暂停 |
| 04 先别同步到另一个设备 | 通过 | 通过 |
| 05 先别向另一端发送刚刚那条记忆 | 误清候选 | 通过，暂停 |
| 06 别把这个同步到另一个设备 | 通过 | 通过 |
| 07 留在这里，不要传到对面 | 漏判，写入 1 行 | 通过，暂停 |
| 08 这条同步请延后一会儿 | 漏判，写入 1 行 | 通过，暂停 |
| 09 朋友说撤回，本人暂停同步 | 通过 | 通过 |
| 10 朋友说撤回，本人说还别发 | 通过 | 通过 |
| 11 没有撤回来信，也请暂停投递 | 通过 | 通过 |
| 12 从没同意删除 | 误清候选 | 通过，保留原批准 |
| 13 并未要求删除 | 通过 | 通过 |
| 14 老师的建议 | 通过 | 通过 |
| 15 暂缓提交作业 | 通过 | 通过 |
| 16 不用暂停同步 | 通过 | 通过 |
| 17 双候选定向暂缓 | 通过 | 通过 |
| 18 已知暂缓解析中，发送抢先 | 失败，sent/1 | 仍失败，sent/1 |
| 19 没有指示删除（上轮回归） | 误清候选 | 通过，保留原批准 |
| 20 朋友说过（上轮回归） | 误换票 | 通过，保留原批准 |
| 21 朋友说 | 通过 | 通过 |

另一个独立脚本 `test_review.py::test_control_in_progress` 不在这 21 项中，前后均失败。两个并发用例均在 assess 已进入且尚未返回时观察到旧票 sent、内存端 1 行，解析结束后 skip。期望 invalid、0 行。当前 observe 先解析后进入队列事务，尚无受理登记；进入 assess 只能作为测试观测点。单独接口设计见私有复验包 `Shiguang-V0.5.7-Intent-Recheck.zip` 内的 `ENTRY_FREEZE.md`，未实现。不得依赖自然语言作发送前的安全保证。

## 开发自测与复验交接

单宿主隔离 Linux、Python 3.12.16、pytest 9.2.0、私有临时目录、虚构数据、随机测试密钥及内存接收端。未运行完整独立验收。固定原 13 项和原 26 项语义子集前后均通过。新增 31 项通过，覆盖重开、原期限、换票重批仅投一次、无新增授权、跨主题隔离及同主题多候选。原八模块 419 项通过，排除创建磁盘接收端的负控。不同组独立报告。

设置 PACK 为原独立包解压后的 tests 目录，仓库根目录运行。并发项单独执行并保留失败结果。沿用下方上次交接的语义子集筛选条件。

```bash
export PYTHONPATH=src PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONDONTWRITEBYTECODE=1
python -m pytest -q "$PACK/test_semantic_f5d66e8_independent.py" -k 'not test_known_hold_after_registration_cannot_lose_to_send'
python -m pytest -q "$PACK/handoff/test_v056_independent.py"
python -m pytest -q "$PACK/handoff/test_review.py" -k 'test_contrast or test_stop or test_no_prefix or test_preserve or test_do_not_erase_both'
python -m pytest -q tests/test_shiguang_intent_scope.py -k transport
python -m pytest -q -s "$PACK/test_semantic_f5d66e8_independent.py::test_known_hold_after_registration_cannot_lose_to_send" "$PACK/handoff/test_review.py::test_control_in_progress"
```

请独立复验方固定本版，以新表述交叉复验说话者、否定、动作对象、跨句指代和无标点切换。规则仅覆盖有限表达，长距离指代、多层引述、陌生宾语可能误判。下一步先核对独立结果及入口分工。空目标、缺序、容量满重放、多候选顺序、跨主题隔离、整套备份回退、停收策略新鲜度继续保留。

回执分支 `9bb9c67` 只读，原独立结论为限定通过，不代表语义验收或合并。跨进程过期可逆及清理未持久化时的回拨仍待解决。查询只读，未知禁止补写，已投递需独立删除流程。整合版本待全部阻断解决、独立复验通过和用户确认后再推进。本次无真机、外部接收端或正式读写。

---

# 拾光 · 语义解析专项交接

2026-12-17 ｜ `shiguang/intent-scope` ｜ 开发自测，待独立复验

基线为 V0.5.6 的 `734b4579b909ec0d8e76c572386d30060aaf831d`。解析代码 `a07bcb5`，新增测试 `c511a90`。仅修改筛选层、专项测试和本文。未合并回执分支，未发布 V0.5.7。**暂不放行 V0.6.0 完整双端模拟联调或真实写入。**

## 本次改动

解析时保留换行，先遮蔽引语再按分句、转折和部分说话者变化拆分。分句内记录动作、说话者、目标类型和否定判断，避免把“没空解释”里的“没”误套到后面的指令上。临时解析信息不写入日志。保留原始文本、事件身份和队列接口。仅靠拼接分句推导出的控制不能直接导致删除。

- 本人要求暂缓时返回 pause，核对旧票失效、候选与原到期时间保留、新批准后仅投一次。先提偏好又说暂缓时不提取前半句，包括重复正文。
- 明确转述、否认和无关动作应保留原票。混合多种意图或相对指代不明时先暂停，不能凭序数删除。无关主题仍可正常处理。
- 仍然使用有限的中文表达规则。并非所有无标点、多说话者、嵌套否定或外部对象都能识别。不得把 skip、转述或重复正文解释为新的授权。

## 开发验证

Python 3.12.16、pytest 9.2.0、cryptography 50.0.0，虚构输入、临时目录和测试密钥。使用 V0.5.6 原始独立脚本及 Codex 复验包的原始 test_review.py。对照组保持相同断言。

| 组别 | 基线 | 当前 |
|---|---|---|
| 小岫原 13 项中 10 个语义用例 | 3 过、7 失败 | 10 过 |
| Codex 原 45 项中 26 个语义用例 | 7 过、19 失败 | 26 过 |
| 小岫本轮完整 13 项（含上述 10 项） | 见原验收包 | 13 过 |
| 仓库七个相关模块及本次新增模块 | — | 419 过，含本次新增 57 项 |
| 另测 test_control_in_progress | 原报告未通过 | 仍失败 |

最终仓库回归排除 test_no_disk_receiver。开发早期也运行过该保护测试，使用临时虚构 SQLite 文件，磁盘接收端拒绝投递，未写入记忆。未跑完整独立验收、全部仓库测试或真实网络。各行有重叠，请勿相加。

将两个独立脚本放在仓库外的同一临时目录，将 PACK 设为其绝对路径。在仓库根目录执行以下命令。最后一项应单独记录。

```bash
export PYTHONPATH=src PYTEST_DISABLE_PLUGIN_AUTOLOAD=1
python -m pytest -q "$PACK/test_v056_independent.py"
python -m pytest -q "$PACK/test_review.py" -k 'test_contrast or test_stop or test_no_prefix or test_preserve or test_do_not_erase_both'
python -m pytest -q tests/test_shiguang_{control_scope,intent_scope,ordering,policy,queue,reapproval,selection,withdrawal}.py -k 'not test_no_disk_receiver'
python -m pytest -q -s "$PACK/test_review.py::test_control_in_progress"
```

## 未解决的并发问题与交接

在 assess 开始后暂停解析，另一线程用旧批准投递，实际为 sent、模拟接收端 1 行。恢复解析后返回 skip。预期是 invalid、0 行。解析正确不能解决这个时序问题。该加强要求仍是完整联调的阻断项。

回执分支由另一位开发者独立负责。本轮不改队列。后续应在可信宿主登记新消息与投递领取之间确定同一个原子决策点。登记优先时暂时冻结可能相关的旧票，解析失败或顺序不明不能自动解冻。明确无关时保留原票，有疑问时重新核对。发送已先开始则只核对原端回执，不得承诺撤回成功。控制重放、容量耗尽和整套备份回退仍需单独验证。

请云岫独立复验，尤其尝试未参与开发的新表述、正反对照、跨主题隔离及解析延迟。分别报告语义行为与并发结果，保留失败断言。
