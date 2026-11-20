# Pi RPC 最小验证报告

Pi **1.5.2**，Windows Node **24.5.0**。`run-hark.txt` 记录 Windows 首次重跑的四项：resume 通过，steer 输出旧判定的 `pass`（见下文修正），compact 与 usage 遭遇 429。加入退避后，`run-hark2.txt` 记录只补跑 `compact usage`：两项各遇到一次 429，等 65 秒后重试成功；两项之间等了 20 秒。以下结论以原始 RPC 日志为准。

实际启动命令（`logs/resume.jsonl:64`，工作目录为 `D:\Lavender\experiments\pi-rpc-poc`）：

```text
E:\Nodejs\node-v24.5.0-win-x64\node.exe E:\Nodejs\node-v24.5.0-win-x64\node_modules\@earendil-works\pi-coding-agent\dist\cli.js --mode rpc --model chatflowsai/gpt-6.2-sol --thinking low --no-tools --no-extensions --no-mcp --no-skills --no-prompt-templates --no-themes --no-context-files --no-approve --offline --system-prompt "Answer directly." --session-dir D:\Lavender\experiments\pi-rpc-poc\.rpc-run-5vi8uvm0\sessions
```

重启时在该命令末尾加 `--session` 和已保存的绝对路径（`logs/resume.jsonl:86`）；compact 使用独立 `--session-dir`（`logs/compact.jsonl:20`）；steer、usage 用 `--no-session` 替代 `--session-dir`（`logs/steer.jsonl:20`、`logs/usage.jsonl:20`）。压缩测试在实验目录内用临时配置把 `keepRecentTokens` 设为 `0`，以便用三轮短对话测试手动压缩；未改用户配置。

## Resume：通过

`logs/resume.jsonl:67` 发送随机口令，`:85` 确认首进程退出。`:86` 新进程 PID `4812` 加载同一文件，`:84` 与 `:88` 的 `sessionFile` 及 `sessionId` 均一致（ID `01a1f674-cb30-7580-81f9-8fa82a26b140`）。`:89` 的提问没有携带口令，`:102` 的回答与原值相同。

**`logs/resume.jsonl:67`、`:85`、`:89`、`:102`：**

```jsonl
{"id":"6220-2","type":"prompt","message":"Remember passcode LV-987573. Reply OK."}
{"type":"_poc","event":"process_exit","pid":6220,"returncode":0,"killed":false}
{"id":"4812-2","type":"prompt","message":"What passcode did I ask you to remember? Reply only with it."}
{"type":"message_end","message":{"role":"assistant","content":[{"type":"text","text":"LV-987573","textSignature":"{\"v\":1,\"id\":\"msg_0a429dbb65d18308016aff9b112a1087d08f51dac76aa30458\",\"phase\":\"final_answer\"}"}],"api":"openai-responses","provider":"chatflowsai","model":"gpt-6.2-sol","usage":{"input":4449,"output":8,"cacheRead":0,"cacheWrite":0,"reasoning":0,"totalTokens":4457,"cost":{"input":0,"output":0,"cacheRead":0,"cacheWrite":0,"total":0,"totalFromProvider":false}},"stopReason":"stop","timestamp":1795136217928,"responseId":"resp_0a429dbb65d18308016aff9b102a4c87d0853127903a63b4f0","rawStopReason":"completed","durationMs":5130,"thinkingLevel":"low"}}
```

## Steer：部分支持：仅排队

首个文本增量后立刻发送命令，Pi 在首轮结束前应答 `queued`。`logs/steer.jsonl:179` 才是首个 `turn_end`（模型数到 70，`stopReason: "stop"`）；`:180` 开启下一轮，`:183` 才收到作为用户消息的插话，`:190` 输出 `STEERED`。这证明运行中可以入队，但不能证明当前模型调用被打断。`logs/steer.jsonl:195` 和 `run-hark.txt` 的 `pass` 是旧逻辑误判：只因首轮未数满 200 就计为通过。现按实际交付时序判为部分支持。需要硬中断当前轮时，已实测 `clear_queue` 后跟 `abort` 有效，见下文。

