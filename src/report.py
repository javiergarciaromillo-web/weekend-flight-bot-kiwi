from __future__ import annotations

from datetime import date, datetime
from html import escape

from src.family import build_coverage, join_opportunities, render_coverage, weekend_of
from src.store import get_weekend_history, get_latest_learning_opportunities
from src.holidays import holiday_dates, workdays_affected, HOLIDAYS, CONFIRMED_HOLIDAY_YEARS
from src.budget import (REMOTE_WORK_DAYS, ANNUAL_LEAVE_DAYS, MAX_CONSECUTIVE_REMOTE_DAYS,
                        estimate_allocation, trip_work_dates, assess_remote_plan,
                        annual_tt_outlook)
from src.planner import allowed_pair, FILTER_HISTORY_START
from src.priority_digest import render_priority_digest
from src.horizon import HORIZON_DAYS, OPERATIONAL_DAYS, horizon_counts
from src.promotions import render_promotions
from src.market_learning import comparable_price, booking_window_evidence, market_movement, provisional_window_evidence
from src.booking_feedback import trip_active, weekend_active, render_partial_bookings


WEEKDAYS = ['lun.', 'mar.', 'mié.', 'jue.', 'vie.', 'sáb.', 'dom.']
MONTHS = ['ene.', 'feb.', 'mar.', 'abr.', 'may.', 'jun.', 'jul.', 'ago.', 'sep.', 'oct.', 'nov.', 'dic.']


def _fmt_day(value):
    d = date.fromisoformat(value) if isinstance(value, str) else value
    return f'{WEEKDAYS[d.weekday()]} {d.day} {MONTHS[d.month-1]} {d.year}'


def _price(value):
    return '—' if value is None else f'{value:.0f} €'


def _time(value):
    value = value or '—'
    suffix = ' +1' if '+1' in value else ''
    clean = value.replace('+1', '').strip()
    for fmt in ('%I:%M %p', '%H:%M'):
        try:
            return datetime.strptime(clean.upper(), fmt).strftime('%H:%M') + suffix
        except ValueError:
            pass
    return escape(value)


def _trend_label(current, historical_min, observation_count=0):
    if current is None:
        return 'Precio incompleto'
    if observation_count < 5 or historical_min is None or historical_min <= 0:
        return 'Histórico insuficiente'
    ratio = current / historical_min
    if ratio <= 1.03:
        return 'Cerca del mínimo observado'
    if ratio <= 1.08:
        return 'Hasta un 8 % sobre el mínimo'
    return 'Por encima del mínimo observado'


def _flight(row):
    url = escape(row.get('source_url') or '#', quote=True)
    return (f"{escape(row['origin'])}→{escape(row['destination'])} · "
            f"{escape(row.get('airline') or '—')} · "
            f"{_time(row.get('outbound_departure'))}–{_time(row.get('outbound_arrival'))} · "
            f"{_price(row.get('price'))} "
            f'<a href="{url}">Consultar precio</a>')


def _leg(rows, diagnostics, leg_date, outbound):
    if rows:
        return '<br>'.join(_flight(r) for r in sorted(rows, key=lambda r: r['price'])[:2])
    keys = [(airport, 'BCN', leg_date) if outbound else ('BCN', airport, leg_date)
            for airport in ['AMS', 'RTM']]
    statuses = {diagnostics.get(key) for key in keys}
    if 'partial' in statuses:
        return 'Resultados parciales: disponibilidad sin verificar'
    if 'provider_denied' in statuses or 'failed' in statuses:
        return 'Consulta fallida: disponibilidad sin verificar'
    if 'not_yet_available' in statuses:
        return 'La fecha aún no está abierta a la venta según el proveedor'
    if statuses == {'filtered_empty'}:
        return 'Sin opciones que cumplan los filtros'
    return 'Sin resultados verificados'


