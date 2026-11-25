use std::{
    env, fs, io,
    path::{Path, PathBuf},
};
use tauri::Manager;

const SCRIPT: &str = "start-lavender-guard.ps1";
const CONFIG: &str = "lavender.json";
const ROOT_VAR: &str = "LAVENDER_REPO_ROOT";
const LOG_VAR: &str = "LAVENDER_LOG_DIR";
const VENV_VAR: &str = "LAVENDER_VENV";

#[derive(Debug)]
pub(crate) struct GuardPaths {
    pub root: PathBuf,
    pub script: PathBuf,
    pub logs: PathBuf,
}

impl GuardPaths {
    pub fn for_app(app: &tauri::AppHandle) -> Result<Self, String> {
        let config = app.path().app_config_dir().ok().map(|dir| dir.join(CONFIG));
        let manifest = Path::new(env!("CARGO_MANIFEST_DIR"));
        Self::resolve(
            env_path(ROOT_VAR).as_deref(),
            config.as_deref(),
            env::current_exe().ok().as_deref(),
            manifest.parent().and_then(Path::parent),
            env_path(LOG_VAR).as_deref(),
        )
    }

    fn resolve(
        root_override: Option<&Path>,
        config: Option<&Path>,
        exe: Option<&Path>,
        build_root: Option<&Path>,
        log_override: Option<&Path>,
    ) -> Result<Self, String> {
        let config_label = config
            .map(|p| p.display().to_string())
            .unwrap_or_else(|| r"%APPDATA%\com.zining.lavender\lavender.json".into());
        let help = || {
            format!(
                "请将 {ROOT_VAR} 或 {config_label} 中的 repo_root 设为包含 {SCRIPT} 的仓库绝对路径。"
            )
        };
        let root = if let Some(root) = root_override.filter(|p| !p.as_os_str().is_empty()) {
            checked_root(root, ROOT_VAR).map_err(|err| format!("{err} {}", help()))?
        } else if let Some(root) = read_config(config).map_err(|err| format!("{err} {}", help()))? {
            checked_root(&root, &format!("{config_label} 的 repo_root"))
                .map_err(|err| format!("{err} {}", help()))?
        } else {
            let mut first_unusable = None;
            let mut found = None;
            let exe_dir = exe.and_then(Path::parent).map(normalize_windows_prefix);
            let ancestors = exe_dir
                .iter()
                .flat_map(|dir| dir.ancestors())
                .filter(|dir| dir.join("src").join("lavender").is_dir());
            let build_root = build_root
                .map(normalize_windows_prefix)
                .filter(|dir| dir.is_dir());
            for candidate in ancestors.chain(build_root.as_deref()) {
                match checked_root(candidate, "仓库路径") {
                    Ok(root) => {
                        found = Some(root);
                        break;
                    }
                    Err(err) => {
                        first_unusable.get_or_insert(err);
                    }
                }
            }
            found.ok_or_else(|| {
                let detail = first_unusable
                    .map(|err| format!("{err} "))
                    .unwrap_or_default();
                format!("找不到 Lavender 启动脚本 {SCRIPT}。{detail}{}", help())
            })?
        };
        let logs = absolute_path(
            log_override
                .filter(|p| !p.as_os_str().is_empty())
                .unwrap_or(&root.join("logs")),
            LOG_VAR,
        )?;
        check_length(&logs.join("core-00000000.log"), LOG_VAR)?;
        Ok(Self {
            script: root.join(SCRIPT),
            root,
            logs,
        })
    }

    pub fn prepare_logs(&self) -> Result<(), String> {
        fs::create_dir_all(&self.logs)
            .map_err(|err| format!("无法创建日志目录 {}：{err}", self.logs.display()))
    }

    pub fn validate_launch(&self) -> Result<PathBuf, String> {
        require_file(&self.script, "Lavender 启动脚本")?;
        let venv = absolute_path(
            &env_path(VENV_VAR).unwrap_or_else(|| self.root.join(".venv")),
            VENV_VAR,
        )?;
        let python = venv.join("Scripts").join("python.exe");
        check_length(&python, VENV_VAR)?;
        require_file(&python, "虚拟环境解释器")
            .map_err(|err| format!("{err} 请在仓库中运行 uv sync，或设置 {VENV_VAR}。"))?;
        Ok(venv)
    }
}

fn env_path(name: &str) -> Option<PathBuf> {
    env::var_os(name)
        .filter(|value| !value.is_empty())
        .map(PathBuf::from)
}

