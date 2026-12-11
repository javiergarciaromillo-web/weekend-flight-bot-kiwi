"""Descriptive price learning from real, timestamped eligible fare quotes.

Context comparisons are by identical weekday pattern, holiday status and
booking-horizon bucket, aggregated by *independent travel week* to avoid
overweighting daily repeats. A genuine optimum booking lead-time requires
matured travel-date trajectories, never today's unseen future prices.
No external fuel figures are fabricated or imputed.
"""
from collections import defaultdict
from datetime import date
from statistics import median
from math import isfinite
from src.holidays import holiday_signature, known_calendar

from src.decisions import FILTER_VERSION
from src.family import weekend_of

# Booking lead-time intervals: [first, last], in days ahead of outbound.
LEAD_BUCKETS = (
    (0, 13), (14, 27), (28, 41), (42, 55), (56, 83),
    (84, 111), (112, 167), (168, 223), (224, 300), (301, 365),
)
MIN_CONTEXT_WEEKENDS = 6
MIN_MATURE_WEEKENDS = 8


def _date(value):
    return value if isinstance(value, date) else date.fromisoformat(str(value))


def lead_bucket(days):
    for first, last in LEAD_BUCKETS:
        if first <= days <= last:
            return (first, last)
    return None


def _month_gap(a, b):
    gap = abs(a - b)
    return min(gap, 12 - gap)


def _valid_records(records, as_of):
    cutoff = _date(as_of)
    for row in records:
        try:
            quote_day = _date(row['run_date'])
            outbound = _date(row['outbound'])
            inbound = _date(row['inbound'])
            price = float(row['price'])
            calendar_events = holiday_signature(outbound, inbound)
            if (calendar_events is None or not isfinite(price)
                    or not row.get('coverage_complete')
                    or row.get('filter_version') != FILTER_VERSION
                    or quote_day >= cutoff or quote_day >= outbound
                    or outbound >= inbound or price <= 0
                    or lead_bucket((outbound - quote_day).days) is None):
                continue
            yield dict(quoted=quote_day, out=outbound, back=inbound,
                       weekend=weekend_of(outbound), price=price,
                       holiday=bool(row.get('holiday', False)),
                       events=calendar_events,
                       bucket=lead_bucket((outbound-quote_day).days))
        except (KeyError, TypeError, ValueError, OverflowError):
            continue