**`logs/steer.jsonl:35`、`:36`、`:56`、`:180`、`:183`、`:190`：**

```jsonl
{"type":"message_update","usage":{"input":0,"output":0,"cacheRead":0,"cacheWrite":0,"totalTokens":0,"cost":{"input":0,"output":0,"cacheRead":0,"cacheWrite":0,"total":0}},"assistantMessageEvent":{"type":"text_delta","contentIndex":1,"delta":"1"}}
{"id":"33764-3","type":"steer","message":"Stop counting; reply only STEERED."}
{"id":"33764-3","type":"response","command":"steer","success":true,"data":{"disposition":"queued"}}
{"type":"turn_start"}
{"type":"message_end","message":{"role":"user","content":[{"type":"text","text":"Stop counting; reply only STEERED."}],"timestamp":1795136233593}}
{"type":"message_end","message":{"role":"assistant","content":[{"type":"text","text":"STEERED","textSignature":"{\"v\":1,\"id\":\"msg_024390bd112d7028016aff9b2174bc87d09164e49591fbfff5\",\"phase\":\"final_answer\"}"}],"api":"openai-responses","provider":"chatflowsai","model":"gpt-6.2-sol","usage":{"input":4726,"output":7,"cacheRead":0,"cacheWrite":0,"reasoning":0,"totalTokens":4733,"cost":{"input":0,"output":0,"cacheRead":0,"cacheWrite":0,"total":0,"totalFromProvider":false}},"stopReason":"stop","timestamp":1795136233881,"responseId":"resp_024390bd112d7028016aff9b1fe7bc87d0aa215e0b74283f74","rawStopReason":"completed","durationMs":5446,"thinkingLevel":"low"}}
```

## Compact：通过

`run-hark2.txt` 补跑中，首次压缩遇到 429，按 `logs/compact.jsonl:128` 等 65 秒再试。RPC 返回成功，活动 `messageCount` 从 7 降到 3，压缩后仍能答出 `LV-210045`。响应另报告 `tokensBefore=4469`、`estimatedTokensAfter=200`；后者是 Pi 的估算，不是后续请求的实际输入用量。

局限：本次刻意把 `keepRecentTokens` 设为 `0`，并用定向 `customInstructions` 要求保留项目口令。这是短对话，压缩前最后一轮和压缩后首轮的实际 `usage.input` 分别为 4464 和 4633（`logs/compact.jsonl:118`、`:148`），不降反升，不能据此声称节省 token。摘要一处保留了正确口令，split-turn 小节却写了 “No project code was provided.”（`:131`），口令答对不代表摘要内部一致。

**`logs/compact.jsonl:123`、`:130`–`:134`、`:148`：**

