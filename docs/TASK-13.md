# TASK-13：保留 Router 回答、明确任务授权、修复 Worker 上下文

第二次 ClinePass / `cline-pass/deepseek-v4.1-flash` 联调已经完成
message → Router → Task → Worker → delivered → completed。本次修复联调暴露的
回答丢失、时间问题下放、重复写入和擅自取消旧任务，不增加轮数上限。

## A：只有终态和等待用户的变化才追加状态

Router 在请求构建时记录本轮创建的 Task 状态，在保存回复前重读状态。
只有 Task 状态变成 `completed`、`failed`、`cancelled` 或 `waiting_user`，且与
请求时不同，才在模型原文后追加 `任务 <id> 最新状态：<状态>。`。
`pending → running`、Run ID 变化、Task 状态未变、其他旧任务变化都不影响回复。
模型原文、消息归属和 `waiting_user` 标记保留，不再丢掉同一回复里的时间或其他答案。
状态检查与 `reply.created` 写入之间没有 `await`，也没有额外模型调用。

## B：时间问题由 Router 使用 core 时钟回答

Router 系统提示和三类创建工具说明都要求从 `context.clock` 直接回答当前日期、时间和
时区。混合请求只把实际工作交给 Worker；不得把问时间、`date` 命令塞入 goal、step
或 handoff。内置 Worker 的工具说明明确其只有文件工具，没有 shell。
沿用 TASK-12 的时区配置和上下文末尾时钟，稳定提示前缀不包含具体时间。

## C：重复写入来自角色冲突和工具历史丢失

只读诊断对象：`D:\Lavender\core.db`（SQLite `mode=ro`、`query_only=ON`）及
`.lavender/runs/52f7ca411b984a2c958a3c19761a149f/`。该 Run 对应 Task
`03e9210dc44340498cac85b4e67260bb`。没有打开可写 Repository，也没有修改该 Run 或
`tasks/` 内容。

记录提供了以下证据：

- 用户消息事件 `#51` 只问“现在几点”并要求新建写入、读回 `notes.txt` 的任务。
- Task 的 goal 和 handoff 却加入了执行 `date`。最终报告说明 Worker 没有 shell，无法执行它。
- `stdout.txt` 有 6 次 turn、6 次 usage；第 1、3、5 轮各有一次 `write`，均为
  `notes.txt`、15 字符，对应数据库副作用事件 `#72`、`#78`、`#84`。
- 第 6 轮报告 delivered，并声称已读回 `Lavender 联调 OK\n`；`stderr.txt` 为空。
  累计 usage 为 7050 input tokens、2974 output tokens。

该 Run 只保存 `ticket.json`、`stdout.txt`、空的 `stderr.txt`。数据库和 stdout
没有保存逐轮模型请求、工具调用参数或 `read_file` 返回值。因此无法从既有记录确认
第 2、4 轮的确切调用序列，也无法把最终报告当作独立的读回执行记录。

在自建 `%TEMP%` 目录中，用该 Ticket 和假模型复现原代码的写入、读回路径：

| 调用 | 实际返回 |
| --- | --- |
| `write_file(path="notes.txt", content="Lavender 联调 OK\n")` | `value="wrote 15 characters to notes.txt"`，`error=None` |
| `read_file(path="notes.txt")` | `value="Lavender 联调 OK\n"`，`error=None` |

读文件实现能够正确返回中文及末尾换行。问题在下一次请求的组装：
`Worker._last_results` 被每轮覆盖，读回后写入回执消失；调用参数和更早的结果也未保留。
与此同时 `build_messages` 把 Worker 包装成 Router，系统层要求回复用户或委派慢任务，
还注入 Worker 不支持的 `ask_user`。Worker 的完成要求只是用户消息中的简短一句。
这两个可复现缺陷让模型缺少已完成工作的连续证据，也得到相互冲突的角色和结束指引。

