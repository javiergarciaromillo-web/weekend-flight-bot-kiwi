"""Private daily analysis. Read-only, with separate legacy and current cohorts."""
from collections import defaultdict
from datetime import date, datetime, timedelta
from html import escape
from statistics import median
import json
from src.decisions import FILTER_VERSION
from src.market_learning import lead_bucket, matched_window_summary
from src.planner import allowed_pair
from src.scrapers.google_flights_ui import _departure_ok

def archived(conn, day):
    # Historical minima are selected quotes, not full inventory.
    baskets = defaultdict(dict)
    sql = """SELECT run_date,outbound,inbound,best_outbound,best_inbound,
        outbound_origin,outbound_destination,outbound_airline,outbound_departure_time,outbound_arrival_time,
        inbound_origin,inbound_destination,inbound_airline,inbound_departure_time,inbound_arrival_time
        FROM learning_prices WHERE run_date<outbound AND inbound<? AND best_combo>0"""
    for row in conn.execute(sql,(str(day),)):
        try:
            q,a,b=map(date.fromisoformat,row[:3])
            if not a<b or not allowed_pair(a,b): continue
            items=[]
            for i,(travel,kind) in enumerate(((a,'outbound'),(b,'inbound'))):
                o,d,line,t,u=row[5+i*5:10+i*5]
                if (line not in ('Transavia','Vueling','KLM') or not t or not u
                    or (d if i==0 else o)!='BCN' or (o if i==0 else d) not in ('AMS','RTM')
                    or (line=='KLM' and 'AMS' not in (o,d))
                    or not _departure_ok(travel,t,kind,u) or not 0<row[3+i]<=2000):
                    break
                items.append(((line,o,d),travel,row[3+i]))
            if len(items)!=2: continue
            for key,travel,p in items:
                k=(key,travel,travel)
                baskets[k][q]=min(p,baskets[k].get(q,p))
            k=(None,a,b)
            total=sum(x[2] for x in items)
            baskets[k][q]=min(total,baskets[k].get(q,total))
        except (ValueError,TypeError):
            continue
    groups=defaultdict(lambda:defaultdict(lambda:defaultdict(list)))
    for (key,a,b),quotes in baskets.items():
        for q,p in quotes.items():
            band=lead_bucket((a-q).days)
            if band: groups[key][a,b][band].append(p)
    return {k:matched_window_summary(v) for k,v in groups.items()}

def waiting(conn,day):
    # One open position per itinerary. Compare only after the scheduled review.
    active={}
    closed={}
    for q,a,b,p,raw in conn.execute("""SELECT run_date,outbound,inbound,price,decision_json
        FROM booking_decisions WHERE filter_version=? AND coverage_complete=1
        AND price>0 AND run_date<=? AND run_date<outbound ORDER BY run_date""",(FILTER_VERSION,str(day))):
        k=a,b
        if k in closed: continue
        if k in active:
            start,review=active[k]
            if q>=review: closed[k]=(q,p-start)
            continue
        decision=json.loads(raw)
        review=decision.get('review_on')
        if decision.get('action')=='ESPERAR CON LÍMITE' and review and q<review<a:
            active[k]=p,review
    return closed

def deals(conn,day,quotes):
    # Exact scheduled flight. No out-of-hours quote enters the normal ranking.
    history=defaultdict(dict)
    for q,dt,o,d,line,t,u,p in conn.execute("""SELECT f.run_date,f.leg_date,f.origin,f.destination,
        f.airline,f.departure,f.arrival,f.price FROM flight_observations f JOIN query_observations q
        USING(run_date,filter_version,leg_date,origin,destination)
        WHERE f.run_date<? AND f.run_date>=date(?,'-45 days') AND f.leg_date>=?
        AND f.filter_version=? AND q.status='ok' AND f.price>0""",(str(day),str(day),str(day),FILTER_VERSION)):
        for k in ((dt,o,d,line,t,u),(dt,o,d,line)):
            history[k][q]=min(p,history[k].get(q,p))
    found={}
    for dt,o,d,line,t,u,p,ok in quotes:
        if not 0<p<=2000: continue
        ref=history[(dt,o,d,line,t,u) if ok else (dt,o,d,line)]
        if len(ref)<5: continue
        m=median(ref.values())
        if (ok and p<=.70*m and m-p>=25) or (not ok and p<=30 and p<=.5*m):
            k=(dt,o,d,ok)
            item=(p/m,p,dt,o,d,line,t,u,m,ok)
            found[k]=min(item,found.get(k,item))
    return sorted(found.values())

