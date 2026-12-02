use std::{
    io::{Read, Write},
    net::{SocketAddr, TcpStream},
    process::{Child, Command, ExitStatus, Stdio},
    sync::{Arc, Mutex, mpsc},
    thread,
    time::{Duration, Instant},
};
use tauri::{
    Emitter, Manager,
    menu::{Menu, MenuItem},
    tray::{TrayIconBuilder, TrayIconEvent},
};
use tauri_plugin_opener::OpenerExt;

mod guard_paths;
use guard_paths::GuardPaths;

const HEALTH: &str = "127.0.0.1:8000";
const STARTUP_TIMEOUT: Duration = Duration::from_secs(90);
const MAX_RESTARTS: u8 = 3;
const RUNNING_FAILURE_LIMIT: u8 = 3;
const STDERR_TAIL_BYTES: usize = 4096;
const MAX_MAIL_RESPONSE_BYTES: u64 = 64 * 1024;

fn http_status_is_healthy(status: &str) -> bool {
    let mut fields = status.split_ascii_whitespace();
    matches!(fields.next(), Some("HTTP/1.0" | "HTTP/1.1")) && fields.next() == Some("200")
}

#[derive(Debug, Default)]
struct MailResponse {
    authorization_url: Option<String>,
    revoked: bool,
    authorization: Option<String>,
}

fn validate_authorization_url(value: &str) -> Result<String, String> {
    let url = url::Url::parse(value)
        .map_err(|_| "核心返回了无效的 Google 授权地址，已拒绝打开。".to_string())?;
    if url.scheme() != "https"
        || url.host_str() != Some("accounts.google.com")
        || url.path() != "/o/oauth2/v2/auth"
        || url.fragment().is_some()
        || !url.username().is_empty()
        || url.password().is_some()
        || url.port().is_some()
    {
        return Err("核心返回的授权地址不符合 Gmail OAuth 安全要求，已拒绝打开。".to_string());
    }
    Ok(url.into())
}

fn mail_response_message(response: &str) -> Result<MailResponse, String> {
    let (headers, body) = response
        .split_once("\r\n\r\n")
        .ok_or_else(|| "核心返回了无法识别的响应。".to_string())?;
    let status = headers
        .lines()
        .next()
        .and_then(|line| line.split_ascii_whitespace().nth(1))
        .and_then(|status| status.parse::<u16>().ok())
        .ok_or_else(|| "核心返回了无法识别的 HTTP 状态。".to_string())?;
    let value = serde_json::from_str::<serde_json::Value>(body).ok();
    if !(200..300).contains(&status) {
        let detail = value
            .as_ref()
            .and_then(|value| value.get("detail"))
            .and_then(|detail| detail.as_str())
            .unwrap_or(body.trim());
        let detail: String = detail.chars().take(512).collect();
        if status == 409 {
            return Err(format!("HTTP 409：{detail}"));
        }
        return Err(format!("核心请求失败（HTTP {status}）：{detail}"));
    }
    let value = value.ok_or_else(|| "核心返回了无效的 JSON 响应。".to_string())?;
    Ok(MailResponse {
        authorization_url: value
            .get("authorization_url")
            .and_then(|v| v.as_str())
            .map(str::to_owned),
        revoked: value.get("revoked").and_then(|v| v.as_bool()) == Some(true),
        authorization: value
            .get("authorization")
            .and_then(|v| v.as_str())
            .map(str::to_owned),
    })
}

fn read_mail_response(reader: impl Read) -> Result<Vec<u8>, String> {
    let mut response = Vec::new();
    reader
        .take(MAX_MAIL_RESPONSE_BYTES + 1)
        .read_to_end(&mut response)
        .map_err(|error| format!("读取核心响应失败：{error}"))?;
    if response.len() as u64 > MAX_MAIL_RESPONSE_BYTES {
        return Err("核心响应超过 64 KiB 上限，已拒绝处理。".to_string());
    }
    Ok(response)
}

