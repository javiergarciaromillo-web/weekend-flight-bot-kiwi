"""One combined search per direction/date. No browser or paid fallback."""
from collections import defaultdict
from datetime import date, datetime
from statistics import median
import http.client
import json
import os
from urllib.parse import urlencode

from src.booking_feedback import trip_active
from src.family import weekend_of
from src.holidays import HOLIDAYS
from src.horizon import operational
from src.scrapers.google_flights_ui import _build_google_flights_url, _departure_ok

def request(path, **params):
    conn = http.client.HTTPSConnection('serpapi.com', timeout=60)
    try:
        conn.request('GET', path + '?' + urlencode(dict(params, api_key=os.environ['SERPAPI_KEY'])))
        response = conn.getresponse()
        if response.status != 200:
            raise RuntimeError(f'SerpApi HTTP {response.status}')
        data = json.load(response)
    except (OSError, ValueError, http.client.HTTPException):
        raise RuntimeError('SerpApi unavailable') from None
    finally:
        conn.close()
    # Calendar can report Success and a Fully empty error together.
    # Only its dedicated validator handles that payload and archive ID.
    if 'error' in data and params.get('engine') != 'google_flights_calendar':
        raise RuntimeError('Provider returned an error')
    return data


def budget(account, today):
    if (float(account['plan_monthly_price']) != 0 or account['searches_per_month'] != 250):
        raise RuntimeError('Expected free 250 plan')
    days = (date.fromisoformat(account['plan_renewal_date']) - today).days
    remaining = min(250, int(account['plan_searches_left'])) - 15
    if remaining < 2:
        raise RuntimeError('Reserve protected')
    return min(8, remaining, max(2, round(remaining / max(days, 1))))


def choose(today, pairs, plan, history, limit, quota=None):
    observations = defaultdict(list)
    for row in history:
        if row['coverage_complete'] and str(row['run_date']) < str(today):
            pair = tuple(date.fromisoformat(str(row[k])) for k in ('outbound','inbound'))
            observations[pair].append((date.fromisoformat(str(row['run_date'])), row['price']))
    groups = defaultdict(list)
    for a,b in sorted(set(pairs)):
        if a >= today and operational(today,b) and (b-a).days <= 8 and trip_active(plan,a,b):
            groups[weekend_of(a)].append((a,b))
    def rank(pair):
        a,b = pair
        prices = [p for _,p in sorted(observations[pair])[-30:]]
        typical = median(prices) if prices else 10000
        return (typical, (a.weekday(), b.weekday()) != (4,0), (b-a).days, pair)
    chosen = []
    used = set()
    def add(pair):
        keys = set(enumerate(pair))
        if pair not in chosen and len(used | keys) <= limit:
            chosen.append(pair)
            used.update(keys)
    # A normal weekend has three eligible pairs but only four unique legs.
    # Preserve the second weekend's best pair once six searches fit.
    weekends = sorted(groups)
    if not weekends:
        return []
    first = groups[weekends[0]]
    core = [p for p in first if (p[0].weekday(), (p[1]-p[0]).days)
            in {(3, 3), (3, 4), (4, 2), (4, 3)}]
    if limit >= 4 and core:
        for pair in sorted(core, key=rank):
            add(pair)
    else:
        add(min(first, key=rank))
    if len(weekends) > 1:
        add(min(groups[weekends[1]], key=rank))
    def score(pair):
        a,b = pair
        obs = sorted(observations[pair])[-30:]
        age = (today-obs[-1][0]).days if obs else 10
        lead = (a-today).days
        weight = 1 + 100/(30+lead)
        if any(a <= d <= b for d in HOLIDAYS):
            weight *= 1.6
        if len(obs) >= 3:
            prices = [p for _,p in obs]
            if abs(prices[-1]/median(prices)-1) >= .12:
                weight *= 1.7
            if prices[-1] <= min(prices)*1.03:
                weight *= 1.15
            # Recent dispersion matters independently of the current level.
            recent = prices[-7:]
            weight *= 1 + min(.6,(max(recent)-min(recent))/median(recent))
        if quota:
            # Soft envelopes: leave the first two weekends protected. Prefer
            # material drops and rotate distant checks into spare slots.
            if lead>140:
                weight *= 1.5 if quota['explore']<15 else .4
            if len(obs)>=4 and quota['deal']<20:
                base = median(prices[:-1])
                if base-prices[-1]>=20 and prices[-1]<=base*.85:
                    weight *= 2
            if quota['normal']>=200 and lead<=140:
                weight *= .7
            if (date.fromisoformat(quota['renewal'])-today).days<=4 and lead>140:
                weight *= 3
        if pair != min(groups[weekend_of(a)], key=rank):
            weight *= .42
        return age*weight
    candidates = [p for group in groups.values() for p in group]
    ranked = sorted(candidates, key=score, reverse=True)
    # Prefer an additional weekend over another variant when two legs fit.
    last_seen = {}
    for pair, obs in observations.items():
        if obs:
            sat = weekend_of(pair[0])
            last_seen[sat] = max(last_seen.get(sat, date.min), max(d for d,_ in obs))
    # Rotate by weekend, not by individual variant. Revisit recent dates
    # only when no older options are due. Preserve price ranking within a tier.
    def recent(pair):
        sat = weekend_of(pair[0])
        lead = (sat - today).days
        window = 7 if lead <= 60 else 14 if lead <= 110 else 30
        return (today-last_seen.get(sat, date.min)).days < window
    visited = {weekend_of(a) for a,b in chosen}
    for pair in sorted(ranked, key=recent):
        sat = weekend_of(pair[0])
        if sat not in visited:
            add(pair)
            if pair in chosen:
                visited.add(sat)
    # With one spare search and unexplored weekends, let the existing
    # quota calculation carry the balance forward. Never increase its cap.
    save_one = (limit == 7 and len(used) == 6 and
                len(weekends) > len(visited))
    for pair in ranked:
        if not save_one or set(enumerate(pair)) <= used:
            add(pair)
    # Some earlier candidates became free only after a later selection.
    for pair in candidates:
        if set(enumerate(pair)) <= used:
            add(pair)
    # Reuse fetched dates for stays spanning two weekends without extra requests.
    from src.family import joined_pairs
    for pair in joined_pairs(sorted(chosen)):
        if trip_active(plan,*pair) and set(enumerate(pair)) <= used:
            add(pair)
    return sorted(chosen)


