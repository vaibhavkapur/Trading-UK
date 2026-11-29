//! Exact scaled-integer fixed-point arithmetic for prices, monetary amounts,
//! FX rates, and basis points.
//!
//! Conventions:
//! - `SCALE = 1_000_000` (10^-6, micro-units of major currency: e.g. 1.00 EUR = 1_000_000).
//! - All monetary and price calculations use 128-bit intermediate integer math
//!   with explicit rounding rules (`RoundingMode`). No floating-point is used in
//!   execution pricing, fee calculation, FX conversion, or PnL accounting.
//! - Minor currency units such as `GBX` (pence sterling) are converted to major
//!   `GBP` via exact division by 100 (`Price::from_minor_pence`).

use std::fmt;

pub const SCALE: i64 = 1_000_000;
pub const SCALE_I128: i128 = 1_000_000;
pub const BPS_DENOM_I128: i128 = 10_000;

/// Supported ISO 4217 currencies plus GBX (London pence sterling).
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub enum Currency {
    EUR,
    GBP,
    CHF,
    /// Pence sterling (0.01 GBP), common on LSE (XLON) order books.
    GBX,
}

impl Currency {
    pub fn as_str(self) -> &'static str {
        match self {
            Currency::EUR => "EUR",
            Currency::GBP => "GBP",
            Currency::CHF => "CHF",
            Currency::GBX => "GBX",
        }
    }

    pub fn from_str_code(s: &str) -> Result<Self, String> {
        match s {
            "EUR" => Ok(Currency::EUR),
            "GBP" => Ok(Currency::GBP),
            "CHF" => Ok(Currency::CHF),
            "GBX" => Ok(Currency::GBX),
            other => Err(format!("Unsupported currency code: {other}")),
        }
    }

    /// Canonical major currency (GBX -> GBP).
    pub fn major(self) -> Currency {
        match self {
            Currency::GBX => Currency::GBP,
            other => other,
        }
    }
}

impl fmt::Display for Currency {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.as_str())
    }
}

/// Explicit rounding modes for deterministic financial arithmetic.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum RoundingMode {
    /// Round half to even (banker's rounding) — default for valuation & PnL.
    HalfEven,
    /// Round toward negative infinity — conservative for credits/revenues.
    Floor,
    /// Round toward positive infinity — conservative for fees/costs.
    Ceil,
    /// Round toward zero.
    Truncate,
}

/// Exact integer division `num / den` (`den > 0`) under an explicit `RoundingMode`.
pub fn div_round_i128(num: i128, den: i128, mode: RoundingMode) -> i128 {
    assert!(den > 0, "Denominator must be positive");
    let q = num / den;
    let r = num % den;
    if r == 0 {
        return q;
    }
    match mode {
        RoundingMode::Truncate => q,
        RoundingMode::Floor => {
            if num < 0 {
                q - 1
            } else {
                q
            }
        }
        RoundingMode::Ceil => {
            if num > 0 {
                q + 1
            } else {
                q
            }
        }
        RoundingMode::HalfEven => {
            let abs_r2 = r.abs() * 2;
            if abs_r2 < den {
                q
            } else if abs_r2 > den {
                if num > 0 {
                    q + 1
                } else {
                    q - 1
                }
            } else {
                // Exact tie: round to even quotient.
                if q % 2 == 0 {
                    q
                } else if num > 0 {
                    q + 1
                } else {
                    q - 1
                }
            }
        }
    }
}

/// Scaled-integer fixed-point value at 10^-6 precision.
/// Used for prices (in major currency units), monetary amounts, and FX rates.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash, Default)]
pub struct Fixed6(pub i64);

impl Fixed6 {
    pub const ZERO: Fixed6 = Fixed6(0);
    pub const ONE: Fixed6 = Fixed6(SCALE);

    pub const fn from_micros(v: i64) -> Self {
        Fixed6(v)
    }

    pub const fn micros(self) -> i64 {
        self.0
    }

    pub const fn from_int(v: i64) -> Self {
        Fixed6(v * SCALE)
    }

