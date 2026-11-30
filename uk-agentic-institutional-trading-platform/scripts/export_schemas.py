#!/usr/bin/env python3
"""Export the shared contracts as versioned JSON Schemas (draft 2020-12).

``--check`` fails if the committed schemas differ from the models, which keeps
the Python models, the published schemas and the TypeScript/Rust validation
fixtures from drifting apart.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from uk_trading.domain.models import CONTRACT_MODELS, SCHEMA_VERSION

ROOT = Path(__file__).resolve().parents[1]
SCHEMA_DIR = ROOT / "contracts" / "schemas"


def render() -> dict:
    out = {}
    for name, model in sorted(CONTRACT_MODELS.items()):
        schema = model.model_json_schema(mode="serialization")
        schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
        schema["$id"] = f"https://trading-uk.example/contracts/{SCHEMA_VERSION}/{name}.schema.json"
        schema["x-schema-version"] = SCHEMA_VERSION
        out[f"{name}.schema.json"] = json.dumps(schema, indent=2, sort_keys=True) + "\n"
    return out


def main() -> int:
    check = "--check" in sys.argv[1:]
    rendered = render()
    SCHEMA_DIR.mkdir(parents=True, exist_ok=True)
    drift = []
    for filename, text in rendered.items():
        path = SCHEMA_DIR / filename
        if check:
            if not path.is_file() or path.read_text(encoding="utf-8") != text:
                drift.append(filename)
        else:
            path.write_text(text, encoding="utf-8")
    stale = sorted(p.name for p in SCHEMA_DIR.glob("*.schema.json") if p.name not in rendered)
    if check and (drift or stale):
        print(f"schema drift: changed={drift} stale={stale}; run scripts/export_schemas.py")
        return 1
    print(f"{len(rendered)} schemas {'verified' if check else 'written'} (version {SCHEMA_VERSION})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
