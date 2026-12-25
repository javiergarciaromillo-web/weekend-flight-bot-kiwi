from __future__ import annotations

from datetime import date, datetime
import json
import os
from pathlib import Path
from zoneinfo import ZoneInfo

from src.horizon import HORIZON_DAYS, OPERATIONAL_DAYS, horizon_counts, monitoring_plan
from src.scrapers.google_flights_ui import GOOGLE_COLLECTION_PAUSED, search_google_flights
from src.report import build_html_report
from src.emailer import send_email_html
from src.report_delivery import stage_email
from src.store import init_db, save_weekend_snapshot, get_latest_learning_opportunities, get_horizon_tracking, get_market_learning_history
from src.store import save_flight_observations, record_booking_decisions, trip_coverage_complete
from src.family import joined_pairs, load_plan
from src.learning import save_sampled_weekends
from src.puente import local_feedback, apply_feedback, feedback_html
from src.booking_feedback import render_purchase_review
from src.market_learning import render_airline_windows
from src.coverage_followup import plan_independent_checks
from src.holidays import CONFIRMED_HOLIDAY_YEARS
from src.store import get_leg_learning_history


def main() -> None:
    if GOOGLE_COLLECTION_PAUSED and not (os.getenv('KAIROS_PI')=='1' or os.environ.get('SERPAPI_KEY') or os.getenv('KAIROS_REPLAY')):
        print("[NOTICE] KAIROS fare collection paused; no report was produced or sent.")
        return

    run_date = datetime.now(ZoneInfo("Europe/Amsterdam")).date()

    init_db()
    feedback = local_feedback()
    family_plan = apply_feedback(load_plan(), feedback)

    # Search the family period even before it enters the usual seven-week horizon.
    planning_start = max(run_date, date.fromisoformat(family_plan['required_from'])) if family_plan.get('required_from') else run_date

    print(f"[INFO] Planning rolling {HORIZON_DAYS}-day fare monitoring...")
    baseline_pairs, visible_saturdays, daily_saturdays, sampled_saturdays = monitoring_plan(
        run_date, planning_start, family_plan=family_plan,
    )
    hybrid = os.getenv('KAIROS_PI')=='1'
    if hybrid:
        from src.pi_feed import collect
    else:
        from src.serp_provider import collect
    from src.family import weekend_of
    from src.booking_feedback import weekend_active
    diagnostics, query_coverage = {}, {}
    if hybrid or os.environ.get('SERPAPI_KEY') or os.getenv('KAIROS_REPLAY'):
        pairs, rows = collect(run_date, baseline_pairs, family_plan,
                              get_market_learning_history(run_date), diagnostics, query_coverage)
        baseline_pairs = pairs
        visible_saturdays = [d for d in visible_saturdays if weekend_active(family_plan,d)]
        sampled_saturdays = sorted({weekend_of(a) for a,b in pairs})
        if not hybrid: daily_saturdays = sampled_saturdays
    else:
        pairs = sorted(set(baseline_pairs + joined_pairs(baseline_pairs)))
        rows = search_google_flights(pairs, diagnostics=diagnostics, coverage=query_coverage)
    breakdown={}
    if hybrid:
        from src.pi_feed import summary
        breakdown=summary(diagnostics,query_coverage)
        print('KAIROS_COVERAGE',run_date,json.dumps(breakdown,sort_keys=True))
    followup = plan_independent_checks(run_date, pairs, diagnostics, family_plan)

    # Save and report only the final observations after all recovery attempts.
    for outbound, inbound in pairs:
        weekend_rows = [
            r for r in rows
            if r["outbound"] == outbound and r["inbound"] == inbound
        ]

        outbound_rows = [r for r in weekend_rows if r["leg_type"] == "outbound"]
        inbound_rows = [r for r in weekend_rows if r["leg_type"] == "inbound"]

        best_out = min([r["price"] for r in outbound_rows], default=None)
        best_in = min([r["price"] for r in inbound_rows], default=None)

        best_combo = None
        if best_out is not None and best_in is not None:
            best_combo = best_out + best_in

        save_weekend_snapshot(
            run_date=run_date,
            outbound=outbound,
            inbound=inbound,
            best_outbound=best_out,
            best_inbound=best_in,
            best_combo=best_combo,
            coverage_complete=trip_coverage_complete(outbound, inbound, diagnostics),
        )

    save_sampled_weekends(run_date, rows, [p for p in baseline_pairs if not hybrid or trip_coverage_complete(*p, diagnostics)], daily_saturdays=daily_saturdays)
    save_flight_observations(run_date, rows, diagnostics)
    decisions = record_booking_decisions(run_date, rows, pairs, diagnostics)

    print("[INFO] Building report...")
    radar = get_horizon_tracking(visible_saturdays)
    market_history = get_market_learning_history(run_date)
    html = build_html_report(run_date, rows, pairs=pairs, diagnostics=diagnostics,
                             decisions=decisions, family_plan=family_plan,
                             horizon_tracking=radar, daily_saturdays=daily_saturdays,
                             market_history=market_history, query_coverage=query_coverage)

    exceptions = [q for meta in query_coverage.values() for q in meta.pop('_exception_quotes', [])]
    if breakdown.get('total',{}).get('primary_stopped'):
        notice='<p>Google Flights en pausa. Cobertura limitada al respaldo de SerpApi.</p>'
        html=html.replace('</h1>','</h1>'+notice,1)
    if followup:
        note = (f"<p>Quedan {len(followup)} trayectos prioritarios pendientes de contraste "
                "independiente; la cola no implica verificación ni ausencia de vuelos.</p>")
        html = html.replace("</body>", note + "</body>") if "</body>" in html else html + note

    airline = render_airline_windows(get_leg_learning_history(run_date), run_date)
    html = html.replace('</body>', airline + '</body>') if '</body>' in html else html + airline

    personal = feedback_html(feedback, family_plan)
    if personal:
        html = html.replace('</body>', personal + '</body>') if '</body>' in html else html + personal

    # Retain the exact report and source observations for review from this chat.
    report_dir = Path('data/report')
    report_dir.mkdir(parents=True, exist_ok=True)
    (report_dir / 'report.html').write_text(html, encoding='utf-8')
    (report_dir / 'report.json').write_text(json.dumps({
        'schema_version': 3, 'provider': ('Google Flights + SerpApi' if hybrid and not breakdown.get('total',{}).get('primary_stopped') else 'SerpApi'),
        'run_date': run_date,
        'coverage_summary': breakdown,
        'operational_days': OPERATIONAL_DAYS,
        'coverage_by_horizon': horizon_counts(run_date, diagnostics),
        'pairs': pairs,
        'family_plan': {k: v for k, v in family_plan.items() if k not in ('confirmed_bookings', 'partial_weekends')},
        'monitoring_days': HORIZON_DAYS,
        'confirmed_holiday_years': sorted(CONFIRMED_HOLIDAY_YEARS),
        'independent_check_queue': followup,
        'active_promotions': [],  # Legacy sampling banner field; official terms live in the catalogue.
        'daily_weekends': daily_saturdays,
        'sampled_weekends_today': sampled_saturdays,
        'horizon_tracking': radar,
        'flights': rows,
        'decisions': [dict(outbound=o, inbound=i, **d) for (o, i), d in decisions.items()],
        'queries': [dict(origin=o, destination=d, date=day, status=status,
                         **query_coverage.get((o, d, day), {}))
                    for (o, d, day), status in diagnostics.items()],
        'learning': [o for o in get_latest_learning_opportunities(limit=100)
                     if o['run_date'] == str(run_date)],
    }, default=str, ensure_ascii=False, indent=2), encoding='utf-8')

    # Private actual purchase prices belong in the email, not public workflow artifacts.
    review = render_purchase_review(family_plan, market_history, run_date)
    if not review:
        review = ('<p><b>Sincronización de compras:</b> el puente no ha suministrado '
                  'reservas confirmadas detalladas; solo se aplican los estados de fin '
                  'de semana recibidos. Una intención de compra no confirma una reserva.</p>')
    if review:
        html = html.replace('</body>', review + '</body>') if '</body>' in html else html + review
    try:
        from contextlib import closing
        from src.store import get_conn
        from src.fare_review import review as fare_review
        quotes = [(str(r['leg_date']),r['origin'],r['destination'],r['airline'],
                   r['outbound_departure'],r['outbound_arrival'],r['price'],True) for r in rows]
        with closing(get_conn()) as conn:
            extra = fare_review(conn, run_date, quotes + exceptions)
        html = html.replace('</body>', extra + '</body>') if '</body>' in html else html + extra
    except Exception as exc:
        print('[WARN] Optional fare review unavailable', type(exc).__name__)
    private_email_path = os.environ.get("KAIROS_PRIVATE_EMAIL_PATH")
    if private_email_path:
        # The workflow delivers independently; never ship this private copy as an artifact.
        stage_email(Path(private_email_path), run_date, html)
        print("[INFO] Report ready for separate publication and email.")
    else:
        # Preserve standalone command behavior.
        print("[INFO] Sending email...")
        send_email_html(
            subject=f"Weekend Flight Report {run_date.isoformat()}",
            html_body=html,
        )

    print("[INFO] Finished.")


if __name__ == "__main__":
    main()
