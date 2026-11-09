# TASK-09：真实 CLI 沙箱集成

2026-11-09。初版通过本机只读 version/help 核实参数；真实 Codex 共运行 **2 次**，第二次成功。rv7–rv11 修复没有新增真实 CLI 调用，下面的 smoke 证据保留为初版记录。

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

`.lavender-cli-tmp` 是一次运行的临时状态。rv8 移除 helper 的退出清理：CLI 父进程退出后，后代仍可使用状态并继续输出最终报告。适配器仅在收到沙箱启动握手、且 Job 排空成功后删除状态；路径校验失败、握手失败或排空失败时不清理 cwd。核心 WorkerRunner 在成功排空其进程树后兜底，覆盖超时、取消和强杀适配器路径。

Windows 清理从盘符根开始，以 `NtCreateFile` 对已固定的父句柄逐级打开单个名称，使用 `FILE_OPEN_REPARSE_POINT`；祖先 junction 被拒绝，状态目录里的链接仅删除链接自身。目录按句柄枚举，每次 `SetFileInformationByHandle(FileDispositionInfo)` 删除前，通过 `GetFinalPathNameByHandleW` 确认该句柄仍在任务工作区的状态目录下。持有不共享删除权限的句柄，避免名称被替换后转向；检查之后的 reparse 元数据修改也不能把句柄删除变成目标路径删除。没有路径递归删除或系统设置修改。POSIX 使用 no-follow 祖先文件描述符与支持 symlink 防护的 fd-relative rmtree。

清理采用 best-effort：文件被外部程序占用、权限拒绝或排空失败时可能暂留，并记录不含文件内容的失败诊断；待安全排空或恢复路径后再处理。源 seed 不删除、不改标签。`.gitignore` 已忽略该目录。

`.lavender-cli-tmp` 和 `.failed_runs` 在任意层级均不进入快照、子任务初始副本、write_globs 合并、依赖产物或结果卡的产物列表。rv9 删除 `_move_public`：先用现有句柄清理器发现并删除工作区各层的 `.lavender-cli-tmp`（包括历史失败目录中的残留），不跟随普通目录的 junction；再沿用 TASK-08 的整项移动与快照复制流程，不递归移动脏目录、不合并恢复目录。根 `.failed_runs` 保留；其他目录整项归档，其中嵌套的 `.failed_runs` 随所属目录保留，CLI 临时状态已清除。旧 manifest 中的内部路径也不参与删除；Worker 报告此类 artifact 时校验失败。判断兼容 Windows 大小写、分隔符、尾部点/空格和 ADS 写法；先解析驱动器前缀，拒绝 `D:.lavender-cli-tmp/...` 及其他依赖隐含驱动器 cwd 的相对路径。

回滚前只遍历可信快照，检查工作区对应项是否发生文件/目录类型冲突；冲突、状态清理失败或复制/移动错误均返回 `False`。恢复目标仍存在也视为冲突，避免 `copy2` 将文件 `a` 静默写到 `a/a`。核心记录 `rollback incomplete` 并停止自动重试；取消事件记录 `rollback_complete`。已经移入失败归档的内容及原快照保留，供处理未完成的恢复。

CLI/Worker 输出在进度事件、报告、SideEffect 记录、持久日志及结果摘要进入存储前脱敏。所有结构化 JSON（含协议 payload）递归按键名隐藏 `token/access_token/refresh_token/api_key/apikey/secret/password/authorization/cookie` 的值，大小写不敏感；保留原有 id/auth token、OPENAI_API_KEY 和连字符写法。嵌套对象、列表同样处理，artifact、handoff_ref、path 和普通标识符保持原值。

rv10 让自由文本及 `message/summary/question/reason` 与结构化脱敏共用同一凭据键名规则，覆盖文本中的 JSON 片段、`key=value` 和 `key: value`，包括带空格、转义引号的引号值，以及 `Authorization: Bearer/Basic …`。rv11 补齐值以 `\"` 或 `\'` 开始的情况，匹配到结束引号（转义或普通）、空白、逗号或大括号，并保留分隔符。stderr 在生成失败原因或空 stdout 时的摘要前脱敏；普通 stdout 在进入进度、摘要和失败详情前脱敏，即使该行恰好是 JSON。协议报告仍按字段处理，保留 artifact 等路径。重复脱敏保持稳定。

文本脱敏是尽力而为（best-effort）的纵深防御，不是安全边界；安全边界由沙箱、任务内凭据清理和产物过滤共同构成。脱敏仍识别独立 Bearer 和后缀至少 16 字符的 `sk-` 值，保留 `sk-utils.py` 等源码文件名及 `token_count` 等非凭据键。没有凭据键名的任意字符串、编码/拆分的凭据及工具直接写出的普通成果文件仍可能包含秘密；既有历史日志不重写。自定义配置中的绝对状态路径、hooks、MCP 和认证刷新仍需单独验证。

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
| rv11 完整 pytest | **388 passed, 1 skipped, 1 warning**，108.80 秒；唯一跳过为 opt-in Codex smoke |
| 初版真实 Codex smoke（rv7–rv11 未重跑） | **1 passed, 1 warning**，91.09 秒 |
| 客户端 `npm run typecheck` | 通过 |
| 客户端 `npm run build` | 通过，Vite 产物生成 |

