# 副本拓扑倾斜修复与故障域承诺庭

# 项目生成提示词：副本拓扑倾斜修复与故障域承诺庭

面向服务可靠性与调度团队，实现一个离线可运行的云原生业务控制台。场景：运行中副本分布因故障和扩缩容倾斜，平台需在维持可用数时重新兑现故障域冗余。边界：本地模拟故障域与 Pod 观察回执，不调用真实调度器。

使用 Python 3.11+ 标准库、SQLite、unittest；提供 `python -m spreadcourt` 单命令 CLI。每个命令以 SQLite IMMEDIATE 事务写入业务状态与不可变原始事件；相同业务身份和相同内容幂等，冲突内容拒绝；回放要从原始事件重建所有业务表并逐表比较。



三个独立命令：`python -m spreadcourt topology --db state.sqlite --fixture fixtures/topology_normal.json`, `python -m spreadcourt budget --db state.sqlite --fixture fixtures/budget_normal.json`, `python -m spreadcourt rebalance --db state.sqlite --fixture fixtures/rebalance_normal.json`。
回放 `python -m spreadcourt replay --db state.sqlite`；测试 `python -m unittest discover -s tests -v`。

## 本地告警演练记录

`signals window-open` 固定就绪副本身份，`probe-report` 记录同一采样窗内某个副本组的故障数量，`window-read` 返回尚可使用的读数。读数组之间可以有重叠。`duty team-enroll` 记录以维护预留为依据的队伍席位。`team-roster` 根据仍有效的维护预留和就绪副本身份返回当前可受理范围。

```text
python -B -m spreadcourt signals --db exercise.sqlite --fixture fixtures/alert_duty.json
python -B -m spreadcourt replay --db exercise.sqlite
```

## 故障单派单（固定首责 / 演练逐次确证）

`alert-dispatch ticket-open` 在同一事务内经 `signals.evidence` 重读窗口读数、经 `duty.available` 重读席位，枚举同时满足每条 probe 计数的全部故障集合后派单：无解、无读数、`window_unknown`/`window_stale` 由生产急响应班接单并写明证据问题；唯一解为空集则关单。

- `contract=fixed`（驻点固定首责）：把每个可能受影响的实名副本（所有解的并集）按人一次性预留席位，容量二分匹配放不下即转生产，已派责任不因后续健康证实而改派。
- `contract=drill`（演练台逐次核实）：只有当每种合法的下一条确证都存在「可立即执行且余下所有合法序列仍能接完」的分派时才接整单。`ticket-confirm` 逐条写入派发记录，先查实时维护资格；证据或资格变化使后续承诺不可兑现时，剩余责任转生产（`ticket_transferred`），已派记录继续有效；与初报不相容的确证拒收。
- 同一采样窗最多一张单，重投返回原派单（`ticket_returned`）；`ticket-read` 可从 CLI 重读实际去向、依据（读数/解/席位快照）与逐笔分派。

```text
python -B -m spreadcourt alert-dispatch --db exercise.sqlite --fixture fixtures/alert_duty.json
python -B -m spreadcourt alert-dispatch --db exercise.sqlite --input '{"event_id":"look","op":"ticket-read","window":"drillwin"}'
python -B -m spreadcourt replay --db exercise.sqlite
python -B -m unittest discover -s tests -v
```

输入仅支持至多 8 个窗口成员、4 支队伍的本地合成窗口。
