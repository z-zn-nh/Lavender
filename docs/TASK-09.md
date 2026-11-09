# TASK-09：真实 CLI 沙箱集成

2026-11-09。初版通过本机只读 version/help 核实参数；真实 Codex 共运行 **2 次**，第二次成功。rv7 修复没有新增真实 CLI 调用，下面的 smoke 证据保留为初版记录。

## CLI 版本与默认 argv

| CLI | 精确版本 | 默认命令 |
| --- | --- | --- |
| Codex | `codex-cli 0.167.0` | `codex exec --skip-git-repo-check --ephemeral --color never --disable remote_plugin --disable skill_mcp_dependency_install -` |
| Claude | `2.1.81 (Claude Code)` | `claude -p --input-format text --output-format text --no-session-persistence` |
| pi | `0.84.4` | `pi -p --mode text --no-session` |

核查命令：`codex --version`、`codex exec --help`、`claude --version`、`claude --help`、`pi --version`、`pi --help`。三者均已安装；Codex/pi 由 PATH 上的 Node `.CMD` shim 启动，Claude 为 `.EXE`。提示词通过 stdin 输入；Codex 的 `-` 明确选择 stdin。Claude/pi 的非交互与文本输出参数已核实，认证和真实模型运行未验证。

Windows 且 Lavender 沙箱开启时，内置 Codex argv 在末尾 `-` 前追加 `--dangerously-bypass-approvals-and-sandbox`：由 Lavender 的 Low IL + Job Object 提供外层约束，避免 Codex 再配置自己的 Windows 沙箱。关闭沙箱或 POSIX 时不追加；`LAVENDER_EXTERNAL_CLIS` 的显式 argv 覆盖也不自动追加。rv7 使用独立的配置来源标志；即使显式 argv 与默认列表完全相同，也不会追加 bypass。

## Codex 状态目录与回滚

`worker/codex_state.py` 在 **Low IL 内**、以 `python -I` 和绝对脚本路径运行，将 `config.toml` 和存在时的 `auth.json` 复制到任务的 `.lavender-cli-tmp/codex`，再为 CLI 子进程设置 `CODEX_HOME`。种子目录依次取 `LAVENDER_CODEX_SEED_HOME`、继承的 `CODEX_HOME`、`~/.codex`。不会复制会话、缓存、技能，也不修改或降低源目录的完整性标签。复制失败即明确失败。

此次 smoke 仅从用户 config 提取必要模型/provider 配置到自有临时 seed，保留原模型 `gpt-6-astra`，使用 low reasoning；没有读取用户 auth 文件，没有输出凭据。测试使用该 seed，未依赖整份用户插件/MCP 配置。

rv7 将 `.lavender-cli-tmp` 定为一次运行的临时状态：helper 在成功、失败或启动异常后执行 finally 清理；外部适配器在进程树退出后再次清理；核心 WorkerRunner 在超时、取消、强杀适配器及回滚/过期恢复路径兜底。删除整个任务内 `.lavender-cli-tmp`，包括复制的 config/auth。清理采用 best-effort：失败记录不含文件内容的警告，核心在 Job 排空后重试；进程全体崩溃、文件被外部程序占用或权限拒绝时仍可能残留，待恢复路径或任务所有者清理。源 seed 不删除、不改标签；已有工作区祖先链接被拒绝，目标及子目录的链接不跟随；长路径处理不修改系统设置。`.gitignore` 已忽略该目录。

`.lavender-cli-tmp` 和 `.failed_runs` 在任意层级均不进入快照、子任务初始副本、write_globs 合并、依赖产物或结果卡的产物列表。旧 manifest 中的内部路径也不参与删除；Worker 报告此类 artifact 时校验失败。判断兼容 Windows 大小写、分隔符、尾部点/空格和 ADS 写法。其余任务文件保持原回滚行为。

CLI/Worker 输出在进度事件、报告、持久日志及结果摘要进入存储前，对明显的 `sk-` 密钥、Bearer 值以及 access/refresh/id/auth token、API key 字段做简单脱敏；JSON 先解析再处理以保留协议格式。这不是完整秘密检测：没有标识的任意字符串、编码/拆分的凭据及工具直接写出的普通成果文件仍不保证识别；既有历史日志不重写。自定义配置中的绝对状态路径、hooks、MCP 和认证刷新仍需单独验证。

