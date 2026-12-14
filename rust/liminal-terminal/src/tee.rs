use crate::{Emitter, Identity, Level, Record, show};
use std::{io::Write, sync::OnceLock, time::Duration};

pub trait Terminal: Send + Sync {
    fn identity(&self) -> &Identity;
    fn log(&self) -> &Emitter;
}
pub struct TerminalGuard(&'static Emitter);
impl Terminal for TerminalGuard {
    fn identity(&self) -> &Identity {
        &self.0.id
    }
    fn log(&self) -> &Emitter {
        self.0
    }
}
impl TerminalGuard {
    /// No worker or pending I/O yet. The console copy was already written.
    pub fn flush(&self, _within: Duration) {
        self.0.discard();
    }
}
impl Drop for TerminalGuard {
    fn drop(&mut self) {
        self.flush(Duration::from_secs(2))
    }
}
fn level(l: log::Level) -> Level {
    match l {
        log::Level::Trace => Level::Trace,
        log::Level::Debug => Level::Debug,
        log::Level::Info => Level::Info,
        log::Level::Warn => Level::Warn,
        log::Level::Error => Level::Error,
    }
}
fn console(r: &Record) -> String {
    format!(
        "{} {}: {}",
        show::head(r),
        show::shown(&r.target),
        show::shown(&r.msg)
    )
}
impl log::Log for Emitter {
    fn enabled(&self, m: &log::Metadata<'_>) -> bool {
        level(m.level()) >= self.threshold
    }
    fn log(&self, row: &log::Record<'_>) {
        let lv = level(row.level());
        self.submit(
            lv,
            |r| {
                r.msg = row.args().to_string();
                r.target = row.target().into();
                if (lv == Level::Debug || lv >= Level::Warn)
                    && let Some(file) = row.file()
                {
                    r.src = format!("{file}:{}", row.line().unwrap_or_default());
                }
            },
            |r| {
                let mut safe = r.clone();
                self.mask(&mut safe);
                let _ = writeln!(std::io::stderr(), "{}", console(&safe));
            },
        )
    }
    fn flush(&self) {
        self.discard();
    }
}
/// Like log's global logger, the first installation lasts for the process.
pub fn init(identity: Identity, level: &str) -> TerminalGuard {
    static LOGGER: OnceLock<Emitter> = OnceLock::new();
    let e = LOGGER.get_or_init(|| Emitter::new(identity, Level::parse(level).unwrap_or_default()));
    if log::set_logger(e).is_ok() {
        log::set_max_level(log::LevelFilter::Trace)
    }
    TerminalGuard(e)
}
#[test]
fn macro_tee_and_flush() {
    let guard = init(Identity::xiu(), "warn");
    log::info!("ignored");
    log::warn!(target:"demo","first\nsecond");
    let r = guard.log().drain();
    assert_eq!(r.len(), 1);
    assert!(console(&r[0]).ends_with(&format!(
        "[pid {} xiu] WARN demo: first\n  second",
        std::process::id()
    )));
    assert!(r[0].src.contains("tee.rs:"));
    log::error!("flush");
    guard.flush(Duration::ZERO);
    assert!(guard.log().drain().is_empty());
    log::warn!("drop");
    let e = guard.0;
    drop(guard);
    assert!(e.drain().is_empty());
}
