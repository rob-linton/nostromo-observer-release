//! `nostromo-wire` — the **nk1 Docking Code** codec (seam crate, owned by w2).
//!
//! A Docking Code is the durable console credential a NOSTROMO harness shows in
//! its XO window's DOCKING panel. It is a [Bech32] (BIP-173) string with the
//! human-readable prefix `nk` and separator `1` (`nk1…`) whose 5-bit data section
//! decodes to the fixed byte layout in `MASTER_PLAN §9.5`:
//!
//! | Offset | Size | Field | Rule |
//! |---|---|---|---|
//! | 0 | 1 | `ver:3 \| flags:5` | `ver=1`; bit0 `V6`, bit1 **reserved — must be 0**, bit2 `CTRL` hint, bit3 `XO` hint, bit4 reserved |
//! | 1 | 4/16 | `addr` | WireGuard IPv4/IPv6 of the ship's console endpoint |
//! | 5/17 | 2 | `port` | the bridge port `892N`; a broker-family port `891N` is refused |
//! | 7/19 | 12 | `pin` | first 12 bytes of SHA-256 over the SPKI DER of the ship's console TLS identity |
//! | 19/31 | 16 | `cred` | the console's durable credential (CSPRNG); the ship stores `sha256(cred)` |
//!
//! IPv4 codes are 65 characters, IPv6 codes 85. Bech32 gives a guaranteed
//! detection bound for any error affecting ≤4 characters and, for a single
//! correctable typo, [`DecodeError::position`] reports where it is — but the
//! decoder never auto-corrects a secret.
//!
//! # Public API (FROZEN — consumed by the broker mint (w1) and the console decode (w4))
//! ```
//! use nostromo_wire::{DockingCode, encode, decode};
//! use std::net::{IpAddr, Ipv4Addr};
//!
//! let code = DockingCode {
//!     addr: IpAddr::V4(Ipv4Addr::new(10, 0, 0, 12)),
//!     port: 8921,
//!     ctrl_hint: true,
//!     xo_hint: false,
//!     pin: [0x6a,0xaf,0x78,0xe9,0x80,0x5f,0xcc,0x6e,0xe7,0xba,0xed,0xdd],
//!     cred: [0xc6,0xc3,0xc2,0xb4,0x67,0x58,0xd0,0x1d,0xaf,0xd5,0x53,0xaf,0xf9,0x74,0x20,0x2c],
//! };
//! let key = encode(&code);
//! assert_eq!(key, "nk1ys9qqqqvytvk4tmcaxq9lnrwu7awmhwxc0ptge6c6qw6l42n4luhggpv3sfkq2");
//! assert_eq!(decode(&key).unwrap(), code);
//! ```
//!
//! [Bech32]: https://github.com/bitcoin/bips/blob/master/bip-0173.mediawiki

#![forbid(unsafe_code)]

use std::fmt;
use std::net::{IpAddr, Ipv4Addr, Ipv6Addr};

/// Bech32 human-readable prefix for a Docking Code.
pub const HRP: &str = "nk";
/// The only Docking Code version this codec encodes or accepts.
pub const VERSION: u8 = 1;

/// BIP-173 alphabet (chosen from visual-similarity data; excludes `1 b i o`).
const CHARSET: &[u8; 32] = b"qpzry9x8gf2tvdw0s3jn54khce6mua7l";
/// BIP-173 checksum generator polynomial.
const GEN: [u32; 5] = [0x3b6a57b2, 0x26508e6d, 0x1ea119fa, 0x3d4233dd, 0x2a1462b3];

// Flag bit positions inside byte0's low five bits.
const FLAG_V6: u8 = 1 << 0;
const FLAG_RESERVED1: u8 = 1 << 1; // a plaintext-transport flag was considered and removed
const FLAG_CTRL: u8 = 1 << 2;
const FLAG_XO: u8 = 1 << 3;
const FLAG_RESERVED4: u8 = 1 << 4;
/// Reserved bits that MUST be zero in a v1 code; a set reserved bit is refused.
const RESERVED_MASK: u8 = FLAG_RESERVED1 | FLAG_RESERVED4;

/// Payload byte length for an IPv4 code: 1 + 4 + 2 + 12 + 16.
const PAYLOAD_LEN_V4: usize = 35;
/// Payload byte length for an IPv6 code: 1 + 16 + 2 + 12 + 16.
const PAYLOAD_LEN_V6: usize = 47;

