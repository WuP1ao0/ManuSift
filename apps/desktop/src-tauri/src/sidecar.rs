//! Win32 Job Object sidecar supervisor for the local Python `manusift-server` control plane.
//!
//! Guarantees:
//! - Binds the spawned Python launcher AND any descendant CPython / worker processes to a
//!   Win32 Job Object configured with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`.
//! - Polls `GET /health` over raw `std::net::TcpStream` so system HTTP/SOCKS proxies never
//!   intercept loopback traffic.
//! - Dropping `SidecarManager` closes the Job Object handle first, leaving 0 orphan processes.

use std::io::{BufRead, BufReader, Read, Write};
use std::net::{SocketAddr, TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};

use crate::generated_contracts::HealthResponse;

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct BackendConnectionInfo {
    pub base_url: String,
    pub auth_token: String,
    pub cas_root: String,
    pub pid: u32,
    pub boot_ms: f64,
    pub ready: bool,
}

// ---------------------------------------------------------------------------
// Win32 Job Object (with no-op fallback on non-Windows targets)
// ---------------------------------------------------------------------------

#[cfg(windows)]
mod win_job {
    use std::ffi::c_void;
    use std::os::windows::io::AsRawHandle;
    use std::process::Child;

    type Handle = *mut c_void;
    type Bool = i32;
    type Dword = u32;

    const JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS: i32 = 9;
    const JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE: Dword = 0x0000_2000;
    const PROCESS_TERMINATE: Dword = 0x0001;
    const PROCESS_SET_QUOTA: Dword = 0x0100;
    const PROCESS_QUERY_LIMITED_INFORMATION: Dword = 0x1000;
    const STILL_ACTIVE: Dword = 259;

    #[repr(C)]
    #[derive(Default)]
    struct IoCounters {
        read_operation_count: u64,
        write_operation_count: u64,
        other_operation_count: u64,
        read_transfer_count: u64,
        write_transfer_count: u64,
        other_transfer_count: u64,
    }

    #[repr(C)]
    #[derive(Default)]
    struct JobObjectBasicLimitInformation {
        per_process_user_time_limit: i64,
        per_job_user_time_limit: i64,
        limit_flags: Dword,
        minimum_working_set_size: usize,
        maximum_working_set_size: usize,
        active_process_limit: Dword,
        affinity: usize,
        priority_class: Dword,
        scheduling_class: Dword,
    }

    #[repr(C)]
    #[derive(Default)]
    struct JobObjectExtendedLimitInformation {
        basic_limit_information: JobObjectBasicLimitInformation,
        io_info: IoCounters,
        process_memory_limit: usize,
        job_memory_limit: usize,
        peak_process_memory_used: usize,
        peak_job_memory_used: usize,
    }

    extern "system" {
        fn CreateJobObjectW(lp_job_attributes: *const c_void, lp_name: *const u16) -> Handle;
        fn SetInformationJobObject(
            h_job: Handle,
            job_object_information_class: i32,
            lp_job_object_information: *const c_void,
            cb_job_object_information_length: Dword,
        ) -> Bool;
        fn AssignProcessToJobObject(h_job: Handle, h_process: Handle) -> Bool;
        fn IsProcessInJob(
            process_handle: Handle,
            job_handle: Handle,
            result: *mut Bool,
        ) -> Bool;
        fn CloseHandle(h_object: Handle) -> Bool;
        fn OpenProcess(
            dw_desired_access: Dword,
            b_inherit_handle: Bool,
            dw_process_id: Dword,
        ) -> Handle;
        fn GetExitCodeProcess(h_process: Handle, lp_exit_code: *mut Dword) -> Bool;
    }

    pub struct WinJobObject {
        handle: Handle,
    }

    // Kernel Job Object handles are safe to transfer across threads and close from any thread.
    unsafe impl Send for WinJobObject {}

    impl WinJobObject {
        pub fn new_kill_on_close() -> Result<Self, String> {
            unsafe {
                let h = CreateJobObjectW(std::ptr::null(), std::ptr::null());
                if h.is_null() {
                    return Err("CreateJobObjectW failed".into());
                }
                let mut info = JobObjectExtendedLimitInformation::default();
                info.basic_limit_information.limit_flags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
                let ok = SetInformationJobObject(
                    h,
                    JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
                    &info as *const _ as *const c_void,
                    std::mem::size_of::<JobObjectExtendedLimitInformation>() as Dword,
                );
                if ok == 0 {
                    CloseHandle(h);
                    return Err("SetInformationJobObject(JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE) failed".into());
                }
                Ok(Self { handle: h })
            }
        }

