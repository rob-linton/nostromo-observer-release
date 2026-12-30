//! SQLite pool, WAL pragma, migration, permission hardening.

use anyhow::{Context, Result};
use sqlx::{sqlite::SqliteConnectOptions, SqlitePool};
/// Set the process umask so newly-created files are 0600 / dirs 0700. Must run
/// BEFORE any file creation on daemon boot.
pub fn harden_umask() {
    // SAFETY: umask(2) is a simple C call; no Rust invariants at stake.
    unsafe {
        libc::umask(0o077);
    }
}

/// Open the pool in an explicit directory — use for tests to avoid env-var races.
pub async fn open_pool_in(dir: &std::path::Path) -> Result<SqlitePool> {
    std::fs::create_dir_all(dir).with_context(|| format!("create_dir_all {}", dir.display()))?;
    chmod(dir, 0o700)?;

    let path = dir.join("events.db");
    let opts = SqliteConnectOptions::new()
        .filename(&path)
        .create_if_missing(true)
        .busy_timeout(std::time::Duration::from_secs(5))
        .journal_mode(sqlx::sqlite::SqliteJournalMode::Wal)
        .synchronous(sqlx::sqlite::SqliteSynchronous::Normal)
        .foreign_keys(true);

    let pool = SqlitePool::connect_with(opts).await?;
    sqlx::migrate!("./migrations").run(&pool).await?;

    sqlx::query("PRAGMA wal_checkpoint(TRUNCATE)")
        .execute(&pool)
        .await
        .ok();

    for suffix in ["", "-wal", "-shm"] {
        let p = path.with_file_name(format!("events.db{suffix}"));
        if p.exists() {
            chmod(&p, 0o600)?;
        }
    }

    Ok(pool)
}

fn chmod(path: &std::path::Path, mode: u32) -> Result<()> {
    use std::os::unix::fs::PermissionsExt;
    let perm = std::fs::Permissions::from_mode(mode);
    std::fs::set_permissions(path, perm)
        .with_context(|| format!("chmod 0o{mode:o} {}", path.display()))
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::TempDir;

    #[tokio::test]
    async fn pool_opens_and_migrates() {
        let tmp = TempDir::new().unwrap();
        harden_umask();
        let pool = open_pool_in(tmp.path()).await.unwrap();
        let v: i64 = sqlx::query_scalar("PRAGMA user_version")
            .fetch_one(&pool)
            .await
            .unwrap();
        assert_eq!(v, 1);
    }
}
