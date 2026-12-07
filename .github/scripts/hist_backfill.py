#!/usr/bin/env python3
"""
.github/scripts/hist_backfill.py  (HATUA 5b, v2: ligi 17)
Inajaza jedwali JIPYA hist_events: mechi zilizoisha (magoli + kadi zenye dakika, statistics za jumla, matokeo).
Haigusi live_snapshot wala jedwali lingine lolote. Key ya API inatoka Admin tu.
Env (lazima): DATABASE_URL, APP_URL, REFRESH_SECRET
Hiari: DAYS_BACK (60), LEAGUES ('' = ligi zote 17, mf 'E0,D1'), DRY_RUN (1 = soma tu, 0 = andika)
"""
import base64
import json
import os
import re
import sys
import time
import zlib
from datetime import datetime, timedelta, timezone

import requests

APP_URL = (os.environ.get('APP_URL') or '').strip().rstrip('/')
REFRESH_SECRET = (os.environ.get('REFRESH_SECRET') or '').strip()
BASE = 'https://apiv2.allsportsapi.com/football/'
LEAGUE_MAP = {'E0': 152, 'E1': 153, 'D1': 175, 'SP1': 302, 'F1': 168, 'I1': 207,
              'N1': 244, 'B1': 63, 'P1': 266, 'T1': 322, 'G1': 178, 'SC0': 279,
              'NOR': 253, 'MEX': 235, 'BRA': 99, 'E2': 154, 'EC': 151}
DAYS_BACK = int(os.environ.get('DAYS_BACK', '60'))
ONLY = [x.strip() for x in (os.environ.get('LEAGUES') or '').split(',') if x.strip()]
DRY_RUN = os.environ.get('DRY_RUN', '1') != '0'
CHUNK = 7
_SC = re.compile(r'^\s*(\d+)\s*-\s*(\d+)\s*$')
KEYS = []


def redact(s):
    s = str(s)
    for k in KEYS:
        if k:
            s = s.replace(k, '***')
    return re.sub(r'(APIkey=)[^&\s)]+', r'\1***', s)


def key_from_admin():
    if not APP_URL or not REFRESH_SECRET:
        raise SystemExit('APP_URL au REFRESH_SECRET haipo kwenye secrets')
    last = ''
    for _ in range(3):
        try:
            r = requests.get(APP_URL + '/api/config/allsportsapi-key',
                             headers={'X-Refresh-Secret': REFRESH_SECRET}, timeout=60)
            r.raise_for_status()
            k = (r.json().get('api_key') or '').strip()
            if k:
                return k
            last = 'key ni tupu'
        except Exception as e:
            last = str(e)[:150]
        time.sleep(5)
    raise SystemExit('Imeshindwa kupata key kutoka Admin: ' + last)


def api_error(data):
    if not isinstance(data, dict):
        return 'jibu si dict'
    res = data.get('result')
    if isinstance(res, list) and res and isinstance(res[0], dict) and 'cod' in res[0] and 'event_key' not in res[0]:
        e = res[0]
        return redact('cod=%s msg=%s param=%s' % (e.get('cod'), e.get('msg'), e.get('param')))
    err = data.get('error')
    if err not in (None, 0, '0', False, '', []):
        return redact('error=%s' % str(err)[:200])
    return None


def fetch_window(key, lid, d_from, d_to):
    """-> (orodha ya mechi, kosa au None)"""
    last = 'haijulikani'
    for attempt in range(3):
        try:
            r = requests.get(BASE, params={'met': 'Fixtures', 'APIkey': key, 'leagueId': lid,
                                           'from': str(d_from), 'to': str(d_to)}, timeout=40)
            last = 'HTTP %s' % r.status_code
            if r.status_code < 400:
                try:
                    data = r.json()
                except ValueError:
                    return [], 'jibu si JSON'
                err = api_error(data)
                if err:
                    return [], err
                res = data.get('result')
                return [f for f in (res if isinstance(res, list) else []) if isinstance(f, dict)], None
            if r.status_code < 500 and r.status_code != 429:
                return [], last + ': ' + redact(r.text[:150])
        except Exception as e:
            last = 'kosa: ' + redact(e)
        time.sleep(2 * (attempt + 1))
    return [], last