    /// Construct from decimal string like "25.4350" without floating-point drift.
    pub fn parse_decimal(s: &str) -> Result<Self, String> {
        let s = s.trim();
        if s.is_empty() {
            return Err("Empty decimal string".into());
        }
        let (neg, body) = if let Some(rest) = s.strip_prefix('-') {
            (true, rest)
        } else if let Some(rest) = s.strip_prefix('+') {
            (false, rest)
        } else {
            (false, s)
        };
        let mut parts = body.split('.');
        let int_str = parts.next().unwrap_or("");
        let frac_str = parts.next().unwrap_or("");
        if parts.next().is_some() {
            return Err(format!("Invalid decimal '{s}'"));
        }
        let int_part: i128 = if int_str.is_empty() {
            0
        } else {
            int_str
                .parse::<i128>()
                .map_err(|_| format!("Invalid integer part in '{s}'"))?
        };
        let mut frac_micros: i128 = 0;
        let mut mult: i128 = SCALE_I128 / 10;
        for (i, ch) in frac_str.chars().enumerate() {
            let d = ch
                .to_digit(10)
                .ok_or_else(|| format!("Invalid digit '{ch}' in '{s}'"))? as i128;
            if i < 6 {
                frac_micros += d * mult;
                mult /= 10;
            } else if i == 6 && d >= 5 {
                // Simple half-up on 7th digit if present in input text
                frac_micros += 1;
            }
        }
        let total = int_part * SCALE_I128 + frac_micros;
        let signed = if neg { -total } else { total };
        let val = i64::try_from(signed).map_err(|_| format!("Decimal overflow in '{s}'"))?;
        Ok(Fixed6(val))
    }

    /// Convert a price quoted in minor units (e.g. GBX pence = 2543.50p) to major units (25.4350 GBP).
    pub fn from_minor_units(self, mode: RoundingMode) -> Self {
        let major = div_round_i128(self.0 as i128, 100, mode);
        Fixed6(major as i64)
    }

    /// Multiply two `Fixed6` values with explicit rounding.
    pub fn mul_fixed(self, rhs: Fixed6, mode: RoundingMode) -> Fixed6 {
        let prod = (self.0 as i128) * (rhs.0 as i128);
        Fixed6(div_round_i128(prod, SCALE_I128, mode) as i64)
    }

    /// Divide `self` by `rhs` (`rhs > 0`) with explicit rounding.
    pub fn div_fixed(self, rhs: Fixed6, mode: RoundingMode) -> Fixed6 {
        assert!(rhs.0 > 0, "Division by non-positive Fixed6");
        let num = (self.0 as i128) * SCALE_I128;
        Fixed6(div_round_i128(num, rhs.0 as i128, mode) as i64)
    }

    /// Multiply by integer share quantity (`Qty`).
    pub fn mul_qty(self, qty: i64) -> Fixed6 {
        let prod = (self.0 as i128) * (qty as i128);
        Fixed6(i64::try_from(prod).expect("Fixed6 * qty overflow"))
    }

    /// Apply basis points (e.g., 150 = 1.50 bps if scaled by 100? Here `Bps` is hundredths of a bp = 1e-6 or standard integer bps * 100).
    /// `bps_hundredths`: 100 = 1.00 bp = 0.0001 = 10^-4. So `bps_hundredths / 1_000_000` is the multiplier!
    pub fn apply_bps(self, bps: Bps, mode: RoundingMode) -> Fixed6 {
        // 1 bp = 10^-4; bps.hundredths() is 10^-6 of notional!
        let prod = (self.0 as i128) * (bps.0 as i128);
        Fixed6(div_round_i128(prod, SCALE_I128, mode) as i64)
    }

    pub fn checked_add(self, rhs: Fixed6) -> Option<Fixed6> {
        self.0.checked_add(rhs.0).map(Fixed6)
    }

    pub fn checked_sub(self, rhs: Fixed6) -> Option<Fixed6> {
        self.0.checked_sub(rhs.0).map(Fixed6)
    }

    pub fn add(self, rhs: Fixed6) -> Fixed6 {
        Fixed6(self.0 + rhs.0)
    }

    pub fn sub(self, rhs: Fixed6) -> Fixed6 {
        Fixed6(self.0 - rhs.0)
    }