fn request_mail_endpoint(method: &str, path: &str) -> Result<MailResponse, String> {
    let addr: SocketAddr = HEALTH.parse().expect("valid loopback address");
    let mut stream = TcpStream::connect_timeout(&addr, Duration::from_secs(2))
        .map_err(|_| "Lavender 核心未运行或无法连接；请先启动核心后重试。".to_string())?;
    stream.set_read_timeout(Some(Duration::from_secs(5))).ok();
    stream.set_write_timeout(Some(Duration::from_secs(5))).ok();
    write!(stream, "{method} {path} HTTP/1.0\r\nHost: 127.0.0.1:8000\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        .map_err(|error| format!("无法向核心发送请求：{error}"))?;
    let response = read_mail_response(stream)?;
    let response =
        String::from_utf8(response).map_err(|_| "核心响应不是有效 UTF-8 文本。".to_string())?;
    mail_response_message(&response)
}

fn post_mail_endpoint(path: &str) -> Result<MailResponse, String> {
    request_mail_endpoint("POST", path)
}

fn connect_gmail(app: tauri::AppHandle) {
    thread::spawn(
        move || match post_mail_endpoint("/sources/mail/authorize") {
            Ok(response) => match response.authorization_url {
                Some(url) => match validate_authorization_url(&url) {
                    Ok(url) => match app.opener().open_url(url, None::<&str>) {
                        Ok(()) => notify_info(
                            &app,
                            "已在默认浏览器打开 Google 授权页面；完成授权后 Gmail 将自动连接。",
                        ),
                        Err(_) => {
                            notify_info(&app, "无法打开系统默认浏览器，请检查浏览器设置后重试。")
                        }
                    },
                    Err(error) => notify_info(&app, &error),
                },
                None => notify_info(&app, "核心响应缺少授权 URL，无法连接 Gmail。"),
            },
            Err(error) if error.starts_with("HTTP 409：") => {
                let status = request_mail_endpoint("GET", "/sources/mail/status");
                let message = match status {
                    Ok(status) => match status.authorization.as_deref() {
                        Some("authorized") => {
                            "Gmail 已连接；如需重新授权，请先点击「断开 Gmail」。"
                        }
                        Some("unconfigured") => {
                            "Gmail 尚未配置。请在 Google Cloud 建立 Desktop 类型 OAuth 客户端，并设置 LAVENDER_GMAIL_CLIENT_ID 和 LAVENDER_GMAIL_CLIENT_SECRET 后重启核心。"
                        }
                        Some("authorizing") => "Gmail 授权正在进行中，请先完成当前授权。",
                        _ => "核心暂时无法开始 Gmail 授权；请检查 Gmail 配置或稍后重试。",
                    },
                    Err(_) => "核心暂时无法开始 Gmail 授权；请检查 Gmail 配置或稍后重试。",
                };
                notify_info(&app, message);
            }
            Err(error) => notify_info(&app, &error),
        },
    );
}

fn disconnect_gmail(app: tauri::AppHandle) {
    thread::spawn(move || match post_mail_endpoint("/sources/mail/revoke") {
        Ok(response) if response.revoked => {
            notify_info(&app, "Gmail 已断开，核心本地凭据已删除。");
        }
        Ok(_) => notify_info(&app, "核心未确认 Gmail 凭据已删除，断开状态无法确认。"),
        Err(error) => notify_info(&app, &format!("断开 Gmail 失败：{error}")),
    });
}

fn healthy_at(addr: SocketAddr) -> bool {
    let Ok(mut stream) = TcpStream::connect_timeout(&addr, Duration::from_millis(500)) else {
        return false;
    };
    let _ = stream.set_read_timeout(Some(Duration::from_millis(500)));
    let _ = stream.set_write_timeout(Some(Duration::from_millis(500)));
    if stream
        .write_all(b"GET /heartbeat HTTP/1.0\r\nHost: 127.0.0.1\r\n\r\n")
        .is_err()
    {
        return false;
    }
    let mut response = [0u8; 256];
    let Ok(n) = stream.read(&mut response) else {
        return false;
    };
    let Some(status) = String::from_utf8_lossy(&response[..n])
        .lines()
        .next()
        .map(str::to_owned)
    else {
        return false;
    };
    http_status_is_healthy(&status)
}
fn healthy() -> bool {
    healthy_at(HEALTH.parse().expect("valid loopback address"))
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Phase {
    Dormant,
    Starting(Instant),
    Running,
    Backoff(Instant),
    Exhausted,
    Stopping,
}
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
struct Decision {
    launch: bool,
    stop: bool,
    notify: bool,
    recovered: bool,
}
#[derive(Debug)]
struct Supervisor {
    phase: Phase,
    consecutive_restarts: u8,
    running_failures: u8,
    failure_notified: bool,
}
impl Default for Supervisor {
    fn default() -> Self {
        Self {
            phase: Phase::Dormant,
            consecutive_restarts: 0,
            running_failures: 0,
            failure_notified: false,
        }
    }
}
impl Supervisor {
    fn reset_healthy(&mut self) -> bool {
        if self.phase == Phase::Stopping {
            return false;
        }
        let recovered = self.failure_notified;
        self.phase = Phase::Running;
        self.consecutive_restarts = 0;
        self.running_failures = 0;
        self.failure_notified = false;
        recovered
    }
    fn manual_restart(&mut self) -> bool {
        if self.phase == Phase::Stopping {
            return false;
        }
        self.phase = Phase::Dormant;
        self.consecutive_restarts = 0;
        self.running_failures = 0;
        self.failure_notified = false;
        true
    }
    fn quit(&mut self) {
        self.phase = Phase::Stopping;
    }
    fn tick(
        &mut self,
        now: Instant,
        is_healthy: bool,
        parent_alive: bool,
        job_alive: bool,
        has_core: bool,
    ) -> Decision {
        if self.phase == Phase::Stopping {
            return Decision::default();
        }
        if is_healthy {
            return Decision {
                recovered: self.reset_healthy(),
                ..Decision::default()
            };
        }
        match self.phase {
            Phase::Exhausted | Phase::Stopping => Decision::default(),
            Phase::Starting(since)
                if parent_alive
                    && job_alive
                    && now.saturating_duration_since(since) < STARTUP_TIMEOUT =>
            {
                Decision::default()
            }
            Phase::Starting(_) if !parent_alive || !job_alive => self.failed(now, has_core),
            Phase::Starting(_) => self.failed(now, has_core),
            Phase::Backoff(until) if now < until => Decision::default(),
            Phase::Backoff(_) | Phase::Dormant => {
                self.phase = Phase::Starting(now);
                Decision {
                    launch: true,
                    ..Decision::default()
                }
            }
            Phase::Running if has_core && !parent_alive => self.failed(now, true),
            Phase::Running => {
                self.running_failures = self.running_failures.saturating_add(1);
                if self.running_failures >= RUNNING_FAILURE_LIMIT {
                    self.failed(now, has_core)
                } else {
                    Decision::default()
                }
            }
        }
    }
    fn failed(&mut self, now: Instant, has_core: bool) -> Decision {
        self.running_failures = 0;
        if self.consecutive_restarts >= MAX_RESTARTS {
            self.phase = Phase::Exhausted;
            let notify = !self.failure_notified;
            self.failure_notified = true;
            return Decision {
                stop: has_core,
                notify,
                ..Decision::default()
            };
        }
        self.consecutive_restarts += 1;
        let delay = Duration::from_secs(1u64 << (self.consecutive_restarts - 1));
        self.phase = Phase::Backoff(now + delay);
        Decision {
            stop: has_core,
            ..Decision::default()
        }
    }
}

#[cfg(windows)]
mod job {
    use std::{mem::size_of, os::windows::io::AsRawHandle, process::Child};
    use windows_sys::Win32::{
        Foundation::{CloseHandle, HANDLE},
        System::{
            Diagnostics::ToolHelp::{
                CreateToolhelp32Snapshot, TH32CS_SNAPTHREAD, THREADENTRY32, Thread32First,
                Thread32Next,
            },
            JobObjects::{
                AssignProcessToJobObject, CreateJobObjectW, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
                JOBOBJECT_BASIC_ACCOUNTING_INFORMATION, JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
                JobObjectBasicAccountingInformation, JobObjectExtendedLimitInformation,
                QueryInformationJobObject, SetInformationJobObject, TerminateJobObject,
            },
            Threading::{OpenThread, ResumeThread, THREAD_SUSPEND_RESUME},
        },
    };
    fn resume_suspended_process(pid: u32) -> std::io::Result<()> {
        unsafe {
            let snapshot = CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD, 0);
            if snapshot.is_null() {
                return Err(std::io::Error::last_os_error());
            }
            let mut entry = THREADENTRY32 {
                dwSize: size_of::<THREADENTRY32>() as u32,
                ..Default::default()
            };
            let mut found = None;
            if Thread32First(snapshot, &mut entry) != 0 {
                loop {
                    if entry.th32OwnerProcessID == pid {
                        found = Some(entry.th32ThreadID);
                        break;
                    }
                    if Thread32Next(snapshot, &mut entry) == 0 {
                        break;
                    }
                }
            }
            CloseHandle(snapshot);
            let Some(thread_id) = found else {
                return Err(std::io::Error::new(
                    std::io::ErrorKind::NotFound,
                    "suspended process thread not found",
                ));
            };
            let thread = OpenThread(THREAD_SUSPEND_RESUME, 0, thread_id);
            if thread.is_null() {
                return Err(std::io::Error::last_os_error());
            }
            let previous = ResumeThread(thread);
            let error = (previous == u32::MAX).then(std::io::Error::last_os_error);
            CloseHandle(thread);
            error.map_or(Ok(()), Err)
        }
    }
    pub struct OwnedJob(HANDLE);
    unsafe impl Send for OwnedJob {}
    unsafe impl Sync for OwnedJob {}
    impl OwnedJob {
        pub fn assign(child: &Child, suspended: bool) -> std::io::Result<Self> {
            unsafe {
                let handle = CreateJobObjectW(std::ptr::null(), std::ptr::null());
                if handle.is_null() {
                    return Err(std::io::Error::last_os_error());
                }
                let mut limits: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = std::mem::zeroed();
                limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
                if SetInformationJobObject(
                    handle,
                    JobObjectExtendedLimitInformation,
                    &limits as *const _ as _,
                    size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
                ) == 0
                {
                    let error = std::io::Error::last_os_error();
                    CloseHandle(handle);
                    return Err(error);
                }
                let job = Self(handle);
                if AssignProcessToJobObject(handle, child.as_raw_handle() as HANDLE) == 0 {
                    return Err(std::io::Error::last_os_error());
                }
                if suspended {
                    resume_suspended_process(child.id())?;
                }
                Ok(job)
            }
        }
        pub fn terminate(&self) {
            unsafe {
                let _ = TerminateJobObject(self.0, 1);
            }
        }
        pub fn active_processes(&self) -> Option<u32> {
            unsafe {
                let mut info: JOBOBJECT_BASIC_ACCOUNTING_INFORMATION = std::mem::zeroed();
                let ok = QueryInformationJobObject(
                    self.0,
                    JobObjectBasicAccountingInformation,
                    &mut info as *mut _ as _,
                    size_of::<JOBOBJECT_BASIC_ACCOUNTING_INFORMATION>() as u32,
                    std::ptr::null_mut(),
                );
                (ok != 0).then_some(info.ActiveProcesses)
            }
        }
    }
    impl Drop for OwnedJob {
        fn drop(&mut self) {
            unsafe {
                if !self.0.is_null() {
                    CloseHandle(self.0);
                }
            }
        }
    }
}
#[cfg(not(windows))]
mod job {
    use std::process::Child;
    pub struct OwnedJob;
    impl OwnedJob {
        pub fn assign(_: &Child, _: bool) -> std::io::Result<Self> {
            Ok(Self)
        }
        pub fn terminate(&self) {}
        pub fn active_processes(&self) -> Option<u32> {
            Some(1)
        }
    }
}

struct OwnedCore {
    child: Mutex<Child>,
    job: Arc<job::OwnedJob>,
    stderr_tail: Option<Mutex<mpsc::Receiver<Vec<u8>>>>,
}

fn read_stderr_tail(mut stderr: impl Read) -> Vec<u8> {
    let mut tail = Vec::new();
    let mut buffer = [0; STDERR_TAIL_BYTES];
    loop {
        match stderr.read(&mut buffer) {
            Ok(0) => break,
            Ok(n) => {
                let excess = (tail.len() + n).saturating_sub(STDERR_TAIL_BYTES);
                tail.drain(..excess);
                tail.extend_from_slice(&buffer[..n]);
            }
            Err(err) if err.kind() == std::io::ErrorKind::Interrupted => continue,
            Err(_) => break,
        }
    }
    tail
}

impl OwnedCore {
    fn from_child(mut child: Child, suspended: bool) -> std::io::Result<Arc<Self>> {
        let job = match job::OwnedJob::assign(&child, suspended) {
            Ok(job) => Arc::new(job),
            Err(error) => {
                let _ = child.kill();
                let _ = child.wait();
                return Err(error);
            }
        };
        let stderr_tail = child.stderr.take().map(|stderr| {
            let (sender, receiver) = mpsc::channel();
            thread::spawn(move || {
                let _ = sender.send(read_stderr_tail(stderr));
            });
            Mutex::new(receiver)
        });
        Ok(Arc::new(Self {
            child: Mutex::new(child),
            job,
            stderr_tail,
        }))
    }
    fn probe(&self) -> (bool, bool, Option<ExitStatus>) {
        let status = self.child.lock().unwrap().try_wait().ok().flatten();
        let parent_alive = status.is_none();
        let job_alive = self
            .job
            .active_processes()
            .map(|n| n > 0)
            .unwrap_or(parent_alive);
        (parent_alive, job_alive, status)
    }
    fn stderr_summary(&self) -> Option<String> {
        let tail = self
            .stderr_tail
            .as_ref()?
            .lock()
            .unwrap()
            .recv_timeout(Duration::from_millis(250))
            .ok()?;
        let text = String::from_utf8_lossy(&tail);
        let summary = text.trim();
        (!summary.is_empty()).then(|| summary.to_owned())
    }
}
#[derive(Default)]
struct Inner {
    supervisor: Supervisor,
    core: Option<Arc<OwnedCore>>,
    launch_error: Option<String>,
    failure_message: Option<String>,
    epoch: u64,
    restart_inflight: bool,
    launch_inflight: bool,
    stop_inflight: bool,
}
impl Inner {
    fn block_launch(&mut self, message: String) {
        self.supervisor.phase = Phase::Exhausted;
        self.supervisor.failure_notified = true;
        self.failure_message = Some(message);
    }
}
type Shared = Arc<Mutex<Inner>>;
fn probe_is_current(inner: &Inner, epoch: u64) -> bool {
    inner.epoch == epoch
        && inner.supervisor.phase != Phase::Stopping
        && !inner.restart_inflight
        && !inner.launch_inflight
        && !inner.stop_inflight
}

fn no_console(command: &mut Command) {
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
    }
    #[cfg(not(windows))]
    {
        let _ = command;
    }
}
enum LaunchError {
    Configuration(String),
    Process(String),
}

