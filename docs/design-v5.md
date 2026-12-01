# Lavender 架构设计 v5

> 定稿日期：2026-11-27。架构方向由用户提出，经 neon（产品和前端）与 sol（后端、安全、对照代码）评审。opus 因两个账号额度用完，未参与本轮。
> 本文只写 v5 相对 v4 的变化。以下机制全部沿用 `design-v4.md`：事件中枢与两级筛选、Mandate、读写分离、写锁、热温冷生命周期与防丢、适配器能力矩阵、三层记忆、安全门卫、Watchdog、成本账。
> 过程稿见 `design-v5-draft.md`。

## 0. 一句话

一个 R，一份记忆。Worker 是 R 内部的手脚，用户看不到；线程是用户和 R 共用的工位。侧栏分两类：**文件夹与线程**、**R 的产出**。编码只是其中一部分，日常和编码同等重要。

## 1. 为什么改

- Task 和 Worker 作为界面概念会让人困惑，而分身、场景卡、bot 都是多余的（用户 2026-11-27）。
- 竞品调研（2026-11-27，只核对官方页面）：多 bot 赛道已经很挤。目前没有产品同时做到「单一 R + 全局一份记忆 + R 管理本地线程和日常」。
- 初衷不变：取消割裂的记忆，用户只面对一个对象。

## 2. 三类执行体

| | 是什么 | 谁建 | 用户可见 | 审批 |
|---|---|---|---|---|
| **R** | 唯一的对话对象，管日常、管线程、管 Worker | 固定 | 主聊天 | 安全门卫 |
| **Worker** | R 的手脚：异步处理、事件订阅（连接器，比如盯邮件）、定时任务、定时推送、维护面板 | R 按需创建 | 默认不可见；底栏有「后台 · N」入口，可只读查看或暂停 | 在授权范围内免审批，见 §4 |
| **线程** | 一个正常的 agent 会话（编码或日常），挂在某个已登记的文件夹下 | 用户或 R | 侧栏可见，可以直接对话 | 审批转发到主聊天，见 §5 |

- **不再对外展示的概念**：档案袋、主力 Worker、四档派工、Task 列表、分身、场景卡、bot、多个 R、「事项」。
- **这些概念的执行机制保留**（sol 评审）：
  - 档案袋退回内部 Task，每跑一次记一条 run。
  - 主力 Worker 退为执行器。
  - 四档派工改为：同步直做的由 R 自己做；轻后台交给内部 Worker；单人做的活，需要用户插手就开线程，不需要就交给 Worker；多人协作保留受控的扇出。
- **线程和 Worker 怎么分**：需要用户直接对话或插手的，开线程；规则固定、不需要交互的，交给 Worker。
- **日常长活**：以文档形式交付，主聊天里给链接或摘要卡。只有需要反复协作的，才开线程。

## 3. 侧栏

- 顶部固定入口：主聊天（R）。
- **文件夹与线程**
  - 文件夹可以是代码仓库，也可以是日常目录，两者并列，用图标区分。
  - 线程挂在文件夹下，用状态球表示状态（运行、待审、完成）。
  - 编码线程的副行显示 CLI 和角色（写或审），日常线程不显示角色。
  - 默认只展开活跃的文件夹。
- **R 的产出**：面板（由一个或多个 Worker 维护）和成果文档。
- **待定**：插件和连接器放在「R 的产出」里，还是挪到底部固定区。
- **底部**：设置，以及「后台 · N」入口。
- **窗口顶栏**：常驻一个「待确认 (N)」胶囊。

## 4. Worker 与授权

- **总原则**（sol）：Worker 可以内化，授权不能内化。授权由 Core 校验，不靠提示词。
- **免审批范围**：只读、监听、整理、推送给用户本人；写入 Worker 自己的草稿区，以及指定面板的数据字段。不能写 R 的记忆、配置，也不能改其他 Worker 的状态。
- **外部内容**：邮件、网页、文件只能触发已经授权的 Worker，不能改变它的目标、扩大读取范围或修改授权。回流给 R 的结果始终带 `untrusted` 标记和来源。
- **仅限本人亲手确认**：花钱、删除、替用户对外发消息、写工作区外的正式目录、push、替换运行中的程序。这几类不支持代批。
- **执行器阶梯**：0 Token 的脚本和代码规则能处理的，不调用模型。常驻盯梢类先用规则过滤，命中后才交给模型。
- **上限**：首版 2 个模型槽；脚本另行限制进程数和频率；同一个 Worker 或线程同时最多 1 个活跃 run。另设单次预算和全局预算，由 Watchdog 熔断。旧进程未确认退出前不重派；外部副作用结果不明时不自动重试。

