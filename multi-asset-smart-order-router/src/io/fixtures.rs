use std::fs;
use std::path::Path;

use crate::domain::book::{PriceLevel, Side};
use crate::domain::events::{EventPayload, ScheduledEvent};
use crate::domain::instrument::{AssetClass, Instrument, InstrumentId, InstrumentRegistry};
use crate::domain::money::{Bps, Currency, Fixed6, FxQuote};
use crate::domain::order::ParentOrder;
use crate::domain::venue::{
    OrderType, VenueCapability, VenueFeeSchedule, VenueId, VenueRegistry, VenueStatus,
};
use crate::engine::cost::CostConfig;
use crate::engine::metrics::{BaselineComparison, ParentExecutionSummary, SimulationOutput};
use crate::engine::risk::RiskConfig;
use crate::engine::simulator::{FaultInjection, SimConfig};
use crate::io::json::{JsonValue, escape_json_str, parse_json};

pub fn load_sim_config(path: &Path) -> Result<SimConfig, String> {
    let raw = fs::read_to_string(path)
        .map_err(|e| format!("failed to read config {}: {e}", path.display()))?;
    let val = parse_json(&raw)?;
    let config_version = val
        .get("config_version")
        .and_then(|v| v.as_str())
        .unwrap_or("1.0.0-offline-sim")
        .to_string();
    let seed = val.get("seed").and_then(|v| v.as_u64()).unwrap_or(42);

    let cost_obj = val.get("cost_model");
    let cost_config = CostConfig {
        max_fx_staleness_us: cost_obj
            .and_then(|o| o.get("max_fx_staleness_us"))
            .and_then(|v| v.as_u64())
            .unwrap_or(5_000_000),
        latency_penalty_bps_per_ms: Bps::from_hundredths(
            cost_obj
                .and_then(|o| o.get("latency_penalty_hundredths_bps_per_ms"))
                .and_then(|v| v.as_i64())
                .unwrap_or(25),
        ),
    };

    let risk_obj = val.get("risk_controls");
    let risk_config = RiskConfig {
        max_book_staleness_us: risk_obj
            .and_then(|o| o.get("max_book_staleness_us"))
            .and_then(|v| v.as_u64())
            .unwrap_or(2_000_000),
        max_fx_staleness_us: cost_config.max_fx_staleness_us,
        max_parent_notional_rep: risk_obj
            .and_then(|o| o.get("max_parent_notional_rep"))
            .and_then(|v| v.as_str())
            .and_then(|s| Fixed6::parse_exact(s).ok())
            .unwrap_or_else(|| Fixed6::from_int(25_000_000)),
        max_child_notional_rep: risk_obj
            .and_then(|o| o.get("max_child_notional_rep"))
            .and_then(|v| v.as_str())
            .and_then(|s| Fixed6::parse_exact(s).ok())
            .unwrap_or_else(|| Fixed6::from_int(10_000_000)),
        price_collar_bps: Bps::from_bps(
            risk_obj
                .and_then(|o| o.get("price_collar_bps"))
                .and_then(|v| v.as_i64())
                .unwrap_or(500),
        ),
        max_consecutive_rejects: risk_obj
            .and_then(|o| o.get("max_consecutive_rejects"))
            .and_then(|v| v.as_u64())
            .unwrap_or(3) as u32,
        max_consecutive_timeouts: risk_obj
            .and_then(|o| o.get("max_consecutive_timeouts"))
            .and_then(|v| v.as_u64())
            .unwrap_or(1) as u32,
        max_re_route_waves: risk_obj
            .and_then(|o| o.get("max_re_route_waves"))
            .and_then(|v| v.as_u64())
            .unwrap_or(4) as u32,
        ack_timeout_us: risk_obj
            .and_then(|o| o.get("ack_timeout_us"))
            .and_then(|v| v.as_u64())
            .unwrap_or(50_000),
    };

    Ok(SimConfig {
        config_version,
        seed,
        cost_config,
        risk_config,
        fault_injection: FaultInjection::default(),
    })
}

