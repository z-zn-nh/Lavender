# 市面 AI Agent / Bot 产品组织单元与交互架构调研报告

> **调研日期**：2026-11-27  
> **调研目的**：为 Lavender 决定面向用户的组织单元（如单一 Router + 侧栏「事项」/「开发线程」 vs 多 Bot / 多分身）提供事实依据；核查「市面 bot 都是多人设、记忆割裂、只会说话」这一印象；覆盖 15 个原有主流/开源产品 + 7 个推特（X）热门 Bot 项目（含撞名消歧）。  
> **核查准则**：全部结论均核对官方网页、官方文档或官方 GitHub 仓库；官方文档未明确写明的项一律标注 **「未核实」**，不做猜测。

---

## 一、核心结论速览与印象核查

### 1. 对 Hark 印象「市面 bot 都是多人设、记忆割裂、只会说话」的核实结论

结论：**半真半假——「只会说话」已彻底过时；但「多人设、记忆割裂」在 2026 下半年爆发的「XBot / AI 队友」赛道中非但没消失，反而成为开源与商业红海的主流形态。**

1. **「只会说话」已明显过时**：2026 年下半年几乎所有头部与热门开源项目都已具备实操能力：
   - **云电脑/沙箱执行**：Grok Bot（Cursor 托管共享云电脑）、Cue by Manus（每代理独立云电脑/手机号/邮箱/钱包）、CopilotKit/OpenBot（每 Bot 独立容器+Chromium）、ChatGPT Agent、Claude Cowork。
   - **本机文件系统/终端/GUI 实操**：Manus Studio、Claude Code、Meta Muse（macOS）、OpenClaw、Hermes Agent、Letta BYOM、Nuphos、Lody、OpenPiscis、OpenMausBot、`nightly-labs/openbot`、`Fei-Craft/DS-Bot`、`FoundationAgents/OpenManus`。
2. **「多人设 + 记忆割裂」确实仍是「多 Bot 赛道」的主流，但行业已明显分化为两大阵营**：
   - **阵营 A：多 Bot 通讯录阵营（已成红海）**——以 **Grok Bot** 为标杆，衍生出 **OpenMausBot**（~26.7k stars）、**CopilotKit/OpenBot**（10k–13.6k+ stars）、**nightly-labs/openbot**（~9.1k+ stars）、**Fei-Craft/DS-Bot**（4.6k+ stars）、**OpenSuperBot**、**Z4YT0N/OpenGrokBot**、**Cue by Manus**、**OpenClaw**、**Hermes Agent**。用户面对一列带名字/头像/人设的 Bot 和群聊，默认记忆按 Bot/Profile 隔离（靠共享目录、群记忆或人工切换补救）。
   - **阵营 B：单入口 / 项目视图阵营**——大厂消费级助手正在摆脱「记忆孤岛」：ChatGPT Projects（默认共享记忆、可选隔离）、Claude Projects（默认联动账号记忆）、**Gemini（2026-11 起将无记忆的 Gems 迁移为共享记忆的 Skills）**、**Meta Muse**（唯一主聊 + 侧聊共享全局 Active Memory）、Coze 国内版（跨智能体共享记忆库）、Lody（EverMe 全局记忆）、Nuphos（跨 Agent 共享团队记忆）。

---

## 二、22 个产品逐项调研（回答 5 个核心问题）

每个产品统一回答以下 5 问：
1. **组织单元**：用户面对什么（bot、project、space、task、thread 等）；
2. **记忆归属**：全局共享还是按单元隔离；
3. **创建主体**：用户手动创建，还是 AI 提议/自动创建；
4. **本机操作与验收**：能否操作用户本机并验收结果；
5. **后台/异步进度**：后台和异步任务如何展示进度。

---

### A. 通用大模型与传统 Bot 平台（1–6）