fn spawn_core(app: &tauri::AppHandle) -> Result<Arc<OwnedCore>, LaunchError> {
    let paths = GuardPaths::for_app(app).map_err(LaunchError::Configuration)?;
    let venv = paths
        .validate_launch()
        .map_err(LaunchError::Configuration)?;
    paths.prepare_logs().map_err(LaunchError::Configuration)?;
    let mut command = Command::new("powershell.exe");
    command
        .args([
            "-NoProfile",
            "-WindowStyle",
            "Hidden",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
        ])
        .arg(paths.script)
        .env("LAVENDER_REPO_ROOT", paths.root)
        .env("LAVENDER_VENV", venv)
        .env("LAVENDER_LOG_DIR", paths.logs)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::piped());
    no_console(&mut command);
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(0x0800_0000 | 0x0000_0004); // CREATE_NO_WINDOW | CREATE_SUSPENDED
    }
    let child = command
        .spawn()
        .map_err(|err| LaunchError::Process(format!("无法启动 PowerShell：{err}")))?;
    OwnedCore::from_child(child, true)
        .map_err(|err| LaunchError::Process(format!("无法将核心启动器纳入客户端进程组：{err}")))
}
fn open_logs(app: &tauri::AppHandle) -> Result<(), String> {
    let paths = GuardPaths::for_app(app)?;
    paths.prepare_logs()?;
    app.opener()
        .open_path(paths.logs.to_string_lossy(), None::<&str>)
        .map_err(|err| format!("无法打开日志目录 {}：{err}", paths.logs.display()))
}
fn stop_core(core: Arc<OwnedCore>) {
    // No graceful-stop endpoint exists yet. Terminate only the private Job Object,
    // then wait with a bound; closing the final KILL_ON_JOB_CLOSE handle is a safety net.
    core.job.terminate();
    let deadline = Instant::now() + Duration::from_secs(3);
    while Instant::now() < deadline && core.job.active_processes().is_some_and(|n| n > 0) {
        thread::sleep(Duration::from_millis(50));
    }
    let mut child = core.child.lock().unwrap();
    while Instant::now() < deadline && child.try_wait().ok().flatten().is_none() {
        thread::sleep(Duration::from_millis(50));
    }
    drop(child);
    drop(core);
}
fn show_window(app: &tauri::AppHandle) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.unminimize();
        let _ = window.show();
        let _ = window.set_focus();
    }
}
fn emit_recovered(app: &tauri::AppHandle) {
    let _ = app.emit("lavender-core-recovered", ());
}
fn notify_failure(app: &tauri::AppHandle, message: &str) {
    show_window(app);
    let _ = app.emit("lavender-core-failure", message);
}
fn notify_info(app: &tauri::AppHandle, message: &str) {
    show_window(app);
    let _ = app.emit("lavender-core-info", message);
}

