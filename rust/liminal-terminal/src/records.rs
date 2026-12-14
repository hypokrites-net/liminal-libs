use crate::stamp;
use serde::{Deserialize, Deserializer, Serialize, Serializer, de};
use serde_json::Value;
use std::fmt;

pub const RECORD_BYTES: usize = 32768;

#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize, Default)]
#[serde(rename_all = "lowercase")]
pub enum Level {
    Trace,
    Debug,
    #[default]
    Info,
    Warn,
    Error,
    Fatal,
}

impl Level {
    pub fn parse(s: &str) -> Option<Self> {
        Some(match s.trim().to_ascii_lowercase().as_str() {
            "trace" => Self::Trace,
            "debug" => Self::Debug,
            "info" => Self::Info,
            "warn" | "warning" => Self::Warn,
            "error" => Self::Error,
            "fatal" | "critical" => Self::Fatal,
            _ => return None,
        })
    }
    pub fn name(self) -> &'static str {
        ["TRACE", "DEBUG", "INFO", "WARN", "ERROR", "FATAL"][self as usize]
    }
}

#[derive(Clone, Debug)]
pub struct Identity {
    pub source: String,
    pub kind: String,
    pub app: String,
    pub fields: Fields,
}
impl Identity {
    pub fn new(source: &str) -> Self {
        Self {
            source: cut(source, 64),
            kind: "app".into(),
            app: String::new(),
            fields: Fields::default(),
        }
    }
    pub fn xiu() -> Self {
        Self {
            kind: "xiu".into(),
            ..Self::new("xiu")
        }
    }
}

pub(crate) fn token(c: char) -> bool {
    c.is_ascii_alphanumeric() || "_+/=.~-".contains(c)
}

fn cut(s: &str, max: usize) -> String {
    if s.len() <= max {
        return s.into();
    }
    let mut n = max - 6;
    while !s.is_char_boundary(n) {
        n -= 1
    }
    let mut kept = &s[..n];
    if s[n..].starts_with(token) {
        let head = kept.trim_end_matches(token);
        if !head.is_empty() && n - head.len() <= 256 {
            kept = head;
        }
    }
    format!("{kept} [cut]")
}

// serde_json's default Map sorts keys. Keep insertion order for Python lines.
#[derive(Clone, Debug, Default)]
pub struct Fields(pub Vec<(String, Value)>);
impl Serialize for Fields {
    fn serialize<S: Serializer>(&self, s: S) -> Result<S::Ok, S::Error> {
        s.collect_map(self.0.iter().map(|(k, v)| (k, v)))
    }
}
impl<'de> Deserialize<'de> for Fields {
    fn deserialize<D: Deserializer<'de>>(d: D) -> Result<Self, D::Error> {
        struct Ordered;
        impl<'de> de::Visitor<'de> for Ordered {
            type Value = Fields;
            fn expecting(&self, f: &mut fmt::Formatter) -> fmt::Result {
                f.write_str("an object")
            }
            fn visit_map<M: de::MapAccess<'de>>(self, mut m: M) -> Result<Fields, M::Error> {
                let mut fields = Fields::default();
                while let Some(pair) = m.next_entry()? {
                    fields.0.push(pair)
                }
                Ok(fields)
            }
        }
        d.deserialize_map(Ordered)
    }
}
impl Fields {
    fn empty(&self) -> bool {
        self.0.is_empty()
    }
    pub fn get(&self, key: &str) -> Option<&Value> {
        self.0.iter().find(|(k, _)| k == key).map(|(_, v)| v)
    }
    pub fn insert(&mut self, key: &str, value: impl Into<Value>) {
        if let Some((_, v)) = self.0.iter_mut().find(|(k, _)| k == key) {
            *v = value.into()
        } else {
            self.0.push((key.into(), value.into()))
        }
    }
}