// The broker binds loopback-only on the `891N` family; a Docking Code addresses
// the bridge (`892N`), so a `891N` port in a code is a construction/typo error.
const BROKER_PORT_LO: u16 = 8910;
const BROKER_PORT_HI: u16 = 8919;

/// A decoded (or to-be-encoded) Docking Code — the fields of `MASTER_PLAN §9.5`.
///
/// The IP version is carried by [`DockingCode::addr`]; [`encode`] sets byte0's
/// `V6` bit from it and [`decode`] reconstructs the matching [`IpAddr`] variant.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct DockingCode {
    /// WireGuard address of the ship's console (bridge) endpoint.
    pub addr: IpAddr,
    /// Bridge port (`892N`). A broker-family port (`891N`) is refused on decode.
    pub port: u16,
    /// bit2 `CTRL` scope hint — labels the pairing before connecting; the
    /// authoritative scope is always the ship's record, never this hint.
    pub ctrl_hint: bool,
    /// bit3 `XO` scope hint (advisory, as [`DockingCode::ctrl_hint`]).
    pub xo_hint: bool,
    /// First 12 bytes of SHA-256 over the console TLS identity's SPKI DER.
    pub pin: [u8; 12],
    /// The console's durable credential (CSPRNG); the ship stores `sha256(cred)`.
    pub cred: [u8; 16],
}

impl DockingCode {
    /// Serialise to the fixed §9.5 byte payload (before Bech32 5-bit packing).
    fn payload_bytes(&self) -> Vec<u8> {
        let mut flags = 0u8;
        if self.addr.is_ipv6() {
            flags |= FLAG_V6;
        }
        if self.ctrl_hint {
            flags |= FLAG_CTRL;
        }
        if self.xo_hint {
            flags |= FLAG_XO;
        }
        let byte0 = (VERSION << 5) | flags;
        let mut p = Vec::with_capacity(PAYLOAD_LEN_V6);
        p.push(byte0);
        match self.addr {
            IpAddr::V4(a) => p.extend_from_slice(&a.octets()),
            IpAddr::V6(a) => p.extend_from_slice(&a.octets()),
        }
        p.extend_from_slice(&self.port.to_be_bytes());
        p.extend_from_slice(&self.pin);
        p.extend_from_slice(&self.cred);
        p
    }
}

/// What went wrong while decoding, and where (when the error is locatable).
///
/// [`DecodeError::position`] is a 0-based index into the *normalised* string
/// (hyphens and spaces removed, lower-cased, `nk1` prefix included). It is set
/// for a stray character and for a single correctable typo; it is `None` for
/// whole-string faults (mixed case, wrong prefix) and for uncorrectable
/// multi-character corruption.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DecodeError {
    /// The class of fault.
    pub kind: DecodeErrorKind,
    /// 0-based index into the normalised string, when the fault is locatable.
    pub position: Option<usize>,
}

/// The class of a [`DecodeError`].
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum DecodeErrorKind {
    /// The input was empty after stripping hyphens and spaces.
    Empty,
    /// The input mixed upper- and lower-case letters (BIP-173 forbids this).
    MixedCase,
    /// No `1` separator was found.
    MissingSeparator,
    /// The human-readable prefix was not `nk`.
    WrongHrp,
    /// Too few data characters to hold a checksum and a payload.
    TooShort,
    /// A character outside the Bech32 alphabet.
    InvalidChar,
    /// The BCH checksum did not verify (up to four corrupt characters detected).
    ChecksumFailed,
    /// The 5→8 bit unpacking left non-zero padding bits (malformed).
    BadPadding,
    /// The payload length was neither 35 (IPv4) nor 47 (IPv6), or disagreed
    /// with the `V6` flag.
    BadLength,
    /// The version nibble was not 1.
    UnsupportedVersion {
        /// The version that was seen.
        version: u8,
    },
    /// A reserved flag bit (bit1 or bit4) was set; both must be zero.
    ReservedBit {
        /// The reserved bit index that was set.
        bit: u8,
    },
    /// The port was in the broker family `891N` (the broker is loopback-only).
    BrokerPort {
        /// The refused port.
        port: u16,
    },
}

impl DecodeError {
    fn new(kind: DecodeErrorKind) -> Self {
        DecodeError {
            kind,
            position: None,
        }
    }
    fn at(kind: DecodeErrorKind, position: usize) -> Self {
        DecodeError {
            kind,
            position: Some(position),
        }
    }
}

