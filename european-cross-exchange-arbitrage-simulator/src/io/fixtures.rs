//! Synthetic European market-data fixture generator and NDJSON loader/writer.
//!
//! All generated data is 100% synthetic and explicitly redistributable.
//! No proprietary feeds or paid market-data subscriptions are used.

use crate::domain::book::{PriceLevel, Side};
use crate::domain::clock::{DeterministicRng, NS_PER_MS, NS_PER_US};
use crate::domain::events::{MarketDataPayload, OrderSide, RawFeedRecord};
use crate::domain::instrument::{BookKey, Isin, Mic};
use crate::domain::money::{Bps, Currency, Fixed6, FxQuote};
use crate::io::json::{json_escape, parse_json, JsonValue};
use std::fs;
use std::io::{BufRead, BufReader, Write};
use std::path::Path;

/// Load an NDJSON fixture file into `Vec<RawFeedRecord>`.
pub fn load_ndjson_fixture(path: &Path) -> Result<Vec<RawFeedRecord>, String> {
    let file = fs::File::open(path)
        .map_err(|e| format!("Failed to open fixture '{}': {e}", path.display()))?;
    let reader = BufReader::new(file);
    let mut records = Vec::new();
    for (idx, line_res) in reader.lines().enumerate() {
        let line = line_res.map_err(|e| format!("Read error line {}: {e}", idx + 1))?;
        let trimmed = line.trim();
        if trimmed.is_empty() || trimmed.starts_with('#') {
            continue;
        }
        let v = parse_json(trimmed)
            .map_err(|e| format!("JSON parse error line {}: {e}", idx + 1))?;
        records.push(decode_feed_record(&v)?);
    }
    Ok(records)
}

/// Write `RawFeedRecord` slice to an NDJSON file.
pub fn write_ndjson_fixture(path: &Path, records: &[RawFeedRecord]) -> Result<(), String> {
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent).map_err(|e| format!("Failed to create dir: {e}"))?;
    }
    let mut file = fs::File::create(path)
        .map_err(|e| format!("Failed to create '{}': {e}", path.display()))?;
    for rec in records {
        let line = encode_feed_record(rec);
        writeln!(file, "{line}").map_err(|e| format!("Write error: {e}"))?;
    }
    Ok(())
}

fn decode_feed_record(v: &JsonValue) -> Result<RawFeedRecord, String> {
    let ts = v.get("ts_ns")?.as_u64()?;
    let kind = v.get("type")?.as_str()?;
    let payload = match kind {
        "fx" => {
            let base = Currency::from_str_code(v.get("base")?.as_str()?)?;
            let quote = Currency::from_str_code(v.get("quote")?.as_str()?)?;
            let mid = Fixed6::parse_decimal(v.get("mid")?.as_num_str()?)?;
            let hs = v.get("half_spread_bps_hundredths")?.as_i64()?;
            MarketDataPayload::FxUpdate(FxQuote {
                base,
                quote,
                mid,
                half_spread_bps: Bps::from_hundredths(hs),
                timestamp_ns: ts,
            })
        }
        "snapshot" => {
            let key = BookKey::new(
                Isin::new(v.get("isin")?.as_str()?)?,
                Mic::new(v.get("mic")?.as_str()?)?,
            );
            let seq = v.get("seq")?.as_u64()?;
            let bids = decode_levels(v.get("bids")?.as_array()?)?;
            let asks = decode_levels(v.get("asks")?.as_array()?)?;
            MarketDataPayload::Snapshot {
                key,
                seq,
                bids,
                asks,
            }
        }
        "delta" => {
            let key = BookKey::new(
                Isin::new(v.get("isin")?.as_str()?)?,
                Mic::new(v.get("mic")?.as_str()?)?,
            );
            let seq = v.get("seq")?.as_u64()?;
            let side = match v.get("side")?.as_str()? {
                "bid" => Side::Bid,
                "ask" => Side::Ask,
                other => return Err(format!("Invalid side '{other}'")),
            };
            let price = Fixed6::parse_decimal(v.get("price")?.as_num_str()?)?;
            let qty = v.get("qty")?.as_i64()?;
            MarketDataPayload::Delta {
                key,
                seq,
                side,
                price,
                qty,
            }
        }
        "trade" => {
            let key = BookKey::new(
                Isin::new(v.get("isin")?.as_str()?)?,
                Mic::new(v.get("mic")?.as_str()?)?,
            );
            let seq = v.get("seq")?.as_u64()?;
            let aggressor_side = match v.get("aggressor")?.as_str()? {
                "buy" => OrderSide::Buy,
                "sell" => OrderSide::Sell,
                other => return Err(format!("Invalid aggressor '{other}'")),
            };
            let price = Fixed6::parse_decimal(v.get("price")?.as_num_str()?)?;
            let qty = v.get("qty")?.as_i64()?;
            MarketDataPayload::PublicTrade {
                key,
                seq,
                aggressor_side,
                price,
                qty,
            }
        }
        other => return Err(format!("Unknown feed record type '{other}'")),
    };
    Ok(RawFeedRecord {
        exchange_ts_ns: ts,
        payload,
    })
}

