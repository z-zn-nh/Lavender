# TASK-07a：多步 Task

- **步骤表**：`models/multistep.py`，`MultiStepBrief.steps[]`，每步含 `id`、`goal`、`role`、`depends_on`、`write_globs`、`verify`、`budget`。代码检查以下几点：
  - id 唯一，依赖存在，无环；
  - glob 是相对 POSIX 路径；
  - 任意两步的 `write_globs` 不重叠。判断偏保守：比较通配符之前的字面前缀，一个是另一个的前缀就算重叠。
- **执行**：`tasks/multistep.py` 中的 `MultiStepRunner`，由 Scheduler 对 `multi_step` 调用。父 Run 负责编排：
  - 依赖都合并完的步骤，建一个子 Task（`single_step`、`one_shot`，带 `parent_task_id` 和 `step_id`，见 migration 5），排一个 Run，由 Scheduler 并行跑；
  - 子 Task 的工作目录开工时从父目录复制一份，并记录哈希清单（`.lavender/steps/<child>/manifest.json`，放在 Worker 看不到的地方）；
  - 子 Task 交付后，只把它改动或删除的、匹配 `write_globs` 的文件合并回父目录，其余改动丢弃，记入 `step.merged.out_of_scope`。因为 glob 不重叠，所以合并不会冲突；
  - 下游步骤的目标文本和 `ticket.context.step.inputs` 里，带上游的结果摘要和产物；
  - 全部合并后，父 Task 交付，结果卡汇总各步摘要。
- **卡住与失败**：子 Task 有自己的重试、卡住卡片和 answer/retry 流程；父 Run 一直等，不会因此失败。子 Task 被取消时，父 Task 暂停（`task_paused` 卡）。父 Task 重试时，复用已完成的步骤，给失败暂停的子 Task 补一个新 Run。步骤表非法时 `task_failed`，不重试。
- **取消**：取消父 Task 会级联取消子 Task。
- **工具**：Router 工具 `create_multi_step_task(goal, steps, budget)`。
- **偏离或没做**：
  - 没有规划 Worker，步骤表由 Router 直接给；
  - 没用 git worktree 和 Merge-Resolver，因为目录隔离加 glob 不重叠已经避免了冲突；
  - 父任务反馈不会自动转给子 Task；
  - 子 Task 结果卡照常进聊天，可能会吵。