impl fmt::Display for DecodeError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        use DecodeErrorKind::*;
        match &self.kind {
            Empty => write!(f, "empty Docking Code"),
            MixedCase => write!(f, "Docking Code mixes upper and lower case"),
            MissingSeparator => write!(f, "Docking Code has no '1' separator"),
            WrongHrp => write!(f, "Docking Code prefix is not '{HRP}'"),
            TooShort => write!(f, "Docking Code is too short"),
            InvalidChar => write!(f, "invalid character in Docking Code"),
            ChecksumFailed => write!(f, "Docking Code checksum failed"),
            BadPadding => write!(f, "Docking Code has non-zero padding bits"),
            BadLength => write!(f, "Docking Code payload has the wrong length"),
            UnsupportedVersion { version } => {
                write!(
                    f,
                    "unsupported Docking Code version {version} (expected {VERSION})"
                )
            }
            ReservedBit { bit } => write!(f, "reserved flag bit {bit} is set"),
            BrokerPort { port } => {
                write!(f, "port {port} is in the broker family (891N); the code must address the bridge (892N)")
            }
        }?;
        if let Some(p) = self.position {
            write!(f, " (at position {p})")?;
        }
        Ok(())
    }
}

impl std::error::Error for DecodeError {}

/// Encode a [`DockingCode`] as its `nk1…` Bech32 string (lower-case, no hyphens).
///
/// Infallible: any well-formed [`DockingCode`] encodes. Use [`group`] to add the
/// display hyphens. This is the exact inverse of [`decode`] for every value the
/// decoder accepts.
pub fn encode(code: &DockingCode) -> String {
    encode_payload(&code.payload_bytes())
}

/// Encode a raw §9.5 payload. Shared by [`encode`] and the crate's own tests so
/// they exercise the identical checksum path.
fn encode_payload(payload: &[u8]) -> String {
    let mut data = convert_bits(payload, 8, 5, true).expect("8->5 with padding never fails");
    let checksum = create_checksum(HRP.as_bytes(), &data);
    data.extend_from_slice(&checksum);
    let mut s = String::with_capacity(HRP.len() + 1 + data.len());
    s.push_str(HRP);
    s.push('1');
    for d in data {
        s.push(CHARSET[d as usize] as char);
    }
    s
}

/// Insert the display hyphens: `nk1` then a hyphen every six characters.
///
/// Hyphens are cosmetic and stripped again on [`decode`]. Matches the plan's
/// worked example `nk1-ys9qqq-…-q2`.
pub fn group(key: &str) -> String {
    let key = key.trim();
    if key.len() <= 3 {
        return key.to_string();
    }
    let (head, tail) = key.split_at(3); // "nk1"
    let mut out = String::with_capacity(key.len() + key.len() / 6 + 1);
    out.push_str(head);
    for (i, ch) in tail.chars().enumerate() {
        if i % 6 == 0 {
            out.push('-');
        }
        out.push(ch);
    }
    out
}

