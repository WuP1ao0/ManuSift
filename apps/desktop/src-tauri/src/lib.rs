pub mod generated_contracts;
pub mod sidecar;

use std::sync::{Arc, Mutex};

use tauri::{AppHandle, Manager, RunEvent, State};
use tauri_plugin_dialog::{DialogExt, FilePath};

use crate::sidecar::{BackendConnectionInfo, SidecarManager};

#[derive(Clone, Default)]
pub struct AppState {
    sidecar: Arc<Mutex<Option<SidecarManager>>>,
}

impl AppState {
    pub fn new() -> Self {
        Self {
            sidecar: Arc::new(Mutex::new(None)),
        }
    }

    pub fn ensure_started(&self) -> Result<BackendConnectionInfo, String> {
        let mut guard = self
            .sidecar
            .lock()
            .map_err(|_| "sidecar state mutex poisoned".to_string())?;

        if let Some(ref mut mgr) = *guard {
            if mgr.is_alive() {
                return Ok(mgr.connection_info().clone());
            }
            // Existing sidecar died unexpectedly; drop it cleanly before restarting.
            *guard = None;
        }

        let mgr = SidecarManager::start()?;
        let info = mgr.connection_info().clone();
        *guard = Some(mgr);
        Ok(info)
    }

    pub fn restart(&self) -> Result<BackendConnectionInfo, String> {
        let mut guard = self
            .sidecar
            .lock()
            .map_err(|_| "sidecar state mutex poisoned".to_string())?;

        // Drop previous SidecarManager first so its Win32 Job Object terminates the old tree.
        if let Some(mut old) = guard.take() {
            old.shutdown();
            drop(old);
        }

        let mgr = SidecarManager::start()?;
        let info = mgr.connection_info().clone();
        *guard = Some(mgr);
        Ok(info)
    }

    pub fn shutdown(&self) {
        if let Ok(mut guard) = self.sidecar.lock() {
            if let Some(mut mgr) = guard.take() {
                mgr.shutdown();
            }
        }
    }
}

fn file_path_to_string(fp: FilePath) -> String {
    match fp.into_path() {
        Ok(path) => path.to_string_lossy().into_owned(),
        Err(orig) => orig.to_string(),
    }
}

#[tauri::command]
async fn get_backend_info(state: State<'_, AppState>) -> Result<BackendConnectionInfo, String> {
    let app_state = state.inner().clone();
    tauri::async_runtime::spawn_blocking(move || app_state.ensure_started())
        .await
        .map_err(|e| format!("failed to join backend startup task: {e}"))?
}

#[tauri::command]
async fn restart_backend(state: State<'_, AppState>) -> Result<BackendConnectionInfo, String> {
    let app_state = state.inner().clone();
    tauri::async_runtime::spawn_blocking(move || app_state.restart())
        .await
        .map_err(|e| format!("failed to join backend restart task: {e}"))?
}

#[tauri::command]
async fn pick_pdf_file(app: AppHandle) -> Result<Option<String>, String> {
    tauri::async_runtime::spawn_blocking(move || {
        app.dialog()
            .file()
            .set_title("Select Manuscript PDF")
            .add_filter("PDF Manuscript", &["pdf"])
            .blocking_pick_file()
            .map(file_path_to_string)
    })
    .await
    .map_err(|e| format!("failed to join PDF picker task: {e}"))
}

#[tauri::command]
async fn pick_companion_files(app: AppHandle) -> Result<Vec<String>, String> {
    tauri::async_runtime::spawn_blocking(move || {
        app.dialog()
            .file()
            .set_title("Select Companion Data / Supplementary Files")
            .add_filter("Companion Data", &["xlsx", "xls", "csv", "pdf"])
            .blocking_pick_files()
            .map(|files| files.into_iter().map(file_path_to_string).collect())
            .unwrap_or_default()
    })
    .await
    .map_err(|e| format!("failed to join companion file picker task: {e}"))
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let app_state = AppState::new();
    let app = tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .manage(app_state.clone())
        .setup(move |app| {
            let state = app.state::<AppState>().inner().clone();
            // Warm up the lightweight Python control plane in the background so the window opens immediately.
            tauri::async_runtime::spawn_blocking(move || {
                if let Err(err) = state.ensure_started() {
                    eprintln!("[ManuSift] Sidecar startup warning: {err}");
                }
            });
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            get_backend_info,
            restart_backend,
            pick_pdf_file,
            pick_companion_files,
        ])
        .build(tauri::generate_context!())
        .expect("error while building ManuSift Tauri application");

    app.run(move |app_handle, event| {
        if let RunEvent::Exit = event {
            if let Some(state) = app_handle.try_state::<AppState>() {
                state.shutdown();
            }
        }
    });
}