#[derive(serde::Deserialize)]
struct GuardConfig {
    repo_root: Option<PathBuf>,
}

fn read_config(path: Option<&Path>) -> Result<Option<PathBuf>, String> {
    let Some(path) = path else {
        return Ok(None);
    };
    let bytes = match fs::read(path) {
        Ok(bytes) => bytes,
        Err(err) if err.kind() == io::ErrorKind::NotFound => return Ok(None),
        Err(err) => return Err(format!("无法读取客户端配置 {}：{err}", path.display())),
    };
    // Windows editors may save config files as UTF-8 with a BOM.
    serde_json::from_slice::<GuardConfig>(bytes.strip_prefix(b"\xEF\xBB\xBF").unwrap_or(&bytes))
        .map(|config| config.repo_root)
        .map_err(|err| format!("客户端配置 {} 无法解析：{err}", path.display()))
}

fn checked_root(path: &Path, label: &str) -> Result<PathBuf, String> {
    let root = absolute_path(path, label)?;
    let script = root.join(SCRIPT);
    check_length(&script, label)?;
    require_file(&script, "Lavender 启动脚本")?;
    Ok(root)
}

fn require_file(path: &Path, label: &str) -> Result<(), String> {
    match fs::metadata(path) {
        Ok(info) if info.is_file() => Ok(()),
        Ok(_) => Err(format!("{label}不是文件：{}。", path.display())),
        Err(err) if err.kind() == io::ErrorKind::NotFound => {
            Err(format!("找不到{label}：{}。", path.display()))
        }
        Err(err) => Err(format!("无法访问{label} {}：{err}", path.display())),
    }
}

fn absolute_path(path: &Path, label: &str) -> Result<PathBuf, String> {
    let normalized = normalize_windows_prefix(path);
    if !normalized.is_absolute() || !supported_path(&normalized) {
        return Err(format!(
            "{label} 必须是有效的绝对路径：{}。",
            path.display()
        ));
    }
    check_length(&normalized, label)?;
    Ok(normalized)
}