/// Decode a Docking Code (with or without display hyphens/spaces) into its
/// fields, or report why it is invalid.
pub fn decode(input: &str) -> Result<DockingCode, DecodeError> {
    // 1. Strip cosmetic hyphens/spaces; reject mixed case; lower-case.
    let mut has_lower = false;
    let mut has_upper = false;
    let mut norm = String::with_capacity(input.len());
    for ch in input.chars() {
        if ch == '-' || ch == ' ' {
            continue;
        }
        if ch.is_ascii_lowercase() {
            has_lower = true;
        } else if ch.is_ascii_uppercase() {
            has_upper = true;
        }
        norm.push(ch.to_ascii_lowercase());
    }
    if norm.is_empty() {
        return Err(DecodeError::new(DecodeErrorKind::Empty));
    }
    if has_lower && has_upper {
        return Err(DecodeError::new(DecodeErrorKind::MixedCase));
    }
    let norm_bytes = norm.as_bytes();

    // 2. Split on the LAST '1' (the separator; '1' is not in the alphabet).
    let sep = match norm.rfind('1') {
        Some(i) => i,
        None => return Err(DecodeError::new(DecodeErrorKind::MissingSeparator)),
    };
    let hrp = &norm_bytes[..sep];
    let data_str = &norm_bytes[sep + 1..];
    if hrp != HRP.as_bytes() {
        return Err(DecodeError::new(DecodeErrorKind::WrongHrp));
    }
    // Data must hold at least the 6-symbol checksum plus a non-empty payload.
    if data_str.len() < 6 + 1 {
        return Err(DecodeError::new(DecodeErrorKind::TooShort));
    }

    // 3. Map each data character to its 5-bit value.
    let mut data = Vec::with_capacity(data_str.len());
    for (i, &b) in data_str.iter().enumerate() {
        match CHARSET.iter().position(|&c| c == b) {
            Some(v) => data.push(v as u8),
            // Position in the normalised string = the separator + 1 + offset.
            None => return Err(DecodeError::at(DecodeErrorKind::InvalidChar, sep + 1 + i)),
        }
    }

    // 4. Verify the checksum; on failure, try to locate a single correctable typo.
    if !verify_checksum(hrp, &data) {
        let pos = locate_single_error(hrp, &data).map(|sym| sep + 1 + sym);
        return Err(DecodeError {
            kind: DecodeErrorKind::ChecksumFailed,
            position: pos,
        });
    }

    // 5. Unpack the 5-bit data (minus the checksum) back to bytes.
    let payload = match convert_bits(&data[..data.len() - 6], 5, 8, false) {
        Some(p) => p,
        None => return Err(DecodeError::new(DecodeErrorKind::BadPadding)),
    };

    // 6. Validate the §9.5 layout.
    if payload.len() != PAYLOAD_LEN_V4 && payload.len() != PAYLOAD_LEN_V6 {
        return Err(DecodeError::new(DecodeErrorKind::BadLength));
    }
    let byte0 = payload[0];
    let version = byte0 >> 5;
    if version != VERSION {
        return Err(DecodeError::new(DecodeErrorKind::UnsupportedVersion {
            version,
        }));
    }
    let flags = byte0 & 0x1f;
    if flags & FLAG_RESERVED1 != 0 {
        return Err(DecodeError::new(DecodeErrorKind::ReservedBit { bit: 1 }));
    }
    if flags & FLAG_RESERVED4 != 0 {
        return Err(DecodeError::new(DecodeErrorKind::ReservedBit { bit: 4 }));
    }
    debug_assert_eq!(RESERVED_MASK, FLAG_RESERVED1 | FLAG_RESERVED4);

    let v6 = flags & FLAG_V6 != 0;
    let expected_len = if v6 { PAYLOAD_LEN_V6 } else { PAYLOAD_LEN_V4 };
    if payload.len() != expected_len {
        // The V6 flag and the payload length disagree.
        return Err(DecodeError::new(DecodeErrorKind::BadLength));
    }

    let (addr, mut off): (IpAddr, usize) = if v6 {
        let mut o = [0u8; 16];
        o.copy_from_slice(&payload[1..17]);
        (IpAddr::V6(Ipv6Addr::from(o)), 17)
    } else {
        let mut o = [0u8; 4];
        o.copy_from_slice(&payload[1..5]);
        (IpAddr::V4(Ipv4Addr::from(o)), 5)
    };

    let port = u16::from_be_bytes([payload[off], payload[off + 1]]);
    off += 2;
    if (BROKER_PORT_LO..=BROKER_PORT_HI).contains(&port) {
        return Err(DecodeError::new(DecodeErrorKind::BrokerPort { port }));
    }

    let mut pin = [0u8; 12];
    pin.copy_from_slice(&payload[off..off + 12]);
    off += 12;
    let mut cred = [0u8; 16];
    cred.copy_from_slice(&payload[off..off + 16]);

    Ok(DockingCode {
        addr,
        port,
        ctrl_hint: flags & FLAG_CTRL != 0,
        xo_hint: flags & FLAG_XO != 0,
        pin,
        cred,
    })
}

// ---- Bech32 primitives (BIP-173 reference algorithm) ---------------------

fn polymod(values: &[u8]) -> u32 {
    let mut chk: u32 = 1;
    for &v in values {
        let b = chk >> 25;
        chk = ((chk & 0x01ff_ffff) << 5) ^ (v as u32);
        for (i, g) in GEN.iter().enumerate() {
            if (b >> i) & 1 == 1 {
                chk ^= g;
            }
        }
    }
    chk
}

fn hrp_expand(hrp: &[u8]) -> Vec<u8> {
    let mut v = Vec::with_capacity(hrp.len() * 2 + 1);
    for &c in hrp {
        v.push(c >> 5);
    }
    v.push(0);
    for &c in hrp {
        v.push(c & 31);
    }
    v
}