fn finish_launch(
    app: &tauri::AppHandle,
    state: &Shared,
    token: u64,
    result: Result<Arc<OwnedCore>, LaunchError>,
) {
    let mut inner = state.lock().unwrap();
    if inner.epoch != token || !inner.launch_inflight || inner.supervisor.phase == Phase::Stopping {
        drop(inner);
        if let Ok(core) = result {
            stop_core(core);
        }
        return;
    }
    inner.launch_inflight = false;
    inner.restart_inflight = false;
    inner.epoch += 1;
    inner.supervisor.phase = Phase::Starting(Instant::now());
    match result {
        Ok(core) => {
            inner.core = Some(core);
            inner.launch_error = None;
        }
        Err(LaunchError::Process(message)) => inner.launch_error = Some(message),
        Err(LaunchError::Configuration(message)) => {
            inner.block_launch(message.clone());
            drop(inner);
            notify_failure(app, &message);
        }
    }
}
fn launch_reserved(app: tauri::AppHandle, state: Shared, token: u64) {
    thread::spawn(move || finish_launch(&app, &state, token, spawn_core(&app)));
}

fn manual_restart(app: tauri::AppHandle, state: Shared) {
    thread::spawn(move || {
        let (token, old, cleared_failure) = {
            let mut inner = state.lock().unwrap();
            if inner.supervisor.phase == Phase::Stopping {
                return;
            }
            if inner.restart_inflight || inner.launch_inflight || inner.stop_inflight {
                drop(inner);
                notify_info(&app, "核心正在启动或重启，本次重复操作已忽略。");
                return;
            }
            let cleared_failure = inner.supervisor.failure_notified;
            inner.failure_message = None;
            inner.launch_error = None;
            inner.restart_inflight = true;
            inner.supervisor.manual_restart();
            inner.epoch += 1;
            let token = inner.epoch;
            (token, inner.core.take(), cleared_failure)
        };
        if cleared_failure {
            emit_recovered(&app);
        }
        if let Some(core) = old {
            stop_core(core);
        }
        let is_healthy = healthy();
        if is_healthy {
            let recovered = {
                let mut inner = state.lock().unwrap();
                if inner.epoch != token || inner.supervisor.phase == Phase::Stopping {
                    return;
                }
                let recovered = inner.supervisor.reset_healthy();
                inner.restart_inflight = false;
                inner.epoch += 1;
                recovered
            };
            if recovered {
                emit_recovered(&app);
            }
            notify_info(&app, "核心已健康运行；未重复启动外部核心。");
            return;
        }
        let launch_token = {
            let mut inner = state.lock().unwrap();
            if inner.epoch != token || inner.supervisor.phase == Phase::Stopping {
                return;
            }
            inner.launch_inflight = true;
            inner.epoch += 1;
            inner.supervisor.phase = Phase::Starting(Instant::now());
            inner.epoch
        };
        finish_launch(&app, &state, launch_token, spawn_core(&app));
    });
}
fn quit(app: tauri::AppHandle, state: Shared) {
    thread::spawn(move || {
        let old = {
            let mut inner = state.lock().unwrap();
            inner.supervisor.quit();
            inner.restart_inflight = false;
            inner.launch_inflight = false;
            inner.epoch += 1;
            inner.core.take()
        };
        if let Some(core) = old {
            stop_core(core);
        }
        app.exit(0);
    });
}
fn supervisor_loop(app: tauri::AppHandle, state: Shared) {
    thread::spawn(move || {
        loop {
            thread::sleep(Duration::from_millis(500));
            let (epoch, core) = {
                let inner = state.lock().unwrap();
                if inner.supervisor.phase == Phase::Stopping {
                    break;
                }
                if inner.restart_inflight || inner.launch_inflight || inner.stop_inflight {
                    continue;
                }
                (inner.epoch, inner.core.clone())
            };
            // Health and process probes are deliberately outside the state lock.
            let is_healthy = healthy();
            let (parent_alive, job_alive, status) = core
                .as_ref()
                .map(|c| c.probe())
                .unwrap_or((false, false, None));
            let (action, stop, launch_token, decision_epoch) = {
                let mut inner = state.lock().unwrap();
                if !probe_is_current(&inner, epoch) {
                    continue;
                }
                let previous_phase = inner.supervisor.phase;
                let has_core = inner.core.is_some();
                let action = inner.supervisor.tick(
                    Instant::now(),
                    is_healthy,
                    parent_alive,
                    job_alive,
                    has_core,
                );
                if inner.supervisor.phase != previous_phase {
                    inner.epoch += 1;
                }
                if is_healthy {
                    inner.failure_message = None;
                    inner.launch_error = None;
                }
                let stop = if action.stop {
                    let core = inner.core.take();
                    if core.is_some() {
                        inner.stop_inflight = true;
                        inner.epoch += 1;
                    }
                    core
                } else {
                    None
                };
                let launch_token = if action.launch {
                    inner.launch_inflight = true;
                    inner.epoch += 1;
                    Some(inner.epoch)
                } else {
                    None
                };
                (action, stop, launch_token, inner.epoch)
            };
            if let Some(core) = stop {
                stop_core(core);
            }
            let stderr = if action.notify {
                core.as_ref().and_then(|core| core.stderr_summary())
            } else {
                None
            };
            let message = {
                let mut inner = state.lock().unwrap();
                if inner.epoch != decision_epoch {
                    continue;
                }
                if inner.stop_inflight {
                    inner.stop_inflight = false;
                    inner.epoch += 1;
                }
                if action.notify {
                    let mut message = "核心连续重启失败，请检查日志目录。".to_owned();
                    if let Some(error) = &inner.launch_error {
                        message.push_str(&format!("\n{error}"));
                    }
                    if let Some(status) = status {
                        message.push_str(&format!("\n启动器退出：{status}"));
                    }
                    if let Some(stderr) = stderr {
                        message.push_str(&format!("\nPowerShell：{stderr}"));
                    }
                    inner.failure_message = Some(message.clone());
                    Some(message)
                } else {
                    None
                }
            };
            if let Some(message) = message {
                notify_failure(&app, &message);
            }
            if action.recovered {
                emit_recovered(&app);
            }
            if let Some(token) = launch_token {
                launch_reserved(app.clone(), state.clone(), token);
            }
        }
    });
}

