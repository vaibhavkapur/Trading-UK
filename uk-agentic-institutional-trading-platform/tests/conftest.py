"""Shared pytest fixtures."""

from __future__ import annotations

from datetime import datetime

import pytest

from tests.helpers import CLOCK
from uk_trading.config import Settings, load_settings
from uk_trading.integrations.base import CapabilityRegistry


@pytest.fixture(scope="session")
def settings(tmp_path_factory) -> Settings:
    db = tmp_path_factory.mktemp("db") / "contract.sqlite3"
    # Unit/contract tests pin the clock used by tests/helpers.py; scenario and
    # integration tests load the real offline profile instead.
    return load_settings(database_url=f"sqlite:///{db}", scenario_clock=CLOCK, scenario_id="unit-tests")


@pytest.fixture(scope="session")
def registry(settings) -> CapabilityRegistry:
    return CapabilityRegistry.load(settings)


@pytest.fixture()
def clock() -> datetime:
    return CLOCK


@pytest.fixture()
def db(tmp_path):
    """Fresh, migrated, file-backed SQLite database (real transactions, WAL)."""
    from uk_trading.persistence.db import Database

    database = Database(f"sqlite:///{tmp_path / 'ukt.sqlite3'}")
    database.migrate()
    yield database
    database.dispose()


@pytest.fixture()
def runtime(settings):
    from uk_trading.persistence.store import Runtime

    return Runtime(settings)
