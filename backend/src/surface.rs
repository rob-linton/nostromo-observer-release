//! Bring the claude window behind a given session_id to the front.
//!
//! Strategy:
//!   1. Get the session's `cwd` from the DB.
//!   2. `pgrep -f 'native-binary/claude'` to find all live claude PIDs.
//!   3. For each, read its cwd via `lsof -p $PID -a -d cwd`. Keep matches.
//!   4. Walk the parent chain up to ~8 hops. Substring-match the parent
//!      `command=` path against known GUI apps (Visual Studio Code / forks,
//!      Terminal, iTerm). Dispatch by app.
//!   5. If no live PID matches, fall back to `<cli> <cwd>` or `open -a`.
//!
//! Verified on reviewer's machine: `lsof -t <transcript_path>` does NOT return the
//! claude PID (only Spotlight/Virtualization indexers), so we can't use it.
//! `pgrep -f 'native-binary/claude'` + cwd matching is the reliable path.

use anyhow::{Context, Result};
use serde::Serialize;
use sqlx::SqlitePool;
use std::path::PathBuf;
use tokio::process::Command;

#[derive(Debug, Clone, Serialize)]
pub struct SurfaceOutcome {
    pub ok: bool,
    pub via: String,
    pub details: String,
}

impl SurfaceOutcome {
    fn ok(via: &str, details: impl Into<String>) -> Self {
        Self {
            ok: true,
            via: via.to_string(),
            details: details.into(),
        }
    }
    fn fail(via: &str, details: impl Into<String>) -> Self {
        Self {
            ok: false,
            via: via.to_string(),
            details: details.into(),
        }
    }
}

/// Find + raise the window hosting `session_id`.
pub async fn surface_session(pool: &SqlitePool, session_id: &str) -> Result<SurfaceOutcome> {
    // 1. Session cwd.
    let cwd: Option<String> = sqlx::query_scalar(
        r#"SELECT cwd
             FROM events
            WHERE session_id = ?
            ORDER BY ts DESC, id DESC
            LIMIT 1"#,
    )
    .bind(session_id)
    .fetch_optional(pool)
    .await?;
    let Some(cwd) = cwd else {
        return Ok(SurfaceOutcome::fail("none", "no events recorded for session"));
    };

    // 2. Find claude PIDs whose cwd matches this session.
    let matching = find_claude_pids_with_cwd(&cwd).await.unwrap_or_default();

    if let Some(pid) = matching.first().copied() {
        // 3. Walk parents to identify the GUI app.
        if let Some(parent_cmd) = find_gui_ancestor_command(pid).await {
            tracing::info!(pid, parent = %parent_cmd, "found GUI ancestor");
            if is_vscode_family(&parent_cmd) {
                return vscode_raise(&cwd).await;
            }
            if parent_cmd.contains("/Terminal.app/") {
                let tty = tty_of(pid).await;
                return terminal_raise(tty.as_deref()).await;
            }
            if parent_cmd.contains("/iTerm.app/") || parent_cmd.contains("/iTerm2.app/") {
                let tty = tty_of(pid).await;
                return iterm_raise(tty.as_deref()).await;
            }
            // Unknown but identifiable — just activate the .app bundle.
            if let Some(app) = app_name_from_path(&parent_cmd) {
                return app_activate(&app).await;
            }
        }
    }

    // 4. Fallback: no live claude matched — activate a folder window.
    //    VS Code is the dominant path, so try it first. Use the project
    //    root (nearest .git ancestor) so we reuse an existing VS Code
    //    window instead of opening a new one for a subdir.
    if let Some(code) = find_cli_on_path("code") {
        let target = project_root_for(&cwd).unwrap_or_else(|| cwd.clone());
        if spawn(&code, &[&target]).await.is_ok() {
            return Ok(SurfaceOutcome::ok(
                "fallback-vscode",
                format!("opened/activated {target}"),
            ));
        }
    }
    // Last-ditch: open the folder in a new Terminal tab.
    if spawn("/usr/bin/open", &["-a", "Terminal", &cwd])
        .await
        .is_ok()
    {
        return Ok(SurfaceOutcome::ok(
            "fallback-terminal",
            format!("spawned new Terminal tab at {cwd}"),
        ));
    }

    Ok(SurfaceOutcome::fail(
        "none",
        "no live claude process and no usable fallback",
    ))
}