#[tauri::command]
fn open_gmail_authorization(app: tauri::AppHandle, url: String) -> Result<(), String> {
    let url = validate_authorization_url(&url)?;
    app.opener()
        .open_url(url, None::<&str>)
        .map_err(|_| "无法打开系统默认浏览器，请检查浏览器设置后重试。".to_string())
}

#[tauri::command]
fn core_failure_status(state: tauri::State<'_, Shared>) -> Option<String> {
    state.lock().unwrap().failure_message.clone()
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let state: Shared = Arc::new(Mutex::new(Inner::default()));
    let setup_state = state.clone();
    tauri::Builder::default()
        .manage(state.clone())
        .invoke_handler(tauri::generate_handler![core_failure_status, open_gmail_authorization])
        .plugin(tauri_plugin_single_instance::init(|app, _, _| {
            show_window(app)
        }))
        .plugin(tauri_plugin_opener::init())
        .setup(move |app| {
            let open = MenuItem::with_id(app, "open", "打开", true, None::<&str>)?;
            let restart = MenuItem::with_id(app, "restart", "重启核心", true, None::<&str>)?;
            let gmail_connect =
                MenuItem::with_id(app, "gmail-connect", "连接 Gmail", true, None::<&str>)?;
            let gmail_disconnect =
                MenuItem::with_id(app, "gmail-disconnect", "断开 Gmail", true, None::<&str>)?;
            let logs = MenuItem::with_id(app, "logs", "打开日志目录", true, None::<&str>)?;
            let exit = MenuItem::with_id(app, "quit", "退出", true, None::<&str>)?;
            let menu = Menu::with_items(
                app,
                &[
                    &open,
                    &restart,
                    &gmail_connect,
                    &gmail_disconnect,
                    &logs,
                    &exit,
                ],
            )?;
            let app_for_menu = app.handle().clone();
            let state_for_menu = setup_state.clone();
            let icon = app
                .default_window_icon()
                .cloned()
                .ok_or("missing default app icon")?;
            TrayIconBuilder::new()
                .icon(icon)
                .menu(&menu)
                .tooltip("Lavender")
                .on_menu_event(move |app, event| match event.id().as_ref() {
                    "open" => show_window(app),
                    "restart" => manual_restart(app_for_menu.clone(), state_for_menu.clone()),
                    "gmail-connect" => connect_gmail(app_for_menu.clone()),
                    "gmail-disconnect" => disconnect_gmail(app_for_menu.clone()),
                    "logs" => {
                        let app = app_for_menu.clone();
                        thread::spawn(move || {
                            if let Err(error) = open_logs(&app) {
                                notify_info(&app, &error);
                            }
                        });
                    }
                    "quit" => quit(app_for_menu.clone(), state_for_menu.clone()),
                    _ => {}
                })
                .on_tray_icon_event({
                    let app = app.handle().clone();
                    move |_tray, event| {
                        if let TrayIconEvent::DoubleClick { .. } = event {
                            show_window(&app);
                        }
                    }
                })
                .build(app)?;
            supervisor_loop(app.handle().clone(), setup_state.clone());
            Ok(())
        })
        .on_window_event(|window, event| {
            if let tauri::WindowEvent::CloseRequested { api, .. } = event {
                api.prevent_close();
                let _ = window.hide();
            }
        })
        .run(tauri::generate_context!())
        .expect("error while running Tauri application");
}

