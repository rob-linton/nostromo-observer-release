//! Typed request bodies and the byte whitelist.
//!
//! The bridge forwards the browser's JSON verbatim today, so a client can set
//! `allow_controller:true` for a worker and bypass `paused`, and after H7 could
//! forge `origin` (§9.8 T18). The fix: deserialise into these typed structs,
//! which carry **neither** `allow_controller` **nor** `origin`; serde drops
//! every unknown field, so any client-supplied capability field is discarded and
//! the server sets those itself from the peer record. On top of that a `control`
//! console may only send **printable text** or a **named key** — never a raw
//! escape sequence — so it cannot inject arbitrary terminal control (H9).

use serde::Deserialize;

/// The only fields a console input send may carry. Unknown fields (including a
/// client-supplied `allow_controller` or `origin`) are dropped by serde.
#[derive(Debug, Clone, PartialEq, Eq, Deserialize)]
pub struct InputBody {
    /// The line to type. Must pass [`validate_text`].
    pub text: String,
    /// Legacy per-write CR (kept for compatibility; prefer `submit`).
    #[serde(default)]
    pub press_enter: bool,
    /// Ask the broker to send the separated Enter itself (H7 `schedule_enter_flush`),
    /// so a text-then-Enter pair can never be split by a dropped hop.
    #[serde(default)]
    pub submit: bool,
}

/// The only fields a console control send may carry (unknown fields dropped).
#[derive(Debug, Clone, PartialEq, Eq, Deserialize)]
pub struct ControlBody {
    /// The named key — a closed set, so no raw escape can be smuggled here.
    pub key: NamedKey,
}

/// The whitelisted key sequences a console may send. This is the byte whitelist
/// for the control path: the enum is closed, so `control` scope can only produce
/// these exact sequences, never an arbitrary escape.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "kebab-case")]
pub enum NamedKey {
    Enter,
    // The flag-bridge (adapter.rs ControlKey::wire) and the broker /control both use "esc"; the
    // kebab-case default would only accept "escape", so a console Esc was silently rejected by the
    // bridge's deserialize (unknown variant) end-to-end — the "Esc cancels" path never reached the
    // pty. Accept "esc" (primary) + "escape" (back-compat). Surfaced by the PR-B wire-token pin test.
    #[serde(rename = "esc", alias = "escape")]
    Escape,
    // The flag-bridge emits the UPPERCASE "C-c"/"C-d" (adapter.rs ControlKey::wire, matching the
    // broker /control token), so accept those too — the kebab-case "c-c"/"ctrl-c" alone silently
    // rejected the console's Ctrl-C/Ctrl-D at the bridge deserialize (same class as the esc bug).
    #[serde(rename = "c-c", alias = "ctrl-c", alias = "C-c")]
    CtrlC,
    #[serde(rename = "c-d", alias = "ctrl-d", alias = "C-d")]
    CtrlD,
    Tab,
    Backspace,
    Up,
    Down,
    Left,
    Right,
    // Fuller terminal fidelity for the console home (PR-B). Still a CLOSED, audited set — each maps
    // to ONE fixed byte sequence; a console can still never emit an arbitrary escape.
    Home,
    End,
    #[serde(rename = "c-a", alias = "ctrl-a")]
    CtrlA,
    #[serde(rename = "c-e", alias = "ctrl-e")]
    CtrlE,
    #[serde(rename = "c-k", alias = "ctrl-k")]
    CtrlK,
    #[serde(rename = "c-u", alias = "ctrl-u")]
    CtrlU,
    /// Shift+Enter — a newline that does NOT submit (LF), matching the term's own Shift+Enter.
    Newline,
    /// Option/Alt+Enter — a newline that does NOT submit (ESC+CR), matching the term's Option+Enter.
    #[serde(rename = "alt-enter")]
    AltEnter,
}

