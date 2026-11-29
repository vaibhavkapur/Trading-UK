# Operational Runbook & Recovery Playbook

## 1. Configuration & Secret Hygiene

- Default local configuration: `configs/gateway_local.json` (offline simulation, no credentials).
- TLS configuration example: `configs/tls_example.json` (references environment variables `FIX_TLS_CA_CERT`, `FIX_TLS_SERVER_CERT`, `FIX_TLS_SERVER_KEY` or git-ignored local dev paths in `certs/`).
- Generate ephemeral dev certificates locally:
  ```bash
  ./scripts/generate_dev_certs.sh
  ```
- **Credential Redaction**: Sensitive FIX tags (`Password (554)` and `RawData (96)`) are automatically replaced with `<REDACTED>` in `FixMessage.to_human_readable()` and `ProtocolTracer` JSONL logs. Never commit `.env`, `.key`, `.pem`, or `.db` files (enforced via `.gitignore`).

## 2. Operational Controls & Pre-Trade Gates

Before any `NewOrderSingle (35=D)` leaves the gateway, `PreTradeControlGate` evaluates:
1. **Ambiguous Retry / Duplicate `ClOrdID` Guard**: Blocks reuse of any existing `ClOrdID` in SQLite (`oms_orders` / `oms_cl_ord_links`) until reconciled.
2. **Instrument & Currency Allow-Lists**: Verifies `Symbol` and ISO-4217 `Currency` match configured limits and fixture metadata.
3. **Stale Market-Data Check**: Rejects orders if reference snapshot age exceeds `max_market_data_age_sec` (default 300s).
4. **Price Collar & Limits**: Enforces `max_order_qty`, `max_order_notional_gbp`, and `max_price_deviation_bps` (default ±500 bps around reference price).
5. **Audit Trail**: Every control approval/rejection, order registration, execution application, and duplicate suppression is persisted to `audit_events` with `correlation_id`, `config_version`, payload, and outcome.

## 3. Failure & Recovery Scenarios

### Scenario A: Mid-Session Wire Sequence Gap
- **Symptom**: Inbound `MsgSeqNum (34)` exceeds persisted `next_in_seq`.
- **Automatic Recovery**:
  1. `FixSessionEngine` queues the out-of-order message in `_out_of_order_queue` without applying it to OMS.
  2. Emits `ResendRequest (35=2)` with `BeginSeqNo = next_in_seq`, `EndSeqNo = 0`.
  3. Peer replays missed application messages (`35=8`, `35=9`, `35=D`, `35=F`) with `PossDupFlag (43)=Y` and `OrigSendingTime (122)`, and coalesces admin messages (`0`, `1`, `2`, `3`, `4`, `5`, `A`) into `SequenceReset-GapFill (35=4, 123=Y)`.
  4. Engine processes replayed messages in strict sequence order and drains `_out_of_order_queue`.

### Scenario B: Abrupt Endpoint Crash / Restart with Offline Fills
- **Symptom**: Initiator process terminates without `Logout (35=5)` while orders rest at the venue.
- **Recovery Procedure**:
  1. Restart the gateway pointing to the same SQLite database (`initiator_state.db`) with `reset_seq_num=False`.
  2. `FixSessionEngine` reloads `next_in_seq` and `next_out_seq` from `fix_sessions`.
  3. On `Logon (35=A)`, if the counterparty emitted executions during downtime, the incoming Logon `MsgSeqNum` exceeds `next_in_seq`.
  4. Gateway automatically emits `ResendRequest (35=2)` and replays missed `ExecutionReport` messages into `OmsStateMachine`.
  5. Run `gateway.reconcile_orders()` to inspect open vs. terminal orders before submitting any new orders or cancels.

### Scenario C: Duplicate ExecutionReport Delivery
- **Symptom**: Network retransmission or venue replay delivers an `ExecutionReport` with an already-applied `ExecID (17)`.
- **Protection**:
  - Session layer suppresses lower-sequence messages with `PossDupFlag=Y` (`session.poss_dup_ignored`).
  - Application layer enforces a composite SQLite primary key `(session_id, exec_id)` in `oms_executions`: even if a duplicate `ExecID` arrives with a brand-new `MsgSeqNum`, `record_execution_if_new()` atomically rejects it (`oms.duplicate_exec_id_suppressed`), guaranteeing zero double-counting of `CumQty` or `AvgPx`.

### Scenario D: Sequence Number Too Low (Without `PossDupFlag=Y`)
- **Symptom**: Peer sends `MsgSeqNum < next_in_seq` without `43=Y` (typically caused by an uncoordinated sequence reset on one side).
- **Automatic Safety Action**: Engine emits `Logout (35=5)` with diagnostic text (`MsgSeqNum too low, expecting X but received Y`) and closes the transport to prevent silent state divergence. Operator must reconcile OMS state and coordinate sequence alignment before reconnecting.

## 4. Monitoring & Diagnostics

- **Protocol Trace**: Inspect `runtime/demo/protocol_trace.jsonl` (each line contains UTC timestamp, `session_id`, `direction`, `msg_type`, `msg_seq_num`, `poss_dup`, `correlation_id`, and `|`-delimited FIX frame).
- **Metrics**: `GatewayMetrics.snapshot()` (JSON) and `GatewayMetrics.to_prometheus_text()` expose per-MsgType counts, resend/gap-fill counts, duplicate ExecID suppressions, control rejections, and measured order RTT percentiles.
