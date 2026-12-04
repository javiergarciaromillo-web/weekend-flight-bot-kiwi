"""Private booking feedback: never infer a purchase from a buy recommendation."""
from datetime import date, timedelta
from html import escape
from math import isfinite
from statistics import median

from src.decisions import FILTER_VERSION

INACTIVE = frozenset({'booked', 'covered', 'skipped', 'vacation', 'visiting_nl', 'holiday_break', 'outside'})


def validate_bookings(bookings):
    """The bridge exports confirmed personal bookings only; no PNR is needed."""
    if not isinstance(bookings, list):
        raise ValueError('confirmed_bookings must be a list')
    for booking in bookings:
        if not isinstance(booking, dict) or booking.get('status') != 'confirmed':
            raise ValueError('Only confirmed bookings are accepted')
        sat = date.fromisoformat(booking['weekend'])
        if sat.weekday() != 5:
            raise ValueError('Invalid booking weekend')
        out = date.fromisoformat(booking['outbound']) if booking.get('outbound') else None
        back = date.fromisoformat(booking['inbound']) if booking.get('inbound') else None
        if not (out or back) or (out and out > sat) or (back and back < sat):
            raise ValueError('Invalid booking dates')
        if out and back and out >= back:
            raise ValueError('Invalid trip interval')
        if booking.get('purchased_on'):
            bought = date.fromisoformat(booking['purchased_on'])
            if bought > min(d for d in (out, back) if d):
                raise ValueError('Purchase after travel')
        amount = booking.get('paid_fare_eur')
        if amount is not None and (type(amount) not in (int, float) or not isfinite(amount) or amount <= 0):
            raise ValueError('Invalid paid fare')
    return bookings


def apply_confirmed_bookings(plan, bookings):
    """Mark only explicit confirmed legs; a partial booking is not a full trip."""
    validate_bookings(bookings)
    result = {**plan, 'weekends': dict(plan.get('weekends', {})),
              'confirmed_bookings': bookings}
    legs = {}
    for b in bookings:
        item = legs.setdefault(b['weekend'], {'outbound': set(), 'inbound': set()})
        for leg in ('outbound', 'inbound'):
            if b.get(leg):
                item[leg].add(b[leg])
        if b.get('outbound') and b.get('inbound'):
            sat = date.fromisoformat(b['weekend']) + timedelta(days=7)
            while sat < date.fromisoformat(b['inbound']):
                result['weekends'][str(sat)] = 'covered'
                sat += timedelta(days=7)
    partial = {}
    for sat, item in legs.items():
        if all(item.values()):
            result['weekends'][sat] = 'booked'
        elif result['weekends'].get(sat) not in INACTIVE:
            partial[sat] = {leg: sorted(values) for leg, values in item.items()}
    result['partial_weekends'] = partial
    return result


def weekend_active(plan, saturday):
    plan = plan or {}
    key = str(saturday)
    if plan.get('required_from') and key < plan['required_from']:
        return False
    if plan.get('required_until') and key > plan['required_until']:
        return False
    return (plan.get('weekends', {}).get(key) not in INACTIVE
            and key not in plan.get('partial_weekends', {}))


def trip_active(plan, outbound, inbound):
    """Do not promote a trip overlapping even one already covered Saturday."""
    sat = outbound + timedelta(days=(5 - outbound.weekday()) % 7)
    if sat > inbound:
        return weekend_active(plan, sat)
    while sat <= inbound:
        if not weekend_active(plan, sat):
            return False
        sat += timedelta(days=7)
    return True


