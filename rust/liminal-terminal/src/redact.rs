//! Source masks. Use one register per process, before rendering any output.
use crate::{Record, records::token};
use serde_json::Value;

pub const PLACEHOLDER: &str = "<the key kept for it>";
pub const HIDE_MIN: usize = 4;
pub const REGISTER_MOST: usize = 1024;
pub const REGISTER_BYTES: usize = 65536;

#[derive(Default)]
pub struct Register {
    values: Vec<String>,
    bytes: usize,
    overflow: bool,
    warned: bool,
}
impl Register {
    /// Explicit values follow children.HIDE_MIN.
    pub fn register(&mut self, value: &str) -> bool {
        let v = value.trim();
        if v.chars().take(HIDE_MIN).count() < HIDE_MIN || self.values.iter().any(|s| s == v) {
            return false;
        }
        if self.values.len() >= REGISTER_MOST || v.len() > REGISTER_BYTES - self.bytes {
            self.overflow = true;
            return false;
        }
        self.bytes += v.len();
        let i = self.values.partition_point(|s| s.len() >= v.len());
        self.values.insert(i, v.into());
        true
    }
    /// Automatically collected values use logbook's stricter minimum to avoid masking ordinary words.
    pub fn register_known(&mut self, v: &str) -> bool {
        let v = v.trim();
        v.chars().take(8).count() == 8
            && !matches!(
                v.to_ascii_lowercase().as_str(),
                "none"
                    | "null"
                    | "true"
                    | "false"
                    | "demo"
                    | "test"
                    | "unset"
                    | "empty"
                    | "disabled"
                    | "changeme"
            )
            && self.register(v)
    }
    pub fn take_warning(&mut self) -> Option<&'static str> {
        if !self.overflow || self.warned {
            return None;
        }
        self.warned = true;
        Some("redaction register full, additional values could not be registered")
    }
    pub fn text(&self, s: &str) -> String {
        let mut out = String::new();
        let mut i = 0;
        while i < s.len() {
            let tail = &s[i..];
            let mut matched = 0;
            for v in &self.values {
                if !tail.starts_with(v.chars().next().unwrap()) {
                    continue;
                }
                let len = v.chars().take(16).count();
                if let Some(after) = tail.strip_prefix(v)
                    && (len >= 16
                        || (!s[..i].ends_with(ascii_word) && !after.starts_with(ascii_word)))
                {
                    matched = v.len();
                    break;
                }
                if len >= 12 {
                    let mut bytes = 0;
                    let mut count = 0;
                    for (a, b) in tail.chars().zip(v.chars()) {
                        if a != b {
                            break;
                        }
                        bytes += a.len_utf8();
                        count += 1;
                    }
                    if count >= 8 && !tail[bytes..].starts_with(token) {
                        matched = matched.max(bytes)
                    }
                }
            }
            if matched > 0 {
                out.push_str(PLACEHOLDER);
                i += matched
            } else {
                let c = tail.chars().next().unwrap();
                out.push(c);
                i += c.len_utf8()
            }
        }
        shapes(&out)
    }
    pub fn record(&self, r: &mut Record) {
        for s in [
            &mut r.msg,
            &mut r.exc,
            &mut r.src,
            &mut r.target,
            &mut r.user,
            &mut r.app,
            &mut r.source,
        ] {
            *s = self.text(s);
        }
        for (k, v) in &mut r.fields.0 {
            self.mask(k, v)
        }
        r.cap();
    }
    fn mask(&self, k: &str, v: &mut Value) {
        if field_hidden(k) {
            *v = PLACEHOLDER.into();
            return;
        }
        match v {
            Value::String(s) => *s = self.text(s),
            Value::Array(a) => a.iter_mut().for_each(|x| self.mask("", x)),
            Value::Object(m) => m.iter_mut().for_each(|(name, x)| self.mask(name, x)),
            _ => (),
        }
    }
}
pub(crate) fn hide_fields(value: &mut Value) {
    match value {
        Value::Object(m) => {
            for (k, v) in m {
                if field_hidden(k) {
                    *v = PLACEHOLDER.into()
                } else {
                    hide_fields(v)
                }
            }
        }
        Value::Array(a) => a.iter_mut().for_each(hide_fields),
        _ => (),
    }
}
fn ascii_word(c: char) -> bool {
    c.is_ascii_alphanumeric()
}
fn header(n: &str) -> bool {
    matches!(
        n,
        "authorization"
            | "proxy-authorization"
            | "cookie"
            | "set-cookie"
            | "x-api-key"
            | "apca-api-key-id"
            | "apca-api-secret-key"
    )
}
pub fn field_hidden(name: &str) -> bool {
    let n = name.to_ascii_lowercase().replace('-', "_");
    matches!(
        n.as_str(),
        "password"
            | "passwd"
            | "pwd"
            | "secret"
            | "token"
            | "key"
            | "apikey"
            | "auth"
            | "authorization"
            | "proxy_authorization"
            | "cookie"
            | "set_cookie"
            | "credential"
            | "credentials"
    ) || [
        "_key",
        "_key_id",
        "_token",
        "_secret",
        "_password",
        "_passwd",
    ]
    .iter()
    .any(|s| n.ends_with(s))
        || ["Key", "Token", "Secret", "Password", "KeyId"]
            .iter()
            .any(|s| {
                name.strip_suffix(s).is_some_and(|p| {
                    p.len() >= 2
                        && p.starts_with(|c: char| c.is_ascii_lowercase())
                        && p.chars().all(ascii_word)
                        && p.ends_with(|c: char| c.is_ascii_lowercase() || c.is_ascii_digit())
                })
            })
}
fn sensitive(n: &str) -> bool {
    header(n)
        || [
            "key", "secret", "token", "password", "passwd", "key-id", "key_id",
        ]
        .iter()
        .any(|s| n.ends_with(s))
}
const WEBHOOKS: [&str; 7] = [
    "hooks.slack.com/services/",
    "hooks.slack.com/workflows/",
    "hooks.slack.com/triggers/",
    "discord.com/api/webhooks/",
    "discordapp.com/api/webhooks/",
    "api.telegram.org/bot",
    "api.telegram.org/file/bot",
];