## 5. 线程、审批转发与授权代批

- **适配器**：内部统一接口沿用 ACP 会话语义（new / load / prompt / steer / cancel / on_update / on_permission），每个 CLI 用原生适配器接入，不依赖也不仿照 T3。接入顺序：pi RPC → Codex app-server → Claude Agent SDK → Gemini ACP。某个 CLI 缺能力时，前端要明确提示，例如不支持 steer 时，输入框显示「排队下一轮」。
- V5-6：侧栏创建线程可选 Pi（默认）、Codex 或 Claude，运行时写入线程 `adapter`；`GET /thread-runtimes` 以无登录、无网络、带超时/缓存的 CLI 版本探测提供可用性，缺失项置灰。旧线程缺少适配器字段时按 Pi 展示。Gemini ACP 适配器保留但不向 UI 返回，创建 API 默认拒绝。
- **工作区与文件夹**：
  - `router_workspace` 仍然只限制 R 自己直接读写文件的范围。
  - 开线程是 Core 的动作。线程的 cwd 必须是用户登记过的文件夹。R 想用未登记的目录，先发卡片请用户登记。
  - R 要查看线程产物，通过线程管理器读取摘要、diff 和测试结果，或者由用户授权只读访问。
- **审批转发**：
  - 线程发出的审批请求，以审批卡的形式出现在 R 的主聊天里，按钮为「批准 / 拒绝 / 问 R」；点「问 R」会把这张卡引用进输入框。
  - 线程页顶部同时吸顶显示这张卡。两处共用同一个 `approval_id`，任意一处处理后，两处都定格为回执。
  - 没有超时代批。
  - V5-3c 后端契约：`approvals.created`（请求）和 `approval.decided`（回执）通过 `/events` 与 `/ws` 投影；`GET /threads/{id}` 的 `approvals` 和 `GET /threads/{id}/approvals` 读取同一批记录。两个页面分别向 `/conversations/{id}/approvals/{approval_id}/actions` 或 `/threads/{id}/approvals/{approval_id}/actions` 提交 `approve` / `reject`，仅接受本地用户，重复提交返回 `409`。
  - `resume_run_id` 表示已为决定预留续跑，不代表原操作已执行。无法安全续跑时回执仍保留，该字段为 `null`。审批结果仅投递给绑定的续跑和会话代际，不扩大 Pi 的工具或目录权限。
- **授权代批**（用户 2026-11-27 确认）：
  - 用户和 R 商量后，R 用一句话复述它要替用户提交什么：哪条线程、哪项审批、批准还是拒绝。用户在聊天里回「好」即视为授权。模糊的回答不算。
  - Core 绑定以下信息：用户这条消息的 ID、审批 ID、决定、参数摘要、会话代际、有效期。一次授权只能使用一次。
  - 留痕记录「用户授权 → R 提交 → 线程接收」，卡片上显示「由 R 代批（点击查看授权原话）」。
  - R 只提交审批决定，不代为执行原操作。§4 中「仅限本人亲手确认」的几类不提供代批入口。
  - V5-3d 后端契约：`propose_approval_on_behalf` 由 Core 在主聊天发布复述；同一会话只保留一个待处理的有效提议（5 分钟）。只有本地 `/messages` 无附件的精确「好」可绑定，且提议必须仍是 R 最近的回复。绑定后仍待审；`approve_on_behalf` 须显式提交同一决定。过期不改变审批状态。
  - 代批的 `approval.decided` 和两个线程审批读取接口共享 `decided_by`、`authorizing_message_id`、`authorizing_quote`、`consumed_at`、`proposal_id`；授权原话只显示在已消费的代批回执中。用 `approval_id` 和 `authorizing_message_id` 关联 `approval.authorization_bound`、`approval.authorization_consumed` 和 `pi.approval_applied`；无法安全续跑时只保存回执。若已预留续跑但启动时发现原会话不可恢复，该 Run 失败，不启动替换会话。