fn decode_levels(arr: &[JsonValue]) -> Result<Vec<PriceLevel>, String> {
    let mut out = Vec::with_capacity(arr.len());
    for item in arr {
        let pair = item.as_array()?;
        if pair.len() != 2 {
            return Err("Price level must be [price, qty]".into());
        }
        out.push(PriceLevel {
            price: Fixed6::parse_decimal(pair[0].as_num_str()?)?,
            qty: pair[1].as_i64()?,
        });
    }
    Ok(out)
}

fn encode_levels(levels: &[PriceLevel]) -> String {
    let inner: Vec<String> = levels
        .iter()
        .map(|l| format!("[{},{}]", json_escape(&l.price.to_string()), l.qty))
        .collect();
    format!("[{}]", inner.join(","))
}

pub fn encode_feed_record(rec: &RawFeedRecord) -> String {
    match &rec.payload {
        MarketDataPayload::FxUpdate(fx) => format!(
            "{{\"ts_ns\":{},\"type\":\"fx\",\"base\":{},\"quote\":{},\"mid\":{},\"half_spread_bps_hundredths\":{}}}",
            rec.exchange_ts_ns,
            json_escape(fx.base.as_str()),
            json_escape(fx.quote.as_str()),
            json_escape(&fx.mid.to_string()),
            fx.half_spread_bps.0
        ),
        MarketDataPayload::Snapshot {
            key,
            seq,
            bids,
            asks,
        } => format!(
            "{{\"ts_ns\":{},\"type\":\"snapshot\",\"isin\":{},\"mic\":{},\"seq\":{},\"bids\":{},\"asks\":{}}}",
            rec.exchange_ts_ns,
            json_escape(key.isin.as_str()),
            json_escape(key.mic.as_str()),
            seq,
            encode_levels(bids),
            encode_levels(asks)
        ),
        MarketDataPayload::Delta {
            key,
            seq,
            side,
            price,
            qty,
        } => format!(
            "{{\"ts_ns\":{},\"type\":\"delta\",\"isin\":{},\"mic\":{},\"seq\":{},\"side\":{},\"price\":{},\"qty\":{}}}",
            rec.exchange_ts_ns,
            json_escape(key.isin.as_str()),
            json_escape(key.mic.as_str()),
            seq,
            json_escape(match side {
                Side::Bid => "bid",
                Side::Ask => "ask",
            }),
            json_escape(&price.to_string()),
            qty
        ),
        MarketDataPayload::PublicTrade {
            key,
            seq,
            aggressor_side,
            price,
            qty,
        } => format!(
            "{{\"ts_ns\":{},\"type\":\"trade\",\"isin\":{},\"mic\":{},\"seq\":{},\"aggressor\":{},\"price\":{},\"qty\":{}}}",
            rec.exchange_ts_ns,
            json_escape(key.isin.as_str()),
            json_escape(key.mic.as_str()),
            seq,
            json_escape(match aggressor_side {
                OrderSide::Buy => "buy",
                OrderSide::Sell => "sell",
            }),
            json_escape(&price.to_string()),
            qty
        ),
    }
}