fn quoted(s: &str, q: char) -> usize {
    let mut escaped = false;
    for (i, c) in s.char_indices() {
        if escaped {
            escaped = false
        } else if c == '\\' {
            escaped = true
        } else if c == q {
            return i;
        }
    }
    s.len()
}

// Return a byte range to mask. ASCII folding preserves every original byte offset.
fn shape(s: &str, i: usize) -> Option<(usize, usize)> {
    let tail = &s[i..];
    if let Some(body) = tail.strip_prefix("-----begin ") {
        let end = body
            .find("-----end ")
            .and_then(|j| {
                let rest = &body[j + 9..];
                rest.find("-----").map(|k| s.len() - rest.len() + k + 5)
            })
            .unwrap_or(s.len());
        return Some((i, end));
    }
    for prefix in WEBHOOKS {
        if let Some(body) = tail.strip_prefix(prefix) {
            let n = body
                .find(|c: char| {
                    c.is_whitespace()
                        || "'\"?#<>".contains(c)
                        || (prefix.ends_with("bot") && c == '/')
                })
                .unwrap_or(body.len());
            return Some((i + prefix.len(), i + prefix.len() + n));
        }
    }
    if let Some(body) = tail.strip_prefix("://") {
        let auth = body.split(|c: char| c.is_whitespace() || c == '/').next()?;
        let at = auth.rfind('@')?;
        return Some((i + 3 + auth[..at].find(':')? + 1, i + 3 + at));
    }
    let word = |c: char| c.is_alphanumeric() || c == '_' || c == '-';
    if !tail.starts_with(word) || s[..i].ends_with(word) {
        return None;
    }
    let len = tail.find(|c| !word(c)).unwrap_or(tail.len());
    let n = &tail[..len];
    let rest = &tail[len..];
    if matches!(n, "bearer" | "basic") && rest.starts_with(char::is_whitespace) {
        let body = rest.trim_start();
        let start = s.len() - body.len();
        return Some((
            start,
            start + body.find(|c| !token(c)).unwrap_or(body.len()),
        ));
    }
    let quoted_name =
        s[..i].ends_with(['\'', '"']) && rest.starts_with(s[..i].chars().next_back()?);
    let rest = if quoted_name { &rest[1..] } else { rest }.trim_start();
    let colon = rest.starts_with(':');
    if !colon && !rest.starts_with('=') {
        return None;
    }
    let body = rest[1..].trim_start();
    let start = s.len() - body.len();
    if body.starts_with(PLACEHOLDER) {
        return None;
    }
    let form = field_hidden(n)
        || matches!(
            n,
            "signature" | "sig" | "x-amz-signature" | "x-amz-credential"
        )
        || n.ends_with("_pass");
    let line_start = s[..i].rsplit('\n').next()?.trim().is_empty();
    let count = if colon
        && line_start
        && (sensitive(n)
            || ["-token-", "-key-", "-password-", "-secret-"]
                .iter()
                .any(|part| n.contains(part)))
    {
        body.find(['\n', '\r']).unwrap_or(body.len())
    } else if (form || sensitive(n)) && body.starts_with(['\'', '"']) {
        return Some((
            start + 1,
            start + 1 + quoted(&body[1..], body.chars().next()?),
        ));
    } else if header(n) {
        body.find(['\'', '"', '\r', '\n', ';', ','])
            .unwrap_or(body.len())
    } else if form && (!colon || quoted_name) {
        body.find(|c: char| c.is_whitespace() || "&#;,)\"'}]".contains(c))
            .unwrap_or(body.len())
    } else {
        return None;
    };
    Some((start, start + count))
}
fn shapes(s: &str) -> String {
    let lower = s.to_ascii_lowercase();
    let mut out = String::new();
    let mut copied = 0;
    for (i, _) in s.char_indices() {
        if i >= copied
            && let Some((a, b)) = shape(&lower, i)
            && b > a
        {
            out.push_str(&s[copied..a]);
            out.push_str(PLACEHOLDER);
            copied = b;
        }
    }
    out.push_str(&s[copied..]);
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn shared_corpus() {
        let corpus: Value = serde_json::from_str(include_str!(
            "../../../src/liminal_libs/logbook/corpus/redaction.json"
        ))
        .unwrap();
        assert_eq!(corpus["placeholder"], PLACEHOLDER);
        for case in corpus["cases"].as_array().unwrap() {
            let mut reg = Register::default();
            for v in case["known"].as_array().unwrap() {
                reg.register_known(v.as_str().unwrap());
            }
            assert_eq!(
                reg.text(case["text"].as_str().unwrap()),
                case["want"],
                "{}",
                case["name"]
            );
        }
        for field in corpus["fields"].as_array().unwrap() {
            assert_eq!(
                field_hidden(field["name"].as_str().unwrap()),
                field["hidden"],
                "{}",
                field["name"]
            );
        }
    }
    #[test]
    fn multiline_and_embedded_header_names() {
        let reg = Register::default();
        assert_eq!(
            reg.text("X-Token-Value: data"),
            format!("X-Token-Value: {PLACEHOLDER}")
        );
        assert_eq!(
            reg.text("{\"password\":\n \"value\"}"),
            format!("{{\"password\":\n \"{PLACEHOLDER}\"}}")
        );
    }
    #[test]
    fn register_limits() {
        let mut r = Register::default();
        assert!(!r.register("abc"));
        assert!(r.register("abcd"));
        assert_eq!(r.text("abcd"), PLACEHOLDER);
        assert!(!r.register("abcd"));
        for i in 1..1024 {
            assert!(r.register(&format!("item{i}")))
        }
        assert!(!r.register("extra"));
        assert!(r.take_warning().is_some());
        assert!(!r.register("more"));
        assert!(r.take_warning().is_none());
        let mut r = Register::default();
        assert!(r.register(&"é".repeat(32768)));
        assert!(!r.register("more"));
        assert!(r.take_warning().is_some());
    }
}