// Do not pass verbatim/device paths to the Windows PowerShell 5.1 file provider.
#[cfg(windows)]
fn normalize_windows_prefix(path: &Path) -> PathBuf {
    let Some(text) = path.to_str() else {
        return path.to_owned();
    };
    let text = text.replace('/', "\\");
    if let Some(rest) = text.strip_prefix(r"\\?\") {
        if rest
            .get(..4)
            .is_some_and(|p| p.eq_ignore_ascii_case(r"UNC\"))
        {
            return PathBuf::from(format!(r"\\{}", &rest[4..]));
        }
        return PathBuf::from(rest);
    }
    PathBuf::from(text)
}

#[cfg(not(windows))]
fn normalize_windows_prefix(path: &Path) -> PathBuf {
    path.to_owned()
}

#[cfg(windows)]
fn supported_path(path: &Path) -> bool {
    use std::path::{Component, Prefix};
    let Some(text) = path.to_str() else {
        return false;
    };
    let relative_part = match path.components().next() {
        Some(Component::Prefix(prefix)) => match prefix.kind() {
            Prefix::Disk(_) => &text[2..],
            Prefix::UNC(server, share) if !server.is_empty() && !share.is_empty() => text,
            _ => return false,
        },
        _ => return false,
    };
    !relative_part
        .chars()
        .any(|ch| ch.is_control() || matches!(ch, '"' | '<' | '>' | '|' | ':' | '?' | '*'))
}

#[cfg(not(windows))]
fn supported_path(_: &Path) -> bool {
    true
}

#[cfg(windows)]
fn check_length(path: &Path, label: &str) -> Result<(), String> {
    use std::os::windows::ffi::OsStrExt;
    if path.as_os_str().encode_wide().count() >= 260 {
        return Err(format!(
            "{label} 的路径过长，Windows PowerShell 5.1 要求少于 260 个字符。请使用更短的路径：{}。",
            path.display()
        ));
    }
    Ok(())
}

#[cfg(not(windows))]
fn check_length(_: &Path, _: &str) -> Result<(), String> {
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{SystemTime, UNIX_EPOCH};

    struct Fixture(PathBuf);
    impl Fixture {
        fn new() -> Self {
            let id = SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap()
                .as_nanos();
            let path = Path::new(env!("CARGO_MANIFEST_DIR"))
                .join("target")
                .join(format!("guard-test-{}-{id}", std::process::id()));
            fs::create_dir_all(&path).unwrap();
            Self(path)
        }
        fn checkout(&self, name: &str) -> PathBuf {
            let path = self.0.join(name);
            fs::create_dir_all(path.join("src/lavender")).unwrap();
            fs::write(path.join(SCRIPT), b"# Test fixture, never run").unwrap();
            path
        }
    }
    impl Drop for Fixture {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    #[test]
    fn resolves_environment_then_app_config_then_executable_then_build_checkout() {
        let fixture = Fixture::new();
        let from_env = fixture.checkout("environment checkout");
        let from_cfg = fixture.checkout("config checkout");
        let from_exe = fixture.checkout("portable checkout");
        let from_build = fixture.checkout("build checkout");
        let config = fixture.0.join(CONFIG);
        fs::write(
            &config,
            serde_json::to_vec(&serde_json::json!({"repo_root": from_cfg})).unwrap(),
        )
        .unwrap();
        let exe = from_exe.join("dist/bin/client.exe");
        fs::create_dir_all(exe.parent().unwrap()).unwrap();
        // A stray same-named file beside the executable is not a checkout.
        fs::write(exe.with_file_name(SCRIPT), b"do not use").unwrap();
        let logs = fixture.0.join("other logs");
        let resolve = |root: Option<&Path>, exe: Option<&Path>| {
            GuardPaths::resolve(root, Some(&config), exe, Some(&from_build), Some(&logs))
        };

        assert_eq!(resolve(Some(&from_env), Some(&exe)).unwrap().root, from_env);
        assert_eq!(resolve(None, Some(&exe)).unwrap().root, from_cfg);
        fs::remove_file(&config).unwrap();
        let portable = resolve(None, Some(&exe)).unwrap();
        assert_eq!(portable.script, from_exe.join(SCRIPT));
        assert_eq!(portable.logs, logs);
        assert_eq!(resolve(None, None).unwrap().root, from_build);
        fs::remove_file(from_build.join(SCRIPT)).unwrap();
        let err = resolve(None, None).unwrap_err();
        assert!(
            err.contains(SCRIPT)
                && err.contains(ROOT_VAR)
                && err.contains(&*config.to_string_lossy())
        );
    }

    #[test]
    fn invalid_explicit_root_or_removed_script_has_actionable_error() {
        let fixture = Fixture::new();
        let checkout = fixture.checkout("fallback checkout");
        let wrong = fixture.0.join("missing script");
        let config = fixture.0.join(CONFIG);
        fs::create_dir(&wrong).unwrap();
        let err = GuardPaths::resolve(Some(&wrong), Some(&config), None, Some(&checkout), None)
            .unwrap_err();
        assert!(err.contains(&*wrong.join(SCRIPT).to_string_lossy()) && err.contains(ROOT_VAR));
        let err = GuardPaths::resolve(
            Some(Path::new("relative")),
            Some(&config),
            None,
            Some(&checkout),
            None,
        )
        .unwrap_err();
        assert!(err.contains("relative") && err.contains(ROOT_VAR));
        fs::write(
            &config,
            serde_json::to_vec(&serde_json::json!({"repo_root": wrong})).unwrap(),
        )
        .unwrap();
        let err =
            GuardPaths::resolve(None, Some(&config), None, Some(&checkout), None).unwrap_err();
        assert!(err.contains(&*wrong.join(SCRIPT).to_string_lossy()) && err.contains(CONFIG));
        let paths = GuardPaths::resolve(Some(&checkout), Some(&config), None, None, None).unwrap();
        assert_eq!(paths.logs, checkout.join("logs"));
        fs::remove_file(&paths.script).unwrap();
        assert!(paths.validate_launch().unwrap_err().contains(SCRIPT));
    }

    #[cfg(windows)]
    #[test]
    fn normalizes_extended_windows_paths_and_rejects_long_or_device_paths() {
        let fixture = Fixture::new();
        let checkout = fixture.checkout("extended checkout");
        let root = PathBuf::from(format!(r"\\?\{}", checkout.display()));
        let logs = Path::new(r"\\?\UNC\host\share\logs");
        let paths = GuardPaths::resolve(Some(&root), None, None, None, Some(logs)).unwrap();
        assert_eq!(paths.script, checkout.join(SCRIPT));
        assert_eq!(paths.logs, Path::new(r"\\host\share\logs"));
        assert!(absolute_path(Path::new(r"\\.\pipe\logs"), LOG_VAR).is_err());
        let long = checkout.join("x".repeat(260));
        let err = GuardPaths::resolve(Some(&root), None, None, None, Some(&long)).unwrap_err();
        assert!(err.contains("260") && err.contains(LOG_VAR));
    }
}
