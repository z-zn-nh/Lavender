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
- V5-5b 遗留：侧栏「新建线程」仍固定使用 Pi，Claude 线程暂由 Core API 创建。
- V5-5b 已知限制：Claude Read 审批复验与 CLI 自行打开路径之间存在 TOCTOU；登记目录可被并发修改时，审批不保证实际读取的是批准对象。彻底解决需由 Core 代理读取。
- V5-5a：Codex app-server 已接入 Core thread Run/approval lifecycle，fake stdio 测试覆盖提交、审批/拒绝、断连恢复与异常退出。
- V5-5c：Gemini CLI ACP 线程适配器已实现；假 ACP 子进程覆盖 session new/load、提交栅栏、审批、取消/断连/认证失败及 Windows Node 入口解析。真实账号冒烟待用户确认登录后进行，不在实现中登录或刷新。
- V5-5c 已知限制：未做真实账号/网络冒烟；Gemini CLI ACP 版本差异、真实认证失败文案及 Windows 实际 sandbox 效果仍待用户确认登录后实机验证。Gemini 线程始终启动 `--sandbox --approval-mode default`，未提供 opt-out。
- V5-5a/5b/5c 已有 Core API 创建线程；侧栏「新建线程」接入仍遗留。
- V5-4b/4c：复审-10 通过，2026-11-30 收尾（HEAD 0fabc6c6）。
- 下一阶段：待定。建议优先回复层（何时说话、多条消息、语气）与客户端可见可改的记忆。