- **R 的知情权**：用户在线程里直接对话时，每轮结束生成一行摘要给 R。只有和主聊天的指示冲突时，R 才出声。
  - V5-3e 后端契约：登记线程的 Run 交付或带原因失败时，Core 同事务写入一条脱敏的 `thread.turn_summary`（单行、最多 200 字符、`untrusted`，每 Run 至多一次）；仅卡在审批时不算结束。主聊天有新消息时并入正常回合；没有新消息时由无工具的独立审阅比较此前的主聊天用户指示。仅接受引用有效摘要和更早用户消息的显式冲突提醒。静默、无效输出和不可用的审阅均不发消息、不自动重试；`thread.summary_reviewed` 持久化对应摘要 ID，冲突回复与回执同事务提交，重启不重播。
- **验收**：R 派出的写类任务，以证据为准才算完成：R 读 diff、跑测试，或另开只读线程评审。日常任务看产物预览和来源。线程不能直接合并主分支。
- **重启恢复**：R 持久化「线程 → 后端会话 id + 目录 + 角色 + 代际」。文件状态以 git worktree 或目录为准。

## 6. 面板

- 一个面板由配置、数据和绑定的一个或多个 Worker 组成。面板刷新就是 Worker 的一次定时 run 或事件 run。
- 面板可以由 R 主动提议，也可以由用户在主聊天里提出。
- 面板上的按钮只往 R 发一条消息，不直接执行动作。

## 7. 模块变化（sol 对照代码的评审，行号未逐条核实）

- **保留**：事件采集去重（events/pipeline.py）、`tasks/briefs/runs/events`、Mandate、用量账本、WorkerRunner（隔离草稿、worktree、Pi 检查点）、写锁、冷清理防丢。
- **改造**：
  - Router（V5-3e）：按会话投影三块只读摘要：线程、后台活动（不含登记线程）、待审批（含 `none` / `proposed` / `bound` 授权状态）；不可信文本只作为脱敏、截断的数据。线程内部事件继续隔离，仅向 R 转发线程摘要和审批请求、决定、授权事件；兼容旧 Task 上下文与非线程热态档案袋卡。复用现有表，无 schema 迁移。
  - 调度器：准入单位从 Task 改为 Worker 或线程。
  - `approvals`：加入授权绑定。
- **新建**：
  - `workers` 表：种类、执行器、状态、触发规则、预算、输出去向、`task_id`。
  - `folders` 表：规范化的根路径。
  - `threads` 表：`folder_id`、`task_id`、适配器、会话 id、角色、检查点、代际。
  - 另外新建触发幂等键、审批决策元数据，以及侧栏的两类投影。
- **结论**：不用重写 Core。要做的是重划会话与授权的边界，再新增上面这三张表。

## 8. 迁移路线（每一步 App 都可用）

0. 先完成 W6 止血。
1. 增量建表，旧 API、旧 Task 界面和旧 ID 都保留。只回填归属明确的数据，不重写历史。升级前备份 `core.db`。
2. 接入一个定时或订阅 Worker，再加一个只读面板，以及「后台 · N」入口。旧的自动化照常运行。
3. 上线文件夹和 Pi 线程。先只做用户直批，再开放授权代批。
   - Pi RPC threads start from a revalidated local folder or a dedicated worktree of its Git repository. The default Windows Low-integrity sandbox labels only Core-managed worktrees. Plain Windows folders require the existing explicit Pi sandbox opt-out (`LAVENDER_EXTERNAL_SANDBOX=0` and `LAVENDER_PI_RPC_ALLOW_UNSANDBOXED=1`); Core does not relabel the user's folder or opt out on their behalf.
   - Registered threads restrict the native Pi tool set (no shell; reviewer tools are read-only). Pi RPC has no pre-tool hook, so cwd and tool selection do not provide an OS filesystem sandbox for reads or for unsandboxed writes.
4. 验证审批断线恢复、撤回、重启去重、旧历史可读之后，再切换侧栏默认入口，隐藏旧 Task 列表。
5. 接入 Codex app-server 与 Claude Agent SDK（V5-5a/5b）；V5-6 完成侧栏 Pi / Codex / Claude 选择与运行时标识。后续再做 diff 查看和 worktree 管理界面。
- Gemini ACP 后端适配器保留，默认不暴露给 UI/API；仅未来显式启用时可创建。现有假 ACP 测试保留；不要求真实账号登录或网络冒烟。

## 9. 待定

- 插件和连接器放在哪里。
- 并发和预算的初始值（待实测校准）。
- 其他 CLI 的权限回调，以及跨重启投递语义（未核实）。