def _horizon_radar(tracking, daily_saturdays=()):
    """Show dated long-range quotes, grouping months and individual weekends."""
    daily = set(daily_saturdays)
    future = [t for t in tracking if t['weekend'] not in daily]
    if not future:
        return ''
    html = ('<h2 style="font-size:18px;margin-top:26px">Radar de precios a largo plazo</h2>'
            f'<p>Seguimiento de {HORIZON_DAYS} días. Muestreo adaptativo: los precios anteriores no garantizan disponibilidad actual.</p>')
    current_month = None
    for item in future:
        saturday = item['weekend']
        month = (saturday.year, saturday.month)
        if month != current_month:
            html += (f'<h3 style="font-size:15px;border-bottom:2px solid #94a3b8;'
                     f'margin:20px 0 8px;padding:8px 0 6px">{MONTHS[month[1]-1].upper()} {month[0]}</h3>')
            current_month = month
        date_label = f'{WEEKDAYS[saturday.weekday()]} {saturday.day:02d}/{saturday.month:02d}'
        if not item['checked_at']:
            status = 'Todavía sin consultar; primera muestra pendiente en el calendario escalonado'
        elif item['best_price'] is None:
            status = f'Sin precio completo verificado (consulta {escape(str(item["checked_at"]))})'
            if item.get('last_verified_status') == 'not_current':
                stamp = item.get('last_verified_at') or item['last_verified_on']
                status += (f'<br>Último precio verificado: {_price(item["last_verified_price"])} '
                           f'({escape(str(stamp))}; sin actualizar)')
        else:
            status = (f'<b>{_price(item["best_price"])}</b>'
                      f' · visto el {escape(str(item["checked_at"]))}'
                      f'<br><span style="color:#64748b">{escape(str(item["outbound"]))}'
                      f' → {escape(str(item["inbound"]))}</span>')
        html += (f'<div style="border:1px solid #e2e8f0; border-left:3px solid #cbd5e1;'
                 f'margin:6px 0;padding:9px 11px;font-size:12px">'
                 f'<b>Fin de semana {date_label}</b><br>{status}</div>')
    return html

def _monthly_budget(tracking, coverage, family_plan=None):
    """Budget from all known weekends, not merely those sampled today."""
    plan = family_plan or {}
    weeks = ([(r['weekend'], r['best_price']) for r in tracking] if tracking
             else [(w['weekend'], w['best']['total'] if w['best'] else None)
                   for w in coverage])
    monthly = {}
    for saturday, price in weeks:
        key = saturday.isoformat()
        if ((plan.get('required_from') and key < plan['required_from'])
                or (plan.get('required_until') and key > plan['required_until'])):
            continue
        if not weekend_active(plan, saturday):
            continue
        bucket = monthly.setdefault((saturday.year, saturday.month),
                                    {'subtotal': 0, 'priced': 0, 'total': 0})
        bucket['total'] += 1
        if price is not None:
            bucket['priced'] += 1
            bucket['subtotal'] += price
    if not monthly:
        return ''
    html = ('<h2 style="font-size:18px;margin:28px 0 8px">'
            'Presupuesto orientativo por mes</h2>'
            '<p style="font-size:12px;color:#64748b">'
            'Total de fines de semana del mes dentro de la ventana de seguimiento. '
            'Solo se suman aquellos con precio observado: un mes incompleto '
            'no representa su presupuesto total.</p>')
    for (year, month), b in sorted(monthly.items()):
        complete = b['priced'] == b['total']
        label = 'Cobertura de fechas completa' if complete else 'PARCIAL'
        amount = _price(b['subtotal']) if b['priced'] else '—'
        html += (f'<div style="padding:8px 0;border-bottom:1px solid #e2e8f0;'
                 f'font-size:12px"><b>{MONTHS[month-1].upper()} {year}</b> · '
                 f'{b["priced"]}/{b["total"]} fines de semana con precio · '
                 f'<b>{amount}</b> <span style="color:#64748b">({label})</span></div>')
    html += ('<p style="font-size:11px;color:#64748b">'
             'Suma de viajes separados, no gasto contratado. Los precios lejanos '
             'pueden ser antiguos. Sin vuelos comprados, transporte ni extras. '
             'Las estancias unidas se analizan aparte.</p>')
    return html