/// Generate the primary deterministic two-venue synthetic fixture:
/// Shell plc (`GB00BP6MXD84`) dual-listed on LSE (`XLON`, quoted in `GBX` pence)
/// and Euronext Amsterdam (`XAMS`, quoted in `EUR`), with GBP/EUR FX feed.
///
/// Includes structured episodes to exercise every acceptance criterion:
/// 1. Normal tight parity trading (no arbitrage).
/// 2. Shallow headline-positive / net-negative discrepancies (~3-4 bps gross < fees + FX + settlement).
/// 3. Transient executable cross-venue dislocations with realistic decay lifetimes (250 us to 4,500 us)
///    so increasing latency progressively erodes fill rate and net PnL.
/// 4. Explicit `XLON` sequence gap (missing seq) -> book invalidation -> dropped deltas -> snapshot recovery.
/// 5. Explicit stale-quote episode (>250 ms quiet gap on `XAMS` while `XLON` moves) -> stale quote rejection.
/// 6. Explicit fast-fade leg-risk episode where `XAMS` bid evaporates 120 us after dislocation while `XLON` ask stays ->
///    one-leg fill + bounded inventory unwind recovery!
pub fn generate_xlon_xams_dual_listing_fixture(seed: u64, num_episodes: usize) -> Vec<RawFeedRecord> {
    let mut rng = DeterministicRng::new(seed);
    let isin = Isin::new("GB00BP6MXD84").unwrap();
    let xlon = BookKey::new(isin.clone(), Mic::new("XLON").unwrap());
    let xams = BookKey::new(isin.clone(), Mic::new("XAMS").unwrap());

    // Reference anchor: 2026-10-15T09:00:00.000000000Z (London/Amsterdam continuous trading)
    let mut ts: u64 = 1_792_054_800_000_000_000;
    let mut seq_lon: u64 = 1;
    let mut seq_ams: u64 = 1;
    let mut records = Vec::new();

    let fx_mid = Fixed6::parse_decimal("1.175000").unwrap(); // 1 GBP = 1.175 EUR
    let base_gbx_mid = 2_600_000_000i64; // 2600.00 GBX = 26.00 GBP = 30.55 EUR
    let base_eur_mid = 30_550_000i64; // 30.550000 EUR

    // Initial FX quote
    records.push(RawFeedRecord {
        exchange_ts_ns: ts,
        payload: MarketDataPayload::FxUpdate(FxQuote {
            base: Currency::GBP,
            quote: Currency::EUR,
            mid: fx_mid,
            half_spread_bps: Bps::from_hundredths(120), // 1.20 bps half-spread
            timestamp_ns: ts,
        }),
    });

    let build_lon_levels = |mid_gbx: i64| -> (Vec<PriceLevel>, Vec<PriceLevel>) {
        let bids = vec![
            PriceLevel {
                price: Fixed6(mid_gbx - 500_000), // -0.50p
                qty: 400,
            },
            PriceLevel {
                price: Fixed6(mid_gbx - 1_000_000), // -1.00p
                qty: 600,
            },
            PriceLevel {
                price: Fixed6(mid_gbx - 2_000_000),
                qty: 1000,
            },
        ];
        let asks = vec![
            PriceLevel {
                price: Fixed6(mid_gbx + 500_000), // +0.50p
                qty: 400,
            },
            PriceLevel {
                price: Fixed6(mid_gbx + 1_000_000),
                qty: 600,
            },
            PriceLevel {
                price: Fixed6(mid_gbx + 2_000_000),
                qty: 1000,
            },
        ];
        (bids, asks)
    };

    let build_ams_levels = |mid_eur: i64| -> (Vec<PriceLevel>, Vec<PriceLevel>) {
        let bids = vec![
            PriceLevel {
                price: Fixed6(mid_eur - 5_000), // -0.005 EUR
                qty: 400,
            },
            PriceLevel {
                price: Fixed6(mid_eur - 10_000),
                qty: 600,
            },
            PriceLevel {
                price: Fixed6(mid_eur - 20_000),
                qty: 1000,
            },
        ];
        let asks = vec![
            PriceLevel {
                price: Fixed6(mid_eur + 5_000),
                qty: 400,
            },
            PriceLevel {
                price: Fixed6(mid_eur + 10_000),
                qty: 600,
            },
            PriceLevel {
                price: Fixed6(mid_eur + 20_000),
                qty: 1000,
            },
        ];
        (bids, asks)
    };

    let (lon_b, lon_a) = build_lon_levels(base_gbx_mid);
    let (ams_b, ams_a) = build_ams_levels(base_eur_mid);
    records.push(RawFeedRecord {
        exchange_ts_ns: ts,
        payload: MarketDataPayload::Snapshot {
            key: xlon.clone(),
            seq: seq_lon,
            bids: lon_b,
            asks: lon_a,
        },
    });
    records.push(RawFeedRecord {
        exchange_ts_ns: ts + 10 * NS_PER_US,
        payload: MarketDataPayload::Snapshot {
            key: xams.clone(),
            seq: seq_ams,
            bids: ams_b,
            asks: ams_a,
        },
    });

    // Generate episodes: mix of small headline-only spreads, executable dislocations with varied
    // lifetimes, sequence gap recovery, stale quote, and fast-fade leg-risk events.
    for ep in 0..num_episodes {
        ts += 20 * NS_PER_MS; // 20 ms between episodes (keeps quotes fresh under 150ms max_quote_age)

        // Refresh FX quote periodically
        if ep % 5 == 0 {
            let fx_jitter = ((rng.next_bounded(11) as i64) - 5) * 100; // +/- 0.0005
            records.push(RawFeedRecord {
                exchange_ts_ns: ts,
                payload: MarketDataPayload::FxUpdate(FxQuote {
                    base: Currency::GBP,
                    quote: Currency::EUR,
                    mid: Fixed6(fx_mid.micros() + fx_jitter),
                    half_spread_bps: Bps::from_hundredths(120),
                    timestamp_ns: ts,
                }),
            });
        }

        // Episode 8: Sequence gap on XLON -> dropped delta -> snapshot recovery
        if ep == 8 {
            // Skip seq_lon + 1 intentionally!
            seq_lon += 2;
            records.push(RawFeedRecord {
                exchange_ts_ns: ts + 100 * NS_PER_US,
                payload: MarketDataPayload::Delta {
                    key: xlon.clone(),
                    seq: seq_lon,
                    side: Side::Ask,
                    price: Fixed6(base_gbx_mid - 8_000_000), // looks artificially cheap, must be ignored!
                    qty: 300,
                },
            });
            // Another delta while invalidated
            seq_lon += 1;
            records.push(RawFeedRecord {
                exchange_ts_ns: ts + 500 * NS_PER_US,
                payload: MarketDataPayload::Delta {
                    key: xlon.clone(),
                    seq: seq_lon,
                    side: Side::Bid,
                    price: Fixed6(base_gbx_mid - 1_000_000),
                    qty: 300,
                },
            });
            // Snapshot recovery after 5 ms
            seq_lon += 1;
            let (lb, la) = build_lon_levels(base_gbx_mid);
            records.push(RawFeedRecord {
                exchange_ts_ns: ts + 5 * NS_PER_MS,
                payload: MarketDataPayload::Snapshot {
                    key: xlon.clone(),
                    seq: seq_lon,
                    bids: lb,
                    asks: la,
                },
            });
            // Keep XAMS fresh
            seq_ams += 1;
            records.push(RawFeedRecord {
                exchange_ts_ns: ts + 5 * NS_PER_MS,
                payload: MarketDataPayload::Delta {
                    key: xams.clone(),
                    seq: seq_ams,
                    side: Side::Bid,
                    price: Fixed6(base_eur_mid - 5_000),
                    qty: 400,
                },
            });
            continue;
        }

        // Episode 14: Stale quote test (advance 300 ms without updating XAMS, then XLON flashes cheap ask)
        if ep == 14 {
            ts += 300 * NS_PER_MS;
            // Refresh FX so FX is fresh, only XAMS book is stale!
            records.push(RawFeedRecord {
                exchange_ts_ns: ts,
                payload: MarketDataPayload::FxUpdate(FxQuote {
                    base: Currency::GBP,
                    quote: Currency::EUR,
                    mid: fx_mid,
                    half_spread_bps: Bps::from_hundredths(120),
                    timestamp_ns: ts,
                }),
            });
            seq_lon += 1;
            records.push(RawFeedRecord {
                exchange_ts_ns: ts + 50 * NS_PER_US,
                payload: MarketDataPayload::Delta {
                    key: xlon.clone(),
                    seq: seq_lon,
                    side: Side::Ask,
                    price: Fixed6(base_gbx_mid - 6_000_000), // Huge apparent arb, but XAMS is stale!
                    qty: 300,
                },
            });
            // Revert XLON ask, then refresh XAMS
            seq_lon += 1;
            records.push(RawFeedRecord {
                exchange_ts_ns: ts + 4 * NS_PER_MS,
                payload: MarketDataPayload::Delta {
                    key: xlon.clone(),
                    seq: seq_lon,
                    side: Side::Ask,
                    price: Fixed6(base_gbx_mid - 6_000_000),
                    qty: 0,
                },
            });
            seq_ams += 1;
            let (ab, aa) = build_ams_levels(base_eur_mid);
            records.push(RawFeedRecord {
                exchange_ts_ns: ts + 5 * NS_PER_MS,
                payload: MarketDataPayload::Snapshot {
                    key: xams.clone(),
                    seq: seq_ams,
                    bids: ab,
                    asks: aa,
                },
            });
            continue;
        }

        // Keep both books refreshed near parity before injecting episode shock
        seq_lon += 1;
        let (lb, la) = build_lon_levels(base_gbx_mid);
        records.push(RawFeedRecord {
            exchange_ts_ns: ts,
            payload: MarketDataPayload::Snapshot {
                key: xlon.clone(),
                seq: seq_lon,
                bids: lb,
                asks: la,
            },
        });
        seq_ams += 1;
        let (ab, aa) = build_ams_levels(base_eur_mid);
        records.push(RawFeedRecord {
            exchange_ts_ns: ts + 10 * NS_PER_US,
            payload: MarketDataPayload::Snapshot {
                key: xams.clone(),
                seq: seq_ams,
                bids: ab,
                asks: aa,
            },
        });

        let kind = ep % 5;
        if kind == 0 {
            // Positive headline spread (~3.5 bps) that becomes NEGATIVE net spread after fees + FX + settlement!
            // XAMS bid bumps up by +0.020 EUR (+6.5 bps from mid, ~3.3 bps over XLON ask = 2600.5p * 1.175 = 30.555875)
            // 30.566 EUR bid vs 30.555875 EUR ask = +0.010125 EUR/share (+3.3 bps gross)
            let bump_bid = Fixed6(base_eur_mid + 16_000); // 30.566 EUR
            seq_ams += 1;
            records.push(RawFeedRecord {
                exchange_ts_ns: ts + 100 * NS_PER_US,
                payload: MarketDataPayload::Delta {
                    key: xams.clone(),
                    seq: seq_ams,
                    side: Side::Bid,
                    price: bump_bid,
                    qty: 250,
                },
            });
            seq_ams += 1;
            records.push(RawFeedRecord {
                exchange_ts_ns: ts + 2 * NS_PER_MS,
                payload: MarketDataPayload::Delta {
                    key: xams.clone(),
                    seq: seq_ams,
                    side: Side::Bid,
                    price: bump_bid,
                    qty: 0,
                },
            });
        } else if kind == 4 {
            // Fast-fade asymmetric leg-risk episode:
            // XAMS bid jumps high (+0.055 EUR, ~16 bps gross), triggering Buy XLON / Sell XAMS,
            // but XAMS bid vanishes after just 250 us while XLON ask remains resting -> one-leg buy fill!
            let high_bid = Fixed6(base_eur_mid + 55_000); // 30.605 EUR
            seq_ams += 1;
            records.push(RawFeedRecord {
                exchange_ts_ns: ts + 100 * NS_PER_US,
                payload: MarketDataPayload::Delta {
                    key: xams.clone(),
                    seq: seq_ams,
                    side: Side::Bid,
                    price: high_bid,
                    qty: 200,
                },
            });
            // Competing seller sweeps XAMS high bid just 250 us later (faster than a 250us+250us round-trip!)
            seq_ams += 1;
            records.push(RawFeedRecord {
                exchange_ts_ns: ts + 350 * NS_PER_US,
                payload: MarketDataPayload::Delta {
                    key: xams.clone(),
                    seq: seq_ams,
                    side: Side::Bid,
                    price: high_bid,
                    qty: 0,
                },
            });
        } else {
            // Executable dislocation with varied survival window (400 us, 1200 us, 3200 us)
            // so latency sensitivity sweeps exhibit clear, monotonic degradation!
            let lifetime_us: u64 = match ep % 4 {
                0 => 450,
                1 => 1_100,
                2 => 2_200,
                _ => 4_200,
            };
            let buy_lon_sell_ams = ep % 2 == 1;
            let qty = 200 + (rng.next_bounded(3) as i64) * 50;
            if buy_lon_sell_ams {
                let disloc_bid = Fixed6(base_eur_mid + 48_000 + (rng.next_bounded(15) as i64) * 1_000);
                seq_ams += 1;
                records.push(RawFeedRecord {
                    exchange_ts_ns: ts + 100 * NS_PER_US,
                    payload: MarketDataPayload::Delta {
                        key: xams.clone(),
                        seq: seq_ams,
                        side: Side::Bid,
                        price: disloc_bid,
                        qty,
                    },
                });
                // Dislocation closes after `lifetime_us`
                seq_ams += 1;
                records.push(RawFeedRecord {
                    exchange_ts_ns: ts + (100 + lifetime_us) * NS_PER_US,
                    payload: MarketDataPayload::Delta {
                        key: xams.clone(),
                        seq: seq_ams,
                        side: Side::Bid,
                        price: disloc_bid,
                        qty: 0,
                    },
                });
            } else {
                // Cheap ask on XAMS -> Buy XAMS / Sell XLON
                let disloc_ask = Fixed6(base_eur_mid - 48_000 - (rng.next_bounded(15) as i64) * 1_000);
                seq_ams += 1;
                records.push(RawFeedRecord {
                    exchange_ts_ns: ts + 100 * NS_PER_US,
                    payload: MarketDataPayload::Delta {
                        key: xams.clone(),
                        seq: seq_ams,
                        side: Side::Ask,
                        price: disloc_ask,
                        qty,
                    },
                });
                seq_ams += 1;
                records.push(RawFeedRecord {
                    exchange_ts_ns: ts + (100 + lifetime_us) * NS_PER_US,
                    payload: MarketDataPayload::Delta {
                        key: xams.clone(),
                        seq: seq_ams,
                        side: Side::Ask,
                        price: disloc_ask,
                        qty: 0,
                    },
                });
            }
        }
    }

    records
}

