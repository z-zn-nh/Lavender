# W5 计划：事件中枢、双账预算、Router 监管与 v4 收尾

**基线：** `worker-pi-rpc` / `8a2a243e`，W4a–W4o 已完成。只做计划，不改实现。证据取自基线的 `git grep -n` 和对应代码/测试；没有运行测试、读取运行库或进行实机复测。表中 Python 路径相对 `src/lavender/`，客户端、测试和文档路径相对仓库根目录。

**目标：** 在保留 W4 的授权、档案袋、续跑/重试与外包边界的前提下，补齐事件合批、日/周预算、Router 熔断和审批角标；先给旧订阅接好确定性归属，再退役 LLM Coordinator。只重做经核实仍缺的部分。

## 已接线 / 缺口

| 候选 / 设计条款 | 已接线（基线文件:行号） | 缺口 / 处置 |
| --- | --- | --- |
| 1. 同卷宗事实合并拍醒，v4 §3 / §5 | `db/repository.py:823–851,853–886` 按每袋游标取有序事实；`tasks/scheduler.py:219–234,285–345` 扫未读、检查 busy/状态/子工；`db/repository.py:952–966` 已能原子排一个续跑。`tasks/tools.py:893–900` 还有直接排 Run 的反馈路径；审批立即唤醒已接 `tasks/scheduler.py:444–465`。 | **缺时间窗口**：同一 tick 多条可碰巧合在一起，不等于跨 tick 防抖；定时 tick、子工结束回调、普通反馈的立即路径要统一口径。W5g；批准、紧急停止等不延迟。Router 后台事件另见 W5y。 |
| 2. 两字中文检索，v4 §8.1 | `memory/tools.py:8–15` 调 `search_archive`；`db/schema.py:150–176` 建 trigram 和聊天插入/回填；`db/repository.py:1340–1368` 对少于 3 字走转义 `LIKE`；`tests/test_memory.py:46–51` 已断言「爬山」命中和通配符按字面匹配。 | **能搜，不缺两字召回**；没有 bigram 倒排/索引查询。W5e 只补显式请求的索引，不重写检索。 |
| 3. 全局日/周花费软硬上限，v4 §8.3 / v3 §7 | Router 的 `model.usage` 在 `router/core.py:280–285`；OpenAI 兼容层记录输入/缓存/输出但没计价（`model/openai_compat.py:428–433`）；Pi 有价格表折算（`worker/pi_rpc.py:213–222`）。`tasks/worker_runner.py:1479,1548–1573` 聚合的是**当前 Run**；独立订阅账见 `tasks/subscriptions.py:51–60,92–105`。 | 无跨会话/任务的日、周聚合与准入，也没有跨 Run 单档案袋累计；Dreaming、Flash 直接调用（`memory/dreaming.py:280–291`、`events/judge.py:77–90`），没有共享闸。W5s–v；订阅冷却、单 Run 熔断不重做。 |
| 4. Watchdog 监管 Router 和句柄，v4 §8.2 / v3 §7 | `router/core.py:521–568` 有撤回/安全门，`router/security.py:683–700` 有删改频率刹车。`router/handles.py:175–179,212–247` 有启动恢复、异常收尾及释放锁；命令超时/杀树见 `router/workspace.py:352–382`。`router/core.py:941–979` 对普通 turn 异常能回话，`worker/watchdog.py:63–144` 的循环/指纹只接内建 Worker（`worker/loop.py:326–359`）。 | 无 Router 当轮重复/震荡及重度越权熔断，无运行中句柄监管或 `_serve` 退出监护；`_act` 循环和异常转工具结果见 `router/core.py:821–839,926–939`。抓网页、搜索还在 async 函数里同步等待（`router/workspace.py:514–515,553–565`），同 loop 监护无法抢占。W5h–j、W5ab；已有关门和错误回话保留。 |
| 5. 30 分钟未处理审批角标，v4 §8.2 | `server.py:79–93,250–271` 已提供默认 30 分钟、可配置且仅 pending 的 `/attention`；`tests/test_task28_b.py:131–156` 已覆盖筛选和配置。主聊立刻出卡已接 `client/src/Chat.tsx:201–231`；头像支持数字角标 `client/src/ui.tsx:101–119`。 | 客户端**没读 `/attention`**，`client/src/App.tsx:224,390–393` 统计全部 pending；`client/src/useWorkspace.ts:55–63,92–125` 无过阈定时刷新。W5d 只接客户端与必要输入校验，不重做端点，不延迟卡片。 |
| 6. 退役旧 LLM Coordinator，v4 §1 / §3 | `server.py:203–205,484–487,592–595` 初始化、允许 opt-in、给 RSS poll 接 owner handler；`coordinator.py:137–150,166–195,221–230` 仍可花 Flash 费用且按外部事件改 Brief。`db/schema.py:298–309` 与 `db/repository.py:1137–1163` 有旧 owner 表；旧卡/历史还被客户端消费（`client/src/taskDetailModel.ts:158–166,220–226`）。 | **仍在执行路径**，不能直接删 import 或无条件回落到 automation。W5l → m → n：先防重、再提供真实键 0 Token 直投、最后摘掉旧模型，保留历史和安全回退。 |
| 7a. 口语禁令，W4n 遗留 | `router/core.py:40–46,771–784` 空台面已有 prefilter，`router/core.py:327–332,361–368,521–535` 校验真实用户来源并在动作前重查撤回。`别再` 已由 `别` 命中。 | **只缺 `不让`、`不准` 等未被覆盖的形式及回归样例**。W5a；不把前缀命中当成正式撤权，不重复加 `别再` 规则。 |
| 7b. 冷却切换复用未决外包卡，W4n 遗留 | `tasks/delegate.py:67–88` 复用同袋第一个 `external_outsource` 卡（是否 pending 未过滤）；`tasks/cooldown_actions.py:134–142,152–167` 新建切换卡可带 `cooldown_episode`；`router/core.py:610–613` 按卡原参数分别派发切换和委托。`tasks/delegate.py:91–113` 核验直接用户批准，执行旧卡原委托。 | **pending 复用、批准只委托不切换已接，不另造审批**；缺此交叉场景回归和客户端反馈：`client/src/Chat.tsx:138–153` switch 即使只收到 `approval_id` 仍 `setChosen`。另外 `tasks/delegate.py:80–84` 返回旧卡不比较 adapter，`tasks/cooldown_actions.py:135–142` 只验批准状态，因而已批准旧卡会在再次点击时放行不同 adapter；历史批准不能被当作任意 adapter 或自动切换授权。W5b。 |
| 8a. 审批头像 `r` | 普通主聊卡已复用 `Avatar`（`client/src/Chat.tsx:216,228–230`），详情页 Router 也已接（`client/src/TaskDetail.tsx:167–180`）。 | **精确定位**：`client/src/SoulEditCard.tsx:57` 的人格修改审批标题仍硬编码 `r`；W5c 只改该卡。 |
| 8b. 英文兜底 | `Something went wrong and I couldn't finish...` 在基线生产源码已不出现；`router/core.py:956–962` → `router/text.py:80–93` 已中文化且保留配额重置信息，`tests/test_router.py:615`、`client/tests/task32.test.mjs:66–71` 已守回归。 | **剔除第一句的主聊修复**，若旧对话/旧包仍出现先核版本。第二句仍在 `server.py:96–103` 的 `_OfflineModel`，不是客户端常量；`client/src/workspaceModel.ts:274–278` 还把后台错误 `reason/error` 原文作为用户文案。W5c 只处理未接路径，不批量改历史。 |
| 9a. 源端键、落盘顺序、已知归属与陌生源，v4 §3 | `db/schema.py:284–295` 有源事件唯一键；`events/pipeline.py:44–91` 有先查重、规则、Flash/PassJudge 的入口（`events/rules.py:12–34`、`events/judge.py:93–103`）。 | pipeline 在 `await`、owner 发派或 automation 动作之后才入库，唯一键不能防并发/崩溃前重复副作用；`coordinator.py:71–80` **按作者/域名**，`events/models.py:12–25` 无真实 `thread_key`；`db/repository.py:899–950` 无外部事实类型。已知事件未走 0 Token 直投；陌生候选非按事件集中筛，匹配 N 条规则可能调 N 次，未配置 Flash 默认直接通过。W5l/m/n/o/y/aa。 |
| 9b. 外部抓取与后台采集，v4 §3 | `router/workspace.py:452–511` 有 `web_fetch` 公开地址检查、重定向检查和读大小限制；RSS 解析与注入 fetch 已有（`events/sources/rss.py:71–118`）。 | `server.py:580–595` 手动 poll 只查 URL 形式；`events/sources/rss.py:26–29` 直接 `urlopen`。尚无常驻增量采集；GitHub/邮箱是 stub（`events/sources/__init__.py:3–4`、`github.py:16`、`email.py:16`，均在 `events/sources/`），也无目录监听接线。W5k/p 做安全公共抓取与首条定时 RSS；其他连接器是真缺口，但各自独立、待用户确认来源和权限，不混入 RSS 切片。 |
| 9c. 自动化新建须走 Router、定时复用旧袋，v4 §3 | 定时/事件共用 `Automation`、`remind/router_work`（`automations.py:52–84,112–139`）；纯提醒直写聊天不花 Token（`:95–101`）；已有 Task 订阅日程可排原任务（`server.py:477–494`、`tasks/scheduler.py:727–765`）。 | `router_work` 在 `automations.py:102–109` **直接造 Task/Brief/Run**，既没 Router 决策也没 Mandate；旧定时续跑生成 `pi.subscription_update`，并非「无变化就纯代码静默」。W5o 收口自动建袋，W5p 先把 RSS 定时监听接成有新条目才发事实。显式用户 `POST /tasks` 与传统生产型定时任务不是陌生事件自动建袋，本轮不改 API 语义。 |
| 9d. 工具懒加载与异步升档，v4 §4.1–4.2 / v3 §2.3 | W4 空台面/热卡（`router/core.py:123–166,766–785`）；工具已分 fast/slow，慢工具提交 Handle 后返回（`:895–921`）；客户端已有**任务**转后台（`client/src/App.tsx:447`）。 | `router/core.py:186–191` 每次序列化全表，`server.py:194–198` 无插件目录/懒加载；`router/handles.py:181–247` 无「句柄 → 档案袋」升档路径。W5q/w；不把已有 Task 的转后台重复实现。 |
| 9e. 长期记忆、项目传承，v4 §4.1 / §8.1 | `model/openai_compat.py:179–231` 已分固定区、PROFILE/INDEX、Epoch 和动态尾；`memory/tools.py:18–38` 可按需读 topic；`memory/dreaming.py:65–79,121–132,377–406` 已有摘要回链、引文校验/水位和夜间流程。 | 无别名表/Router 查别名（`db/schema.py:150–176` 仅原文索引）；Router 没卷宗 `shared/` 专用只读入口（`router/core.py:169–193` 只有状态和卡，`router/workspace.py:568–606` 是通用工作区工具）；经验标记和转正仅提示词（`model/openai_compat.py:123–126`、`memory/dreaming.py:297–317` 无结构化证据校验）。W5f/r/x；不重做 Dreaming 或 Epoch。 |
| 9f. Pi / 外部 Worker 停滞监管，v4 §8.2 | 内建 Worker 已用状态指纹；Pi 的 `kill_pi_for_policy` 和杀树入口在 `tasks/worker_runner.py:803–812`，已用墙钟、用量、额度和 IO 信号；外部适配器可声明不支持事前 hook（`worker/pi_rpc.py:50`、`worker/external.py:82–99`），继续使用 W4 降级。 | 在基线 grep `kill_pi_for_policy` 只有定义，没有生产策略调用；没有为 Pi/外部可观察信号接停滞判断。W5z；不能把 CLI 没回传细粒度轨迹等同于越权或死循环。 |