// ---------- PID discovery ----------

async fn find_claude_pids_with_cwd(target_cwd: &str) -> Result<Vec<u32>> {
    let pgrep = Command::new("/usr/bin/pgrep")
        .args(["-f", "native-binary/claude"])
        .output()
        .await?;
    if !pgrep.status.success() {
        return Ok(Vec::new());
    }
    let mut out = Vec::new();
    for line in String::from_utf8_lossy(&pgrep.stdout).lines() {
        let Ok(pid) = line.trim().parse::<u32>() else {
            continue;
        };
        if let Some(cwd) = cwd_of(pid).await {
            if cwd == target_cwd {
                out.push(pid);
            }
        }
    }
    Ok(out)
}

async fn cwd_of(pid: u32) -> Option<String> {
    let res = Command::new("/usr/sbin/lsof")
        .args(["-p", &pid.to_string(), "-a", "-d", "cwd"])
        .output()
        .await
        .ok()?;
    if !res.status.success() {
        return None;
    }
    // Format: `claude  983  reviewer  cwd    DIR   1,16   928 179707863 /path/to/cwd`
    let s = String::from_utf8_lossy(&res.stdout);
    let last = s.lines().last()?;
    let path = last.split_whitespace().last()?;
    if path == "NAME" {
        return None;
    } // header only
    Some(path.to_string())
}

async fn tty_of(pid: u32) -> Option<String> {
    let res = Command::new("/bin/ps")
        .args(["-p", &pid.to_string(), "-o", "tty="])
        .output()
        .await
        .ok()?;
    if !res.status.success() {
        return None;
    }
    let tty = String::from_utf8_lossy(&res.stdout).trim().to_string();
    if tty.is_empty() || tty == "?" || tty == "??" {
        return None;
    }
    Some(format!("/dev/{tty}"))
}

/// Walk parents up to 8 hops until we find a `command=` path that lives under
/// `/Applications/<App>.app/`. Returns the full command string of that
/// ancestor.
async fn find_gui_ancestor_command(pid: u32) -> Option<String> {
    let mut current = pid;
    for _ in 0..8 {
        let (ppid, cmd) = ps_ppid_command(current).await?;
        if cmd.contains("/Applications/") && cmd.contains(".app/") {
            return Some(cmd);
        }
        if ppid <= 1 {
            return None;
        }
        current = ppid;
    }
    None
}

async fn ps_ppid_command(pid: u32) -> Option<(u32, String)> {
    let out = Command::new("/bin/ps")
        .args(["-p", &pid.to_string(), "-o", "ppid=,command="])
        .output()
        .await
        .ok()?;
    if !out.status.success() {
        return None;
    }
    let line = String::from_utf8_lossy(&out.stdout);
    let trimmed = line.trim_start();
    let (ppid_str, rest) = trimmed.split_once(char::is_whitespace)?;
    let ppid = ppid_str.trim().parse::<u32>().ok()?;
    Some((ppid, rest.trim().to_string()))
}

// ---------- raise strategies ----------

fn is_vscode_family(cmd: &str) -> bool {
    cmd.contains("/Visual Studio Code.app/")
        || cmd.contains("/Code - Insiders.app/")
        || cmd.contains("/Cursor.app/")
        || cmd.contains("/Windsurf.app/")
        || cmd.contains("/VSCodium.app/")
}

