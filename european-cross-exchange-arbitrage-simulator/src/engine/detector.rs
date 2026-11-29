//! Cross-venue opportunity detector calculating headline vs executable net spread
//! from L2 depth, venue fees, FX spread, and cross-venue settlement costs,
//! while enforcing book validity and quote/FX staleness checks.

use crate::domain::book::{OrderBook, Side};
use crate::domain::instrument::{BookKey, InstrumentRegistry, Isin, Mic};
use crate::domain::money::{Bps, Currency, Fixed6, FxQuote, Qty, RoundingMode};
use std::collections::HashMap;

#[derive(Debug, Clone)]
pub struct DetectorConfig {
    /// Target clip size in shares per arbitrage attempt.
    pub target_qty: Qty,
    /// Minimum executable quantity to attempt a trade.
    pub min_qty: Qty,
    /// Minimum executable net spread (in Bps) required after all costs.
    pub min_net_spread_bps: Bps,
    /// Minimum executable net profit in reporting currency (EUR).
    pub min_net_profit_eur: Fixed6,
    /// Maximum allowed age of venue market data quotes relative to simulator clock.
    pub max_quote_age_ns: u64,
    /// Maximum allowed age of FX quotes relative to simulator clock.
    pub max_fx_age_ns: u64,
    /// Reporting / base accounting currency (EUR).
    pub reporting_currency: Currency,
}

/// Complete pre-trade valuation of a candidate cross-venue opportunity.
#[derive(Debug, Clone)]
pub struct Opportunity {
    pub isin: Isin,
    pub buy_mic: Mic,
    pub sell_mic: Mic,
    pub qty: Qty,
    /// Worst ask price walked on the buy venue (used as IOC limit price).
    pub buy_limit_local: Fixed6,
    /// Worst bid price walked on the sell venue (used as IOC limit price).
    pub sell_limit_local: Fixed6,
    /// Estimated VWAP on buy venue in local quote currency.
    pub buy_vwap_local: Fixed6,
    /// Estimated VWAP on sell venue in local quote currency.
    pub sell_vwap_local: Fixed6,
    pub buy_currency: Currency,
    pub sell_currency: Currency,
    /// Observed touch queue size on buy & sell legs when signal was generated.
    pub buy_touch_qty: Qty,
    pub sell_touch_qty: Qty,
    /// Gross headline PnL (EUR) using mid FX and ignoring fees, FX spread & settlement.
    pub gross_pnl_eur: Fixed6,
    /// Gross headline spread in Bps relative to buy notional.
    pub gross_spread_bps: Bps,
    /// Venue maker/taker + buy tax + settlement + clearing fees (EUR).
    pub buy_fees_eur: Fixed6,
    pub sell_fees_eur: Fixed6,
    /// FX conversion half-spread cost across both legs (EUR).
    pub fx_spread_cost_eur: Fixed6,
    /// Executable net PnL after all costs (EUR).
    pub net_pnl_eur: Fixed6,
    /// Executable net spread in Bps relative to buy notional.
    pub net_spread_bps: Bps,
    pub buy_notional_eur: Fixed6,
    pub sell_notional_eur: Fixed6,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum DetectionRejection {
    BookInvalid { mic: Mic },
    QuoteStale { mic: Mic, age_ns: u64 },
    FxMissingOrStale { pair: String },
    InsufficientDepth { available_qty: Qty },
    PositiveHeadlineNegativeNet {
        gross_pnl_eur: Fixed6,
        net_pnl_eur: Fixed6,
        gross_spread_bps: Bps,
        net_spread_bps: Bps,
    },
    BelowThreshold { net_pnl_eur: Fixed6, net_spread_bps: Bps },
    NoHeadlineDiscrepancy,
}

#[derive(Debug, Clone)]
pub enum DetectionOutcome {
    Executable(Opportunity),
    Rejected(DetectionRejection),
}

pub struct OpportunityDetector {
    pub config: DetectorConfig,
}

impl OpportunityDetector {
    pub fn new(config: DetectorConfig) -> Self {
        Self { config }
    }

