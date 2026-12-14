//! Saved variables are injected. The caller supplies expanded values for REG_EXPAND_SZ.
use crate::{Level, records::offset, stamp};
use std::{
    collections::BTreeMap,
    panic::{AssertUnwindSafe, catch_unwind},
};

pub type Values = BTreeMap<String, String>;
pub type Levels = BTreeMap<String, (Level, Option<f64>)>;
const PIN: &str = "LIMINAL_LOG_PINNED";

pub fn effective(env: &Values, saved: impl FnOnce() -> Values) -> Values {
    let mut out: Values = env
        .iter()
        .filter(|(k, _)| k.to_ascii_uppercase().starts_with("LIMINAL_LOG_"))
        .map(|(k, v)| (k.clone(), v.clone()))
        .collect();
    if !env.get(PIN).is_some_and(|v| v.trim() == "1") {
        out.extend(
            catch_unwind(AssertUnwindSafe(saved))
                .unwrap_or_default()
                .into_iter()
                .filter(|(k, v)| k.starts_with("LIMINAL_LOG_") && k != PIN && !v.is_empty()),
        );
    }
    out
}
fn digits(s: &str) -> bool {
    !s.is_empty() && s.bytes().all(|b| b.is_ascii_digit())
}
pub fn parse_bytes(text: &str) -> Option<u64> {
    let text = text.trim();
    let (number, unit) = text.split_at(
        text.find(|c: char| !c.is_ascii_digit() && c != '.')
            .unwrap_or(text.len()),
    );
    if !number
        .split_once('.')
        .map_or_else(|| digits(number), |(a, b)| digits(a) && digits(b))
    {
        return None;
    }
    let shift = match unit.trim().to_ascii_lowercase().as_str() {
        "" | "b" => 0,
        "k" | "kb" | "kib" => 10,
        "m" | "mb" | "mib" => 20,
        "g" | "gb" | "gib" => 30,
        "t" | "tb" | "tib" => 40,
        _ => return None,
    };
    let bytes = number.parse::<f64>().ok()? * ((1u64 << shift) as f64);
    (bytes < u64::MAX as f64).then_some(bytes as u64)
}
fn number(s: &str, n: usize) -> Option<u32> {
    if s.len() != n || !digits(s) {
        return None;
    }
    s.parse().ok()
}
fn timestamp(s: &str) -> Option<f64> {
    let (date, time) = s.split_once(['T', 't', ' ']).unwrap_or((s, "00:00"));
    let mut parts = date.split('-');
    let y = number(parts.next()?, 4)? as i64;
    let m = number(parts.next()?, 2)?;
    let d = number(parts.next()?, 2)?;
    if parts.next().is_some() || y == 0 || !(1..=12).contains(&m) || !(1..=31).contains(&d) {
        return None;
    }
    let days = stamp::days_from_civil(y, m, d);
    if stamp::civil_from_days(days) != (y, m, d) {
        return None;
    }
    let (clock, zone) = if let Some(i) = time.find(['+', '-']) {
        (&time[..i], offset(&time[i..])?)
    } else {
        (time.strip_suffix('Z').unwrap_or(time), 0)
    };
    let (clock, fraction) = if let Some((a, b)) = clock.split_once('.') {
        if !digits(b) {
            return None;
        }
        (
            a,
            format!("0.{}", &b[..b.len().min(6)]).parse::<f64>().ok()?,
        )
    } else {
        (clock, 0.)
    };
    let mut parts = clock.split(':');
    let hour = number(parts.next()?, 2)?;
    let min = number(parts.next().unwrap_or("00"), 2)?;
    let sec = number(parts.next().unwrap_or("00"), 2)?;
    if parts.next().is_some() || hour > 23 || min > 59 || sec > 59 {
        return None;
    }
    Some(
        (days * 86400 + i64::from(hour * 3600 + min * 60 + sec) - i64::from(zone)) as f64
            + fraction,
    )
}
pub fn parse_levels(s: &str) -> Levels {
    let mut levels = Levels::new();
    for part in s.split(',') {
        let Some((name, value)) = part.split_once('=') else {
            continue;
        };
        let name = name.trim();
        if name.is_empty() {
            continue;
        }
        let (word, until) = if let Some((word, when)) = value.split_once('@') {
            let Some(t) = timestamp(when.trim()) else {
                continue;
            };
            (word, Some(t))
        } else {
            (value, None)
        };
        if let Some(l) = Level::parse(word) {
            levels.insert(name.into(), (l, until));
        }
    }
    levels.entry("*".into()).or_insert((Level::Info, None));
    levels
}
pub fn threshold(levels: &Levels, source: &str, now: f64) -> Level {
    [source, "*"]
        .into_iter()
        .filter_map(|k| levels.get(k))
        .find(|(_, end)| end.is_none_or(|t| now < t))
        .map_or(Level::Info, |p| p.0)
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn saved_and_pinned() {
        let key = "LIMINAL_LOG_LEVELS";
        let mut env = Values::from([
            (key.into(), "*=warn".into()),
            ("LIMINAL_LOG_DIR".into(), "old".into()),
        ]);
        let saved = || {
            Values::from([
                (key.into(), "*=debug".into()),
                ("LIMINAL_LOG_DIR".into(), "".into()),
                ("OTHER".into(), "x".into()),
            ])
        };
        let got = effective(&env, saved);
        assert_eq!(got[key], "*=debug");
        assert_eq!(got["LIMINAL_LOG_DIR"], "old");
        assert_eq!(got.len(), 2);
        env.insert(PIN.into(), " 1 ".into());
        let called = std::cell::Cell::new(false);
        assert_eq!(
            effective(&env, || {
                called.set(true);
                saved()
            })[key],
            "*=warn"
        );
        assert!(!called.get());
    }
    #[test]
    fn units() {
        for (s, n) in [
            ("1.5 KiB", 1536),
            ("2kb", 2048),
            ("8MiB", 8 << 20),
            ("50GiB", 50 << 30),
            (" 1 t ", 1 << 40),
            ("42", 42),
            ("2.9b", 2),
        ] {
            assert_eq!(parse_bytes(s), Some(n))
        }
        for s in ["1.", "-5", ".1", "1e3", "1.2.3", "1Y", ""] {
            assert_eq!(parse_bytes(s), None)
        }
    }
    #[test]
    fn raised_level_expires() {
        let l = parse_levels(
            "*=info,plugin-ollama=debug@2026-12-04T13:00Z,bad,x=nonsense,y=info@2025-02-29",
        );
        assert_eq!(l.len(), 2);
        let end = l["plugin-ollama"].1.unwrap();
        assert_eq!(timestamp("2026-12-04T05:00:00-08:00"), Some(end));
        assert_eq!(timestamp("1970-01-01T00:00:00.5"), Some(0.5));
        assert_eq!(threshold(&l, "plugin-ollama", end - 1.), Level::Debug);
        assert_eq!(threshold(&l, "plugin-ollama", end), Level::Info);
        assert_eq!(
            parse_levels(" x = critical , y=WARNING ")["x"].0,
            Level::Fatal
        );
    }
}
