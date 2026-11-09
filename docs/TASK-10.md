# TASK-10：TASK-09 收尾

2026-11-09。完成后代状态生命周期测试的同步修复、Inbox 记忆展示与撤销，以及 Claude/pi 的任务内状态准备和 opt-in E2E 测试。本轮真实 Codex、Claude、pi 调用均为 **0 次**，包括未运行 version/help。

## 后代测试改为握手

`tests/test_rv8.py::test_codex_state_lives_until_descendant_report_and_job_drain`
原来让后代执行 12 次、每次休眠 80 ms，测试必须在约 0.96 秒内观察到父退出且后代仍存活；同时 0.3 秒的退出空闲宽限可能在满负载调度延迟时提前杀死后代。

现在父进程等待后代写入 `descendant-started` 才退出，后代持续读写认证状态并输出心跳，等待测试写入 `release-descendant`。测试先确认父退出码为 0、Job 仍有活跃进程、状态仍存在且清理未发生，再放行后代；后代再次读写状态，发送最终报告后退出。保留最终报告内容、Job 活跃进程归零后才清理、临时状态最终消失的断言。

启动观察上限 45 秒、后代握手上限 60 秒、退出空闲宽限及最终等待均为 30 秒。这些超时只负责检测卡死，测试阶段之间的顺序由握手决定；生产超时不变。

## Inbox 展示和撤销

Inbox 列表新增「记忆变更」，展示现有 `GET /inbox` 的 `memory_changes`：整理完成及变更文件、整理失败原因、档案更新和撤销记录。档案事件可展开查看完整的变更前后内容；保留现有任务选择和详情视图。

每个档案更新事件都有「撤销」按钮，仅 `profile_revert_event_id` 对应的条目可操作。沿用 `api.ts` 的 `revertProfile(event.id)`，发送 `POST /memory/profile/revert` 和该条目的 `event_id`。请求期间禁用按钮并阻止重复提交；成功后立即显示「已撤销」、禁用该条目并刷新列表；失败在原条目显示原因，刷新可撤销目标，允许仍有效的条目重试。服务端撤销事件也决定按钮状态，因此重新进入视图仍会禁用已撤销条目。成功刷新失败不会把已成功的撤销重新标为可操作。

沿用现有组件样式与请求层，无新依赖、无数据库迁移或 API 契约变更。

## Claude/pi 的认证路径与最小种子

核查的是公开发行包源码，未读取真实用户认证文件：