def schedule_gap(dt,o,d,t,u):
    """Minimum whole-minute shift into the existing window, same local day."""
    day=date.fromisoformat(dt)
    direction='outbound' if d=='BCN' else 'inbound'
    dep,arr=(datetime.strptime(v,'%H:%M') for v in (t,u))
    if arr<=dep or _departure_ok(day,t,direction,u):
        return None
    for minutes in range(1,11):
        for delta in (timedelta(minutes=minutes),timedelta(minutes=-minutes)):
            a,b=dep+delta,arr+delta
            if a.date()==b.date()==dep.date() and _departure_ok(
                    day,a.strftime('%H:%M'),direction,b.strftime('%H:%M')):
                return minutes
    return None

def near_deal(quotes):
    best={}
    for dt,o,d,line,t,u,p,ok in quotes:
        if ok and 0<p<=2000:
            k=(dt,o=='BCN')
            best[k]=min(best.get(k,p),p)
    found=[]
    for dt,o,d,line,t,u,p,ok in quotes:
        ref=best.get((dt,o=='BCN'))
        if ok or not ref or not 0<p<=2000 or ref-p<30 or p*100>ref*70:
            continue
        try:
            gap=schedule_gap(dt,o,d,t,u)
        except (ValueError,TypeError):
            continue
        if gap:
            found.append((ref-p,-gap,dt,o,d,line,t,u,p,ref))
    return max(found,default=None)

def review(conn,day,quotes):
    html=[]
    offers=deals(conn,day,quotes)
    near=near_deal(quotes)
    if near:
        saving,negative_gap,dt,o,d,line,t,u,p,ref=near
        html.append(f'<p><b>Ganga fuera de horario · solo informativa</b> · {dt} · {o} → {d} · '
                    f'{escape(line)} {t}–{u} · {p:g} €. A {-negative_gap} min de cumplir tu horario. '
                    f'{saving:g} € menos que el mínimo compatible del día en ese sentido ({ref:g} €, '
                    'incluidos ambos aeropuertos). No se incluye en el presupuesto ni en las recomendaciones.</p>')
    for eligible,limit in ((True,3),(False,0 if near else 1)):
        for ratio,p,dt,o,d,line,t,u,m,ok in [x for x in offers if x[-1]==eligible][:limit]:
            label='Bajada destacada' if ok else 'Excepcional fuera de horario · solo informativa'
            ref='misma compañía, ruta, fecha y horario' if ok else 'mínimos compatibles de esa compañía y fecha'
            html.append(f'<p><b>{label}</b> · {dt} · {o} → {d} · {escape(line)} {t}–{u} · {p:g} € '
                        f'({1-ratio:.0%} menos que la mediana de {m:g} € del grupo de referencia, {ref}). Confirma antes de reservar.</p>')
    outcomes=waiting(conn,day)
    recent=[v for q,v in outcomes.values() if 0<=(day-date.fromisoformat(q)).days<30]
    if recent:
        html.append(f'<p><b>Coste de esperar · últimos 30 días</b> · {len(recent)} combinaciones comparadas '
                    f'en la primera revisión completa. Subieron {sum(v>0 for v in recent)}, bajaron {sum(v<0 for v in recent)}. '
                    f'Variación mediana {median(recent):+.0f} €. Son cambios de tarifa. El gasto real depende de la compra.</p>')
    lines=[]
    for key,item in archived(conn,day).items():
        if item['status']!='observational': continue
        a,b=item['bands'][0]['range_days']
        name=escape(f'{key[0]} · {key[1]} → {key[2]}') if key else 'Ida y vuelta'
        lines.append(f'<li>{name} · {a}–{b} días · {item["matched_weekends"]} fines de semana</li>')
    if lines:
        html.append('<p><b>Antelación orientativa del archivo</b> · Franja con menor sobreprecio mediano en fechas de viaje ya pasadas. '
                    'Solo se comparan mínimos registrados que pasan los filtros actuales. La muestra depende de las opciones que se guardaron.</p><ul>'+''.join(sorted(lines))+'</ul>')
    return ''.join(html)
