"""Private KAIROS opportunities. Never sends messages or changes sampling.

A booking snapshot must explicitly attest coverage of the travel dates. Offers
need current, comparable, all-in EUR observations; a generic scraper/base fare,
marketing banner or old/partial search cannot qualify.
"""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
from statistics import median
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from src.booking_feedback import apply_confirmed_bookings, trip_active, validate_bookings
from src.decisions import FILTER_VERSION
from src.planner import allowed_pair

AMS_TZ = ZoneInfo('Europe/Amsterdam')
QUOTE_AGE = timedelta(hours=6)
BOOKINGS_AGE = timedelta(hours=24)
SOURCE_HOSTS = {'google.com', 'vueling.com', 'transavia.com', 'klm.com'}
HISTORY_DAYS = 30
MIN_HISTORY_DAYS = 3
MIN_SAVING = 2000  # EUR cents
MAX_ITEMS = 3


def _recent(value, now, max_age):
    try:
        ts = datetime.fromisoformat(value)
        if ts.utcoffset() is None or not timedelta(0) <= now - ts <= max_age:
            return None
        return ts.astimezone(timezone.utc)
    except (ValueError, TypeError, OverflowError):
        return None


def _money(value):
    if type(value) not in (int, float):
        return None
    exact = Decimal(str(value))
    if not exact.is_finite() or exact <= 0 or exact * 100 != int(exact * 100):
        return None
    return int(exact * 100)


def _enough(saving_cents, reference_cents):
    return saving_cents >= MIN_SAVING and saving_cents * 100 >= reference_cents * 15


def trip_complete(query_statuses, out, back):
    keys = [(a, 'BCN', out) for a in ('AMS', 'RTM')] + [('BCN', a, back) for a in ('AMS', 'RTM')]
    return all(query_statuses.get(k) in ('ok', 'filtered_empty') for k in keys)


def _booking_verified(snapshot, out, back, now):
    meta = snapshot.get('confirmed_bookings_meta')
    if not isinstance(meta, dict) or meta.get('complete') is not True:
        return False
    if not _recent(meta.get('generated_at'), now, BOOKINGS_AGE):
        return False
    try:
        validate_bookings(snapshot['confirmed_bookings'])
        return date.fromisoformat(meta['coverage_from']) <= out < back <= date.fromisoformat(meta['coverage_until'])
    except (KeyError, ValueError, TypeError, AttributeError):
        return False


def _leg_offer(row, day, expected_routes, now):
    quote = row.get('all_in_quote')
    if not isinstance(quote, dict) or quote.get('currency') != 'EUR':
        return None
    # Terms must describe the same passenger/fees/ancillary basket every time.
    if not all(isinstance(quote.get(k), str) and 0 < len(quote[k]) <= 120
               for k in ('fare_id', 'included_extras')):
        return None
    stamp = _recent(quote.get('observed_at'), now, QUOTE_AGE)
    price_cents = _money(quote.get('total'))
    if stamp is None or price_cents is None:
        return None
    route = (row.get('origin'), row.get('destination'))
    if route not in expected_routes or str(row.get('leg_date')) != str(day):
        return None
    try:
        link = urlsplit(quote.get('url', ''))
        host = link.hostname or ''
        if (link.scheme != 'https' or link.username or link.password or link.port is not None
                or not any(host == allowed or host.endswith('.' + allowed) for allowed in SOURCE_HOSTS)):
            return None
    except (ValueError, TypeError):
        return None
    # Flight number, route, date and time disambiguate the exact selected flight.
    airline, number = row.get('airline'), quote.get('flight_number')
    depart, arrive = row.get('outbound_departure'), row.get('outbound_arrival')
    if not all(isinstance(v, str) and v.strip() for v in (airline, number, depart, arrive)):
        return None
    return dict(date=str(day), origin=route[0], destination=route[1], airline=airline,
                flight_number=number, departure=depart, arrival=arrive,
                fare_id=quote['fare_id'], included_extras=quote['included_extras'],
                cents=price_cents, url=quote['url'], ts=stamp)


def _basket(legs):
    fields = ('date', 'origin', 'destination', 'airline', 'flight_number', 'departure',
              'arrival', 'fare_id', 'included_extras')
    values = ['EUR', FILTER_VERSION] + [tuple(leg[f] for f in fields) for leg in legs]
    return sha256(repr(values).encode()).hexdigest()


