//! `observerd install-hooks` / `uninstall-hooks`.
//!
//! Append-only deep-merge into ~/.nostromo-review-agent/settings.json. Backs up the original
//! before any mutation. Uninstall restores from the most recent backup.

use anyhow::{bail, Context, Result};
use serde_json::{json, Value};
use std::path::{Path, PathBuf};

use super::{EMIT_SH, HOOK_EVENTS};

pub fn observer_hook_dir() -> PathBuf {
    super::super::db::observer_dir().join("hook")
}

pub fn emit_sh_path() -> PathBuf {
    observer_hook_dir().join("emit.sh")
}

pub fn settings_path() -> PathBuf {
    let home = std::env::var("HOME").expect("$HOME unset");
    PathBuf::from(home).join(".nostromo-review-agent/settings.json")
}

/// Install hooks.
///
/// Writes `emit.sh`, backs up `settings.json`, deep-merges our entries in
/// append-only fashion, atomically replaces the settings file.
///
/// Idempotent — re-running is safe. Existing entries for this command path
/// are detected and not re-added.
pub fn install() -> Result<()> {
    write_emit_sh()?;
    let settings = settings_path();
    if !settings.exists() {
        // Create a minimal settings.json with just our hooks.
        std::fs::create_dir_all(settings.parent().unwrap())?;
        atomic_write(
            &settings,
            serde_json::to_string_pretty(&json!({}))?.as_bytes(),
        )?;
    }

    let mut root: Value = read_json(&settings)?;
    if !root.is_object() {
        bail!(
            "{} does not contain a JSON object at the top level",
            settings.display()
        );
    }

    backup(&settings)?;

    // Ensure `.hooks` is an object.
    let root_obj = root.as_object_mut().unwrap();
    if !root_obj.contains_key("hooks") || !root_obj["hooks"].is_object() {
        root_obj.insert("hooks".into(), Value::Object(Default::default()));
    }
    let hooks = root_obj.get_mut("hooks").unwrap().as_object_mut().unwrap();

    let cmd_prefix = format!("{} ", emit_sh_path().display());

    let mut jq_warning = false;
    if which("jq").is_none() {
        jq_warning = true;
    }

    for event in HOOK_EVENTS {
        let entry = json!({
            "matcher": "*",
            "hooks": [
                {
                    "type": "command",
                    "command": format!("{}{event}", cmd_prefix),
                    "async": true,
                }
            ]
        });

        let list = hooks
            .entry(event.to_string())
            .or_insert_with(|| Value::Array(vec![]));
        if !list.is_array() {
            bail!("hooks.{event} exists but is not an array");
        }
        let arr = list.as_array_mut().unwrap();

        let already = arr.iter().any(|existing| {
            existing
                .get("hooks")
                .and_then(|h| h.as_array())
                .map(|inner| {
                    inner.iter().any(|h| {
                        h.get("command")
                            .and_then(|c| c.as_str())
                            .map(|c| c.starts_with(cmd_prefix.trim_end()))
                            .unwrap_or(false)
                    })
                })
                .unwrap_or(false)
        });

        if !already {
            arr.push(entry);
        }
    }

    let pretty = serde_json::to_string_pretty(&root)?;
    atomic_write(&settings, pretty.as_bytes())?;

    println!("installed hooks -> {}", settings.display());
    if jq_warning {
        eprintln!(
            "warning: `jq` not found on PATH. Hooks will still work via the \
             ?hook= query-param fallback, but installing jq (e.g. `brew install jq`) \
             is recommended for richer payload enrichment."
        );
    }
    Ok(())
}

/// Restore `~/.nostromo-review-agent/settings.json` from the most recent
/// `settings.json.bak.<epoch>` backup we wrote.
pub fn uninstall() -> Result<()> {
    let settings = settings_path();
    let parent = settings.parent().unwrap();
    let mut backups: Vec<_> = std::fs::read_dir(parent)?
        .filter_map(|e| e.ok())
        .map(|e| e.path())
        .filter(|p| {
            p.file_name()
                .and_then(|f| f.to_str())
                .map(|f| f.starts_with("settings.json.bak."))
                .unwrap_or(false)
        })
        .collect();
    backups.sort();
    let Some(newest) = backups.pop() else {
        bail!(
            "no {parent}/settings.json.bak.* backups found; nothing to restore",
            parent = parent.display()
        );
    };

    std::fs::copy(&newest, &settings)?;
    println!("restored {} from {}", settings.display(), newest.display());
    Ok(())
}

fn write_emit_sh() -> Result<()> {
    let dir = observer_hook_dir();
    std::fs::create_dir_all(&dir)?;
    let path = emit_sh_path();
    // Bake this session's data dir + daemon URL into the hook so multiple
    // logged-in observerd instances (on distinct ports) don't cross-talk.
    let observer_dir = super::super::db::observer_dir();
    let script = EMIT_SH
        .replace("__OBSERVER_DIR__", &observer_dir.display().to_string())
        .replace("__OBSERVER_EVENT_URL__", &observer_event_url());
    std::fs::write(&path, script)?;
    use std::os::unix::fs::PermissionsExt;
    std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o755))?;
    Ok(())
}

/// Base URL this session's observerd serves `/event` on, derived from
/// `NOSTROMO_REVIEW_BIND` (`host:port`). A wildcard / empty bind host is reached over
/// loopback. Defaults to `http://127.0.0.1:8787` when `NOSTROMO_REVIEW_BIND` is unset.
fn observer_event_url() -> String {
    let addr = std::env::var("NOSTROMO_REVIEW_BIND").ok()
        .and_then(|value| value.parse::<std::net::SocketAddr>().ok())
        .filter(|addr| addr.ip().is_loopback())
        .unwrap_or_else(|| ([127, 0, 0, 1], 8787).into());
    format!("http://{addr}")
}

fn backup(path: &Path) -> Result<PathBuf> {
    let ts = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)?
        .as_secs();
    let backup = path.with_file_name(format!(
        "{}.bak.{ts}",
        path.file_name().unwrap().to_string_lossy()
    ));
    std::fs::copy(path, &backup).with_context(|| format!("backup to {}", backup.display()))?;
    println!("backup: {}", backup.display());
    Ok(backup)
}

fn read_json(path: &Path) -> Result<Value> {
    let s = std::fs::read_to_string(path).with_context(|| format!("read {}", path.display()))?;
    serde_json::from_str(&s).with_context(|| format!("parse JSON in {}", path.display()))
}

fn atomic_write(dest: &Path, bytes: &[u8]) -> Result<()> {
    let tmp = dest.with_extension("tmp");
    std::fs::write(&tmp, bytes)?;
    std::fs::rename(&tmp, dest)?;
    Ok(())
}

fn which(bin: &str) -> Option<PathBuf> {
    std::env::var_os("PATH").and_then(|paths| {
        std::env::split_paths(&paths)
            .map(|p| p.join(bin))
            .find(|p| p.is_file())
    })
}
