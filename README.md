# 副本拓扑倾斜修复与故障域承诺庭

# 项目生成提示词：副本拓扑倾斜修复与故障域承诺庭

面向服务可靠性与调度团队，实现一个离线可运行的云原生业务控制台。场景：运行中副本分布因故障和扩缩容倾斜，平台需在维持可用数时重新兑现故障域冗余。边界：本地模拟故障域与 Pod 观察回执，不调用真实调度器。

使用 Python 3.11+ 标准库、SQLite、unittest；提供 `python -m spreadcourt` 单命令 CLI。每个命令以 SQLite IMMEDIATE 事务写入业务状态与不可变原始事件；相同业务身份和相同内容幂等，冲突内容拒绝；回放要从原始事件重建所有业务表并逐表比较。



三个独立命令：`python -m spreadcourt topology --db state.sqlite --fixture fixtures/topology_normal.json`, `python -m spreadcourt budget --db state.sqlite --fixture fixtures/budget_normal.json`, `python -m spreadcourt rebalance --db state.sqlite --fixture fixtures/rebalance_normal.json`.
回放 `python -m spreadcourt replay --db state.sqlite`；测试 `python -m unittest discover -s tests -v`。

## 两槽首中表编译

`python -m spreadcourt compile_table --db switch.sqlite --fixture fixtures/compiled_dispatch.json`

设备授权清单声明至多两个有序三位掩码槽位、四个已登记标记（`000`/`010`/`100` → render，`110` → service）和窗口 `isolation` 或 `maintenance`。`op=compile` 联合确定覆盖、顺序和默认目标，并把全部八种输入按真实首中语义逐一核对；预览不写入下发收据，也不接管在用表。`op=confirm` 把验证过的规则顺序与默认目标一起落到下一运行代际，重复确认幂等读回原发布；确认前版本变化时以新快照重新验证并要求再次明确确认。任何两槽都无法兑现的清单返回 `no_configuration` 与冲突输入，保留在用版。

隔离窗口发布 `110 → service` 在前、`**0 → render` 在后，默认 `blocked`；维护代收窗口使用相同覆盖、默认 `service`。`fixtures/first_match.json` 仍可单独运行：`python -m spreadcourt filters --db switch.sqlite --fixture fixtures/first_match.json`。