**不重开 W4：** Mandate、三级转向、状态格、独立草稿和晋升、repo 合并锁、冷清理保护、Worker 槽位、提纲与适配接入按现有行为回归验收。v4 §9 明确延期的 `@任务` 和技能自沉淀不进 W5；不把 GitHub/邮箱/目录监听 stub、厂商插件接口或整核进程级自启写成已交付。

## 每片通用规则

- 每片一个 Worker + 一次独立审核。模型端**总共最多 2 路**（实现/审核都占槽；不等于 W4j 产品运行槽位）。本轮不执行这些切片；以后切片验收仍只用 fake client、fake adapter/子进程、fake 时钟、fixture 和本地临时 DB/仓库，不跑真模型、不联网。
- 单写者，状态与事实同事务，事件保持 append-only；只追加编号 migration，不改旧 migration；变更 schema 时更新 `docs/schema.md`，不重写历史。保留 HTTP/WS、Worker JSONL 和旧 DB 的兼容边界。修改 `constants.py` 的阈值一律注明待实验；没有用户决议不默认打开破坏性或计费开关。
- 所有测试路径、临时环境、日志留在 `D:\Lavender`；后续用 `D:\Lavender\.venv\Scripts\python.exe -B -m pytest`、该轮独立的绝对 `--basetemp` 和 `-o cache_dir=...`，`TEMP`/`TMP` 指向 `D:\Lavender\.live-tmp`。客户端用现有 `client/tests/*.test.mjs` 与本地依赖；不在线安装。需要后续人工客户端复验时使用 W4 指定 Chrome，不在本轮启动。

