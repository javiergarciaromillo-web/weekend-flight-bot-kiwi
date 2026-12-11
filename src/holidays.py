"""NCIA The Hague calendar transcribed from the supplied official holiday PDF.

No public-holiday inference: only published NCIA dates are treated as holidays.
"""
from datetime import date, timedelta
import json
from pathlib import Path
import re
from src.planner import allowed_pair

CALENDAR_FILE = Path(__file__).resolve().parents[1] / "config" / "ncia_holidays.json"


def load_calendar(path=CALENDAR_FILE):
    """Load explicitly confirmed office calendars, not national holidays guessed ahead."""
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    events = {}
    years = set()
    for year, entry in payload["years"].items():
        if not re.fullmatch(r"[0-9]{4}", year) or not str(entry["source"]).strip():
            raise ValueError(f"Unverified NCIA calendar year: {year}")
        if not entry["dates"]:
            raise ValueError(f"Empty NCIA calendar: {year}")
        years.add(int(year))
        for raw, event in entry["dates"].items():
            day = date.fromisoformat(raw)
            if day.isoformat() != raw or day.year != int(year) or not re.fullmatch(
                r"[a-z][a-z0-9_]*", event
            ):
                raise ValueError(f"Invalid NCIA holiday entry: {raw}")
            events[day] = event
    return events, frozenset(years)


HOLIDAY_EVENTS, CONFIRMED_HOLIDAY_YEARS = load_calendar()
HOLIDAYS = set(HOLIDAY_EVENTS)


def known_calendar(outbound, inbound):
    return all(year in CONFIRMED_HOLIDAY_YEARS
               for year in range(outbound.year, inbound.year + 1))


def holiday_signature(outbound, inbound):
    """Stable named events; None means the office calendar is not confirmed."""
    if not known_calendar(outbound, inbound):
        return None
    return tuple(sorted({event for day, event in HOLIDAY_EVENTS.items()
                         if outbound <= day <= inbound}))


def is_free_day(day):
    return day.weekday() >= 5 or day in HOLIDAYS


def outbound_dates_for_weekend(saturday):
    """Thursday/Friday normally; shift to the working eve of a Friday holiday block.

    Holiday weekdays themselves are available at any time. Limit the weekly
    options to Monday-Friday; multi-week breaks are covered by holiday pairs.
    """
    friday = saturday - timedelta(days=1)
    thursday = friday - timedelta(days=1)
    first = friday
    if friday in HOLIDAYS:
        while first.weekday() > 0 and first - timedelta(days=1) in HOLIDAYS:
            first -= timedelta(days=1)
    earliest = min(thursday, max(saturday - timedelta(days=5),
                                first - timedelta(days=1)))
    return [earliest + timedelta(days=i)
            for i in range((friday - earliest).days + 1)]


def inbound_dates_for_weekend(saturday):
    """Sunday/Monday normally; extend through Monday holidays to the next workday."""
    sunday = saturday + timedelta(days=1)
    monday = sunday + timedelta(days=1)
    last = monday
    if monday in HOLIDAYS:
        while is_free_day(last):
            last += timedelta(days=1)
    elif monday + timedelta(days=1) in HOLIDAYS:
        # Example: NCIA King's Day Tuesday 27 April 2027. A Monday TT can
        # extend the family weekend; a Wednesday early return can avoid more TT.
        last = monday + timedelta(days=2)
        while is_free_day(last):
            last += timedelta(days=1)
    return [sunday + timedelta(days=i)
            for i in range((last - sunday).days + 1)]


def is_morning_return_workday(day):
    """Monday's before-09:00 arrival window follows consecutive Monday holidays."""
    if is_free_day(day):
        return False
    if day.weekday() == 0:
        return True
    monday = day - timedelta(days=day.weekday())
    if day.weekday() == 2 and monday + timedelta(days=1) in HOLIDAYS:
        return True
    return monday in HOLIDAYS and all(
        is_free_day(monday + timedelta(days=i)) for i in range(day.weekday())
    )


def workdays_affected(outbound, inbound):
    """Dates requiring an absence arrangement after evening departure.

Departure on a working day assumes work before a >=17:00 flight. Return on a
working day is conservatively counted; this is not an approved leave balance.
"""
    return sum(not is_free_day(outbound + timedelta(days=i))
               for i in range(1, (inbound-outbound).days+1))


def holiday_dates(outbound, inbound):
    return sorted(d for d in HOLIDAYS if outbound <= d <= inbound)


def generate_holiday_pairs(start_date, horizon_days=180, max_workdays=5):
    """Sample bridges within horizon, including up to five working days.

The last day must also be within the search horizon. Depart on the eve of the
free block or up to two days earlier; return on its final day or up to two days
later. Retain one longest option per workday cost per distinct free block.
"""
    end = start_date + timedelta(days=horizon_days)
    blocks = set()
    for holiday in sorted(HOLIDAYS):
        if not start_date <= holiday <= end:
            continue
        first = last = holiday
        while is_free_day(first - timedelta(days=1)):
            first -= timedelta(days=1)
        while is_free_day(last + timedelta(days=1)):
            last += timedelta(days=1)
        blocks.add((first, last))
    pairs = set()
    for first, last in sorted(blocks):
        choices = {}
        for before in range(8):
            outbound = first - timedelta(days=1+before)
            for after in range(8):
                inbound = last + timedelta(days=after)
                if not (start_date <= outbound < inbound <= end):
                    continue
                cost = workdays_affected(outbound, inbound)
                if cost > max_workdays:
                    continue
                pair = (outbound, inbound)
                old = choices.get(cost)
                if old is None or (inbound-outbound).days > (old[1]-old[0]).days:
                    choices[cost] = pair
        pairs.update(choices.values())
    return sorted(pair for pair in pairs if allowed_pair(*pair))
