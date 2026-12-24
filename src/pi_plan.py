"""Plan whole journeys first, reusing shared departure and return searches."""
from datetime import date,timedelta
from src.horizon import monitoring_plan, HORIZON_DAYS, operational
from src.family import joined_pairs, weekend_of
from src.holidays import HOLIDAYS
from src.planner import allowed_pair
from src.booking_feedback import trip_active

def candidates(day,base,plan):
    def valid(p):
        return p[0]>=day and allowed_pair(*p) and trip_active(plan,*p)
    primary=sorted(p for p in set(base+joined_pairs(base)) if valid(p))
    yield from primary
    # A full calendar can still leave room when distant dates are deferred.
    # Retain today's full candidate list for older Pi snapshots.
    if len({k for p in primary if operational(day,p[1]) for k in enumerate(p)})>=74:return
    # Extra slots only go to active dates already due within the next week.
    start=date.fromisoformat(plan.get('required_from') or str(day))
    known=set(primary)
    for n in range(1,8):
        other=day+timedelta(days=n)
        due=monitoring_plan(other,max(start,other),family_plan=plan)[0]
        for p in due:
            if p not in known and p[0]<=day+timedelta(days=HORIZON_DAYS) and valid(p):
                known.add(p)
                yield p

def select(day, base, plan, priority):
    """Select whole trips. One directional date costs two airport checks."""
    used, pairs = set(), set()
    def add(pair):
        keys = set(enumerate(pair))
        if len(used | keys) > 74:
            return False
        used.update(keys)
        pairs.add(pair)
        return True

    for a, b in priority:
        if (day <= a and operational(day, b) and allowed_pair(a, b)
                and trip_active(plan, a, b)):
            add((a, b))

    due = set(base + joined_pairs(base))
    spare, distant = [], []
    for pair in candidates(day, base, plan):
        a, b = pair
        if operational(day, b):
            if pair in due:
                add(pair)
            else:
                spare.append(pair)
        elif pair in due and (b - day).days <= HORIZON_DAYS:
            # One of the normal weekly phases, never tomorrow's lookahead.
            if day.toordinal() % 7 == (weekend_of(a).toordinal() // 7) % 7:
                distant.append(pair)

    # Explore at most one pair after the operational schedule, before
    # pulling forward optional work. Rotate variants and prefer holidays.
    def holiday(pair):
        return any(pair[0] <= h <= pair[1] for h in HOLIDAYS)
    for special in (True, False):
        group = [p for p in distant if holiday(p) == special]
        if group:
            i = (day.toordinal() // 7) % len(group)
            if any(add(p) for p in group[i:] + group[:i]):
                break

    def tier(pair):
        lead = (pair[0] - day).days
        return 0 if lead <= 90 else 1 if lead <= 180 else 2
    for pair in sorted(spare, key=tier):
        add(pair)
    return sorted(pairs)