async fn vscode_raise(cwd: &str) -> Result<SurfaceOutcome> {
    let target = project_root_for(cwd).unwrap_or_else(|| cwd.to_string());
    let folder_name = std::path::Path::new(&target)
        .file_name()
        .and_then(|s| s.to_str())
        .unwrap_or(&target)
        .to_string();

    // Preferred path: use System Events / Accessibility to iterate VS Code's
    // windows and raise one whose title contains the folder name. `code
    // <path>` alone is unreliable — it only reuses a window when the path
    // matches the workspace root EXACTLY; multi-root workspaces,
    // `.code-workspace` files, remote containers and symlinked paths all
    // break that. AX window-matching handles all of these.
    if let Some(raised) = applescript_raise_vscode_window(&folder_name).await {
        return Ok(SurfaceOutcome::ok("vscode", raised));
    }

    // Fallback: CLI with the project root. Opens a new window if no match.
    let code = find_cli_on_path("code")
        .or_else(|| find_cli_on_path("cursor"))
        .or_else(|| find_cli_on_path("windsurf"))
        .or_else(|| find_cli_on_path("codium"));
    let Some(cli) = code else {
        return Ok(SurfaceOutcome::fail(
            "vscode",
            "no AX match and no code/cursor/windsurf CLI on PATH",
        ));
    };
    spawn(&cli, &[&target])
        .await
        .context("code <target> failed")?;
    Ok(SurfaceOutcome::ok(
        "vscode-cli",
        format!("{cli} {target} (AX had no match)"),
    ))
}

/// Try to bring a VS Code window to the front. The window title contains
/// `folder_name` — VS Code titles its windows like
/// `"<file> — <workspace-root-basename>"`, so a folder-name substring match
/// is reliable.
///
/// Primary strategy: click the matching entry in VS Code's **Window menu**.
/// That's the app's native "switch to this window" action — guaranteed to
/// work regardless of the window's current focus state. Every open VS Code
/// window appears as a menu item in `Window`.
///
/// Fallback: `AXRaise` on the matching window. Known to be a no-op for some
/// Electron builds (Chromium manages its own window stack), but it's free
/// to try before giving up.
///
/// Returns `Some(result)` if the script definitively switched a window;
/// `None` if no window matched or Accessibility permission is missing.
async fn applescript_raise_vscode_window(folder_name: &str) -> Option<String> {
    let script = r#"
        on run argv
            set target to item 1 of argv
            try
                tell application "Visual Studio Code" to activate
            end try
            try
                tell application "System Events"
                    tell process "Code"
                        -- Primary: click the Window-menu item for our target.
                        try
                            set windowMenu to menu "Window" of menu bar 1
                            repeat with mi in menu items of windowMenu
                                try
                                    set mn to name of mi
                                    if mn is not missing value and mn contains target then
                                        click mi
                                        return "menu-clicked:" & mn
                                    end if
                                end try
                            end repeat
                        end try
                        -- Fallback: AXRaise the matching window.
                        repeat with w in windows
                            try
                                set wn to name of w
                                if wn contains target then
                                    perform action "AXRaise" of w
                                    return "axraise:" & wn
                                end if
                            end try
                        end repeat
                    end tell
                end tell
            end try
            return "no-match"
        end run
    "#;
    let out = Command::new("/usr/bin/osascript")
        .args(["-e", script, folder_name])
        .output()
        .await
        .ok()?;
    if !out.status.success() {
        return None;
    }
    let result = String::from_utf8_lossy(&out.stdout).trim().to_string();
    if result.starts_with("menu-clicked:") || result.starts_with("axraise:") {
        Some(result)
    } else {
        None
    }
}

/// Walk up from `cwd` looking for a `.git` entry (directory OR file).
/// Returns the first ancestor that has one — that's the project root, which
/// is also the path VS Code will treat as a workspace match. Caps at 16 hops.
fn project_root_for(cwd: &str) -> Option<String> {
    let mut current = std::path::Path::new(cwd);
    for _ in 0..16 {
        if current.join(".git").exists() {
            return Some(current.to_string_lossy().to_string());
        }
        match current.parent() {
            Some(p) if p != current => current = p,
            _ => return None,
        }
    }
    None
}

