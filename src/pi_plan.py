"""Plan whole journeys first, reusing shared departure and return searches."""
from datetime import date,timedelta
from src.horizon import monitoring_plan,HORIZON_DAYS
from src.family import joined_pairs
from src.planner import allowed_pair
from src.booking_feedback import trip_active

def candidates(day,base,plan):
    def valid(p):
        return p[0]>=day and allowed_pair(*p) and trip_active(plan,*p)
    primary=sorted(p for p in set(base+joined_pairs(base)) if valid(p))
    yield from primary
    if len({k for p in primary for k in enumerate(p)})>=74:return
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

def select(day,base,plan,priority):
    used=set()
    pairs=set()
    def add(p):
        keys=set(enumerate(p))
        if len(used|keys)<=74:
            used.update(keys)
            pairs.add(p)
    for p in priority:
        if allowed_pair(*p) and trip_active(plan,*p):add(p)
    for p in candidates(day,base,plan):
        add(p)
    return sorted(pairs)