fn create_checksum(hrp: &[u8], data: &[u8]) -> [u8; 6] {
    let mut values = hrp_expand(hrp);
    values.extend_from_slice(data);
    values.extend_from_slice(&[0u8; 6]);
    let pm = polymod(&values) ^ 1;
    let mut cs = [0u8; 6];
    for (i, slot) in cs.iter_mut().enumerate() {
        *slot = ((pm >> (5 * (5 - i))) & 31) as u8;
    }
    cs
}

fn verify_checksum(hrp: &[u8], data: &[u8]) -> bool {
    let mut values = hrp_expand(hrp);
    values.extend_from_slice(data);
    polymod(&values) == 1
}

/// Locate a single correctable typo: the one data-symbol index whose single
/// substitution restores a valid checksum, when that position is unique.
///
/// For a genuine single corrupt character the position is unique and returned as
/// `Some(i)` — Bech32's minimum distance (≥5 over these lengths, enough to detect
/// four errors) guarantees no other single substitution also validates. Two- and
/// three-character corruption is provably not single-correctable, so this returns
/// `None` (which the adjacent-transposition test relies on). Beyond that, location
/// is best-effort: BIP-173 guarantees *detection* of up to four errors, not
/// location, so a four-character corruption may coincidentally sit one
/// substitution from a different codeword and yield `Some(_)`. That only ever
/// affects the reported hint — never whether the (already-rejected) code is
/// accepted. Returns the index into `data` (0-based).
fn locate_single_error(hrp: &[u8], data: &[u8]) -> Option<usize> {
    let mut found: Option<usize> = None;
    let mut trial = data.to_vec();
    for i in 0..data.len() {
        let orig = data[i];
        let mut hit = false;
        for sym in 0u8..32 {
            if sym == orig {
                continue;
            }
            trial[i] = sym;
            if verify_checksum(hrp, &trial) {
                hit = true;
                break;
            }
        }
        trial[i] = orig; // restore before moving on
        if hit {
            if found.is_some() {
                return None; // more than one position corrects it → ambiguous
            }
            found = Some(i);
        }
    }
    found
}

