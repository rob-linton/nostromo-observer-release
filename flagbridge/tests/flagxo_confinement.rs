//! Check driver arguments without launching a session or reading operator settings.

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
    assert!(!args.iter().any(|a| a == "--dangerously-skip-permissions"));
}

#[test]
fn worker_spawn_argv_uses_normal_permission_checks() {
    let args = build_claude_args(false, &[]);
    assert!(!args.iter().any(|a| a == "--disallowedTools"));
    assert!(!args.iter().any(|a| a == "--dangerously-skip-permissions"));
}