    /// Evaluate a single directed pair `(buy_mic -> sell_mic)` for `isin`.
    pub fn evaluate_pair(
        &self,
        now_ns: u64,
        isin: &Isin,
        buy_mic: &Mic,
        sell_mic: &Mic,
        books: &HashMap<BookKey, OrderBook>,
        registry: &InstrumentRegistry,
        fx_quotes: &HashMap<(Currency, Currency), FxQuote>,
    ) -> DetectionOutcome {
        let buy_key = BookKey::new(isin.clone(), buy_mic.clone());
        let sell_key = BookKey::new(isin.clone(), sell_mic.clone());

        let (Some(buy_book), Some(sell_book)) = (books.get(&buy_key), books.get(&sell_key)) else {
            return DetectionOutcome::Rejected(DetectionRejection::BookInvalid {
                mic: buy_mic.clone(),
            });
        };

        if !buy_book.is_valid() {
            return DetectionOutcome::Rejected(DetectionRejection::BookInvalid {
                mic: buy_mic.clone(),
            });
        }
        if !sell_book.is_valid() {
            return DetectionOutcome::Rejected(DetectionRejection::BookInvalid {
                mic: sell_mic.clone(),
            });
        }

        if buy_book.is_stale(now_ns, self.config.max_quote_age_ns) {
            return DetectionOutcome::Rejected(DetectionRejection::QuoteStale {
                mic: buy_mic.clone(),
                age_ns: now_ns.saturating_sub(buy_book.last_exchange_ts_ns()),
            });
        }
        if sell_book.is_stale(now_ns, self.config.max_quote_age_ns) {
            return DetectionOutcome::Rejected(DetectionRejection::QuoteStale {
                mic: sell_mic.clone(),
                age_ns: now_ns.saturating_sub(sell_book.last_exchange_ts_ns()),
            });
        }

        let (Some(buy_listing), Some(sell_listing)) =
            (registry.listing(&buy_key), registry.listing(&sell_key))
        else {
            return DetectionOutcome::Rejected(DetectionRejection::BookInvalid {
                mic: buy_mic.clone(),
            });
        };

        let (Some(buy_fees_sched), Some(sell_fees_sched)) = (
            registry.fee_schedule(buy_mic),
            registry.fee_schedule(sell_mic),
        ) else {
            return DetectionOutcome::Rejected(DetectionRejection::BookInvalid {
                mic: buy_mic.clone(),
            });
        };

        // Determine feasible executable quantity from available depth on both venues.
        let Some(probe_buy) = buy_book.walk_depth(Side::Ask, self.config.target_qty) else {
            return DetectionOutcome::Rejected(DetectionRejection::InsufficientDepth {
                available_qty: 0,
            });
        };
        let Some(probe_sell) = sell_book.walk_depth(Side::Bid, self.config.target_qty) else {
            return DetectionOutcome::Rejected(DetectionRejection::InsufficientDepth {
                available_qty: 0,
            });
        };

        let lot = buy_listing.lot_size.max(sell_listing.lot_size).max(1);
        let common_qty = (probe_buy.filled_qty.min(probe_sell.filled_qty) / lot) * lot;
        if common_qty < self.config.min_qty {
            return DetectionOutcome::Rejected(DetectionRejection::InsufficientDepth {
                available_qty: common_qty,
            });
        }

        // Re-walk exact common_qty so VWAP and worst_price match the exact clip size.
        let buy_walk = match buy_book.walk_depth(Side::Ask, common_qty) {
            Some(w) if w.filled_qty == common_qty => w,
            _ => {
                return DetectionOutcome::Rejected(DetectionRejection::InsufficientDepth {
                    available_qty: 0,
                })
            }
        };
        let sell_walk = match sell_book.walk_depth(Side::Bid, common_qty) {
            Some(w) if w.filled_qty == common_qty => w,
            _ => {
                return DetectionOutcome::Rejected(DetectionRejection::InsufficientDepth {
                    available_qty: 0,
                })
            }
        };

        // Convert notionals to reporting currency (both mid-FX for headline and spread-adjusted FX for net).
        let rep = self.config.reporting_currency;
        let (buy_notional_mid, buy_notional_adj) = match convert_with_staleness(
            buy_walk.total_notional,
            buy_listing.quote_currency,
            rep,
            true,
            now_ns,
            self.config.max_fx_age_ns,
            fx_quotes,
        ) {
            Ok(pair) => pair,
            Err(pair_name) => {
                return DetectionOutcome::Rejected(DetectionRejection::FxMissingOrStale {
                    pair: pair_name,
                });
            }
        };
        let (sell_notional_mid, sell_notional_adj) = match convert_with_staleness(
            sell_walk.total_notional,
            sell_listing.quote_currency,
            rep,
            false,
            now_ns,
            self.config.max_fx_age_ns,
            fx_quotes,
        ) {
            Ok(pair) => pair,
            Err(pair_name) => {
                return DetectionOutcome::Rejected(DetectionRejection::FxMissingOrStale {
                    pair: pair_name,
                });
            }
        };

        let gross_pnl_eur = sell_notional_mid.sub(buy_notional_mid);
        if gross_pnl_eur.micros() <= 0 {
            return DetectionOutcome::Rejected(DetectionRejection::NoHeadlineDiscrepancy);
        }

        let gross_spread_bps =
            Bps::from_ratio(gross_pnl_eur, buy_notional_mid, RoundingMode::HalfEven);

        // FX spread cost = adverse shift from mid on buy + sell legs.
        let fx_spread_cost_eur = buy_notional_adj
            .sub(buy_notional_mid)
            .add(sell_notional_mid.sub(sell_notional_adj));

        // Explicit venue fees (taker + buy tax + settlement + fixed clearing).
        let buy_fees_eur = buy_fees_sched.execution_cost_eur(buy_notional_adj, true, true);
        let sell_fees_eur = sell_fees_sched.execution_cost_eur(sell_notional_adj, false, true);

        let net_pnl_eur = sell_notional_adj
            .sub(buy_notional_adj)
            .sub(buy_fees_eur)
            .sub(sell_fees_eur);
        let net_spread_bps =
            Bps::from_ratio(net_pnl_eur, buy_notional_adj, RoundingMode::Floor);

        if net_pnl_eur.micros() <= 0 {
            return DetectionOutcome::Rejected(DetectionRejection::PositiveHeadlineNegativeNet {
                gross_pnl_eur,
                net_pnl_eur,
                gross_spread_bps,
                net_spread_bps,
            });
        }

        if net_pnl_eur < self.config.min_net_profit_eur
            || net_spread_bps < self.config.min_net_spread_bps
        {
            return DetectionOutcome::Rejected(DetectionRejection::BelowThreshold {
                net_pnl_eur,
                net_spread_bps,
            });
        }

        let buy_touch_qty = buy_book.best_ask().map(|l| l.qty).unwrap_or(0);
        let sell_touch_qty = sell_book.best_bid().map(|l| l.qty).unwrap_or(0);

        DetectionOutcome::Executable(Opportunity {
            isin: isin.clone(),
            buy_mic: buy_mic.clone(),
            sell_mic: sell_mic.clone(),
            qty: common_qty,
            buy_limit_local: buy_walk.worst_price,
            sell_limit_local: sell_walk.worst_price,
            buy_vwap_local: buy_walk.vwap,
            sell_vwap_local: sell_walk.vwap,
            buy_currency: buy_listing.quote_currency,
            sell_currency: sell_listing.quote_currency,
            buy_touch_qty,
            sell_touch_qty,
            gross_pnl_eur,
            gross_spread_bps,
            buy_fees_eur,
            sell_fees_eur,
            fx_spread_cost_eur,
            net_pnl_eur,
            net_spread_bps,
            buy_notional_eur: buy_notional_adj,
            sell_notional_eur: sell_notional_adj,
        })
    }