/// BIP-173 base conversion. `pad` controls the encode direction (8→5 pads);
/// on the decode direction (5→8, `pad=false`) it returns `None` if the leftover
/// bits are too many or non-zero (a malformed code).
fn convert_bits(data: &[u8], from: u32, to: u32, pad: bool) -> Option<Vec<u8>> {
    let mut acc: u32 = 0;
    let mut bits: u32 = 0;
    let maxv: u32 = (1 << to) - 1;
    let mut out = Vec::with_capacity(data.len() * from as usize / to as usize + 1);
    for &value in data {
        let v = value as u32;
        if (v >> from) != 0 {
            return None; // a symbol wider than `from` bits
        }
        acc = (acc << from) | v;
        bits += from;
        while bits >= to {
            bits -= to;
            out.push(((acc >> bits) & maxv) as u8);
        }
    }
    if pad {
        if bits > 0 {
            out.push(((acc << (to - bits)) & maxv) as u8);
        }
    } else if bits >= from || ((acc << (to - bits)) & maxv) != 0 {
        return None;
    }
    Some(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    // The frozen worked example from PLANS/…/research/nk1-key-example.py.
    const EX_KEY: &str = "nk1ys9qqqqvytvk4tmcaxq9lnrwu7awmhwxc0ptge6c6qw6l42n4luhggpv3sfkq2";
    const EX_GROUPED: &str =
        "nk1-ys9qqq-qvytvk-4tmcax-q9lnrw-u7awmh-wxc0pt-ge6c6q-w6l42n-4luhgg-pv3sfk-q2";
    const EX_PAYLOAD_HEX: &str =
        "240a00000c22d96aaf78e9805fcc6ee7baedddc6c3c2b46758d01dafd553aff974202c";
    const EX_PIN: [u8; 12] = [
        0x6a, 0xaf, 0x78, 0xe9, 0x80, 0x5f, 0xcc, 0x6e, 0xe7, 0xba, 0xed, 0xdd,
    ];
    const EX_CRED: [u8; 16] = [
        0xc6, 0xc3, 0xc2, 0xb4, 0x67, 0x58, 0xd0, 0x1d, 0xaf, 0xd5, 0x53, 0xaf, 0xf9, 0x74, 0x20,
        0x2c,
    ];

    fn example() -> DockingCode {
        DockingCode {
            addr: IpAddr::V4(Ipv4Addr::new(10, 0, 0, 12)),
            port: 8921,
            ctrl_hint: true,
            xo_hint: false,
            pin: EX_PIN,
            cred: EX_CRED,
        }
    }

    fn hex_to_bytes(h: &str) -> Vec<u8> {
        assert_eq!(h.len() % 2, 0);
        (0..h.len())
            .step_by(2)
            .map(|i| u8::from_str_radix(&h[i..i + 2], 16).unwrap())
            .collect()
    }

    #[test]
    fn worked_example_payload_bytes() {
        // The struct serialises to the exact §9.5 bytes from the reference script.
        let payload = example().payload_bytes();
        assert_eq!(payload.len(), 35, "IPv4 payload must be 35 bytes");
        assert_eq!(
            payload,
            hex_to_bytes(EX_PAYLOAD_HEX),
            "byte layout must match §9.5"
        );
        // byte0 = ver=1, v6=0, reserved1=0, ctrl=1, xo=0, reserved4=0 => 0x24.
        assert_eq!(payload[0], 0x24);
    }

    #[test]
    fn worked_example_encode() {
        let key = encode(&example());
        assert_eq!(
            key, EX_KEY,
            "encode must match the reference worked example"
        );
        assert_eq!(key.len(), 65, "IPv4 code is 65 characters");
        assert_eq!(
            group(&key),
            EX_GROUPED,
            "grouping must match the displayed example"
        );
    }

    #[test]
    fn worked_example_decode_roundtrip() {
        // Decode the DISPLAYED (grouped) form — hyphens must be ignored.
        let code = decode(EX_GROUPED).expect("grouped example must decode");
        assert_eq!(code, example(), "decoded fields must match §9.5");
        assert_eq!(code.addr, IpAddr::V4(Ipv4Addr::new(10, 0, 0, 12)));
        assert_eq!(code.port, 8921);
        assert!(code.ctrl_hint && !code.xo_hint);
        // Round-trip: re-encode equals the ungrouped key.
        assert_eq!(encode(&code), EX_KEY);
    }

    #[test]
    fn upper_case_qr_form_decodes() {
        // The QR alphanumeric form is the whole string upper-cased.
        let code = decode(&EX_KEY.to_uppercase()).expect("upper-case QR form must decode");
        assert_eq!(code, example());
    }

    #[test]
    fn ipv6_length_and_roundtrip() {
        let mut checked = 0;
        for &(ctrl, xo) in &[(false, false), (true, false), (false, true), (true, true)] {
            let code = DockingCode {
                addr: IpAddr::V6(Ipv6Addr::new(0xfd00, 0, 0, 0, 0, 0, 0, 0x12)),
                port: 8922,
                ctrl_hint: ctrl,
                xo_hint: xo,
                pin: EX_PIN,
                cred: EX_CRED,
            };
            let key = encode(&code);
            assert_eq!(key.len(), 85, "IPv6 code is 85 characters");
            assert_eq!(decode(&key).unwrap(), code, "IPv6 round-trip must be exact");
            checked += 1;
        }
        assert_eq!(
            checked, 4,
            "non-vacuity: scanned all four hint combinations"
        );
    }

    #[test]
    fn all_scope_hint_combinations_roundtrip() {
        let mut checked = 0;
        for &(ctrl, xo) in &[(false, false), (true, false), (false, true), (true, true)] {
            let mut code = example();
            code.ctrl_hint = ctrl;
            code.xo_hint = xo;
            let back = decode(&encode(&code)).unwrap();
            assert_eq!(back.ctrl_hint, ctrl);
            assert_eq!(back.xo_hint, xo);
            checked += 1;
        }
        assert_eq!(
            checked, 4,
            "non-vacuity: scanned all four hint combinations"
        );
    }

    #[test]
    fn single_substitution_detected_and_located() {
        // Mirrors the reference: flip the character at index 10.
        let good = EX_KEY.to_string();
        let mut bad: Vec<char> = good.chars().collect();
        bad[10] = if bad[10] == 'q' { 'p' } else { 'q' };
        let bad: String = bad.into_iter().collect();
        assert_ne!(
            bad, good,
            "non-vacuity: the substitution actually changed the string"
        );

        let err = decode(&bad).expect_err("a single substitution must be detected");
        assert_eq!(err.kind, DecodeErrorKind::ChecksumFailed);
        assert_eq!(
            err.position,
            Some(10),
            "the correctable position must be located"
        );
    }

    #[test]
    fn adjacent_transposition_detected() {
        // Mirrors the reference: swap the characters at indices 20 and 21.
        let good = EX_KEY.to_string();
        let mut bad: Vec<char> = good.chars().collect();
        bad.swap(20, 21);
        let bad: String = bad.into_iter().collect();
        assert_ne!(
            bad, good,
            "non-vacuity: the transposition actually changed the string"
        );

        let err = decode(&bad).expect_err("an adjacent transposition must be detected");
        assert_eq!(err.kind, DecodeErrorKind::ChecksumFailed);
        // Two errors are uncorrectable by a single substitution → no located position.
        assert_eq!(err.position, None);
    }

    #[test]
    fn every_single_substitution_is_detected() {
        // Exhaustive: every single-character substitution of the worked example
        // must be caught (BIP-173's ≤4-error detection bound, non-vacuously scanned).
        let key: Vec<u8> = EX_KEY.bytes().collect();
        let data_start = HRP.len() + 1; // skip "nk1"
        let mut scanned = 0;
        for i in data_start..key.len() {
            for &c in CHARSET.iter() {
                if c == key[i] {
                    continue;
                }
                let mut bad = key.clone();
                bad[i] = c;
                let s = String::from_utf8(bad).unwrap();
                assert!(
                    decode(&s).is_err(),
                    "substitution at {i} -> {} was not detected",
                    c as char
                );
                scanned += 1;
            }
        }
        assert!(scanned > 0, "non-vacuity: scanned {scanned} substitutions");
    }

    #[test]
    fn reserved_bit1_refused() {
        // Craft a payload identical to the example but with reserved bit1 set.
        let mut payload = hex_to_bytes(EX_PAYLOAD_HEX);
        payload[0] |= FLAG_RESERVED1;
        let key = encode_payload(&payload);
        let err = decode(&key).expect_err("reserved bit1 must be refused");
        assert_eq!(err.kind, DecodeErrorKind::ReservedBit { bit: 1 });
    }

    #[test]
    fn reserved_bit4_refused() {
        let mut payload = hex_to_bytes(EX_PAYLOAD_HEX);
        payload[0] |= FLAG_RESERVED4;
        let key = encode_payload(&payload);
        let err = decode(&key).expect_err("reserved bit4 must be refused");
        assert_eq!(err.kind, DecodeErrorKind::ReservedBit { bit: 4 });
    }

    #[test]
    fn broker_family_port_refused() {
        // Every 891N port must be refused; every adjacent bridge port accepted.
        let mut refused = 0;
        for port in BROKER_PORT_LO..=BROKER_PORT_HI {
            let mut code = example();
            code.port = port;
            let err = decode(&encode(&code)).expect_err("broker-family port must be refused");
            assert_eq!(err.kind, DecodeErrorKind::BrokerPort { port });
            refused += 1;
        }
        assert_eq!(refused, 10, "non-vacuity: all ten 891N ports refused");
        // Sanity: the neighbouring bridge family is accepted.
        for port in [8909u16, 8920, 8921, 8922] {
            let mut code = example();
            code.port = port;
            assert_eq!(decode(&encode(&code)).unwrap().port, port);
        }
    }

    #[test]
    fn unsupported_version_refused() {
        let mut payload = hex_to_bytes(EX_PAYLOAD_HEX);
        payload[0] = (2 << 5) | (payload[0] & 0x1f); // version 2
        let err = decode(&encode_payload(&payload)).expect_err("version 2 must be refused");
        assert_eq!(err.kind, DecodeErrorKind::UnsupportedVersion { version: 2 });
    }

    #[test]
    fn wrong_hrp_refused() {
        // Re-encode the example payload under a different prefix.
        let data = convert_bits(&hex_to_bytes(EX_PAYLOAD_HEX), 8, 5, true).unwrap();
        let mut full = data.clone();
        full.extend_from_slice(&create_checksum(b"xy", &data));
        let mut s = String::from("xy1");
        for d in full {
            s.push(CHARSET[d as usize] as char);
        }
        let err = decode(&s).expect_err("a non-nk prefix must be refused");
        assert_eq!(err.kind, DecodeErrorKind::WrongHrp);
    }

    #[test]
    fn invalid_character_located() {
        // 'b' is not in the Bech32 alphabet; place it in the data section.
        let mut bad: Vec<char> = EX_KEY.chars().collect();
        bad[8] = 'b';
        let bad: String = bad.into_iter().collect();
        let err = decode(&bad).expect_err("a non-alphabet character must be refused");
        assert_eq!(err.kind, DecodeErrorKind::InvalidChar);
        assert_eq!(err.position, Some(8));
    }

    #[test]
    fn mixed_case_refused() {
        // Upper the first data char only → mixed case.
        let mut chars: Vec<char> = EX_KEY.chars().collect();
        chars[3] = chars[3].to_ascii_uppercase();
        let s: String = chars.into_iter().collect();
        let err = decode(&s).expect_err("mixed case must be refused");
        assert_eq!(err.kind, DecodeErrorKind::MixedCase);
    }

    #[test]
    fn missing_separator_and_empty_refused() {
        assert_eq!(decode("").unwrap_err().kind, DecodeErrorKind::Empty);
        assert_eq!(decode("---   ").unwrap_err().kind, DecodeErrorKind::Empty);
        // No '1' anywhere.
        assert_eq!(
            decode("nkqqqq").unwrap_err().kind,
            DecodeErrorKind::MissingSeparator
        );
    }

    #[test]
    fn spaces_and_hyphens_ignored() {
        let spaced = format!("  {}  ", EX_GROUPED.replace('-', " - "));
        assert_eq!(decode(&spaced).unwrap(), example());
    }

    #[test]
    fn bad_length_payload_refused() {
        // A valid-checksum code whose payload is 34 bytes (one short of IPv4).
        // 34 bytes packs to 55 symbols whose 3 leftover bits are zero, so the
        // 5→8 unpack succeeds and the length check is what rejects it — assert
        // the exact kind so the BadPadding path can't hide behind an alternative.
        let short = vec![0x20u8; PAYLOAD_LEN_V4 - 1]; // version=1, flags=0
        let key = encode_payload(&short);
        let err = decode(&key).expect_err("a short payload must be refused");
        assert_eq!(err.kind, DecodeErrorKind::BadLength);
    }

    #[test]
    fn non_zero_padding_refused() {
        // An IPv6 code packs 47 bytes into 76 symbols with 4 padding bits that
        // MUST be zero. Flip one padding bit non-zero and recompute the checksum:
        // the checksum then verifies, but the 5→8 unpack must reject the padding
        // (this is the property that makes only the canonical form decodable, so
        // encode is the exact inverse of decode).
        let code = DockingCode {
            addr: IpAddr::V6(Ipv6Addr::new(0xfd00, 0, 0, 0, 0, 0, 0, 0x12)),
            port: 8922,
            ctrl_hint: false,
            xo_hint: false,
            pin: EX_PIN,
            cred: EX_CRED,
        };
        let mut data = convert_bits(&code.payload_bytes(), 8, 5, true).unwrap();
        assert_eq!(data.len(), 76, "IPv6 packs to 76 data symbols");
        let last = data.len() - 1;
        let before = data[last];
        data[last] |= 1; // set the lowest padding bit
        assert_ne!(
            data[last], before,
            "non-vacuity: a padding bit was actually flipped"
        );
        let mut full = data.clone();
        full.extend_from_slice(&create_checksum(HRP.as_bytes(), &data));
        let mut s = String::from("nk1");
        for d in full {
            s.push(CHARSET[d as usize] as char);
        }
        let err = decode(&s).expect_err("non-zero padding must be refused");
        assert_eq!(err.kind, DecodeErrorKind::BadPadding);
    }

    #[test]
    fn too_short_refused() {
        // Fewer than 7 data characters cannot hold a 6-symbol checksum + payload.
        let err = decode("nk1qqqqqq").expect_err("a too-short code must be refused");
        assert_eq!(err.kind, DecodeErrorKind::TooShort);
    }

    #[test]
    fn v6_flag_length_mismatch_refused() {
        // Example is IPv4 (35 bytes) but with the V6 flag forced on.
        let mut payload = hex_to_bytes(EX_PAYLOAD_HEX);
        payload[0] |= FLAG_V6;
        let err = decode(&encode_payload(&payload)).expect_err("v6 flag with v4 length must fail");
        assert_eq!(err.kind, DecodeErrorKind::BadLength);
    }
}
