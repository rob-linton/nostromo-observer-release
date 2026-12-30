//! S5.7 TLS both-halves: the ship-side pinned-cert transport against a REAL TLS fake
//! ship (axum-server serving a generated self-signed cert). A MATCHING pin connects
//! and pairs; a MISMATCHED pin is refused by the TLS handshake BEFORE the `/pair`
//! request — the credential never leaves (pair route never hit).

use std::net::SocketAddr;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Arc;

use axum::{
    extract::State,
    routing::{get, post},
    Json, Router,
};
use serde_json::{json, Value};

use flagbridge::adapter::HarnessAdapter;
use flagbridge::model::{PairingRecord, Secret};
use flagbridge::pin::{CertError, CertSource};
use flagbridge::tls::{ensure_ring_provider, spki_sha256};
use flagbridge::{BridgeAdapter, BridgeConfig};

const IID: &str = "iid-DALLAS-tls";

/// A dummy CertSource — never called on the TLS path (`verify_pin=false`; the pin is
/// enforced by the handshake).
struct NoCert;
#[async_trait::async_trait]
impl CertSource for NoCert {
    async fn peer_spki(&self, _e: &str) -> Result<Vec<u8>, CertError> {
        Ok(vec![])
    }
}

async fn pair(State(hits): State<Arc<AtomicUsize>>, Json(_b): Json<Value>) -> Json<Value> {
    hits.fetch_add(1, Ordering::SeqCst);
    Json(json!({
        "ok": true, "client_id": "cid-1", "scope": "control", "first_bind": true,
        "identity": { "instance_id": IID, "login": "sample-user", "hostname": "test-host" },
        "expires_at": 1893456000000i64
    }))
}
async fn identity() -> Json<Value> {
    Json(
        json!({ "schema": "nostromo.identity/1", "instance_id": IID, "login": "sample-user", "hostname": "test-host" }),
    )
}

/// Serve a TLS fake ship with a freshly generated cert; return `(base_https, pin12, hits)`.
async fn spawn_tls_ship() -> (String, Vec<u8>, Arc<AtomicUsize>) {
    ensure_ring_provider();
    let key_pair = rcgen::KeyPair::generate().unwrap();
    let params = rcgen::CertificateParams::new(vec!["ship".to_string()]).unwrap();
    let cert = params.self_signed(&key_pair).unwrap();
    let cert_pem = cert.pem();
    let key_pem = key_pair.serialize_pem();
    let pin = spki_sha256(&key_pair.public_key_der())[..12].to_vec();

    let hits = Arc::new(AtomicUsize::new(0));
    let router: Router = Router::new()
        .route("/pair", post(pair))
        .route("/api/identity", get(identity))
        .with_state(hits.clone());

    let tls = axum_server::tls_rustls::RustlsConfig::from_pem(
        cert_pem.into_bytes(),
        key_pem.into_bytes(),
    )
    .await
    .unwrap();
    let handle = axum_server::Handle::new();
    let h = handle.clone();
    let addr: SocketAddr = "127.0.0.1:0".parse().unwrap();
    tokio::spawn(async move {
        let _ = axum_server::bind_rustls(addr, tls)
            .handle(h)
            .serve(router.into_make_service())
            .await;
    });
    let bound = handle.listening().await.expect("tls ship listening");
    (format!("https://{bound}"), pin, hits)
}

fn adapter(base_https: &str, pin: Vec<u8>) -> BridgeAdapter {
    let mut cfg = BridgeConfig::new(base_https, "console-A");
    cfg.verify_pin = false; // the TLS handshake enforces the pin
    cfg.pin = pin;
    BridgeAdapter::new(cfg, Arc::new(NoCert))
}

fn record() -> PairingRecord {
    PairingRecord {
        endpoint: "ignored".into(),
        pin: vec![],
        client_id: "console-A".into(),
        credential: Secret::new("control-cred"),
        colour: None,
        nickname: None,
        order: 0,
    }
}

#[tokio::test]
async fn matching_pin_connects_and_pairs_over_tls() {
    let (base, pin, hits) = spawn_tls_ship().await;
    let a = adapter(&base, pin);
    a.connect(&record())
        .await
        .expect("a matching pin connects over TLS");
    assert_eq!(hits.load(Ordering::SeqCst), 1, "the /pair request was made");
    // A read over the pinned TLS transport also works.
    let id = a.identity().await.expect("identity over TLS");
    assert_eq!(id.instance_id, IID);
}

#[tokio::test]
async fn mismatched_pin_is_refused_before_pair() {
    let (base, real_pin, hits) = spawn_tls_ship().await;
    // A wrong pin (flip the first byte) → the TLS handshake must fail.
    let mut wrong = real_pin.clone();
    wrong[0] ^= 0xff;
    let a = adapter(&base, wrong);

    let err = a.connect(&record()).await;
    assert!(err.is_err(), "a mismatched pin must refuse the connection");
    // The credential NEVER left: the /pair route was never hit.
    assert_eq!(
        hits.load(Ordering::SeqCst),
        0,
        "no request reached the ship on a bad pin"
    );
}
