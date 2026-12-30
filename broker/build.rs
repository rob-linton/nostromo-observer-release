//! Use an optional build identifier without invoking Git or inspecting the host.
fn main() {
    println!("cargo:rerun-if-env-changed=BROKER_GIT_SHA");
    let sha = std::env::var("BROKER_GIT_SHA")
        .ok()
        .filter(|s| (7..=40).contains(&s.len()) && s.bytes().all(|b| b.is_ascii_hexdigit()))
        .unwrap_or_else(|| "unknown".into());
    println!("cargo:rustc-env=BROKER_GIT_SHA={sha}");
}