def _side(d, hk, ak):
    if str(d.get(hk) or '').strip():
        return 'h'
    if str(d.get(ak) or '').strip():
        return 'a'
    return ''


def to_row(f, code):
    """Mechi iliyoisha -> safu ya hist_events, au None kama haifai."""
    if f.get('event_status') != 'Finished' or not f.get('event_key'):
        return None
    sc = _SC.match(str(f.get('event_final_result') or ''))
    if not sc:
        return None
    ht = _SC.match(str(f.get('event_halftime_result') or ''))
    gh, ga = int(sc.group(1)), int(sc.group(2))
    goals = []
    for g in (f.get('goalscorers') or []):
        if isinstance(g, dict):
            goals.append({'t': str(g.get('time') or ''), 's': str(g.get('score') or ''),
                          'side': _side(g, 'home_scorer', 'away_scorer'), 'info': str(g.get('info') or '')})
    cards = []
    for c in (f.get('cards') or []):
        if isinstance(c, dict):
            cards.append({'t': str(c.get('time') or ''), 'card': str(c.get('card') or ''),
                          'side': _side(c, 'home_fault', 'away_fault')})
    stats = []
    for s in (f.get('statistics') or []):
        if isinstance(s, dict):
            stats.append({'type': s.get('type'), 'home': s.get('home'), 'away': s.get('away')})
    slim = {'event_key': f.get('event_key'), 'date': f.get('event_date'), 'time': f.get('event_time'),
            'league': code, 'home': f.get('event_home_team'), 'away': f.get('event_away_team'),
            'ft': str(f.get('event_final_result') or ''), 'ht': str(f.get('event_halftime_result') or ''),
            'referee': f.get('event_referee'), 'goals': goals, 'cards': cards, 'stats': stats}
    raw = json.dumps(slim, ensure_ascii=False, separators=(',', ':'), default=str)
    payload = base64.b64encode(zlib.compress(raw.encode('utf-8'), 6)).decode('ascii')
    return {'ev_key': str(f.get('event_key')), 'league': code, 'match_date': str(f.get('event_date') or '')[:10],
            'home': str(f.get('event_home_team') or '')[:120], 'away': str(f.get('event_away_team') or '')[:120],
            'score_h': gh, 'score_a': ga,
            'ht_h': int(ht.group(1)) if ht else None, 'ht_a': int(ht.group(2)) if ht else None,
            'goals_ok': 1 if len(goals) == gh + ga else 0, 'cards_n': len(cards), 'stats_n': len(stats),
            'payload': payload, 'created': datetime.utcnow()}


def get_engine():
    from sqlalchemy import create_engine
    url = os.environ.get('DATABASE_URL')
    if not url:
        raise SystemExit('DATABASE_URL haipo')
    if url.startswith('postgres://'):
        url = url.replace('postgres://', 'postgresql://', 1)
    url = url.replace('postgresql+psycopg://', 'postgresql+psycopg2://', 1)
    if url.startswith('postgresql://'):
        url = url.replace('postgresql://', 'postgresql+psycopg2://', 1)
    return create_engine(url, pool_pre_ping=True)


def ensure_table(cx, pg):
    from sqlalchemy import text
    idt = 'BIGSERIAL PRIMARY KEY' if pg else 'INTEGER PRIMARY KEY AUTOINCREMENT'
    cx.execute(text(
        'CREATE TABLE IF NOT EXISTS hist_events (id %s, ev_key VARCHAR(80) NOT NULL, league VARCHAR(20), '
        'match_date VARCHAR(10), home VARCHAR(120), away VARCHAR(120), score_h INTEGER, score_a INTEGER, '
        'ht_h INTEGER, ht_a INTEGER, goals_ok INTEGER, cards_n INTEGER, stats_n INTEGER, payload TEXT, '
        'created TIMESTAMP NOT NULL)' % idt))
    cx.execute(text('CREATE UNIQUE INDEX IF NOT EXISTS uq_hist_events ON hist_events (ev_key)'))
    cx.execute(text('CREATE INDEX IF NOT EXISTS ix_hist_events_date ON hist_events (match_date)'))


