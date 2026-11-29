use crate::domain::book::Side;
use crate::domain::instrument::Instrument;
use crate::domain::money::{Bps, Currency, Fixed6, FxBook, FxSide, RoundingMode};
use crate::domain::venue::{VenueCapability, VenueId};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct CostConfig {
    pub max_fx_staleness_us: u64,
    /// Adverse-selection / latency risk penalty expressed in bps per millisecond of one-way latency.
    pub latency_penalty_bps_per_ms: Bps,
}

impl Default for CostConfig {
    fn default() -> Self {
        Self {
            max_fx_staleness_us: 5_000_000, // 5 seconds
            latency_penalty_bps_per_ms: Bps::from_hundredths(25), // 0.25 bps / ms
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct NetLevelQuote {
    pub venue: VenueId,
    pub level_idx: usize,
    pub local_price: Fixed6,
    pub quote_ccy: Currency,
    pub available_qty: u64,
    pub gross_price_rep: Fixed6,
    pub variable_fee_per_unit_rep: Fixed6,
    pub fixed_ticket_fee_rep: Fixed6,
    pub latency_penalty_per_unit_rep: Fixed6,
    /// Effective all-in net price per unit in reporting currency (including amortized ticket fee and latency penalty).
    /// Lower is better for Buy; higher is better for Sell.
    pub all_in_net_price_rep: Fixed6,
    pub effective_fx_rate: Fixed6,
    pub one_way_latency_us: u64,
}

#[derive(Debug, Clone, Copy)]
pub struct CostModel {
    pub config: CostConfig,
}

impl CostModel {
    pub fn new(config: CostConfig) -> Self {
        Self { config }
    }

    /// Evaluate a single venue L2 level into an all-in net price in `reporting_ccy`.
    /// `eval_qty` is the representative quantity over which the venue's fixed ticket fee is amortized.
    #[allow(clippy::too_many_arguments)]
    pub fn evaluate_level(
        &self,
        instrument: &Instrument,
        venue: &VenueCapability,
        quote_ccy: Currency,
        reporting_ccy: Currency,
        side: Side,
        level_idx: usize,
        local_price: Fixed6,
        available_qty: u64,
        eval_qty: u64,
        fx_book: &FxBook,
        now_ns: u64,
    ) -> Result<NetLevelQuote, String> {
        let fx_side = match side {
            Side::Buy => FxSide::ConservativeCost,
            Side::Sell => FxSide::ConservativeProceeds,
        };
        let (gross_price_rep, effective_fx_rate) = fx_book.convert(
            local_price,
            quote_ccy,
            reporting_ccy,
            fx_side,
            now_ns,
            self.config.max_fx_staleness_us,
        )?;

        let mut total_bps = venue.fee_schedule.total_variable_taker_bps();
        if side == Side::Buy && !venue.stamp_duty_exempt {
            total_bps = Bps(total_bps.0 + instrument.buy_tax_bps.0);
        }

        // Fees always worsen execution price -> round up (Ceil) conservatively.
        let variable_fee_per_unit_rep = gross_price_rep.mul_bps(total_bps, RoundingMode::Ceil);

        // Convert fixed ticket fee into reporting currency conservatively.
        let (fixed_ticket_fee_rep, _) = if venue.fee_schedule.fixed_ticket_fee.0 > 0 {
            fx_book.convert(
                venue.fee_schedule.fixed_ticket_fee,
                venue.fee_schedule.fee_ccy,
                reporting_ccy,
                FxSide::ConservativeCost,
                now_ns,
                self.config.max_fx_staleness_us,
            )?
        } else {
            (Fixed6::ZERO, Fixed6::ONE)
        };

        let denom_qty = eval_qty.max(1);
        let amortized_ticket_per_unit =
            fixed_ticket_fee_rep.div_qty(denom_qty, RoundingMode::Ceil)?;

        // Latency penalty: (one_way_latency_us / 1000) * latency_penalty_bps_per_ms
        // In ppm: latency_penalty_bps_per_ms.ppm() * one_way_latency_us / 1_000
        let latency_ppm = ((self.config.latency_penalty_bps_per_ms.ppm() as i128)
            * (venue.one_way_latency_us as i128)
            + 999)
            / 1_000;
        let latency_penalty_per_unit_rep =
            gross_price_rep.mul_bps(Bps(latency_ppm as i64), RoundingMode::Ceil);

        let total_cost_per_unit = variable_fee_per_unit_rep
            .saturating_add(amortized_ticket_per_unit)
            .saturating_add(latency_penalty_per_unit_rep);

        let all_in_net_price_rep = match side {
            Side::Buy => gross_price_rep.saturating_add(total_cost_per_unit),
            Side::Sell => gross_price_rep.saturating_sub(total_cost_per_unit),
        };

        Ok(NetLevelQuote {
            venue: venue.venue_id.clone(),
            level_idx,
            local_price,
            quote_ccy,
            available_qty,
            gross_price_rep,
            variable_fee_per_unit_rep,
            fixed_ticket_fee_rep,
            latency_penalty_per_unit_rep,
            all_in_net_price_rep,
            effective_fx_rate,
            one_way_latency_us: venue.one_way_latency_us,
        })
    }

    /// Compute exact realized fill economics in reporting currency.
    /// `include_ticket_fee` should be `true` only on the first fill of a child order.
    #[allow(clippy::too_many_arguments)]
    pub fn compute_fill_economics(
        &self,
        instrument: &Instrument,
        venue: &VenueCapability,
        quote_ccy: Currency,
        reporting_ccy: Currency,
        side: Side,
        fill_price_local: Fixed6,
        fill_qty: u64,
        include_ticket_fee: bool,
        fx_book: &FxBook,
        now_ns: u64,
    ) -> Result<(Fixed6, Fixed6), String> {
        let fx_side = match side {
            Side::Buy => FxSide::ConservativeCost,
            Side::Sell => FxSide::ConservativeProceeds,
        };
        let gross_local = fill_price_local.mul_qty(fill_qty);
        let (gross_rep, _) = fx_book.convert(
            gross_local,
            quote_ccy,
            reporting_ccy,
            fx_side,
            now_ns,
            self.config.max_fx_staleness_us,
        )?;

        let mut total_bps = venue.fee_schedule.total_variable_taker_bps();
        if side == Side::Buy && !venue.stamp_duty_exempt {
            total_bps = Bps(total_bps.0 + instrument.buy_tax_bps.0);
        }
        let var_fee_rep = gross_rep.mul_bps(total_bps, RoundingMode::Ceil);

        let ticket_fee_rep = if include_ticket_fee && venue.fee_schedule.fixed_ticket_fee.0 > 0 {
            fx_book
                .convert(
                    venue.fee_schedule.fixed_ticket_fee,
                    venue.fee_schedule.fee_ccy,
                    reporting_ccy,
                    FxSide::ConservativeCost,
                    now_ns,
                    self.config.max_fx_staleness_us,
                )?
                .0
        } else {
            Fixed6::ZERO
        };

        Ok((gross_rep, var_fee_rep.saturating_add(ticket_fee_rep)))
    }
}
