"""OpenAPI 3.1.0 specification generator with concrete multi-broker examples."""

from __future__ import annotations

from typing import Any, Dict


def build_openapi_spec(version: str = "0.1.0") -> Dict[str, Any]:
    """Generate the canonical OpenAPI 3.1.0 document for the Unified UK Broker Gateway."""
    return {
        "openapi": "3.1.0",
        "info": {
            "title": "Unified UK Broker Gateway API",
            "version": version,
            "summary": "Consistent multi-broker execution interface across IBKR, Trading 212, IG, Saxo, and OANDA.",
            "description": (
                "Offline-first engineering prototype exposing canonical instrument, order, fill, capability, "
                "reconciliation, and portfolio aggregation contracts across five UK brokers without hiding "
                "product (CASH_EQUITY vs CFD vs FX) or execution differences. Live broker endpoints are blocked."
            ),
        },
        "servers": [
            {"url": "http://127.0.0.1:8080", "description": "Local offline simulation server"}
        ],
        "paths": {
            "/health": {
                "get": {
                    "summary": "Gateway health, credentials, and circuit-breaker status",
                    "operationId": "getHealth",
                    "responses": {
                        "200": {
                            "description": "Gateway health snapshot",
                            "content": {
                                "application/json": {
                                    "example": {
                                        "status": "ok",
                                        "config_version": "1.0.0-offline-fixtures",
                                        "environment": "offline_sim",
                                        "allow_live_brokers": False,
                                    }
                                }
                            },
                        }
                    },
                }
            },
            "/v1/capabilities": {
                "get": {
                    "summary": "List explicit broker capabilities across IBKR, Trading 212, IG, Saxo, and OANDA",
                    "operationId": "listCapabilities",
                    "responses": {
                        "200": {
                            "description": "Broker capability matrix with live credential and circuit-breaker status",
                        }
                    },
                }
            },
            "/v1/instruments": {
                "get": {
                    "summary": "List canonical instruments with product class and broker-native identifiers",
                    "operationId": "listInstruments",
                    "responses": {
                        "200": {
                            "description": "Canonical instrument catalog",
                            "content": {
                                "application/json": {
                                    "example": {
                                        "instruments": [
                                            {
                                                "canonical_symbol": "SHEL.L",
                                                "product_class": "CASH_EQUITY",
                                                "quote_currency": "GBX",
                                                "settlement_currency": "GBP",
                                                "broker_refs": {
                                                    "ibkr": {"native_id": "26559801", "exchange": "LSE"},
                                                    "trading212": {"native_id": "SHELl_EQ", "exchange": "LSE"},
                                                    "saxo": {"native_id": "21749:Stock", "exchange": "XLON"},
                                                },
                                            }
                                        ]
                                    }
                                }
                            },
                        }
                    },
                }
            },
            "/v1/orders": {
                "get": {
                    "summary": "List canonical orders (optionally filtered by broker or state)",
                    "operationId": "listOrders",
                    "parameters": [
                        {"name": "broker", "in": "query", "required": False, "schema": {"type": "string"}},
                        {"name": "state", "in": "query", "required": False, "schema": {"type": "string"}},
                    ],
                    "responses": {"200": {"description": "Order list"}},
                },
                "post": {
                    "summary": "Submit an idempotent order intent to an explicitly chosen broker",
                    "operationId": "submitOrder",
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": {"$ref": "#/components/schemas/OrderIntentRequest"},
                                "examples": {
                                    "ibkr_uk_cash_equity": {
                                        "summary": "IBKR LSE cash equity limit order (GBX quote -> GBP settlement)",
                                        "value": {
                                            "client_id": "desk-uk-1",
                                            "idempotency_key": "ord-ibkr-shel-001",
                                            "target_broker": "ibkr",
                                            "canonical_symbol": "SHEL.L",
                                            "expected_product_class": "CASH_EQUITY",
                                            "side": "BUY",
                                            "quantity": "100",
                                            "order_type": "LIMIT",
                                            "limit_price": "2650.00",
                                            "time_in_force": "DAY",
                                        },
                                    },
                                    "trading212_fractional_isa": {
                                        "summary": "Trading 212 ISA fractional cash equity market order",
                                        "value": {
                                            "client_id": "desk-uk-1",
                                            "idempotency_key": "ord-t212-shel-002",
                                            "target_broker": "trading212",
                                            "account_type": "ISA",
                                            "canonical_symbol": "SHEL.L",
                                            "expected_product_class": "CASH_EQUITY",
                                            "side": "BUY",
                                            "quantity": "12.5",
                                            "order_type": "MARKET",
                                            "time_in_force": "DAY",
                                        },
                                    },
                                    "ig_cfd_guaranteed_stop": {
                                        "summary": "IG UK CFD short with guaranteed stop",
                                        "value": {
                                            "client_id": "desk-uk-1",
                                            "idempotency_key": "ord-ig-uk100-003",
                                            "target_broker": "ig",
                                            "account_type": "CFD",
                                            "canonical_symbol": "UK100.CFD",
                                            "expected_product_class": "CFD",
                                            "side": "SELL",
                                            "quantity": "1",
                                            "order_type": "MARKET",
                                            "short_sale": True,
                                            "guaranteed_stop": True,
                                        },
                                    },
                                    "oanda_fx_spot": {
                                        "summary": "OANDA v20 Spot FX order",
                                        "value": {
                                            "client_id": "desk-uk-1",
                                            "idempotency_key": "ord-oanda-gbpusd-004",
                                            "target_broker": "oanda",
                                            "canonical_symbol": "GBP_USD",
                                            "expected_product_class": "FX",
                                            "side": "BUY",
                                            "quantity": "10000",
                                            "order_type": "MARKET",
                                            "time_in_force": "FOK",
                                        },
                                    },
                                },
                            }
                        },
                    },
                    "responses": {
                        "200": {"description": "Order accepted, replayed, or recorded with explicit state (including UNKNOWN)"},
                        "401": {"description": "Stale or missing broker credentials (fail closed)"},
                        "409": {"description": "Idempotency payload conflict or ambiguous UNKNOWN order awaiting reconciliation"},
                        "412": {"description": "Stale or unentitled market data (fail closed)"},
                        "422": {"description": "Explicit routing, capability, or pre-trade risk violation"},
                        "503": {"description": "Target broker circuit breaker OPEN (no automatic cross-broker failover)"},
                    },
                },
            },
            "/v1/orders/{order_id}": {
                "get": {
                    "summary": "Fetch a canonical order and its deduplicated fills",
                    "operationId": "getOrder",
                    "parameters": [
                        {"name": "order_id", "in": "path", "required": True, "schema": {"type": "string"}}
                    ],
                    "responses": {
                        "200": {"description": "Order and fills"},
                        "404": {"description": "Order not found"},
                    },
                }
            },
            "/v1/orders/{order_id}/cancel": {
                "post": {
                    "summary": "Request cancellation of a resting order (blocked if state is UNKNOWN)",
                    "operationId": "cancelOrder",
                    "parameters": [
                        {"name": "order_id", "in": "path", "required": True, "schema": {"type": "string"}}
                    ],
                    "responses": {
                        "200": {"description": "Updated canonical order"},
                        "409": {"description": "Order is UNKNOWN and requires reconciliation first"},
                    },
                }
            },
            "/v1/portfolio": {
                "get": {
                    "summary": "Aggregated multi-broker portfolio separating CASH_EQUITY, CFD, and FX exposures",
                    "operationId": "getPortfolio",
                    "responses": {"200": {"description": "Aggregated portfolio snapshot in GBP"}},
                }
            },
            "/v1/reconcile": {
                "post": {
                    "summary": "Run broker reconciliation worker to resolve UNKNOWN orders and check position drift",
                    "operationId": "runReconciliation",
                    "requestBody": {
                        "required": False,
                        "content": {
                            "application/json": {
                                "example": {"broker": "ibkr", "correlation_id": "OPS-RECON-001"}
                            }
                        },
                    },
                    "responses": {"200": {"description": "Reconciliation report"}},
                }
            },
            "/v1/circuit-breakers": {
                "get": {
                    "summary": "Inspect per-broker circuit breaker state",
                    "operationId": "listCircuitBreakers",
                    "responses": {"200": {"description": "Circuit breaker snapshots"}},
                }
            },
            "/v1/audit": {
                "get": {
                    "summary": "Inspect structured audit log records (secrets redacted)",
                    "operationId": "listAudit",
                    "responses": {"200": {"description": "Audit records"}},
                }
            },
            "/v1/faults": {
                "post": {
                    "summary": "Inject or clear deterministic fixture faults (offline_sim only)",
                    "operationId": "manageFaults",
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "example": {"broker": "ibkr", "fault": "DROP_AFTER_ACCEPT", "count": 1}
                            }
                        },
                    },
                    "responses": {"200": {"description": "Fault injection applied"}},
                }
            },
            "/openapi.json": {
                "get": {
                    "summary": "OpenAPI 3.1.0 specification JSON",
                    "operationId": "getOpenApi",
                    "responses": {"200": {"description": "OpenAPI document"}},
                }
            },
            "/dashboard": {
                "get": {
                    "summary": "Interactive local operations dashboard (HTML)",
                    "operationId": "getDashboard",
                    "responses": {"200": {"description": "HTML dashboard"}},
                }
            },
        },
        "components": {
            "schemas": {
                "OrderIntentRequest": {
                    "type": "object",
                    "required": [
                        "client_id",
                        "idempotency_key",
                        "target_broker",
                        "canonical_symbol",
                        "side",
                        "quantity",
                        "order_type",
                    ],
                    "properties": {
                        "client_id": {"type": "string"},
                        "idempotency_key": {"type": "string"},
                        "target_broker": {
                            "type": "string",
                            "enum": ["ibkr", "trading212", "ig", "saxo", "oanda"],
                        },
                        "canonical_symbol": {"type": "string"},
                        "side": {"type": "string", "enum": ["BUY", "SELL"]},
                        "quantity": {"type": "string", "description": "Exact Decimal string"},
                        "order_type": {
                            "type": "string",
                            "enum": ["MARKET", "LIMIT", "STOP", "STOP_LIMIT", "TRAILING_STOP", "MARKET_IF_TOUCHED"],
                        },
                        "time_in_force": {"type": "string", "enum": ["DAY", "GTC", "IOC", "FOK"]},
                        "limit_price": {"type": ["string", "null"], "description": "Exact Decimal string"},
                        "stop_price": {"type": ["string", "null"], "description": "Exact Decimal string"},
                        "expected_product_class": {
                            "type": ["string", "null"],
                            "enum": ["CASH_EQUITY", "CFD", "FX", None],
                        },
                        "account_type": {
                            "type": ["string", "null"],
                            "enum": ["CASH", "ISA", "MARGIN", "CFD", "FX_MARGIN", None],
                        },
                        "short_sale": {"type": "boolean", "default": False},
                        "guaranteed_stop": {"type": "boolean", "default": False},
                        "correlation_id": {"type": ["string", "null"]},
                    },
                }
            }
        },
    }
