//! Console scopes — the capability a paired console holds on a ship.
//!
//! `view` streams panes read-only; `control` may type into crew panes inside the
//! ship's control window and, with the second-arm confirm, into the XO; `xo`
//! is the level minted for XO work (Docking Code XO hint). The authoritative
//! scope is always the ship's pairing record — a Docking Code's scope *hint* is
//! advisory only (MASTER_PLAN §9.5). The wire values are lower-case and stable.

use serde::{Deserialize, Serialize};

/// A console's capability on a ship, in increasing order (`View < Control < Xo`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Scope {
    /// Read-only: streams panes, may not type.
    View,
    /// May type into crew panes (in-window); the XO needs the second-arm confirm.
    Control,
    /// Minted for XO work; may type into crew and the XO (XO still confirm-gated).
    Xo,
}

impl Scope {
    /// The stable wire string (`view` / `control` / `xo`).
    pub fn as_wire(&self) -> &'static str {
        match self {
            Scope::View => "view",
            Scope::Control => "control",
            Scope::Xo => "xo",
        }
    }

    /// Parse the wire string; unknown → `None` (the caller fails closed).
    pub fn from_wire(s: &str) -> Option<Scope> {
        match s {
            "view" => Some(Scope::View),
            "control" => Some(Scope::Control),
            "xo" => Some(Scope::Xo),
            _ => None,
        }
    }

    /// May this scope type at all (into some pane)? `view` may not.
    pub fn can_type(&self) -> bool {
        !matches!(self, Scope::View)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn wire_roundtrip_all_variants() {
        let mut n = 0;
        for s in [Scope::View, Scope::Control, Scope::Xo] {
            assert_eq!(Scope::from_wire(s.as_wire()), Some(s));
            // serde uses the same lower-case wire form.
            assert_eq!(
                serde_json::to_string(&s).unwrap(),
                format!("\"{}\"", s.as_wire())
            );
            n += 1;
        }
        assert_eq!(n, 3, "non-vacuity: scanned all scope variants");
    }

    #[test]
    fn unknown_wire_is_none() {
        assert_eq!(Scope::from_wire("admin"), None);
        assert_eq!(Scope::from_wire("Control"), None); // case-sensitive on purpose
        assert_eq!(Scope::from_wire(""), None);
    }

    #[test]
    fn ordering_and_can_type() {
        assert!(Scope::View < Scope::Control && Scope::Control < Scope::Xo);
        assert!(!Scope::View.can_type());
        assert!(Scope::Control.can_type());
        assert!(Scope::Xo.can_type());
    }
}