```jsonl
{"id":"24336-5","type":"response","command":"get_state","success":true,"data":{"model":{"id":"gpt-6.2-sol","name":"GPT-6.2 Sol","api":"openai-responses","provider":"chatflowsai","baseUrl":"https://ai.chatflowsai.com/v1","reasoning":true,"input":["text"],"cost":{"input":0,"output":0,"cacheRead":0,"cacheWrite":0},"contextWindow":1050000,"maxTokens":128000},"thinkingLevel":"low","isStreaming":false,"isCompacting":false,"steeringMode":"one-at-a-time","followUpMode":"one-at-a-time","sessionFile":"D:\\Lavender\\experiments\\pi-rpc-poc\\.rpc-run-9akidw6y\\compact-sessions\\2026-11-20T01-02-53-017Z_01a1f67a-4e58-76d2-beb2-d3bb462b0b53.jsonl","sessionId":"01a1f67a-4e58-76d2-beb2-d3bb462b0b53","autoCompactionEnabled":false,"messageCount":7,"pendingMessageCount":0}}
{"type":"compaction_start","reason":"manual"}
{"type":"compaction_end","reason":"manual","result":{"summary":"## Goal\nRecord and acknowledge the project code and color.\n\n## Constraints & Preferences\n- The user requested the exact reply `OK` for each detail.\n\n## Progress\n### Done\n- [x] Acknowledged both project details with `OK`.\n\n### In Progress\n- (none)\n\n### Blocked\n- (none)\n\n## Key Decisions\n- (none)\n\n## Next Steps\n1. No action pending.\n\n## Critical Context\n- Project code: `LV-210045`\n- Project color: `amber`\n\n---\n\n**Turn Context (split turn):**\n\n## Original Request\nThe user stated that the project city is Lima and asked for the exact reply `OK`.\n\n## Progress So Far\n- The user specified Lima as the project city. No assistant reply is shown.\n\n## Context Needed to Continue\n- Project city: `Lima`.\n- No project code was provided.","firstKeptEntryId":"15529334","tokensBefore":4469,"estimatedTokensAfter":200,"usage":{"input":9288,"output":178,"cacheRead":0,"cacheWrite":0,"reasoning":0,"totalTokens":9466,"cost":{"input":0,"output":0,"cacheRead":0,"cacheWrite":0,"total":0,"totalFromProvider":false}},"details":{"readFiles":[],"modifiedFiles":[]}},"aborted":false,"willRetry":false}
{"id":"24336-7","type":"response","command":"compact","success":true,"data":{"summary":"## Goal\nRecord and acknowledge the project code and color.\n\n## Constraints & Preferences\n- The user requested the exact reply `OK` for each detail.\n\n## Progress\n### Done\n- [x] Acknowledged both project details with `OK`.\n\n### In Progress\n- (none)\n\n### Blocked\n- (none)\n\n## Key Decisions\n- (none)\n\n## Next Steps\n1. No action pending.\n\n## Critical Context\n- Project code: `LV-210045`\n- Project color: `amber`\n\n---\n\n**Turn Context (split turn):**\n\n## Original Request\nThe user stated that the project city is Lima and asked for the exact reply `OK`.\n\n## Progress So Far\n- The user specified Lima as the project city. No assistant reply is shown.\n\n## Context Needed to Continue\n- Project city: `Lima`.\n- No project code was provided.","firstKeptEntryId":"15529334","tokensBefore":4469,"estimatedTokensAfter":200,"usage":{"input":9288,"output":178,"cacheRead":0,"cacheWrite":0,"reasoning":0,"totalTokens":9466,"cost":{"input":0,"output":0,"cacheRead":0,"cacheWrite":0,"total":0,"totalFromProvider":false}},"details":{"readFiles":[],"modifiedFiles":[]}}}
{"id":"24336-8","type":"get_state"}
{"id":"24336-8","type":"response","command":"get_state","success":true,"data":{"model":{"id":"gpt-6.2-sol","name":"GPT-6.2 Sol","api":"openai-responses","provider":"chatflowsai","baseUrl":"https://ai.chatflowsai.com/v1","reasoning":true,"input":["text"],"cost":{"input":0,"output":0,"cacheRead":0,"cacheWrite":0},"contextWindow":1050000,"maxTokens":128000},"thinkingLevel":"low","isStreaming":false,"isCompacting":false,"steeringMode":"one-at-a-time","followUpMode":"one-at-a-time","sessionFile":"D:\\Lavender\\experiments\\pi-rpc-poc\\.rpc-run-9akidw6y\\compact-sessions\\2026-11-20T01-02-53-017Z_01a1f67a-4e58-76d2-beb2-d3bb462b0b53.jsonl","sessionId":"01a1f67a-4e58-76d2-beb2-d3bb462b0b53","autoCompactionEnabled":false,"messageCount":3,"pendingMessageCount":0}}
{"type":"message_end","message":{"role":"assistant","content":[{"type":"text","text":"LV-210045","textSignature":"{\"v\":1,\"id\":\"msg_06a6e1bf7c484411016aff9ccf275887d087853ae6b52ad399\",\"phase\":\"final_answer\"}"}],"api":"openai-responses","provider":"chatflowsai","model":"gpt-6.2-sol","usage":{"input":4633,"output":8,"cacheRead":0,"cacheWrite":0,"reasoning":0,"totalTokens":4641,"cost":{"input":0,"output":0,"cacheRead":0,"cacheWrite":0,"total":0,"totalFromProvider":false}},"stopReason":"stop","timestamp":1795136664920,"responseId":"resp_06a6e1bf7c484411016aff9cce1ef887d0b7a98f5ea9b3a66a","rawStopReason":"completed","durationMs":4153,"thinkingLevel":"low"}}
```

