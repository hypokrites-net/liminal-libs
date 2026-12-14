use crate::{Identity, Level, Record, redact::Register};
use std::{
    cell::Cell,
    collections::VecDeque,
    panic::{AssertUnwindSafe, catch_unwind},
    sync::{
        Mutex,
        atomic::{AtomicU64, Ordering::Relaxed},
    },
};

const MAX: usize = 2048;
const BYTES: usize = 2 << 20;
const RESERVED: usize = 256;
thread_local! {static INSIDE:Cell<bool>=const{Cell::new(false)};}

#[derive(Default)]
struct Queue {
    levels: [VecDeque<(u64, usize, Record)>; 6],
    order: u64,
    low: usize,
    len: usize,
    bytes: usize,
    seq: u64,
}
impl Queue {
    fn push(&mut self, r: Record, size: usize, drops: &[AtomicU64; 6]) {
        self.order += 1;
        self.low += usize::from(r.level < Level::Warn);
        self.bytes += size;
        self.len += 1;
        self.levels[r.level as usize].push_back((self.order, size, r));
        while self.len > MAX || self.low > MAX - RESERVED || self.bytes > BYTES {
            let Some((_, n, old)) = self.levels.iter_mut().find_map(VecDeque::pop_front) else {
                break;
            };
            self.len -= 1;
            self.bytes -= n;
            self.low -= usize::from(old.level < Level::Warn);
            drops[old.level as usize].fetch_add(1, Relaxed);
        }
    }
}