def partial_leg_options(plan, trips):
    """Only show the missing leg of alternatives compatible with the booked date."""
    options = []
    for sat, legs in sorted((plan or {}).get('partial_weekends', {}).items()):
        if bool(legs['outbound']) == bool(legs['inbound']):
            continue
        fixed = 'outbound' if legs['outbound'] else 'inbound'
        missing = 'inbound' if fixed == 'outbound' else 'outbound'
        rows = []
        for t in trips:
            if str(t[fixed]) not in legs[fixed]:
                continue
            # Restrict to the same weekend, not a joined two-weekend itinerary.
            if not (t['outbound'] <= date.fromisoformat(sat) <= t['inbound']):
                continue
            if (t['inbound'] - t['outbound']).days > 8:
                continue
            if any(not weekend_active({**plan, 'partial_weekends': {}}, d)
                   for d in (date.fromisoformat(sat),)):
                continue
            rows.extend((t[missing], r) for r in t['inc' if missing == 'inbound' else 'out'])
        best = min(rows, key=lambda x: x[1]['price'], default=None)
        options.append((sat, missing, best))
    return options


def render_partial_bookings(plan, trips):
    options = partial_leg_options(plan, trips)
    if not options:
        return ''
    html = ['<h2>Reservas parciales: solo trayectos pendientes</h2>']
    for sat, missing, best in options:
        label = 'vuelta' if missing == 'inbound' else 'ida'
        html.append(f'<p>Fin de semana {escape(sat)} · solo falta {label}. ')
        if best:
            day, row = best
            url = escape(row.get('source_url') or '#', quote=True)
            html.append(f'{day} · {escape(row.get("airline") or "")} · '
                        f'{escape(row.get("origin") or "")}→{escape(row.get("destination") or "")} · '
                        f'<a href="{url}">{row["price"]:.0f} €</a>. Confirmar horario, TT y tarifa final.')
        else:
            html.append('Sin tarifa compatible verificada hoy.')
        html.append('</p>')
    return ''.join(html)


def review_purchases(bookings, history, as_of):
    """Actual base fare vs observed alternatives for identical dates; not the same flight."""
    results = []
    for b in bookings:
        if not all(b.get(k) for k in ('outbound', 'inbound', 'purchased_on', 'paid_fare_eur')):
            continue
        # Explicit basis avoids comparing all-in paid cost to scraper base fares.
        if b.get('fare_basis') != 'comparable_base_fare':
            continue
        if b['purchased_on'] >= str(as_of):
            continue
        quotes = {}
        for r in history:
            price = r.get('price')
            if (r.get('outbound') == b['outbound'] and r.get('inbound') == b['inbound']
                    and r.get('coverage_complete') and r.get('filter_version') == FILTER_VERSION
                    and type(price) in (int, float) and isfinite(price) and price > 0
                    and b['purchased_on'] < r['run_date'] < min(str(as_of), b['outbound'])):
                quotes[r['run_date']] = price
        if not quotes:
            continue
        paid = b['paid_fare_eur']
        results.append(dict(outbound=b['outbound'], inbound=b['inbound'],
                            paid=paid, lead_days=(date.fromisoformat(b['outbound']) -
                                                   date.fromisoformat(b['purchased_on'])).days,
                            later_days=len(quotes), later_min=min(quotes.values()),
                            later_median=median(quotes.values()),
                            possible_saving=round(max(0, paid-min(quotes.values())), 2),
                            median_difference=round(median(quotes.values())-paid, 2),
                            final=b['outbound'] < str(as_of)))
    return results


def render_purchase_review(plan, history, as_of):
    if 'confirmed_bookings' not in (plan or {}):
        return ''
    results = review_purchases(plan['confirmed_bookings'], history, as_of)
    html = ['<h2>Aprendizaje de tus compras confirmadas</h2>']
    if not results:
        html.append('<p>Todavía no hay compras con tarifa base comparable y observaciones posteriores suficientes.</p>')
    for item in results[-5:]:
        html.append(f'<p>{item["outbound"]} → {item["inbound"]} · pagado {item["paid"]:.0f} € '
                    f'con {item["lead_days"]} días de antelación · mínimo posterior observado '
                    f'{item["later_min"]:.0f} € · mediana posterior {item["later_median"]:.0f} € '
                    f'({item["later_days"]} días observados; {"cerrado" if item["final"] else "provisional"}).</p>')
    html.append('<p>Compara alternativas aceptables de las mismas fechas, no necesariamente el mismo vuelo. '
                'No equivale a ahorro realizado ni garantiza disponibilidad futura.</p>')
    return ''.join(html)