INSERT_SQL = ('INSERT INTO hist_events (ev_key, league, match_date, home, away, score_h, score_a, ht_h, ht_a, '
              'goals_ok, cards_n, stats_n, payload, created) VALUES (:ev_key, :league, :match_date, :home, :away, '
              ':score_h, :score_a, :ht_h, :ht_a, :goals_ok, :cards_n, :stats_n, :payload, :created) '
              'ON CONFLICT (ev_key) DO NOTHING')


def main():
    from sqlalchemy import inspect, text
    key = key_from_admin()
    KEYS.append(key)
    print('::add-mask::' + key)
    codes = [c for c in LEAGUE_MAP if (not ONLY or c in ONLY)]
    if not codes:
        raise SystemExit('LEAGUES hazina ligi yoyote halali: %s' % ONLY)
    eng = get_engine()
    pg = 'postgres' in eng.dialect.name
    existing = set()
    if inspect(eng).has_table('hist_events'):
        with eng.connect() as cx:
            existing = {r[0] for r in cx.execute(text('SELECT ev_key FROM hist_events')).fetchall()}
    if not DRY_RUN:
        with eng.begin() as cx:
            ensure_table(cx, pg)
    d_to = datetime.now(timezone.utc).date()
    d_from = d_to - timedelta(days=DAYS_BACK)
    print('Hali: %s | kipindi %s hadi %s | ligi %s | tayari kwenye hist_events: %d'
          % ('JARIBIO (haiandiki)' if DRY_RUN else 'KUANDIKA', d_from, d_to, ','.join(codes), len(existing)))
    fails = 0
    tot_new = 0
    for code in codes:
        rows, seen, wfail = [], set(), 0
        start = d_from
        while start <= d_to:
            end = min(start + timedelta(days=CHUNK - 1), d_to)
            res, err = fetch_window(key, LEAGUE_MAP[code], start, end)
            if err:
                wfail += 1
                print('   %s %s..%s: KOSA %s' % (code, start, end, err))
            for f in res:
                r = to_row(f, code)
                if r and r['ev_key'] not in seen:
                    seen.add(r['ev_key'])
                    rows.append(r)
            start = end + timedelta(days=1)
            time.sleep(0.3)
        fails += wfail
        new = [r for r in rows if r['ev_key'] not in existing]
        n = len(rows) or 1
        print('%s: zilizoisha %d | mpya %d | magoli sahihi %.0f%% | zenye kadi %.0f%% | zenye statistics %.0f%% | vipande vilivyoshindwa %d' % (
            code, len(rows), len(new), 100.0 * sum(r['goals_ok'] for r in rows) / n,
            100.0 * sum(1 for r in rows if r['cards_n'] > 0) / n,
            100.0 * sum(1 for r in rows if r['stats_n'] > 0) / n, wfail))
        if new and not DRY_RUN:
            for i in range(0, len(new), 200):
                with eng.begin() as cx:
                    cx.execute(text(INSERT_SQL), new[i:i + 200])
            existing.update(r['ev_key'] for r in new)
        tot_new += len(new)
    print('--- JUMLA mpya: %d | vipande vilivyoshindwa: %d' % (tot_new, fails))
    if not DRY_RUN:
        with eng.connect() as cx:
            n = cx.execute(text('SELECT COUNT(*) FROM hist_events')).scalar()
        print('Jumla ya safu kwenye hist_events sasa: %s' % n)
    if fails:
        sys.exit(1)


if __name__ == '__main__':
    main()