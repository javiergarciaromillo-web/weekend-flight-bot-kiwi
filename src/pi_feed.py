"""Private daily exchange. Backup banks use at most indices 0..998 (operations.database)."""
from datetime import date
import json, os, re, zlib
from src import operations as ops
from src import serp_provider as serp
from src.quota import Batch,reconcile
from src.decisions import FILTER_VERSION
from src.pi_plan import candidates
from src.horizon import operational
from src.booking_feedback import trip_active
from src.planner import allowed_pair
from src.scrapers.google_flights_ui import _departure_ok,_bind_leg
from src.store import COMPLETE_QUERY_STATUSES

SLOT='chunk-0-999'
TAG='kairos-pi-v1'
FAILED={'Proveedor detenido','Error de Google','Error de carga','Lectura parcial','Sin verificar','Interrumpido','Detenido'}
GOOD={'Con opciones','Fuera de horario'}
def publish(day,data,eligible=None):
    if day!=ops.local_day() or not 0<len(data)<=180: raise ValueError('Invalid batch')
    payload=dict(tag=TAG,day=str(day),filters=FILTER_VERSION,data=data)
    raw=json.dumps(payload,sort_keys=True,separators=(',',':')).encode()
    existing,version=ops.read(SLOT)
    if existing is not None:
        if not isinstance(existing,dict) or existing.get('tag')!=TAG: raise ValueError('Slot occupied')
        if existing['day']>str(day): raise ValueError('Newer day')
        if existing['day']==str(day):
            old=unpack(day,existing)
            if old==data:return
            if not old.keys()<=data.keys():
                if eligible is None or set(data)!=eligible or (old.keys()-data.keys()) & eligible:
                    raise ValueError('Cannot drop active observations')
    sealed=ops.cipher().encrypt(zlib.compress(raw)).decode()
    ops.write(SLOT,dict(tag=TAG,day=str(day),blob=sealed),version)
    if retrieve(day)!=data: raise RuntimeError('Readback failed')

def unpack(day,x):
    if x['tag']!=TAG or x['day']!=str(day):raise ValueError('No fresh Pi observations')
    obj=json.loads(zlib.decompress(ops.cipher().decrypt(x['blob'].encode())))
    if (obj['tag'],obj['day'],obj['filters'])!=(TAG,str(day),FILTER_VERSION):raise ValueError('Wrong generation')
    if not isinstance(obj['data'],dict) or not 0<len(obj['data'])<=180:raise ValueError('Invalid data')
    return obj['data']

def retrieve(day):
    x,_=ops.read(SLOT)
    if not x: raise RuntimeError('No Pi snapshot')
    return unpack(day,x)