def decode(payload, day, outbound, diagnostics, coverage):
    if payload.get('search_metadata',{}).get('status') != 'Success':
        raise RuntimeError('Unverified response')
    keys = [(x,'BCN',day) if outbound else ('BCN',x,day) for x in ('AMS','RTM')]
    seen, rows = set(), {}
    for item in payload.get('best_flights',[]) + payload.get('other_flights',[]):
        if len(item.get('flights',[])) != 1:
            continue
        f = item['flights'][0]
        a,b = f['departure_airport'],f['arrival_airport']
        key = (a['id'],b['id'],day)
        dep,arr = (datetime.fromisoformat(x['time']) for x in (a,b))
        if key not in keys or dep.date()!=day or arr<=dep:
            raise RuntimeError('Unexpected itinerary')
        price = item.get('price')
        if type(price) not in (int,float) or not 0 < price <= 2000:
            continue
        seen.add(key)
        number = f.get('flight_number','')
        code = number[:2]
        airline = {'HV':'Transavia','VY':'Vueling','KL':'KLM'}.get(code)
        origin,destination,_ = key
        kind = 'outbound' if outbound else 'inbound'
        start = dep.strftime('%H:%M')
        end = arr.strftime('%H:%M') + ('+1' if arr.date()!=day else '')
        if not airline or (code=='KL' and 'AMS' not in key):
            continue
        if not _departure_ok(day,start,kind,end):
            continue
        rows[key,number,start,price] = dict(origin=origin,destination=destination,
            leg_date=day,leg_type=kind,airline=airline,outbound_departure=start,
            outbound_arrival=end,inbound_departure='N/A',inbound_arrival='N/A',
            outbound_flight_no=number,inbound_flight_no='N/A',price=price,
            source_url=_build_google_flights_url(origin,destination,str(day)),
            raw_text='',page_title='Google Flights via SerpApi')
    for key in keys:
        count = sum(k[0]==key for k in rows)
        diagnostics[key] = 'ok' if count else ('filtered_empty' if key in seen else 'partial')
        coverage[key] = dict(provider='SerpApi',attempts=1,matched_count=count,
                             result_reason='combined_search' if key in seen else 'airport_unverified')
    return list(rows.values())