def _market_learning_panel(run_date, coverage, market_history):
    """Show price context separately from provisional BUY policy.

    Samples are independent travel weekends, *not* number of daily queries.
    Never infer an optimal horizon from future or unfinished journeys.
    """
    rows = market_history or []
    html = ('<section style="margin:16px 0;padding:12px;'
            'border:1px solid #dbe2ea;border-radius:7px">'
            '<h2 style="font-size:17px;margin:0 0 6px">'
            'Aprendizaje: precio razonable y antelación</h2>')
    comparisons = []
    total_weeks = 0
    for week in coverage:
        if week['state'] in ('booked', 'covered', 'skipped', 'vacation', 'visiting_nl',
                             'holiday_break', 'outside'):
            continue
        item = week.get('best')
        if not item or item.get('total') is None:
            continue
        total_weeks += 1
        context = comparable_price(item['outbound'], item['inbound'],
                                   item['total'], bool(holiday_dates(
                                       item['outbound'], item['inbound'])),
                                   rows, run_date)
        if context:
            comparisons.append((week, item, context))
    html += (f'<p style="font-size:12px;margin:5px 0">Precios comparados '
             f'con <b>otros fines de semana independientes</b>, del mismo '
             f'patrón de ida y vuelta, festivos similares y antelación '
             f'de reserva comparable. {len(comparisons)}/{total_weeks} '
             'fines de semana tienen muestra suficiente.</p>')
    sorted_choices = sorted(comparisons, key=lambda t: (
        not t[2]['favourable'], t[2]['vs_reference_pct'],
        -t[2]['independent_weekends']))
    for week, item, context in sorted_choices[:3]:
        label = ('PRECIO COMPETITIVO EN LA MUESTRA'
                 if context['favourable'] else 'REFERENCIA DE MERCADO')
        html += (f'<div style="border-top:1px solid #e2e8f0;'
                 f'padding:7px 0;font-size:12px">'
                 f'<b>{label} · fin de semana '
                 f'{WEEKDAYS[week["weekend"].weekday()]} '
                 f'{week["weekend"].day:02d}/{week["weekend"].month:02d}</b>'
                 f'<br>{_fmt_day(item["outbound"])} → {_fmt_day(item["inbound"])}'
                 f' · <b>{_price(item["total"])}</b>'
                 f'<br>Mediana comparable {_price(context["reference"])} · '
                 f'{context["vs_reference_pct"]:+.1f} % · '
                 f'{context["independent_weekends"]} semanas independientes '
                 f'({escape(context["context"])}).'
                 '</div>')
    if not comparisons:
        html += ('<p style="font-size:12px;color:#64748b">'
                 'Aún no hay suficientes fechas independientes '
                 'con el mismo patrón y antelación. '
                 'Seguimos acumulando precios, sin inventar un precio justo.</p>')
    movement = market_movement(rows, run_date)
    if movement:
        html += (f'<p style="font-size:12px">Movimiento conjunto observado '
                 f'para los mismos viajes: <b>{movement["median_change_pct"]:+.1f} %</b> '
                 f'({movement["weekends"]} semanas comparables; '
                 f'{escape(movement["period"])}). '
                 'Es una tendencia de nuestras tarifas, '
                 'no una atribución al precio del combustible.</p>')
    # Learn booking lead-time only from already-departed, seasonally similar
    # trips with the SAME weekday pattern. Sparse data should not be pooled
    # across summer/winter to manufacture a confident booking window.
    focus = next((w['best'] for w in coverage if w.get('best') and
                  w['state'] not in ('booked','covered','skipped','vacation',
                                     'visiting_nl','holiday_break','outside')), None)
    filter_args = {}
    if focus:
        filter_args = dict(
            target_stay=(focus['outbound'], focus['inbound']),
            travel_month=focus['outbound'].month,
            weekday_pattern=(focus['outbound'].weekday(), focus['inbound'].weekday()),
            holiday=bool(holiday_dates(focus['outbound'], focus['inbound'])))
    evidence = booking_window_evidence(rows, run_date, **filter_args)
    if evidence['status'] == 'insufficient':
        html += (f'<p style="font-size:12px;color:#64748b">'
                 f'<b>Antelación óptima: todavía no calibrada.</b> '
                 f'{evidence["mature_trips"]} viajes finalizados con al menos '
                 f'tres intervalos de reserva observados '
                 f'(mínimo inicial {evidence["minimum_needed"]}). '
                 'La calibración se hace por temporada y patrón de vuelo, '
                 'sin mezclar meses o días incompatibles para fabricar '
                 'una ventana óptima. '
                 'Hasta entonces no es fiable recomendar comprar a '
                 '30, 60, 90 o 180 días basándose en nuestra muestra.</p>')
    else:
        html += ('<p style="font-size:12px"><b>Intervalos con mejor '
                 'resultado histórico observado</b> '
                 '(sin garantía de mínimos futuros):</p>')
        for item in evidence['bands'][:3]:
            first, last = item['range_days']
            html += (f'<p style="font-size:12px;margin:3px 0">'
                     f'{first}–{last} días antes · '
                     f'{item["median_above_observed_best_pct"]:.1f} % '
                     f'sobre el mínimo observado de cada viaje · '
                     f'{item["journeys"]} trayectorias.</p>')
    if evidence['status'] == 'insufficient':
        early = provisional_window_evidence(rows, run_date, **filter_args)
        html += (f'<p><b>Señal preliminar de antelación:</b> {early["tracked_weekends"]} '
                 'fines de semana futuros con al menos tres intervalos observados. '
                 'No son viajes finalizados ni una recomendación de cuándo comprar.</p>')
        if early['status'] == 'provisional':
            for band in early['bands'][:2]:
                a, b = band['range_days']
                html += (f'<p>{a}–{b} días · {band["median_above_observed_best_pct"]:.1f} % '
                         f'sobre el mejor intervalo observado hasta hoy · {band["journeys"]} '
                         'semanas emparejadas. Pueden aparecer tarifas mejores.</p>')
    html += ('<p style="font-size:10px;color:#64748b;margin:5px 0 0">'
             'Análisis descriptivo, sin información futura ni promesa '
             'de tarifa disponible. Los patrones estacionales requieren '
             'varios meses y las ventanas de compra requieren viajes '
             'cuyas fechas ya hayan pasado. El modelo no reserva vuelos.</p>'
             '</section>')
    return html


