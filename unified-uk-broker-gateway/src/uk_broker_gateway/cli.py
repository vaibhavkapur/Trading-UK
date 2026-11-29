"""Command-line interface for the Unified UK Broker Gateway."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import List, Optional

from .application.gateway import UnifiedBrokerGateway
from .config import load_config
from .demo import default_config_path, run_portfolio_demo
from .http_api import run_http_server
from .openapi_spec import build_openapi_spec


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="uk-broker-gateway",
        description="Unified UK Broker Gateway (offline-first multi-broker prototype).",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=default_config_path(),
        help="Path to gateway JSON config file (default: configs/offline_gateway.json).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("demo", help="Run the offline multi-broker comparison and fault-recovery demo.")
    sub.add_parser("check-config", help="Validate configuration and live-endpoint safety guardrails.")
    sub.add_parser("capabilities", help="Print the broker capability registry as JSON.")

    openapi_p = sub.add_parser("export-openapi", help="Export or validate the OpenAPI 3.1 JSON specification.")
    openapi_p.add_argument("--out", type=Path, default=None, help="Optional output file path.")
    openapi_p.add_argument("--check", action="store_true", help="Validate required OpenAPI paths and exit.")

    serve_p = sub.add_parser("serve", help="Run the local HTTP API and operations dashboard server.")
    serve_p.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1).")
    serve_p.add_argument("--port", type=int, default=8080, help="Bind port (default: 8080).")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "demo":
        run_portfolio_demo(args.config)
        return 0

    if args.command == "check-config":
        cfg = load_config(args.config)
        print(
            json.dumps(
                {
                    "status": "VALID",
                    "config_version": cfg.config_version,
                    "environment": cfg.environment,
                    "allow_live_brokers": cfg.allow_live_brokers,
                    "brokers": sorted(b.value for b in cfg.brokers),
                },
                indent=2,
            )
        )
        return 0

    if args.command == "capabilities":
        gw = UnifiedBrokerGateway.from_config_file(args.config)
        try:
            print(json.dumps(gw.list_capabilities(), indent=2))
        finally:
            gw.close()
        return 0

    if args.command == "export-openapi":
        spec = build_openapi_spec()
        if args.check:
            required = {"/health", "/v1/capabilities", "/v1/orders", "/v1/portfolio", "/v1/reconcile"}
            missing = required - set(spec.get("paths", {}).keys())
            if missing:
                print(f"Missing required OpenAPI paths: {sorted(missing)}", file=sys.stderr)
                return 1
            print(f"OpenAPI {spec['openapi']} specification valid ({len(spec['paths'])} paths).")
            return 0
        serialized = json.dumps(spec, indent=2)
        if args.out is not None:
            args.out.write_text(serialized + "\n", encoding="utf-8")
            print(f"Wrote OpenAPI specification to {args.out}")
        else:
            print(serialized)
        return 0

    if args.command == "serve":
        gw = UnifiedBrokerGateway.from_config_file(args.config)
        try:
            run_http_server(gw, host=args.host, port=args.port)
        finally:
            gw.close()
        return 0

    parser.error(f"Unknown command: {args.command}")
    return 2
