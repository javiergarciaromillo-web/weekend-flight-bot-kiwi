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
    if 'error' in data:
        raise RuntimeError('Provider returned an error')
    return data


def budget(account, today):
    if (float(account['plan_monthly_price']) != 0 or account['searches_per_month'] != 250):
        raise RuntimeError('Expected free 250 plan')
    days = (date.fromisoformat(account['plan_renewal_date']) - today).days
    remaining = min(250, int(account['plan_searches_left'])) - 10
    if remaining < 2:
        raise RuntimeError('Reserve protected')
    return min(8, remaining, max(2, round(remaining / max(days, 1))))


def choose(today, pairs, plan, history, limit):
    observations = defaultdict(list)
    for row in history:
        if row['coverage_complete'] and str(row['run_date']) < str(today):
            pair = tuple(date.fromisoformat(str(row[k])) for k in ('outbound','inbound'))
            observations[pair].append((date.fromisoformat(str(row['run_date'])), row['price']))
    groups = defaultdict(list)
    for a,b in sorted(set(pairs)):
        if a >= today and (b-a).days <= 8 and trip_active(plan,a,b):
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
    for sat in sorted(groups)[:2]:
        add(min(groups[sat], key=rank))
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
        if pair != min(groups[weekend_of(a)], key=rank):
            weight *= .42
        return age*weight
    candidates = [p for group in groups.values() for p in group]
    for pair in sorted(candidates, key=score, reverse=True):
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


def collect(today, candidates, plan, history, diagnostics, coverage):
    cap = budget(request('/account.json'), today)
    pairs = choose(today,candidates,plan,history,cap)
    cache = {}
    for i,day in sorted({k for p in pairs for k in enumerate(p)}):
        src,dst = ('BCN','AMS,RTM') if i else ('AMS,RTM','BCN')
        data = request('/search.json',engine='google_flights',departure_id=src,
                       arrival_id=dst,outbound_date=str(day),type=2,stops=1,
                       currency='EUR',hl='en',gl='es')
        cache[i,day] = decode(data,day,i==0,diagnostics,coverage)
    if not any(cache[0,a] and cache[1,b] for a,b in pairs):
        raise RuntimeError('No complete priced journey; retaining prior report')
    print(f'[INFO] SerpApi searches: {len(cache)} of {cap}, historical records: {len(history)}')
    return pairs,[dict(row,outbound=a,inbound=b) for a,b in pairs
                  for k in enumerate((a,b)) for row in cache[k]]
