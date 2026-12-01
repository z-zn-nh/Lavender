# Lavender 开发运行手册（Hark 编排）

进度看 `git log`（feat/ui-polish）；本文件只记流程、坑和已定决策，按阶段更新。

## 流程
- Hark 只编排不写代码，经 Pi 网关 pi.txlan.top 在 PI-Desktop 开会话，cwd `D:\Lavender`，分支 `feat/ui-polish`。
- 实现会话：一个任务一个 commit，任务大时拆步分别提交。审稿会话：另开新会话，必须自行复现而非只读测试，输出「结论：通过/需修」+ Blocking / Non-blocking / 验证摘要。需修就把阻断项发回实现会话，再回同一审稿会话复审。
- 会话命名：`<阶段> 实现/阻断修复（模型）`、`<阶段> 复审-N（审核 <sha>）`。

## 坑
- 新建会话必须给 `providerId + modelId`；只给 model 会落到桌面默认供应商 hyx（gpt-6.1-sol，NETWORK_ERROR）。
- gpt-6.2-sol 可用：福利站（apikey.casa）、chatflowai、relayfor。Opus 5.5 目前无可用额度；Gemini 额度用完。
- `tests/test_attachments.py::test_worker_reads_staged_attachments_readonly_with_relative_paths` 在 4bf6ec26 基线即失败，与 WS 无关，待单独处理。
- 仓库根有大量未跟踪的报告/临时目录，提交只纳入任务相关文件，不动 `.live-tmp`。

## 已定决策
- WS 历史/实时边界由服务端 `replay_complete {cursor, count}` 帧决定（c5022e78），客户端不再推算时钟偏差（6243775c）；旧后端无标记时客户端 2000ms 兜底。
- activity 快照与游标上界在同一把锁内取得（0fabc6c6）。

## 阶段状态
- V5-5b：Claude Agent SDK 接入 Core Thread/Run 与在线审批；支持续接和取消，运行中提示排队下一轮，默认仅审批登记目录内的 Read。
- V5-6：侧栏新建线程支持 Pi / Codex / Claude，默认 Pi；本地 CLI 版本探测有缓存与超时，不登录、不联网。
- V5-5b 已知限制：Claude Read 审批复验与 CLI 自行打开路径之间存在 TOCTOU；登记目录可被并发修改时，审批不保证实际读取的是批准对象。彻底解决需由 Core 代理读取。
- V5-5a：Codex app-server 已接入 Core thread Run/approval lifecycle，fake stdio 测试覆盖提交、审批/拒绝、断连恢复与异常退出。
- V5-5c：Gemini CLI ACP 线程适配器已实现；假 ACP 子进程覆盖 session new/load、提交栅栏、审批、取消/断连/认证失败及 Windows Node 入口解析。真实账号冒烟待用户确认登录后进行，不在实现中登录或刷新。
- V5-5c 已知限制：未做真实账号/网络冒烟；Gemini CLI ACP 版本差异、真实认证失败文案及 Windows 实际 sandbox 效果仍待用户确认登录后实机验证。Gemini 线程始终启动 `--sandbox --approval-mode default`，未提供 opt-out。
- V5-6 安全边界：Gemini 适配器代码保留，但不向 UI 暴露；创建 API 默认拒绝 Gemini，只有显式设置 `LAVENDER_ENABLE_GEMINI_THREADS=1` 才允许创建。
- V5-4b/4c：复审-10 通过，2026-11-30 收尾（HEAD 0fabc6c6）。
- 下一阶段：待定。建议优先回复层（何时说话、多条消息、语气）与客户端可见可改的记忆。

## R 主聊天调度
- R 直接回答普通聊天。耗时工作复用内置 Worker；`run_background` 登记即结束本轮，不等执行或第二次模型调用。跟踪任务 `create_worker_task` 可以随同模型当前的答复一起确认；混合问题需要补充答复时也不等 Worker。审批和工作区交付仍按原规则执行。
- Ledger 保留每条消息和事件的原 ID。在线服务按会话对用户消息短防抖，对后台结果、线程摘要与审批通知合批；两个窗口都有最长等待，撤权意图不等防抖。若用户回合先开始，可顺带读取已到达的事件批次。
- R 全局串行执行轮次。只读、尚未提交的事件审阅可被用户插话取消；取消不写回复、不消费来源 ID，由下一用户回合或后续事件轮接手。沿用现有回复与静默回执，线程无冲突仍静默；审批卡本身不延迟。不新增执行器或数据表。

