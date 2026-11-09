# TASK-08：外部 CLI 的 Windows Low IL 沙箱

Windows 默认将外部适配器启动的 Codex、Claude、pi，以及 `LAVENDER_EXTERNAL_CLIS`
注册的自定义 CLI 放进 Low integrity（低完整性）进程和 Job Object。任务工作目录及其
临时目录标为 Low，普通 Medium/High 完整性对象受到禁止向上写入（No-Write-Up）的保护。
**这不是严格的工作目录写入白名单：其他允许该用户写入的 Low 对象仍可写入。**
读取和网络不增加限制。

## 配置与作用范围

在启动 Lavender 的终端中设置：

```powershell
$env:LAVENDER_EXTERNAL_SANDBOX = '1'  # Windows 默认开启
uv run lavender
```

`0` 关闭外部 CLI 的令牌沙箱；也接受 `true/false`、`on/off`，大小写不敏感。
其他值使任务失败。POSIX 默认关闭；即使设为 `1` 也保留现有进程组行为，不提供本步骤的
Windows 文件写入限制。

`WorkerRunner` 将配置工作区下的 `<workspace>/tasks` 作为 `LAVENDER_TASKS_ROOT` 传给
适配器。开启沙箱时，目标必须是该根目录的严格子目录；缺少绝对根路径、目标位于根外、
目标等于 tasks 根、仓库根、用户主目录或盘符根时，均在修改标签前拒绝。也拒绝覆盖仓库或
主目录的祖先，以及 UNC/设备路径。直接使用适配器须显式配置此根目录，从其中一个任务
目录运行 `python -I -m lavender.worker.external <cli> <ticket.json>`；不要把共享目录作为任务目录。
包含关系使用两条路径的 `resolve()` 结果，接受同一位置的长路径和 8.3 短路径混用。
实际降标准备仍沿原路径逐级打开句柄并拒绝 reparse point，保留危险根目录检查。

| 对象 | 行为 |
| --- | --- |
| 外部适配器启动的 CLI 及其子孙进程 | Low IL、移除特权、Job 管理 |
| 核心服务、外部适配器、可信 bootstrap | 当前用户权限，负责准备和监管 |
| 内置 LLM Worker、脚本任务、核心 verify 命令 | 保留原行为 |
| 文件读取、认证文件和环境变量 | 保留当前用户身份的访问能力，不保护秘密内容 |
| 网络 | 不增加限制，可产生远程副作用 |

## 启动与工作目录

实现位于 `src/lavender/tasks/sandbox.py`，使用标准库 `ctypes`，没有新增依赖。

1. 核心用 `python -I -m lavender.worker.external` 启动可信适配器，bootstrap 也用
   `-I`，排除 cwd、`PYTHONPATH` 及用户 site-packages。bootstrap 按绝对路径加载同目录的
   `sandbox.py`，不从任务目录导入模块；Lavender 应已安装在所用环境中。
   bootstrap 在启动 CLI 前加入 `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` Job。
   Job 不设置 breakaway 标志；只有适配器保留其句柄。取消、失败清理及适配器退出会终止
   Job 内的进程树。bootstrap 和 CLI 均使用 `CREATE_NO_WINDOW`。
2. `CreateRestrictedToken` 只使用 `DISABLE_MAX_PRIVILEGE`（`0x1`），移除除
   `SeChangeNotifyPrivilege` 外的特权，再设置 Low IL（`S-1-16-4096`）。不添加 restricting
   SID，不禁用用户/组 SID，不改令牌默认 DACL，保留普通用户安装目录和私有目录的读取能力。