    /// Scan all venue pairs for `isin`, returning the best executable opportunity and all rejections.
    pub fn scan_isin(
        &self,
        now_ns: u64,
        isin: &Isin,
        books: &HashMap<BookKey, OrderBook>,
        registry: &InstrumentRegistry,
        fx_quotes: &HashMap<(Currency, Currency), FxQuote>,
    ) -> (Option<Opportunity>, Vec<DetectionRejection>) {
        let venues = registry.venues_for_isin(isin);
        let mut best: Option<Opportunity> = None;
        let mut rejections = Vec::new();

        for buy_mic in venues {
            for sell_mic in venues {
                if buy_mic == sell_mic {
                    continue;
                }
                match self.evaluate_pair(now_ns, isin, buy_mic, sell_mic, books, registry, fx_quotes)
                {
                    DetectionOutcome::Executable(opp) => {
                        let replace = match &best {
                            None => true,
                            Some(curr) => opp.net_pnl_eur > curr.net_pnl_eur,
                        };
                        if replace {
                            best = Some(opp);
                        }
                    }
                    DetectionOutcome::Rejected(rej) => rejections.push(rej),
                }
            }
        }
        (best, rejections)
    }
}

/// Convert `amount` in `from_ccy` to `to_ccy`, returning `(mid_converted, spread_adjusted_converted)`.
pub fn convert_with_staleness(
    amount: Fixed6,
    from_ccy: Currency,
    to_ccy: Currency,
    is_cost: bool,
    now_ns: u64,
    max_fx_age_ns: u64,
    fx_quotes: &HashMap<(Currency, Currency), FxQuote>,
) -> Result<(Fixed6, Fixed6), String> {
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
        return Ok((normalized, normalized));
    }

    let quote = fx_quotes
        .get(&(from_major, to_major))
        .or_else(|| fx_quotes.get(&(to_major, from_major)))
        .ok_or_else(|| format!("{from_major}/{to_major}"))?;

    if now_ns.saturating_sub(quote.timestamp_ns) > max_fx_age_ns {
        return Err(format!("{from_major}/{to_major} (stale)"));
    }

    let mid = quote.convert(amount, from_ccy, to_ccy, false, is_cost)?;
    let adj = quote.convert(amount, from_ccy, to_ccy, true, is_cost)?;
    Ok((mid, adj))
}