修复增加显式 `ChatRequest.role="worker"`、Worker 专用系统提示及累计 `ToolExchange`
历史（调用名称、参数、结果、错误）。Chat 使用配对的 assistant/tool 消息；Responses
转为相同 call ID 的 `function_call` / `function_call_output`。生成的 call ID 在同一
Run 的历史中稳定且唯一。结果仍标记为 untrusted，先按原来的单次 3000 字符、每轮
10000 字符限制裁剪，再进入历史。`tool_results` 继续提供最近一轮结果，兼容现有调用方。

Worker 仅暴露 `read_file`、`write_file`、`list_dir`、`finish`。提示明确：成功写入
已执行；需要读回就读取；匹配且完成工作后立即 `finish(delivered)`，报告读回内容；
只有具体错误或不匹配才重写。能力缺失阻止完成时用 `finish(stuck)`。
没有增加轮数限制或拦截合法修正，现有 Watchdog 和 Runner 预算继续生效。

## D：取消操作必须对应用户明确要求的任务

旧任务 `8a11e7487b0d47529fa26f2176f33fda` 在事件 `#57` 被取消，而 `#51` 没有取消请求。
原实现只有“取消 Task”的工具说明，动作模型可直接调用，缺少用户意图校验。

分类阶段现在通过 `cancel_task_ids` 表达用户明确要求取消的目标；其他任务、不明确、
否定、引用和假设性取消均应留空。分类上下文提供当前会话任务的 ID、goal、状态。
core 验证全部目标属于当前会话后，将结果记录为与消息绑定的 `task.cancel_requested`
事件，信任级别仍为 `untrusted`，因为这是模型对用户意图的解释。

Router 的 `cancel_task` 必须同时匹配该事件中的 Task ID、调用所关联的消息、当前会话，
且消息仍可执行。缺失授权时返回工具错误，要求保留并提及任务；旧的已回答消息不能重用。
动作模型无法仅凭“清理旧任务”自行扩大分类目标。自然语言意图识别由分类模型承担，
运行时负责执行目标与消息绑定的检查。Inbox 中用户点击取消的直接路径保持原有行为。

## 验证

`tests/test_task13.py` 使用假模型覆盖 A–D，并用仅监听 `127.0.0.1` 的本地假 HTTP
服务检查 chat / responses 实际请求体。写入、读回、完成用例各只写一次、3 轮结束；
另有 8 轮用例验证具体不匹配仍可修正、后续工作可继续。
更新 TASK-12 的竞态断言，更新取消进程及计划任务测试，使其先提供明确的用户取消消息。
原有 Inbox、Watchdog、重试、路径和输出限制测试继续运行。

所有测试使用独立 `%TEMP%` basetemp，关闭三种真实模型 smoke 开关；客户端使用已有依赖。

2026-11-10 验证结果：

| 检查 | 结果 |
| --- | --- |
| 新增 TASK-13 回归 | 26 项，两轮全套均通过 |
| 全套第 1 轮 | 506 passed, 3 skipped，117.45 秒 |
| 全套第 2 轮 | 506 passed, 3 skipped，112.95 秒 |
| `pnpm typecheck` | 通过 |
| `pnpm build` | 通过，Vite 构建 20 个模块 |

3 项跳过分别为 Codex、Claude、pi 的真实模型 smoke 测试。全套包含原有 480 项及新增
26 项通过用例。真实数据库、memory 仓库、tasks 目录和已有 Run 均未修改，没有真实模型
调用、系统设置修改、commit 或 push。

两轮实际 basetemp 位于 `%TEMP%`：

- `lavender-task13-full1-29117343dd41436a9dfbfd3c7110b5b5`
- `lavender-task13-full2-5d753d00a6914d918b0b2b399eaedbe7`

```powershell
$env:LAVENDER_E2E_CODEX = '0'
$env:LAVENDER_E2E_CLAUDE = '0'
$env:LAVENDER_E2E_PI = '0'
$task13Temp = Join-Path $env:TEMP ('lavender-task13-full-' + [guid]::NewGuid().ToString('N'))
.venv/Scripts/python.exe -X utf8 -m pytest -q -p no:cacheprovider -W ignore --basetemp=$task13Temp
# client/:
pnpm typecheck
pnpm build
```