- [Claude Code 2.1.81 的 npm 元数据](https://registry.npmjs.org/@anthropic-ai/claude-code/2.1.81)：发行包 `cli.js` 中 `d1` 决定 `CLAUDE_CONFIG_DIR` 或 `~/.claude`；`NH8` 在该目录定位 `.credentials.json`；`_D` 优先读取旧 `.config.json`，否则读取 `CLAUDE_CONFIG_DIR/.claude.json`，未设置目录时为 `~/.claude.json`。自定义 OAuth URL 使用 `.claude-custom-oauth.json`。
- [pi 0.84.4 的 npm 元数据](https://registry.npmjs.org/@earendil-works/pi-coding-agent/0.84.4)：实际发行包为 `@earendil-works/pi-coding-agent`。`dist/config.js::getAgentDir` 使用 `PI_CODING_AGENT_DIR`，默认 `~/.pi/agent`；`core/auth-storage.js` 在该目录读写 `auth.json` 并创建锁，OAuth 刷新也需要可写副本。模型及设置分别来自 `models.json`、`settings.json`。

`worker/cli_state.py` 与 Codex helper 一样，以绝对脚本路径和 `python -I` 在 **Low IL Job 内**执行，全部状态写入任务的 `.lavender-cli-tmp/<cli>`。源目录只读，不修改其标签或 ACL。

| CLI | 源目录优先级 | 写入任务临时目录的内容 |
| --- | --- | --- |
| Claude | `LAVENDER_CLAUDE_SEED_HOME` → `CLAUDE_CONFIG_DIR` → `~/.claude` | `.credentials.json` 仅保留 `claudeAiOauth`；主配置仅保留 `primaryApiKey`、`oauthAccount`、`customApiKeyResponses`；`settings.json` 仅保留 `model` 和必要的认证、端点、模型环境变量 |
| pi | `LAVENDER_PI_SEED_HOME` → `PI_CODING_AGENT_DIR` → `~/.pi/agent` | 存在时复制 `auth.json`、`models.json`；`settings.json` 仅保留 `defaultProvider`、`defaultModel`、`defaultThinkingLevel` |

Claude 的设置环境变量白名单为 `ANTHROPIC_API_KEY`、`ANTHROPIC_AUTH_TOKEN`、`ANTHROPIC_BASE_URL`、`ANTHROPIC_MODEL`、`ANTHROPIC_SMALL_FAST_MODEL`、`ANTHROPIC_DEFAULT_HAIKU_MODEL`、`ANTHROPIC_DEFAULT_SONNET_MODEL`、`ANTHROPIC_DEFAULT_OPUS_MODEL`、`CLAUDE_CODE_OAUTH_TOKEN`。继承的进程环境继续可用。显式 Claude seed 的主配置放在 seed 内的 `.claude.json`（或优先级更高的 `.config.json`）；只有默认源目录从用户主目录读取主配置。

不复制会话、缓存、插件、扩展、技能、MCP、hooks 或包安装列表。依赖 `apiKeyHelper`、云认证脚本等额外用户设置的配置，需要先准备上述受支持的文件或环境认证；这些脚本不随 seed 迁移。pi 的 provider 配置及 auth 文件保留原义，包括其引用的环境变量或命令；使用自有最小 seed 可明确限定运行所需配置。

CLI 子进程的 `CLAUDE_CONFIG_DIR` 或 `PI_CODING_AGENT_DIR` 指向新目录；Claude 的 `CLAUDE_CODE_TMPDIR` 指向任务临时目录。通用 `TEMP/TMP/TMPDIR` 仍由既有沙箱设置。Windows 沙箱下的内置 Claude 命令追加 `--permission-mode acceptEdits`，使非交互文件编辑可完成；显式 argv 覆盖不追加。关闭沙箱或非 Windows 时保留原命令和配置目录行为。

helper 不自行清理，以保留父退出后后代仍需使用的状态。适配器在沙箱握手成功且 Job 排空后复用 `cleanup_cli_state`；核心在超时、取消和强杀适配器后兜底。既有内部路径过滤继续防止状态进入成果、快照和失败归档。清理失败时沿用现有诊断与安全边界，不能把失败当成已清理。种子格式或访问错误只输出固定诊断，不回显文件内容。

## Opt-in E2E

新增 `tests/test_claude_e2e.py`、`tests/test_pi_e2e.py`，共享 `tests/cli_e2e.py`：

- 分别且仅在 `LAVENDER_E2E_CLAUDE=1`、`LAVENDER_E2E_PI=1` 时执行；默认跳过。
- 使用自有 `%TEMP%\lavender-<cli>-e2e-*` 数据库和工作区，经过真实 `create_worker_task`、Scheduler、WorkerRunner、外部适配器及 Windows Low IL + Job 路径。
- 强制沙箱、清除 argv 覆盖、自动重试为 0，单次任务预算 120 秒，外层等待 150 秒；目标是通过文件工具写入 `hello.txt`，内容精确为 `hi`。
- 先用同一沙箱路径下的 Python 探针检查任务外自有 Medium 文件不可修改、越界文件不可创建；再运行真实 CLI。检查唯一 Run、Task completed / Run delivered、精确文件字节、结果包含该产物、哨兵不变及临时状态删除。
- 开启后平台不支持、CLI/认证缺失、超时、任务失败或断言失败均为失败，无运行时 skip，也无失败转成功逻辑。
- `smoke.json` 仅记录路径、ID、状态、计数和布尔结果，不写入 CLI 输出、成果内容或凭据；核心仍使用既有脱敏日志路径。

本轮没有执行这些真实 E2E；实际登录、模型调用和 OAuth 刷新兼容性仍待显式启用后验证。以后需运行时，先将对应 `LAVENDER_CLAUDE_SEED_HOME` / `LAVENDER_PI_SEED_HOME` 指向自有最小 seed，再设置相应 opt-in 变量，单独选择对应测试文件。每个测试最多启动一次真实 CLI，可能产生模型费用。

## 验证记录

| 检查 | 结果 |
| --- | --- |
| 定向 pytest：TASK-10、rv8、两个新 E2E 文件 | **38 passed, 2 skipped**，6.39 秒 |
| 完整 pytest，第 1 轮 | **413 passed, 3 skipped**，113.57 秒 |
| 完整 pytest，第 2 轮 | **413 passed, 3 skipped**，109.15 秒 |
| 客户端 `npm run typecheck` | 通过 |
| 客户端 `npm run build` | 通过 |
| Edge 无头浏览器检查实际 build | 通过：列表、前后内容、精确 event ID、409 反馈及重试、请求中防重复、成功禁用、上一个变更可撤销、任务导航、空列表 |

完整套件的 3 个跳过均为 Codex/Claude/pi opt-in smoke。新 helper 回归只使用虚构认证和 Python stub，覆盖源路径优先级、最小配置字段、显式 argv 保持、错误隐私、真实 Low IL 下源文件不可写以及成功/非零退出后的状态删除。浏览器使用注入的 API fixture，没有调用真实核心撤销接口；已查看操作前后截图。

两轮完整套件命令均为：

```powershell
$env:UV_CACHE_DIR = 'D:\Lavender\.uv-cache'
$env:UV_OFFLINE = '1'
$env:LAVENDER_E2E_CODEX = '0'
$env:LAVENDER_E2E_CLAUDE = '0'
$env:LAVENDER_E2E_PI = '0'
$testRoot = Join-Path $env:TEMP ('lavender-task10-full-' + [guid]::NewGuid().ToString('N'))
uv run pytest -q -p no:cacheprovider -W ignore --basetemp=$testRoot
```

第 1 轮目录：`%TEMP%\lavender-task10-full1-65fc055202074633b8f9dca4a647b9ef`。
第 2 轮目录：`%TEMP%\lavender-task10-full2-0368ecba96fc45c8a19c5a2b9c5f8f37`。
浏览器脚本及截图：`%TEMP%\lavender-task10-visual-691cfe7254264a3ca513871d0e2ab25d`。

所有新增写入位于 `D:\Lavender` 或本轮自有 `%TEMP%` 目录。未修改系统设置、注册表、用户、服务、防火墙或全局 ACL；未对本仓库执行 commit/push。
