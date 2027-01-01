//! Exercise the two-process handover and check the output a reader will see.
use std::process::Command;

#[test]
fn replay_matches_recorded_results() {
    let output = Command::new(env!("CARGO_BIN_EXE_decision-replay"))
        .output()
        .expect("start decision-replay");
    assert!(
        output.status.success(),
        "replay failed: {}",
        String::from_utf8_lossy(&output.stderr)
    );
    assert_eq!(
        String::from_utf8(output.stdout).unwrap(),
        include_str!("../results.txt").replace("\r\n", "\n")
    );
}