async fn terminal_raise(tty: Option<&str>) -> Result<SurfaceOutcome> {
    let Some(tty) = tty else {
        let _ = Command::new("/usr/bin/osascript")
            .args(["-e", r#"tell application "Terminal" to activate"#])
            .output()
            .await;
        return Ok(SurfaceOutcome::ok("terminal", "app activated (no tty)"));
    };
    // Args are passed via `run` handler's `argv` to avoid string interpolation.
    let script = r#"
        on run argv
            set target to item 1 of argv
            tell application "Terminal"
                activate
                repeat with w in windows
                    repeat with t in tabs of w
                        try
                            if tty of t is target then
                                set selected of t to true
                                set frontmost of w to true
                                return "raised"
                            end if
                        end try
                    end repeat
                end repeat
            end tell
            return "no-match"
        end run
    "#;
    let out = Command::new("/usr/bin/osascript")
        .args(["-e", script, tty])
        .output()
        .await?;
    if out.status.success() {
        let res = String::from_utf8_lossy(&out.stdout).trim().to_string();
        return Ok(SurfaceOutcome::ok("terminal", res));
    }
    Ok(SurfaceOutcome::fail(
        "terminal",
        String::from_utf8_lossy(&out.stderr).to_string(),
    ))
}

async fn iterm_raise(tty: Option<&str>) -> Result<SurfaceOutcome> {
    let Some(tty) = tty else {
        let _ = Command::new("/usr/bin/osascript")
            .args(["-e", r#"tell application "iTerm" to activate"#])
            .output()
            .await;
        return Ok(SurfaceOutcome::ok("iterm", "app activated (no tty)"));
    };
    let script = r#"
        on run argv
            set target to item 1 of argv
            tell application "iTerm"
                activate
                repeat with w in windows
                    repeat with t in tabs of w
                        repeat with s in sessions of t
                            try
                                if tty of s is target then
                                    select s
                                    return "raised"
                                end if
                            end try
                        end repeat
                    end repeat
                end repeat
            end tell
            return "no-match"
        end run
    "#;
    let out = Command::new("/usr/bin/osascript")
        .args(["-e", script, tty])
        .output()
        .await?;
    if out.status.success() {
        let res = String::from_utf8_lossy(&out.stdout).trim().to_string();
        return Ok(SurfaceOutcome::ok("iterm", res));
    }
    Ok(SurfaceOutcome::fail(
        "iterm",
        String::from_utf8_lossy(&out.stderr).to_string(),
    ))
}

async fn app_activate(app_name: &str) -> Result<SurfaceOutcome> {
    // Activate by app name (e.g. "Kitty", "Ghostty"). Argv-passing avoids
    // quote injection if the app name has odd characters.
    let script = r#"
        on run argv
            tell application (item 1 of argv) to activate
            return "activated"
        end run
    "#;
    let out = Command::new("/usr/bin/osascript")
        .args(["-e", script, app_name])
        .output()
        .await?;
    if out.status.success() {
        return Ok(SurfaceOutcome::ok(
            "app-activate",
            format!("activated {app_name}"),
        ));
    }
    Ok(SurfaceOutcome::fail(
        "app-activate",
        String::from_utf8_lossy(&out.stderr).to_string(),
    ))
}

fn app_name_from_path(cmd: &str) -> Option<String> {
    // Extract e.g. "Ghostty" from ".../Applications/Ghostty.app/...".
    let idx = cmd.find(".app/")?;
    let prefix = &cmd[..idx];
    let name = prefix.rsplit('/').next()?;
    Some(name.to_string())
}

// ---------- helpers ----------

async fn spawn(bin: &str, args: &[&str]) -> Result<()> {
    let status = Command::new(bin).args(args).status().await?;
    if !status.success() {
        anyhow::bail!("{bin} exited with {status}");
    }
    Ok(())
}

fn find_cli_on_path(name: &str) -> Option<String> {
    // Check well-known locations + $PATH.
    for root in [
        "/opt/homebrew/bin",
        "/usr/local/bin",
        "/usr/bin",
        "/opt/local/bin",
    ] {
        let p = PathBuf::from(root).join(name);
        if p.is_file() {
            return Some(p.to_string_lossy().to_string());
        }
    }
    let path = std::env::var_os("PATH")?;
    for dir in std::env::split_paths(&path) {
        let p = dir.join(name);
        if p.is_file() {
            return Some(p.to_string_lossy().to_string());
        }
    }
    None
}

/// Prime macOS TCC prompts on daemon start — fire harmless osascripts against
/// the common apps so users see the permission prompt up-front instead of on
/// their first double-click. Best-effort; errors are ignored.
pub async fn prime_automation_permissions() {
    for app in ["Terminal", "iTerm", "iTerm2"] {
        let _ = Command::new("/usr/bin/osascript")
            .args([
                "-e",
                &format!(r#"tell application "{}" to return name"#, app),
            ])
            .output()
            .await;
    }
}