## 切片

### W5a：空台面口语禁令

- **范围：** 仅扩撤回预筛 `不让/不准` 等无覆盖表达；`别再` 加回归不加重复分支。保留正常分类、真实用户校验和动作前二次检查。
- **改动文件：** `router/core.py`、`tests/test_router_fast_lane.py`。
- **验收：** 空台面真实禁令不走直答捷径；非禁令、引用和 untrusted 输入不能新增撤权；本轮已挂起动作仍遵守撤权规则。
- **新增测试：** 参数化口语、引用/双重否定、模拟后到撤回的已有用例扩展；普通问句仍一次模型调用。
- **风险：** 中文裸匹配误触分类；区别「触发分类」与「立即撤权」。

### W5b：冷却切换和旧外包卡的边界

- **范围：** 切换遇旧 pending 卡只返回同卡并提示「请先处理原委托，尚未切换」；原卡批准只执行其原委托/直派。新建专属切换卡才可依卡上原 episode/adapter 自动应用；重复用户点击、过期 episode、不同 adapter 均重新核验，旧卡最多授权其明示 adapter 范围。
- **改动文件：** `tasks/cooldown_actions.py`、`tasks/delegate.py`（只收紧必要的查询/范围）、`client/src/{Chat.tsx,taskDetailModel.ts}`、`tests/test_inbox.py`、`client/tests/task33.test.mjs`。
- **验收：** 无第二张 pending 卡，无暗中换 adapter/排手递手 Run；API 响应区分已排队和只等卡；拒绝/过期后 UI 不误报已选择。
- **新增测试：** 旧 pending → 重复点击复用 → 批准只建原子工；旧已批准与目标 adapter 不同；专属同 episode 卡仍切换一次；客户端两种结果与拒绝状态。
- **风险：** 同袋「问一次」可能被当成全局长期授权；不改原审批参数和信任事件。若另需新 adapter 的授权，按拍板项 2 执行。

### W5c：人格审批头像与可见中文兜底

- **范围：** `SoulEditCard` 用现有 Lavender `Avatar`；离线回应和默认错误卡用明确中文，分别说未连接模型和本次未完成。原始错误只用于脱敏诊断，不从通用卡直接渲染；保留结构化配额提示与连接操作。
- **改动文件：** `client/src/SoulEditCard.tsx`、`client/src/workspaceModel.ts`、`server.py`（离线分支）、`client/tests/{task32,workspaceModel}.test.mjs`、后端离线路径测试（新增 `tests/test_offline_reply.py`）。
- **验收：** 两种审批卡均无字母假头像；无模型设置时主聊中文，异常卡不透传英文异常；正常回复、用户原话和历史不翻译。
- **新增测试：** 人格卡头像组件回归；无 API key 的消息应答；带英文/空 `reason` 的错误卡及已有中文配额用例。
- **风险：** 隐藏原始错误前应保留 `needsConnection` 分类能力，不让本地化遮住有效的用户指引。

### W5d：接通逾期审批角标

- **范围：** 客户端读取 `/attention` 独立于工作区大刷新；挂载、重连/回到前台、审批事件和有限频率的计时刷新。头像用逾期 pending 数；主聊和侧栏仍显示所有未决审批。
- **改动文件：** `client/src/api.ts`、`client/src/useWorkspace.ts` 或专用 hook、`client/src/App.tsx`、`client/tests/attention.test.mjs`；若需拒绝非有限配置，仅补 `server.py` 和 `tests/test_task28_b.py` 的校验。
- **验收：** 未到 30 分钟不计，到了不需要有新 WS 事件即可增，处理后消；会话可见性与卡片一致，旧版本端点不影响聊天，断线不能让旧响应覆盖新状态。
- **新增测试：** 假时钟跨阈值、不发重复请求、决定后清除、重连竞态、失败不阻断其他刷新。
- **风险：** 时钟偏差和跨会话计数；以服务端 UTC 判定，客户端只刷新和按可见范围过滤。不加 OS 推送或重复聊天提醒。

### W5e：两字中文 bigram 索引