    pub fn neg(self) -> Fixed6 {
        Fixed6(-self.0)
    }

    pub fn abs(self) -> Fixed6 {
        Fixed6(self.0.abs())
    }

    pub fn to_f64(self) -> f64 {
        (self.0 as f64) / (SCALE as f64)
    }
}

impl fmt::Display for Fixed6 {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let sign = if self.0 < 0 { "-" } else { "" };
        let abs = (self.0 as i128).abs();
        let whole = abs / SCALE_I128;
        let frac = abs % SCALE_I128;
        write!(f, "{sign}{whole}.{frac:06}")
    }
}

/// Basis points stored in hundredths of a basis point (1.00 bp = 100 = 10^-4, so raw unit = 10^-6).
/// This aligns exactly with `Fixed6`: multiplying by `Bps(100)` multiplies by 0.0001 (1 bp).
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash, Default)]
pub struct Bps(pub i64);

impl Bps {
    pub const ZERO: Bps = Bps(0);

    /// Create from whole basis points (e.g., `Bps::from_whole(3)` = 3.00 bps).
    pub const fn from_whole(bps: i64) -> Self {
        Bps(bps * 100)
    }

    /// Create from hundredths of a basis point (e.g., `Bps::from_hundredths(45)` = 0.45 bps).
    pub const fn from_hundredths(hundredths: i64) -> Self {
        Bps(hundredths)
    }

    /// Compute `numerator / denominator` expressed in `Bps` (hundredths of a bp).
    pub fn from_ratio(num: Fixed6, den: Fixed6, mode: RoundingMode) -> Self {
        if den.0 <= 0 {
            return Bps::ZERO;
        }
        // ratio * 10^6 = (num / den) * 10^6
        let scaled = (num.0 as i128) * SCALE_I128;
        Bps(div_round_i128(scaled, den.0 as i128, mode) as i64)
    }

    pub fn add(self, rhs: Bps) -> Bps {
        Bps(self.0 + rhs.0)
    }

    pub fn sub(self, rhs: Bps) -> Bps {
        Bps(self.0 - rhs.0)
    }

    pub fn to_bps_f64(self) -> f64 {
        (self.0 as f64) / 100.0
    }
}

impl fmt::Display for Bps {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let sign = if self.0 < 0 { "-" } else { "" };
        let abs = (self.0 as i128).abs();
        write!(f, "{sign}{}.{:02}bps", abs / 100, abs % 100)
    }
}

/// Monetary amount tagged with its currency.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Money {
    pub amount: Fixed6,
    pub currency: Currency,
}

impl Money {
    pub const fn new(amount: Fixed6, currency: Currency) -> Self {
        Self { amount, currency }
    }

    pub fn zero(currency: Currency) -> Self {
        Self {
            amount: Fixed6::ZERO,
            currency,
        }
    }

    pub fn to_major(self, mode: RoundingMode) -> Self {
        match self.currency {
            Currency::GBX => Self {
                amount: self.amount.from_minor_units(mode),
                currency: Currency::GBP,
            },
            _ => self,
        }
    }
}

/// FX rate quoting `quote_per_base` (e.g., GBP/EUR = 1.175000 means 1 GBP = 1.175 EUR)
/// with an explicit bid/ask half-spread for realistic conversion cost modeling.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct FxQuote {
    pub base: Currency,
    pub quote: Currency,
    /// Mid rate in `Fixed6` (quote units per 1 base unit).
    pub mid: Fixed6,
    /// Half-spread in `Bps` applied adversely on conversion.
    pub half_spread_bps: Bps,
    /// Timestamp (UTC nanoseconds) of this FX quote for staleness enforcement.
    pub timestamp_ns: u64,
}