        pub fn assign(&self, child: &Child) -> Result<(), String> {
            unsafe {
                let ok = AssignProcessToJobObject(self.handle, child.as_raw_handle() as Handle);
                if ok == 0 {
                    return Err("AssignProcessToJobObject failed".into());
                }
                Ok(())
            }
        }

        /// Guard against the narrow race where a Windows `.venv\Scripts\python.exe` stub
        /// spawns the real CPython child before `assign(&child)` executes.
        pub fn assign_pid_if_needed(&self, pid: u32) {
            unsafe {
                let h = OpenProcess(
                    PROCESS_SET_QUOTA | PROCESS_TERMINATE | PROCESS_QUERY_LIMITED_INFORMATION,
                    0,
                    pid,
                );
                if h.is_null() {
                    return;
                }
                let mut in_job: Bool = 0;
                let checked = IsProcessInJob(h, self.handle, &mut in_job);
                if checked != 0 && in_job == 0 {
                    let _ = AssignProcessToJobObject(self.handle, h);
                }
                CloseHandle(h);
            }
        }
    }

    impl Drop for WinJobObject {
        fn drop(&mut self) {
            unsafe {
                if !self.handle.is_null() {
                    CloseHandle(self.handle);
                    self.handle = std::ptr::null_mut();
                }
            }
        }
    }

    pub fn is_pid_alive(pid: u32) -> bool {
        unsafe {
            let h = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid);
            if h.is_null() {
                return false;
            }
            let mut code: Dword = 0;
            let ok = GetExitCodeProcess(h, &mut code);
            CloseHandle(h);
            ok != 0 && code == STILL_ACTIVE
        }
    }
}

#[cfg(not(windows))]
mod win_job {
    use std::process::Child;

    pub struct WinJobObject;

    impl WinJobObject {
        pub fn new_kill_on_close() -> Result<Self, String> {
            Ok(Self)
        }

        pub fn assign(&self, _child: &Child) -> Result<(), String> {
            Ok(())
        }

        pub fn assign_pid_if_needed(&self, _pid: u32) {}
    }

    pub fn is_pid_alive(pid: u32) -> bool {
        std::path::Path::new(&format!("/proc/{pid}")).exists()
    }
}

pub use win_job::{is_pid_alive, WinJobObject};

// ---------------------------------------------------------------------------
// Helpers: port selection, token generation, path resolution, direct TCP HTTP
// ---------------------------------------------------------------------------

fn pick_free_port() -> Result<u16, String> {
    let listener = TcpListener::bind("127.0.0.1:0")
        .map_err(|e| format!("failed to bind ephemeral loopback port: {e}"))?;
    listener
        .local_addr()
        .map(|addr| addr.port())
        .map_err(|e| format!("failed to read bound port: {e}"))
}

fn generate_auth_token() -> Result<String, String> {
    let mut bytes = [0u8; 32];
    getrandom::getrandom(&mut bytes)
        .map_err(|e| format!("failed to generate random auth token: {e}"))?;
    let mut hex = String::with_capacity(64);
    for b in bytes {
        use std::fmt::Write as _;
        let _ = write!(&mut hex, "{b:02x}");
    }
    Ok(hex)
}

fn venv_python_relpath() -> &'static Path {
    if cfg!(windows) {
        Path::new(".venv/Scripts/python.exe")
    } else {
        Path::new(".venv/bin/python")
    }
}

fn find_repo_root_from(start: &Path) -> Option<PathBuf> {
    for ancestor in start.ancestors() {
        if ancestor.join("apps/backend/src/manusift_server").is_dir() {
            return Some(ancestor.to_path_buf());
        }
    }
    None
}

fn find_venv_root_from(start: &Path) -> Option<PathBuf> {
    let venv_rel = venv_python_relpath();
    for ancestor in start.ancestors() {
        if ancestor.join(venv_rel).is_file() {
            return Some(ancestor.to_path_buf());
        }
    }
    None
}

