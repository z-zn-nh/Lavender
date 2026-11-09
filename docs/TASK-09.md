# TASK-09：真实 CLI 沙箱集成

2026-11-09。通过本机只读 version/help 核实参数；真实 Codex 共运行 **2 次**，第二次成功，未再调用。

## CLI 版本与默认 argv

| CLI | 精确版本 | 默认命令 |
| --- | --- | --- |
| Codex | `codex-cli 0.167.0` | `codex exec --skip-git-repo-check --ephemeral --color never --disable remote_plugin --disable skill_mcp_dependency_install -` |
| Claude | `2.1.81 (Claude Code)` | `claude -p --input-format text --output-format text --no-session-persistence` |
| pi | `0.84.4` | `pi -p --mode text --no-session` |

核查命令：`codex --version`、`codex exec --help`、`claude --version`、`claude --help`、`pi --version`、`pi --help`。三者均已安装；Codex/pi 由 PATH 上的 Node `.CMD` shim 启动，Claude 为 `.EXE`。提示词通过 stdin 输入；Codex 的 `-` 明确选择 stdin。Claude/pi 的非交互与文本输出参数已核实，认证和真实模型运行未验证。

Windows 且 Lavender 沙箱开启时，内置 Codex argv 在末尾 `-` 前追加 `--dangerously-bypass-approvals-and-sandbox`：由 Lavender 的 Low IL + Job Object 提供外层约束，避免 Codex 再配置自己的 Windows 沙箱。关闭沙箱或 POSIX 时不追加；`LAVENDER_EXTERNAL_CLIS` 的显式 argv 覆盖也不自动追加。

## Codex 状态目录与回滚

`worker/codex_state.py` 在 **Low IL 内**、以 `python -I` 和绝对脚本路径运行，将 `config.toml` 和存在时的 `auth.json` 复制到任务的 `.lavender-cli-tmp/codex`，再为 CLI 子进程设置 `CODEX_HOME`。种子目录依次取 `LAVENDER_CODEX_SEED_HOME`、继承的 `CODEX_HOME`、`~/.codex`。不会复制会话、缓存、技能，也不修改或降低源目录的完整性标签。复制失败即明确失败。

此次 smoke 仅从用户 config 提取必要模型/provider 配置到自有临时 seed，保留原模型 `gpt-6-astra`，使用 low reasoning；没有读取用户 auth 文件，没有输出凭据。测试使用该 seed，未依赖整份用户插件/MCP 配置。

`.lavender-cli-tmp` 现在是保留的运行时状态目录：不进入快照，也不随失败成果移入 `.failed_runs`，其余任务文件保持原回滚行为。目录内可能含认证副本，不应作为交付产物分享；任务清理仍由任务目录所有者负责。自定义配置中的绝对状态路径、hooks、MCP 和认证刷新仍需单独验证，Low IL 不会使外部 Medium 目录变得可写。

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

- `POST /memory/profile/revert` 撤销最近尚未撤销的档案变更；可传 `{"event_id": 123}` 防止旧页面撤错记录。无可撤销项、事件过期或档案已被手改时返回 409。与 Dreaming 共用锁，恢复事件中的 before 内容，不回退主题、INDEX 或消化水位；追加 `memory.profile_reverted` 用户操作事件。写入失败不产生成功记录。
- `GET /inbox` 新增倒序 `memory_changes`（完成、失败、档案变更及撤销事件）和 `profile_revert_event_id`。保留 tasks 契约，不新增打断卡片。客户端 API 类型及调用函数同步更新；桌面展示和撤销按钮仍待接入。
- 使用现有事件表，无新迁移，无需重新生成 `docs/schema.md`。

## 验证与文件

| 检查 | 最终结果 |
| --- | --- |
| 完整 pytest | **310 passed, 1 skipped, 1 warning**，81.38 秒；唯一跳过为 opt-in Codex smoke |
| 独立真实 Codex smoke | **1 passed, 1 warning**，91.09 秒 |
| 客户端 `npm run typecheck` | 通过 |
| 客户端 `npm run build` | 通过，Vite 产物生成 |

完整套件通过临时 pytest 入口隐藏 Git 探测，使用现有无 Git 记忆路径；Git 故障用例仍运行。真实记忆 Git 提交路径本轮未验证。完整套件警告为现有 Starlette/httpx 弃用提示；smoke 警告为关闭 cacheprovider 后的 cache_dir 配置提示。

修改：`src/lavender/worker/external.py`、新增 `worker/codex_state.py`、`tasks/snapshots.py`、`memory/dreaming.py`、`models/api.py`、`server.py`、`client/src/api.ts`；新增 `tests/test_codex_e2e.py`、`tests/test_task09.py` 和本文。

剩余：Claude/pi 的认证、状态目录及真实沙箱 E2E；默认完整 Codex 用户配置与 OAuth 刷新兼容性；桌面 Dreaming 展示/撤销按钮；CLI 原生 token 用量及内部副作用尚不解析。早期 TASK-06c/07b/08 中对应的“未验证/未实现”描述，以本记录为准。