- **范围：** 追加可重建的两汉字相邻索引，历史聊天和 Router 回复回填、后续随原文事件增量写；只让两个连续汉字查询走新索引，其他查询沿用 trigram/转义 LIKE。
- **改动文件：** `db/schema.py`、`db/repository.py`、`docs/schema.md`、`tests/test_memory.py`。
- **验收：** 新旧库结果集合、会话范围、排序/limit/snippet 不变；单条文字内同词重复不会产多条命中；验证两字分支走索引，无分词依赖。
- **新增测试：** migration/backfill 幂等、插入后命中、同词跨会话、非连续字/标点不误命中、`%_` 与长查询回归。
- **风险：** 回填时长/体积；在 fixture 上记录索引大小和执行计划，避免将一字和所有语言也索引。回退时保留派生表、不碰原文。

### W5f：记忆别名精确查询

- **范围：** 增加用户明确维护的别名到主题/规范检索词映射；先精确查别名未命中再走原查询，不从模型历史自动授予或写别名。
- **改动文件：** `db/schema.py`、`db/repository.py`、`memory/tools.py`、`docs/schema.md`、`tests/test_memory_aliases.py`。
- **验收：** 短缩写可定位正确主题或搜索词，不展开一串别名、不改变已有检索契约；旧库和无映射仍可读。
- **新增测试：** 大小写/边界、重名冲突、会话隔离策略、伪造或非授权输入只读。
- **风险：** 别名暴露跨会话主题或被 untrusted 内容写入；首版用受信管理入口，不加客户端编辑器。

### W5g：同卷宗普通事实防抖

- **范围：** 按 `(conversation_id, task_id)` 从已落库的未读事实计算窗口，只合并拍醒、不合并/丢弃原文，不提前推进 cursor。建议 1 秒静默窗、首条后最多等 3 秒【待实验】，受现有 tick 精度限制。把普通反馈、子工回执与周期扫描收敛到同一判定；审批成功、明确答复/紧急停止、立即模式及授权撤回不经窗。
- **改动文件：** `tasks/scheduler.py`、`tasks/tools.py`、`constants.py`、`tests/test_dossier_inbox.py` 或新增 `tests/test_wake_batch.py`。
- **验收：** 跨 tick 事实只排一次，按原顺序全投递；重启从 DB 重算、有 busy/pending 不重复；其他袋独立。沿用 W4 的资格、子工依赖和审批门，不能由外部事实替答、越权唤醒。
- **新增测试：** 窗内三条跨 tick、窗外第二批、持续追加触及最长等待、两袋隔离、关闭重开、审批即时、在途事实不丢。
- **风险：** 仅改变普通事实时间语义；热/温转换和 no-resume 降级仍用原规则。W5m 补外部事实入口而不是另挂计时器。

### W5h：Router 当轮熔断

- **范围：** 抽取可复用的受限循环判定，Router 以一轮为界追踪工具/参数签名、重复错误、震荡或有进展的状态指纹；同类重度越权重复则刹车，普通门禁或等待审批不计重复越权。结构化中止保留已落账副作用，不喂本轮失败工具轨迹、不自动重放；发一条安全中文通知。
- **改动文件：** `router/core.py`、`router/tools.py`、`router/watchdog.py`（新）、`constants.py`、`tests/test_router_watchdog.py`。
- **验收：** 熔断绕开 `_act` 的通用异常→工具结果循环，当前未处理意图进入等待用户，下一轮可对话；已执行效应记账保留；单次慢调用不因墙钟被强杀。
- **新增测试：** 同参数/错误、A-B 震荡、同类重越权、正常重复有进展、普通审批沿用、下一轮成功且未重放旧动作。
- **风险：** 不能因不信任的参数或错误文本污染审计；哈希/裁剪签名，限制显式观测窗口，不扩大授权。

### W5i：异步句柄监管与清理

- **范围：** 用现有 `ToolContext.checkpoint/perform`、输出活动和工具的明示预算/心跳契约看护运行中的 handle，识别重复/预算/确实失联。仅取消对应协程和已登记的工具子进程树，等待退出后放资源锁；不因无进度的单次慢等待或排锁时间强杀。
- **改动文件：** `router/handles.py`、`router/tools.py`、`router/workspace.py`（命令的退出清理）、`router/watchdog.py`、`tests/test_handle_watchdog.py`。
- **验收：** 状态/终结通知只写一次，释放锁使后续句柄可进；撤权与预算错误不可重试，不抹掉已发生的 effect；半启动和取消前未进入协程都收尾。
- **新增测试：** 假进程树清理、任务竞争/启动竞态、重复 checkpoint、心跳断、慢但健康、下一把锁可获得。
- **风险：** 协程取消不等于线程或子进程退出；不得报告已杀死不可取消的 I/O，晚到返回值不能再触发动作。

### W5j：Router 服务协程异常恢复

- **范围：** 给 `_serve` 加寿命监护，区分正在等待模型/工具、真正退出、主动关机。仅异常退出有限退避重建 worker loop；失败当轮消息和 completion 的处理与 W5h 对齐，恢复不重放副作用。同步网络瓶颈由 W5ab 移出 event loop。
- **改动文件：** `router/core.py`、`router/watchdog.py`、`constants.py`、`tests/test_router_recovery.py`。
- **验收：** `_serve` 在 turn 外异常时之后仍能受理新消息；不会同时启动两个 Router listener，也不会在 shutdown 后重生。只承诺同进程内可调度的失败恢复，整进程/事件循环硬挂留给外部进程监护。
- **新增测试：** 外层异常、持久故障退避和一次通知、正常慢调用、关机竞态、未完成消息/回执不重复执行。
- **风险：** 无抑制会崩溃重启空转；HTTP 模型线程有传输边界，取消 asyncio await 不等于停止计费。

### W5k：统一外部抓取防护

