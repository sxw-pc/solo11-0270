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
