use std::collections::BTreeMap;
use std::fmt;

/// Exact 10^-6 scaled-integer decimal representation for prices, notionals, FX rates, and fees.
/// Uses i128 intermediates in all multiplicative/divisive operations to avoid overflow.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash, Default)]
pub struct Fixed6(pub i64);

impl Fixed6 {
    pub const SCALE: i64 = 1_000_000;
    pub const SCALE_I128: i128 = 1_000_000;
    pub const ZERO: Fixed6 = Fixed6(0);
    pub const ONE: Fixed6 = Fixed6(Self::SCALE);

    pub const fn from_raw(raw: i64) -> Self {
        Self(raw)
    }

    pub const fn raw(self) -> i64 {
        self.0
    }

    pub const fn from_int(v: i64) -> Self {
        Self(v * Self::SCALE)
    }

    pub fn from_f64_rounded(v: f64) -> Self {
        Self((v * (Self::SCALE as f64)).round() as i64)
    }

    pub fn to_f64(self) -> f64 {
        (self.0 as f64) / (Self::SCALE as f64)
    }

    /// Parse a decimal string (e.g. "123.4567", "-0.0005", "42") without floating-point inaccuracy.
    pub fn parse_exact(s: &str) -> Result<Self, String> {
        let trimmed = s.trim();
        if trimmed.is_empty() {
            return Err("empty decimal string".to_string());
        }
        let (neg, body) = if let Some(rest) = trimmed.strip_prefix('-') {
            (true, rest)
        } else if let Some(rest) = trimmed.strip_prefix('+') {
            (false, rest)
        } else {
            (false, trimmed)
        };
        let mut parts = body.split('.');
        let int_str = parts.next().unwrap_or("");
        let frac_str = parts.next();
        if parts.next().is_some() {
            return Err(format!("invalid decimal format: {s}"));
        }
        let int_part: i128 = if int_str.is_empty() {
            0
        } else {
            int_str
                .parse::<i128>()
                .map_err(|_| format!("invalid integer part in decimal: {s}"))?
        };
        let frac_part: i128 = match frac_str {
            None | Some("") => 0,
            Some(f) => {
                if !f.bytes().all(|b| b.is_ascii_digit()) {
                    return Err(format!("invalid fractional digits in decimal: {s}"));
                }
                if f.len() <= 6 {
                    let v: i128 = f.parse().map_err(|_| format!("invalid frac: {s}"))?;
                    let pow = 10_i128.pow((6 - f.len()) as u32);
                    v * pow
                } else {
                    let head: i128 = f[..6].parse().map_err(|_| format!("invalid frac: {s}"))?;
                    let next_digit = f.as_bytes()[6] - b'0';
                    if next_digit >= 5 {
                        head + 1
                    } else {
                        head
                    }
                }
            }
        };
        let combined = int_part * Self::SCALE_I128 + frac_part;
        let signed = if neg { -combined } else { combined };
        i64::try_from(signed)
            .map(Fixed6)
            .map_err(|_| format!("decimal overflow: {s}"))
    }

    pub fn checked_add(self, rhs: Self) -> Option<Self> {
        self.0.checked_add(rhs.0).map(Self)
    }

    pub fn checked_sub(self, rhs: Self) -> Option<Self> {
        self.0.checked_sub(rhs.0).map(Self)
    }

    pub fn abs(self) -> Self {
        Self(self.0.abs())
    }

    pub fn saturating_add(self, rhs: Self) -> Self {
        Self(self.0.saturating_add(rhs.0))
    }

    pub fn saturating_sub(self, rhs: Self) -> Self {
        Self(self.0.saturating_sub(rhs.0))
    }

    /// Multiply two Fixed6 values with explicit rounding mode.
    pub fn mul_fixed(self, rhs: Self, mode: RoundingMode) -> Self {
        let num = (self.0 as i128) * (rhs.0 as i128);
        Self(div_round_i128(num, Self::SCALE_I128, mode) as i64)
    }

    /// Divide two Fixed6 values with explicit rounding mode.
    pub fn div_fixed(self, rhs: Self, mode: RoundingMode) -> Result<Self, String> {
        if rhs.0 == 0 {
            return Err("division by zero in Fixed6::div_fixed".to_string());
        }
        let num = (self.0 as i128) * Self::SCALE_I128;
        Ok(Self(div_round_i128(num, rhs.0 as i128, mode) as i64))
    }

    /// Multiply Fixed6 by an integer quantity (e.g., price * shares).
    pub fn mul_qty(self, qty: u64) -> Self {
        let num = (self.0 as i128) * (qty as i128);
        Self(num as i64)
    }

    /// Divide Fixed6 by an integer quantity with explicit rounding.
    pub fn div_qty(self, qty: u64, mode: RoundingMode) -> Result<Self, String> {
        if qty == 0 {
            return Err("division by zero quantity".to_string());
        }
        Ok(Self(div_round_i128(self.0 as i128, qty as i128, mode) as i64))
    }