3. 从盘符根开始，以已打开的父目录句柄为 `RootDirectory`，通过 `NtCreateFile` 逐级
   打开单个子项；使用 `OBJ_DONT_REPARSE | FILE_OPEN_REPARSE_POINT`，拒绝已存在的
   reparse point（含 junction、符号链接）和硬链接文件。用
   `GetFileInformationByHandleEx` 枚举目录句柄，不再通过路径 `iterdir()` 枚举。
   即使元数据写句柄在检查后将目录改为 junction，枚举和相对打开也不跟随其外部目标。
   持有句柄且只允许 `FILE_SHARE_READ`，另请求 `FILE_READ_DATA / FILE_LIST_DIRECTORY`
   使共享约束生效，排除数据写入和删除/重命名；属性写句柄仍可能存在，安全性由句柄遍历保证。
   祖先只读打开，已有冲突写句柄使准备失败。全部检查通过后，
   为任务树逐项设置可继承的 Low 标签 `S:(ML;OICI;NW;;;LW)`；只设置完整性标签，不改 DACL。
4. 在任务目录内创建或复用 `.lavender-cli-tmp`，同样显式标为 Low。子进程的绝对 cwd
   指向任务目录，`TEMP`、`TMP`、`TMPDIR` 都指向该临时目录。只改子进程环境副本。
   用相对根句柄的原子 create/open 准备 temp，并检查返回的句柄；拒绝此前枚举后插入的
   junction，不调用路径 `mkdir/is_dir/stat`。
5. bootstrap 短暂模拟派生令牌，检查 cwd/temp 遍历、可执行文件的读/执行权限以及临时
   文件创建。写入探针位于任务临时目录，关闭即删除；检查结束恢复 bootstrap 身份。
6. `CreateProcessAsUserW` 创建挂起的 CLI，继承已有 Job，句柄白名单只有标准输入、输出、
   错误。发送启动确认后恢复主线程；适配器收到确认才发送提示词。

只标记任务树，祖先目录、用户配置目录、运行时安装目录及窗口站/桌面的 ACL 均不修改。
移除了早期方案的 restricting SID、祖先属性读取授权和自定义窗口站代码。无需创建 OS
用户、修改注册表/系统设置/防火墙或提升管理员权限。

工作目录可以位于 `%TEMP%` 等用户自有位置；原生测试覆盖 Python `mode=0o700` 创建的
私有父目录和工作目录。Low 标签在任务结束后保留；准备中途失败时，已处理对象的标签
也会保留。任务目录应专供任务使用，临时文件由任务自身管理。

`.cmd/.bat` 经安全参数校验后由同样受限的 `cmd.exe /d /s /c` 执行。
`.ps1` 可通过 `LAVENDER_EXTERNAL_CLIS` 显式配置
`powershell.exe -NoProfile -NonInteractive -File <shim>`；生产代码不改执行策略。
CLI 若需在用户配置目录写日志、会话或缓存，应使用其支持的设置将写入移到任务目录。

## 失败关闭与诊断

令牌、标签、访问检查、Job 或进程创建失败时，任务报告 sandbox setup failed 和具体
Windows API/路径错误；不回退为普通权限进程。核心的已有失败、回滚和重试规则继续适用，
重试也仍使用沙箱。宿主令牌已含 restricting SID 时拒绝嵌套启动。

适配器独立观察 CLI bootstrap 的 OS 退出状态，不依赖 stdout EOF。父退出后继续读取
后代输出；stdout 或 stderr 每次收到字节（包括未换行内容）都会重置空闲计时。
`LAVENDER_EXTERNAL_EXIT_IDLE_S` 设置连续无输出的宽限秒数，默认 `3`，必须为有限正数。
两条流自然结束，或达到空闲宽限时，才清理剩余进程。持续输出仍受已有任务墙钟预算约束；
没有墙钟预算时，持续输出可以继续等待。

清理只有一个执行者，EOF 和取消不会打断已经开始的 Job 排空等待。返回报告前确认 Job
活跃进程为零；Job 排空沿用 5 秒超时，整个清理另有 10 秒硬超时，超时报告失败。
记录是否强制终止了后代，再根据输出完全排空后的最终有效报告判定结果。强制终止后若
没有最终有效报告，返回 failed/incomplete，即使父退出码为 0 也不交付。清理期间的尾部
输出会使先前的报告失效；若尾部另有最终合法报告，则按该报告处理。
没有遗留后代、正常结束且无协议报告的 CLI 保留原来的退出码映射。stderr 独立排空，
保留原父进程退出码。

