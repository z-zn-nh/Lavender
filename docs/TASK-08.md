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

| 对象 | 行为 |
| --- | --- |
| 外部适配器启动的 CLI 及其子孙进程 | Low IL、移除特权、Job 管理 |
| 核心服务、外部适配器、可信 bootstrap | 当前用户权限，负责准备和监管 |
| 内置 LLM Worker、脚本任务、核心 verify 命令 | 保留原行为 |
| 文件读取、认证文件和环境变量 | 保留当前用户身份的访问能力，不保护秘密内容 |
| 网络 | 不增加限制，可产生远程副作用 |

## 启动与工作目录

实现位于 `src/lavender/tasks/sandbox.py`，使用标准库 `ctypes`，没有新增依赖。

1. 可信 bootstrap 在启动 CLI 前加入 `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` Job。
   Job 不设置 breakaway 标志；只有适配器保留其句柄。取消、失败清理及适配器退出会终止
   Job 内的进程树。bootstrap 和 CLI 均使用 `CREATE_NO_WINDOW`。
2. `CreateRestrictedToken` 只使用 `DISABLE_MAX_PRIVILEGE`（`0x1`），移除除
   `SeChangeNotifyPrivilege` 外的特权，再设置 Low IL（`S-1-16-4096`）。不添加 restricting
   SID，不禁用用户/组 SID，不改令牌默认 DACL，保留普通用户安装目录和私有目录的读取能力。
3. 检查任务目录及已有内容，拒绝 reparse point（含 junction、符号链接）和硬链接文件。
   使用不跟随 reparse point 的句柄检查对象，准备期间持有句柄阻止重命名。检查通过后，
   为任务树逐项设置可继承的 Low 标签 `S:(ML;OICI;NW;;;LW)`；只设置完整性标签，不改 DACL。
4. 在任务目录内创建或复用 `.lavender-cli-tmp`，同样显式标为 Low。子进程的绝对 cwd
   指向任务目录，`TEMP`、`TMP`、`TMPDIR` 都指向该临时目录。只改子进程环境副本。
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
| 原生测试 `tests/test_sandbox.py -k native` | **10 passed，37 deselected，无跳过** |
| 完整 pytest（包含上述原生测试） | **275 passed，无跳过** |
| `npm run typecheck` | 通过 |
| `npm run build` | 通过，Vite 产物生成 |

原生测试验证 venv launcher（仍用 `sys.executable`）、基础解释器/DLL 读取、真实 Node
`.cmd/.ps1`、工作区内及 temp 写入、普通工作区外写入/删除/修改 DACL 被拒绝、本地 TCP，
以及取消、父进程退出、breakaway 请求后的进程树终止。私有目录与安装夹具使用原有
权限，不额外授予读取权限；父目录、同级目录及工作区 DACL 的字节内容保持不变。

uv launcher 会创建嵌套 Job。子进程带 `CREATE_BREAKAWAY_FROM_JOB` 创建成功，可能仅
离开内层 Job，仍属于 Lavender 的外层 Job。因此测试用 `IsProcessInJob` 检查子进程
属于**具体的 Lavender Job**，再验证清理后心跳停止，而不是假定创建调用必须失败。

非原生回归覆盖仅去特权的令牌参数、实际 cwd/Unicode 环境块、临时目录在启动前标为
Low、设置失败不启动 CLI、独立 stderr/高位退出码、父环境不变。完整套件还覆盖真实任务
失败关闭、链接拒绝、普通脚本和既有进程树终止行为。

原生成功轮使用 `%TEMP%\lav-t08-native-59ad749183564fe5a0a6f3131207af07`；完整套件使用
`%TEMP%\lav-t08-full-47d6b4ff93ed4037bae3102b228a16f7`。首次简化后的原生结果为
7 passed / 1 failed，唯一失败是已修正的 breakaway 断言。最终运行的警告为禁用 cacheprovider
后的 `cache_dir` 配置提示，以及完整套件的既有 Starlette/httpx 弃用提示。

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