pub fn resolve_repo_root() -> Option<PathBuf> {
    if let Ok(cwd) = std::env::current_dir() {
        if let Some(root) = find_repo_root_from(&cwd) {
            return Some(root);
        }
    }
    if let Ok(exe) = std::env::current_exe() {
        if let Some(parent) = exe.parent() {
            if let Some(root) = find_repo_root_from(parent) {
                return Some(root);
            }
        }
    }
    if let Some(root) = find_repo_root_from(Path::new(env!("CARGO_MANIFEST_DIR"))) {
        return Some(root);
    }
    // Packaged / standalone fallback: a `.venv` bundled alongside the desktop executable.
    if let Ok(exe) = std::env::current_exe() {
        if let Some(parent) = exe.parent() {
            if let Some(root) = find_venv_root_from(parent) {
                return Some(root);
            }
        }
    }
    None
}

pub fn resolve_python_exe(repo_root: Option<&Path>) -> Result<PathBuf, String> {
    if let Ok(override_py) = std::env::var("MANUSIFT_PYTHON") {
        let trimmed = override_py.trim();
        if !trimmed.is_empty() {
            let p = PathBuf::from(trimmed);
            if p.is_file() {
                return Ok(p);
            }
            return Err(format!(
                "MANUSIFT_PYTHON points to missing executable: {}",
                p.display()
            ));
        }
    }

    if let Some(root) = repo_root {
        let candidate = root.join(venv_python_relpath());
        if candidate.is_file() {
            return Ok(candidate);
        }
    }

    Err(format!(
        "could not locate {} (set MANUSIFT_PYTHON to override)",
        venv_python_relpath().display()
    ))
}

fn resolve_workspace_dir(
    workspace_override: Option<PathBuf>,
    repo_root: Option<&Path>,
) -> PathBuf {
    if let Some(ws) = workspace_override {
        return ws;
    }
    if let Ok(env_ws) = std::env::var("MANUSIFT_V2_WORKSPACE") {
        let trimmed = env_ws.trim();
        if !trimmed.is_empty() {
            return PathBuf::from(trimmed);
        }
    }
    if let Some(root) = repo_root {
        return root.join(".manusift_cas");
    }
    std::env::temp_dir().join("manusift_cas")
}

fn decode_chunked_body(raw: &[u8]) -> Option<Vec<u8>> {
    let mut out = Vec::new();
    let mut idx = 0usize;
    while idx < raw.len() {
        let rel_crlf = raw[idx..].windows(2).position(|w| w == b"\r\n")?;
        let size_line = std::str::from_utf8(&raw[idx..idx + rel_crlf]).ok()?;
        let size_hex = size_line.split(';').next()?.trim();
        let chunk_size = usize::from_str_radix(size_hex, 16).ok()?;
        idx += rel_crlf + 2;
        if chunk_size == 0 {
            return Some(out);
        }
        if idx + chunk_size + 2 > raw.len() {
            return None;
        }
        out.extend_from_slice(&raw[idx..idx + chunk_size]);
        idx += chunk_size + 2;
    }
    Some(out)
}

/// Direct loopback HTTP GET `/health` over `TcpStream` — bypasses all OS/env HTTP/SOCKS proxies.
pub fn http_get_health(port: u16) -> Option<HealthResponse> {
    let addr = SocketAddr::from(([127, 0, 0, 1], port));
    let mut stream = TcpStream::connect_timeout(&addr, Duration::from_millis(150)).ok()?;
    let _ = stream.set_read_timeout(Some(Duration::from_millis(500)));
    let _ = stream.set_write_timeout(Some(Duration::from_millis(500)));

    let req = format!(
        "GET /health HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nAccept: application/json\r\nConnection: close\r\n\r\n"
    );
    stream.write_all(req.as_bytes()).ok()?;

    let mut raw = Vec::new();
    stream.read_to_end(&mut raw).ok()?;

    let split_pos = raw.windows(4).position(|w| w == b"\r\n\r\n")?;
    let header_bytes = &raw[..split_pos];
    let body_bytes = &raw[split_pos + 4..];

    let headers_str = std::str::from_utf8(header_bytes).ok()?;
    let status_line = headers_str.lines().next()?;
    if !(status_line.starts_with("HTTP/1.1 200") || status_line.starts_with("HTTP/1.0 200")) {
        return None;
    }

    let is_chunked = headers_str.lines().skip(1).any(|line| {
        let lower = line.to_ascii_lowercase();
        lower.starts_with("transfer-encoding:") && lower.contains("chunked")
    });

    if is_chunked {
        let decoded = decode_chunked_body(body_bytes)?;
        serde_json::from_slice::<HealthResponse>(&decoded).ok()
    } else {
        serde_json::from_slice::<HealthResponse>(body_bytes).ok()
    }
}

