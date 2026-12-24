"""Bounded diagnostic. Calendar minima never enter flight observations."""
import re
from datetime import date, timedelta

START = date(2027, 2, 1)
STEPS = (('AMS', 300), ('AMS', 180), ('RTM', 180), ('AMS,RTM', 180))


class InvalidCalendar(ValueError):
    """Only raise with fixed labels and locally defined parameter names."""


def reason(exc):
    if isinstance(exc, InvalidCalendar):
        return str(exc)
    if isinstance(exc, RuntimeError):
        message = str(exc)
        if re.fullmatch(r'SerpApi HTTP [1-5][0-9]{2}', message):
            return message
        if message == 'Provider returned an error':
            return 'error del proveedor'
        if message == 'SerpApi unavailable':
            return 'conexión o JSON fallido'
    return 'error interno o formato desconocido'


def prices(api, origin, days, diagnostic=None):
    params = dict(engine='google_flights_calendar', departure_id=origin,
                  arrival_id='BCN', type=2, adults=1, stops=1,
                  date_range_start=str(START),
                  date_range_end=str(START + timedelta(days=days-1)),
                  currency='EUR', gl='es', hl='en', outbound_times='17,23')
    result = api('/search.json', **params)
    if not isinstance(result, dict):
        raise InvalidCalendar('respuesta mal formada')
    meta = result.get('search_metadata')
    if not isinstance(meta, dict):
        raise InvalidCalendar('faltan metadatos')
    archive = meta.get('id')
    if diagnostic is not None and isinstance(archive, str) and re.fullmatch('[a-fA-F0-9]{24}', archive):
        diagnostic['archive_id'] = archive
    info = result.get('search_information')
    if isinstance(info, dict) and info.get('flights_results_state') == 'Fully empty':
        raise InvalidCalendar('Calendar devolvió Fully empty')
    if 'error' in result:
        raise InvalidCalendar('error del proveedor')
    if meta.get('status') != 'Success':
        raise InvalidCalendar('proveedor sin estado Success')
    echo = result.get('search_parameters')
    if not isinstance(echo, dict):
        raise InvalidCalendar('faltan parámetros')
    for key in ('engine', 'departure_id', 'arrival_id', 'type'):
        if key not in echo:
            raise InvalidCalendar('falta ' + key)
    for key in params:
        if key in echo and str(echo[key]) != str(params[key]):
            raise InvalidCalendar('discrepancia en ' + key)
    rows = result.get('prices')
    if not isinstance(rows, list):
        raise InvalidCalendar('lista de precios ausente o inválida')
    if not rows:
        raise InvalidCalendar('lista de precios vacía')
    values = [None] * days
    for row in rows:
        if not isinstance(row, dict):
            raise InvalidCalendar('fila mal formada')
        try:
            i = (date.fromisoformat(row.get('outbound_date')) - START).days
        except (ValueError, TypeError):
            raise InvalidCalendar('fecha inválida') from None
        value = row.get('price')
        if not 0 <= i < days:
            raise InvalidCalendar('fecha fuera de rango')
        if row.get('return_date'):
            raise InvalidCalendar('vuelta inesperada')
        if type(value) in (float, int) and 0 < value <= 2000:
            values[i] = min(values[i] or value, value)
    if not any(values):
        raise InvalidCalendar('sin importes válidos')
    return values


def compare(ams, rtm, group):
    # Different days of collection. Agreement is indicative only.
    both = [(a, r, g) for a, r, g in zip(ams, rtm, group) if a and r]
    cheaper = [(r, g) for a, r, g in both if r < a]
    if not both:
        return 'sin fechas comunes'
    same = sum(min(a, r) == g for a, r, g in both)
    label = (f'{sum(r == g for r, g in cheaper)}/{len(cheaper)}'
             if cheaper else 'sin muestra')
    return f'mínimos {same}/{len(both)}, RTM más barato {label}'


def probe(batch, cap, api):
    from src.operations import write
    q = batch.q
    if (batch.replay or not date(2026, 12, 22) <= batch.today <= date(2027, 1, 5)
            or not 6 <= q['count'] < min(cap, q['limit']) or q['left'] <= 15):
        return
    state = q.setdefault('calendar_trial', dict(results=[], last=''))
    index = len(state['results'])
    if index >= len(STEPS) or state['last'] >= str(batch.today):
        return
    origin, days = STEPS[index]
    from src.horizon import OPERATIONAL_DAYS
    days = min(days, (batch.today - START).days + OPERATIONAL_DAYS + 1)
    if days <= 0:
        return
    state['last'] = str(batch.today)
    label = f'{origin} {days}d'
    state['results'].append(label + ' sin verificar')
    def summary():
        q['comparison'] = 'Calendar orientativo · ' + ' · '.join(state['results'])
    diagnostic = dict(day=str(batch.today), status='intento registrado sin resultado guardado')
    state.setdefault('diagnostics', []).append(diagnostic)
    summary()
    # Persist the attempted stage with the debit, even on timeout or lost write.
    batch.debit('audit')
    try:
        values = prices(api, origin, days, diagnostic)
        result = f'{label} {sum(bool(v) for v in values)}/{days}'
        if index in (1, 2):
            state[origin] = values
        if index == 3:
            result += ' · ' + (compare(state['AMS'], state['RTM'], values)
                               if 'AMS' in state and 'RTM' in state else 'sin controles')
        state['results'][-1] = result
        diagnostic['status'] = 'ok'
    except (RuntimeError, ValueError, TypeError, KeyError, AttributeError, OSError) as exc:
        diagnostic['status'] = reason(exc)
        state['results'][-1] += ' (' + diagnostic['status'] + ')'
    if index == 3:
        for key in ('AMS', 'RTM'):
            state.pop(key, None)
    summary()
    batch.version = write('ledger', q, batch.version)