def _init(conn):
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS promotion_complete_quotes (
            basket TEXT, day TEXT, price_cents INTEGER, observed_at TEXT,
            PRIMARY KEY (basket, day)
        );
        CREATE TABLE IF NOT EXISTS promotion_published (
            weekend TEXT PRIMARY KEY, price_cents INTEGER, notification_id TEXT
        );
    """)


def evaluate(conn, trips, query_statuses, run_date, family_plan, feedback, *, now=None):
    """Record verified, comparable prices and return (visible, newly publishable) grouped lists."""
    now = now or datetime.now(timezone.utc)
    if now.astimezone(AMS_TZ).date() != run_date:
        return [], []
    _init(conn)
    candidates = {}
    prior = (run_date - timedelta(days=HISTORY_DAYS)).isoformat()
    for trip in trips:
        out, back = [date.fromisoformat(trip[k]) for k in ('outbound', 'inbound')]
        if not (run_date < out and allowed_pair(out, back)
                and trip_complete(query_statuses, str(out), str(back))):
            continue
        choice = feedback.get('choices', {}).get(f'{out}|{back}', {})
        if choice.get('action') == 'Descartar':
            continue
        if trip.get('tt', {}).get('requires_special_authorisation') is not False:
            continue
        selected = []
        for kind, day, routes in [('outbound', out, {('AMS','BCN'), ('RTM','BCN')}),
                                  ('inbound', back, {('BCN','AMS'), ('BCN','RTM')})]:
            choices = [row for row in trip['legs'].get(kind, []) if _money(row.get('price')) is not None]
            cheapest = min(choices, key=lambda row: row['price'], default=None)
            selected.append(_leg_offer(cheapest, day, routes, now) if cheapest else None)
        if not all(selected) or any(leg['ts'].astimezone(AMS_TZ).date() != run_date for leg in selected):
            continue
        if abs(selected[0]['ts'] - selected[1]['ts']) > timedelta(hours=1):
            continue
        basket = _basket(selected)
        fare = sum(leg['cents'] for leg in selected)
        comparable = [r[0] for r in conn.execute(
            'SELECT price_cents FROM promotion_complete_quotes WHERE basket=? AND day>=? AND day<?',
            (basket, prior, str(run_date)))]
        # Keep compatible quote observations even when bookings are unavailable;
        # no notification is inferred merely from an empty/old booking feed.
        stamp = max(leg['ts'] for leg in selected).isoformat()
        conn.execute("""INSERT INTO promotion_complete_quotes VALUES (?,?,?,?)
            ON CONFLICT(basket,day) DO UPDATE SET price_cents=excluded.price_cents,
            observed_at=excluded.observed_at WHERE excluded.observed_at>=promotion_complete_quotes.observed_at""",
            (basket, str(run_date), fare, stamp))
        if len(comparable) < MIN_HISTORY_DAYS or not _booking_verified(feedback, out, back, now):
            continue
        if not trip_active(apply_confirmed_bookings(family_plan, feedback['confirmed_bookings']), out, back):
            continue
        baseline = median(comparable)
        saving = baseline - fare
        if not _enough(saving, baseline):
            continue
        weekend = trip['weekend']
        nid = sha256(f'{weekend}|{basket}|{fare}'.encode()).hexdigest()
        item = dict(weekend=weekend, outbound=str(out), inbound=str(back), notification_id=nid,
                    fare_eur=fare / 100, reference_eur=baseline / 100, saving_eur=saving / 100,
                    price_cents=fare, sample_days=len(comparable), coverage_complete=True,
                    checked_at=stamp, expires_at=(min(leg['ts'] for leg in selected) + QUOTE_AGE).isoformat(),
                    attribution='unknown', legs=[{k:v for k,v in leg.items() if k != 'ts'} for leg in selected])
        current = candidates.get(weekend)
        if current is None or (item['saving_eur'], -fare) > (current['saving_eur'], -current['price_cents']):
            candidates[weekend] = item
    conn.commit()
    ordered = sorted(candidates.values(), key=lambda item: (-item['saving_eur'], item['outbound'], item['inbound']))
    published = {weekend: price for weekend, price in conn.execute(
        'SELECT weekend,price_cents FROM promotion_published')}
    new = [item for item in ordered if item['weekend'] not in published or
           _enough(published[item['weekend']] - item['price_cents'], published[item['weekend']])]
    return ordered[:MAX_ITEMS], new[:MAX_ITEMS]


def mark_published(conn, opportunities):
    """Only after the private Site acknowledges its commit; retries keep stable IDs."""
    if not opportunities:
        return
    _init(conn)
    conn.executemany("""INSERT INTO promotion_published VALUES (?,?,?)
        ON CONFLICT(weekend) DO UPDATE SET price_cents=excluded.price_cents,
        notification_id=excluded.notification_id WHERE excluded.price_cents<promotion_published.price_cents""",
        [(item['weekend'], item['price_cents'], item['notification_id']) for item in opportunities])
    conn.commit()