// ---------------------------------------------------------------------------
// SidecarManager
// ---------------------------------------------------------------------------

pub struct SidecarManager {
    // Field drop order matters: drop `job` BEFORE `child` so Win32 immediately
    // terminates the full process tree via JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE.
    job: Option<WinJobObject>,
    child: Option<Child>,
    launcher_pid: u32,
    server_pid: u32,
    port: u16,
    workspace: PathBuf,
    connection: BackendConnectionInfo,
    last_health: HealthResponse,
    stderr_tail: Arc<Mutex<Vec<String>>>,
}

impl SidecarManager {
    pub fn start() -> Result<Self, String> {
        Self::start_with_workspace(None)
    }

    pub fn start_with_workspace(workspace_override: Option<PathBuf>) -> Result<Self, String> {
        let repo_root = resolve_repo_root();
        let python_exe = resolve_python_exe(repo_root.as_deref())?;
        let workspace = resolve_workspace_dir(workspace_override, repo_root.as_deref());
        std::fs::create_dir_all(&workspace).map_err(|e| {
            format!(
                "failed to create workspace directory {}: {e}",
                workspace.display()
            )
        })?;

        let port = pick_free_port()?;
        let auth_token = generate_auth_token()?;
        let job = WinJobObject::new_kill_on_close()?;

        let mut cmd = Command::new(&python_exe);
        cmd.arg("-m")
            .arg("manusift_server.app")
            .arg("--host")
            .arg("127.0.0.1")
            .arg("--port")
            .arg(port.to_string())
            .arg("--workspace")
            .arg(&workspace)
            .env("MANUSIFT_AUTH_TOKEN", &auth_token)
            .env("MANUSIFT_CONTROL_PORT", port.to_string())
            .env("MANUSIFT_WORKER_PYTHON", &python_exe)
            .env("MANUSIFT_V2_WORKSPACE", &workspace)
            .env("PYTHONUNBUFFERED", "1")
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::piped());

