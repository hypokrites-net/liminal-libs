//! Liminal's light logging API. The net feature is reserved for T39 part 2.
mod emitter;
pub mod layout;
mod records;
pub mod redact;
pub mod settings;
pub mod show;
pub mod stamp;
mod tee;

pub use crate as terminal;
pub use emitter::Emitter;
pub use records::{Fields, Identity, Level, RECORD_BYTES, Record};
pub use tee::{Terminal, TerminalGuard, init};

/// The lease is supplied by the host. Its transport belongs to the net integration.
pub trait LogAnalyst {
    type Lease;
    type Summary;
    fn analyze_logs(&self, lease: Self::Lease, brief: &str) -> Self::Summary;
}
#[test]
fn analyst_contract() {
    struct Analyst;
    impl LogAnalyst for Analyst {
        type Lease = usize;
        type Summary = String;
        fn analyze_logs(&self, n: usize, brief: &str) -> String {
            format!("{brief} {n}")
        }
    }
    let a: &dyn LogAnalyst<Lease = usize, Summary = String> = &Analyst;
    assert_eq!(a.analyze_logs(2, "files"), "files 2");
}
