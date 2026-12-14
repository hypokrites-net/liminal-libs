use crate::Record;
use std::fmt::Write;

pub fn shown(s: &str) -> String {
    let mut out = String::new();
    for c in s.replace("\r\n", "\n").chars() {
        match c {
            '\u{202a}'..='\u{202e}' | '\u{2066}'..='\u{2069}' => (),
            '\r' | '\n' => out.push_str("\n  "),
            '\t' => out.push(c),
            c if c.is_control() => {
                let _ = write!(out, "\\x{:02x}", c as u32);
            }
            _ => out.push(c),
        }
    }
    out
}
pub(crate) fn head(r: &Record) -> String {
    #[cfg(not(target_arch = "wasm32"))]
    let pid = std::process::id();
    #[cfg(target_arch = "wasm32")]
    let pid = 0;
    format!(
        "{} [pid {pid} {}] {}",
        r.at(),
        shown(if r.source.is_empty() { "?" } else { &r.source }),
        r.level.name()
    )
}
pub fn line(r: &Record) -> String {
    let mut out = format!("{} {}", head(r), shown(&r.msg));
    if !r.fields.0.is_empty() {
        out.push_str(" {");
        for (i, (k, v)) in r.fields.0.iter().enumerate() {
            if i != 0 {
                out.push(' ')
            }
            let _ = write!(
                out,
                "{}={}",
                shown(k),
                shown(&match v {
                    serde_json::Value::String(s) => s.clone(),
                    _ => v.to_string(),
                })
            );
        }
        out.push('}');
    }
    if let Some(id) = r
        .trace
        .get("id")
        .and_then(|v| v.as_str())
        .filter(|s| !s.is_empty())
    {
        out.push_str(" ~");
        out.extend(shown(id).chars().take(8));
    }
    if !r.exc.is_empty() {
        out.push_str("\n  ");
        out.push_str(&shown(&r.exc))
    }
    out
}
#[test]
fn safe_lines() {
    let mut r = Record {
        msg: "a\r\nb\t\x1b\x7f\u{85}\u{202e}\u{2069}שלום".into(),
        ..Record::default()
    };
    r.fields.insert("rows", 5);
    r.trace.insert("id", "123456789");
    r.exc = "x\ry".into();
    assert!(line(&r).ends_with("INFO a\n  b\t\\x1b\\x7f\\x85שלום {rows=5} ~12345678\n  x\n  y"));
}