        if let Some(ref root) = repo_root {
            cmd.current_dir(root);
        }

        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            const CREATE_NO_WINDOW: u32 = 0x0800_0000;
            cmd.creation_flags(CREATE_NO_WINDOW);
        }

        let mut child = cmd.spawn().map_err(|e| {
            format!(
                "failed to spawn sidecar ({} -m manusift_server.app): {e}",
                python_exe.display()
            )
        })?;

        let launcher_pid = child.id();
        if let Err(err) = job.assign(&child) {
            let _ = child.kill();
            let _ = child.wait();
            return Err(err);
        }

        // Drain stderr continuously so the pipe buffer can never stall uvicorn,
        // while keeping the last 50 lines for error diagnostics.
        let stderr_tail: Arc<Mutex<Vec<String>>> = Arc::new(Mutex::new(Vec::new()));
        if let Some(stderr) = child.stderr.take() {
            let tail = Arc::clone(&stderr_tail);
            thread::spawn(move || {
                let reader = BufReader::new(stderr);
                for line in reader.lines().map_while(Result::ok) {
                    if let Ok(mut buf) = tail.lock() {
                        if buf.len() >= 50 {
                            buf.remove(0);
                        }
                        buf.push(line);
                    }
                }
            });
        }

        let deadline = Instant::now() + Duration::from_secs(20);
        let mut ready_health: Option<HealthResponse> = None;

        while Instant::now() < deadline {
            if let Some(health) = http_get_health(port) {
                if health.ok {
                    ready_health = Some(health);
                    break;
                }
            }

            if let Ok(Some(exit_status)) = child.try_wait() {
                let stderr_snippet = stderr_tail
                    .lock()
                    .map(|lines| lines.join("\n"))
                    .unwrap_or_default();
                return Err(format!(
                    "manusift-server exited prematurely with {exit_status}. stderr:\n{stderr_snippet}"
                ));
            }

            thread::sleep(Duration::from_millis(25));
        }

        let health = match ready_health {
            Some(h) => h,
            None => {
                drop(job);
                let _ = child.kill();
                let _ = child.wait();
                let stderr_snippet = stderr_tail
                    .lock()
                    .map(|lines| lines.join("\n"))
                    .unwrap_or_default();
                return Err(format!(
                    "manusift-server on 127.0.0.1:{port} did not become healthy within 20s. stderr:\n{stderr_snippet}"
                ));
            }
        };

        let server_pid = u32::try_from(health.pid).unwrap_or(launcher_pid);
        if server_pid != launcher_pid {
            job.assign_pid_if_needed(server_pid);
        }

        let connection = BackendConnectionInfo {
            base_url: format!("http://127.0.0.1:{port}"),
            auth_token,
            cas_root: health.cas_root.clone(),
            pid: server_pid,
            boot_ms: health.boot_ms,
            ready: health.ok,
        };

        Ok(Self {
            job: Some(job),
            child: Some(child),
            launcher_pid,
            server_pid,
            port,
            workspace,
            connection,
            last_health: health,
            stderr_tail,
        })
    }

    pub fn connection_info(&self) -> &BackendConnectionInfo {
        &self.connection
    }

    pub fn last_health(&self) -> &HealthResponse {
        &self.last_health
    }

    pub fn launcher_pid(&self) -> u32 {
        self.launcher_pid
    }

    pub fn server_pid(&self) -> u32 {
        self.server_pid
    }

    pub fn port(&self) -> u16 {
        self.port
    }

    pub fn workspace(&self) -> &Path {
        &self.workspace
    }

    pub fn stderr_lines(&self) -> Vec<String> {
        self.stderr_tail
            .lock()
            .map(|buf| buf.clone())
            .unwrap_or_default()
    }

    pub fn is_alive(&mut self) -> bool {
        if let Some(ref mut child) = self.child {
            if let Ok(Some(_)) = child.try_wait() {
                return false;
            }
        }
        is_pid_alive(self.server_pid)
    }

    pub fn shutdown(&mut self) {
        // Drop the Win32 Job Object FIRST so JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        // terminates both the launcher stub and the real CPython process tree.
        drop(self.job.take());
        if let Some(mut child) = self.child.take() {
            let _ = child.kill();
            let _ = child.wait();
        }
        self.connection.ready = false;
    }
}

impl Drop for SidecarManager {
    fn drop(&mut self) {
        self.shutdown();
    }
}