pub fn load_venues(path: &Path) -> Result<VenueRegistry, String> {
    let raw = fs::read_to_string(path)
        .map_err(|e| format!("failed to read venues {}: {e}", path.display()))?;
    let val = parse_json(&raw)?;
    let arr = val
        .as_array()
        .ok_or_else(|| "venues.json must be a JSON array".to_string())?;
    let mut reg = VenueRegistry::new();
    for item in arr {
        let vid = VenueId::new(req_str(item, "venue_id")?);
        let name = req_str(item, "name")?.to_string();
        let supported_assets = item
            .get("supported_assets")
            .and_then(|v| v.as_array())
            .ok_or("missing supported_assets")?
            .iter()
            .map(|x| AssetClass::parse(x.as_str().unwrap_or("")))
            .collect::<Result<Vec<_>, _>>()?;
        let supported_order_types = item
            .get("supported_order_types")
            .and_then(|v| v.as_array())
            .ok_or("missing supported_order_types")?
            .iter()
            .map(|x| OrderType::parse(x.as_str().unwrap_or("")))
            .collect::<Result<Vec<_>, _>>()?;
        let status = VenueStatus::parse(
            item.get("initial_status")
                .and_then(|v| v.as_str())
                .unwrap_or("OPEN"),
        )?;
        let fee_obj = item.get("fee_schedule").ok_or("missing fee_schedule")?;
        let fee_schedule = VenueFeeSchedule {
            taker_fee_bps: Bps::from_hundredths(req_i64(fee_obj, "taker_hundredths_bps")?),
            maker_fee_bps: Bps::from_hundredths(req_i64(fee_obj, "maker_hundredths_bps")?),
            clearing_fee_bps: Bps::from_hundredths(req_i64(fee_obj, "clearing_hundredths_bps")?),
            fixed_ticket_fee: Fixed6::parse_exact(req_str(fee_obj, "fixed_ticket_fee")?)?,
            fee_ccy: Currency::parse(req_str(fee_obj, "fee_ccy")?)?,
        };
        let quote_ccy_override = match item.get("quote_ccy_override").and_then(|v| v.as_str()) {
            Some(s) if !s.is_empty() => Some(Currency::parse(s)?),
            _ => None,
        };
        let cap = VenueCapability {
            venue_id: vid,
            name,
            supported_assets,
            supported_order_types,
            one_way_latency_us: req_u64(item, "one_way_latency_us")?,
            jitter_us: req_u64(item, "jitter_us")?,
            max_participation_bps: Bps::from_bps(req_i64(item, "max_participation_bps")?),
            allows_short_sell: item
                .get("allows_short_sell")
                .and_then(|v| v.as_bool())
                .unwrap_or(true),
            min_child_notional: Fixed6::parse_exact(req_str(item, "min_child_notional")?)?,
            fee_schedule,
            quote_ccy_override,
            stamp_duty_exempt: item
                .get("stamp_duty_exempt")
                .and_then(|v| v.as_bool())
                .unwrap_or(true),
        };
        reg.register(cap, status);
    }
    Ok(reg)
}

pub fn load_instruments(path: &Path) -> Result<InstrumentRegistry, String> {
    let raw = fs::read_to_string(path)
        .map_err(|e| format!("failed to read instruments {}: {e}", path.display()))?;
    let val = parse_json(&raw)?;
    let arr = val
        .as_array()
        .ok_or_else(|| "instruments.json must be a JSON array".to_string())?;
    let mut reg = InstrumentRegistry::new();
    for item in arr {
        let eligible_venues = item
            .get("eligible_venues")
            .and_then(|v| v.as_array())
            .ok_or("missing eligible_venues")?
            .iter()
            .map(|x| VenueId::new(x.as_str().unwrap_or("")))
            .collect();
        let inst = Instrument {
            id: InstrumentId::new(req_str(item, "id")?),
            isin: req_str(item, "isin")?.to_string(),
            asset_class: AssetClass::parse(req_str(item, "asset_class")?)?,
            default_quote_ccy: Currency::parse(req_str(item, "default_quote_ccy")?)?,
            settlement_ccy: Currency::parse(req_str(item, "settlement_ccy")?)?,
            tick_size: Fixed6::parse_exact(req_str(item, "tick_size")?)?,
            lot_size: req_u64(item, "lot_size")?,
            min_order_qty: req_u64(item, "min_order_qty")?,
            min_notional: Fixed6::parse_exact(req_str(item, "min_notional")?)?,
            buy_tax_bps: Bps::from_bps(req_i64(item, "buy_tax_bps")?),
            primary_venue: VenueId::new(req_str(item, "primary_venue")?),
            eligible_venues,
        };
        reg.register(inst);
    }
    Ok(reg)
}