失败原因保留退出码（十进制及 Windows 十六进制）、最多 4000 字节的 stderr 尾部及
stdout 尾部。stdout 承载报告协议，stderr 独立排空；大输出和 stdin 提前关闭仍保留
启动错误。Windows stderr 支持 UTF-8、本地代码页及 PowerShell 的 UTF-16 输出。
非零退出时，bootstrap 追加独立 UTF-8 诊断，包含可执行文件、cwd、临时目录、令牌参数
和进程创建标志。DWORD 退出码按有符号 32 位值交给 `SystemExit`，保留
`0xC0000142` 等状态的原始位模式。

## 隔离边界

- Low IL 阻止向普通 Medium/High 对象写入，**不保证只能写任务目录**。其他任务工作目录、
  用户已有的 Low 目录及允许访问的 Low 内核对象仍可能被写入；原生测试明确验证此边界。
- 读取仍受原有 DACL 控制。用户认证数据可被读取；网络、远程文件服务和 IPC 代理没有隔离。
- Job 管理进程生命周期；不是 AppContainer、虚拟机、资源配额或内核攻击防御。
  Low 标签也不阻止其他进程访问任务目录。
- 目标环境为普通非管理员 Windows 会话和支持 MIC 的本地 NTFS。无法设置标签或创建
  所需令牌时直接失败，不使用管理员权限补救。
- 实测覆盖 venv Python、Node `.cmd/.ps1` 启动链；Codex/Claude/pi 的实际登录、缓存及
  各版本交互尚未端到端验证。POSIX 没有新增系统级文件隔离。

## 验证结果与复现

2026-11-08 在普通非管理员 Windows 会话中实际运行：

| 检查 | 结果 |
| --- | --- |
| 原生测试 `tests/test_sandbox.py -k native` | **23 passed，49 deselected，无跳过** |
| 完整 pytest（包含上述原生测试） | **302 passed，无跳过** |
| `npm run typecheck` | 通过 |
| `npm run build` | 通过，Vite 产物生成 |

原生测试验证 venv launcher（仍用 `sys.executable`）、基础解释器/DLL 读取、真实 Node
`.cmd/.ps1`、工作区内及 temp 写入、普通工作区外写入/删除/修改 DACL 被拒绝、本地 TCP。
私有目录与安装夹具使用原有权限，不额外授予读取权限；父目录、同级目录及工作区 DACL
的字节内容保持不变。

生命周期验证按触发条件分别覆盖：

- 直接取消 `run_cli`、超长 stdout 协议异常、breakaway 请求：检查具体 Lavender Job 归属，
  清理后心跳停止。原有名为 `parent_exit` 的用例证明的是协议异常清理。
- CLI 正常退出，后代仍存活并持有 stdout：先观察父进程退出码为 0，再验证适配器在空闲后
  清理、返回 incomplete，且返回时 Job 已无活跃进程。该用例使用基础解释器，避免 uv 的内层 Job
  提前代为清理；既有 Python 兼容性用例仍测试 venv launcher。
- 父退出后后代持续向 stdout/stderr 写入未换行内容，超过旧的 250 ms 截止时间和配置的
  空闲宽限总时长，随后发送最终成功/失败报告：完整保留报告，返回瞬间查询 Job 为零。
- 使用真实 Job 清理逻辑和模拟 Windows accounting，令 EOF 出现在 Job 仍有活跃进程时：
  调用继续等待；清空后才返回，清理硬超时则报错而非成功。
  该测试限定 Windows，避免 POSIX 按假 PID 调用真实 `killpg`。
