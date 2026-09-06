//! Flag XO tool confinement (defense-in-depth): the flagxo headless session spawns
//! with `normal permission checks` (so it never hangs on a prompt), under which
//! a `settings.json` deny-list is INERT — the CLI emits no permission control-requests
//! and would run denied tools anyway. The fix code-enforces the deny-list by passing
//! `--disallowedTools` on the flagxo spawn.
//!
//! These tests prove the REAL flagxo spawn argv (built by the driver's deny-list
//! constant through `nostromo_headless::build_claude_args` — the exact argv
//! `HeadlessSession::spawn_with_disallowed` uses) carries the deny-list AND still
//! composes with bypass-permissions, that a normal WORKER spawn does NOT restrict
//! tools, and that the driver's list stays in sync with the shipped settings.json
//! deny-list (anti-drift).
//!
//! OS confinement (operator S8.5) remains the primary boundary; this makes the
//! shipped `flagxo-home/.claude/settings.json` deny-list actually enforced.

use flagbridge::flagxo::driver::FLAGXO_DISALLOWED;
use nostromo_headless::build_claude_args;

#[test]
fn flagxo_spawn_argv_enforces_the_deny_list() {
    // The exact argv the flagxo session spawns with (driver -> spawn_with_disallowed).
    let args = build_claude_args(false, FLAGXO_DISALLOWED);

    let i = args
        .iter()
        .position(|a| a == "--disallowedTools")
        .expect("the flagxo spawn argv includes --disallowedTools");
    assert_eq!(
        args[i + 1],
        "Bash,WebFetch,WebSearch",
        "the three denied tools follow the flag, comma-joined"
    );
    // Composes with (does not replace) bypass-permissions — so the flagxo never hangs
    // on a prompt AND the deny-list is enforced.
    assert!(
        !args.iter().any(|a| a.contains("skip-permissions")),
        "tool restrictions retain CLI approval checks"
    );
}

#[test]
fn worker_spawn_argv_keeps_full_tools() {
    // A normal worker passes an empty deny-list — NO --disallowedTools; workers keep
    // full tool access (the fix is flagxo-specific, never global).
    let args = build_claude_args(false, &[]);
    assert!(
        !args.iter().any(|a| a == "--disallowedTools"),
        "a normal worker spawn does NOT restrict tools"
    );
    assert!(
        !args.iter().any(|a| a.contains("skip-permissions")),
        "workers retain CLI approval checks"
    );
}

/// Both-halves anti-drift: the code-enforced list MUST equal the shipped settings.json
/// `permissions.deny` array — otherwise the "make settings.json actually enforced" fix
/// silently drifts from the file it is meant to enforce.
#[test]
fn disallowed_list_matches_shipped_settings_deny() {
    let settings = std::fs::read_to_string(concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/flagxo-home/.claude/settings.json"
    ))
    .expect("the shipped flagxo settings.json exists");
    let v: serde_json::Value = serde_json::from_str(&settings).expect("settings.json parses");
    let deny: Vec<String> = v["permissions"]["deny"]
        .as_array()
        .expect("permissions.deny is an array")
        .iter()
        .map(|s| s.as_str().unwrap().to_string())
        .collect();
    assert!(
        !deny.is_empty(),
        "the shipped deny-list is non-empty (non-vacuous)"
    );

    let enforced: Vec<String> = FLAGXO_DISALLOWED.iter().map(|s| s.to_string()).collect();
    assert_eq!(
        enforced, deny,
        "FLAGXO_DISALLOWED (code-enforced via --disallowedTools) must match settings.json deny"
    );
}
