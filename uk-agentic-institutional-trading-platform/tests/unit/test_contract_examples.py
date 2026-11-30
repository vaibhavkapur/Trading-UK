"""Shared contract fixtures validate identically through pydantic and JSON Schema.

The TypeScript suite validates the same files with Ajv against the same
published schemas (``frontend/src/contracts/contracts.test.ts``).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from uk_trading.config import PLATFORM_ROOT
from uk_trading.domain.models import CONTRACT_MODELS

EXAMPLES = PLATFORM_ROOT / "contracts" / "examples"
SCHEMAS = PLATFORM_ROOT / "contracts" / "schemas"


def _load(folder: str):
    return [json.loads(p.read_text()) | {"_file": p.name} for p in sorted((EXAMPLES / folder).glob("*.json"))] \
        if hasattr(dict, "__or__") else [dict(json.loads(p.read_text()), _file=p.name)
                                         for p in sorted((EXAMPLES / folder).glob("*.json"))]


def _examples(folder: str):
    return [dict(json.loads(p.read_text()), _file=p.name) for p in sorted((EXAMPLES / folder).glob("*.json"))]


def _schema_errors(contract: str, document) -> list:
    schema = json.loads((SCHEMAS / f"{contract}.schema.json").read_text())
    Draft202012Validator.check_schema(schema)
    return list(Draft202012Validator(schema).iter_errors(document))


@pytest.mark.parametrize("example", _examples("valid"), ids=lambda e: e["_file"])
def test_valid_examples_pass_both_validators_and_round_trip(example):
    contract, document = example["contract"], example["document"]
    assert _schema_errors(contract, document) == []
    model = CONTRACT_MODELS[contract].model_validate(document)
    again = CONTRACT_MODELS[contract].model_validate(json.loads(model.model_dump_json()))
    assert again == model and again.canonical_hash() == model.canonical_hash()


@pytest.mark.parametrize("example", _examples("invalid"), ids=lambda e: e["_file"])
def test_invalid_examples_are_rejected(example):
    contract, document = example["contract"], example["document"]
    with pytest.raises(ValidationError):
        CONTRACT_MODELS[contract].model_validate(document)
    schema_errors = _schema_errors(contract, document)
    if example["layer"] == "schema":
        assert schema_errors, f"{example['name']}: JSON Schema alone must reject this ({example['reason']})"


def test_example_set_covers_the_execution_critical_contracts():
    covered = {e["contract"] for e in _examples("valid")}
    assert {"OrderProposal", "Approval", "Order", "ExecutionReport", "Fill", "JournalEntry",
            "EventEnvelope", "PolicyDecision", "Quote", "FXRate", "Instrument"} <= covered
    assert len(_examples("invalid")) >= 15
    assert Path(SCHEMAS / "Order.schema.json").is_file()