impl FxQuote {
    /// Convert an amount in `from_ccy` into `to_ccy`.
    /// When `adverse_spread` is true, applies half-spread against the trader:
    /// - When paying (`is_cost = true`), rounds cost upward (more `to_ccy` required) and widens rate unfavorably.
    /// - When receiving (`is_cost = false`), rounds proceeds downward and narrows rate unfavorably.
    pub fn convert(
        &self,
        amount: Fixed6,
        from_ccy: Currency,
        to_ccy: Currency,
        apply_spread: bool,
        is_cost: bool,
    ) -> Result<Fixed6, String> {
        let from_major = from_ccy.major();
        let to_major = to_ccy.major();
        let normalized = if from_ccy == Currency::GBX {
            amount.from_minor_units(if is_cost {
                RoundingMode::Ceil
            } else {
                RoundingMode::Floor
            })
        } else {
            amount
        };

        if from_major == to_major {
            return Ok(normalized);
        }

        let round_mode = if is_cost {
            RoundingMode::Ceil
        } else {
            RoundingMode::Floor
        };

        // Effective rate adjustment:
        // If converting base -> quote: result = normalized * rate.
        //   Adverse for cost: higher rate = mid * (1 + spread)
        //   Adverse for revenue: lower rate = mid * (1 - spread)
        // If converting quote -> base: result = normalized / rate.
        //   Adverse for cost: lower rate = mid * (1 - spread) -> higher result
        //   Adverse for revenue: higher rate = mid * (1 + spread) -> lower result
        let spread_delta = if apply_spread {
            self.mid.apply_bps(self.half_spread_bps, RoundingMode::Ceil)
        } else {
            Fixed6::ZERO
        };

        if from_major == self.base && to_major == self.quote {
            let eff_rate = if is_cost {
                self.mid.add(spread_delta)
            } else {
                self.mid.sub(spread_delta)
            };
            Ok(normalized.mul_fixed(eff_rate, round_mode))
        } else if from_major == self.quote && to_major == self.base {
            let eff_rate = if is_cost {
                self.mid.sub(spread_delta)
            } else {
                self.mid.add(spread_delta)
            };
            if eff_rate.0 <= 0 {
                return Err("Non-positive effective FX rate".into());
            }
            Ok(normalized.div_fixed(eff_rate, round_mode))
        } else {
            Err(format!(
                "FX quote {}/{} cannot convert {} -> {}",
                self.base, self.quote, from_major, to_major
            ))
        }
    }
}

/// Convenience helper for integer share quantities.
pub type Qty = i64;

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn decimal_parsing_and_rounding() {
        let p = Fixed6::parse_decimal("25.4350").unwrap();
        assert_eq!(p.micros(), 25_435_000);
        assert_eq!(format!("{p}"), "25.435000");

        let neg = Fixed6::parse_decimal("-0.0025").unwrap();
        assert_eq!(neg.micros(), -2_500);
        assert_eq!(format!("{neg}"), "-0.002500");

        // Half-even tie breaking: 2.5 -> 2, 3.5 -> 4
        assert_eq!(div_round_i128(5, 2, RoundingMode::HalfEven), 2);
        assert_eq!(div_round_i128(7, 2, RoundingMode::HalfEven), 4);
        assert_eq!(div_round_i128(-5, 2, RoundingMode::HalfEven), -2);
        assert_eq!(div_round_i128(-7, 2, RoundingMode::HalfEven), -4);
    }

    #[test]
    fn gbx_to_gbp_and_fx_conversion_with_spread() {
        // 2540.00 GBX = 25.40 GBP
        let gbx_price = Fixed6::parse_decimal("2540.00").unwrap();
        let fx = FxQuote {
            base: Currency::GBP,
            quote: Currency::EUR,
            mid: Fixed6::parse_decimal("1.175000").unwrap(),
            half_spread_bps: Bps::from_whole(2), // 2 bps
            timestamp_ns: 1_000,
        };
        let eur_mid = fx
            .convert(gbx_price, Currency::GBX, Currency::EUR, false, false)
            .unwrap();
        // 25.40 * 1.175 = 29.845 EUR
        assert_eq!(eur_mid, Fixed6::parse_decimal("29.845000").unwrap());

        let eur_cost = fx
            .convert(gbx_price, Currency::GBX, Currency::EUR, true, true)
            .unwrap();
        let eur_proceeds = fx
            .convert(gbx_price, Currency::GBX, Currency::EUR, true, false)
            .unwrap();
        assert!(eur_cost > eur_mid);
        assert!(eur_proceeds < eur_mid);
    }
}
