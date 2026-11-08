# TASK-04：Brief 版本与 Inbox 后端（原型第④步）

依据 design-v3：§3.3、§5、§6、§8、§13 第④步。前置条件是 TASK-01 至 03，以及审核修复提交 ef2773a。
客户端 UI 属于第⑤步（Tauri）。本步只做 **Inbox 的数据与 HTTP/WebSocket 接口**，以及 **Brief 版本化**。

## 要做

1. **Brief 版本**
   - Brief 只追加，不修改。改动一律写成新版本：version 加 1，旧版本永久保留。
   - Run 始终绑定开跑那一刻的 brief_id。
   - 所有读取“当前 Brief”的地方，统一走同一个 `current_brief(task_id)`，取 version 最大的那一版。
   - 每个新版本额外记录三项：`created_by`（user_typed / core / untrusted）、`reason`、`parent_version`。如需改表，加 Migration 3。
   - 新版本写 `brief.versioned` 事件。trust 取 created_by 与本事件来源中最低的一级。
2. **反馈**（design §8）
   - 新增 `feedback` 记录：task_id、text、trust、mode（`next_run` 默认 | `immediate`）、consumed_by_run_id。永久保留。
   - `next_run` 模式：下一次 Run 的 ticket context 带上“上次之后的反馈”（design §3.3）。Run 开跑时，把这些反馈标记为已被该 Run 消费。
   - `immediate` 模式：如果有 Run 在跑，取消它，但 Task 本身不取消。这一路径与 TASK-03 的用户 cancel 区分开，复用审核修复里的“关停不改 task”思路。然后立刻排一个新 Run 带上反馈。脚本 Task 的 immediate 等同于 next_run。
   - 反馈改目标：反馈可以附带可选的 `goal`、`verify`、`budget`。有任何一项就生成新 Brief 版本，created_by 取反馈自身的 trust。
3. **Inbox 只读接口**（design §8 的列表与详情）
   - `GET /inbox`：返回每个 Task 的 id、名称（goal 前 60 字）、kind、status、最后一步、是否需要用户处理。
     - 最后一步：最近一条与该 Task 相关的事件 kind 加 created_at。
     - 是否需要用户处理：Task 状态为 waiting_user，或存在 pending approval。
     - 排序：需要用户处理的在前，其余按最后一步时间倒序。
     - 默认不返回 `one_shot` 且已结束的 Task（design §2.3），`?all=1` 时返回。
   - `GET /inbox/{task_id}`：返回 Brief 全部版本、最近 50 条事件（支持 `?before=` 分页）、Runs（含用量、重试序号、状态）、results、反馈、未处理的卡片（card.inserted 中还没被按钮处理的那些）、side_effects。
   - 卡片“已处理”的判定：同一 Task 在卡片之后出现过 retry / answer / cancel / 新 Run，即视为已处理。用代码计算，不新增状态列。若已有现成字段可用，则用现成字段。
   - 现有 `GET /tasks`、`GET /tasks/{id}` 保留，不要破坏。
4. **Inbox 操作接口**：与聊天按钮同源，复用 tasks/tools.py 里同一套函数，不另写一套逻辑。
   - `POST /inbox/{task_id}/actions`，body 为 `{"action": "retry"|"answer"|"cancel"|"feedback"|"approve"|"reject", ...}`。
   - 这些请求来自 App 里的用户点击，事件 trust 为 `user_typed`。这是“用户亲手输入”的唯一入口。answer 的文本在这里算 user_typed，这一点与 Router 工具 answer_task 的 untrusted 不同。
   - approve / reject：处理 TASK-01 已有的 approvals，复用现有的审批决策函数。
   - 非法状态返回 409，并带上原因。
5. **Router 工具**：新增 `give_feedback(task_id, text, mode?, goal?, verify?, budget?)`。它是 fast tool。因为参数来自模型，trust 为 untrusted。
6. **WebSocket 推送**：Inbox 相关的事件（task.*、run.*、card.inserted、result.*、brief.versioned、feedback.created）已经走 /ws 推送的，保持不变；没走的，补上。客户端据此刷新，不新增推送通道。
7. **通知规则核对**（design §6）
   - 卡片、结果卡已由 03 生成，这里只补 Inbox 侧的“未处理卡片”计算。
   - “进度、警告只在 Inbox 显示”：确认 progress 事件不会进入 Router 上下文。若已经满足，就只补测试。

## 测试

- Brief：
  - 版本只增不改。
  - 改目标后的下一次 Run 用新 brief_id，旧 Run 仍指向旧版本。
  - trust 取最低一级。
- 反馈：
  - next_run 模式进入下一次 ticket 后标记为已消费，不会重复进入。
  - immediate 模式会杀掉正在跑的 Run，Task 不变成 cancelled，立刻有新 Run，且新 Run 的 ticket 带上反馈。
  - 脚本 Task 的 immediate 降级为 next_run。
- Inbox：
  - 排序：等待用户的在前。
  - one_shot 过滤。
  - 详情字段齐全。
  - 事件分页。
  - 未处理卡片在 retry 后消失。
- 操作接口：
  - 用 FastAPI TestClient 覆盖 retry / answer / cancel / feedback / approve / reject 各一个成功用例。
  - 至少一个 409 用例。
  - answer 经接口写入时 trust 为 user_typed；经 Router 工具写入时为 untrusted。
- give_feedback 工具：trust 为 untrusted。
- 以往测试全部通过。单个测试不超过 5 秒。子进程等待的 wait_for 设 15 秒。

## 不做

- 客户端 UI。
- 认证（原型阶段只监听 127.0.0.1，README 里注明这一点）。
- 多步 Task 的步骤表。
- Dreaming。
- “从受影响步骤续跑”（多步的事）：本步的 immediate 只做整 Run 重开。
- 不加新依赖。

## 完成标准

- `uv run pytest` 全绿。
- README 补上 Inbox 接口说明和反馈语义。
- `docs/schema.md` 重新生成。
- 不提交。