def extract(day,base,plan,data,diag,coverage):
    pairs=sorted(candidates(day,base,plan))
    def legs(p):
        a,b=p
        return [(x,'BCN',a) for x in ('AMS','RTM')]+[('BCN',x,b) for x in ('AMS','RTM')]
    seen={}
    for o,d,dt in sorted({k for p in pairs for k in legs(p)}):
        item=data.get(f'{dt}|{o}|{d}')
        if not item: continue
        state,offers=item
        k=(o,d,dt)
        if state not in FAILED|GOOD: raise ValueError('Invalid observation')
        seen[k]=[]
        diag[k]='failed'
        coverage[k]=dict(provider='Google Flights',attempts=1,matched_count=0,failure_reason='search_error')
        # Diagnostic only. Incomplete searches stay eligible for fallback.
        if state == 'Lectura parcial':
            kind='outbound' if d=='BCN' else 'inbound'
            if offers and all(len(row)==5 and row[4] is False and
                              not _departure_ok(dt,row[2],kind,row[3]) for row in offers):
                coverage[k]['partial_schedule']=True
            else:
                coverage[k]['partial_unknown']=True
        if state in FAILED or not offers: continue
        kind='outbound' if d=='BCN' else 'inbound'
        exceptions=[]
        flights={}
        for price,line,t,u,_ in offers:
            if (line not in ('KLM','Vueling','Transavia') or (line=='KLM' and 'AMS' not in k)
                or type(price) not in (int,float) or not 0<price<=2000 or not t<u
                or not all(re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d',h) for h in (t,u))):
                raise ValueError('Invalid fare')
            if not _departure_ok(dt,t,kind,u):
                if price<=30: exceptions.append((str(dt),o,d,line,t,u,price,False))
                continue
            if (line,t,u) in flights and flights[line,t,u]['price']<=price:continue
            flights[line,t,u]=dict(origin=o,destination=d,leg_date=dt,leg_type=kind,airline=line,
                outbound_departure=t,outbound_arrival=u,inbound_departure='N/A',inbound_arrival='N/A',
                outbound_flight_no='',inbound_flight_no='',price=price,
                source_url=serp._build_google_flights_url(o,d,str(dt)),raw_text='',page_title='Google Flights')
        seen[k]=list(flights.values())
        diag[k]='ok' if flights else 'filtered_empty'
        coverage[k]=dict(provider='Google Flights',attempts=1,matched_count=len(flights),
                         rejections={'schedule':len(offers)-len(flights)})
        if exceptions: coverage[k]["_exception_quotes"]=exceptions
    pairs=[p for p in pairs if all(k in seen for k in legs(p))]
    keep={k for p in pairs for k in legs(p)}
    for k in set(seen)-keep:
        del diag[k],coverage[k],seen[k]
    return pairs,seen

def fill(day,pairs,seen,diag,coverage,history,plan):
    gaps={k for k in seen if diag[k]=='failed' and operational(day,k[2])}
    def worthwhile(k):
        o,d,t=k
        direction=int(o=='BCN')
        same=[('BCN',x,t) if direction else (x,'BCN',t) for x in ('AMS','RTM')]
        # A failed leg can complete a journey, or improve a costly alternative.
        alternatives=[r['price'] for x in same for r in seen.get(x,[]) if r.get('price')]
        for a,b in pairs:
            if (a,b)[direction]!=t: continue
            opposite=[(x,'BCN',a) if direction else ('BCN',x,b) for x in ('AMS','RTM')]
            if not any(seen.get(x) or x in gaps for x in opposite): continue
            if not alternatives: return True
            if not any(seen.get(x) for x in opposite): continue
            if 'AMS' in k and (a-day).days<=56: return True
            prices=[float(h['price']) for h in history if str(h['outbound'])==str(a)
                    and str(h['inbound'])==str(b) and h['coverage_complete'] and h['price']]
            if len(prices)>=5:
                from statistics import median
                total=min(alternatives)+min(r['price'] for x in opposite for r in seen.get(x,[]))
                if total>=1.2*median(prices) and min(alternatives)>=total*.5: return True
        return False
    if not gaps:return
    replay=os.getenv('KAIROS_REPLAY')=='1'
    if not replay:
        # Reallocate existing slots, never expand the daily request envelope.
        original={k for k in gaps if worthwhile(k)}
        if not original or not os.getenv('SERPAPI_KEY'):return
    batch=Batch(day,replay)
    batch.pairs=pairs
    if not replay:
        account=serp.request('/account.json')
        batch.q=reconcile(batch.q,account,day)
        limit=min(len(original),batch.q['limit'],serp.budget(account,day))
    else:limit=len(gaps)
    from src.holidays import HOLIDAYS
    priorities=set(serp.choose(day,pairs,plan,history,7))
    def ordered():
        # Re-evaluate after each response so a newly found flight can unlock its return.
        remaining=set(gaps)
        def rank(k):
            o,d,t=k
            inbound=o=='BCN'
            related=[p for p in pairs if p[int(inbound)]==t]
            def score(p):
                a,b=p
                opposite=[('BCN',x,b) if not inbound else (x,'BCN',a) for x in ('AMS','RTM')]
                available=any(seen.get(x) for x in opposite)
                possible=available or any(x in remaining for x in opposite)
                same=[(x,'BCN',a) if not inbound else ('BCN',x,b) for x in ('AMS','RTM')]
                needed=not any(seen.get(x) for x in same)
                partial=coverage[k].get('partial_schedule',False)
                holiday=any(a<=h<=b for h in HOLIDAYS)
                near=(a-day).days<=56
                return (not possible, bool(partial), not needed,
                        not available, not (holiday or near), p not in priorities,
                        (a-day).days//14, not holiday, a,b,'AMS' not in k,t,o,d)
            return min(map(score,related))
        for _ in range(min(limit,len(remaining))):
            if replay:
                pool=remaining
            else:
                # A non-priority error may take a slot from an incomplete
                # schedule-only result, never create a new paid request.
                eligible=[k for k in remaining if k in original and worthwhile(k) and not rank(k)[0]]
                pool=list(eligible)
                if any(coverage[k].get('partial_schedule') for k in eligible):
                    pool.extend(k for k in remaining-original
                                if not coverage[k].get('partial_schedule')
                                and not coverage[k].get('partial_unknown') and not rank(k)[0])
            if not pool: break
            k=min(pool,key=rank)
            remaining.remove(k)
            yield k
    for k in ordered():
        o,d,t=k
        key=f'pi-{o}-{d}-{t}'
        detail,stat={},{}
        if replay:
            if key not in batch.items:continue
            rows=batch.restore(key,stat,detail)
        else:
            batch.debit('normal')
            coverage[k]['fallback_attempted']=True
            try:
                payload=serp.request('/search.json',engine='google_flights',departure_id=o,arrival_id=d,
                    outbound_date=str(t),type=2,stops=1,currency='EUR',hl='en',gl='es')
                rows=serp.decode(payload,t,d=='BCN',stat,detail)
                rows=[r for r in rows if (r['origin'],r['destination'],r['leg_date'])==k]
            except (RuntimeError,ValueError,TypeError,KeyError,OSError):
                break
            detail[k].update(attempts=2,result_reason='single_route_fallback')
            batch.save(key,rows,{k:stat[k]},{k:detail[k]})
        coverage[k]['fallback_attempted']=True
        if stat.get(k) in COMPLETE_QUERY_STATUSES:
            detail[k]['fallback_attempted']=True
            seen[k]=rows
            diag[k]=stat[k]
            coverage[k]=detail[k]

def collect(today,base,plan,history,diagnostics,coverage):
    data=retrieve(today)
    if data and all(item==['Proveedor detenido',[]] for item in data.values()):
        blocked,unused=extract(today,base,plan,data,{}, {})
        if not blocked:raise RuntimeError('No eligible blocked pairs')
        selected,rows=serp.collect(today,blocked,plan,history,diagnostics,coverage,emergency=True)
        for k in diagnostics:
            coverage.setdefault(k,dict(provider='SerpApi',attempts=0))['primary_stopped']=True
        return selected,rows
    pairs,seen=extract(today,base,plan,data,diagnostics,coverage)
    if not pairs: raise RuntimeError('No eligible Pi pairs')
    try:
        fill(today,pairs,seen,diagnostics,coverage,history,plan)
    except (RuntimeError,ValueError,KeyError,TypeError,OSError):
        print('[WARN] Secondary source unavailable. No additional quota will be attempted.')
    rows=[]
    for a,b in pairs:
        for x in ('AMS','RTM'):
            for k in ((x,'BCN',a),('BCN',x,b)):
                rows.extend(_bind_leg(seen[k],a,b))
    return pairs,rows

def summary(diag,coverage):
    """Count each origin/destination/day once. Do not log dates or personal data."""
    result={}
    for k,status in diag.items():
        route='-'.join(k[:2])
        for name in ('total',route):
            c=result.setdefault(name,dict(legs=0,google_ok=0,google_filtered=0,
                serp_ok=0,serp_filtered=0,serp_attempts=0,pending=0,partial_schedule=0,partial_unknown=0,unresolved=0))
            c['legs']+=1
            c['serp_attempts']+=int(bool(coverage[k].get('fallback_attempted')))
            if status not in COMPLETE_QUERY_STATUSES:
                c['pending']+=1
                category=('partial_schedule' if coverage[k].get('partial_schedule') else
                          'partial_unknown' if coverage[k].get('partial_unknown') else 'unresolved')
                c[category]+=1
            else:
                source='serp' if coverage[k]['provider']=='SerpApi' else 'google'
                c[source+('_ok' if status=='ok' else '_filtered')]+=1
    if any(v.get('primary_stopped') for v in coverage.values()):
        result['total']['primary_stopped']=True
        result['total']['serp_attempts']=len({(a=='BCN',t) for (a,b,t),v in coverage.items()
                                              if v.get('attempts',0)>0})
    return result
