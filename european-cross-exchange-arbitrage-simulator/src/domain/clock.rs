//! Deterministic simulation clock with explicit UTC nanosecond semantics.
//!
//! Timestamp conventions:
//! - All timestamps are UTC nanoseconds since Unix epoch (`u64`).
//! - `exchange_ts_ns`: matching engine publication timestamp at the venue.
//! - `recv_ts_ns`: arrival timestamp at the simulator strategy host (`exchange_ts_ns + md_latency_ns`).
//! - `sim_ts_ns`: current monotonic clock of the deterministic discrete-event simulator.

use std::fmt;

pub const NS_PER_US: u64 = 1_000;
pub const NS_PER_MS: u64 = 1_000_000;
pub const NS_PER_SEC: u64 = 1_000_000_000;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub struct DeterministicClock {
    now_ns: u64,
}

impl DeterministicClock {
    pub const fn new(start_ns: u64) -> Self {
        Self { now_ns: start_ns }
    }

    pub const fn now_ns(&self) -> u64 {
        self.now_ns
    }

    /// Advance the simulation clock monotonically. Rejects backward time jumps.
    pub fn advance_to(&mut self, ts_ns: u64) -> Result<(), String> {
        if ts_ns < self.now_ns {
            return Err(format!(
                "Clock regression rejected: target {ts_ns} < current {}",
                self.now_ns
            ));
        }
        self.now_ns = ts_ns;
        Ok(())
    }
}

/// Format UTC nanosecond timestamp as `YYYY-MM-DDTHH:MM:SS.nnnnnnnnnZ` (civil date via Howard Hinnant algorithm).
pub fn format_utc_ns(ts_ns: u64) -> String {
    let secs = (ts_ns / NS_PER_SEC) as i64;
    let nanos = ts_ns % NS_PER_SEC;
    let days = secs.div_euclid(86_400);
    let sec_of_day = secs.rem_euclid(86_400);
    let hour = sec_of_day / 3600;
    let minute = (sec_of_day % 3600) / 60;
    let second = sec_of_day % 60;

    let z = days + 719_468;
    let era = if z >= 0 { z } else { z - 146_096 } / 146_097;
    let doe = (z - era * 146_097) as u64;
    let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146_096) / 365;
    let y = (yoe as i64) + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = doy - (153 * mp + 2) / 5 + 1;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    let year = y + if m <= 2 { 1 } else { 0 };

    format!("{year:04}-{m:02}-{d:02}T{hour:02}:{minute:02}:{second:02}.{nanos:09}Z")
}

/// Deterministic xorshift64* PRNG for reproducible latency jitter and queue arrival ordering.
#[derive(Debug, Clone)]
pub struct DeterministicRng {
    state: u64,
}

impl DeterministicRng {
    pub fn new(seed: u64) -> Self {
        Self {
            state: if seed == 0 {
                0x9E37_79B9_7F4A_7C15
            } else {
                seed
            },
        }
    }

    pub fn next_u64(&mut self) -> u64 {
        let mut x = self.state;
        x ^= x >> 12;
        x ^= x << 25;
        x ^= x >> 27;
        self.state = x;
        x.wrapping_mul(0x2545_F491_4F6C_DD1D)
    }

    /// Uniform integer in `[0, bound)`. Returns 0 when `bound == 0`.
    pub fn next_bounded(&mut self, bound: u64) -> u64 {
        if bound == 0 {
            return 0;
        }
        self.next_u64() % bound
    }

    /// Uniform `f64` in `[0.0, 1.0)`.
    pub fn next_unit_f64(&mut self) -> f64 {
        ((self.next_u64() >> 11) as f64) / ((1u64 << 53) as f64)
    }
}

/// Correlation identifier for end-to-end auditability across opportunity -> legs -> fills -> recovery.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub struct CorrelationId(pub u64);

impl fmt::Display for CorrelationId {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "CORR-{:06}", self.0)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn clock_is_monotonic_and_formats_utc() {
        let mut clk = DeterministicClock::new(1_700_000_000_000_000_000);
        clk.advance_to(1_700_000_000_001_000_000).unwrap();
        assert!(clk.advance_to(1_700_000_000_000_500_000).is_err());
        assert_eq!(
            format_utc_ns(1_700_000_000_123_456_789),
            "2023-11-14T22:13:20.123456789Z"
        );
    }

    #[test]
    fn prng_is_deterministic() {
        let mut a = DeterministicRng::new(42);
        let mut b = DeterministicRng::new(42);
        for _ in 0..10 {
            assert_eq!(a.next_u64(), b.next_u64());
        }
    }
}