def collect(today, candidates, plan, history, diagnostics, coverage, *, emergency=False):
    from src.quota import Batch, reconcile
    # Enforce the same limit for both grouped emergency and normal searches.
    candidates = [(a, b) for a, b in candidates if today <= a < b and operational(today, b)]
    if not candidates:
        raise RuntimeError('No eligible journeys inside operational horizon')
    replay = os.getenv('KAIROS_REPLAY')=='1'
    batch = Batch(today,replay)
    if replay:
        pairs = [p for p in batch.pairs if operational(today,p[1]) and trip_active(plan,*p)]
        audit = False
    else:
        account = request('/account.json')
        q = batch.q = reconcile(batch.q,account,today)
        cap = min(q['limit'],budget(account,today))
        audit = not emergency and today.weekday()==2 and cap>=5
        pairs = choose(today,candidates,plan,history,cap-int(audit),quota=q)
        batch.pairs = pairs
    if emergency:
        pairs=[p for p in pairs if p in candidates]
        batch.pairs=pairs
    cache = {}
    recent = defaultdict(list)
    for r in history:
        if r['coverage_complete'] and str(r['run_date'])<str(today):
            recent[str(r['outbound']),str(r['inbound'])].append(r['price'])
    def category(i,day):
        for a,b in pairs:
            prices = recent[str(a),str(b)]
            if (a,b)[i]==day and len(prices)>=4 and q['deal']<20:
                base = median(prices[-15:-1])
                if base-prices[-1]>=20 and prices[-1]<=base*.85:
                    return 'deal'
        if (day-today).days>140 and q['explore']<15:
            return 'explore'
        return 'normal'
    def query(i,day,airport):
        src,dst = ('BCN',airport) if i else (airport,'BCN')
        return request('/search.json',engine='google_flights',departure_id=src,
                       arrival_id=dst,outbound_date=str(day),type=2,stops=1,
                       currency='EUR',hl='en',gl='es')
    keys = sorted({k for p in pairs for k in enumerate(p)},key=lambda k:(k[1],k[0]))
    for i,day in keys:
        key = f'{i}-{day}'
        if replay:
            cache[i,day] = batch.restore(key,diagnostics,coverage)
            for airport in ('AMS','RTM'):
                route = ('BCN',airport,day) if i else (airport,'BCN',day)
                diagnostics.setdefault(route,'failed')
            continue
        batch.debit(category(i,day))
        d,c = {},{}
        try:
            rows = decode(query(i,day,'AMS,RTM'),day,i==0,d,c)
        except (RuntimeError,ValueError,TypeError,KeyError):
            if not any(cache.get((0,a)) and cache.get((1,b)) for a,b in pairs):
                raise
            print('[WARN] Provider interrupted. Rebuilding with completed observations only.')
            os.environ['KAIROS_REPLAY']='1'
            return collect(today,candidates,plan,history,diagnostics,coverage,emergency=emergency)
        batch.save(key,rows,d,c)
        cache[i,day] = rows
        diagnostics.update(d)
        coverage.update(c)
    if not any(cache[0,a] and cache[1,b] for a,b in pairs):
        raise RuntimeError('No complete priced journey; retaining prior report')
    if audit:
        week = today.toordinal()//7
        i = week%2
        airport = ('AMS','RTM')[(week//2)%2]
        day = pairs[0][i]
        batch.debit('audit')
        try:
            single = decode(query(i,day,airport),day,i==0,{}, {})
            def best(rows):
                return min((r['price'] for r in rows if airport in
                            (r['origin'],r['destination'])),default=None)
            direct,group = best(single),best(cache[i,day])
            label = lambda n: f'{n} €' if n else 'sin verificar'
            q['comparison'] = f'{today} · {airport} · individual {label(direct)} / conjunta {label(group)}'
        except (ValueError,TypeError,KeyError,RuntimeError):
            q['comparison'] = f'{today} · sin verificar'
        from src.operations import write
        write('ledger',q,batch.version)
    elif not emergency and not replay and q['count'] < cap:
        try:
            from src.calendar_probe import probe
            probe(batch, cap, request)
        except Exception:
            # Optional diagnostics must never prevent publication.
            print('[WARN] Calendar diagnostic unverified.')
    print(f'[INFO] Provider requests this run: {0 if replay else q["count"]}')
    return pairs,[dict(row,outbound=a,inbound=b) for a,b in pairs
                  for k in enumerate((a,b)) for row in cache[k]]