#[cfg(test)]
mod tests {
    use super::*;
    fn base() -> Instant {
        Instant::now()
    }
    fn at(base: Instant, seconds: u64) -> Instant {
        base + Duration::from_secs(seconds)
    }

    #[test]
    fn gmail_authorize_response_yields_url_and_errors_are_actionable() {
        let response = mail_response_message("HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n\r\n{\"authorization_url\":\"https://accounts.google.com/o/oauth2/v2/auth?abc\"}").unwrap();
        assert_eq!(
            response.authorization_url.as_deref(),
            Some("https://accounts.google.com/o/oauth2/v2/auth?abc")
        );
        assert_eq!(
            validate_authorization_url(response.authorization_url.as_deref().unwrap()).unwrap(),
            "https://accounts.google.com/o/oauth2/v2/auth?abc"
        );
        for hostile in [
            "https://accounts.google.com/o/oauth2/auth?bad-path",
            "https://accounts.google.com.evil.com/o/oauth2/auth",
            "https://accounts.google.com@evil.com/o/oauth2/auth",
            "http://accounts.google.com/o/oauth2/auth",
            "javascript:alert(1)",
            "file:///etc/passwd",
            "https://accounts.google.com:8443/o/oauth2/auth",
            "https://evil.example/o/oauth2/auth",
        ] {
            assert!(
                validate_authorization_url(hostile).is_err(),
                "accepted {hostile}"
            );
        }
        for authorization in ["authorized", "unconfigured", "authorizing", "storage_error"] {
            let body = format!("{{\"authorization\":\"{authorization}\"}}");
            let response = mail_response_message(&format!(
                "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n\r\n{body}"
            ))
            .unwrap();
            assert_eq!(response.authorization.as_deref(), Some(authorization));
        }
        let rejected = mail_response_message("HTTP/1.1 409 Conflict\r\nContent-Type: application/json\r\n\r\n{\"detail\":\"Mail authorization is not available.\"}").unwrap_err();
        assert!(rejected.contains("Mail authorization is not available"));
        let failure = mail_response_message(
            "HTTP/1.1 500 Internal Server Error\r\n\r\n{\"detail\":\"oops\"}",
        )
        .unwrap_err();
        assert!(failure.contains("HTTP 500"));
        let revoked = mail_response_message("HTTP/1.1 200 OK\r\n\r\n{\"revoked\":true}").unwrap();
        assert!(revoked.revoked);
        assert!(
            !mail_response_message("HTTP/1.1 200 OK\r\n\r\n{\"revoked\":false}")
                .unwrap()
                .revoked
        );
    }