## Usage：通过

`run-hark2.txt` 的同会话两轮都从成功的 `message_end` 取到数字；第二轮在 429 后重试成功（`logs/usage.jsonl:70`）。字段原名：`input`、`output`、`cacheRead`、`cacheWrite`、`reasoning`、`totalTokens`，以及 `cost.input`、`cost.output`、`cost.cacheRead`、`cost.cacheWrite`、`cost.total`。本实验的 `models.json` 没配单价，且 `cost.totalFromProvider` 为 `false`，所以费用全为 0，不能据此判断账单。两轮的 `cacheRead`、`cacheWrite` 均为 0；固定前缀的后续实测见 Cache 一节。

**`logs/usage.jsonl:55`、`:82`：**

```jsonl
{"type":"message_end","message":{"role":"assistant","content":[{"type":"text","text":"ALPHA","textSignature":"{\"v\":1,\"id\":\"msg_07efc15cf17ce8ad016aff9cec498087d0a7c88920f035864b\",\"phase\":\"final_answer\"}"}],"api":"openai-responses","provider":"chatflowsai","model":"gpt-6.2-sol","usage":{"input":4417,"output":6,"cacheRead":0,"cacheWrite":0,"reasoning":0,"totalTokens":4423,"cost":{"input":0,"output":0,"cacheRead":0,"cacheWrite":0,"total":0,"totalFromProvider":false}},"stopReason":"stop","timestamp":1795136690215,"responseId":"resp_07efc15cf17ce8ad016aff9ceb395487d0abdf2a67ea86251d","rawStopReason":"completed","durationMs":7933,"thinkingLevel":"low"}}
{"type":"message_end","message":{"role":"assistant","content":[{"type":"text","text":"BETA","textSignature":"{\"v\":1,\"id\":\"msg_0c7931f08b4ced4f016aff9d32669c87d0a5d1bda47be53ec3\",\"phase\":\"final_answer\"}"}],"api":"openai-responses","provider":"chatflowsai","model":"gpt-6.2-sol","usage":{"input":4443,"output":6,"cacheRead":0,"cacheWrite":0,"reasoning":0,"totalTokens":4449,"cost":{"input":0,"output":0,"cacheRead":0,"cacheWrite":0,"total":0,"totalFromProvider":false}},"stopReason":"stop","timestamp":1795136763511,"responseId":"resp_0c7931f08b4ced4f016aff9d316c4887d095a4b8e0bf7a34a3","rawStopReason":"completed","durationMs":4939,"thinkingLevel":"low"}}
```

## Abort：通过

`run-hark5.txt` 记录最终重跑成功。此前同一 `logs/abort.jsonl` 中的两次尝试不是协议失败：第一次模型流式返回了简写 `1..1000`，但没有逐行输出连续整数，因此未触发 `clear_queue` 或 `abort`（`:18`–`:28`）；第二次使用更严格的提示（`poc.py:226`），模型声称单次回复限 70 行，拒绝逐行输出 1000 个数（`:82`–`:87`）。因此 Hark 将目标改为 60。