- **范围：** 提取现有 `web_fetch` 公网抓取传输层供 RSS 共用，RSS 获取有尺寸上限的原 XML，不走 HTML stripping；校验目的地址及每跳的最终连接目标，严格来源模式不放宽到内网。不改 Router 执行档位。
- **改动文件：** `router/workspace.py`、`events/sources/rss.py`、共享抓取模块（如需要）、`tests/test_task28_d.py`、已有抓取校验测试。
- **验收：** fake resolver/transport 下拒绝非公网、未校验的重定向/连接、不完整/超尺寸 RSS；解析收到的是原 XML。既有兼容代理例外不自动继承给来源轮询。
- **新增测试：** 初始地址与重定向检查、连接前校验、大小上限、合法 RSS/Atom。
- **风险：** 只在 HTTP 调用前查 DNS 不足以约束实际连接；不因兼容失败回退到裸 `urlopen`。不在验收访问任何地址。

### W5l：源事件先持久化和幂等投递

- **范围：** 先按规范来源+上游唯一 ID 在单写者内登记接收及可恢复的分流状态，再允许规则、judge 和执行；副作用只用幂等投递键提交。兼容现有 `source_events` 查询/响应，需新状态用追加 migration 或独立投递记录，不重跑已终结历史。
- **改动文件：** `events/pipeline.py`、`db/repository.py`、`db/schema.py`（若需）、`docs/schema.md`、`tests/test_task28_d.py`。
- **验收：** 两个并发 poll、接收后异常、投递成功后重启，最终同一条业务事实/动作最多一次；只有未确认记录可恢复。历史 owner 模型未切走前，不自动重放不确定已执行的旧结果。
- **新增测试：** async barrier 下重复投递、各事务边界的故障注入、历史行兼容、持久化不跨 await 持事务。
- **风险：** 进程崩溃可能让模型请求结果不确定；保守处理重复收费，不把一次模型调用当作数据库事务的一部分。

### W5m：新订阅键与确定性 owner 接力

- **范围：** 为 `SourceEvent` 增加可信连接器提取的真实 `thread_key`；RSS 用规范 feed 标识加上游 item ID（整 feed 订阅用显式 feed 作用域，不能按作者/域名）；其他来源暂只定义 PR/邮件 Thread-ID 等契约。新增明确绑定入口；已知 owner 0 Token 投有序 `untrusted` 外部事实且允许符合条件的袋经 W5g 唤醒。传入内容不能伪造来源身份或扩大权限。
- **改动文件：** `events/{models,pipeline}.py`、`events/sources/rss.py`、`db/repository.py`、`tasks/scheduler.py`、`tests/test_task28_d.py`、`tests/test_dossier_inbox.py`（若存新表，同步 `db/schema.py` 和 `docs/schema.md`）。
- **验收：** 同作者/域名的另一资源不匹配，确切键不调 Flash；重复/重启不双投；不版本化 Brief/Mandate，不把已知失效绑定静默当成陌生事件。已决审批/答案等仍走各自信任路径。
- **新增测试：** 同域/同作者、不同 feed 同 GUID 隔离、已知 warm rework、一条事实多 poll、等待批准/待答不被外部事实解锁。
- **风险：** 不能从旧粗键猜真实键；不可信是事实正文，连接器与用户授权确认过的路由元数据由核心校验。匹配不了的旧 owner 按 W5n 隔离。

### W5n：安全摘除旧 LLM Coordinator

- **范围：** 先在备份副本做只读 inventory（启用位、owner、当前 Brief/历史、待处理事件）；可证明真实键且目标有效的绑定才迁移，其他待重新绑定，审计并停用，不静默丢弃或转发到自动建袋。切换窗先停旧 ingest、核对事件游标，再去掉 server 初始化和 `owner_handler` 的旧模型实现；最后删除无引用的 `coordinator.py`。`POST /tasks` 兼容保留字段形状，但 `coordinator:true` 明确报停用，不新建任务；旧 DB 字段、表、事件、WS 客户端历史显示保留。
- **改动文件：** `server.py`、`coordinator.py`、`models/api.py`、`events/pipeline.py`、`README.md`（兼容/回滚说明）、`tests/test_task28_e.py`；有迁移则 `db/{schema,repository}.py`、`docs/schema.md`。
- **验收：** 新进程不初始化/调用旧模型，Flash judge 不受误删；已迁移 owner 依旧投新事实；模糊旧绑定隔离；历史旧客户端可读，旧 Brief 版本不被悄悄回退。切换前可复用验证过的备份；切换后若回退先止入流/保留新增事实再按手册恢复，不能拿旧二进制直接读新 schema（`db/schema.py:352–354`）。
- **新增测试：** 旧库升级/重复迁移、确切与模糊绑定、旧历史可见、兼容请求失败不建 Task、Flash fake 只用于独立 judge、恢复演练用副本。
- **风险：** 重启/降级丢新事实或复活有风险的旧自动改 Brief；默认向前修复，需用户确认才恢复兼容快照，不双跑旧新路由。

### W5o：自动化新建档案袋由 Router 负责

- **范围：** 将 `router_work` 的直接 Task 写入替换成结构化 Router 待办，时间或源事件有稳定触发键，沿用已授权自动化规则的可验证来源；提醒路径仍 0 Token。Router 决策建袋时从真实用户设定锚定 Mandate，缺授权则问，不伪造 `user_typed`。陌生事件初筛策略单独在 W5aa 收口。
- **改动文件：** `automations.py`、`events/pipeline.py`、`router/core.py`、`tasks/tools.py`、`tests/test_task28_{c,d}.py`。
- **验收：** 自动化 tick 或 ingest 不能直接建袋；有有效来源时通过 Router 建一次，同一触发键不重复入队，规则不含写/花费授权不自动放宽。
- **新增测试：** 时间/事件两条触发链、同触发重放、无授权/伪造授权/规则禁用、纯提醒与闲时零模型。
- **风险：** 旧自动化来源没保存用户话语，可继续纯提醒，但模糊的执行规则须用户确认；发布顺序不允许旧直接建袋和新队列并行消费。

### W5p：首个定时监听接真实订阅（RSS）