/// Generate a second synthetic fixture: fragmented EUR equity SAP SE (`DE0007164600`)
/// trading on Xetra (`XETR`) and Cboe Europe DXE (`CHIX`), same-currency EUR.
pub fn generate_xetr_chix_fragmented_fixture(seed: u64, num_episodes: usize) -> Vec<RawFeedRecord> {
    let mut rng = DeterministicRng::new(seed ^ 0xA5A5_5A5A);
    let isin = Isin::new("DE0007164600").unwrap();
    let xetr = BookKey::new(isin.clone(), Mic::new("XETR").unwrap());
    let chix = BookKey::new(isin.clone(), Mic::new("CHIX").unwrap());

    let mut ts: u64 = 1_792_054_800_000_000_000;
    let mut seq_xetr: u64 = 1;
    let mut seq_chix: u64 = 1;
    let mut records = Vec::new();
    let base_mid = 210_000_000i64; // 210.00 EUR

    let make_book = |mid: i64| -> (Vec<PriceLevel>, Vec<PriceLevel>) {
        (
            vec![
                PriceLevel { price: Fixed6(mid - 20_000), qty: 300 },
                PriceLevel { price: Fixed6(mid - 40_000), qty: 500 },
            ],
            vec![
                PriceLevel { price: Fixed6(mid + 20_000), qty: 300 },
                PriceLevel { price: Fixed6(mid + 40_000), qty: 500 },
            ],
        )
    };

    let (xb, xa) = make_book(base_mid);
    let (cb, ca) = make_book(base_mid);
    records.push(RawFeedRecord {
        exchange_ts_ns: ts,
        payload: MarketDataPayload::Snapshot {
            key: xetr.clone(),
            seq: seq_xetr,
            bids: xb,
            asks: xa,
        },
    });
    records.push(RawFeedRecord {
        exchange_ts_ns: ts + 10 * NS_PER_US,
        payload: MarketDataPayload::Snapshot {
            key: chix.clone(),
            seq: seq_chix,
            bids: cb,
            asks: ca,
        },
    });

    for ep in 0..num_episodes {
        ts += 15 * NS_PER_MS;
        let (xb, xa) = make_book(base_mid);
        let (cb, ca) = make_book(base_mid);
        seq_xetr += 1;
        records.push(RawFeedRecord {
            exchange_ts_ns: ts,
            payload: MarketDataPayload::Snapshot {
                key: xetr.clone(),
                seq: seq_xetr,
                bids: xb,
                asks: xa,
            },
        });
        seq_chix += 1;
        records.push(RawFeedRecord {
            exchange_ts_ns: ts + 10 * NS_PER_US,
            payload: MarketDataPayload::Snapshot {
                key: chix.clone(),
                seq: seq_chix,
                bids: cb,
                asks: ca,
            },
        });

        let lifetime_us = 300 + (ep as u64 % 5) * 700;
        let spike_bid = Fixed6(base_mid + 180_000 + (rng.next_bounded(50) as i64) * 1_000);
        seq_chix += 1;
        records.push(RawFeedRecord {
            exchange_ts_ns: ts + 100 * NS_PER_US,
            payload: MarketDataPayload::Delta {
                key: chix.clone(),
                seq: seq_chix,
                side: Side::Bid,
                price: spike_bid,
                qty: 150,
            },
        });
        seq_chix += 1;
        records.push(RawFeedRecord {
            exchange_ts_ns: ts + (100 + lifetime_us) * NS_PER_US,
            payload: MarketDataPayload::Delta {
                key: chix.clone(),
                seq: seq_chix,
                side: Side::Bid,
                price: spike_bid,
                qty: 0,
            },
        });
    }

    records
}

/// Generate a high-volume synthetic feed of `target_records` records for throughput benchmarking.
pub fn generate_benchmark_feed(seed: u64, target_records: usize) -> Vec<RawFeedRecord> {
    // Each episode produces ~4-5 records; scale episode count cleanly.
    let episodes = (target_records / 4).max(10);
    let mut recs = generate_xlon_xams_dual_listing_fixture(seed, episodes);
    recs.truncate(target_records);
    recs
}