最终尝试在 `:110` 发送 `clear_queue`，在 `:128` 收到成功响应后于 `:129` 发送 `abort`。输出到 11 即停止；`logs/abort.jsonl:135` 记录 `stopReason="aborted"`、`aborted=true`、`abortAcknowledged=true`。同一会话随后回复 `RECOVERED`（`:148`），并在 `:151` 正常结束。结论：先 `clear_queue` 再 `abort` 可以硬中断当前轮，且中断后可在同一会话继续。

**`logs/abort.jsonl:110`、`:128`–`:130`、`:133`–`:135`、`:147`、`:151`：**

```jsonl
{"id":"17940-3","type":"clear_queue"}
{"id":"17940-3","type":"response","command":"clear_queue","success":true,"data":{"steering":[],"followUp":[]}}
{"id":"17940-4","type":"abort"}
{"type":"message_end","message":{"role":"assistant","content":[{"type":"text","text":"1\n2\n3\n4\n5\n6\n7\n8\n9\n10\n11\n"}],"api":"openai-responses","provider":"chatflowsai","model":"gpt-6.2-sol","usage":{"input":0,"output":0,"cacheRead":0,"cacheWrite":0,"totalTokens":0,"cost":{"input":0,"output":0,"cacheRead":0,"cacheWrite":0,"total":0}},"stopReason":"aborted","timestamp":1795139998922,"responseId":"resp_0c96e0f73da581cd016affa9d3a5f087d1b10f6a589f80343b","errorMessage":"OpenAI Responses stream ended before a terminal response event","durationMs":7142,"thinkingLevel":"low"}}
{"type":"agent_settled","aborted":true}
{"id":"17940-4","type":"response","command":"abort","success":true}
{"type":"_poc","event":"abort_observed","target":60,"stoppedAt":11,"stopReason":"aborted","aborted":true,"abortAcknowledged":true}
{"type":"message_update","usage":{"input":0,"output":0,"cacheRead":0,"cacheWrite":0,"totalTokens":0,"cost":{"input":0,"output":0,"cacheRead":0,"cacheWrite":0,"total":0}},"assistantMessageEvent":{"type":"text_end","contentIndex":0,"content":"RECOVERED"}}
{"type":"agent_settled","aborted":false}
```

## Abort Queued（`abort_queued`）：通过

`run-hark6.txt` 记录通过。`logs/abort_queued.jsonl:20` 发送插话，`:29`–`:30` 确认入队；`:33` 的 `clear_queue` 响应列出了被移除的插话，随后在 `:34` 发送 `abort`。`:38` 确认中断，`:40` 记录目标为 60、实际停在 7，`stopReason="aborted"`。同一会话（`:4`、`:58`）随后回复 `RECOVERED`（`:53`），进程以 `returncode=0` 退出（`:59`）。直到进程退出，没有任何助手消息包含 `QUEUED_SHOULD_NOT_RUN`。这次实测表明 `clear_queue` 确实丢弃了排队的插话，先清队列再 `abort` 可作为安全的紧急停止方式。

**`logs/abort_queued.jsonl:20`、`:29`–`:30`、`:33`–`:34`、`:38`、`:40`、`:53`、`:59`：**

