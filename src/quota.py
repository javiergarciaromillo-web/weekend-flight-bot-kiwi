"""Pre-debit every search; a timeout never refunds an uncertain attempt."""
from datetime import date
import json
import os
import zlib
from src.operations import read, write, cipher, local_day

LIMIT = 235


def reconcile(old, account, today):
    renewal = account['plan_renewal_date']
    days = (date.fromisoformat(renewal)-today).days
    if not 1<=days<=32 or float(account['plan_monthly_price'])!=0 or account['searches_per_month']!=250:
        raise RuntimeError('Free cycle not confirmed')
    if old and renewal!=old['renewal'] and str(today)<old['renewal']:
        raise RuntimeError('Unexpected renewal change')
    q = dict(old) if old and old['renewal']==renewal else dict(
        renewal=renewal,left=250,normal=0,deal=0,explore=0,audit=0)
    if q.get('day')!=str(today):
        q.update(day=str(today),count=0)
    q['left'] = min(q['left'],int(account['plan_searches_left']))
    spendable = q['left']-15
    if spendable<2 or q['count']:
        raise RuntimeError('Reserve or daily limit reached')
    q['limit'] = min(8,spendable,max(2,round(spendable/days)))
    q['projected'] = min(LIMIT,250-q['left']+q['limit']*days)
    return q


class Batch:
    def __init__(self,today,replay):
        self.today = today
        self.slot = 'batch-'+str(today.toordinal()%2)
        self.replay = replay
        self.q,self.version = read('ledger')
        data,self.rev = read(self.slot)
        self.items = {}
        if replay:
            saved = json.loads(zlib.decompress(cipher().decrypt(data.encode())))
            if saved['day']!=str(today) or self.q['day']!=str(today):
                raise RuntimeError('No same-day observations')
            self.items = saved['items']
            self.pairs = [tuple(map(date.fromisoformat,p)) for p in saved['pairs']]

    def debit(self,kind):
        q = self.q
        if self.replay or local_day()!=self.today or q['count']>=q['limit'] or q['left']<=15:
            raise RuntimeError('No remaining allowance')
        q['count']+=1
        q['left']-=1
        q[kind]+=1
        self.version = write('ledger',q,self.version)

    def save(self,key,rows,diag,coverage):
        self.items[key] = [rows,[[*k,v,coverage[k]] for k,v in diag.items()]]
        payload = json.dumps(dict(day=self.today,pairs=self.pairs,items=self.items),default=str)
        blob = cipher().encrypt(zlib.compress(payload.encode())).decode()
        self.rev = write(self.slot,blob,self.rev)

    def restore(self,key,diag,coverage):
        rows,details = self.items.get(key,([],[]))
        for x,y,d,status,info in details:
            k = (x,y,date.fromisoformat(d))
            diag[k],coverage[k] = status,info
        return [dict(row,leg_date=date.fromisoformat(row['leg_date'])) for row in rows]
