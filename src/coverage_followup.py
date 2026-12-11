"""Plan bounded independent checks without treating failures as no flights."""
from datetime import timedelta

from src.decisions import BookingPolicy
from src.booking_feedback import trip_active
from src.holidays import holiday_dates

UNVERIFIED = frozenset({"failed", "partial", "provider_denied"})
AIRPORTS = ("AMS", "RTM")


def plan_independent_checks(run_date, pairs, diagnostics, family_plan,
                            *, review_within_days=14, limit=8):
    """Prioritize actual gaps that can change an imminent buying decision.

    Query statuses are from the current run. Missing (not sampled), resolved
    empty, unpublished dates and already covered trips must not create work.
    This is a queue, not evidence of availability or of a check performed.
    """
    if type(limit) is not int or not 0 <= limit <= 8 or review_within_days < 0:
        raise ValueError("Invalid independent-check budget")
    plan = family_plan or {}
    policy = BookingPolicy()
    ranks = {}
    for outbound, inbound in pairs:
        if outbound <= run_date or not trip_active(plan, outbound, inbound):
            continue
        lead = (policy.holiday_deadline_days if holiday_dates(outbound, inbound)
                else policy.ordinary_deadline_days)
        deadline = outbound - timedelta(days=lead)
        if deadline > run_date + timedelta(days=review_within_days):
            continue
        for airport in AIRPORTS:
            for leg in ((airport, "BCN", outbound), ("BCN", airport, inbound)):
                status = diagnostics.get(leg)
                if status not in UNVERIFIED:
                    continue
                rank = (deadline, outbound, leg[2], leg[0], leg[1])
                if leg not in ranks or rank < ranks[leg]:
                    ranks[leg] = rank
    return [
        dict(origin=o, destination=d, date=day, primary_status=diagnostics[(o, d, day)],
             decision_deadline=ranks[(o, d, day)][0], status="pending_independent_check")
        for o, d, day in sorted(ranks, key=ranks.get)[:limit]
    ]