```jsonl
{"id":"14284-3","type":"steer","message":"Reply only QUEUED_SHOULD_NOT_RUN."}
{"type":"queue_update","steering":["Reply only QUEUED_SHOULD_NOT_RUN."],"followUp":[]}
{"id":"14284-3","type":"response","command":"steer","success":true,"data":{"disposition":"queued"}}
{"id":"14284-4","type":"response","command":"clear_queue","success":true,"data":{"steering":["Reply only QUEUED_SHOULD_NOT_RUN."],"followUp":[]}}
{"id":"14284-5","type":"abort"}
{"type":"agent_settled","aborted":true}
{"type":"_poc","event":"abort_observed","target":60,"stoppedAt":7,"stopReason":"aborted","aborted":true,"abortAcknowledged":true}
{"type":"message_end","message":{"role":"assistant","content":[{"type":"text","text":"RECOVERED","textSignature":"{\"v\":1,\"id\":\"msg_0e691fe07ea16000016affb83ffd6487d18d5ef744db7415cd\",\"phase\":\"final_answer\"}"}],"api":"openai-responses","provider":"chatflowsai","model":"gpt-6.2-sol","usage":{"input":4462,"output":7,"cacheRead":0,"cacheWrite":0,"reasoning":0,"totalTokens":4469,"cost":{"input":0,"output":0,"cacheRead":0,"cacheWrite":0,"total":0,"totalFromProvider":false}},"stopReason":"stop","timestamp":1795143688249,"responseId":"resp_0e691fe07ea16000016affb83dc2f487d1bec52e19f3d29e1c","rawStopReason":"completed","durationMs":5855,"thinkingLevel":"low"}}
{"type":"_poc","event":"process_exit","pid":14284,"returncode":0,"killed":false}
```

## Cache：字段上报正常，命中不保证

两次均在各自的同一会话内，用约 3000 token 的固定系统提示前缀连续发送三轮短提示。`run-hark3.txt` 的 `cacheRead` 为 `0、2944、2944`（`logs/cache.jsonl:18`、`:34`、`:51`）。`run-hark6.txt` 对应三轮的 `input / cacheRead` 为 `7438 / 0`、`4511 / 2944`、`7472 / 0`（`:77`、`:93`、`:110`）；第三轮未命中，导致“第 2、3 轮都必须命中”的严格断言失败（`:116`）。两次的第 2、3 轮合计命中 **3/4**，所有 `cacheWrite` 都为 0。`cacheRead` 字段上报正确，但上游缓存命中不保证，成本估算不得假设命中。

**`logs/cache.jsonl:22`、`:38`、`:55`：**

```jsonl
{"type":"_poc","event":"cache_usage","turn":1,"sessionId":"01a1f6ab-573d-73ec-95d5-857984a07e38","cacheRead":0,"cacheWrite":0}
{"type":"_poc","event":"cache_usage","turn":2,"sessionId":"01a1f6ab-573d-73ec-95d5-857984a07e38","cacheRead":2944,"cacheWrite":0}
{"type":"_poc","event":"cache_usage","turn":3,"sessionId":"01a1f6ab-573d-73ec-95d5-857984a07e38","cacheRead":2944,"cacheWrite":0}
```

**`logs/cache.jsonl:77`、`:93`、`:110`、`:116`：**