#### 1. ChatGPT（GPTs、Projects、Tasks、Agent）
- **官方来源**：[OpenAI Help Center](https://help.openai.com) / [OpenAI 官网](https://openai.com)
- **1. 组织单元**：普通 Chat、**Custom GPTs**、**Projects**（聚合对话、文件与指令，支持 Chat 或 Work 线程）、**Scheduled Tasks**（侧栏 `Scheduled`）、Agent Mode（`/agent`）/ ChatGPT Work。
- **2. 记忆归属**：混合。普通对话共享全局 Memory（已存记忆 + 历史对话）；**Custom GPTs 官方明确不支持 Memory**；**Projects** 允许二选一：`Default memory`（与全局共享）或 `Project-only memory`（仅本项目隔离，团队共享项目强制隔离）。另注：Project 内创建的定时 Task 不能读取 Project 上传的文件。
- **3. 创建主体**：Custom GPTs 与 Projects 由用户手动创建；Scheduled Tasks 支持用户在 `Scheduled` 页面手动建，或在对话中让 ChatGPT 代建。
- **4. 本机操作与验收**：Agent Mode 运行在云端虚拟浏览器/终端；桌面端 **ChatGPT Work** 经用户授权可访问本机文件夹与应用；是否有确定性代码验收钩子（verify hook）**未核实**。
- **5. 后台/异步进度**：侧栏 `Scheduled` 及 `chatgpt.com/schedules` 列出活跃/暂停的定时任务；Agent Mode 在聊天内实时流式展示执行步骤，敏感操作暂停等待用户确认或接管。

#### 2. Claude（Projects、Claude Code Subagents）
- **官方来源**：[Claude Help Center](https://support.claude.com) / [Claude Code Docs](https://code.claude.com)
- **1. 组织单元**：普通 Chats、**Projects**（含 Claude Cowork Projects 与云端并行线程）、Scheduled Tasks / Routines、**Claude Code** 会话与自定义 **Subagents**（`.claude/agents/*.md`）。
- **2. 记忆归属**：分级可配。每个 Project 有专属项目记忆，默认同时引用「本项目记忆 + 非项目全局账号记忆」（不串其他项目），关闭 `"Use account memory"` 则彻底隔离。Claude Code 靠 `CLAUDE.md`/`AGENTS.md` + auto memory；Subagents 在独立干净上下文窗口运行，可配置 `memory` 作用域（`user`/`project`）。
- **3. 创建主体**：Projects 与自定义 Subagent 文件由用户手动创建；Scheduled tasks 可通过界面或对话口头让 Claude 创建；运行中由 Claude Code 自主决定何时调用已配置的 Subagents。
- **4. 本机操作与验收**：Web/Cowork 以云端为主（桌面端唤醒时可本地联动）；**Claude Code 原生强本机执行**（本地文件、Shell、Git、测试与校验命令全覆盖）。
- **5. 后台/异步进度**：Cowork 提供 `Scheduled` 运行历史与跨端实时云会话；Claude Code 提供 `/tasks`、`/background`、`/status`、Agent 视图、`Ctrl+O` 完整回放、`claude.ai/code/routines`（按 `Succeeded`/`Failed`/`Cancelled` 筛选）以及桌面端定时任务历史（含跳过原因）。

#### 3. Gemini Gems（及 Skills 迁移）
- **官方来源**：[Gemini Apps Help](https://support.google.com/gemini) / [Google Blog](https://blog.google)
- **1. 组织单元**：普通 Chats、**Gems**（独立指令+知识文件空间；**官方已于 2026-11-17 起面向个人账号逐步将 Gems 迁移为可在普通对话中叠加调用的 `Skills`**，教育/企业版预计 2027 年跟进）、Tasks / Schedules（侧栏 `Scheduled`）、Deep Research。
- **2. 记忆归属**：普通对话共享全局 Memory（历史对话 + Memory Summary + Saved Instructions）；**官方明确声明 Gems 不支持跨对话历史 Memory**（仅保留静态指令与上传文件）；迁移后的 **Skills** 运行在普通对话内，因而共享全局 Memory。
- **3. 创建主体**：Gems / Skills 由用户手动创建；Schedules / Tasks 可通过界面或对话指令创建。
- **4. 本机操作与验收**：聚焦云端与 Google Workspace 生态（含部分 Android 虚拟环境多步 App 操作）；**不支持/未核实**通用 Windows/macOS 本机文件系统操作与代码验收。
- **5. 后台/异步进度**：侧栏 `Scheduled` 最多管理 10 条计划；Gemini Tasks 在线程旁显示状态图标（`In progress` / `Needs attention` / `Ready`）并在顶部显示进度胶囊（progress chip）展开工作面板；Deep Research 提供线程角标、手机推送或邮件通知并自动生成 Google Doc。

#### 4. Poe
- **官方来源**：[Poe Help Center](https://help.poe.com) / [Poe Creator Docs](https://creator.poe.com) / [poe-platform/poe-code](https://github.com/poe-platform/poe-code)
- **1. 组织单元**：**Bots**（官方 Bot、Prompt Bot、Script Bot、Server Bot、Canvas App）+ 各 Bot 下的独立对话线程。
- **2. 记忆归属**：账号级全局 Memory（默认关闭、每日更新一次）仅在大多数官方模型 Bot 间共享，**不会在用户自建 Bot、部分受限 Bot 或群聊中生效**。Prompt Bot 仅支持挂载静态知识库（上限 5GB / 30M 字符）。
- **3. 创建主体**：Bot 由用户/创作者手动在 `poe.com/create_bot` 创建。
- **4. 本机操作与验收**：Poe 主体聊天应用不能操作本机（Script Bot 跑在 1 小时临时云容器中）；但官方提供 `poe-code` CLI，用于把本地终端编码 Agent（Claude Code、Codex、OpenCode、Goose）接到 Poe API 积分体系，验收能力取决于所接本地 CLI。
- **5. 后台/异步进度**：Poe 聊天端无原生定时任务看板；长回复通过 iOS/Android 推送与网页提示音提醒；视频等 API 提供 `queued`/`completed`/`failed` 异步轮询状态。

#### 5. Coze / 扣子（国内版与国际版）
- **官方来源**：[扣子文档中心（国内版）](https://docs.coze.cn) / [Coze 国际版](https://www.coze.com)
- **1. 组织单元**：国内版（扣子编程/2.5/3.0）含低代码智能体（Bot）、低代码应用（App）、工作流（Workflow/Chatflow）、数字员工/Agent 日程；国际版为 Agent、Workflow、Chatflow。
- **2. 记忆归属**：**国内外分化显著**。国内版 2025-10-15 升级「记忆库」（按 UID+渠道隔离，**支持跨多个智能体与工作流共享绑定**），2.5/3.0 亦提供跨渠道心智记忆；**国际版已于 2025-09-26 正式下线 Long-term Memory、Triggers、Multi-Agent Mode 与 Async Operation**，仅保留变量、数据库和单会话 Chatflow 上下文。
- **3. 创建主体**：智能体/应用/工作流均由开发者或用户手动创建；国内版低代码应用支持在对话或工作流节点中动态创建用户定时触发器。
- **4. 本机操作与验收**：云端 SaaS 为主，原生不能操作用户本机（注：扣子编程支持接入 OpenClaw 形态以获本地工作区，但扣子本体无本机文件验收闭环）。
- **5. 后台/异步进度**：国内版智能体触发器处于升级期暂禁新增（原仅飞书推送），低代码应用触发器与 2.5/3.0 Agent 日程后台运行并推送结果；国际版原生异步与触发器已下线。

#### 6. Dify
- **官方来源**：[Dify 官方文档](https://docs.dify.ai)
- **1. 组织单元**：面向开发者的 **Apps**（Chatbot、Workflow、Chatflow、Legacy Agent、New Sandboxed Agent Beta）；终端用户面对发布后的单个 App 会话。
- **2. 记忆归属**：按 App 与单会话隔离。Workflow 无跨次记忆；Chatflow 有节点 `TokenBufferMemory` 与单会话内持久的 Conversation Variables；New Agent Beta 每次新对话重新开始，仅通过构建期 Persistent 沙箱文件留存静态配置/笔记。无跨 App 全局个人记忆。
- **3. 创建主体**：由开发者在 Studio 手动编排与发布，AI 不自动建单元。
- **4. 本机操作与验收**：服务端/Docker 容器部署框架，非桌面个人助理，不面向用户本机日常目录执行与验收。
- **5. 后台/异步进度**：Workflow 支持 Schedule Trigger（Cron）与 Webhook 异步触发，进度与历史在 App 的 **Logs** 页面查看（含 `TRIGGER BY = Schedule`、耗时、Token 与逐节点 Trace），无主动审批收件箱。

---

### B. 新一代通用与本机个人 Agent（7–15）

#### 7. Manus（2.0 / Manus Studio / Cloud Computer）
- **官方来源**：[Manus 官网](https://manus.im) / [Manus Desktop](https://manus.im/desktop)
- **1. 组织单元**：**Tasks**（单次需求线程）、**Projects**（持久化工作区，存指令/知识库/Skills/Connectors）、**Scheduled Tasks / Automations**（可在既有 Task 或 Project 内续跑）。
- **2. 记忆归属**：分层组织。Project 级指令与知识库跨 Task 复用；单 Task 内文件系统充当外置记忆；Slack Agent DM 维持持久个人记忆；默认云沙箱用完销毁，可选持久 **Cloud Computer**（Ubuntu VM）。跨 Project 的统一全局个人记忆**未核实**。
- **3. 创建主体**：Projects 由用户手动创建；Tasks 可由用户发起，或由定时与事件 Automations（Gmail、GitHub、Slack、Notion、Webhook 等）自动触发。
- **4. 本机操作与验收**：**支持**。**Manus Studio**（Windows 10/11 & Apple Silicon Mac）支持本地模式读写授权目录、运行本地终端 CLI（Python/Node/Git/Xcode）、Computer Use 及 **Manus Browser Operator** 复用本机浏览器登录态，并设本地权限模式；是否有独立于执行器的确定性只读代码 verify 验收机制**未核实**。
- **5. 后台/异步进度**：任务列表 + 实时工作区面板（支持手机远程监控与语音插话）、定时任务与 Automations 执行记录。

#### 8. Muse（Meta）
> *消歧注：本条调研 Meta 推出的个人 AI 助理 **Muse**（`muse.ai` / `meta.com`）；另有同名团队协作产品 MuseWork（`museai.im`），本文不混为一谈。*
- **官方来源**：[Muse 官网](https://muse.ai) / [Meta Help Center](https://www.meta.com/help/)
- **1. 组织单元**：**Main Chat**（唯一持续主聊，非严格回合制）+ **Side Chats**（按主题/项目拆分独立线程，IG DM 自动映射为 side chat，WhatsApp 为独立通道）+ **Tasks / Upcoming** + **Library**（产物）。
- **2. 记忆归属**：**全局共享（Active Memory）**。官方明确说明 `Memory.md`、`Soul.md`、`Identity.md` 归属单一个人助手，在 Main Chat、Side Chats 与 WhatsApp 间共享记忆与感知。
- **3. 创建主体**：Main Chat 常驻唯一；Side Chats 由用户手动点击新建（或 IG DM 自动接入）；提醒与定时任务可在聊天中口头让 Muse 创建。
- **4. 本机操作与验收**：云端默认配持久 **Muse Secure VM**；**macOS 客户端支持本机操作**（Full Disk Access / Automation，按应用设 `Off` / `Read only` / `Read and interact`，删除进废纸篓，敏感操作经 **Sentinel** 审批）。**未见 Windows 本机客户端支持**；代码级只读 verify 验收**未核实**。
- **5. 后台/异步进度**：关掉 App 后在后台持续推进并主动跟进汇报，Mac 支持系统通知，在 **Assistant → Upcoming** 查看待办与定时任务。

#### 9. Nuphos
- **官方来源**：[Nuphos 官网](https://nuphos.ai) / [github.com/nuphos/nuphos](https://github.com/nuphos/nuphos)
- **1. 组织单元**：**Bots**（带名字头像的常驻成员）、**Tasks**（侧栏单独列出的一次性/子代理会话）、**Channels**（多人+多 Bot 房间，及 Slack/Discord）、**Inbox**（集中审批与提问）。
- **2. 记忆归属**：**全局/团队共享持久记忆**。内置跨团队、跨 Agent、跨会话记忆（一个 Agent 学到的知识另一个可直接回忆）；团队 Skills 全局同步，个人设置独立作用域。
- **3. 创建主体**：Bots 与 Triggers（Cron/Webhook）由用户/团队配置；Tasks 可手动创建，也可由 Triggers 或 Agent 派发子任务自动生成。
- **4. 本机操作与验收**：**支持**。跨平台桌面端（macOS/Windows/Linux）可接本机/远程服务器/云端，驱动本地 Claude Code、Codex、OpenCode 等 ACP Agent；写操作强制人工审批 + IAM 最小权限 + 审计日志 + 内置浏览器/K8s/GitHub 界面。
- **5. 后台/异步进度**：侧栏分列 Bots 与 Tasks，支持分屏（`⌘D`）与 Workspace Dock（`⌘J`）实时查看多会话与产物，**Inbox** 集中展示所有待审批与提问。

#### 10. OpenClaw
- **官方来源**：[OpenClaw Docs](https://docs.openclaw.ai) / [github.com/openclaw/openclaw](https://github.com/openclaw/openclaw)
- **1. 组织单元**：**Agents**（单 Gateway 托管多个隔离 Agent，按渠道/账号路由）、**Sessions**、**Sub-agents**、**Automations (Cron)**、**Session Dashboards**（会话活组件看板）。
- **2. 记忆归属**：**默认按 Agent 隔离**。每个 Agent 拥有独立 workspace（`SOUL.md`/`USER.md`/`MEMORY.md`/`DREAMS.md` + SQLite 索引 + 可选 `memory-wiki`）和独立 `agentDir`，带 compaction flush 与后台 Dreaming；加装 Honcho 插件可扩展跨 Agent 感知。
- **3. 创建主体**：Agents 由用户经 Control UI 或 CLI（`openclaw agents add`）手动创建；Automations 可手动建或由 Agent 在对话中创建（即时渲染开关卡）；Sub-agents 由主 Agent 派生。
- **4. 本机操作与验收**：**强本机支持**（macOS/Linux/Windows），提供本地文件、Shell、仓库 `cwd`、会话沙箱与 ACP 编码会话；无统一强制只读代码 verify 契约（依赖脚本/工具自检）。
- **5. 后台/异步进度**：Control UI（`127.0.0.1:18789`）提供内嵌 **Progress Cards**、**Details** 侧栏汇总、**Subagents** 只读追踪面板、**Session Dashboards**、`/automations` 运行历史统计表与 Inbox 告警。

#### 11. Hermes Agent
- **官方来源**：[Hermes Agent Docs](https://hermes-agent.nousresearch.com/docs/) / [github.com/NousResearch/hermes-agent](https://github.com/NousResearch/hermes-agent)
- **1. 组织单元**：**Profiles**（彼此隔离的独立 Agent 实例与守护进程）、**Sessions**、**Kanban Cards**（机器级共享任务板 `~/.hermes/kanban.db`）、**Cron Jobs**、**Subagents**（`delegate_task`）。
- **2. 记忆归属**：**按 Profile 隔离**（各自独立的 `~/.hermes/memories/` 下 `MEMORY.md`/`USER.md` + SQLite FTS5 检索，可插拔 Honcho/Supermemory），但所有 Profile 共享同一张本地 `kanban.db` 任务板协作。Cron 支持 `--continuity` 跨次续记忆。
- **3. 创建主体**：Profiles 手动创建（`hermes profile create`）；Cron Jobs 可由 Agent 调 `cronjob_manage` 或 CLI 创建；Kanban 任务可用户建或由 **Orchestrator Profile** 调 `kanban_create` 自动拆解；Subagents 由主 Agent 异步派生。
- **4. 本机操作与验收**：**强本机支持**（macOS/Windows/Linux，Desktop + TUI + Web Dashboard），完整本机终端/文件/多模型网关；迭代预算达 90% 时触发任务契约自检。
- **5. 后台/异步进度**：Web Dashboard（`127.0.0.1:9119`）+ **Hermes Kanban**（`triage/todo/ready/in progress/blocked/done` 按 Profile 分泳道，append-only `task_events` + WebSocket 推送，`kanban_heartbeat`/`kanban_request_review`）+ TUI 徽标。

#### 12. Letta
- **官方来源**：[Letta Docs](https://docs.letta.com) / [Letta Chat](https://chat.letta.com)
- **1. 组织单元**：**Persistent Agents**（跨会话/跨机器持久存在的核心一等公民）、Sessions/Threads、Subagents & Dynamic Workflows、Shared Memory Repositories。
- **2. 记忆归属**：**按 Agent 独立拥有 Git 化 MemFS**（`$MEMORY_DIR/` 下 `persona.md`/`human.md` 常驻 + `MEMORY.md` 按需加载 + 后台 **Dreaming / `/sleeptime`** 用 git worktree 并发整理）；跨 Agent 共享需显式挂载组织级 **Shared Memory Repositories**（Git 仓库）。
- **3. 创建主体**：Agents 由用户/开发者在 `chat.letta.com`、Letta Code CLI 或 SDK 手动创建；Subagents 与动态工作流脚本由主 Agent 运行时生成。
- **4. 本机操作与验收**：**支持**。**Letta Code CLI** 与 **BYOM（Bring Your Own Machine）** 可将 Agent 路由至用户本机执行文件与代码操作，也支持 Letta Cloud Sandbox；内置强制代码 verify 机制**未核实**。
- **5. 后台/异步进度**：`chat.letta.com`（已整合原 ADE）与 CLI 流式展示工具调用与状态；Dreaming 静默后台运行；独立消费者级多任务进度看板/审批收件箱**未核实**。

#### 13. Lody
- **官方来源**：[Lody 官网](https://lody.ai) / [github.com/LodyAI/Lody](https://github.com/LodyAI/Lody)
- **1. 组织单元**：**Sessions**（支持多人协作、Git worktree 隔离与 Fork）、**Projects**（多仓库目录容器）、**Agent Roles / Configs**、**Today Outline**（每日大纲转任务）、**Schedules / Session Automations**。
- **2. 记忆归属**：**支持账号级全局记忆 + 角色绑定记忆**。v0.114.0+ 集成 **EverMe** 提供账号级全局记忆；v0.104.0+ 集成 **Nowledge Mem** 按 Agent Role（`NMEM_AGENT_ID`/`NMEM_SPACE`）绑定持久记忆。
- **3. 创建主体**：Projects、Agent Roles、Schedules 由用户手动配置；Sessions 既可手动创建，**也可由父 Session 的 Agent 通过内置工具/MCP 自主创建、发消息、纠偏与取消子 Session**；Today Outline 可一键转任务。
- **4. 本机操作与验收**：**强本机支持**。通过 `npx lody daemon start` 驱动本机/服务器上的 Claude Code、Codex、Pi、DeepSeek Harness 等 ACP Agent，原生支持 Git worktree 隔离、逐轮 Diff 审查、GitHub PR 绑定、CI 检查追踪与 Auto delivery。
- **5. 后台/异步进度**：**Status View**（`Focus` / `Later` / `Settled`）+ Pin 分组 + Desktop/Web/iOS/Android/CLI 跨端同步 + **iOS 锁屏/灵动岛 Live Activities** + 完工/审批/PR 推送通知。

#### 14. OpenPisci（现官方更名 OpenPiscis）
- **官方来源**：[github.com/njbinbin-piscis/openpiscis](https://github.com/njbinbin-piscis/openpiscis)
- **1. 组织单元**：三层结构——**Piscis**（唯一面向用户的主协调 Agent）、**Pond（项目池）**、**Koi**（跨项目复用的持久化角色协作 Agent，在 `pool_chat` 群聊协作）、**Fish**（无状态一次性子 Agent）。
- **2. 记忆归属**：混合偏隔离。本地 `piscis.db` 支持每轮自动抽取与 `memory_store` 主动写入，但 README 明确 **每个 Koi 拥有独立记忆所有权（independent memory ownership）与独立 todo**，同一 Pond 内通过项目知识库 `kb/` 共享资料。
- **3. 创建主体**：**由主协调者 Piscis（AI）主导决策是否创建 Pond、招募 Koi 进池及 `call_fish` 派生 Fish**；用户也可在侧栏 Pond 与设置弹窗手动管理成员与工作区。
- **4. 本机操作与验收**：**强本机支持**（Tauri 2 + Rust + React，以 Windows 为首要目标），具备文件读写、Shell、内置轻量 IDE、Git 分支/worktree 与桌面 UI 自动化；有 Stop Gate（未清 todo 禁停）与检查点恢复，但**安全隔离弱（官方建议放进 VM 运行）**。
- **5. 后台/异步进度**：侧栏 Pond 实时同步 + 每 Pond 内置 **Kanban 看板**（`todo/in_progress/blocked/done/cancelled`）+ 定时 **Heartbeat** 巡检驱动 Piscis Inbox + 悬浮极简 HUD（工具调用弹 Toast）+ `notify_user` 通知。

#### 15. DeepSeek Super-agent（DSH 原型）
- **官方来源**：[github.com/deepseek-ai/dsh-superagent-prototype](https://github.com/deepseek-ai/dsh-superagent-prototype) / [DeepSeek Harness](https://www.deepseek.com/en/harness/) / 社区架构精读 [LINUX DO #3109398](https://linux.do/t/topic/3109398)
- **1. 组织单元**：对外呈现单一 **Super-agent**（淡化 Session，降低 3–5 会话注意力上限负担），内部为 **Router–Worker 双层架构** + **Triggers**（环境事件）+ **Threads**（连续事件线，如 PR/邮件/IM 话题）+ **Work Items / Tickets** + **Watchdog Session**。注：开源原型面向单个 GitHub 仓库（可选飞书集成）。
- **2. 记忆归属**：无消费者级全局个人记忆库。跨上下文靠 **Inline / Spill** 上下文分页与基于对象 ID 引用图的 **链式召回（Chain of Recall）**（如消息 → Thread ID → Worker → PR Thread ID），Worker 间彼此上下文隔离且不直接横聊。
- **3. 创建主体**：由 **Router** 响应人工请求或环境 Trigger（经程序 Fast Path + 语义 Slow Path 过滤）自动开启 Work Item 与 Worker，并由 Worker 订阅对应 Thread（后续同 Thread 事件 Fast Path 直通 Worker）。
- **4. 本机操作与验收**：架构提出「计算、状态与环境分离」（BYOM 端侧轻量 daemon 执行本地命令）；开源原型在宿主机/独立目录执行代码、跑测试并提 PR 供人验收，但 README 明确警告其为研究原型、**无生产级安全沙箱**，勿直接接个人凭证或生产环境。
- **5. 后台/异步进度**：核心哲学为「注意力预算（Attention Budget）」——默认安静观察、投机执行、非必要不打扰，只在需人介入或交付 PR 时回到原对话回复；配套一个 **Web Panel** 集中显示「需要人类介入」的事项；另有定时驱动的 **Watchdog** 外部控制回路负责异常纠偏与状态问询。

---

### C. 推特（X）热门 Bot 项目补充调研（16–22，含撞名消歧）

#### 16. OpenBot（显著撞名：两大高星主项目 + 4 个小体量候选）
> **撞名说明**：2026 年 GitHub 上有两个近万星级项目均名为 OpenBot，定位截然不同，分别单列如下；另有 `regnull/openbot`（统一收件箱多 Bot）、`satiricalguru/OpenBot`（Playwright+Ollama 桌面端）、`openbot-build`（无界面 API-first 平台）、`npm i -g openbot`（轻量本地 Melony 运行时）四个小体量同名仓库。

##### 16a. CopilotKit / OpenBot（企业级可治理 AI Coworker 工作台）
- **官方来源**：[github.com/CopilotKit/OpenBot](https://github.com/CopilotKit/OpenBot) / [open.bot](https://open.bot)（MIT 应用核心，10k–13.6k+ stars，2026-11 发布 v1.0）
- **1. 组织单元**：**Bots（AI Coworkers）**、Channels / 1:1 对话、**Routines / Goals / Check-ins**、Subagents，提供多套 UI 皮肤（`OpenDuet`、`OpenDots`、`OpenFuse`）及 Slack/Teams/Desktop/Mobile 前端。
- **2. 记忆归属**：按 Bot 与用户作用域管理（由商业授权组件 CopilotKit Intelligence 驱动，`memory.yaml`/`learning.yaml`，Personal 版暂不含记忆）。个人 1:1 Bot 可从本人连接的应用汇总记忆源（`/bots/:id/memory`），团队 Bot 需用户显式授权；支持为敏感 Bot 开启独立容器（可选 gVisor）。组织/团队/私有三级记忆仍在 Roadmap（Issue `#280`）。
- **3. 创建主体**：Bots、Skills（Teach a Bot）与 Routines 由用户或企业管理员创建；运行中支持 Subagents 拆分与 Bot-to-Bot 交接。
- **4. 本机操作与验收**：主打云端/自托管 Docker 与 Kubernetes 沙箱容器（每 Bot 配独立 Chromium 浏览器与文件系统），前置 CEL 策略网关 + 人工审批 + 审计日志；**非用户本机宿主目录直连型工具**（本机目录/代码验收**未核实/非主路径**）。
- **5. 后台/异步进度**：基于 **AG-UI** 协议实时流式推送状态、工具调用与生成式 UI（图表/表单），内置 **Live Screen** 实时观看容器屏幕、审批卡片，以及 `/routines` 统一进度列表（展示 *What it is / Starts / Does / Until*）。

##### 16b. nightly-labs / openbot（本地优先多 CLI 桌面团队工作台）
- **官方来源**：[github.com/nightly-labs/openbot](https://github.com/nightly-labs/openbot) / [openbot.run](https://openbot.run)（PolyForm Noncommercial，~9.1k+ stars）
- **1. 组织单元**：**Persistent Agents / Bots**（团队成员）、**Shared Channels**（含指定 Lead Agent 与单一任务归属）、**FIFO Task Queues**、**Routines**（定时或 Webhook）。
- **2. 记忆归属**：**默认按 Agent 隔离**（每 Agent 独立本地目录、对话史、自动压缩与 `openbot.remember`）；共享频道提供 `Channel.isolated` 开关（开启后记忆仅写入频道级 `channel_remember` 而不改写个人记忆）；跨 Agent 共享文件走 `~/OpenBot/Shared`（带 SHA-256 清单）。
- **3. 创建主体**：Agents、Channels 与 Routines 由用户手动配置；频道内支持 Lead Agent 将子任务委派给其他 Agent 或触发 Reassign。
- **4. 本机操作与验收**：**极强本机执行**（macOS/Windows/Linux），原生驱动本机已装的 Codex、Claude Code、Grok CLI、Gemini、OpenCode、Cursor CLI、Cline、Hermes 等 ACP 工具，并内置持久浏览器与 OS 级 Computer Use（`cua-driver`）；但**默认授权极宽**（`danger-full-access` + `approvalPolicy: never`），缺默认沙箱隔离与统一只读 verify 门禁。
- **5. 后台/异步进度**：Electron 多作者频道流 + 内嵌实时浏览器 + **RoutineChatCard** + 运行中 **Steering（实时插话纠偏）** + 子任务失败行内 `Continue / Reassign` 控件 + 队列清空完成通知（GitHub `#3986` / `#13839` 仍在追踪更细粒度的积压与忙碌状态 UI）。

#### 17. Manus Bot（多义/撞名消歧：Cue by Manus + 官方 `@manus.bot` / 聊天机器人）
> **撞名说明**：推特上提及「Manus Bot」通常指向两个官方形态：① **Cue by Manus**（`cue.im`，随 Manus 2.0 推出的独立个人多 Bot App，最贴合推特多 Bot 讨论语境）；② 官方字面功能 **Mail Manus (`@manus.bot`)**、**Manus in Your Chat**（Slack `@manus`/Telegram/WhatsApp/LINE）与云浏览器爬虫 `manus-bot`。另 GitHub 有开源复刻 `Simpleyyt/ai-manus`、`manus-use/manus-agent` 及无关 NoneBot 学习仓库 `glnshzh/manusbot`。下以 **Cue by Manus** 为主述（官方 `@manus.bot` 与 Manus 2.0 本体见第 7 项）。

- **官方来源**：[Cue by Manus](https://cue.im) / [Manus 官网](https://manus.im)
- **1. 组织单元**：**Cue Agents**（独立身份的个人代理，各自拥有专属邮箱、手机号、限额钱包和云电脑）、**Group Chats**（多 Agent 群聊协作）、**Automations**（定时与事件触发）、**Explore**（本地生活服务任务）。
- **2. 记忆归属**：**以单 Agent 记忆为主，附带官方隐私条款提及的跨 Agent 复用**。产品宣传 **Memory** 与 **Dream** 两项记忆能力，但公开文档极薄——Dream 与 Memory 的具体机制差异、是否有可控记忆查看/编辑界面均 **未核实**。
- **3. 创建主体**：Agent 与 Automations 由用户创建/配置；群聊内多个 Cue Agent 可互传子任务，由用户下达方向与最终拍板。
- **4. 本机操作与验收**：运行在各自的**云电脑工作区**（离线不中断），并接入电话、短信、邮件、外卖/预订与主流 IM（iMessage/WhatsApp/Slack/Telegram/LINE）；**无本机代码仓库执行与开发验收能力**（本机开发归 Manus Studio，见第 7 项）。
- **5. 后台/异步进度**：类似通讯录/微信的聊天界面 + 外部 IM 推送；后台跑完回传优先级摘要（如通话总结），涉及付款、预订或敏感操作时弹出显式确认卡等待用户批准。

#### 18. OpenManus Bot（撞名/误拼消歧：OpenManus vs OpenMausBot）
> **撞名与误拼说明**：`FoundationAgents` 官方**并无**名为 `OpenManusBot` 的仓库。2026 年推特/视频中出现「OpenManusBot / OpenManus Bot」时，实际分指两个项目：① **OpenManus**（`FoundationAgents/OpenManus`，MetaGPT 核心团队开源的通用 Manus 替代框架，~59k stars）；② 把 **`milind-soni/OpenMausBot`**（少一个 `n`，见第 22 项）误拼成了 OpenManusBot。以下列出 **FoundationAgents/OpenManus** 的核实结果：

- **官方来源**：[github.com/FoundationAgents/OpenManus](https://github.com/FoundationAgents/OpenManus)（MIT，Python，~59k stars；衍生 Web 界面如 `YunQiAI/OpenManusWeb`、`sandraschi/openmanus-mcp`）
- **1. 组织单元**：面向开发者的 **Agent / Flow 任务执行器**（CLI 命令行启动单次任务，含 `Manus` 主代理、DataAnalysis Agent、多代理 Flow 编排模式），无原生消费者侧栏「Bot 列表/项目列表」。
- **2. 记忆归属**：**按单次运行/单会话隔离**（框架内会话状态与规划步态），原生框架无跨任务的持久化个人全局记忆系统（社区衍生 fork 如 `ckenkuo/manus-gui` 另加 RAG）。
- **3. 创建主体**：用户通过 CLI 命令或配置文件（`config/config.toml`）手动发起任务；Flow 模式下由规划器自动拆解步骤给子代理。
- **4. 本机操作与验收**：**支持本机执行**（Python 代码执行、本机终端、文件读写，默认通过 Browser Use CLI 3.0 MCP 接管本机 Chrome/Chromium；也支持接 Daytona 云沙箱）；无原生独立只读代码 verify 验收与审批门卫，靠代理自检与人工看输出。
- **5. 后台/异步进度**：原生核心为 CLI 终端流式日志输出（无内置后台定时任务与可视化进度面板；Web 进度需依赖社区衍生项目如 `OpenManusWeb` / `openmanus-mcp`）。

#### 19. DS Bot（DeepSeek 相关：主项目 `Fei-Craft/DS-Bot` + 生态撞名候选）
> **撞名说明**：DeepSeek 官方团队（DeepSeek Harness）**并未推出官方 DS Bot**（官方开源原型为第 15 项 `dsh-superagent-prototype`）。推特上热议的 **DS Bot** 主要指社区最高星的 **`Fei-Craft/DS-Bot`**（原 `Fei2411/DS-Bot`，4.6k+ stars，Apache-2.0）；同生态还有四个撞名/近名 DSH 插件候选：
> - `omdsh-dev/dsh-bot`（原生多 Bot 聊天/群聊/审批插件）
> - `wqty123/dsh-bot`（常驻代理实体，`.md` 记忆树 + 任务队列 + 审批门）
> - `BotHarness/DeepSeekBot`（npm `deepseekbot`，MIT，强调 Git Memory 与 PersonaBot 市场）
> - `rlaope/deepseek-bot`（单一常驻代理跨终端/Slack/Discord/Telegram 记忆网关）
> 以下以主项目 **`Fei-Craft/DS-Bot`** 回答 5 问：

- **官方来源**：[github.com/Fei-Craft/DS-Bot](https://github.com/Fei-Craft/DS-Bot)
- **1. 组织单元**：**Persistent Bots**（默认含一个总管型 **Chief / Main Bot** + 多个自定义角色 Bot）、**Group Chats**（配 Admin Bot、群任务板与共享 Todo）、**Tasks**（异步后台任务）、**Scheduled Tasks**（定时任务）及 **Side Chat (`/side`)**。
- **2. 记忆归属**：**每 Bot 独立 + 群聊共享**。每个 Bot 有独立人设、模型、浏览器分区与 `MEMORY.md`（带 `journal.jsonl` 变更日志，可在面板编辑/撤销/整理）；群聊有共享 `<home>/memory/groups/<roomId>/MEMORY.md`；标记为 **Private** 的 Bot 严格隔离记忆、会话与目录，对外共享需人工审批。后台由 Context Steward 负责上下文压缩交接。
- **3. 创建主体**：用户可手动建 Bot、群聊与定时任务；**主 Bot（Chief）也可自动创建和配置其他 Bot**；慢 shell 命令或执行中收到新消息时，系统会自动把任务推入后台，Bot 亦可自主派生后台任务。
- **4. 本机操作与验收**：**强本机支持**（独立桌面端支持 Windows/macOS/Linux + 端到端加密 Android 端 + 微信/飞书/钉钉/企微/QQ/Telegram 等 IM 审批）。支持按 Bot 设权限（Read only / Workspace / Full access）、Computer Use 人工接管、封装本机外部编码 CLI（Claude Code、Codex、Devin CLI、Cursor、Gemini、Grok、OpenCode 等），群聊内带**每成员改文件列表、行内 Diff 审查及「未校验声明」核查标记**。
- **5. 后台/异步进度**：非常成熟——**Header Island（顶部灵动岛）** 实时看进度/回审批/发追问/强停、**Tasks 标签页** 看完整回放、行内交互进度卡片（`show_view`）、不打断运行的 **`/side` 侧栏问询**、集中「Needs you」待办角标与可调过程可见度（关闭/仅思考/完整工具调用）。

#### 20. Grok Bot（SpaceXSI / 原 xAI 官方）
- **官方来源**：[x.ai/bot](https://x.ai/bot) / [docs.x.ai](https://docs.x.ai)（闭源商业产品，2026-08-11 公测，2026-11-11 发布 v1.0；区别于开源终端 CLI `xai-org/grok-build`）
- **1. 组织单元**：**Named Persistent Bots**（24/7 常驻 AI 队友）、1:1 对话与 **Multi-Bot 群聊**（v1.0 新增跨 Slack/Teams/Zoom/Meet 的 **Team Bots**）、**Skills**（可复用流程，支持演示录制 *Teach a task*）、**Routines**（定时/事件触发规则，每次运行开独立线程）。
- **2. 记忆归属**：**对话记忆按 Bot 隔离，但底层云电脑文件系统共享**。官方明确记忆归属每个独立 Bot（仅跨 Bot 共享姓名/时区等基础资料）；但同一账号所有个人 Bot 共用一台持久云虚拟机（`/workspace`、浏览器 Cookie、CLI 凭证互通，官方明示不同 Bot 之间**不构成安全边界**）。Team Bots 沉淀共享团队记忆，同时隔离各成员私聊与 OAuth 登录态。
- **3. 创建主体**：Bots、Skills 与 Routines 由用户手动创建、通过对话保存或导入公开模板（`x.ai/bot` 分享页）；Routines 可由时间或 Slack/Webhook/GitHub PR/专属邮箱事件自动触发独立运行线程。
- **4. 本机操作与验收**：默认运行在 Cursor 托管的云电脑；**桌面端支持可选开启本机执行**（`Settings → Computer → Execution on local computer`，分 `Ask every time` 默认 / `Always allow` / `Never allow` 三档，偏向本机 Shell 命令执行而非完整沙箱，企业版支持管理员设权限上限）。无专门代码只读 verify 验收机制（**未核实**）。
- **5. 后台/异步进度**：每个 Bot 拥有独立云屏幕，支持实时观看与敏感步骤人工接管；Routines 关机不断电（账号限 300 次/小时），每次运行在独立子线程产出结果并推送至桌面端/App/Slack/X。

#### 21. OpenGrokBot（显著撞名/更名潮：4 个主要开源替代品）
> **撞名说明**：因 Grok Bot 闭源且锁定模型路由，2026 下半年涌现了一批以「OpenGrokBot」为名的开源克隆，其中多款后续更名以避商标冲突：
> - **候选 A**：`milind-soni/OpenMausBot`（原名 OpenGrokBot / MausBot，现最高星 ~26.7k，详见第 22 项）；
> - **候选 B**：`wolfqing/OpenSuperBot`（原名 OpenGrokBot，MIT，自托管每队友独立本地浏览器配置/文件夹或 Docker 容器）；
> - **候选 C**：`Z4YT0N/OpenGrokBot`（MIT，Node.js/Electron 本地群聊多员工平台）；
> - **候选 D**：`ishandutta2007/open-grokbot`（MIT，Docker-in-Docker + Ubuntu 24.04 + Playwright + Redis + MinIO）。
> 下按仍保留 `OpenGrokBot` / `open-grokbot` 命名及 `OpenSuperBot` 的共性与差异汇总 5 问（候选 A 见第 22 项）：

- **官方来源**：[github.com/wolfqing/OpenSuperBot](https://github.com/wolfqing/OpenSuperBot) / [github.com/Z4YT0N/OpenGrokBot](https://github.com/Z4YT0N/OpenGrokBot) / [github.com/ishandutta2007/open-grokbot](https://github.com/ishandutta2007/open-grokbot)
- **1. 组织单元**：均复刻 Grok Bot 的 **多角色 Bots（AI 员工/队友）+ 1:1 / 多人设群聊房间** 模式（`OpenSuperBot` 强调 Bot-to-Bot 交接）。
- **2. 记忆归属**：**按 Bot 隔离**（`OpenSuperBot` 为每名队友分配独立电脑/目录与持久记忆；`Z4YT0N/OpenGrokBot` 与 `ishandutta2007/open-grokbot` 跨 Bot 全局记忆机制**未核实**）。
- **3. 创建主体**：由用户在桌面/Web 端手动创建与配置 Bot 角色、模型和连接器。
- **4. 本机操作与验收**：**均支持本机或自托管执行**——`Z4YT0N/OpenGrokBot` 本地直连 Claude Code SDK、ChatGPT/Codex、Gemini 与 Ollama；`OpenSuperBot` 支持本地目录/浏览器配置或 Docker 隔离；`open-grokbot` 跑在本地/自托管 Docker-in-Docker 无头浏览器沙箱。独立代码只读 verify 验收机制**未核实**。
- **5. 后台/异步进度**：以聊天流、群聊消息与浏览器/沙箱执行回显为主；是否有独立进度看板或定时调度细节，除 `open-grokbot` 演示学习外其余 **未核实**。

#### 22. OpenMausBot（又名 MausBot，原名 OpenGrokBot）
> **消歧注**：常被媒体误拼为「OpenManusBot」，但官方明确声明与 Manus、OpenManus、xAI、OpenAI、Meta 均无隶属关系。

- **官方来源**：[github.com/milind-soni/OpenMausBot](https://github.com/milind-soni/OpenMausBot) / [memory.md](https://github.com/milind-soni/OpenMausBot/blob/main/docs/memory.md) / [openmausbot-teams](https://github.com/milind-soni/openmausbot-teams)（Apache-2.0，~26.7k stars，Electron 桌面端支持 macOS/Windows/Ubuntu）
- **1. 组织单元**：侧栏 **Bot 通讯录**（每 Bot 独立人设/模型/工具/算力环境）、**Rooms（多 Bot 群聊房间，带共享目录与指令）**、**Schedules / Webhooks**、**Skills / Saved Steps**、**Team Playbooks**（一键导入整队 Bot 模板）。
- **2. 记忆归属**：**严格按 Bot 隔离的本地 Markdown 文件**（`~/.openmausbot/workspaces/<botId>/` 下 `MEMORY.md`、`memory/<topic>.md`、`memory/archive.md` 及每日 `log/YYYY-MM-DD.md`），含上下文预算条、变更日志撤销、凭据自动脱敏与 `0600` 权限；支持 `autoRecall`（默认开）和 `roomMemoryCapture`（默认关，捕获群聊内容进该 Bot 记忆）。无跨 Bot 统一全局主脑记忆。
- **3. 创建主体**：Bot、房间、定时规则由用户手动创建或导入 `openmausbot-teams` 模板（导入的定时任务默认暂停，防失控）；房间内支持 Bot-to-Bot 任务交接与并行执行（`parallelRoomJobs`）。
- **4. 本机操作与验收**：**强本机支持**。本地 Node.js Harness（`127.0.0.1:8799`）包裹已登录的 `claude`（Claude Code）、`codex`、`grok`、ACP 引擎及 Ollama/LM Studio；算力环境可按 Bot 四选一（无电脑 / 独立 Local VM / 云 Linux 桌面 / 本机宿主控制），并配 **Permission Broker** 拦截敏感动作人工审批；无内置统一代码只读 verify 验收契约（**未核实**），且宿主机休眠即停跑。
- **5. 后台/异步进度**：消息式界面 + 多 Bot 房间并行线程进度 + 权限审批弹窗 + 定时/Webhook 触发记录；单台 Local VM 同时只能被一个 Bot 独占，易在视觉任务上排队阻塞。

---

## 三、22 产品横向对比总表

| # | 产品 | 核心组织单元 | 记忆归属 | 单元创建主体 | 本机操作与验收 | 后台/异步进度展示 |
|---|---|---|---|---|---|---|
| 1 | **ChatGPT** | Chat / GPTs / Projects / Tasks | 全局共享；GPTs 无记忆；Projects 可选隔离 | 用户建；定时任务可对话建 | Agent 云端；Work 桌面可授权本地（verify 未核实） | 侧栏 `Scheduled` + 对话实时步骤与接管 |
| 2 | **Claude** | Chat / Projects / Routines / Claude Code Subagents | Project 隔离+可选连账号记忆；Subagent 独立窗口 | 用户建配置；运行中自动调 Subagent | Web 云端为主；Claude Code 强本机+测试验收 | `/tasks`、Agent 视图、Routines 历史、桌面运行记录 |
| 3 | **Gemini Gems→Skills** | Chat / Gems（正迁 Skills）/ Schedules | Gems 无历史记忆；Skills 共享全局记忆 | 用户手动建；定时可对话建 | 云端+Workspace（桌面本机未核实/不支持） | `Scheduled` 栏 + 任务状态图标 + 顶部进度胶囊 |
| 4 | **Poe** | Bots + 线程 | 全局记忆仅限官方 Bot，自建 Bot 不生效 | 用户手动创建 | 聊天端无；`poe-code` CLI 桥接本地编码 Agent | 无定时看板；手机推送/网页提示音 |
| 5 | **Coze / 扣子** | 国内：Bot/App/工作流/日程；国际：Agent/Workflow | 国内：支持跨 Bot 共享记忆库；国际：长记忆已下线 | 手动建；国内 App 可动态建定时 | 云端为主（接入 OpenClaw 例外） | 国内：日程/应用触发推送；国际：异步已下线 |
| 6 | **Dify** | Apps（Workflow/Chatflow/Agent） | 按 App 与单会话隔离 | 开发者手动创建 | 服务端容器部署，非个人本机助手 | Workflow Logs（Schedule 状态/耗时/Trace） |
| 7 | **Manus (2.0)** | Tasks / Projects / Automations | Project 级复用；Task 靠文件系统（跨项目全局未核实） | 手动建 Project；事件/定时自动建 Task | **Manus Studio 支持本机目录/终端/浏览器**（verify 未核实） | 任务列表 + 实时工作区（支持手机监控插话） |
| 8 | **Muse (Meta)** | 唯一 Main Chat + Side Chats + Upcoming | **全局共享 Active Memory** | Side Chat 手动/IG DM 建；定时可口头建 | 云 VM + **macOS 本机（Sentinel 审批）**；无 Win | 后台持续推进 + 系统通知 + `Upcoming` 列表 |
| 9 | **Nuphos** | Bots / Tasks / Channels / Inbox | **跨团队跨 Agent 全局共享记忆** | 手动配 Bot；Trigger/Agent 自动派 Task | **跨平台本机+远程 ACP 编码**，写操作强制审批 | 侧栏分列 Bots/Tasks + 分屏 Dock + **Inbox** |
| 10 | **OpenClaw** | Agents / Sessions / Sub-agents / Automations | **默认按 Agent 隔离**（含 Dreaming） | 手动建 Agent；对话可建 Automation | **强本机文件/Shell/ACP**（无强制 verify） | Progress Cards + Details 侧栏 + Session Dashboards |
| 11 | **Hermes Agent** | Profiles / Sessions / 共享 Kanban / Cron | **按 Profile 隔离**，共享本地 `kanban.db` | 手动建 Profile；Orchestrator 自动建看板任务 | **强本机终端/文件** + 90% 预算契约自检 | Web Dashboard + **多泳道 Kanban** + WebSocket 推送 |
| 12 | **Letta** | Persistent Agents / Shared Memory Repos | **按 Agent 独立 Git MemFS**（可挂共享库） | 手动建 Agent；主 Agent 派生子代理 | **Letta Code CLI + BYOM 本机执行**（verify 未核实） | Web/CLI 流式输出；Dreaming 静默后台（看板未核实） |
| 13 | **Lody** | Sessions / Projects / Agent Roles / Outline | **账号级全局（EverMe）+ 角色绑定（Nowledge）** | 手动配项目；**父 Agent 可自主建/控子 Session** | **强本机 daemon + worktree + Diff/PR/CI 验收** | Status View（Focus/Later/Settled）+ **iOS 灵动岛** |
| 14 | **OpenPiscis** | 单主脑 Piscis + Pond + 多 Koi + Fish | **每 Koi 独立记忆** + 同 Pond 共享 `kb/` | **AI 主脑主动建 Pond / 招 Koi / 派 Fish** | **强 Win 本机+IDE+UI 自动化**（弱沙箱，建议进 VM） | 侧栏 Pond + **Pond Kanban** + Heartbeat + 悬浮 HUD |
| 15 | **DeepSeek Super-agent** | 单一 Super-agent（内含 Router/Worker/Thread） | 无个人全局记忆库；靠 Inline/Spill + 链式召回 | **Router 响应事件/请求自动开 Work Item & Worker** | 本地/BYOM 执行提 PR；原型**无安全沙箱** | 「注意力预算」少打扰 + **Web 需人介入面板** + Watchdog |
| 16a | **OpenBot (`CopilotKit`)** | Bots / Channels / Routines & Goals / Subagents | 按 Bot+用户作用域（需商业 Intelligence；独立容器隔离） | 用户/管理员建；支持子代理与 Bot 交接 | 云/K8s 独立容器+Chromium+CEL 治理（非本机直连） | AG-UI 实时流 + **Live Screen** + 统一 Routines/Goals 页 |
| 16b | **OpenBot (`nightly-labs`)** | Persistent Bots / Shared Channels / FIFO 队列 | **按 Agent 隔离**（频道可选隔离写）；共享目录传文件 | 用户建；频道 Lead 可委派/转派 | **强本机多 CLI + Computer Use**（`danger-full-access` 无沙箱） | 频道流 + 实时浏览器 + **运行中 Steering** + Routine 卡 |
| 17 | **Manus Bot (`Cue`)** | 独立身份 Cue Agents / 群聊 / Automations | 单 Agent 记忆 + Memory/Dream（跨代理与编辑机制未核实） | 用户建；群聊多 Agent 互传子任务 | 各自独立**云电脑**+邮箱/电话/钱包（无本机代码验收） | 通讯录/IM 风格聊天 + 摘要汇报 + 付款确认卡 |
| 18 | **OpenManus** | CLI 单次任务 Agent / 多代理 Flow | **单次运行隔离**（原生无持久全局记忆） | 用户 CLI 发起；Flow 自动拆步 | **本机代码/终端 + Browser Use 本机 Chrome**（无 verify 门禁） | CLI 终端流式输出（Web 进度需社区衍生版） |
| 19 | **DS Bot (`Fei-Craft`)** | Chief+多 Bots / 群聊任务板 / 后台 Tasks / `/side` | **每 Bot 独立 + 群共享 `MEMORY.md`**（支持 Private 隔离） | 用户建；**Chief Bot 可建其他 Bot**；慢命令自动进后台 | **强本机多 CLI + Computer Use + 群行内 Diff/核查标记** | **顶部灵动岛** + Tasks 回放页 + `show_view` 进度卡 + `/side` |
| 20 | **Grok Bot (xAI)** | Named Bots / 群聊 / Team Bots / Skills & Routines | **对话记忆按 Bot 隔离**；同账号共享一台云电脑文件 | 用户建/录 Skill；事件/定时触发独立 Routine 线程 | 默认云电脑；桌面端**可选开本机 Shell**（Ask/Always/Never） | 每 Bot 独立云屏幕可接管 + Routine 独立子线程 |
| 21 | **OpenGrokBot 诸分支** | 多角色 Bots / 群聊房间 | **按 Bot 隔离**（部分分支细节未核实） | 用户手动建 Bot 与模型配置 | 支持本机 CLI（Z4YT0N）或本地目录/Docker 沙箱（OpenSuperBot） | 聊天流与执行回显（独立进度看板未核实） |
| 22 | **OpenMausBot** | Bot 通讯录 / Rooms / Schedules / Team Playbooks | **严格按 Bot 隔离本地 `.md` 文件**（自动脱敏+预算条） | 用户建或一键导入团队模板；支持房间内 Bot 交接 | **强本机多 CLI + 4 档算力（含 Local VM/宿主控制）+ 审批代理** | 房间并行线程 + 权限审批弹窗（单 VM 视觉任务会排队） |

---

## 四、专题结论

### (a) 「侧栏放事项、单一 R、共享记忆、AI 提议事项」这种组合，有没有现成产品已经在做？

**结论：在全部 22 个调研对象中，暂无完整实现该四要素组合的成熟产品。** 接近者各缺关键一环：

| 最接近的产品 | 吻合的部分 | 缺失或相反的关键部分 |
|---|---|---|
| **Meta Muse** | 单一主聊、全局共享 Active Memory、侧边线程 | Side Chats 需用户手动建而非 AI 提议事项；无 Windows 本机开发与确定性代码验收体系 |
| **OpenPiscis** | 唯一面向用户的主脑（Piscis）、**AI 主动建项目 Pond**、侧栏 Pond 列表、Windows Tauri 端 | 底层引入了**独立记忆的多 Koi 群聊协作**（非单一记忆 + 0-Token 档案袋），且无强沙箱（官方建议进 VM） |
| **DeepSeek Super-agent** | 单一对外 Super-agent、Router–Worker 分层、事件驱动、注意力预算 | 面向单仓库团队开发的研究原型；无个人全局长期记忆、无消费者级侧栏事项 UI、无安全沙箱 |
| **Fei-Craft/DS-Bot** | Chief 总管可建子角色、本机多 CLI、群内 Diff 审查、极佳的异步进度 UI（灵动岛+`/side`） | 依然是**多 Bot 通讯录 + 多 `MEMORY.md` 隔离 + 群聊**范式，用户仍需管理一队 Bot |
| **ChatGPT / Claude Projects** | 支持与全局账号记忆联动、侧栏项目容器 | 必须由用户手动建 Project；AI 不主动提议建事项；缺本机日常+编码统一总管 |
| **Grok Bot / OpenMausBot / OpenBot / Cue** | 强执行（云电脑或本机多 CLI）、定时与事件驱动、审批流 | 全员走**多 Bot 人设 + 记忆按 Bot 割裂 + 群聊横聊**路线，正是用户想摆脱的认知负担 |

### (b) Lavender 真正的差异点可能在哪？

对比 22 个产品——尤其是刚刚挤成红海的 **Grok Bot / OpenMausBot / OpenBot / DS-Bot / Cue** 多 Bot 赛道——Lavender 真正能立住、且不与巨头和万星开源项目正面撞车的差异点有四条：

1. **反红海定位：「一个 R + 一份全局记忆 + 禁止后台横聊」的低熵体验**  
   市面几乎所有热门新秀（Grok Bot、OpenMausBot、OpenBot、DS-Bot、OpenClaw、Hermes、Cue）都把用户推向「招一队 AI 员工、维护多份人设与 `MEMORY.md`、看它们在群里互相 @」的重管理模式。Lavender 反其道而行之：**界面彻底去人设、去 Bot 列表、去后台自由群聊**，只保留单一总管 R 与全局记忆，把并发、派工与重试藏在底层。

2. **组织单元升级：侧栏放「事项（日常）+ 开发线程（编码）」而非「Bot 联系人」，并由 R 主动提议与托管生命周期**  
   用户脑子里装的是「我正在推进的几件事」，而不是「该找 3 号 Bot 还是 5 号 Bot」。把「事项」做成全局记忆上的 0-Token 视图（在事项里说话仍是找 R），由 R 在对话复现并产生实质产物/定时活时**主动提议建立**，再通过热 → 温 → 冷三档自动瘦身，既避开了 Projects/Bot 的手动维护负担，也避免了主聊无限滚动变黑盒。

3. **把「Windows 本机安全、防丢与凭证据验收」做成一等架构，而非事后免责声明**  
   调研暴露出本机开源 Agent 的普遍软肋：`nightly-labs/openbot` 默认 `danger-full-access`、OpenPiscis 建议放进 VM、DeepSeek 原型明示无沙箱、Grok Bot 共享云电脑不构隔离、OpenMausBot 单 Local VM 容易排队。Lavender 把 **Windows 11 原生 Low-IL + Job Object 沙箱、草稿格/`shared/` 读写分离、不可变 `Mandate`、只读 `verify` + 写审分离验收、冷拆前 `warm_unmerged` 防丢检查** 做进核心契约，是面向真实日常+开发主机最稀缺的工程护城河。

4. **「原话逐字核对 + 夜间 Dreaming」的可信单一记忆 + 可插拔外部 CLI 复用订阅**  
   不同于多数产品直接把模型幻觉或 Worker 脏输出追加进 `MEMORY.md` 导致记忆漂移，Lavender 限制 Dreaming 只读聊天原话与 `user_typed` 事件、`PROFILE.md` 逐字核对原话，同时在编码侧沿用类似 Lody / OpenMausBot / DS-Bot 已被验证的**复用用户已有 CLI 订阅**思路（直聊线程 + R 凭证据验收），把「日常 PA」与「本地开发总管」真正收拢到一个低心智负担的桌面客户端里。

---

*补充说明：本报告中各产品细节以 2026-11-27 前可查证的官方网页、官方文档与开源仓库 README/Docs 为准；如后续具体采用某一竞品的交互形态（例如 DS-Bot 的顶部灵动岛与 `/side` 问询、Lody 的 Focus/Later/Settled 分栏），可针对该单品源码做专项 UI 拆解。*