- **范围：** 用统一自动化计时配置为 RSS 加 opt-in 的非阻塞轮询和持久游标/去重，手动和后台共用 W5k/l/m。已有卷宗的监听只投新事实，空/失败只留受限运行记录，不新建袋。若源不支持游标，允许复用稳定 ID 去重与 ETag 等条件拉取。
- **改动文件：** `events/sources/rss.py`、`automations.py`、`tasks/scheduler.py`、`server.py`、`tests/test_rss_watch.py`。
- **验收：** 重启继续、同一 feed 不重叠轮询、一个 feed 失败不阻断调度，停用立即停止后续轮询；重复/无新条目零模型。无外部来源配置时不自动联网。
- **新增测试：** 注入 fetch/时钟覆盖无变化、新条目、重启、失败重试与限速、同 feed 重入、禁用/关机。
- **风险：** 拉取频率、首启动历史洪泛、网络暴露；首次默认只建基线或按明确设定拉历史。GitHub、邮件、目录监听不在这一片实现。

### W5q：Router 插件定义懒加载

- **范围：** 核心工具 schema 常驻，插件仅稳定一行索引；按需加载当前 turn 的白名单描述，执行沿用已有 gate/slow handle，不加载任意路径或运行第三方安装。先用假浏览器/邮件插件测通；接已有真实提供者时单独审核授权。
- **改动文件：** `router/{core,tools}.py`、`router/plugins.py`（新）、`model/openai_compat.py`、`tests/test_router_plugins.py`。
- **验收：** 空台面仍一次直答；未加载看不到详细 schema 也执行不了，已加载工具也不绕过审批、资源锁或网络门；无跨轮残留。JSON 请求中核心工具与稳定系统段不随插件顺序变化。
- **新增测试：** schema before/after、未知插件、伪造工具调用、插件慢句柄与审批、下轮卸载。
- **风险：** 工具可见和可执行集合必须一致；审批续跑用已验证的已登记工具，不能把插件名当授权。

### W5r：Router 按需查看卷宗共享成果

- **范围：** 加最小只读工具，按当前会话的可见 Task 查 core 已晋升的 `shared/` 产物及结论，冷态只读薄账指针。不读 drafts、任意路径、不自动把成果常驻上下文。
- **改动文件：** `tasks/tools.py`（或专用 `router` 模块）、复用 W4 安全路径/晋升索引、`tests/test_router_shared_lookup.py`。
- **验收：** 用户追问能读本袋已晋升结果；冷态不重新开工；跨会话、越界链接、重解析点、未晋升材料被拒；返回长度有限且标为资料。
- **新增测试：** 两袋隔离、冷袋缺目录、链接/换路径、未验收产物、下一轮无自动注入。
- **风险：** 过宽文件读取会绕开黑板/安全门；不能把结果文本当用户授权。

### W5s：按量账和日/周预算判定

- **范围：** 基于 SQLite 加可重放的按量调用凭证、去重与跨任务/会话聚合，不重复总加 `model.usage` 与 `worker.usage`。明示 provider/model/价格版本、输入/命中/输出、记账时间、归因、未知费用；以整数微单位计算。建议按 `Asia/Shanghai` 自然日/周一归零；全局日/周、单袋累计与现有 Run 限额分开，取最严准入决策。
- **改动文件：** `model/budget.py`（新）、`db/{schema,repository}.py`、`models/common.py`（必要的契约字段）、`constants.py`、`docs/schema.md`、`tests/test_cost_budget.py`。
- **验收：** 软限每窗口只提醒一次但不挡；硬限下拒绝新预留、结算后释放，跨实例重启不绕过；未知金额不是 $0；订阅账不计入。配置无效明确报错，历史不可可靠计价的仅保留作历史，不静默填造。
- **新增测试：** 两任务/两会话与前后台汇总、日/周边界、缓存命中、软硬线相交、两个并发预留、重启及未知结算。
- **风险：** 不能靠「结束后才总计」声称硬上限；依可核实价格及输入/输出界预占，在途不可核实计费采用保守隔离，人工核销另行审计。

### W5t：核心内模型调用接预留与截止

- **范围：** 在核心 ModelClient 接入 Router（含 classify/act/epoch）、Dreaming、外事件 Flash judge；旧 Coordinator 已走 W5n，不保留收费后门。传输重试也须受准入/预留约束，响应验证失败但已收费的用量仍结算；阻断用结构化 `budget_blocked`（非 429、不可重试），输出 reset 时间和已暂停原因。
- **改动文件：** `model/{budget,openai_compat}.py`、`server.py`、`router/{core,text}.py`、`events/judge.py`、`memory/dreaming.py`、`tests/test_core_budget.py`。
- **验收：** 超限不发请求，途中到线不再开启后续付费轮；Dreaming/Flash 不自行重试，水位和可恢复源事件不误标已完成；已有 429 供给商语义不变；零模型提醒/审批/停止不被切断。
- **新增测试：** fake 采集四种 phase 与 Flash、Dreaming 被挡且不推进、两路竞争、失败结算、中文提示与无重试。
- **风险：** `asyncio.to_thread` 取消后请求仍可能在飞；不提前释放预留、不宣称退款。缺价格/输出界的付费入口在开启硬限时不放行。

### W5u：内建按量 Worker 接同一预算门

- **范围：** 调度器 pre-spawn 先筛，逐次内建模型调用通过核心准入/结算握手（保留版本兼容，核心仍是唯一 DB writer），用 run/call ID 幂等归因；不能在子进程各算一份总账。保留 W4 授权；超限暂停/报告并复用既有 kill/草稿回滚机制，不归入自动重试。
- **改动文件：** `tasks/{scheduler,worker_runner}.py`、`worker/loop.py`、`models/worker.py`、`tests/test_worker_budget.py`。
- **验收：** 两个不同档案袋及 Router 共用额度；越线之后现存 Worker 不发下一次请求。原运行中的不可逆效应仍记墓志铭；无持续排队自旋/重复通知；窗口重置后只准入可安全续跑的任务，不自动重放手动外部动作。
- **新增测试：** 两 fake 工人抢额度、旧协议 fail-closed、已运行 worker 下一轮受挡、硬停不重试/回滚、只读本地脚本不受影响。
- **风险：** SDK 和 worker 自动重试绕门；核心无响应的握手要保守失败。第一版如果没有逐请求握手，就不能对该路径开付费硬限下的无约束运行。