pub struct Emitter {
    pub(crate) id: Identity,
    pub(crate) threshold: Level,
    queue: Mutex<Queue>,
    dropped: [AtomicU64; 6],
    register: Mutex<Register>,
    #[cfg(not(target_arch = "wasm32"))]
    start: std::time::Instant,
}
impl Emitter {
    pub fn new(id: Identity, threshold: Level) -> Self {
        Self {
            id,
            threshold,
            queue: Mutex::default(),
            dropped: Default::default(),
            register: Mutex::default(),
            #[cfg(not(target_arch = "wasm32"))]
            start: std::time::Instant::now(),
        }
    }
    pub fn dropped(&self, level: Level) -> u64 {
        self.dropped[level as usize].load(Relaxed)
    }
    pub fn register(&self, value: &str) -> bool {
        self.add_value(|reg| reg.register(value))
    }
    /// For automatic collection, use logbook's conservative matching policy.
    pub fn register_known(&self, value: &str) -> bool {
        self.add_value(|reg| reg.register_known(value))
    }
    fn add_value(&self, add: impl FnOnce(&mut Register) -> bool) -> bool {
        let mut reg = self.register.lock().unwrap_or_else(|e| e.into_inner());
        let added = add(&mut reg);
        let warn = reg.take_warning();
        drop(reg);
        if let Some(msg) = warn {
            self.emit(Level::Warn, msg)
        }
        added
    }
    fn make(&self, level: Level) -> Record {
        #[cfg(not(target_arch = "wasm32"))]
        {
            let t = std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap_or_default()
                .as_nanos() as i64;
            let offset = crate::stamp::local_offset(t.div_euclid(1_000_000_000));
            Record::new(
                &self.id,
                level,
                "",
                t,
                &crate::stamp::format(t / 1000, offset)[26..],
                self.start.elapsed().as_nanos() as u64,
            )
        }
        #[cfg(target_arch = "wasm32")]
        Record::new(&self.id, level, "", 0, "+00:00", 0)
    }
    pub fn emit(&self, level: Level, msg: impl std::fmt::Display) {
        self.emit_with(level, |r| r.msg = msg.to_string())
    }
    /// The closure runs only above threshold, inside the recursion and unwind guards.
    pub fn emit_with(&self, level: Level, fill: impl FnOnce(&mut Record)) {
        self.submit(level, fill, |_| {})
    }
    pub(crate) fn submit(
        &self,
        level: Level,
        fill: impl FnOnce(&mut Record),
        echo: impl FnOnce(&Record),
    ) {
        if level < self.threshold {
            return;
        }
        let count = || {
            self.dropped[level as usize].fetch_add(1, Relaxed);
        };
        if INSIDE.try_with(|flag| flag.replace(true)).unwrap_or(true) {
            count();
            return;
        }
        let result = catch_unwind(AssertUnwindSafe(|| {
            let mut r = self.make(level);
            fill(&mut r);
            r.level = level;
            r.seq = None;
            let size = r.cap();
            echo(&r);
            if let Ok(mut q) = self.queue.try_lock() {
                q.push(r, size, &self.dropped)
            } else {
                count()
            }
        }));
        let _ = INSIDE.try_with(|flag| flag.set(false));
        if result.is_err() {
            count()
        }
    }
    pub(crate) fn mask(&self, r: &mut Record) {
        self.register
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .record(r)
    }
    /// With no file writer, flush just releases the already echoed batch.
    pub(crate) fn discard(&self) {
        let mut q = self.queue.lock().unwrap_or_else(|e| e.into_inner());
        let old = std::mem::take(&mut *q);
        q.seq = old.seq;
        drop(q);
        drop(old);
    }
    /// Detach in constant time. Number only survivors, then mask outside the queue lock.
    pub fn drain(&self) -> Vec<Record> {
        let (levels, mut seq) = {
            let mut q = self.queue.lock().unwrap_or_else(|e| e.into_inner());
            let seq = q.seq;
            let old = std::mem::take(&mut *q);
            q.seq = seq + old.len as u64;
            (old.levels, seq)
        };
        let mut rows: Vec<_> = levels.into_iter().flatten().collect();
        rows.sort_unstable_by_key(|x| x.0);
        rows.into_iter()
            .map(|(_, _, mut r)| {
                seq += 1;
                r.seq = Some(seq);
                self.mask(&mut r);
                r
            })
            .collect()
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn threshold_and_guard() {
        let e = Emitter::new(Identity::xiu(), Level::Info);
        let mut made = false;
        e.emit_with(Level::Debug, |_| made = true);
        assert!(!made);
        e.emit_with(Level::Info, |_| e.emit(Level::Warn, "recursive"));
        e.emit_with(Level::Error, |_| panic!("formatter"));
        e.emit(Level::Info, "after");
        let rows = e.drain();
        assert_eq!((rows.len(), rows[1].msg.as_str()), (2, "after"));
        assert!(rows[0].t > 0 && rows[0].tz.len() == 6 && rows[1].mono >= rows[0].mono);
        assert_eq!(e.dropped(Level::Warn), 1);
        assert_eq!(e.dropped(Level::Error), 1);
        assert_eq!(e.dropped(Level::Debug), 0);
    }
    #[test]
    fn reserve_and_priority() {
        let e = Emitter::new(Identity::xiu(), Level::Trace);
        e.emit(Level::Debug, "old");
        e.emit(Level::Info, "first");
        e.emit(Level::Debug, "next");
        for _ in 0..1790 {
            e.emit(Level::Info, "fill")
        }
        assert_eq!(e.dropped(Level::Debug), 1);
        for _ in 0..256 {
            e.emit(Level::Warn, "warn")
        }
        e.emit(Level::Trace, "lowest");
        let r = e.drain();
        assert_eq!(r.len(), 2048);
        assert_eq!(r[0].msg, "first");
        assert_eq!(r[1].msg, "next");
        assert_eq!(e.dropped(Level::Trace), 1);
        assert_eq!(r[2047].seq, Some(2048));
        e.emit(Level::Error, "last");
        assert_eq!(e.drain()[0].seq, Some(2049));
    }
    #[test]
    fn byte_limit() {
        let e = Emitter::new(Identity::xiu(), Level::Info);
        for _ in 0..260 {
            e.emit(Level::Info, "x".repeat(8192))
        }
        let q = e.queue.lock().unwrap();
        assert!(q.bytes <= BYTES && q.len < 256);
        assert_eq!(e.dropped(Level::Info), 260 - q.len as u64);
    }
    #[test]
    fn redacts_before_delivery_and_warns_once() {
        let e = Emitter::new(Identity::xiu(), Level::Info);
        e.emit_with(Level::Info, |r| {
            r.msg = "abcd".into();
            r.fields.insert("api_key", 42);
        });
        assert!(!e.register_known("abcd"));
        assert!(e.register("abcd"));
        for _ in 0..2 {
            e.register(&"x".repeat(65537));
        }
        let r = e.drain();
        assert_eq!(r.len(), 2);
        assert_eq!(r[1].level, Level::Warn);
        assert_eq!(r[0].msg, crate::redact::PLACEHOLDER);
        assert_eq!(
            r[0].fields.get("api_key").unwrap(),
            crate::redact::PLACEHOLDER
        );
    }
}