    #[test]
    fn gmail_response_body_is_bounded_and_error_body_is_truncated() {
        let error =
            read_mail_response("x".repeat(MAX_MAIL_RESPONSE_BYTES as usize + 10).as_bytes())
                .unwrap_err();
        assert!(error.contains("64 KiB"));
        let oversized = format!("HTTP/1.1 500 Error\r\n\r\n{}", "x".repeat(700));
        let error = mail_response_message(&oversized).unwrap_err();
        assert!(error.len() < 600);
    }

    #[test]
    fn configuration_failure_blocks_retries_until_manual_restart() {
        let b = base();
        let mut inner = Inner::default();
        assert!(inner.supervisor.tick(b, false, false, false, false).launch);
        inner.block_launch("missing startup script".to_owned());
        for seconds in [1, 5, 90, 120] {
            assert_eq!(
                inner
                    .supervisor
                    .tick(at(b, seconds), false, false, false, false),
                Decision::default()
            );
        }
        assert_eq!(
            inner.failure_message.as_deref(),
            Some("missing startup script")
        );
        assert_eq!(inner.supervisor.consecutive_restarts, 0);
        assert!(inner.supervisor.manual_restart());
        assert!(
            inner
                .supervisor
                .tick(at(b, 121), false, false, false, false)
                .launch
        );
    }

    #[test]
    fn stderr_capture_keeps_only_the_tail() {
        let mut output = vec![b'x'; STDERR_TAIL_BYTES * 3];
        output.extend_from_slice(b"meaningful stderr\n");
        let tail = read_stderr_tail(output.as_slice());
        assert_eq!(tail.len(), STDERR_TAIL_BYTES);
        assert!(tail.ends_with(b"meaningful stderr\n"));
    }

    #[cfg(windows)]
    #[test]
    fn owned_launcher_preserves_piped_powershell_stderr() {
        use std::os::windows::process::CommandExt;

        let mut command = Command::new("powershell.exe");
        command
            .args([
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                "[Console]::Error.WriteLine('launcher diagnostic'); exit 23",
            ])
            .creation_flags(0x0800_0000 | 0x0000_0004) // CREATE_NO_WINDOW | CREATE_SUSPENDED
            .stderr(Stdio::piped());
        let core = OwnedCore::from_child(command.spawn().unwrap(), true).unwrap();
        let deadline = Instant::now() + Duration::from_secs(5);
        let status = loop {
            if let Some(status) = core.probe().2 {
                break status;
            }
            assert!(Instant::now() < deadline, "stub PowerShell did not exit");
            thread::sleep(Duration::from_millis(25));
        };
        assert_eq!(status.code(), Some(23));
        assert_eq!(
            core.stderr_summary().as_deref(),
            Some("launcher diagnostic")
        );
    }

