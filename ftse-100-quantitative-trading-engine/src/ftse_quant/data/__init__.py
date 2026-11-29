"""Point-in-time data layer: synthetic generator, SQLite store, and validation."""

from __future__ import annotations

from ftse_quant.data.store import PointInTimeStore
from ftse_quant.data.synthetic import (
    SyntheticDataset,
    export_dataset_to_fixtures,
    generate_synthetic_ftse_dataset,
    load_dataset_from_fixtures,
)
from ftse_quant.data.validation import DataValidationReport, validate_dataset, check_data_freshness

__all__ = [
    "DataValidationReport",
    "PointInTimeStore",
    "SyntheticDataset",
    "check_data_freshness",
    "export_dataset_to_fixtures",
    "generate_synthetic_ftse_dataset",
    "load_dataset_from_fixtures",
    "validate_dataset",
]