def build_html_report(run_date, rows, pairs=None, diagnostics=None, decisions=None,
                      family_plan=None, horizon_tracking=None, daily_saturdays=(),
                      market_history=None, query_coverage=None):
    diagnostics = diagnostics or {}
    query_coverage = query_coverage or {}
    decisions = decisions or {}
    pairs = sorted(pair for pair in set(pairs or [(r['outbound'], r['inbound']) for r in rows])
                   if allowed_pair(*pair))
    trips = []
    for outbound, inbound in pairs:
        selected = [r for r in rows if (r['outbound'], r['inbound']) == (outbound, inbound)]
        out = [r for r in selected if r['leg_type'] == 'outbound']
        inc = [r for r in selected if r['leg_type'] == 'inbound']
        total = min(r['price'] for r in out) + min(r['price'] for r in inc) if out and inc else None
        # One observation per run date; exclude future records and incomplete totals.
        history = {h['run_date']: h for h in get_weekend_history(outbound, inbound)
                   if str(FILTER_HISTORY_START) <= h['run_date'] <= str(run_date)
                   and h['best_combo'] is not None}
        valid = sorted(history.values(), key=lambda h: h['run_date'])
        previous = [h for h in valid if h['run_date'] < str(run_date)]
        minimum = min((h['best_combo'] for h in valid), default=None)
        delta = total - previous[-1]['best_combo'] if total is not None and previous else None
        trips.append(dict(outbound=outbound, inbound=inbound, out=out, inc=inc,
                          total=total, delta=delta, minimum=minimum, count=len(valid)))

    def compact_date(value):
        return f"{WEEKDAYS[value.weekday()]} {value.day} {MONTHS[value.month-1]}"

    def date_range(t):
        start = compact_date(t['outbound'])
        if t['outbound'].year != t['inbound'].year:
            start += f" {t['outbound'].year}"
        return f"{start} → {compact_date(t['inbound'])} {t['inbound'].year}"

    def flight_line(row):
        url = escape(row.get('source_url') or '#', quote=True)
        return (f"<b>{escape(row['origin'])}→{escape(row['destination'])}</b> · "
                f"{escape(row.get('airline') or '—')} · "
                f"{_time(row.get('outbound_departure'))}–{_time(row.get('outbound_arrival'))} · "
                f'<a href="{url}" style="color:#2563eb"><b>{_price(row.get("price"))}</b></a>')

    def leg_lines(trip, outbound):
        choices = sorted(trip['out' if outbound else 'inc'], key=lambda r: r['price'])[:2]
        if not choices:
            return _leg([], diagnostics, trip['outbound' if outbound else 'inbound'], outbound)
        label = compact_date(trip['outbound' if outbound else 'inbound'])
        text = (f'<div style="font-size:11px;font-weight:bold;color:#475569;'
                f'padding:5px 0 2px">{"IDA" if outbound else "VUELTA"} · {label}</div>'
                f'<div style="font-size:12px;padding:2px 0">{flight_line(choices[0])}</div>')
        if len(choices) > 1:
            text += (f'<div style="font-size:11px;color:#64748b;padding:2px 0 5px">'
                     f'↳ Opción 2: {flight_line(choices[1])}</div>')
        return text

    def table(items):
        result = ('<table role="table" width="100%" cellpadding="0" cellspacing="0" '
                  'style="border-collapse:collapse;font-size:12px;line-height:1.5">'
                  '<tr class="table-head" style="background:#eef2f6;text-align:left">'
                  '<th style="padding:10px">Fechas y estancia</th>'
                  '<th style="padding:10px">Vuelos · precio por trayecto</th>'
                  '<th style="padding:10px;text-align:right">Total</th></tr>')
        month = None
        last_weekend = None
        for t in items:
            saturday = weekend_of(t['outbound'])
            current = (saturday.year, saturday.month)
            if current != month:
                result += (f'<tr><td colspan="3" style="background:#eef2f6;padding:13px 10px;'
                           f'border-top:3px solid #94a3b8;border-bottom:2px solid #cbd5e1;'
                           f'font-weight:bold">{MONTHS[current[1]-1].upper()} {current[0]}</td></tr>')
                month = current
                last_weekend = None
            if last_weekend != saturday:
                result += (f'<tr><td colspan="3" style="padding:8px 10px;background:#f8fafc;'
                           f'border-bottom:1px solid #cbd5e1;font-weight:bold">'
                           f'Fin de semana {saturday.day:02d}/{saturday.month:02d}/{saturday.year}</td></tr>')
                last_weekend = saturday
            nights = (t['inbound']-t['outbound']).days
            tt_dates, tt_notes = trip_work_dates(t)
            tt_assessment = assess_remote_plan(tt_dates)
            holidays = holiday_dates(t['outbound'], t['inbound'])
            meta = f'{nights} noches · {len(tt_dates)} días TT/permiso estimados'
            if tt_dates:
                meta += '<br>TT/permiso: ' + ', '.join(
                    f'{WEEKDAYS[d.weekday()]} {d.day}/{d.month}' for d in tt_dates)
            if tt_notes and any('Salida antes' in note for note in tt_notes):
                meta += '<br>Viernes temprano: TT o permiso parcial'
            meta += (f'<br>Racha TT: {tt_assessment["longest_consecutive_tt"]}/'
                     f'{MAX_CONSECUTIVE_REMOTE_DAYS} · cupo anual {REMOTE_WORK_DAYS}')
            if tt_assessment['requires_special_authorisation']:
                meta += ('<br><span style="color:#9a3412"><b>AUTORIZACIÓN ESPECIAL '
                         'necesaria si todos estos días son TT</b></span>')
            if holidays:
                meta += f'<br><span style="color:#9a6700">{len(holidays)} festivos NCIA</span>'
            if t['out'] and t['inc']:
                out = min(t['out'], key=lambda r: r['price'])
                inc = min(t['inc'], key=lambda r: r['price'])
                if out['origin'] != inc['destination']:
                    meta += '<br><span style="color:#9a6700">Aeropuertos distintos</span>'
            allocation = estimate_allocation(t['outbound'], t['inbound'], workdates=tt_dates)
            if allocation:
                meta += '<br>' + '; '.join(
                    f"{year}: {a['remote']} TT / {a['leave']} vac."
                    for year, a in allocation.items())
            decision = decisions.get((t['outbound'], t['inbound']))
            if any(w['state'] in ('booked', 'covered', 'skipped', 'vacation', 'visiting_nl', 'holiday_break', 'outside') and t['outbound'] <= w['weekend'] < t['inbound'] for w in coverage):
                decision = None
            if decision:
                meta += (f'<br><b>{escape(decision["action"])}</b>'
                         f'<br>Revisar: {escape(decision["review_on"])}'
                         f'<br>Límite: {escape(decision["deadline"])}'
                         f'<br>{escape(decision["reason"])}')
            total = _price(t['total'])
            if t['total'] is None:
                total += '<br><small>Incompleto</small>'
            if t['delta'] is not None:
                color = '#15803d' if t['delta'] < 0 else '#64748b'
                total += f'<br><span style="color:{color};font-size:11px">{t["delta"]:+.0f} €</span>'
            if t['count'] >= 5:
                total += (f'<br><span style="font-size:10px;color:#64748b">'
                          f'Mín. {_price(t["minimum"])} · {t["count"]} observaciones</span>')
            result += (
                '<tr class="trip-row" style="border-bottom:1px solid #e2e8f0;vertical-align:top">'
                f'<td class="trip-date" style="padding:10px;min-width:95px"><b>{compact_date(t["outbound"])}<br>'
                f'→ {compact_date(t["inbound"])}'
                + (f' {t["inbound"].year}' if t['inbound'].year != t['outbound'].year else '')
                + '</b><br>'
                f'<span style="font-size:11px;color:#64748b">{meta}</span></td>'
                f'<td class="trip-flights" style="padding:10px">{leg_lines(t, True)}'
                f'<div style="border-top:1px dashed #cbd5e1;margin-top:4px">'
                f'{leg_lines(t, False)}</div></td>'
                f'<td class="trip-total" style="padding:10px;text-align:right;white-space:nowrap"><b>{total}</b></td></tr>')
        return result + '</table>'

    complete = sorted([t for t in trips if t['total'] is not None], key=lambda t: t['total'])
    failed = [(key, status) for key, status in diagnostics.items()
              if status in {'failed', 'partial', 'provider_denied'}]
    html = ('<html><head><meta name="viewport" content="width=device-width,initial-scale=1">'
            '<style>@media screen and (max-width:540px){'
            '.table-head{display:none}.trip-row{display:block;position:relative}'
            '.trip-date,.trip-flights{display:block!important;text-align:left}'
            '.trip-date{padding-right:90px!important}.trip-flights{padding-top:0!important}'
            '.trip-total{position:absolute;top:0;right:0}.trip-row td{box-sizing:border-box}'
            '}</style></head>'
            f'<body style="margin:0;padding:12px;background:#f3f5f8;color:#172033;'
            f'font-family:Arial,sans-serif;line-height:1.5">'
            '<div style="max-width:760px;margin:auto;background:white;padding:18px">'
            '<h1 style="font-size:23px;margin:0">Tus vuelos a Barcelona</h1>'
            f'<p style="color:#64748b;margin:4px 0 18px">{_fmt_day(run_date)} · '
            f'{len(complete)}/{len(trips)} viajes con precio completo</p>'
            '')
    if diagnostics:
        bands = horizon_counts(run_date, diagnostics)
        for key, label in [('operational', f'Operativa · hasta {OPERATIONAL_DAYS} días'),
                           ('exploration', f'Exploración · {OPERATIONAL_DAYS+1}–{HORIZON_DAYS} días'),
                           ('outside', 'Fuera del horizonte')]:
            if key in bands:
                c = bands[key]
                html += (f'<p><b>{label}</b> · {c["legs"]-c["pending"]}/{c["legs"]} trayectos verificados'
                         f' · {c["priced"]} con precio'
                         f' · {c["pending"]} pendientes</p>')
    coverage = build_coverage(trips, decisions, family_plan)
    eligible_trips = [t for t in trips if trip_active(family_plan, t['outbound'], t['inbound'])]
    partials = (family_plan or {}).get('partial_weekends', {})
    coverage = [w for w in coverage if str(w['weekend']) not in partials]
    # Active weeks must not promote a joined stay that overlaps a covered week.
    for w in coverage:
        if weekend_active(family_plan, w['weekend']):
            w['choices'] = [t for t in w['choices'] if trip_active(family_plan, t['outbound'], t['inbound'])]
            if w['best'] not in w['choices']:
                w['best'] = None
                w['decision'] = {}
    # Purchase alerts must include ALL sampled weeks (including the full-horizon
    # cohort), rather than only the first eight daily-surveillance weekends.
    html += render_priority_digest(run_date, coverage, eligible_trips, decisions,
                                   tracking=horizon_tracking, family_plan=family_plan)
    html += render_partial_bookings(family_plan, trips)
    html += render_promotions(run_date, eligible_trips, market_history)
    html += _market_learning_panel(run_date, coverage, market_history)
    # Only the detailed flight cards are limited to close daily coverage.
    if daily_saturdays:
        daily = set(daily_saturdays)
        coverage = [week for week in coverage if week['weekend'] in daily]
    annual_outlook = annual_tt_outlook(family_plan)
    html += render_coverage(coverage,
                            join_opportunities(coverage, eligible_trips, annual_outlook),
                            annual_outlook=annual_outlook, compact=True)
    if horizon_tracking:
        html += _horizon_radar([r for r in horizon_tracking if weekend_active(family_plan, r['weekend'])], daily_saturdays)
    if decisions:
        html += ('<p style="padding:10px;background:#fff7ed"><b>Cuándo comprar</b><br>'
                 'Reglas iniciales de prudencia, todavía sin una ventana óptima aprendida: '
                 '21/42 días (normal/festivos) son topes provisionales para dejar de esperar, no fechas óptimas de compra. '
                 'Revisar como máximo cada 3 días. Cada fin de semana necesario debe quedar cubierto; si está caro, comparar horarios y aeropuertos dentro de esa semana. '
                 'El histórico compara la combinación más barata aceptable, que puede cambiar de vuelo. '
                 'Tarifas sin coste de traslados ni equipaje adicional.</p>')
    if not complete:
        html += '<p>Sin combinaciones completas verificadas.</p>'
    partial_schedule=sum(bool(query_coverage.get(key,{}).get('partial_schedule')) for key,_ in failed)
    partial_unknown=sum(bool(query_coverage.get(key,{}).get('partial_unknown')) for key,_ in failed)
    if failed:
        html += (f'<p style="padding:10px;background:#fff7ed;color:#9a3412">'
                 f'<b>{len(failed)} consultas pendientes de verificar.</b> '
                 f'{len(failed)-partial_schedule-partial_unknown} sin resultado, '
                 f'{partial_schedule} parciales sin horario compatible y {partial_unknown} parciales sin clasificar. '
                 'Las parciales no cuentan como verificadas. '
                 'Los precios completos pueden existir por otro aeropuerto; no garantizan la opción más barata.</p>')

    detailed = [t for t in eligible_trips if (not daily_saturdays or weekend_of(t['outbound']) in set(daily_saturdays)) and (t['inbound']-t['outbound']).days <= 8]
    bridges = [t for t in detailed if holiday_dates(t['outbound'], t['inbound'])]
    ordinary = [t for t in detailed if (t['inbound']-t['outbound']).days <= 4 and not holiday_dates(t['outbound'], t['inbound'])]
    # The weekly cards already show the ordinary choices; do not repeat them.
    if ordinary and not coverage:
        html += '<h2 style="font-size:18px;margin-top:24px">Opciones para cubrir tus fines de semana</h2>' + table(ordinary)
    if bridges:
        ranked = sorted([t for t in bridges if t['total'] is not None], key=lambda t: (
            workdays_affected(t['outbound'], t['inbound']), -(t['inbound']-t['outbound']).days, t['total']))
        html += '<h2 style="font-size:18px;margin-top:24px">Estancias con festivos NCIA</h2>'
        if ranked:
            t = ranked[0]
            html += (f'<p><b>Destacada por aprovechar días libres:</b> '
                     f'{date_range(t)}, {(t["inbound"]-t["outbound"]).days} noches, '
                     f'{workdays_affected(t["outbound"], t["inbound"])} laborables, {_price(t["total"])}.</p>')
        # Detailed holiday windows remain available without overwhelming the email.
        html += table(sorted(bridges, key=lambda t: (
            workdays_affected(t['outbound'], t['inbound']),
            -(t['inbound']-t['outbound']).days, t['total'] is None,
            t['total'] if t['total'] is not None else 1e9))[:10])

    available_opportunities = [o for o in get_latest_learning_opportunities(limit=100)
                               if o['run_date'] == str(run_date)
                               and o['outbound'] >= str(run_date)
                               and allowed_pair(date.fromisoformat(o['outbound']),
                                                date.fromisoformat(o['inbound']))]
    # One cheapest representative per family weekend, rather than three near-identical
    # combinations for the same date.
    by_weekend = {}
    for item in available_opportunities:
        saturday = weekend_of(date.fromisoformat(item['outbound']))
        if (saturday in set(daily_saturdays) or not trip_active(
                family_plan, date.fromisoformat(item['outbound']), date.fromisoformat(item['inbound']))):
            continue
        if saturday not in by_weekend or item['best_combo'] < by_weekend[saturday]['best_combo']:
            by_weekend[saturday] = item
    opportunities = sorted(
        sorted(by_weekend.items(), key=lambda pair: pair[1]['best_combo'])[:5]
    )
    if opportunities:
        html += ('<h2 style="font-size:18px;margin:25px 0 6px">'
                 'Oportunidades observadas a largo plazo</h2>'
                 '<p style="font-size:12px;color:#64748b">'
                 'Una opción por fin de semana, con horarios y precios '
                 'observados hoy; confirmar disponibilidad antes de comprar.</p>')
        month = None
        for saturday, item in opportunities:
            current = (saturday.year, saturday.month)
            if current != month:
                html += (f'<h3 style="font-size:14px;margin:18px 0 7px;'
                         f'padding:8px 0;border-bottom:2px solid #94a3b8">'
                         f'{MONTHS[current[1]-1].upper()} {current[0]}</h3>')
                month = current
            html += (f'<div style="border:1px solid #dbe2ea;'
                     f'padding:10px 12px;margin:8px 0;font-size:12px">'
                     f'<b>Fin de semana {saturday.day:02d}/{saturday.month:02d}</b><br>'
                     f'{_fmt_day(item["outbound"])} → {_fmt_day(item["inbound"])} · '
                     f'<b>{_price(item["best_combo"])}</b><br>')
            for leg in ['outbound', 'inbound']:
                row = dict(origin=item.get(f'{leg}_origin') or '—',
                           destination=item.get(f'{leg}_destination') or '—',
                           airline=item.get(f'{leg}_airline'),
                           outbound_departure=item.get(f'{leg}_departure_time'),
                           outbound_arrival=item.get(f'{leg}_arrival_time'),
                           price=item.get(f'best_{leg}'),
                           source_url=item.get(f'{leg}_source_url'))
                html += (f'<div style="padding:4px 0">'
                         f'<b>{"IDA" if leg == "outbound" else "VUELTA"}</b> · '
                         + flight_line(row) + '</div>')
            html += '</div>'

    if any(status != 'ok' for status in diagnostics.values()):
        failure_labels = {
            'provider_http_error': 'error de respuesta del proveedor',
            'provider_http_denied': 'el proveedor denegó el acceso',
            'provider_denied': 'el proveedor denegó el acceso',
            'provider_interstitial': 'intersticial del proveedor',
            'route_or_date_mismatch': 'la ruta o fecha no coincide',
            'incomplete_or_unstable_cards': 'fichas incompletas o todavía en carga',
            'no_parsed_flights': 'el proveedor no devolvió resultados interpretables',
            'timeout': 'tiempo de espera agotado',
            'search_error': 'error durante la consulta',
        }
        filter_labels = {
            'airline': 'aerolínea', 'stops': 'escalas',
            'schedule': 'horario', 'price_out_of_range': 'importe no válido',
        }
        entries = []
        for (origin, destination, day), status in sorted(diagnostics.items()):
            detail = query_coverage.get((origin, destination, day), {})
            prefix = f'{escape(origin)}→{escape(destination)} · {_fmt_day(day)}'
            if status in {'failed', 'provider_denied', 'partial'}:
                if detail.get('partial_schedule'):
                    continue
                reason = failure_labels.get(detail.get('failure_reason'), 'consulta sin verificar')
                label = 'resultado parcial' if status == 'partial' else 'sin verificar'
                entries.append(f'{prefix}: <b>{label}</b> ({reason})')
            elif status == 'not_yet_available':
                entries.append(f'{prefix}: <b>fecha todavía no abierta a la venta</b>')
            elif status == 'filtered_empty':
                if detail.get('result_reason') == 'provider_empty':
                    entries.append(f'{prefix}: <b>el proveedor no mostró vuelos</b>')
                    continue
                counts = detail.get('rejections', {})
                if counts.get('schedule') and not any(v for k,v in counts.items() if k!='schedule'):
                    continue
                reasons = ', '.join(f'{label}: {counts[key]}' for key, label in filter_labels.items()
                                    if counts.get(key))
                suffix = f' ({escape(reasons)})' if reasons else ''
                entries.append(f'{prefix}: <b>sin resultados compatibles</b>{suffix}')
        html += ('<h2 style="font-size:16px;margin-top:24px">Cobertura por trayecto</h2>'
                 '<p style="font-size:12px">' + '<br>'.join(entries) + '</p>')
    html += _monthly_budget(horizon_tracking, coverage, family_plan)
    used_holidays = sorted({d for t in bridges for d in holiday_dates(t['outbound'], t['inbound'])})
    html += ('<div style="border-top:1px solid #e2e8f0;margin-top:24px;padding-top:12px;'
             'font-size:11px;color:#64748b"><b>Cómo leer el informe</b><br>'
             'Total = los dos trayectos más baratos mostrados; puede combinar AMS y RTM. '
             'Los enlaces en cada precio abren la búsqueda: confirmar tarifa y equipaje. '
             'Cambio de precio = comparación con la última observación anterior. '
             'El mínimo solo se muestra a partir de 5 días con precio completo.<br>'
             'Vuelos directos de Vueling y Transavia; KLM también en las opciones habituales vía AMS. '
             f'Seguimiento operativo hasta {OPERATIONAL_DAYS} días y calendario visible hasta {HORIZON_DAYS} días. '
             'Los precios del radar incluyen fecha y pueden no seguir disponibles.<br>'
             'Viajes habituales jueves/viernes a domingo/lunes, con extensiones por festivos NCIA. '
             'Ida del jueves laborable desde las 17:00; viernes laborable antes de las 08:00 '
             'o después de las 15:30. '
             'Vuelta domingo desde las 16:00; lunes laborable con llegada a NL antes de las 09:00 '
             'o salida desde las 17:00. Los festivos NCIA permiten todos los horarios '
             'y desplazan la ventana al laborable adyacente.<br>'
             'Histórico comparable desde el 20 de octubre de 2026, con estos filtros.<br>'
             f'<b>Cupos 2027:</b> {REMOTE_WORK_DAYS} días de teletrabajo (TT) desde España y '
             f'{ANNUAL_LEAVE_DAYS} de vacaciones; arrastre pendiente de cuantificar. '
             'Los repartos por viaje son alternativas, no consumen saldo. '
             'El saldo disponible de 2026 no está verificado. '
             'Laborables: desde el día siguiente a la ida hasta la vuelta, inclusive; se supone trabajo antes de la ida.<br>')
    html += ('<b>Calendarios NCIA confirmados:</b> '
             + ', '.join(map(str, sorted(CONFIRMED_HOLIDAY_YEARS)))
             + '. Los años no listados no se usan para calibrar festivos ni '
               'se consideran semanas normales confirmadas.<br>')
    if used_holidays:
        html += '<b>Festivos presentes en las estancias analizadas:</b> ' + '; '.join(_fmt_day(d) for d in used_holidays) + '.<br>'
    return html + '</div></div></body></html>'
