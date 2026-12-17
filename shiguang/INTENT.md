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