    #[test]
    fn health_requires_exact_http_200_status_line() {
        assert!(http_status_is_healthy("HTTP/1.1 200 OK"));
        assert!(!http_status_is_healthy("HTTP/1.1 503 Service Unavailable"));
        assert!(!http_status_is_healthy("HTTP/1.1 503 OK 200"));
        assert!(!http_status_is_healthy("noise 200"));
    }
    #[test]
    fn cold_start_grace_then_restart_and_running_debounce() {
        let b = base();
        let mut s = Supervisor::default();
        assert!(s.tick(at(b, 0), false, true, true, true).launch);
        assert_eq!(
            s.tick(at(b, 20), false, true, true, true),
            Decision::default()
        );
        let failed_start = s.tick(at(b, 91), false, true, true, true);
        assert!(failed_start.stop);
        assert_eq!(s.consecutive_restarts, 1);
        let mut run = Supervisor {
            phase: Phase::Running,
            ..Supervisor::default()
        };
        assert_eq!(
            run.tick(at(b, 1), false, true, true, true),
            Decision::default()
        );
        assert_eq!(
            run.tick(at(b, 2), false, true, true, true),
            Decision::default()
        );
        assert!(run.tick(at(b, 3), false, true, true, true).stop);
        let mut parent_exited = Supervisor {
            phase: Phase::Running,
            ..Supervisor::default()
        };
        assert!(parent_exited.tick(at(b, 4), false, false, true, true).stop);
    }
    #[test]
    fn continuous_failures_exhaust_until_recovery_or_manual_restart() {
        let b = base();
        let mut s = Supervisor::default();
        assert!(s.tick(at(b, 0), false, false, false, false).launch);
        for (failed_at, launch_at) in [(91, 92), (183, 185), (276, 280)] {
            let _ = s.tick(at(b, failed_at), false, true, true, true);
            assert!(s.tick(at(b, launch_at), false, false, false, false).launch);
        }
        let exhausted = s.tick(at(b, 371), false, true, true, true);
        assert_eq!(s.phase, Phase::Exhausted);
        assert!(exhausted.stop);
        assert!(exhausted.notify);
        assert_eq!(
            s.tick(at(b, 100_000), false, false, false, false),
            Decision::default()
        );
        assert!(s.tick(at(b, 100_001), true, false, false, false).recovered);
        assert_eq!(s.consecutive_restarts, 0);
        assert!(!s.failure_notified);
        s.phase = Phase::Exhausted;
        s.consecutive_restarts = MAX_RESTARTS;
        s.failure_notified = true;
        assert!(s.manual_restart());
        assert_eq!(s.phase, Phase::Dormant);
        assert_eq!(s.consecutive_restarts, 0);
        assert!(!s.failure_notified);
    }
    #[test]
    fn epoch_invalidates_probe_after_lifecycle_transition() {
        let state = Arc::new(Mutex::new(Inner::default()));
        let observed_epoch = state.lock().unwrap().epoch;
        assert!(probe_is_current(&state.lock().unwrap(), observed_epoch));
        {
            let mut inner = state.lock().unwrap();
            inner.epoch += 1;
            inner.supervisor.manual_restart();
        }
        assert!(!probe_is_current(&state.lock().unwrap(), observed_epoch));
    }
    #[test]
    fn restart_and_quit_are_serialized_and_stopping_is_terminal() {
        let state = Arc::new(Mutex::new(Supervisor::default()));
        let a = state.clone();
        let b = state.clone();
        let first = thread::spawn(move || {
            let mut s = a.lock().unwrap();
            s.manual_restart();
        });
        let second = thread::spawn(move || {
            let mut s = b.lock().unwrap();
            s.quit();
        });
        first.join().unwrap();
        second.join().unwrap();
        let mut s = state.lock().unwrap();
        assert_eq!(s.phase, Phase::Stopping);
        assert!(!s.manual_restart());
        assert!(!s.tick(base(), false, false, false, false).launch);
    }

    #[cfg(windows)]
    #[test]
    fn job_terminates_descendants_and_preserves_unmanaged_processes() {
        struct TestChild(Child);
        impl Drop for TestChild {
            fn drop(&mut self) {
                if self.0.try_wait().ok().flatten().is_none() {
                    let _ = self.0.kill();
                }
                let _ = self.0.wait();
            }
        }
        let mut tree = Command::new("powershell.exe");
        tree.args(["-NoProfile", "-Command", "Start-Sleep -Milliseconds 700; Start-Process -FilePath ping.exe -ArgumentList @('-n','40','127.0.0.1'); Start-Sleep -Seconds 40"]);
        no_console(&mut tree);
        let owned = OwnedCore::from_child(tree.spawn().unwrap(), false).unwrap();
        let job = owned.job.clone();
        let mut external_cmd = Command::new("ping.exe");
        external_cmd.args(["-n", "40", "127.0.0.1"]);
        external_cmd.stdout(Stdio::null()).stderr(Stdio::null());
        no_console(&mut external_cmd);
        let mut external = TestChild(external_cmd.spawn().unwrap());
        let deadline = Instant::now() + Duration::from_secs(8);
        while Instant::now() < deadline && job.active_processes().unwrap_or(0) < 2 {
            thread::sleep(Duration::from_millis(100));
        }
        assert!(
            job.active_processes().unwrap_or(0) >= 2,
            "test grandchild did not join the Job"
        );
        stop_core(owned);
        assert_eq!(
            job.active_processes().unwrap_or(0),
            0,
            "Job descendants survived cleanup"
        );
        assert!(
            external.0.try_wait().unwrap().is_none(),
            "unmanaged external process was killed"
        );
        assert!(
            external.0.try_wait().unwrap().is_none(),
            "unmanaged external process was killed"
        );
        let _ = external.0.kill();
        let _ = external.0.wait();
        drop(job);
    }
}
