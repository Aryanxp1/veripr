use rand::RngCore;
use serde::Serialize;
use std::path::Path;
use std::sync::atomic::{AtomicBool, AtomicU32, Ordering};
use std::sync::{Arc, Mutex};
use tauri::{AppHandle, Manager, RunEvent, State};
use tauri_plugin_dialog::DialogExt;
use tauri_plugin_shell::process::{CommandChild, CommandEvent};
use tauri_plugin_shell::ShellExt;

const MAX_SIDECAR_RESTARTS: u32 = 3;

#[derive(Clone, Serialize)]
struct BackendConnection {
    base_url: String,
    token: String,
}

#[derive(Clone, Serialize)]
struct SidecarStatus {
    ready: bool,
    base_url: String,
    error: String,
}

struct SidecarState {
    token: String,
    base_url: Arc<Mutex<String>>,
    error: Arc<Mutex<String>>,
    child: Arc<Mutex<Option<CommandChild>>>,
    restarts: Arc<AtomicU32>,
    shutting_down: Arc<AtomicBool>,
}

fn generate_ephemeral_token() -> String {
    let mut bytes = [0u8; 32];
    rand::thread_rng().fill_bytes(&mut bytes);
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

#[tauri::command]
async fn get_backend_connection(state: State<'_, SidecarState>) -> Result<BackendConnection, String> {
    let base_url_arc = state.base_url.clone();
    let err_arc = state.error.clone();
    let token = state.token.clone();

    let url = tauri::async_runtime::spawn_blocking(move || {
        for _ in 0..250 {
            if let Ok(guard) = base_url_arc.lock() {
                if !guard.is_empty() {
                    return Ok(guard.clone());
                }
            }
            std::thread::sleep(std::time::Duration::from_millis(100));
        }
        let err_msg = err_arc.lock().map(|g| g.clone()).unwrap_or_default();
        if err_msg.is_empty() {
            Err("Timed out waiting for local VeriPR sidecar to start.".to_string())
        } else {
            Err(format!("Local VeriPR sidecar failed to start: {err_msg}"))
        }
    })
    .await
    .map_err(|e| format!("Sidecar wait task failed: {e}"))??;

    Ok(BackendConnection { base_url: url, token })
}

#[tauri::command]
fn get_sidecar_status(state: State<'_, SidecarState>) -> SidecarStatus {
    let url = state.base_url.lock().map(|g| g.clone()).unwrap_or_default();
    let err = state.error.lock().map(|g| g.clone()).unwrap_or_default();
    SidecarStatus {
        ready: !url.is_empty(),
        base_url: url,
        error: err,
    }
}

const LEGACY_PLAINTEXT_APPROVAL_KEY_FILE: &str = "veripr_desktop_approval_p256.pem";

fn cleanup_legacy_plaintext_approval_key(dir: &Path) {
    let legacy = dir.join(LEGACY_PLAINTEXT_APPROVAL_KEY_FILE);
    if legacy.exists() {
        let _ = std::fs::remove_file(&legacy);
    }
}

#[tauri::command]
async fn pick_local_repo_folder(app: tauri::AppHandle) -> Option<String> {
    let (tx, rx) = std::sync::mpsc::channel();
    app.dialog().file().pick_folder(move |folder| {
        let _ = tx.send(folder);
    });
    let folder = tauri::async_runtime::spawn_blocking(move || rx.recv().ok().flatten())
        .await
        .ok()
        .flatten()?;
    folder.into_path().ok().map(|p| p.to_string_lossy().to_string())
}

fn launch_sidecar(
    app: AppHandle,
    token: String,
    base_url: Arc<Mutex<String>>,
    error: Arc<Mutex<String>>,
    child_slot: Arc<Mutex<Option<CommandChild>>>,
    restarts: Arc<AtomicU32>,
    shutting_down: Arc<AtomicBool>,
) -> Result<(), String> {
    let cmd = app
        .shell()
        .sidecar("veripr-backend")
        .map_err(|e| format!("Failed to locate veripr-backend sidecar: {e}"))?
        .args(["--host", "127.0.0.1", "--port", "0"])
        .env("VERIPR_DESKTOP_MODE", "1")
        .env("VERIPR_DESKTOP_TOKEN", &token)
        .env("VERIPR_PUBLIC_DEPLOY", "0");

    let (mut rx, child) = cmd
        .spawn()
        .map_err(|e| format!("Failed to spawn veripr-backend sidecar: {e}"))?;

    if let Ok(mut guard) = child_slot.lock() {
        *guard = Some(child);
    }

    tauri::async_runtime::spawn(async move {
        while let Some(event) = rx.recv().await {
            match event {
                CommandEvent::Stdout(line_bytes) => {
                    let line = String::from_utf8_lossy(&line_bytes);
                    if let Some(json_part) = line.trim().strip_prefix("VERIPR_SIDECAR_READY ") {
                        if let Ok(parsed) = serde_json::from_str::<serde_json::Value>(json_part) {
                            if let Some(port) = parsed.get("port").and_then(|p| p.as_u64()) {
                                if let Ok(mut guard) = base_url.lock() {
                                    *guard = format!("http://127.0.0.1:{port}");
                                }
                                if let Ok(mut guard) = error.lock() {
                                    guard.clear();
                                }
                                restarts.store(0, Ordering::SeqCst);
                            }
                        }
                    }
                }
                CommandEvent::Stderr(line_bytes) => {
                    let line = String::from_utf8_lossy(&line_bytes).trim().to_string();
                    let ready = base_url.lock().map(|g| !g.is_empty()).unwrap_or(false);
                    if !line.is_empty() && !ready {
                        if let Ok(mut guard) = error.lock() {
                            if guard.is_empty() {
                                *guard = line;
                            }
                        }
                    }
                }
                CommandEvent::Terminated(_) => {
                    if let Ok(mut guard) = base_url.lock() {
                        guard.clear();
                    }
                    if let Ok(mut guard) = child_slot.lock() {
                        guard.take();
                    }
                    if shutting_down.load(Ordering::SeqCst) {
                        break;
                    }
                    let attempt = restarts.fetch_add(1, Ordering::SeqCst) + 1;
                    if attempt > MAX_SIDECAR_RESTARTS {
                        if let Ok(mut guard) = error.lock() {
                            *guard = "Local VeriPR sidecar exited and could not be restarted.".to_string();
                        }
                        break;
                    }
                    if let Ok(mut guard) = error.lock() {
                        *guard = format!("Local VeriPR sidecar exited; restarting ({attempt}/{MAX_SIDECAR_RESTARTS}).");
                    }
                    if let Err(err) = launch_sidecar(
                        app.clone(),
                        token.clone(),
                        base_url.clone(),
                        error.clone(),
                        child_slot.clone(),
                        restarts.clone(),
                        shutting_down.clone(),
                    ) {
                        if let Ok(mut guard) = error.lock() {
                            *guard = err;
                        }
                    }
                    break;
                }
                _ => {}
            }
        }
    });

    Ok(())
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let token = generate_ephemeral_token();
    let state = SidecarState {
        token: token.clone(),
        base_url: Arc::new(Mutex::new(String::new())),
        error: Arc::new(Mutex::new(String::new())),
        child: Arc::new(Mutex::new(None)),
        restarts: Arc::new(AtomicU32::new(0)),
        shutting_down: Arc::new(AtomicBool::new(false)),
    };

    let base_url_ref = state.base_url.clone();
    let err_ref = state.error.clone();
    let child_ref = state.child.clone();
    let restarts_ref = state.restarts.clone();
    let shutting_down_ref = state.shutting_down.clone();

    let app = tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_shell::init())
        .manage(state)
        .invoke_handler(tauri::generate_handler![
            get_backend_connection,
            get_sidecar_status,
            pick_local_repo_folder
        ])
        .setup(move |app| {
            if let Ok(dir) = app.path().app_local_data_dir() {
                cleanup_legacy_plaintext_approval_key(&dir);
            }
            launch_sidecar(
                app.handle().clone(),
                token.clone(),
                base_url_ref.clone(),
                err_ref.clone(),
                child_ref.clone(),
                restarts_ref.clone(),
                shutting_down_ref.clone(),
            )?;
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building VeriPR desktop application");

    app.run(|app_handle, event| {
        if let RunEvent::Exit = event {
            let state: State<'_, SidecarState> = app_handle.state();
            state.shutting_down.store(true, Ordering::SeqCst);
            if let Ok(mut guard) = state.child.lock() {
                if let Some(child) = guard.take() {
                    let _ = child.kill();
                }
            };
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ephemeral_token_is_64_hex_and_unique() {
        let a = generate_ephemeral_token();
        let b = generate_ephemeral_token();
        assert_eq!(a.len(), 64);
        assert!(a.chars().all(|c| c.is_ascii_hexdigit()));
        assert_ne!(a, b);
    }

    #[test]
    fn cleanup_removes_legacy_plaintext_approval_key() {
        let tmp = std::env::temp_dir().join(format!("veripr_rust_test_{}", generate_ephemeral_token()));
        std::fs::create_dir_all(&tmp).expect("create temp dir");
        cleanup_legacy_plaintext_approval_key(&tmp);
        let key_path = tmp.join(LEGACY_PLAINTEXT_APPROVAL_KEY_FILE);
        std::fs::write(&key_path, "-----BEGIN PRIVATE KEY-----\nlegacy\n").expect("write legacy key");
        assert!(key_path.exists());
        cleanup_legacy_plaintext_approval_key(&tmp);
        assert!(!key_path.exists());
        let _ = std::fs::remove_dir_all(&tmp);
    }
}