fn safe(v: &Value, list: bool) -> Value {
    match v {
        Value::String(s) => cut(s, 2048).into(),
        Value::Array(a) if list => {
            Value::Array(a.iter().take(16).map(|x| safe(x, false)).collect())
        }
        Value::Array(_) | Value::Object(_) => {
            // Mask names before flattening structured values, even when the cut
            // would remove the closing quote or split the value.
            let mut nested = v.clone();
            crate::redact::hide_fields(&mut nested);
            cut(&nested.to_string(), 512).into()
        }
        _ => v.clone(),
    }
}

#[derive(Default, Debug, Clone, Deserialize)]
#[serde(default)]
pub struct Record {
    pub t: i64,
    pub tz: String,
    pub mono: u64,
    pub source: String,
    pub level: Level,
    pub msg: String,
    pub target: String,
    pub seq: Option<u64>,
    pub app: String,
    pub fields: Fields,
    pub trace: Fields,
    pub user: String,
    pub src: String,
    pub exc: String,
}

// The same ordered view measures the byte cap and writes the final line.
struct Line<'a>(&'a Record);
impl Serialize for Line<'_> {
    fn serialize<S: Serializer>(&self, s: S) -> Result<S::Ok, S::Error> {
        use serde::ser::SerializeMap;
        let r = self.0;
        let mut map = s.serialize_map(None)?;
        map.serialize_entry("t", &r.t)?;
        map.serialize_entry("at", &r.at())?;
        if !r.tz.is_empty() {
            map.serialize_entry("tz", &r.tz)?
        }
        map.serialize_entry("mono", &r.mono)?;
        if !r.source.is_empty() {
            map.serialize_entry("source", &r.source)?
        }
        map.serialize_entry("level", &r.level)?;
        for (k, v) in [("msg", &r.msg), ("target", &r.target)] {
            if !v.is_empty() {
                map.serialize_entry(k, v)?
            }
        }
        if let Some(seq) = r.seq {
            map.serialize_entry("seq", &seq)?
        }
        if !r.app.is_empty() {
            map.serialize_entry("app", &r.app)?
        }
        if !r.fields.empty() {
            map.serialize_entry("fields", &r.fields)?
        }
        if !r.trace.empty() {
            map.serialize_entry("trace", &r.trace)?
        }
        for (k, v) in [("user", &r.user), ("src", &r.src), ("exc", &r.exc)] {
            if !v.is_empty() {
                map.serialize_entry(k, v)?
            }
        }
        map.end()
    }
}
impl Serialize for Record {
    fn serialize<S: Serializer>(&self, s: S) -> Result<S::Ok, S::Error> {
        let mut r = self.clone();
        r.cap();
        Line(&r).serialize(s)
    }
}

pub(crate) fn offset(s: &str) -> Option<i32> {
    let (sign, hh, mm) = match s.as_bytes() {
        [sign, h1, h2, b':', m1, m2] | [sign, h1, h2, m1, m2] => (*sign, [*h1, *h2], [*m1, *m2]),
        _ => return None,
    };
    let pair = |[a, b]: [u8; 2]| {
        Some((a as char).to_digit(10)? as i32 * 10 + (b as char).to_digit(10)? as i32)
    };
    let (h, m) = (pair(hh)?, pair(mm)?);
    if h > 23 || m > 59 {
        return None;
    }
    Some(
        (h * 3600 + m * 60)
            * match sign {
                b'-' => -1,
                b'+' => 1,
                _ => return None,
            },
    )
}

