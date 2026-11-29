from __future__ import annotations

from datetime import datetime, time, timedelta
from typing import Tuple
from zoneinfo import ZoneInfo

from gbp_fx.models import SessionName, ensure_utc


LONDON_TZ = ZoneInfo("Europe/London")
NEW_YORK_TZ = ZoneInfo("America/New_York")
TOKYO_TZ = ZoneInfo("Asia/Tokyo")


def is_fx_weekend_closed(ts_utc: datetime) -> bool:
    """Return True if timestamp falls inside the global FX weekend closure.

    Spot FX closes Friday 17:00 America/New_York and reopens Sunday 17:00
    America/New_York. Evaluating in America/New_York automatically handles
    US EST/EDT Daylight Saving Time shifts (21:00 UTC in EDT vs 22:00 UTC in EST).
    """
    ny = ensure_utc(ts_utc).astimezone(NEW_YORK_TZ)
    wd = ny.weekday()  # Mon=0 .. Fri=4, Sat=5, Sun=6
    if wd == 5:
        return True
    if wd == 4 and ny.time() >= time(17, 0):
        return True
    if wd == 6 and ny.time() < time(17, 0):
        return True
    return False


def is_rollover_blackout(ts_utc: datetime, half_window_minutes: int = 10) -> bool:
    """Return True inside [16:50, 17:10) America/New_York daily rollover window.

    During the 17:00 New York bank cutoff, liquidity thins and spreads widen
    sharply; execution controls can block non-emergency fills in this window.
    """
    if is_fx_weekend_closed(ts_utc):
        return False
    ny = ensure_utc(ts_utc).astimezone(NEW_YORK_TZ)
    if ny.weekday() == 6 and ny.time() < time(17, half_window_minutes):
        return True  # Sunday open thin-liquidity window
    minutes_from_midnight = ny.hour * 60 + ny.minute
    rollover_minute = 17 * 60
    return abs(minutes_from_midnight - rollover_minute) < half_window_minutes


def classify_session(ts_utc: datetime) -> SessionName:
    """Classify a UTC timestamp into an FX liquidity session with DST awareness."""
    utc_dt = ensure_utc(ts_utc)
    if is_fx_weekend_closed(utc_dt):
        return SessionName.WEEKEND_CLOSED
    if is_rollover_blackout(utc_dt):
        return SessionName.ROLLOVER_WINDOW

    london = utc_dt.astimezone(LONDON_TZ)
    ny = utc_dt.astimezone(NEW_YORK_TZ)
    tokyo = utc_dt.astimezone(TOKYO_TZ)

    london_open = time(8, 0) <= london.time() < time(17, 0)
    ny_open = time(8, 0) <= ny.time() < time(17, 0)
    tokyo_open = time(9, 0) <= tokyo.time() < time(18, 0)

    if london_open and ny_open:
        return SessionName.LONDON_NY_OVERLAP
    if london_open:
        return SessionName.LONDON
    if ny_open:
        return SessionName.NEW_YORK
    if tokyo_open:
        return SessionName.TOKYO
    return SessionName.SYDNEY


def count_rollover_days(prev_utc: datetime, curr_utc: datetime, wednesday_triple: bool = True) -> Tuple[int, int]:
    """Count New York 17:00 rollover cutoffs crossed in (prev_utc, curr_utc].

    Returns (total_swap_days, rollover_events_crossed).
    On Wednesdays (NY local weekday == 2), spot FX T+2 settlement rolls over
    the weekend, producing a 3-day swap multiplier when wednesday_triple=True.
    """
    start_utc = ensure_utc(prev_utc)
    end_utc = ensure_utc(curr_utc)
    if end_utc <= start_utc:
        return (0, 0)

    start_ny = start_utc.astimezone(NEW_YORK_TZ)
    end_ny = end_utc.astimezone(NEW_YORK_TZ)

    # Start checking from start_ny's local calendar date
    cur_date = start_ny.date()
    end_date = end_ny.date()
    total_days = 0
    events = 0

    while cur_date <= end_date:
        # 17:00 NY local time on Mon-Thu (and Fri if a position stays open over weekend,
        # though standard FX weekend closure occurs at Fri 17:00 NY; Wed carries the weekend 3x).
        # Standard tom-next rollover accrues Mon(1), Tue(1), Wed(3), Thu(1), Fri(1) = 7 days/week.
        if cur_date.weekday() <= 4:
            cutoff_ny = datetime(
                cur_date.year,
                cur_date.month,
                cur_date.day,
                17,
                0,
                tzinfo=NEW_YORK_TZ,
            )
            cutoff_utc = ensure_utc(cutoff_ny)
            if start_utc < cutoff_utc <= end_utc:
                events += 1
                if wednesday_triple and cur_date.weekday() == 2:
                    total_days += 3
                else:
                    total_days += 1
        cur_date += timedelta(days=1)

    return (total_days, events)


def is_us_uk_dst_mismatch(ts_utc: datetime) -> bool:
    """Return True when US and UK are temporarily out of phase on DST (e.g. mid-March / late Oct)."""
    utc_dt = ensure_utc(ts_utc)
    london_dst = bool(utc_dt.astimezone(LONDON_TZ).dst())
    ny_dst = bool(utc_dt.astimezone(NEW_YORK_TZ).dst())
    return london_dst != ny_dst