## Dreaming 线程摘要
- 从登记的 Pi/Codex/Claude 线程读取 Ledger 的意图、审批决定/需处理事项和完成摘要，不打开 CLI 转录、工作区或工具输出。每条有来源事件 ID，脱敏、限长，作为不可信事实供 Dreaming 整理，不形成授权或 PROFILE 用户原话。
- 每线程用事件 ID 增量处理，和有界私有摘要一起走原有记忆原子写入；失败不推进，重启不重放。已删除线程不新增摄入，坏记录或缺失原始转录不挡其他线程。摘要仅进 R 内部上下文，不进入聊天、Inbox 或新增 API。
- 发送闸门：所有 R 面向用户的回复/通知经 Repository `send_gate`，在同一 Ledger 事务中决定发送或静默；合并后的 source event IDs 随回执入账，按用户消息、来源事件及 send key 幂等。用户消息不能静默；无关事件可写 `reply.suppressed` 但不外发。审批、handle、提醒、线程/Worker 批次不得旁路写 `reply.created`。
- 语气例集中维护于 Router system prompt：像朋友发消息，先结论、短句、不汇报过程；后台只在有用时顺带一提。

## 路线图末步：聊天块列表与右侧栏
- **聊天块**：一条可见消息可投影为多个有序块：文本与引用、附件/产物、业务卡/审批卡、经筛选的工具摘要和线程通知。基于 `Chat.tsx` 现有条目投影与渲染拆出类型化块列表；用消息/事件 ID 加块类型与稳定序号作键，审批仍按 `approval_id` 共用回执。保留引用跳转、附件预览、滚动锚点与坏卡降级。主聊天不直接显示线程内部事件、原始工具输出或 `reply.suppressed`。
- **右侧栏**：按当前聊天块或线程呈现上下文，默认关闭；显示线程身份、当前 Run、待确认与产物，复用现有审批、文档和 diff 预览。左栏保留 v5 的「文件夹与线程」「R 的产出」及「后台 · N」；右栏只给相关后台状态摘要和查看入口，不加常驻 Task/Worker 列表。记忆是 R 内部数据，不展示内容、不加读取接口。
- **数据与布局**：复用 `useWorkspace.ts` 的 `/events`、`/ws` 回放与 activity 独立游标；详情按需用 `/threads/{id}`、`/threads/{id}/events`、现有任务与产物接口，后台状态沿用 `/workers`。不加订阅、不改 Ledger。`App.tsx` 与 `RightPanel.tsx` 管选中和关闭：宽屏沿用 320px 分栏，窄屏使用可关闭抽屉并将焦点还给入口；`index.css` 保证聊天栏可收缩，不重挂载聊天或清空草稿。
- **实施拆分（每步 15 分钟内）**：① 抽取 `chatBlocks.ts` 和纯投影测试，先不换界面；② 在 `Chat.tsx` 接文本、卡片和摘要块，复用现有组件，回归附件、引用与双处审批；③ 扩展 `App.tsx`、`RightPanel.tsx`、`index.css`，接上下文联动和窄屏焦点；④ 跑客户端 `pnpm test`、`pnpm typecheck`，用隔离 Core 和 Edge Playwright 验证桌面/窄屏、回放重连不重复、审批回执同步、关闭右栏后草稿与滚动不丢，并留截图。

## 后续模块：右栏补全与 Worker 面板（设计）