### W5v：按量 Pi 和不透明适配器的准入

- **范围：** Pi 若为按量，显式路由到全局账，消费可靠的 usage delta；提交续跑/启动前使用可执行的费用上界预留，报告缺失或撞线用核心终止，不把订阅用量换算成 API 花费。无法约束单次子调用或确认归属的按量适配器，在硬限开启时默认不放行，提示切换或补配置（不是 429）。
- **改动文件：** `tasks/{scheduler,worker_runner,subscriptions}.py`（必要处）、`worker/pi_rpc.py`、`tests/test_pi_budget.py`。
- **验收：** 透明按量路径不双算、重复 usage 不增账、硬停不自动重试；订阅 wait/reset/switch 仍只用其独立账；没有可证明上界就不能宣称严格硬限。
- **新增测试：** fake Pi 两种计费模式、重放 usage、损失 usage、退出竞态、预留不足不启动、未认证旧适配器不绕过。
- **风险：** Pi/外部 CLI 的 SDK 或自动轮次可能先消费再报告；建议不为 W5 引入代理/凭证转发，若现协议给不出可执行上界则标为不支持严格硬限。

### W5w：轻后台句柄一键升档

- **范围：** 给可交接、可安全停止的句柄加显式用户升档（不自动升档），由 Router 的核心入口用用户原话和已经落盘的结果路径建袋，先止住旧动作再交接，不让同资源两边同时执行。先支持单个类型，不泛化不可重放的外部副作用。
- **改动文件：** `router/{handles,core}.py`、`server.py`、`tasks/tools.py`、`client/src/api.ts`、`client/src/Chat.tsx`、`tests/test_handle_promotion.py`、`client/tests/task33.test.mjs`（或专用测试）。
- **验收：** 点击前仍无档案袋；重复/句柄刚完成只产生一个结果，不自动重跑旧动作；保持原权限，不用模型拼 Brief。
- **新增测试：** 成功提升、完成/取消竞态、拒绝无原话/不安全副作用、稳定路径、按钮结果态。
- **风险：** 继续和重放不同；旧结果及实际 effect 必须随交接，未确认外部执行时拒绝提升。

### W5x：Dreaming 经验标记显式校验

- **范围：** 只对新产生的经验候选收结构化 `run_id`/可信用户确认引用；无可信交叉验证时持久化为「推断」，仅不同已验证 Run 或真实用户确认可转正，禁止写 PROFILE。沿用原有归档输入、引文校验和回滚水位，不读 Worker 原始输出。
- **改动文件：** `memory/dreaming.py`、`model/openai_compat.py`（Dreaming 的 schema）、`tests/test_dreaming.py`。
- **验收：** 模型自造的 ID、同 Run 复读、转述确认不能转正；用户确认仍可更新主题；旧自由文本主题不自动批量重写。
- **新增测试：** 无/伪造/重复证据、合法用户确认、禁止入档案、文件回滚保持水位一致。
- **风险：** 提示词或内容相似不是独立证据；跨 Run 匹配不可靠时宁可保持推断，首版不做技能自沉淀。

### W5y：Router 后台来源事件合批

- **范围：** 仅对 W5o 生成的可延迟外部待办按会话/明确分组复用短窗语义，保留逐事实 ID 和 trust；在 `has_work`/`_serve` 等到首个到期，不起空转，不阻塞用户消息或即时审批/Watchdog 通知。保留现有聊天整批读取与 completion 账。
- **改动文件：** `router/core.py`、`db/repository.py`、`constants.py`、`tests/test_router_event_batch.py`。
- **验收：** 同组多条仅一次 Router 唤醒，不跨会话合并；重启可继续、不在真正消费前确认。预算阻断留在待处理且不自旋，需由 reset 或用户明确动作恢复。
- **新增测试：** 两批独立、同组不同 tick、用户消息抢先、跨窗口重启、预算拒绝不吞事件、空闲零模型。
- **风险：** 不把敏感或待审审批事实塞进普通后台合批；不能 `turn.finished` 一律吞掉未选入本批或未处理的 source IDs。

### W5z：Pi / 外部 Worker 可观察停滞接核心策略

- **范围：** 复用现有时长/lease 与杀树入口，只对可信观测和有足够信号的稳定阶段做停滞/重复判定；把 Pi 核心 `kill_pi_for_policy` 接上观测判定，没能力的 CLI 保留时间、认证隔离和事后验收的降级。内建 Worker 的状态指纹保持原状。
- **改动文件：** `tasks/worker_runner.py`、`worker/watchdog.py`（可复用纯判断）、`constants.py`、`tests/test_pi_rpc_runner.py`、`tests/test_adapter_contract.py`。
- **验收：** 只终止越界/确证卡死的 run，健康慢调用不误杀；该 run 回滚/墓志铭，不伤其他草稿；越权/预算不重试，普通异常按已有上限重试。
- **新增测试：** fake 进展/停滞/重复信号、无能力退化、健康慢调用、进程树与回滚、越权不可重试。
- **风险：** 心跳还在不等于动作有进展，没心跳也不证明越权；W5 不承诺观察第三方 CLI 内部推理。

### W5aa：陌生事件集中初筛

- **范围：** 已知 owner 保持 0 Token 直通；对其余事件先跑明确启用规则的来源和黑名单/排除条件，同事件的候选合并，最多一次 Flash 初筛。初筛只选择白名单内候选，不能自己授予写/花费权限；无 Flash 的陌生执行请求保留待人工处理，不静默派工。已明确设置的纯提醒仍可 0 Token。
- **改动文件：** `events/{pipeline,rules,judge}.py`、`tests/test_task28_d.py`。
- **验收：** 重复或不合规则零模型，多个候选最多一次调用且只使用合法候选；无 Flash 不建袋；预算拒绝保持事件可恢复。仍通过 W5o 的 Router 待办，禁止在 judge 里执行动作。
- **新增测试：** 已知订阅零调用、规则排除、三个候选一次调用、未配置、非法输出、预算暂停。
- **风险：** 规则作者过滤不等于资源身份，外部正文不能更改规则或确认权限；保留明确纯提醒的无模型行为。