rv7–rv11 完整套件直接使用已有 `.venv`，没有隐藏 Git，真实记忆 Git 撤销测试在自有临时仓库运行。测试确认新提交仅含 PROFILE，无关文件的暂存 diff、工作区 diff、未跟踪状态保持原样。完整套件警告为现有 Starlette/httpx 弃用提示。rv10 历史结果为 382 passed、1 skipped；rv9 为 371 passed、1 skipped；rv8 为 357 passed、1 skipped；rv7 为 339 passed、1 skipped；初版套件为 310 passed、1 skipped，当时隐藏了 Git。初版 smoke 警告为关闭 cacheprovider 后的 cache_dir 配置提示。

回归覆盖：成功/非零退出后的状态清理、部分复制/启动失败后的所有者清理、核心墙钟超时/取消/强杀适配器、清理失败告警及重试；宽泛 glob 和旧 manifest 的内部目录排除；10 种 batch 注入字符；成功/失败文本脱敏；显式覆盖不追加 bypass。

rv8 新增 `tests/test_rv8.py`：实际 FSCTL junction 修改发生在打开前和检查后，外部哨兵保持原样；根/嵌套 junction 仅删除链接，祖先 junction 拒绝；删除前最终路径越界即停止；三种无效沙箱根不触发 cwd 清理；父进程已退出、后代仍在读写状态并输出最终报告，观察到 Job 活跃进程数归零后才清理；排空失败不清理；驱动器相对 artifact 拒绝；嵌套状态不进失败归档；`sk-utils.py` 在报告、日志、结果及卡片中保留原值。

rv11 完整测试目录：`%TEMP%\lavender-rv11-61e220e6b80b4bf0b1286d9a2724dbf6\full-tests`；缓存同属该自有临时根。复现完整套件时设置 `LAVENDER_E2E_CODEX=0`，使用 `.venv\Scripts\python.exe -m pytest -q -rfs --basetemp=<新的自有临时目录> -o cache_dir=<自有临时缓存目录>`；客户端运行 `npm run typecheck` 和 `npm run build`。rv9 新增 14 个、rv10 新增 11 个、rv11 新增 6 个回归用例，均在完整套件内通过。

修改：`src/lavender/worker/external.py`、新增 `worker/codex_state.py`、`tasks/snapshots.py`、`memory/dreaming.py`、`models/api.py`、`server.py`、`client/src/api.ts`；新增 `tests/test_codex_e2e.py`、`tests/test_task09.py` 和本文。

rv7 另增加 `src/lavender/artifacts.py`、`redaction.py`、`tasks/runtime_state.py`、`tests/test_rv7.py`，修改 `tasks/multistep.py`、`models/worker.py`、`.gitignore`、README 和上述相关文件。没有迁移变更。

rv8 修改状态删除、适配器/核心清理时序、helper、路径过滤、快照回滚和脱敏，更新 rv7 用例并新增 rv8 回归。数据库结构不变。

rv9 修改 `tasks/runtime_state.py`、`tasks/snapshots.py`、`tasks/worker_runner.py` 和 `redaction.py`，更新 README、本记录及原回归预期，新增 `tests/test_rv9.py`。回归覆盖真实 junction 在打开前、检查后、整项移动前被换入；工作区外哨兵和状态保持原样；顶层/嵌套文件与目录互换、恢复时再出现目标、工作区被替换成文件均失败；清理失败不归档；恢复失败停止自动重试；协议嵌套凭据在数据库、事件与日志中隐藏，artifact 路径在报告、文件、结果及卡片中保留。

rv10 修改 `redaction.py`、`worker/external.py` 及本记录，新增 `tests/test_rv10.py`。用伪 CLI 验证失败原因、空 stdout 的 stderr 摘要、普通 stdout 摘要，以及核心事件、结果和持久日志中的脱敏；不调用真实 Codex。

rv11 修改 `redaction.py` 及本记录，新增 `tests/test_rv11.py` 的 6 个回归用例：给定 JSON stdout、转义单引号、普通结束引号、逗号截断、未闭合值的空白/逗号/大括号/末尾，以及伪 CLI 到摘要、事件和日志的完整路径。保留值分隔符并检查重复脱敏稳定。

剩余：Claude/pi 的认证、状态目录及真实沙箱 E2E；默认完整 Codex 用户配置与 OAuth 刷新兼容性；桌面 Dreaming 展示/撤销按钮；CLI 原生 token 用量及内部副作用尚不解析。早期 TASK-06c/07b/08 中对应的“未验证/未实现”描述，以本记录为准。