impl Record {
    pub fn new(id: &Identity, level: Level, msg: &str, t: i64, tz: &str, mono: u64) -> Self {
        Self {
            source: cut(&id.source, 64),
            app: cut(&id.app, 64),
            fields: id.fields.clone(),
            level,
            msg: cut(msg, 8192),
            t,
            tz: cut(tz, 6),
            mono,
            ..Self::default()
        }
    }
    pub fn at(&self) -> String {
        stamp::format(
            self.t.div_euclid(1000),
            offset(&self.tz).unwrap_or_default(),
        )
    }
    pub(crate) fn cap(&mut self) -> usize {
        for (v, n) in [
            (&mut self.source, 64),
            (&mut self.app, 64),
            (&mut self.user, 64),
            (&mut self.target, 128),
            (&mut self.msg, 8192),
            (&mut self.exc, 16384),
            (&mut self.src, 256),
            (&mut self.tz, 6),
        ] {
            if v.len() > n {
                *v = cut(v, n)
            }
        }
        let mut size = 2;
        for (k, v) in std::mem::take(&mut self.fields).0 {
            let key = cut(&k, 64);
            let val = safe(&v, true);
            size += Value::String(key.clone()).to_string().len() + val.to_string().len() + 3;
            if size > 4084 || self.fields.0.len() >= 32 {
                if self.fields.0.len() == 32 {
                    self.fields.0.pop();
                }
                self.fields.insert("cut", true);
                break;
            }
            self.fields.insert(&key, val);
        }
        for (k, v) in std::mem::take(&mut self.trace).0 {
            if matches!(k.as_str(), "id" | "span" | "parent") {
                self.trace
                    .insert(&k, cut(v.as_str().unwrap_or_default(), 32));
            }
        }
        let bytes = serde_json::to_vec(&Line(self)).unwrap_or_default().len();
        if bytes <= RECORD_BYTES {
            return bytes;
        }
        self.exc = String::new();
        self.msg = cut(&self.msg, 1024);
        serde_json::to_vec(&Line(self)).unwrap_or_default().len()
    }
    /// Canonical process line, recomputing at even after edits.
    pub fn dumps(&self) -> String {
        serde_json::to_string(self).unwrap_or_default()
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn python_round_trip() {
        // tests/test_logbook_at.py::test_a_record_reads_the_same_with_at_and_without
        let line = include_str!("python.json").trim();
        let r: Record = serde_json::from_str(line).unwrap();
        assert_eq!(r.dumps(), line);
        assert_eq!(serde_json::to_string(&r).unwrap(), line);
        let full = line.replace(
            "7}",
            r#"7,"fields":{"z":true,"a":[1,"é"]},"trace":{"id":"abc","span":"def"}}"#,
        );
        assert_eq!(serde_json::from_str::<Record>(&full).unwrap().dumps(), full);
    }
    #[test]
    fn nested_values_are_safe_before_cutting() {
        let mut r = Record::default();
        r.fields
            .insert("data", serde_json::json!({"accessToken":"x".repeat(600)}));
        r.fields
            .insert("numbers", serde_json::json!((0..40).collect::<Vec<_>>()));
        let wire = &serde_json::to_value(&r).unwrap()["fields"];
        assert!(
            wire["data"]
                .as_str()
                .unwrap()
                .contains(crate::redact::PLACEHOLDER)
        );
        assert_eq!(wire["numbers"].as_array().unwrap().len(), 16);
    }
    #[test]
    fn caps_and_escapes() {
        let mut r = Record::new(
            &Identity::new(&"s".repeat(80)),
            Level::Info,
            &"界".repeat(3000),
            1,
            "+0530",
            2,
        );
        r.exc = "x".repeat(20000);
        r.src = r.exc.clone();
        r.user = r.src.clone();
        for i in 0..40 {
            r.fields.insert(&i.to_string(), i);
        }
        r.cap();
        assert_eq!(
            (r.source.len(), r.exc.len(), r.user.len(), r.src.len()),
            (64, 16384, 64, 256)
        );
        assert!(r.msg.ends_with(" [cut]") && r.msg.len() <= 8192);
        assert_eq!(r.fields.get("cut"), Some(&Value::Bool(true)));
        assert_eq!(cut("abc tokenhere", 12), "abc  [cut]");
        r.exc = "\0".repeat(16000);
        r.msg = r.exc.clone();
        assert!(r.dumps().len() <= RECORD_BYTES);
    }
}