依据：[官方配置与状态目录说明](https://developers.openai.com/codex/config-file/config-advanced)、[配置参考](https://developers.openai.com/codex/config-file/config-reference)。具体 CLI 选项以本机上述 help 为准。

## E2E smoke 证据

`tests/test_codex_e2e.py` 默认跳过；设置 `LAVENDER_E2E_CODEX=1` 后执行。测试在 `%TEMP%` 新建数据库和工作区，调用真实 `create_worker_task`、Scheduler、WorkerRunner 和外部适配器，沙箱强制开启，自动重试为零，单次预算 120 秒。提示词要求只写 `hello.txt`，内容精确为 `hi`，然后停止。

- 第一次：启动产生远程插件缓存，耗尽预算；回滚缓存时又遇到 Windows 长路径错误，遮盖原始超时原因。已禁用默认远程插件同步/技能依赖安装，并将 CLI 临时状态排除出成果快照和回滚。
- 第二次：**1 passed，91.09 秒**；Task `completed`，唯一 Run `delivered`，报告产物 `hello.txt`，内容精确为 `hi`，无失败事件。
- 成功证据：`%TEMP%\lavender-codex-e2e-ar8pyut0\smoke.json`；任务 ID `c2cc210f146049589bf3da5a4e977ee6`。文件位于该根的 `workspace\tasks\<task_id>\hello.txt`；运行日志在 `workspace\.lavender\runs`。
- 同一沙箱启动器下的确定性探针无法修改任务外的自有 Medium 哨兵文件或新建 `escape.txt`；真实运行后哨兵仍为 `untouched`，越界文件不存在。根目录仅有预期数据库、哨兵、证据与工作区。

这些检查覆盖自有临时范围，不是全系统写入审计。Low IL 阻止向 Medium/High 对象写入，其他可写 Low 对象仍可写；读取、网络和 IPC 不增加隔离，Job 负责后代生命周期。没有以用户真实 `~/.codex` 为写入目标进行试跑。

复现（会产生一次真实模型调用）：先将 `LAVENDER_CODEX_SEED_HOME` 指向自有、已配置的 seed，再设置 `LAVENDER_E2E_CODEX=1`，运行 `.venv\Scripts\python.exe -m pytest -q -s tests/test_codex_e2e.py --basetemp=<新的自有临时目录>`。失败会使测试失败并保留明确原因和证据，不会当作成功或静默跳过。

## Dreaming 开放项

- `POST /memory/profile/revert` 撤销最近尚未撤销的档案变更；**必须传 `{"event_id": 123}`**，省略请求体/ID 或传 null 返回 422。重复同一 ID、无可撤销项、事件过期或档案已被手改时返回 409，不继续撤销更早记录。与 Dreaming 共用锁，恢复事件中的 before 内容，不回退主题、INDEX 或消化水位；追加 `memory.profile_reverted` 用户操作事件。写入失败不产生成功记录。
- 撤销只执行 `git add -- PROFILE.md` 和 `git commit --only -- PROFILE.md`，保留无关的暂存、未暂存及未跟踪文件。常规 Dreaming 整批写入仍沿用原提交行为。
- `GET /inbox` 新增倒序 `memory_changes`（完成、失败、档案变更及撤销事件）和 `profile_revert_event_id`。保留 tasks 契约，不新增打断卡片。客户端 API 类型及调用函数同步更新；桌面展示和撤销按钮仍待接入。
- 使用现有事件表，无新迁移，无需重新生成 `docs/schema.md`。

## 验证与文件

| 检查 | 最终结果 |
| --- | --- |
| rv7 完整 pytest | **339 passed, 1 skipped, 1 warning**，97.62 秒；唯一跳过为 opt-in Codex smoke |
| 初版真实 Codex smoke（rv7 未重跑） | **1 passed, 1 warning**，91.09 秒 |
| 客户端 `npm run typecheck` | 通过 |
| 客户端 `npm run build` | 通过，Vite 产物生成 |

rv7 完整套件直接使用已有 `.venv`，没有隐藏 Git，真实记忆 Git 撤销测试在自有临时仓库运行。测试确认新提交仅含 PROFILE，无关文件的暂存 diff、工作区 diff、未跟踪状态保持原样。完整套件警告为现有 Starlette/httpx 弃用提示。初版套件结果为 310 passed、1 skipped，当时隐藏了 Git；初版 smoke 警告为关闭 cacheprovider 后的 cache_dir 配置提示。

rv7 测试还覆盖：helper 成功/非零退出/部分复制失败/启动失败清理；核心墙钟超时、取消、强杀适配器后清理；清理失败告警及重试；junction 外部目标保留；宽泛 glob 和旧 manifest 的内部目录排除；报告内部 artifact 拒绝；10 种 batch 注入字符；成功/失败输出脱敏与 JSON 格式；与默认 argv 相同的显式覆盖不追加 bypass。

本轮完整测试目录：`%TEMP%\lavender-rv7-b925190877eb400cb98dc89885fa6932\full-tests`。复现完整套件时设置 `LAVENDER_E2E_CODEX=0`，使用 `.venv\Scripts\python.exe -m pytest -q -rfs --basetemp=<新的自有临时目录>`；客户端运行 `npm run typecheck` 和 `npm run build`。

修改：`src/lavender/worker/external.py`、新增 `worker/codex_state.py`、`tasks/snapshots.py`、`memory/dreaming.py`、`models/api.py`、`server.py`、`client/src/api.ts`；新增 `tests/test_codex_e2e.py`、`tests/test_task09.py` 和本文。

rv7 另增加 `src/lavender/artifacts.py`、`redaction.py`、`tasks/runtime_state.py`、`tests/test_rv7.py`，修改 `tasks/multistep.py`、`models/worker.py`、`.gitignore`、README 和上述相关文件。没有迁移变更。

剩余：Claude/pi 的认证、状态目录及真实沙箱 E2E；默认完整 Codex 用户配置与 OAuth 刷新兼容性；桌面 Dreaming 展示/撤销按钮；CLI 原生 token 用量及内部副作用尚不解析。早期 TASK-06c/07b/08 中对应的“未验证/未实现”描述，以本记录为准。