pub fn load_scenario_events(path: &Path) -> Result<Vec<ScheduledEvent>, String> {
    let raw = fs::read_to_string(path)
        .map_err(|e| format!("failed to read events {}: {e}", path.display()))?;
    let mut events = Vec::new();
    for (line_idx, line) in raw.lines().enumerate() {
        let trimmed = line.trim();
        if trimmed.is_empty() || trimmed.starts_with('#') {
            continue;
        }
        let val = parse_json(trimmed)
            .map_err(|e| format!("line {} JSON error: {e}", line_idx + 1))?;
        let ts = req_u64(&val, "timestamp_ns")?;
        let kind = req_str(&val, "type")?;
        let payload = match kind {
            "FX_UPDATE" => EventPayload::FxUpdate {
                quote: FxQuote {
                    base: Currency::parse(req_str(&val, "base")?)?,
                    quote: Currency::parse(req_str(&val, "quote")?)?,
                    bid: Fixed6::parse_exact(req_str(&val, "bid")?)?,
                    ask: Fixed6::parse_exact(req_str(&val, "ask")?)?,
                    timestamp_ns: ts,
                },
            },
            "BOOK_SNAPSHOT" => EventPayload::BookSnapshot {
                venue: VenueId::new(req_str(&val, "venue")?),
                instrument: InstrumentId::new(req_str(&val, "instrument")?),
                seq: req_u64(&val, "seq")?,
                bids: parse_levels(val.get("bids"))?,
                asks: parse_levels(val.get("asks"))?,
            },
            "BOOK_DELTA" => EventPayload::BookDelta {
                venue: VenueId::new(req_str(&val, "venue")?),
                instrument: InstrumentId::new(req_str(&val, "instrument")?),
                seq: req_u64(&val, "seq")?,
                side: Side::parse(req_str(&val, "side")?)?,
                price: Fixed6::parse_exact(req_str(&val, "price")?)?,
                qty: req_u64(&val, "qty")?,
            },
            "VENUE_STATUS" => EventPayload::VenueStatusChange {
                venue: VenueId::new(req_str(&val, "venue")?),
                status: VenueStatus::parse(req_str(&val, "status")?)?,
                reason: val
                    .get("reason")
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .to_string(),
            },
            "PARENT_ORDER" => {
                let limit_price = match val.get("limit_price").and_then(|v| v.as_str()) {
                    Some(s) if !s.is_empty() => Some(Fixed6::parse_exact(s)?),
                    _ => None,
                };
                EventPayload::ParentOrderSubmit {
                    order: ParentOrder {
                        parent_id: req_str(&val, "parent_id")?.to_string(),
                        correlation_id: req_str(&val, "correlation_id")?.to_string(),
                        instrument: InstrumentId::new(req_str(&val, "instrument")?),
                        side: Side::parse(req_str(&val, "side")?)?,
                        target_qty: req_u64(&val, "target_qty")?,
                        limit_price,
                        reporting_ccy: Currency::parse(req_str(&val, "reporting_ccy")?)?,
                        order_type: OrderType::parse(req_str(&val, "order_type")?)?,
                        is_short_sell: val
                            .get("is_short_sell")
                            .and_then(|v| v.as_bool())
                            .unwrap_or(false),
                        created_ns: ts,
                        max_participation_bps: val
                            .get("max_participation_bps")
                            .and_then(|v| v.as_i64())
                            .map(Bps::from_bps),
                    },
                }
            }
            other => return Err(format!("unknown event type '{other}' at line {}", line_idx + 1)),
        };

        events.push(ScheduledEvent {
            timestamp_ns: ts,
            seq_id: line_idx as u64,
            payload,
        });
    }
    Ok(events)
}

fn parse_levels(val: Option<&JsonValue>) -> Result<Vec<PriceLevel>, String> {
    let arr = val
        .and_then(|v| v.as_array())
        .ok_or_else(|| "missing price levels array".to_string())?;
    let mut out = Vec::with_capacity(arr.len());
    for lvl in arr {
        let price = Fixed6::parse_exact(req_str(lvl, "price")?)?;
        let qty = req_u64(lvl, "qty")?;
        out.push(PriceLevel { price, qty });
    }
    Ok(out)
}