    /// Apply a basis-point rate (`Bps` in 10^-2 bps = ppm = 10^-6 fraction).
    pub fn mul_bps(self, bps: Bps, mode: RoundingMode) -> Self {
        let num = (self.0 as i128) * (bps.ppm() as i128);
        Self(div_round_i128(num, Self::SCALE_I128, mode) as i64)
    }
}

impl fmt::Display for Fixed6 {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let neg = self.0 < 0;
        let abs = (self.0 as i128).abs();
        let whole = abs / Self::SCALE_I128;
        let frac = abs % Self::SCALE_I128;
        if neg {
            write!(f, "-{whole}.{frac:06}")
        } else {
            write!(f, "{whole}.{frac:06}")
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum RoundingMode {
    /// Round half away from zero.
    HalfUp,
    /// Round toward +infinity (conservative for buy costs / fees).
    Ceil,
    /// Round toward -infinity (conservative for sell proceeds / allocations).
    Floor,
}

/// Exact integer division with explicit rounding mode for positive denominators.
pub fn div_round_i128(num: i128, den: i128, mode: RoundingMode) -> i128 {
    assert!(den != 0, "division by zero");
    let (n, d) = if den < 0 { (-num, -den) } else { (num, den) };
    let q = n / d;
    let r = n % d;
    if r == 0 {
        return q;
    }
    match mode {
        RoundingMode::HalfUp => {
            if r.abs() * 2 >= d {
                if n >= 0 { q + 1 } else { q - 1 }
            } else {
                q
            }
        }
        RoundingMode::Ceil => {
            if n > 0 { q + 1 } else { q }
        }
        RoundingMode::Floor => {
            if n < 0 { q - 1 } else { q }
        }
    }
}

/// Basis points stored as integer parts-per-million (`1 bps = 100 ppm = 10^-4`).
/// Examples: `0.45 bps` -> `Bps::from_hundredths(45)`, `50 bps` -> `Bps::from_bps(50)`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash, Default)]
pub struct Bps(pub i64);

impl Bps {
    pub const ZERO: Bps = Bps(0);

    pub const fn from_bps(whole_bps: i64) -> Self {
        Self(whole_bps * 100)
    }

    pub const fn from_hundredths(hundredths_of_bps: i64) -> Self {
        Self(hundredths_of_bps)
    }

    /// Parts-per-million (10^-6 dimensionless fraction).
    pub const fn ppm(self) -> i64 {
        self.0
    }

    pub fn to_bps_f64(self) -> f64 {
        (self.0 as f64) / 100.0
    }

    pub fn checked_add(self, rhs: Self) -> Option<Self> {
        self.0.checked_add(rhs.0).map(Self)
    }
}

impl fmt::Display for Bps {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let neg = self.0 < 0;
        let abs = self.0.abs();
        let whole = abs / 100;
        let hundredths = abs % 100;
        if neg {
            write!(f, "-{whole}.{hundredths:02} bps")
        } else {
            write!(f, "{whole}.{hundredths:02} bps")
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub enum Currency {
    GBP,
    /// Pence sterling (minor unit: 100 GBX = 1 GBP, used on XLON / UK equity books).
    GBX,
    EUR,
    USD,
}

impl Currency {
    pub fn as_str(self) -> &'static str {
        match self {
            Currency::GBP => "GBP",
            Currency::GBX => "GBX",
            Currency::EUR => "EUR",
            Currency::USD => "USD",
        }
    }

    pub fn parse(s: &str) -> Result<Self, String> {
        match s.trim().to_ascii_uppercase().as_str() {
            "GBP" => Ok(Currency::GBP),
            "GBX" => Ok(Currency::GBX),
            "EUR" => Ok(Currency::EUR),
            "USD" => Ok(Currency::USD),
            other => Err(format!("unsupported currency: {other}")),
        }
    }
}

impl fmt::Display for Currency {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.as_str())
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum FxSide {
    /// Worst-case conversion when buying an asset denominated in `from` and paying in `to` (uses ask).
    ConservativeCost,
    /// Worst-case conversion when selling an asset denominated in `from` and receiving `to` (uses bid).
    ConservativeProceeds,
    /// Mid-rate for informational benchmark reference.
    Mid,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct FxQuote {
    pub base: Currency,
    pub quote: Currency,
    /// Rate: 1 unit of `base` = `bid`/`ask` units of `quote`.
    pub bid: Fixed6,
    pub ask: Fixed6,
    pub timestamp_ns: u64,
}

impl FxQuote {
    pub fn mid(&self) -> Fixed6 {
        Fixed6(((self.bid.0 as i128 + self.ask.0 as i128) / 2) as i64)
    }

    pub fn is_stale(&self, now_ns: u64, max_staleness_us: u64) -> bool {
        if now_ns < self.timestamp_ns {
            return false;
        }
        let age_us = (now_ns - self.timestamp_ns) / 1_000;
        age_us > max_staleness_us
    }
}

#[derive(Debug, Clone, Default)]
pub struct FxBook {
    quotes: BTreeMap<(Currency, Currency), FxQuote>,
}

impl FxBook {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn upsert(&mut self, quote: FxQuote) {
        self.quotes.insert((quote.base, quote.quote), quote);
    }

    pub fn get(&self, base: Currency, quote: Currency) -> Option<&FxQuote> {
        self.quotes.get(&(base, quote))
    }

    /// Convert `amount` from `from` currency into `to` currency, enforcing FX staleness checks.
    /// Handles exact GBX <-> GBP scaling (100 GBX = 1 GBP) deterministically before applying spot FX.
    pub fn convert(
        &self,
        amount: Fixed6,
        from: Currency,
        to: Currency,
        side: FxSide,
        now_ns: u64,
        max_staleness_us: u64,
    ) -> Result<(Fixed6, Fixed6), String> {
        let rounding = match side {
            FxSide::ConservativeCost => RoundingMode::Ceil,
            FxSide::ConservativeProceeds => RoundingMode::Floor,
            FxSide::Mid => RoundingMode::HalfUp,
        };

        if from == to {
            return Ok((amount, Fixed6::ONE));
        }

        // Normalize GBX -> GBP first
        let (norm_amount, norm_from, gbx_factor) = if from == Currency::GBX {
            let scaled = Fixed6(div_round_i128(amount.0 as i128, 100, rounding) as i64);
            (scaled, Currency::GBP, Fixed6::from_raw(10_000)) // 0.01
        } else {
            (amount, from, Fixed6::ONE)
        };

        // Normalize target GBX <- GBP at the end
        let (norm_to, target_gbx) = if to == Currency::GBX {
            (Currency::GBP, true)
        } else {
            (to, false)
        };

        let (converted_major, spot_rate) = if norm_from == norm_to {
            (norm_amount, Fixed6::ONE)
        } else if let Some(q) = self.quotes.get(&(norm_from, norm_to)) {
            if q.is_stale(now_ns, max_staleness_us) {
                return Err(format!(
                    "stale FX quote {}/{} (age > {} us)",
                    norm_from, norm_to, max_staleness_us
                ));
            }
            let rate = match side {
                FxSide::ConservativeCost => q.ask,
                FxSide::ConservativeProceeds => q.bid,
                FxSide::Mid => q.mid(),
            };
            (norm_amount.mul_fixed(rate, rounding), rate)
        } else if let Some(inv) = self.quotes.get(&(norm_to, norm_from)) {
            if inv.is_stale(now_ns, max_staleness_us) {
                return Err(format!(
                    "stale FX quote {}/{} (age > {} us)",
                    norm_to, norm_from, max_staleness_us
                ));
            }
            // Inverse pair: to buy `norm_from` with `norm_to`, we divide by bid for worst cost, or divide by ask for worst proceeds.
            let denom = match side {
                FxSide::ConservativeCost => inv.bid,
                FxSide::ConservativeProceeds => inv.ask,
                FxSide::Mid => inv.mid(),
            };
            let converted = norm_amount.div_fixed(denom, rounding)?;
            let eff_rate = Fixed6::ONE.div_fixed(denom, rounding)?;
            (converted, eff_rate)
        } else {
            return Err(format!("missing FX quote for {norm_from}/{norm_to}"));
        };

        let final_amount = if target_gbx {
            Fixed6(converted_major.0.saturating_mul(100))
        } else {
            converted_major
        };

        let effective_rate = if from == Currency::GBX && to != Currency::GBX {
            spot_rate.mul_fixed(gbx_factor, rounding)
        } else if from != Currency::GBX && to == Currency::GBX {
            Fixed6(spot_rate.0.saturating_mul(100))
        } else {
            spot_rate
        };

        Ok((final_amount, effective_rate))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn fixed6_parse_and_arithmetic() {
        let a = Fixed6::parse_exact("102.345000").unwrap();
        let b = Fixed6::parse_exact("0.005").unwrap();
        assert_eq!(a.checked_add(b).unwrap().to_string(), "102.350000");

        let fee = Fixed6::from_int(10_000).mul_bps(Bps::from_hundredths(45), RoundingMode::Ceil);
        // 10_000 * 0.45 bps = 10_000 * 0.000045 = 0.45
        assert_eq!(fee, Fixed6::parse_exact("0.45").unwrap());
    }

    #[test]
    fn fx_gbx_to_eur_and_staleness() {
        let mut fx = FxBook::new();
        fx.upsert(FxQuote {
            base: Currency::GBP,
            quote: Currency::EUR,
            bid: Fixed6::parse_exact("1.1700").unwrap(),
            ask: Fixed6::parse_exact("1.1720").unwrap(),
            timestamp_ns: 1_000_000_000,
        });
        // 10000 GBX = 100 GBP -> at ask 1.1720 = 117.20 EUR
        let (eur, _) = fx
            .convert(
                Fixed6::from_int(10_000),
                Currency::GBX,
                Currency::EUR,
                FxSide::ConservativeCost,
                1_000_500_000,
                5_000,
            )
            .unwrap();
        assert_eq!(eur, Fixed6::parse_exact("117.20").unwrap());

        // Stale after 5_000 us (5 ms)
        let stale = fx.convert(
            Fixed6::from_int(10_000),
            Currency::GBX,
            Currency::EUR,
            FxSide::ConservativeCost,
            1_010_000_000,
            5_000,
        );
        assert!(stale.is_err());
    }
}