impl NamedKey {
    /// The exact bytes the bridge emits to the pty for this key. These are the
    /// ONLY escape sequences a console can cause — a fixed, audited set.
    pub fn to_bytes(&self) -> &'static [u8] {
        match self {
            NamedKey::Enter => b"\r",
            NamedKey::Escape => b"\x1b",
            NamedKey::CtrlC => b"\x03",
            NamedKey::CtrlD => b"\x04",
            NamedKey::Tab => b"\t",
            NamedKey::Backspace => b"\x7f",
            NamedKey::Up => b"\x1b[A",
            NamedKey::Down => b"\x1b[B",
            NamedKey::Right => b"\x1b[C",
            NamedKey::Left => b"\x1b[D",
            NamedKey::Home => b"\x1b[H",
            NamedKey::End => b"\x1b[F",
            NamedKey::CtrlA => b"\x01",
            NamedKey::CtrlE => b"\x05",
            NamedKey::CtrlK => b"\x0b",
            NamedKey::CtrlU => b"\x15",
            NamedKey::Newline => b"\n",
            NamedKey::AltEnter => b"\x1b\r",
        }
    }
}

/// Why a text send was refused by the byte whitelist.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum TextReject {
    /// A control character (C0/C1/DEL, incl. ESC, TAB, CR, LF) at this byte index.
    /// Enter/Tab/etc. go through the named-key path, never inside `text`.
    ControlChar { index: usize, code: u32 },
    /// An invisible / directional / separator format character (bidi override,
    /// isolate, zero-width, BOM, or line/paragraph separator) at this byte index.
    /// These are not category-Cc so [`char::is_control`] misses them, but they
    /// have no place in an audited command line.
    DisallowedInvisible { index: usize, code: u32 },
    /// The line exceeds [`MAX_TEXT_BYTES`].
    TooLong { len: usize },
}

/// A generous single-line cap; a console send is one line, not a paste bomb.
pub const MAX_TEXT_BYTES: usize = 8 * 1024;

/// Format / directional / separator characters that are invisible or reorder the
/// displayed line, so an audited command could read differently than it ran.
/// `char::is_control()` only covers category Cc (C0/C1/DEL), so these Cf/Zl/Zp
/// code points are checked explicitly. None of them belong in a typed command.
fn is_disallowed_invisible(ch: char) -> bool {
    matches!(
        ch as u32,
        0x00AD                  // soft hyphen
            | 0x061C            // Arabic letter mark
            | 0x200B..=0x200F   // ZWSP, ZWNJ, ZWJ, LRM, RLM
            | 0x2028            // line separator (Zl)
            | 0x2029            // paragraph separator (Zp)
            | 0x202A..=0x202E   // LRE RLE PDF LRO RLO (bidi overrides)
            | 0x2060            // word joiner
            | 0x2066..=0x2069   // LRI RLI FSI PDI (bidi isolates)
            | 0xFEFF            // ZWNBSP / BOM
    )
}

