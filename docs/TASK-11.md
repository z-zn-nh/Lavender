# TASK-11：OpenAI Responses API

`OpenAICompatClient` 在原有 Chat Completions 旁加入 Responses；继续只用标准库
`urllib.request` 发送流式请求，阻塞读取放在线程内。没有增加依赖或修改
`ChatRequest`、`ChatResponse`、`ToolCall`、`Usage` 的结构。

## 配置与调用方

| 环境变量 | 含义 / 默认值 |
| --- | --- |
| `LAVENDER_MODEL_API` | `chat`（默认）或 `responses`；有 key 时非法值直接报错 |
| `LAVENDER_MODEL_BASE_URL` | 共用 base；默认 `https://api.deepseek.com/v1` |
| `LAVENDER_MODEL_API_KEY` | 仅从环境读取；缺失时服务器仍为离线模式 |
| `LAVENDER_MODEL` | 共用模型名；默认 `deepseek-v4.1-flash` |
| `LAVENDER_MODEL_USER_AGENT` | 两种 API 共用的 HTTP `User-Agent`；未设置或留空时为 `Lavender/0.1` |

构造器新增可选关键字 `api="responses"`，旧调用继续使用 `chat`。
Router 的 classify / act / summarize 和 Dreaming 都经过同一个客户端。
内置 Worker 的循环可注入此客户端，CLI 启动入口保持原有 fake-only 行为。
Router、Worker 现有的工具结果仍以标注 `[untrusted]` 的文本进入上下文；
不会为了 Responses 新增有状态会话或改变调用方的历史记录格式。

## 请求与流式结果

- chat 仍发送 `/chat/completions`、`stream=true`、`stream_options.include_usage=true`。
- responses 发送 `/responses`、`stream=true`，去掉 chat 专属的 `messages` 和
  `stream_options`。多个 system 文本按顺序以空行连接成 `instructions`；
  user / assistant 文本变为 `input` 消息；assistant 的 `tool_calls` 变为
  `function_call`，tool 消息变为 `function_call_output`，使用原始 `call_id` 关联。
  该映射也适用于通过已有 `extra_body.messages` 注入的原生消息历史。
- 函数工具改为扁平的 `type=function` / `name` / `description` / `parameters`。
  默认显式设 `strict=false`，保留现有工具中可选参数和开放对象的语义。
  classify / dream 的指定函数 `tool_choice` 同步转换，act 仍为 `auto`。
- SSE 支持 CRLF、注释、event 字段和多行 data。按 `output_index` 归并工具，按
  `output_index` / `content_index` 归并文本；支持 `response.output_text.delta/done`、
  `response.function_call_arguments.delta/done`、`response.output_item.added/done`。
  done / completed 中的完整快照覆盖对应分片，避免重复文本或参数。
- `response.completed` 才确认成功；其完整 output 也能独立提供结果。
  `input_tokens` / `output_tokens` / `input_tokens_details.cached_tokens`
  转成原有 Usage 的输入 / 输出 / 缓存计数。
- `response.failed`、`error`、`response.incomplete`、坏 JSON 和提前 EOF 均报错；
  不返回已收到的部分文本或工具调用，重试从全新请求重新累计。

## 错误与脱敏

`ModelError.status` 保留 HTTP 状态或 Responses 的失败状态；异常文本包含
状态、错误码（若有）及最多 300 字符的单行提示。读取 HTTP 错误体最多
64 KiB，超限时给固定提示。复用 `lavender.redaction.redact`，并隐藏当前
API key 的精确值，完成脱敏后才截断；不保留原始错误体到公共异常。

新增 `RetryableModelError(ModelError)`，`retryable=True`。HTTP
402/408/409/425/429、所有 5xx、连接错误及 rate/load-limit / overloaded
错误使用此类。HTTP 401 等普通客户端错误不重试；流错误保持原有最多
3 次指数退避重试。06b 的保密回归继续检查日志、异常堆栈和事件中的 key；
允许新增的已脱敏 provider 提示出现在诊断中。

## anyrouter 启动脚本

新增 `D:\window-mcp\workspace\start-lavender-any.ps1`，参照同目录的
`start-lavender-happy.ps1`。启动时读取
`C:\Users\30130\.pi\agent\models.json` 中的 `providers.any.apiKey`，设置：

```text
LAVENDER_MODEL_BASE_URL=https://anyrouter.top/v1
LAVENDER_MODEL=gpt-6-astra
LAVENDER_MODEL_API=responses
```

key 只存在于进程内存和子进程继承的环境，不打印、不写入其他文件。
未执行该脚本或真实模型连通性检查。

## 验证

`tests/test_responses.py` 使用标准库 `ThreadingHTTPServer`，只监听
`127.0.0.1`。覆盖两种模式的文本 / usage、分片工具参数、原生工具输出多轮、
强制函数选择、HTTP 429 恢复、HTTP 错误脱敏及重试、Responses 流失败和
不完整结果丢弃、并行交错工具、最终快照去重，以及 Router / Worker /
Dreaming 的实际调用链。配置测试隔离 `LAVENDER_MODEL_API` 环境值。

2026-11-09 验证结果：

| 检查 | 结果 |
| --- | --- |
| 模型定向测试（含新增 35 项） | 68 passed |
| 全量第 1 轮 | 448 passed, 3 skipped，107.67 秒 |
| 全量第 2 轮 | 448 passed, 3 skipped，104.56 秒 |
| `pnpm typecheck` | 通过 |
| `pnpm build` | 通过 |
| 启动脚本 PowerShell 语法检查 | 通过，未执行启动 |

两轮全量均使用以下命令，关闭真实 CLI opt-in 开关；3 项跳过分别为
Codex、Claude、pi 的真实模型 smoke 测试。

```powershell
$env:UV_CACHE_DIR = 'D:\Lavender\.uv-cache'
$env:LAVENDER_E2E_CODEX = '0'
$env:LAVENDER_E2E_CLAUDE = '0'
$env:LAVENDER_E2E_PI = '0'
$task11Temp = Join-Path $env:TEMP ('lavender-task11-full-' + [guid]::NewGuid().ToString('N'))
uv run pytest -q -p no:cacheprovider -W ignore --basetemp=$task11Temp
```

实际使用的独立 basetemp（位于 `%TEMP%`）：

- `lavender-task11-full1-d2a75dec0c624aed8ec13ec61906e75a`
- `lavender-task11-full2-94093f2444f04cbba22c54ed8ea66de8`

协议依据：
[OpenAI 官方迁移指南](https://developers.openai.com/api/docs/guides/migrate-to-responses)、
[Responses SSE 事件参考](https://developers.openai.com/api/reference/resources/responses/streaming-events)。
