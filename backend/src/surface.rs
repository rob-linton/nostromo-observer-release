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

use anyhow::Result;
use serde::Serialize;
use sqlx::SqlitePool;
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
        return Ok(SurfaceOutcome::fail(
            "none",
            "no events recorded for session",
        ));
    };

    // 2. Find the claude PID at this session's cwd, walk parents to identify
    //    the hosting app, and dispatch. Terminal-first by design: this
    //    iteration of the project is focused on terminal workflows because
    //    VS Code's Electron windows don't respond to any reliable
    //    window-raise primitive.
    let matching = find_claude_pids_with_cwd(&cwd).await.unwrap_or_default();
    if let Some(pid) = matching.first().copied() {
        if let Some(parent_cmd) = find_gui_ancestor_command(pid).await {
            tracing::info!(pid, parent = %parent_cmd, "found GUI ancestor");
            if parent_cmd.contains("/Terminal.app/") {
                let tty = tty_of(pid).await;
                return terminal_raise(tty.as_deref()).await;
            }
            if parent_cmd.contains("/iTerm.app/") || parent_cmd.contains("/iTerm2.app/") {
                let tty = tty_of(pid).await;
                return iterm_raise(tty.as_deref()).await;
            }
            // VS Code (or other non-terminal app): raising a specific window
            // isn't reliable — just activate the app and let the user pick.
            if let Some(app) = app_name_from_path(&parent_cmd) {
                return app_activate(&app).await;
            }
        }
    }

    // 3. No live claude PID matched the session's cwd. The session is
    //    probably ended, or its claude process has drifted cwd. Don't
    //    spawn a surprising new Terminal window — just report failure.
    Ok(SurfaceOutcome::fail(
        "none",
        format!("no live claude process at cwd {cwd}"),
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