/// The byte whitelist for a console text send: printable UTF-8 only. Every
/// control character (so `control` scope cannot inject an escape sequence) and
/// every invisible/directional format character is refused; Enter/Tab/arrows
/// must use [`NamedKey`] instead.
pub fn validate_text(text: &str) -> Result<(), TextReject> {
    if text.len() > MAX_TEXT_BYTES {
        return Err(TextReject::TooLong { len: text.len() });
    }
    for (i, ch) in text.char_indices() {
        if ch.is_control() {
            return Err(TextReject::ControlChar {
                index: i,
                code: ch as u32,
            });
        }
        if is_disallowed_invisible(ch) {
            return Err(TextReject::DisallowedInvisible {
                index: i,
                code: ch as u32,
            });
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn input_body_drops_allow_controller_and_origin_and_unknowns() {
        // A hostile body that tries to forge capability + provenance fields.
        let raw = r#"{
            "text": "git status",
            "press_enter": true,
            "submit": true,
            "allow_controller": true,
            "origin": {"kind":"human","client_id":"forged","label":"root","ip":"1.2.3.4"},
            "role": "controller",
            "evil": 99
        }"#;
        let body: InputBody = serde_json::from_str(raw).unwrap();
        assert_eq!(body.text, "git status");
        assert!(body.press_enter && body.submit);
        // The typed struct simply has no field for these — they are gone.
        let reser = serde_json::to_value(serde_json::json!({
            "text": body.text, "press_enter": body.press_enter, "submit": body.submit
        }))
        .unwrap();
        assert!(reser.get("allow_controller").is_none());
        assert!(reser.get("origin").is_none());
        assert!(reser.get("role").is_none());
    }

    #[test]
    fn input_body_defaults() {
        let body: InputBody = serde_json::from_str(r#"{"text":"hi"}"#).unwrap();
        assert!(!body.press_enter && !body.submit, "flags default false");
    }

    #[test]
    fn control_body_accepts_named_keys_and_aliases() {
        let mut n = 0;
        for (json, key) in [
            (r#"{"key":"enter"}"#, NamedKey::Enter),
            (r#"{"key":"escape"}"#, NamedKey::Escape),
            (r#"{"key":"c-c"}"#, NamedKey::CtrlC),
            (r#"{"key":"ctrl-c"}"#, NamedKey::CtrlC),
            (r#"{"key":"c-d"}"#, NamedKey::CtrlD),
            (r#"{"key":"tab"}"#, NamedKey::Tab),
            (r#"{"key":"up"}"#, NamedKey::Up),
            (r#"{"key":"down"}"#, NamedKey::Down),
            (r#"{"key":"left"}"#, NamedKey::Left),
            (r#"{"key":"right"}"#, NamedKey::Right),
            (r#"{"key":"backspace"}"#, NamedKey::Backspace),
        ] {
            let b: ControlBody = serde_json::from_str(json).unwrap();
            assert_eq!(b.key, key, "for {json}");
            n += 1;
        }
        assert_eq!(n, 11, "non-vacuity: scanned every named-key spelling");
    }

    #[test]
    fn control_body_rejects_unknown_key() {
        assert!(serde_json::from_str::<ControlBody>(r#"{"key":"f13"}"#).is_err());
        assert!(serde_json::from_str::<ControlBody>(r#"{"key":"[2J"}"#).is_err());
    }

    #[test]
    fn named_key_bytes_are_the_only_escapes() {
        // Every escape-producing key maps to a fixed, known sequence.
        assert_eq!(NamedKey::Up.to_bytes(), b"\x1b[A");
        assert_eq!(NamedKey::Down.to_bytes(), b"\x1b[B");
        assert_eq!(NamedKey::Right.to_bytes(), b"\x1b[C");
        assert_eq!(NamedKey::Left.to_bytes(), b"\x1b[D");
        assert_eq!(NamedKey::CtrlC.to_bytes(), b"\x03");
        assert_eq!(NamedKey::Enter.to_bytes(), b"\r");
        // PR-B fuller-fidelity keys: line nav, readline editing, newline-without-submit.
        assert_eq!(NamedKey::Home.to_bytes(), b"\x1b[H");
        assert_eq!(NamedKey::End.to_bytes(), b"\x1b[F");
        assert_eq!(NamedKey::CtrlA.to_bytes(), b"\x01");
        assert_eq!(NamedKey::CtrlE.to_bytes(), b"\x05");
        assert_eq!(NamedKey::CtrlK.to_bytes(), b"\x0b");
        assert_eq!(NamedKey::CtrlU.to_bytes(), b"\x15");
        assert_eq!(NamedKey::Newline.to_bytes(), b"\n"); // Shift+Enter — newline, no submit
        assert_eq!(NamedKey::AltEnter.to_bytes(), b"\x1b\r"); // Option+Enter — newline, no submit
    }

    #[test]
    fn named_key_wire_tokens_deserialize() {
        // The exact wire tokens the flag-bridge emits (adapter.rs ControlKey::wire) must deserialize
        // — this pins the two independent enums (flagbridge ControlKey ↔ bridge NamedKey) together.
        let de = |s: &str| serde_json::from_str::<NamedKey>(&format!("\"{s}\"")).unwrap();
        assert_eq!(de("home"), NamedKey::Home);
        assert_eq!(de("end"), NamedKey::End);
        assert_eq!(de("c-a"), NamedKey::CtrlA);
        assert_eq!(de("c-e"), NamedKey::CtrlE);
        assert_eq!(de("c-k"), NamedKey::CtrlK);
        assert_eq!(de("c-u"), NamedKey::CtrlU);
        assert_eq!(de("newline"), NamedKey::Newline);
        assert_eq!(de("alt-enter"), NamedKey::AltEnter);
        // the pre-existing set still round-trips (kebab-case + the c-* renames)
        // The flag-bridge's wire() emits these EXACT tokens (adapter.rs) — each was silently rejected
        // by this deserialize pre-PR-B, so the console's Ctrl-C/Ctrl-D/Esc never reached the pty.
        assert_eq!(de("enter"), NamedKey::Enter);
        assert_eq!(de("esc"), NamedKey::Escape);
        assert_eq!(de("C-c"), NamedKey::CtrlC);
        assert_eq!(de("C-d"), NamedKey::CtrlD);
        assert_eq!(de("backspace"), NamedKey::Backspace);
        // and the pre-existing kebab/alias forms still round-trip (any other caller)
        assert_eq!(de("escape"), NamedKey::Escape);
        assert_eq!(de("c-c"), NamedKey::CtrlC);
        assert_eq!(de("ctrl-d"), NamedKey::CtrlD);
    }

    #[test]
    fn validate_text_accepts_printable_unicode() {
        assert!(validate_text("hello world 123 — é 🚀 café").is_ok());
        assert!(validate_text("").is_ok());
    }

    #[test]
    fn validate_text_rejects_every_control_char() {
        let mut rejected = 0;
        // ESC injection, a screen-clear, CR, LF, TAB, NUL, DEL.
        for bad in [
            "\x1b[2J",
            "abc\x1bdef",
            "line\r",
            "line\n",
            "a\tb",
            "\0",
            "x\x7f",
        ] {
            match validate_text(bad) {
                Err(TextReject::ControlChar { .. }) => rejected += 1,
                other => panic!("expected ControlChar reject for {bad:?}, got {other:?}"),
            }
        }
        assert_eq!(rejected, 7, "non-vacuity: every control-char case rejected");
        // The escape index is reported.
        assert_eq!(
            validate_text("ab\x1bcd"),
            Err(TextReject::ControlChar {
                index: 2,
                code: 0x1b
            })
        );
    }

    #[test]
    fn validate_text_rejects_invisible_and_directional() {
        let mut rejected = 0;
        // bidi overrides / isolates, zero-width, BOM, line & paragraph separators.
        for bad in [
            "cmd\u{202E}dnammoc", // RLO — spoofs the audited command
            "a\u{200B}b",         // zero-width space
            "a\u{200D}b",         // zero-width joiner
            "a\u{2066}b\u{2069}", // LRI/PDI isolate
            "a\u{2028}b",         // line separator
            "a\u{2029}b",         // paragraph separator
            "\u{FEFF}cmd",        // BOM
            "a\u{00AD}b",         // soft hyphen
            "a\u{2060}b",         // word joiner
            "\u{061C}cmd",        // Arabic letter mark
        ] {
            match validate_text(bad) {
                Err(TextReject::DisallowedInvisible { .. }) => rejected += 1,
                other => panic!("expected DisallowedInvisible for {bad:?}, got {other:?}"),
            }
        }
        assert_eq!(
            rejected, 10,
            "non-vacuity: every invisible/directional case rejected"
        );
        // A plain visible dash and normal punctuation are still fine.
        assert!(validate_text("git commit -m \"fix: thing\"").is_ok());
    }

    #[test]
    fn validate_text_length_cap() {
        let ok = "a".repeat(MAX_TEXT_BYTES);
        assert!(validate_text(&ok).is_ok());
        let too = "a".repeat(MAX_TEXT_BYTES + 1);
        assert_eq!(
            validate_text(&too),
            Err(TextReject::TooLong {
                len: MAX_TEXT_BYTES + 1
            })
        );
    }
}