fn req_str<'a>(obj: &'a JsonValue, key: &str) -> Result<&'a str, String> {
    obj.get(key)
        .and_then(|v| v.as_str())
        .ok_or_else(|| format!("missing string field '{key}'"))
}

fn req_u64(obj: &JsonValue, key: &str) -> Result<u64, String> {
    obj.get(key)
        .and_then(|v| v.as_u64())
        .ok_or_else(|| format!("missing u64 field '{key}'"))
}

fn req_i64(obj: &JsonValue, key: &str) -> Result<i64, String> {
    obj.get(key)
        .and_then(|v| v.as_i64())
        .ok_or_else(|| format!("missing i64 field '{key}'"))
}

/// Build the default in-memory multi-asset benchmark universe (also used by `bench` and tests).
pub fn build_default_universe() -> (InstrumentRegistry, VenueRegistry) {
    let mut venues = VenueRegistry::new();

    // UK & EU Equity Lit Venues
    venues.register(
        VenueCapability {
            venue_id: VenueId::new("XLON"),
            name: "London Stock Exchange (SETS)".to_string(),
            supported_assets: vec![AssetClass::UkEquity, AssetClass::GovtBond],
            supported_order_types: vec![OrderType::Limit, OrderType::Ioc, OrderType::Fok],
            one_way_latency_us: 420,
            jitter_us: 35,
            max_participation_bps: Bps::from_bps(10_000),
            allows_short_sell: true,
            min_child_notional: Fixed6::from_int(100),
            fee_schedule: VenueFeeSchedule {
                taker_fee_bps: Bps::from_hundredths(45), // 0.45 bps
                maker_fee_bps: Bps::from_hundredths(0),
                clearing_fee_bps: Bps::from_hundredths(10), // 0.10 bps
                fixed_ticket_fee: Fixed6::parse_exact("0.50").unwrap(),
                fee_ccy: Currency::GBP,
            },
            quote_ccy_override: None,
            stamp_duty_exempt: true,
        },
        VenueStatus::Open,
    );

    venues.register(
        VenueCapability {
            venue_id: VenueId::new("CHIX"),
            name: "Cboe Europe DXE (BXE/CXE)".to_string(),
            supported_assets: vec![AssetClass::UkEquity, AssetClass::EuEquity],
            supported_order_types: vec![OrderType::Limit, OrderType::Ioc, OrderType::Fok],
            one_way_latency_us: 260,
            jitter_us: 20,
            max_participation_bps: Bps::from_bps(10_000),
            allows_short_sell: true,
            min_child_notional: Fixed6::from_int(100),
            fee_schedule: VenueFeeSchedule {
                taker_fee_bps: Bps::from_hundredths(30), // 0.30 bps
                maker_fee_bps: Bps::from_hundredths(0),
                clearing_fee_bps: Bps::from_hundredths(8), // 0.08 bps
                fixed_ticket_fee: Fixed6::parse_exact("0.25").unwrap(),
                fee_ccy: Currency::GBP,
            },
            quote_ccy_override: None,
            stamp_duty_exempt: true,
        },
        VenueStatus::Open,
    );

    venues.register(
        VenueCapability {
            venue_id: VenueId::new("TRQX"),
            name: "Turquoise Europe Lit".to_string(),
            supported_assets: vec![AssetClass::UkEquity, AssetClass::EuEquity],
            supported_order_types: vec![OrderType::Limit, OrderType::Ioc],
            one_way_latency_us: 310,
            jitter_us: 25,
            max_participation_bps: Bps::from_bps(10_000),
            allows_short_sell: true,
            min_child_notional: Fixed6::from_int(100),
            fee_schedule: VenueFeeSchedule {
                taker_fee_bps: Bps::from_hundredths(25), // 0.25 bps
                maker_fee_bps: Bps::from_hundredths(0),
                clearing_fee_bps: Bps::from_hundredths(8), // 0.08 bps
                fixed_ticket_fee: Fixed6::parse_exact("0.20").unwrap(),
                fee_ccy: Currency::GBP,
            },
            quote_ccy_override: None,
            stamp_duty_exempt: true,
        },
        VenueStatus::Open,
    );

    venues.register(
        VenueCapability {
            venue_id: VenueId::new("XETR"),
            name: "Deutsche Boerse Xetra".to_string(),
            supported_assets: vec![AssetClass::EuEquity],
            supported_order_types: vec![OrderType::Limit, OrderType::Ioc, OrderType::Fok],
            one_way_latency_us: 680,
            jitter_us: 45,
            max_participation_bps: Bps::from_bps(10_000),
            allows_short_sell: true,
            min_child_notional: Fixed6::from_int(100),
            fee_schedule: VenueFeeSchedule {
                taker_fee_bps: Bps::from_hundredths(48),
                maker_fee_bps: Bps::from_hundredths(0),
                clearing_fee_bps: Bps::from_hundredths(12),
                fixed_ticket_fee: Fixed6::parse_exact("0.60").unwrap(),
                fee_ccy: Currency::EUR,
            },
            quote_ccy_override: None,
            stamp_duty_exempt: true,
        },
        VenueStatus::Open,
    );

    // FX Spot ECNs
    venues.register(
        VenueCapability {
            venue_id: VenueId::new("EBSX"),
            name: "EBS Market FX Spot".to_string(),
            supported_assets: vec![AssetClass::FxSpot],
            supported_order_types: vec![OrderType::Limit, OrderType::Ioc, OrderType::Fok],
            one_way_latency_us: 350,
            jitter_us: 30,
            max_participation_bps: Bps::from_bps(10_000),
            allows_short_sell: true,
            min_child_notional: Fixed6::from_int(1_000),
            fee_schedule: VenueFeeSchedule {
                taker_fee_bps: Bps::from_hundredths(20), // 0.20 bps ($20/M)
                maker_fee_bps: Bps::from_hundredths(0),
                clearing_fee_bps: Bps::from_hundredths(2),
                fixed_ticket_fee: Fixed6::ZERO,
                fee_ccy: Currency::GBP,
            },
            quote_ccy_override: None,
            stamp_duty_exempt: true,
        },
        VenueStatus::Open,
    );

    venues.register(
        VenueCapability {
            venue_id: VenueId::new("LMAX"),
            name: "LMAX Digital & FX Institutional".to_string(),
            supported_assets: vec![AssetClass::FxSpot],
            supported_order_types: vec![OrderType::Limit, OrderType::Ioc],
            one_way_latency_us: 190,
            jitter_us: 15,
            max_participation_bps: Bps::from_bps(10_000),
            allows_short_sell: true,
            min_child_notional: Fixed6::from_int(1_000),
            fee_schedule: VenueFeeSchedule {
                taker_fee_bps: Bps::from_hundredths(12), // 0.12 bps
                maker_fee_bps: Bps::from_hundredths(0),
                clearing_fee_bps: Bps::from_hundredths(2),
                fixed_ticket_fee: Fixed6::ZERO,
                fee_ccy: Currency::GBP,
            },
            quote_ccy_override: None,
            stamp_duty_exempt: true,
        },
        VenueStatus::Open,
    );

    venues.register(
        VenueCapability {
            venue_id: VenueId::new("CURX"),
            name: "Currenex Institutional FX".to_string(),
            supported_assets: vec![AssetClass::FxSpot],
            supported_order_types: vec![OrderType::Limit, OrderType::Ioc],
            one_way_latency_us: 480,
            jitter_us: 40,
            max_participation_bps: Bps::from_bps(10_000),
            allows_short_sell: true,
            min_child_notional: Fixed6::from_int(1_000),
            fee_schedule: VenueFeeSchedule {
                taker_fee_bps: Bps::from_hundredths(25),
                maker_fee_bps: Bps::from_hundredths(0),
                clearing_fee_bps: Bps::from_hundredths(3),
                fixed_ticket_fee: Fixed6::ZERO,
                fee_ccy: Currency::GBP,
            },
            quote_ccy_override: None,
            stamp_duty_exempt: true,
        },
        VenueStatus::Open,
    );

    // Fixed Income / UK Gilts
    venues.register(
        VenueCapability {
            venue_id: VenueId::new("TRWB"),
            name: "Tradeweb Institutional Gilts".to_string(),
            supported_assets: vec![AssetClass::GovtBond],
            supported_order_types: vec![OrderType::Limit, OrderType::Ioc],
            one_way_latency_us: 600,
            jitter_us: 50,
            max_participation_bps: Bps::from_bps(10_000),
            allows_short_sell: true,
            min_child_notional: Fixed6::from_int(1_000),
            fee_schedule: VenueFeeSchedule {
                taker_fee_bps: Bps::from_hundredths(15),
                maker_fee_bps: Bps::from_hundredths(0),
                clearing_fee_bps: Bps::from_hundredths(5),
                fixed_ticket_fee: Fixed6::parse_exact("1.50").unwrap(),
                fee_ccy: Currency::GBP,
            },
            quote_ccy_override: None,
            stamp_duty_exempt: true,
        },
        VenueStatus::Open,
    );

    venues.register(
        VenueCapability {
            venue_id: VenueId::new("BTEC"),
            name: "BrokerTec Sovereign CLOB".to_string(),
            supported_assets: vec![AssetClass::GovtBond],
            supported_order_types: vec![OrderType::Limit, OrderType::Ioc, OrderType::Fok],
            one_way_latency_us: 290,
            jitter_us: 20,
            max_participation_bps: Bps::from_bps(10_000),
            allows_short_sell: true,
            min_child_notional: Fixed6::from_int(1_000),
            fee_schedule: VenueFeeSchedule {
                taker_fee_bps: Bps::from_hundredths(10),
                maker_fee_bps: Bps::from_hundredths(0),
                clearing_fee_bps: Bps::from_hundredths(4),
                fixed_ticket_fee: Fixed6::parse_exact("1.00").unwrap(),
                fee_ccy: Currency::GBP,
            },
            quote_ccy_override: None,
            stamp_duty_exempt: true,
        },
        VenueStatus::Open,
    );

    let mut instruments = InstrumentRegistry::new();
    instruments.register(Instrument {
        id: InstrumentId::new("AZN.L"),
        isin: "GB0009895292".to_string(),
        asset_class: AssetClass::UkEquity,
        default_quote_ccy: Currency::GBX,
        settlement_ccy: Currency::GBP,
        tick_size: Fixed6::parse_exact("1.000000").unwrap(), // 1p tick in GBX
        lot_size: 1,
        min_order_qty: 10,
        min_notional: Fixed6::from_int(100),
        buy_tax_bps: Bps::from_bps(50),
        primary_venue: VenueId::new("XLON"),
        eligible_venues: vec![
            VenueId::new("XLON"),
            VenueId::new("CHIX"),
            VenueId::new("TRQX"),
        ],
    });

    instruments.register(Instrument {
        id: InstrumentId::new("SAP.DE"),
        isin: "DE0007164600".to_string(),
        asset_class: AssetClass::EuEquity,
        default_quote_ccy: Currency::EUR,
        settlement_ccy: Currency::EUR,
        tick_size: Fixed6::parse_exact("0.020000").unwrap(),
        lot_size: 1,
        min_order_qty: 5,
        min_notional: Fixed6::from_int(100),
        buy_tax_bps: Bps::ZERO,
        primary_venue: VenueId::new("XETR"),
        eligible_venues: vec![
            VenueId::new("XETR"),
            VenueId::new("CHIX"),
            VenueId::new("TRQX"),
        ],
    });

    instruments.register(Instrument {
        id: InstrumentId::new("EUR/GBP"),
        isin: "FX-EURGBP-SPOT".to_string(),
        asset_class: AssetClass::FxSpot,
        default_quote_ccy: Currency::GBP,
        settlement_ccy: Currency::GBP,
        tick_size: Fixed6::parse_exact("0.000050").unwrap(), // 0.5 pip
        lot_size: 1_000,
        min_order_qty: 10_000,
        min_notional: Fixed6::from_int(1_000),
        buy_tax_bps: Bps::ZERO,
        primary_venue: VenueId::new("EBSX"),
        eligible_venues: vec![
            VenueId::new("EBSX"),
            VenueId::new("LMAX"),
            VenueId::new("CURX"),
        ],
    });

    instruments.register(Instrument {
        id: InstrumentId::new("UKT-4.25-2034"),
        isin: "GB00BPCJD880".to_string(),
        asset_class: AssetClass::GovtBond,
        default_quote_ccy: Currency::GBP,
        settlement_ccy: Currency::GBP,
        tick_size: Fixed6::parse_exact("0.010000").unwrap(),
        lot_size: 100,
        min_order_qty: 100,
        min_notional: Fixed6::from_int(1_000),
        buy_tax_bps: Bps::ZERO,
        primary_venue: VenueId::new("XLON"),
        eligible_venues: vec![
            VenueId::new("XLON"),
            VenueId::new("TRWB"),
            VenueId::new("BTEC"),
        ],
    });

    (instruments, venues)
}

