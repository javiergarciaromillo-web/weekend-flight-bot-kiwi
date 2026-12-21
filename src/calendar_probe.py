"""Bounded diagnostic. Calendar minima never enter flight observations."""
from datetime import date, timedelta

START = date(2027, 2, 1)
STEPS = (('AMS', 300), ('AMS', 180), ('RTM', 180), ('AMS,RTM', 180))


def prices(api, origin, days):
    params = dict(engine='google_flights_calendar', departure_id=origin,
                  arrival_id='BCN', type=2, adults=1, stops=1,
                  date_range_start=str(START),
                  date_range_end=str(START + timedelta(days=days-1)),
                  currency='EUR', gl='es', hl='en', outbound_times='17,23')
    result = api('/search.json', **params)
    echo = result['search_parameters']
    required = {'engine', 'departure_id', 'arrival_id', 'type'}
    if (result['search_metadata']['status'] != 'Success' or
            not required.issubset(echo) or
            any(str(echo[k]) != str(params[k]) for k in params.keys() & echo.keys())):
        raise ValueError('Unverified calendar')
    values = [None] * days
    for row in result['prices']:
        i = (date.fromisoformat(row['outbound_date']) - START).days
        value = row.get('price')
        if not 0 <= i < days or row.get('return_date'):
            raise ValueError('Unexpected calendar date')
        if type(value) in (float, int) and 0 < value <= 2000:
            values[i] = min(values[i] or value, value)
    if not any(values):
        raise ValueError('No verified prices')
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
    state['last'] = str(batch.today)
    label = f'{origin} {days}d'
    state['results'].append(label + ' sin verificar')
    def summary():
        q['comparison'] = 'Calendar orientativo · ' + ' · '.join(state['results'])
    summary()
    # Persist the attempted stage with the debit, even on timeout or lost write.
    batch.debit('audit')
    try:
        values = prices(api, origin, days)
        result = f'{label} {sum(bool(v) for v in values)}/{days}'
        if index in (1, 2):
            state[origin] = values
        if index == 3:
            result += ' · ' + (compare(state['AMS'], state['RTM'], values)
                               if 'AMS' in state and 'RTM' in state else 'sin controles')
        state['results'][-1] = result
    except (RuntimeError, ValueError, TypeError, KeyError, AttributeError, OSError):
        pass
    if index == 3:
        for key in ('AMS', 'RTM'):
            state.pop(key, None)
    summary()
    batch.version = write('ledger', q, batch.version)