// ---------------------------------------------------------------------------
// Live Integration Test
// ---------------------------------------------------------------------------

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{SystemTime, UNIX_EPOCH};

    #[test]
    fn test_sidecar_lifecycle_and_zero_orphans() {
        let nonce = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let temp_ws = std::env::temp_dir().join(format!(
            "manusift_sidecar_test_{}_{}",
            std::process::id(),
            nonce
        ));

        let t_start = Instant::now();
        let manager = SidecarManager::start_with_workspace(Some(temp_ws.clone()))
            .expect("SidecarManager failed to start manusift-server");
        let startup_ms = t_start.elapsed().as_secs_f64() * 1000.0;

        let info = manager.connection_info().clone();
        let health = manager.last_health().clone();
        let launcher_pid = manager.launcher_pid();
        let server_pid = manager.server_pid();

        println!(
            "[SIDECAR TEST] Ready at {} in {:.1}ms (server boot_ms={:.1}, launcher_pid={}, server_pid={}, cas_root={})",
            info.base_url, startup_ms, info.boot_ms, launcher_pid, server_pid, info.cas_root
        );
        println!(
            "[SIDECAR TEST] heavy_modules_loaded={:?}, active_workers={}",
            health.heavy_modules_loaded, health.active_workers
        );

        assert!(info.ready, "BackendConnectionInfo.ready must be true");
        assert!(
            info.base_url.starts_with("http://127.0.0.1:"),
            "Unexpected base_url: {}",
            info.base_url
        );
        assert_eq!(info.auth_token.len(), 64, "Auth token must be 64 hex chars");
        assert!(health.ok, "HealthResponse.ok must be true");
        assert!(
            health.heavy_modules_loaded.is_empty(),
            "Control plane leaked heavy forensic modules: {:?}",
            health.heavy_modules_loaded
        );
        assert!(
            is_pid_alive(server_pid),
            "Real server PID {server_pid} should be alive while SidecarManager is held"
        );

        // Drop SidecarManager -> closes Win32 Job Object -> kills launcher + real CPython server.
        let t_drop = Instant::now();
        drop(manager);

        let mut all_dead = false;
        for _ in 0..100 {
            if !is_pid_alive(launcher_pid) && !is_pid_alive(server_pid) {
                all_dead = true;
                break;
            }
            thread::sleep(Duration::from_millis(20));
        }
        let cleanup_ms = t_drop.elapsed().as_secs_f64() * 1000.0;

        let launcher_alive = is_pid_alive(launcher_pid);
        let server_alive = is_pid_alive(server_pid);
        println!(
            "[SIDECAR TEST] After drop ({:.1}ms): launcher_pid={} alive={}, server_pid={} alive={}",
            cleanup_ms, launcher_pid, launcher_alive, server_pid, server_alive
        );

        // Best-effort cleanup of temp workspace after processes have terminated.
        let _ = std::fs::remove_dir_all(&temp_ws);

        assert!(
            all_dead && !launcher_alive && !server_alive,
            "ORPHAN PROCESS DETECTED: launcher_pid={launcher_pid} (alive={launcher_alive}), server_pid={server_pid} (alive={server_alive})"
        );
    }

    #[test]
    fn test_repo_root_ignores_unrelated_venv_directory() {
        let nonce = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let fake_proj = std::env::temp_dir().join(format!(
            "manusift_unrelated_venv_{}_{}",
            std::process::id(),
            nonce
        ));
        let fake_py = fake_proj.join(venv_python_relpath());
        std::fs::create_dir_all(fake_py.parent().unwrap()).unwrap();
        std::fs::write(&fake_py, b"").unwrap();

        let resolved_from_fake = find_repo_root_from(&fake_proj);
        let _ = std::fs::remove_dir_all(&fake_proj);

        assert!(
            resolved_from_fake.is_none(),
            "unrelated directory containing only .venv must not be treated as ManuSift repo root"
        );

        let actual_root = resolve_repo_root().expect("should resolve ManuSift repo root");
        let py = resolve_python_exe(Some(&actual_root)).expect("should resolve .venv python");
        assert!(py.is_file(), "resolved python must exist: {}", py.display());
    }

    #[test]
    fn test_restart_replaces_sidecar_with_zero_leaked_pids() {
        let nonce = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let temp_ws = std::env::temp_dir().join(format!(
            "manusift_sidecar_restart_test_{}_{}",
            std::process::id(),
            nonce
        ));

        let mut first = SidecarManager::start_with_workspace(Some(temp_ws.clone()))
            .expect("first sidecar failed to start");
        let first_launcher_pid = first.launcher_pid();
        let first_server_pid = first.server_pid();
        assert!(is_pid_alive(first_server_pid));

        // Mirrors AppState::restart: shutdown & drop old manager BEFORE starting the replacement.
        first.shutdown();
        drop(first);

        let mut first_dead = false;
        for _ in 0..100 {
            if !is_pid_alive(first_launcher_pid) && !is_pid_alive(first_server_pid) {
                first_dead = true;
                break;
            }
            thread::sleep(Duration::from_millis(20));
        }
        assert!(
            first_dead,
            "previous sidecar leaked on restart: launcher_pid={first_launcher_pid}, server_pid={first_server_pid}"
        );

        let second = SidecarManager::start_with_workspace(Some(temp_ws.clone()))
            .expect("replacement sidecar failed to start");
        let second_launcher_pid = second.launcher_pid();
        let second_server_pid = second.server_pid();
        assert!(is_pid_alive(second_server_pid));
        assert!(second.last_health().heavy_modules_loaded.is_empty());

        drop(second);
        let mut second_dead = false;
        for _ in 0..100 {
            if !is_pid_alive(second_launcher_pid) && !is_pid_alive(second_server_pid) {
                second_dead = true;
                break;
            }
            thread::sleep(Duration::from_millis(20));
        }
        let _ = std::fs::remove_dir_all(&temp_ws);
        assert!(
            second_dead,
            "replacement sidecar leaked after drop: launcher_pid={second_launcher_pid}, server_pid={second_server_pid}"
        );
    }
}