```jsonl
{"type":"message_end","message":{"role":"assistant","content":[{"type":"text","text":"ALPHA","textSignature":"{\"v\":1,\"id\":\"msg_0e227d6ccfeccf00016affb85a144087d18dfd6b9bb6cde0f4\",\"phase\":\"final_answer\"}"}],"api":"openai-responses","provider":"chatflowsai","model":"gpt-6.2-sol","usage":{"input":7438,"output":6,"cacheRead":0,"cacheWrite":0,"reasoning":0,"totalTokens":7444,"cost":{"input":0,"output":0,"cacheRead":0,"cacheWrite":0,"total":0,"totalFromProvider":false}},"stopReason":"stop","timestamp":1795143715315,"responseId":"resp_0e227d6ccfeccf00016affb859091887d19296d7f030c30ac3","rawStopReason":"completed","durationMs":4018,"thinkingLevel":"low"}}
{"type":"message_end","message":{"role":"assistant","content":[{"type":"text","text":"BETA","textSignature":"{\"v\":1,\"id\":\"msg_053da70bcdc72edb016affb85cec0087d1be1dd9f61885ffda\",\"phase\":\"final_answer\"}"}],"api":"openai-responses","provider":"chatflowsai","model":"gpt-6.2-sol","usage":{"input":4511,"output":6,"cacheRead":2944,"cacheWrite":0,"reasoning":0,"totalTokens":7461,"cost":{"input":0,"output":0,"cacheRead":0,"cacheWrite":0,"total":0,"totalFromProvider":false}},"stopReason":"stop","timestamp":1795143719347,"responseId":"resp_053da70bcdc72edb016affb85bc5f887d1b00bee765e6dd9ab","rawStopReason":"completed","durationMs":2998,"thinkingLevel":"low"}}
{"type":"message_end","message":{"role":"assistant","content":[{"type":"text","text":"GAMMA","textSignature":"{\"v\":1,\"id\":\"msg_014301ae958d1676016affb860458487d1b3ed2e40d778c77f\",\"phase\":\"final_answer\"}"}],"api":"openai-responses","provider":"chatflowsai","model":"gpt-6.2-sol","usage":{"input":7472,"output":7,"cacheRead":0,"cacheWrite":0,"reasoning":0,"totalTokens":7479,"cost":{"input":0,"output":0,"cacheRead":0,"cacheWrite":0,"total":0,"totalFromProvider":false}},"stopReason":"stop","timestamp":1795143722358,"responseId":"resp_014301ae958d1676016affb85ea57887d19c1b21c55faa2591","rawStopReason":"completed","durationMs":3691,"thinkingLevel":"low"}}
{"type":"_poc","event":"result","result":"fail: RuntimeError: Expected cacheRead > 0 on turns 2 and 3; got turn 2=2944, turn 3=0"}
```

## 不确定与实际限制

- 现有日志中的 Windows Node 退出断言仅见于**首轮 API 立即报错、随后关闭 stdin** 的路径：四份日志的 `:17`–`:18` 对应首轮 400，`logs/usage.jsonl:36`–`:37` 对应首轮 429。这是观测规律，不是已证实的根因。首轮已成功、之后压缩遭 429 的进程正常退出（`logs/compact.jsonl:73`）；`run-hark2.txt` 对应的两个进程也都以 `returncode=0` 退出，见下方原始日志。
- `--thinking off` 对此模型发送 `reasoning.effort=none`，服务端拒绝，见 `logs/resume.jsonl:13`；有效实跑和当前脚本均使用 `low`。限流确认为服务端按组限制，未验证是否由并发的 T3 请求触发。同一会话重发提示时，失败提示可能留在原始会话历史中。
- `cacheWrite=0` 表示该 provider 在本次事件中没有报告写入量，不等同于证明没有发生底层缓存写入。
- 已在 `D:\Lavender` 用 Windows Git 执行 `git --no-optional-locks status --porcelain=v1 --untracked-files=normal`，与 `.git-status-before.txt` 比对：前后均为 104 条，差异为 0。用 `--untracked-files=all -- experiments` 展开复核，所列文件均在 `experiments/pi-rpc-poc/`；状态输出未见实验目录外新增或新修改的文件。Git 对部分 `.test-*` 目录报告了访问权限警告，未核验其内部。

**`logs/usage.jsonl:36`–`:37`、`logs/compact.jsonl:152`、`logs/usage.jsonl:86`：**

```jsonl
{"type":"_poc","event":"stderr","text":"Assertion failed: !(handle->flags & UV_HANDLE_CLOSING), file src\\win\\async.c, line 76"}
{"type":"_poc","event":"process_exit","pid":14284,"returncode":3221226505,"killed":false}
{"type":"_poc","event":"process_exit","pid":24336,"returncode":0,"killed":false}
{"type":"_poc","event":"process_exit","pid":33012,"returncode":0,"killed":false}
```

**建议路线 A**：跨进程恢复、手动压缩及逐轮用量上报均已通过，普通插话按轮间排队，紧急停止使用已验证可丢弃排队插话的 `clear_queue` → `abort`。成本估算按不命中缓存编制，实际命中后再按上报用量核算。
