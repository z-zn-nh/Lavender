# TASK-12：内置 Worker 实际模型路径与 Router 上下文

首次 ClinePass 端到端测试中，Router 成功创建了 Worker Task，但 Worker CLI
仅接受 fake 模型；配置失败被自动重试，Router 又在任务失败后回复“已排队”。
本次接通实际客户端，并补齐配置失败分类、当前时间和创建确认的时序处理。

## Worker 复用 Router 配置

`worker/cli.py` 通过 `OpenAICompatClient.from_env` 加载模型，仍支持注入环境映射。
显式传入空映射不会回退读取进程环境。

| `LAVENDER_WORKER_MODEL` | 行为 |
| --- | --- |
| 未设置 / `inherit` | 继承 Router 的 URL、key、模型名、API 类型和 User-Agent |
| 显式模型名 | 仅覆盖模型名，例如 `cline-pass/deepseek-v4.1-flash` |
| `fake:<path.json>` | 保留离线脚本模型 |

五个共享变量为 `LAVENDER_MODEL_BASE_URL`、`LAVENDER_MODEL_API_KEY`、
`LAVENDER_MODEL`、`LAVENDER_MODEL_API`、`LAVENDER_MODEL_USER_AGENT`。默认 URL 为
`https://api.deepseek.com/v1`，默认模型为 `deepseek-v4.1-flash`，默认 API 为
`chat`；设置 `responses` 使用 Responses 流式协议。
`LAVENDER_MODEL_USER_AGENT` 未设置或留空时使用 `Lavender/0.1`。

`WorkerRunner` 启动前过滤环境：仅实际内置 Worker 获得上述五个已知变量；
未知 `LAVENDER_MODEL_*` 变量全部移除。外部 CLI 适配器、自定义 Worker 命令和
fake Worker 不获得任何共享模型变量。环境只在进程内存中构造，不加入
`ticket.json`、Brief、事件、日志或 Run 文件。外部 CLI 沿用自己的认证配置。

## 配置错误只失败一次

共享客户端在请求前验证 API 类型、HTTP(S) URL、key 格式和非空模型名。
URL 不接受内嵌认证、query 或 fragment；错误提示只写字段名和修复条件，
不回显配置值。fake 脚本的加载和结构错误也使用固定诊断，避免异常回显内容。

`FailedReport` 新增可选 `retryable`，默认 `true`，保持旧 Worker 协议的重试语义。
内置 Worker 对缺失 key / 配置错误报告 `retryable: false`；模型调用的
`ModelError.retryable` 同样传递给 Runner，因此 HTTP 401 不会再启动另外两次 Run。
Runner 保留协议错误和验收失败的原有重试规则。

不可重试失败只产生一个 Run，Task 转为 `waiting_user`，插入 `task_failed` 卡片，
保留手动 retry/cancel。服务器没有 key 时仍可按原约定离线启动。

## Router 的时间与任务创建确认

classify / act 每次构建请求时读取 core 当前时间，转换到现有
`constants.DREAM_TIMEZONE`（默认 `Asia/Shanghai`），提供 ISO 日期时间、UTC
偏移和 IANA 时区名。时间渲染在整个上下文末尾，位于工具结果和当前任务状态之后；
System、PROFILE、INDEX、固化摘要的稳定前缀不受时间变化影响。数据库时间仍为 UTC。

创建任务的确认使用“已创建”，不把创建时的 Run ID 当作当前 `pending` 状态。
本轮创建的 Task 和最新 Run 状态在下一次模型请求前从数据库读取。
若模型生成回复期间状态发生变化，core 在写入 `reply.created` 前再次读取，
将过期回复替换成带 Task ID 的创建确认，指向任务卡片。检查与回复写入之间没有
`await`，也不增加模型调用；其他普通回复沿用原流程。

## 验证

`tests/test_task12.py` 复用 TASK-11 的本地 `ThreadingHTTPServer`，只监听
`127.0.0.1`。覆盖内置 Worker 真正子进程的 chat / responses、继承与模型覆盖、
写文件和 finish、usage、环境白名单、外部适配器及 CLI 子进程隔离、缺失/非法配置、
HTTP 401 单次失败与脱敏、日志/事件/数据库/Run 文件检查、本地跨日时间与稳定前缀，
以及任务在请求前失败或在回复生成期间失败的两种时序。

原 fake Worker 子进程和旧失败报告的重试回归继续保留。全量测试关闭 Codex、Claude、pi
真实模型 smoke 开关，使用各轮独立的 `%TEMP%` 目录；客户端检查使用现有依赖。

2026-11-09 验证结果：

| 检查 | 结果 |
| --- | --- |
| 新增 TASK-12 回归 | 32 passed，14.14 秒 |
| 全量第 1 轮 | 480 passed, 3 skipped，118.10 秒 |
| 全量第 2 轮 | 480 passed, 3 skipped，114.89 秒 |
| `pnpm typecheck` | 通过 |
| `pnpm build` | 通过 |

3 项跳过分别为 Codex、Claude、pi 的真实模型 smoke 测试。本次没有真实模型调用，
没有修改系统设置，也没有提交或推送工作仓库。

全量命令（每轮使用新目录）：

```powershell
$env:UV_CACHE_DIR = 'D:\Lavender\.uv-cache'
$env:LAVENDER_E2E_CODEX = '0'
$env:LAVENDER_E2E_CLAUDE = '0'
$env:LAVENDER_E2E_PI = '0'
$task12Temp = Join-Path $env:TEMP ('lavender-task12-full-' + [guid]::NewGuid().ToString('N'))
uv run pytest -q -p no:cacheprovider -W ignore --basetemp=$task12Temp
```

实际独立 basetemp（位于 `%TEMP%`）：

- `lavender-task12-full1-738d63a827da4ac7bf06debb81f704d5`
- `lavender-task12-full2-07c08a03d32a42cc9241a0063a6f5df2`
