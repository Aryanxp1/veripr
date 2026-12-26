use base64::{engine::general_purpose::URL_SAFE_NO_PAD, Engine as _};
use p256::ecdsa::{signature::Signer, DerSignature, SigningKey};
use p256::pkcs8::{DecodePrivateKey, EncodePrivateKey, EncodePublicKey, LineEnding};
use rand::RngCore;
use serde::Serialize;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, AtomicU32, Ordering};
use std::sync::{Arc, Mutex};
use tauri::{AppHandle, Manager, RunEvent, State};
use tauri_plugin_dialog::{DialogExt, MessageDialogButtons, MessageDialogKind};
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

#[derive(Serialize)]
struct DesktopApprovalKeyInfo {
    credential_id: String,
    public_key_pem: String,
    algorithm: String,
}

#[derive(Serialize)]
struct DesktopApprovalSignature {
    confirmed: bool,
    signature_b64: String,
}

fn approval_key_path(app: &AppHandle) -> Result<PathBuf, String> {
    let dir = app
        .path()
        .app_local_data_dir()
        .map_err(|e| format!("Failed to locate app data dir: {e}"))?;
    std::fs::create_dir_all(&dir).map_err(|e| format!("Failed to create app data dir: {e}"))?;
    Ok(dir.join("veripr_desktop_approval_p256.pem"))
}

fn load_or_create_signing_key(app: &AppHandle) -> Result<SigningKey, String> {
    let path = approval_key_path(app)?;
    if path.exists() {
        let pem = std::fs::read_to_string(&path).map_err(|e| format!("Read approval key failed: {e}"))?;
        return SigningKey::from_pkcs8_pem(&pem).map_err(|e| format!("Invalid stored approval key: {e}"));
    }
    let key = SigningKey::random(&mut p256::elliptic_curve::rand_core::OsRng);
    let pem = key
        .to_pkcs8_pem(LineEnding::LF)
        .map_err(|e| format!("Encode approval key failed: {e}"))?;
    std::fs::write(&path, pem.as_bytes()).map_err(|e| format!("Persist approval key failed: {e}"))?;
    Ok(key)
}

#[tauri::command]
fn get_or_create_desktop_approval_key(app: AppHandle) -> Result<DesktopApprovalKeyInfo, String> {
    let key = load_or_create_signing_key(&app)?;
    let pub_pem = key
        .verifying_key()
        .to_public_key_pem(LineEnding::LF)
        .map_err(|e| format!("Encode public key failed: {e}"))?;
    Ok(DesktopApprovalKeyInfo {
        credential_id: "desktop-os-p256".to_string(),
        public_key_pem: pub_pem,
        algorithm: "ES256".to_string(),
    })
}

#[tauri::command]
async fn confirm_and_sign_approval(
    app: AppHandle,
    canonical_message: String,
    path: String,
    title: String,
    patch_hash: String,
) -> Result<DesktopApprovalSignature, String> {
    let short_hash: String = patch_hash.chars().take(12).collect();
    let msg = format!(
        "Confirm independent human patch approval?\n\nFile: {path}\nFinding: {title}\nPatch SHA-256: {short_hash}\n\nThis issues a single-use cryptographic approval signature bound to the exact patch bytes."
    );
    let (tx, rx) = std::sync::mpsc::channel();
    app.dialog()
        .message(msg)
        .title("VeriPR — Confirm Patch Approval")
        .kind(MessageDialogKind::Warning)
        .buttons(MessageDialogButtons::OkCancel)
        .show(move |accepted| {
            let _ = tx.send(accepted);
        });
    let accepted = tauri::async_runtime::spawn_blocking(move || rx.recv().unwrap_or(false))
        .await
        .map_err(|e| format!("Approval dialog wait failed: {e}"))?;
    if !accepted {
        return Ok(DesktopApprovalSignature {
            confirmed: false,
            signature_b64: String::new(),
        });
    }
    let key = load_or_create_signing_key(&app)?;
    let sig: DerSignature = key.sign(canonical_message.as_bytes());
    Ok(DesktopApprovalSignature {
        confirmed: true,
        signature_b64: URL_SAFE_NO_PAD.encode(sig.as_bytes()),
    })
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
            pick_local_repo_folder,
            get_or_create_desktop_approval_key,
            confirm_and_sign_approval
        ])
        .setup(move |app| {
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
