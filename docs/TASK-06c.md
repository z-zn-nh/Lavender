# TASK-06c：Dreaming

- `lavender/memory/dreaming.py`：`Dreamer` 作为核心里的后台服务，每 10 分钟检查一次（启动时先等一轮），满足以下任一条件就运行：
  - 未消化的 Epoch 摘要达到 5 段；
  - 北京时间 03:00 之后、当天还没跑过夜间任务，并且有新的输入。
- **偏离 v3**：v3 写的是“内置 Task”，这里先做成核心服务，不建 Task 行，也不进 Inbox 列表。运行情况记在 `dreaming` 会话的事件里（`dream.started`、`dream.finished`、`dream.failed`、`memory.profile_changed`）。
- **输入**：
  - 水位线之后的 Epoch 摘要；
  - 水位线之后 `user_typed` 的 `message.received` 原文（上限 3 万字；被截断时，水位线只推进到最后读到的那一条）；
  - 现有的 PROFILE 和主题文件（上限 3 万字）。
- **模型**：`phase="dream"`，只给一个 `submit_memory` 工具，即 `{profile|null, topics[{name, content}], notes}`。没有网络和 shell。
- **代码强制的规则**：
  - PROFILE 中每行引号（「」“”"）里的原文，都必须在用户亲手输入的消息里逐字出现；不满足的行删掉，并记入 `dropped_profile_lines`。没有引号的非标题行也删掉。
  - 上限：PROFILE 4000 字、单个主题 8000 字、INDEX 3000 字。超限或主题名非法时，带反馈重试 1 次，仍失败就记 `dream.failed`，不写文件，水位线不动。
  - INDEX 由代码从 `topics/` 生成。
- **提示词规则**：经验和推断标“（推断，run <id>）”；冲突时以新为准，旧内容移进“历史”；低可信度不覆盖高可信度。这些靠模型遵守，代码不校验。
- **水位线**：`.dream_watermark.json` 记录 `last_event_id`、`last_nightly`、`last_run_id`，和记忆一起 Git 提交，所以回滚记忆会重新消化那一段。`epoch_summaries.digested_at` 只作记录，判断用的是水位线。
- **PROFILE 变化**：不弹卡，只记一条 `memory.profile_changed`（含 before、after 和 commit），撤销方式是 git revert。撤销接口还没做。
- **接口**：`POST /memory/dream`，手动触发。
- **不做**：撤销接口、Inbox 展示、别名表。
