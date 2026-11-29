# Data Privacy, Retention, and Scope Policy (Prototype)

## 1. Scope & Non-Production Disclaimer

- This repository is an **educational institutional research prototype** running exclusively on synthetic offline fixtures (`fixtures/`).
- No real client records, live venue feeds, credentials, or employer or third-party proprietary strategies/code are included or required.
- Any real-world surveillance deployment requires independent legal, compliance (UK MAR / STOR), data-protection (UK GDPR), and information-security review.

## 2. Privacy Controls Implemented

| Control | Implementation |
|---|---|
| Unmasked PII rejection | Ingestion (`normalize_raw_event`) actively rejects payloads containing forbidden fields (`email`, `national_id`, `passport_no`, `phone_number`, `home_address`) and increments `pii_violations_rejected`. |
| Deterministic pseudonymization | `pseudonymize_token` supports one-way SHA-256 tokenization (`PSEUDO-...`) for `account_id`, `trader_id`, and `beneficial_owner_id` when `privacy_and_retention.pseudonymize_identifiers_in_exports` is enabled. |
| Secret hygiene | Zero credentials in Git, configuration files, or logs; `.gitignore` blocks `.env`, `*.secret`, and transient SQLite stores. |
| Correlation & auditability | Every replay run and reviewer disposition logs `config_version`, `correlation_id`, UTC timestamp, and immutable SHA-256 evidence digest (`evidence_digest_sha256`). |

## 3. Retention Policy (Configured Metadata)

Configured in `configs/surveillance_config_v1.json` under `privacy_and_retention`:
- **Raw event staging retention:** `180` days (`retain_raw_events_days`) — illustrative short-term operational replay window.
- **Case evidence & disposition audit retention:** `5` years (`retain_case_evidence_years`) — aligned in spirit with UK record-keeping expectations for order/surveillance records (actual regulatory retention schedules must be verified by legal/compliance before production use).
