"""Private service slots with optimistic locking. Never put secrets in payloads."""
import base64
import hashlib
import json
import os
import sqlite3
import sys
import zlib
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from src.puente import _request


def read(slot):
    r = _request('/api/bridge',dict(kind='operations',action='read',slot=slot))
    return r['value'], r['version']


def write(slot,value,version):
    return _request('/api/bridge',dict(kind='operations',action='write',slot=slot,
                                      version=version,value=value))['version']


def local_day():
    return datetime.now(ZoneInfo('Europe/Amsterdam')).date()


def cipher():
    from cryptography.fernet import Fernet
    key = os.environ['PUENTE_SITE_TOKEN']
    if not key:
        raise ValueError('Missing site token')
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(
        b'kairos-private-state-v1:' + key.encode()).digest()))


def valid(path):
    if not path.is_file() or not path.stat().st_size:
        return 0
    try:
        with sqlite3.connect(path.as_uri()+'?mode=ro', uri=True) as db:
            if db.execute('pragma quick_check').fetchone()!=('ok',):
                return 0
            return db.execute('select count(*) from booking_decisions').fetchone()[0]
    except sqlite3.Error:
        return 0


def fetch_copy(meta):
    data = ''.join(read(f"chunk-{meta['bank']}-{i}")[0] for i in range(meta['parts']))
    raw = zlib.decompress(cipher().decrypt(data.encode()))
    if hashlib.sha256(raw).hexdigest()!=meta['digest']:
        raise RuntimeError('Invalid backup digest')
    return raw


def database(save=False):
    path = Path('data/prices.db').resolve()
    records = valid(path)
    state, version = read('backup')
    state = state or {}
    current = state.get('current',{})
    if not save:
        if records and (not current or hashlib.sha256(path.read_bytes()).hexdigest()==current['digest']):
            return
        for key in ('current','previous'):
            if not state.get(key):
                continue
            try:
                temp = path.with_suffix('.restore')
                temp.write_bytes(fetch_copy(state[key]))
                if valid(temp)==state[key]['records'] and valid(temp)>=records:
                    temp.replace(path)
                    print('Verified private database restored')
                    return
            except Exception:
                print('Backup generation unavailable:',key)
        if records and records>=current.get('records',0):
            return
        raise RuntimeError('No verified history available')
    if not records or records<current.get('records',0):
        raise RuntimeError('Refusing to overwrite history with incomplete DB')
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if current.get('digest')==digest:
        return
    bank = (current.get('bank',-1)+1)%3
    token = cipher().encrypt(zlib.compress(raw)).decode()
    parts = [token[i:i+500000] for i in range(0,len(token),500000)]
    if len(parts)>999:
        raise RuntimeError('Backup exceeds slot limit')
    for i,part in enumerate(parts):
        slot = f'chunk-{bank}-{i}'
        write(slot,part,read(slot)[1])
    meta = dict(bank=bank,parts=len(parts),digest=digest,records=records,
                at=datetime.now(timezone.utc).isoformat())
    if fetch_copy(meta)!=raw:
        raise RuntimeError('Backup readback failed')
    write('backup',dict(current=meta,previous=current),version)
    print('Private backup verified:',records,'decisions')


if __name__ == '__main__':
    cmd = sys.argv[1]
    if cmd=='mail':
        write('mail',dict(day=str(local_day())),read('mail')[1])
    elif cmd in ('restore','save'):
        database(cmd=='save')