- **界面约束**：只组合已选定、已安装的 shadcn/Radix 组件和现有设计变量（如 `--background`、`--border`、`--muted-foreground`）；使用组件现成变体与现有布局，不手写组件样式（含内联样式）、内联 SVG、绘图或自造 HTML。图标仅复用项目已有 Lucide 组件。运行时 AI 回复中的 UI 只接受白名单 `CardSpec`，走 `validateCardSpec` → `CardRenderer`；失败走现有纯文本文案，禁止 HTML/SVG 或模型定义的动作。右栏、Worker 面板都是应用固定 UI，不由模型生成。
- **右栏数据**：从聊天线程通知或线程页按 `threadId` 打开，沿用 `useWorkspace` 缓存、`/events` 与 `/ws` 回放。`/threads` 提供名称、状态与 `latest_run`（已结束时标为最近 Run，不冒充正在运行）；按需用 `/threads/{id}` 的审批列表、共享审批状态（`approval_id`）与现有 `decide` / `reconcileApproval`，保留本人确认限制与 409 对账。分页读取 `/threads/{id}/events` 中 `result.created` 的结构化产物引用，按 `task_id` / `run_id` 校验归属并去重。只展示 Core 已公开授权的产物名；经现有 `getWorkspaceFile` / `workspaceRawUrl` 只读预览，缺有效引用显示空态，不从摘要、原始输出或任意路径猜取文件。
- **Worker 数据**：底栏「后台 · N」保留为全量列表的主入口，沿用 `WorkersDialog`、`/workers` 的 `active_count`、类型、执行器、状态、最近 Run、公开输出目标及现有 pause/resume API。仅展示可用字段，不估算用量、不加删除或执行入口；仅在现有公开结构化 ID 明确关联时展示右栏后台摘要，否则只给打开同一个面板的「查看后台」按钮，不拿名称或 `output_target` 猜归属。
- **隐私与布局**：传入右栏和 Worker 面板的投影只取所需公开字段；不读取或展示 PROFILE、Dreaming、记忆文件、私有摘要、转录与原始工具输出，不增记忆 API、Ledger 表或订阅。宽屏保留默认关闭的 320px 分栏，窄屏用右侧抽屉；关闭或返回产物预览后恢复入口焦点，不重挂载聊天、不丢草稿或滚动位置。

| 界面元素 | 现有组件（`client/src/components/ui`，另注除外） |
| --- | --- |
| 聊天／线程页入口、宽屏右栏、标题、关闭 | `Button`；现有分栏 + Radix `Dialog.Root` / `Dialog.Content` / `Dialog.Title` / `Dialog.Close` |
| 窄屏抽屉、标题、说明、关闭 | `Sheet` / `SheetContent`（`side="right"`，自带遮罩）/ `SheetHeader` / `SheetTitle` / `SheetDescription` / `SheetClose`；入口用 `Button` |
| 滚动、区段分隔、线程与 Run 标题、状态、时间／无 Run | `ScrollArea` / `Separator`；`Card` / `CardHeader` / `CardTitle` / `CardDescription` / `CardContent`；`Badge` |
| 审批请求、回执／授权展开、批准／拒绝／问 R／刷新 | 复用 `ThreadApprovalCard` / `ApprovalBody` 的内容和逻辑；容器用 `Card` / `CardHeader` / `CardTitle` / `CardContent` / `CardFooter`，状态用 `Badge`，回执展开用 `Collapsible` / `CollapsibleTrigger` / `CollapsibleContent`，操作用 `Button` |
| 产物列表、文件名／类型、打开／返回、只读预览 | `ItemGroup` / `Item` / `ItemContent` / `ItemTitle` / `ItemActions`、`Badge`、`Button`；预览复用既有 `DocumentPanel` / `DiffBlock`，不新建渲染器 |
| 后台入口、相关状态、Worker 面板及列表 | `Button` / `Badge`；复用 `WorkersDialog`：`Dialog` / `DialogContent` / `DialogHeader` / `DialogTitle` / `DialogDescription` / `DialogClose`、`ScrollArea`；行用 `ItemGroup` / `Item` / `ItemContent` / `ItemTitle` / `ItemDescription` / `ItemActions`，暂停／恢复用 `Button` |
| 加载、无条目、错误、重试 | `Skeleton`；空态用 `CardDescription` 或 `DialogDescription`；错误用 `Alert` / `AlertTitle` / `AlertDescription`，重试用 `Button` |
| AI 回复卡片 | 既有 `CardRenderer` 中 `CardSpec` 白名单组件；不可借此生成右栏或 Worker 控件 |

**实施与测试（4 步，各步单独提交）：**
1. **数据投影**：纯函数测试线程／Run／产物归属、缺字段、重放去重、乱序回复不回退状态、私密字段不进入投影；Worker 关联缺失不得猜配。
2. **右栏**：组件测试默认关闭、Run 空态/更新、审批从右栏或其他视图处理后三处同步、409 对账与本人确认、产物预览/返回与非法引用拒绝；已有 `CardSpec` 校验失败降级回归。
3. **Worker 面板**：组件与 API 契约测试计数、空态/错误重试、暂停/恢复忙态及失败回退、选中线程无关联时不展示全量列表。
4. **集成验收**：客户端测试与 typecheck；隔离 Core + Edge Playwright 验证桌面/窄屏、焦点和草稿/滚动保持、重连不重复、三处审批回执同步、产物与暂停/恢复；用私密哨兵断言界面及新增数据请求不泄露记忆，保留截图。