- 精确复现先收到 delivered、清理时排出 `continuing work: unfinished`、随后 EOF：
  完全替换进程启动与清理调用，验证结果为 incomplete；尾部有新的合法最终报告时使用新报告。
- 用 `TerminateProcess` 直接终止真实适配器：以基础解释器和可信 venv 导入路径启动它，
  避免 uv 外层 Job 掩盖问题；验证 CLI 和后代进程句柄退出、心跳停止。
- `WorkerRunner` 开启沙箱且预算为 3 秒：验证墙钟超时失败、CLI/后代退出、回滚保留的
  心跳文件不再变化。

边界回归还验证任务内伪造的 `lavender`、`json.py`、`sitecustomize.py` 及 `PYTHONPATH`
不能在可信适配器导入阶段执行；检查后申请数据写句柄被拒绝、预先持有数据写句柄时不
修改标签，以及枚举后插入临时目录 junction 时失败关闭。祖先 junction 同样拒绝。
另用实际 `FSCTL_SET_REPARSE_POINT` 和 `FILE_WRITE_ATTRIBUTES` 句柄在检查后成功改写
空目录为 junction，断言每次标签更新的句柄仍位于任务目录，外部目标及文件不被降标。

uv launcher 会创建嵌套 Job。子进程带 `CREATE_BREAKAWAY_FROM_JOB` 创建成功，可能仅
离开内层 Job，仍属于 Lavender 的外层 Job。因此测试用 `IsProcessInJob` 检查子进程
属于**具体的 Lavender Job**，再验证清理后心跳停止，而不是假定创建调用必须失败。

非原生回归覆盖仅去特权的令牌参数、实际 cwd/Unicode 环境块、临时目录在启动前标为
Low、设置失败不启动 CLI、独立 stderr/高位退出码、父环境不变。完整套件还覆盖真实任务
失败关闭、危险根路径拒绝、链接拒绝、普通脚本和既有进程树终止行为。
`tests/test_g4.py` 通过 Inbox HTTP API 验证相同 task_id、不同 conversation_id 的审批被
过滤，approve/reject 均返回 409 且审批仍 pending；同会话审批可以正常处理。

本轮原生测试使用 `%TEMP%\lav-rv5-native-2449fdef49cb41e5807b679119fb0ced`；
完整套件使用 `%TEMP%\lav-rv5-full-e987e819627346468ba22b28dd8bb6a9`。
运行时用测试目录内的临时 pytest 入口为每例设置 45 秒线程看门狗；超时打印线程栈并退出，
无需安装插件。本轮没有触发硬超时。
警告为禁用 cacheprovider 后的 `cache_dir` 配置提示，以及完整套件的既有
Starlette/httpx 弃用提示。

从仓库根目录复现（已有依赖，无网络安装）：

```powershell
$env:UV_CACHE_DIR = 'D:\Lavender\.uv-cache'
$env:UV_OFFLINE = '1'
$nativeRoot = Join-Path $env:TEMP ('lav-t08-native-' + [guid]::NewGuid().ToString('N'))
uv run pytest -q -p no:cacheprovider tests/test_sandbox.py -k native -rfs --basetemp=$nativeRoot
$fullRoot = Join-Path $env:TEMP ('lav-t08-full-' + [guid]::NewGuid().ToString('N'))
uv run pytest -q -p no:cacheprovider -rfs --basetemp=$fullRoot
Push-Location client
npm run typecheck
npm run build
Pop-Location
```

没有数据库契约变更，无需迁移或重新生成 `docs/schema.md`。

API 参考：[Mandatory Integrity Control](https://learn.microsoft.com/en-us/windows/win32/secauthz/mandatory-integrity-control)、
[CreateRestrictedToken](https://learn.microsoft.com/en-us/windows/win32/api/securitybaseapi/nf-securitybaseapi-createrestrictedtoken)、
[CreateProcessAsUserW](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-createprocessasuserw)、
[Nested Jobs](https://learn.microsoft.com/en-us/windows/win32/procthread/nested-jobs)。