/// Serialize a `BaselineComparison` into structured JSON for downstream Python analytics & archival.
pub fn comparison_to_json(comp: &BaselineComparison) -> String {
    format!(
        "{{\n  \"config_version\": {},\n  \"smart_net_price\": {},\n  \"naive_best_price\": {},\n  \"single_primary_venue\": {}\n}}\n",
        escape_json_str(&comp.smart_router.config_version),
        sim_output_to_json(&comp.smart_router),
        sim_output_to_json(&comp.naive_best_price),
        sim_output_to_json(&comp.single_primary_venue),
    )
}

pub fn sim_output_to_json(out: &SimulationOutput) -> String {
    let parents: Vec<String> = out
        .parent_summaries
        .iter()
        .map(parent_summary_to_json)
        .collect();
    format!(
        "{{\"mode\": {}, \"events_processed\": {}, \"total_target_qty\": {}, \"total_filled_qty\": {}, \"overall_fill_rate_pct\": {:.4}, \"total_fees_rep\": {:.6}, \"avg_impl_shortfall_bps\": {:.4}, \"parents\": [{}]}}",
        escape_json_str(out.mode.as_str()),
        out.events_processed,
        out.total_target_qty,
        out.total_filled_qty,
        out.overall_fill_rate_pct,
        out.total_fees_rep.to_f64(),
        out.avg_impl_shortfall_bps,
        parents.join(", ")
    )
}