def comparable_price(outbound, inbound, price, holiday, records, as_of):
    """Market-level price context, not a projection of a future price.

    Exact stay weekday pattern and same holiday class are mandatory. First
    try nearby travel months, then fall back to all months *explicitly*
    without falsely claiming seasonality is adjusted. Never use the
    candidate's own date or future quotes as its benchmark.
    """
    out = _date(outbound)
    back = _date(inbound)
    bucket = lead_bucket((out - _date(as_of)).days)
    events = holiday_signature(out, back)
    if (events is None or bool(events) != bool(holiday) or
            price is None or not isfinite(price) or bucket is None or price <= 0):
        return None
    choices = []
    for record in _valid_records(records, as_of):
        if (record['bucket'] != bucket
                or record['out'].weekday() != out.weekday()
                or record['back'].weekday() != back.weekday()
                or record['holiday'] != bool(holiday)
                or record['events'] != events
                or record['weekend'] == weekend_of(out)
                or (record['back']-record['out']).days != (back-out).days):
            continue
        choices.append(record)

    for seasonal in ((True,) if events else (True, False)):
        grouped = defaultdict(list)
        for record in choices:
            if seasonal and not events and _month_gap(record['out'].month, out.month) > 1:
                continue
            grouped[record['weekend']].append(record['price'])
        if len(grouped) < MIN_CONTEXT_WEEKENDS:
            continue
        peers = sorted(median(prices) for prices in grouped.values())
        reference = median(peers)
        below = sum(v <= price for v in peers)
        return {
            'reference': round(reference, 2),
            'vs_reference_pct': round((price/reference-1)*100, 1),
            'percentile': round(100*below/len(peers)),
            'independent_weekends': len(peers),
            'lead_days': bucket,
            'seasonally_matched': seasonal,
            'context': ('mismo festivo NCIA' if events else
                        'fechas de meses cercanos' if seasonal else
                        'todos los meses; estacionalidad no calibrada'),
            'favourable': price <= sorted(peers)[max(0, (len(peers)-1)//4)],
        }
    return None


def _matches_window_context(item, month, pattern, holiday, target_stay):
    if target_stay is not None:
        out, back = map(_date, target_stay)
        events = holiday_signature(out, back)
        if (events is None or item['events'] != events
                or item['holiday'] != bool(events)
                or item['back'] - item['out'] != back - out):
            return False
        if events:
            month = None  # The same movable NCIA event can cross a month boundary.
    return not (
        (month is not None and _month_gap(item['out'].month, month) > 1)
        or (pattern is not None and
            (item['out'].weekday(), item['back'].weekday()) != tuple(pattern))
        or (holiday is not None and item['holiday'] != bool(holiday))
    )


def booking_window_evidence(records, as_of, min_weekends=MIN_MATURE_WEEKENDS,
                            travel_month=None, weekday_pattern=None, holiday=None,
                            target_stay=None):
    """Learn only from *already departed* trips with 3+ observed lead bins.

    Paired comparisons prevent apparent optima caused by different target
    weekends falling in different booking-horizon buckets. Regret is
    relative to the *observed* minimum, not the unknowable market minimum.
    """
    as_of = _date(as_of)
    routes = defaultdict(lambda: defaultdict(list))
    for item in _valid_records(records, as_of):
        if item['out'] >= as_of:
            continue
        if not _matches_window_context(item, travel_month, weekday_pattern,
                                       holiday, target_stay):
            continue
        key = (item['out'], item['back'])
        routes[key][item['bucket']].append(item['price'])
    return matched_window_summary(routes, min_weekends)


def matched_window_summary(routes, min_weekends=MIN_MATURE_WEEKENDS):
    """Compare lead bands on the same independent dates, not mixed cohorts.

    Choose the widest supported matched set by coverage, never by price.
    Multiple alternatives for a single weekend contribute at most one vote.
    """
    from itertools import combinations
    eligible = {key: {band: median(values) for band, values in bins.items()}
                for key, bins in routes.items() if len(bins) >= 3}
    independent = {weekend_of(key[0]) for key in eligible}
    base = dict(status='insufficient', mature_trips=len(independent),
                minimum_needed=min_weekends, bands=[])
    if len(independent) < min_weekends:
        return base
    supported = sorted({band for bins in eligible.values() for band in bins})
    supported = [band for band in supported if len({weekend_of(k[0]) for k, bins in eligible.items()
                                                     if band in bins}) >= min_weekends]
    chosen = None
    for size in range(len(supported), 1, -1):
        for bands in combinations(supported, size):
            common = {key: bins for key, bins in eligible.items() if all(b in bins for b in bands)}
            weeks = {weekend_of(k[0]) for k in common}
            if len(weeks) >= min_weekends and (chosen is None or len(weeks) > chosen[0]):
                chosen = (len(weeks), bands, common)
        if chosen:
            break
    if not chosen:
        return base
    count, bands, common = chosen
    deviations = {band: defaultdict(list) for band in bands}
    for key, bins in common.items():
        minimum = min(bins[b] for b in bands)
        for band in bands:
            deviations[band][weekend_of(key[0])].append(100*(bins[band]/minimum-1))
    output = [dict(range_days=band, journeys=count,
                   median_above_observed_best_pct=round(median(median(v) for v in deviations[band].values()), 1))
              for band in bands]
    output.sort(key=lambda r: (r['median_above_observed_best_pct'], r['range_days']))
    return dict(status='observational', mature_trips=len(independent),
                minimum_needed=min_weekends, matched_weekends=count, bands=output)


def provisional_window_evidence(records, as_of, travel_month=None,
                                weekday_pattern=None, holiday=None, target_stay=None):
    """Early paired observations of future journeys; never call them an optimum."""
    today = _date(as_of)
    routes = defaultdict(lambda: defaultdict(list))
    for item in _valid_records(records, today):
        if item['out'] <= today:
            continue
        if not _matches_window_context(item, travel_month, weekday_pattern,
                                       holiday, target_stay):
            continue
        routes[(item['out'], item['back'])][item['bucket']].append(item['price'])
    evidence = matched_window_summary(routes)
    return dict(status='provisional' if evidence['status'] == 'observational' else 'insufficient',
                tracked_weekends=evidence['mature_trips'], bands=evidence['bands'])


def market_movement(records, as_of, min_weekends=6):
    """Broad directional indicator from SAME-itinerary prices across last days.

    Does not attribute the direction to fuel, politics, seasonality or fares
    that were not observed. Balances by travel weekend.
    """
    today = _date(as_of)
    recent = defaultdict(list)
    previous = defaultdict(list)
    for row in _valid_records(records, today):
        age = (today-row['quoted']).days
        if age <= 3:
            recent[(row['out'], row['back'])].append(row['price'])
        elif 4 <= age <= 10:
            previous[(row['out'], row['back'])].append(row['price'])
    diffs = defaultdict(list)
    for key in recent.keys() & previous.keys():
        before, after = median(previous[key]), median(recent[key])
        if before > 0:
            diffs[weekend_of(key[0])].append(100*(after/before-1))
    if len(diffs) < min_weekends:
        return None
    return dict(weekends=len(diffs),
                median_change_pct=round(median(median(v) for v in diffs.values()), 1),
                period='últimos 3 días frente a los 4–10 días anteriores')


def airline_window_evidence(records, as_of):
    """Separate one-way learning by airline, airport pair, weekday and season.

    Do not pool incompatible legs or call future observations mature.
    Holiday proximity is a separate context (within three calendar days).
    """
    from datetime import timedelta
    from math import isfinite
    from src.holidays import HOLIDAYS
    cutoff = _date(as_of)
    groups = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
    for row in records:
        try:
            quoted, flight = _date(row['run_date']), _date(row['leg_date'])
            price = float(row['price'])
            band = lead_bucket((flight-quoted).days)
            if (not known_calendar(flight, flight) or not band
                    or not quoted < flight < cutoff or not isfinite(price)
                    or price <= 0 or row['filter_version'] != FILTER_VERSION
                    or row.get('status') != 'ok' or not row.get('airline')):
                continue
            nearby_holiday = any(flight + timedelta(days=n) in HOLIDAYS for n in range(-3,4))
            key = (row['airline'], row['origin'], row['destination'],
                   flight.weekday(), (flight.month-1)//3+1, nearby_holiday)
            groups[key][(flight, flight)][band].append(price)
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
    results = []
    for key, routes in sorted(groups.items()):
        evidence = matched_window_summary(routes)
        results.append(dict(airline=key[0], origin=key[1], destination=key[2],
                            weekday=key[3], quarter=key[4], holiday_nearby=key[5],
                            **evidence))
    return results


def render_airline_windows(records, as_of):
    from html import escape
    evidence = airline_window_evidence(records, as_of)
    ready = [r for r in evidence if r['status'] == 'observational']
    html = ['<h2>Antelación por aerolínea y trayecto</h2>']
    if not ready:
        html.append('<p>Todavía no hay cohortes de trayectos finalizados con suficiente '
                    'histórico comparable por compañía, aeropuerto, día y trimestre.</p>')
    for item in sorted(ready, key=lambda x: -x['matched_weekends'])[:6]:
        a, b = item['bands'][0]['range_days']
        day = ('lunes','martes','miércoles','jueves','viernes','sábado','domingo')[item['weekday']]
        html.append(f'<p>{escape(item["airline"])} · {escape(item["origin"])}→'
                    f'{escape(item["destination"])} · {day} · T{item["quarter"]} · '
                    f'{"cerca de festivo" if item["holiday_nearby"] else "sin festivo cercano"} · '
                    f'mejor intervalo observado {a}–{b} días · '
                    f'{item["matched_weekends"]} fechas independientes.</p>')
    html.append('<p>Datos de ida y vuelta por separado; observacional, no garantía de ahorro '
                'ni recomendación de dividir una reserva.</p>')
    return ''.join(html)
