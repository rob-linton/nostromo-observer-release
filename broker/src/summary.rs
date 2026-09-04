//! Mission summary validation (MASTER_PLAN H5 / S2.3, schema §9.6.1).
//!
//! `set_harness_summary` accepts the controller's `nostromo.harness-summary/1`
//! document and validates it before storing: the schema id must match, the whole
//! document must be ≤ 64 KB, and no individual string may exceed 2 KB (so a
//! hostile or buggy ship can at most lie about itself, never blow up a console).

use serde_json::Value;

pub const SUMMARY_SCHEMA: &str = "nostromo.harness-summary/1";
pub const MAX_TOTAL_BYTES: usize = 64 * 1024;
pub const MAX_STRING_BYTES: usize = 2 * 1024;

/// Validate a candidate Mission summary. Returns `Ok(())` or a short reason.
pub fn validate_summary(v: &Value) -> Result<(), String> {
    let obj = v
        .as_object()
        .ok_or_else(|| "summary must be a JSON object".to_string())?;
    match obj.get("schema").and_then(Value::as_str) {
        Some(SUMMARY_SCHEMA) => {}
        Some(other) => return Err(format!("wrong schema {other:?}, expected {SUMMARY_SCHEMA:?}")),
        None => return Err("missing schema field".to_string()),
    }
    // Total size on the compact serialization.
    let total = serde_json::to_string(v).map(|s| s.len()).unwrap_or(usize::MAX);
    if total > MAX_TOTAL_BYTES {
        return Err(format!("summary too large: {total} bytes > {MAX_TOTAL_BYTES}"));
    }
    // Per-string cap, applied recursively (keys are not capped; only values).
    if let Some(path) = first_oversized_string(v) {
        return Err(format!(
            "string at {path} exceeds {MAX_STRING_BYTES} bytes"
        ));
    }
    Ok(())
}

/// Depth-first search for the first string value longer than `MAX_STRING_BYTES`;
/// returns a dotted/indexed path for the error message, or `None` if all fit.
fn first_oversized_string(v: &Value) -> Option<String> {
    fn walk(v: &Value, path: &str) -> Option<String> {
        match v {
            Value::String(s) if s.len() > MAX_STRING_BYTES => Some(path.to_string()),
            Value::Array(arr) => arr
                .iter()
                .enumerate()
                .find_map(|(i, e)| walk(e, &format!("{path}[{i}]"))),
            Value::Object(map) => map.iter().find_map(|(k, e)| {
                let child = if path.is_empty() {
                    k.clone()
                } else {
                    format!("{path}.{k}")
                };
                walk(e, &child)
            }),
            _ => None,
        }
    }
    walk(v, "")
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn minimal() -> Value {
        json!({"schema": SUMMARY_SCHEMA, "generated_at": "2026-09-04T00:00:00+10:00",
               "plan": {"loaded": false}})
    }

    #[test]
    fn accepts_a_well_formed_summary() {
        assert!(validate_summary(&minimal()).is_ok());
    }

    #[test]
    fn rejects_non_object_and_bad_schema_and_missing_schema() {
        let mut checked = 0;
        assert!(validate_summary(&json!("nope")).is_err());
        checked += 1;
        assert!(validate_summary(&json!({"schema": "other/1"})).is_err());
        checked += 1;
        assert!(validate_summary(&json!({"plan": {}})).is_err());
        checked += 1;
        assert_eq!(checked, 3, "non-vacuity: all rejection cases exercised");
    }

    #[test]
    fn rejects_oversized_total() {
        let mut v = minimal();
        // A big array of small strings pushes the total over 64 KB while each
        // string stays under the per-string cap.
        let filler: Vec<Value> = (0..2000).map(|_| json!("x".repeat(100))).collect();
        v.as_object_mut().unwrap().insert("filler".into(), json!(filler));
        let err = validate_summary(&v).unwrap_err();
        assert!(err.contains("too large"), "got: {err}");
    }

    #[test]
    fn rejects_oversized_single_string() {
        let mut v = minimal();
        v.as_object_mut()
            .unwrap()
            .insert("goal".into(), json!("z".repeat(MAX_STRING_BYTES + 1)));
        let err = validate_summary(&v).unwrap_err();
        assert!(err.contains("exceeds") && err.contains("goal"), "got: {err}");
    }

    #[test]
    fn per_string_cap_finds_nested_strings() {
        let mut v = minimal();
        v.as_object_mut().unwrap().insert(
            "workers".into(),
            json!([{"topic": "y".repeat(MAX_STRING_BYTES + 1)}]),
        );
        let err = validate_summary(&v).unwrap_err();
        assert!(err.contains("workers[0].topic"), "path in error: {err}");
    }
}