fn parent_summary_to_json(p: &ParentExecutionSummary) -> String {
    let splits: Vec<String> = p
        .venue_splits
        .iter()
        .map(|s| {
            format!(
                "{{\"venue\": {}, \"filled_qty\": {}, \"child_count\": {}, \"gross_rep\": {:.6}, \"fees_rep\": {:.6}}}",
                escape_json_str(s.venue.as_str()),
                s.filled_qty,
                s.child_count,
                s.gross_rep.to_f64(),
                s.fees_rep.to_f64()
            )
        })
        .collect();
    let avg_net = p
        .avg_net_price_rep
        .map(|v| format!("{:.6}", v.to_f64()))
        .unwrap_or_else(|| "null".to_string());
    let arrival_mid = p
        .arrival_mid_rep
        .map(|v| format!("{:.6}", v.to_f64()))
        .unwrap_or_else(|| "null".to_string());
    let is_bps = p
        .impl_shortfall_bps
        .map(|v| format!("{:.4}", v))
        .unwrap_or_else(|| "null".to_string());
    format!(
        "{{\"parent_id\": {}, \"correlation_id\": {}, \"instrument\": {}, \"side\": {}, \"reporting_ccy\": {}, \"state\": {}, \"target_qty\": {}, \"filled_qty\": {}, \"reserved_qty\": {}, \"fill_rate_pct\": {:.4}, \"waves\": {}, \"child_count\": {}, \"arrival_mid_rep\": {}, \"avg_net_price_rep\": {}, \"total_gross_rep\": {:.6}, \"total_fees_rep\": {:.6}, \"total_net_notional_rep\": {:.6}, \"impl_shortfall_bps\": {}, \"venue_splits\": [{}]}}",
        escape_json_str(&p.parent_id),
        escape_json_str(&p.correlation_id),
        escape_json_str(&p.instrument),
        escape_json_str(p.side.as_str()),
        escape_json_str(p.reporting_ccy.as_str()),
        escape_json_str(p.state.as_str()),
        p.target_qty,
        p.filled_qty,
        p.reserved_qty,
        p.fill_rate_pct,
        p.waves,
        p.child_count,
        arrival_mid,
        avg_net,
        p.total_gross_rep.to_f64(),
        p.total_fees_rep.to_f64(),
        p.total_net_notional_rep.to_f64(),
        is_bps,
        splits.join(", ")
    )
}
