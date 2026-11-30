"""Synthetic calendar, London presentation and DST handling."""

from __future__ import annotations

from datetime import date, datetime, timezone

import pytest

from uk_trading.domain.calendar import XLON_SYNTHETIC_2026 as XLON
from uk_trading.domain.calendar import get_calendar, london_display
from uk_trading.domain.errors import ValidationFailure


def test_session_in_winter_is_gmt():
    session = XLON.session_utc(date(2026, 11, 27))
    assert session["open"] == datetime(2026, 11, 27, 8, 0, tzinfo=timezone.utc)
    assert session["close"] == datetime(2026, 11, 27, 16, 30, tzinfo=timezone.utc)


def test_session_in_summer_is_bst_one_hour_earlier_in_utc():
    session = XLON.session_utc(date(2026, 6, 1))
    assert session["open"] == datetime(2026, 6, 1, 7, 0, tzinfo=timezone.utc)
    assert session["close"] == datetime(2026, 6, 1, 15, 30, tzinfo=timezone.utc)


def test_dst_transition_weeks_use_the_correct_offset():
    # Clocks go forward on Sunday 29 March 2026 and back on Sunday 25 October 2026.
    assert XLON.session_utc(date(2026, 3, 27))["open"].hour == 8   # Friday before: GMT
    assert XLON.session_utc(date(2026, 3, 30))["open"].hour == 7   # Monday after: BST
    assert XLON.session_utc(date(2026, 10, 23))["open"].hour == 7  # Friday before: BST
    assert XLON.session_utc(date(2026, 10, 26))["open"].hour == 8  # Monday after: GMT


def test_open_checks_weekends_holidays_and_boundaries():
    assert XLON.is_open(datetime(2026, 11, 27, 9, 30, tzinfo=timezone.utc))
    assert not XLON.is_open(datetime(2026, 11, 27, 7, 59, tzinfo=timezone.utc))
    assert not XLON.is_open(datetime(2026, 11, 27, 16, 30, tzinfo=timezone.utc))  # close is exclusive
    assert not XLON.is_open(datetime(2026, 11, 28, 10, 0, tzinfo=timezone.utc))   # Saturday
    assert not XLON.is_open(datetime(2026, 12, 25, 10, 0, tzinfo=timezone.utc))   # synthetic holiday
    # 07:30 UTC is inside the session in summer (08:30 BST) but not in winter.
    assert XLON.is_open(datetime(2026, 6, 1, 7, 30, tzinfo=timezone.utc))
    assert not XLON.is_open(datetime(2026, 11, 27, 7, 30, tzinfo=timezone.utc))


def test_naive_and_unknown_inputs_are_rejected():
    with pytest.raises(ValidationFailure):
        XLON.is_open(datetime(2026, 11, 27, 9, 30))
    with pytest.raises(ValidationFailure):
        XLON.session_utc(date(2026, 12, 25))
    with pytest.raises(ValidationFailure):
        get_calendar("XNYS-REAL")


def test_london_display_labels_gmt_and_bst():
    assert london_display(datetime(2026, 11, 27, 9, 30, tzinfo=timezone.utc)) == "27 Nov 2026 09:30 GMT"
    assert london_display(datetime(2026, 6, 1, 9, 30, tzinfo=timezone.utc)) == "01 Jun 2026 10:30 BST"