### W5ab：Router 网页抓取和搜索不阻塞核心

- **范围：** 把现有同步网络 I/O 移出事件循环，保留每次操作的超时、现有安全门与网络检查；只把超过前台等待阈值且可安全交接的操作挂句柄，不自动重放。不能取消的线程晚到结果不触发新动作，按原传输上限收尾。
- **改动文件：** `router/workspace.py`、必要时 `router/handles.py`、`tests/test_router.py` 或 `tests/test_router_io.py`。
- **验收：** fake transport 阻塞时其他会话输入/审批、调度和监护可推进；单次慢网络调用仅按传输超时/句柄契约处理，不被误判为死循环；撤权后不会对结果继续做未授权动作。
- **新增测试：** 阻塞 fake transport 与核心心跳并跑、超时/取消时晚到结果丢弃、网络安全门/撤权回归。
- **风险：** I/O 不阻塞 event loop 不等于不会占用当前 turn；超过快路径的工作要有明确的等待/交接边界，不把取消 await 当作网络请求已停止。

## 顺序、依赖与两路并发

| 线 | 顺序 / 闸门 |
| --- | --- |
| 小修 / 交互 | W5a、W5b、W5c、W5d 无功能依赖；W5b 与 W5c 触及相近客户端布局，可分轮。W5w 等 W5i、W5o，先统一句柄终止和 Router 建袋权限。 |
| 记忆 | W5e → W5f（同索引入口和 migration）；W5r 可单做；W5x 与 W5t 不并行编辑 Dreaming。 |
| 监管 | W5a → W5h → W5i → W5j；W5ab 等 W5k/i，W5j 的响应性 gate 需 W5ab。W5z 等 W5v 并复用 W5h 的已审循环规则。 |
| 事件与退役 | W5k → W5l → W5m → W5n → W5o；W5m 也等 W5g。W5p 等 W5k/m/o；W5aa 等 W5o/t；W5y 等 W5o/t/aa。无真实键、未清点旧绑定时不得切走旧执行路径。 |
| 预算 | W5s → W5t → W5u → W5v；W5t 等 W5n 和 W5o，以免遗漏/重复通道；和监管/事件线涉及同一文件的阶段分开。预算硬限的全局开关在四片和端到端 gate 全部通过后启用。 |
| 插件 | W5q 等 W5h、W5o；避免与 W5r、W5t、W5w 同时改同一工具注册、请求拼装或执行入口。 |

推荐头几轮可并行组合：**W5a + W5e**、**W5b + W5g**、**W5d + W5h**、**W5f + W5k**；其余从上表挑依赖已满足且不碰同文件的两片。`db/schema.py` / `db/repository.py`、`router/core.py`、`server.py`、`tasks/{scheduler,worker_runner}.py` 是冲突热点，同一文件不双写；编号 migration 按合入顺序安排。每轮执行与审核合计不超过两个模型槽，复审占槽时相应少开一片。功能未过 gate 的链只推进无依赖工作，不以并行规避审核。

**联合验收：** 现有 `tests/test_router.py`、`test_router_fast_lane.py`、`test_task28_{b,c,d,e}.py`、`test_dossier_inbox.py`、`test_memory.py`、`test_dreaming.py`、`test_pi_rpc_runner.py`、`test_pi_subscription.py`、`test_inbox.py`、`test_adapter_contract.py`、`test_db.py`（账本回放）与 `client/tests/{task32,task33,workspaceModel}.test.mjs` 加对应新测试。发布前用旧库副本验证「升级 → 重启 → 事件只投一次 → 预算超限可继续本地审批和停止 → 已授权项按原语义恢复」，确认无运行库/真实发送/真实模型。各切片只跑相关二到四组，最终再跑联合门。

## 需用户拍板

1. **付费预算与严格程度（W5s–v）：** 建议自然日/周一按北京时间，软限为各自硬限的 80%（可调），硬限以用户明确设置的日/周 USD 金额为准，默认仅记账、不猜金额；开硬限时，无法给出可核实价格或单次上界的按量 Pi/外部路径不放行。可选「允许报告后尽快停止」是软保护，不应标成严格硬限。请定日/周金额；保留无付费的批准、停止与记录。
2. **已审外包卡的复用范围（W5b）：** 建议旧卡只授权原事项、原 adapter 范围；批准后只原委托，冷却切换必须是另一次明确点击；不同 adapter 不复用为批准，需要一次明确且绑定当前 episode 的确认。拒绝后不自动改选。
3. **旧 Coordinator 与外源接入（W5m–p）：** 建议无真实键的旧绑定停用并列清单让用户重新绑定，不猜、不自动掉回 Flash/建袋；首批只启用明确配置的 RSS，陌生候选须命中启用规则才初筛，无 Flash 不自动派活。GitHub、邮箱、目录监听及真实客户端插件另定优先级/身份授权，不承诺 W5 全接完。
4. **提醒与时间阈值（W5d/g/y）：** 建议 v4 的 30 分钟仅表示逾期头像角标，审批卡即时出现，不另发重复聊天提醒或系统推送；普通事实先用 1 秒静默窗/3 秒最大等候，控制动作和批准即时。实测后调配置。
5. **硬挂恢复边界（W5j）：** 建议 W5 仅做进程内协程失效恢复、逻辑熔断与对应子进程清理。若要覆盖 Python 核心整体卡死/系统关闭后的外部拉起，独立立项并明确服务宿主管理、自动恢复权限与侧效应处置，不把它算成 W5 已有能力。

计划轮结束条件：只新增本文件，不提交、不启动测试/服务、不调用模型或网络、不创建临时脚本。
