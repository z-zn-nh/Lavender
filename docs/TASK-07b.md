# TASK-07b：外部 CLI Worker 和审批归属（G4）

## 外部 CLI Worker
- `lavender/worker/external.py`，运行方式 `python -I -m lavender.worker.external <cli> <ticket.json>`（Windows 沙箱根配置见 [TASK-08](TASK-08.md)），把编程 CLI 包装成 Worker JSON 行协议：
  - 提示词经 stdin 传入，包含目标、验收命令、交接条、回答、反馈、墓志铭、步骤信息和收尾格式；
  - CLI 的输出按每秒最多一条转成 progress，另有定时心跳；
  - CLI stdout 最后一行 `LAVENDER_REPORT {...}` 会被识别为交付、卡住或失败；正常结束且没有这一行时，退出码 0 算交付，摘要取输出末尾 1500 字，非 0 算失败（可重试）。父退出后等待后代输出；强制终止后代后，若排空后的最后输出不含有效报告，则报告 incomplete。stderr 单独读取，失败原因保留退出码及 stderr 尾部，空闲宽限配置详见 [TASK-08](TASK-08.md)。
- **注册表**：默认有 `codex`、`claude`、`pi` 三项。Windows 上 `.cmd`/`.bat` 经 `cmd /c` 启动。`LAVENDER_EXTERNAL_CLIS='{"codex": ["argv", "..."]}'` 仅覆盖已声明的内置 argv；新增适配器必须显式给出完整契约，例如：
  ```json
  {"local": {"argv": ["agent"], "supports_resume": false, "supports_steer": false, "supports_usage": false, "supports_pre_tool_hook": false, "credential_env": ["LOCAL_AGENT_TOKEN"]}}
  ```
  `credential_env` 是子进程可继承的变量名，不是凭据值。缺少用量协议时，单次默认最长 300 秒（若 Brief 更短则用较短值）、同卷宗同适配器最多启动 3 轮；时长和启动数记订阅账，不估算 token 或费用。
- **怎么选用**：Brief 的 `context.worker = {"kind": "external", "cli": name}` 时，`WorkerRunner` 换用这个适配器。Router 工具 `create_worker_task` 新增 `worker_cli` 参数，代码会校验名字在注册表里。
- **核心看不到的**：CLI 内部的工具调用、token 用量和副作用，所以权限门和 token 预算对它无效。仍然有效的：墙钟预算、心跳、verify、快照回滚、进程树终止。
- **不做**：解析各 CLI 的原生 JSON 流（用量、工具事件），因为当前没有可用的 Codex/Claude 通道，没法实测。

## G4：审批归属
- migration 6 给 `approvals` 加了 `task_id`（引用 tasks，可为空），旧数据按 `arguments.task_id` 回填（仅当该 Task 存在）。
- Router 的 `gate` 在工具参数带 `task_id`、且该 Task 存在时，写入审批的归属。
- Inbox 详情只显示本 Task 拥有的审批。批准或拒绝不属于本 Task 的审批时返回 409；以前同会话里没有归属的审批会出现在每个 Task 下面。
- `tests/test_g4.py` 的 API 回归也覆盖 task_id 相同但 conversation_id 不同：详情不展示，approve/reject 返回 409，原审批保持 pending。
- 没有归属的会话级审批不进任何 Task 的 Inbox，仍按聊天卡片处理。
