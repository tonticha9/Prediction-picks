#!/usr/bin/env python3
"""
.github/scripts/api_probe.py  v3 (HATUA 5a - SOMA TU: haiandiki popote)
v3: inatambua jibu la kosa la API (cod/msg/param), inajaribu key ya Admin na ya GitHub Secret,
    na inaomba mechi kwa vipande vya siku 7.
Env: ALLSPORTSAPI_KEY, APP_URL, REFRESH_SECRET, DAYS (21)
"""
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone

import requests

SECRET_KEY = (os.environ.get('ALLSPORTSAPI_KEY') or '').strip()
APP_URL = (os.environ.get('APP_URL') or '').strip().rstrip('/')
REFRESH_SECRET = (os.environ.get('REFRESH_SECRET') or '').strip()
BASE = 'https://apiv2.allsportsapi.com/football/'
LEAGUES = {'E0': 152, 'SP1': 302, 'I1': 207, 'D1': 175}
DAYS = int(os.environ.get('DAYS', '21'))
CHUNK_DAYS = 7
ALL_KEYS = []


def redact(s):
    s = str(s)
    for k in ALL_KEYS:
        if k:
            s = s.replace(k, '***')
    return re.sub(r'(APIkey=)[^&\s)]+', r'\1***', s)


def key_from_admin():
    if not APP_URL or not REFRESH_SECRET:
        print('Admin: APP_URL au REFRESH_SECRET haipo kwenye secrets - naruka Admin')
        return ''
    try:
        r = requests.get(APP_URL + '/api/config/allsportsapi-key',
                         headers={'X-Refresh-Secret': REFRESH_SECRET}, timeout=60)
        r.raise_for_status()
        k = (r.json().get('api_key') or '').strip()
        print('Admin: ' + ('key imepatikana' if k else 'jibu limefika lakini key ni tupu'))
        return k
    except Exception as e:
        print('Admin: imeshindwa (%s)' % redact(e))
        return ''


def get_fixtures(key, lid, d_from, d_to):
    """-> (json au None, maelezo)"""
    last = 'haijulikani'
    for attempt in range(3):
        try:
            r = requests.get(BASE, params={'met': 'Fixtures', 'APIkey': key, 'leagueId': lid,
                                           'from': d_from, 'to': d_to}, timeout=40)
            last = 'HTTP %s' % r.status_code
            if r.status_code < 400:
                try:
                    return r.json(), last
                except ValueError:
                    return None, last + ' (jibu si JSON): ' + redact(r.text[:200])
            if r.status_code < 500 and r.status_code != 429:
                return None, last + ': ' + redact(r.text[:200])
        except Exception as e:
            last = 'kosa: ' + redact(e)
        time.sleep(2 * (attempt + 1))
    return None, last


def api_error(data):
    """Rudisha maelezo ya kosa la API, au None kama jibu ni sawa."""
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


def fetch_range(key, lid, d_from, d_to):
    """Omba kwa vipande vya siku CHUNK_DAYS. -> (orodha ya mechi, kosa au None)"""
    out, seen = [], set()
    start = d_from
    while start <= d_to:
        end = min(start + timedelta(days=CHUNK_DAYS - 1), d_to)
        data, info = get_fixtures(key, lid, str(start), str(end))
        if data is None:
            return out, '%s..%s: %s' % (start, end, info)
        err = api_error(data)
        if err:
            return out, '%s..%s: %s' % (start, end, err)
        res = data.get('result')
        for f in (res if isinstance(res, list) else []):
            if isinstance(f, dict):
                k = f.get('event_key')
                if k in seen:
                    continue
                seen.add(k)
                out.append(f)
        start = end + timedelta(days=1)
        time.sleep(0.3)
    return out, None


def _minute(t):
    m = re.match(r'^\s*(\d{1,3})', str(t or ''))
    return int(m.group(1)) if m else None


def analyse(fixtures):
    fin = [f for f in fixtures if f.get('event_status') == 'Finished']
    st = {'finished': len(fin), 'goal_matches': 0, 'gs_present': 0, 'gs_with_minute': 0, 'gs_count_match': 0,
          'cards_present': 0, 'cards_with_minute': 0, 'red_seen': 0, 'stats_present': 0, 'stats_corners': 0, 'stats_yellow': 0}
    sample_gs = sample_card = None
    for f in fin:
        m = re.match(r'^\s*(\d+)\s*-\s*(\d+)\s*$', str(f.get('event_final_result') or ''))
        goals = (int(m.group(1)) + int(m.group(2))) if m else None
        gs = f.get('goalscorers') or []
        cd = f.get('cards') or []
        stats = f.get('statistics') or []
        if goals:
            st['goal_matches'] += 1
            if gs:
                st['gs_present'] += 1
                if all(_minute(g.get('time')) is not None for g in gs if isinstance(g, dict)):
                    st['gs_with_minute'] += 1
                if len(gs) == goals:
                    st['gs_count_match'] += 1
                if sample_gs is None and isinstance(gs[0], dict):
                    sample_gs = gs[0]
        if cd:
            st['cards_present'] += 1
            if all(_minute(c.get('time')) is not None for c in cd if isinstance(c, dict)):
                st['cards_with_minute'] += 1
            if any('red' in str(c.get('card') or '').lower() for c in cd if isinstance(c, dict)):
                st['red_seen'] += 1
            if sample_card is None and isinstance(cd[0], dict):
                sample_card = cd[0]
        if stats:
            st['stats_present'] += 1
            types = {str(s.get('type') or '').lower() for s in stats if isinstance(s, dict)}
            if any('corner' in t for t in types):
                st['stats_corners'] += 1
            if any('yellow' in t for t in types):
                st['stats_yellow'] += 1
    return st, sample_gs, sample_card


def pick_key():
    cands = []
    a = key_from_admin()
    if a:
        cands.append(('Admin', a))
    if SECRET_KEY:
        if SECRET_KEY != a:
            cands.append(('GitHub Secret', SECRET_KEY))
        else:
            print('GitHub Secret ni sawa na ya Admin')
    else:
        print('GitHub Secret ALLSPORTSAPI_KEY haina thamani')
    for _, k in cands:
        ALL_KEYS.append(k)
        print('::add-mask::' + k)
    today = datetime.now(timezone.utc).date()
    chosen = None
    for name, k in cands:
        data, info = get_fixtures(k, 152, str(today - timedelta(days=3)), str(today))
        err = info if data is None else api_error(data)
        print('Jaribio la key [%s] (urefu %d): %s' % (name, len(k), 'SAWA' if not err else 'KOSA -> ' + str(err)))
        if not err and chosen is None:
            chosen = (name, k)
    return chosen


def main():
    chosen = pick_key()
    if not chosen:
        print('Hakuna key inayofanya kazi. Soma msg/param hapo juu: key iwekwe upya Admin (na GitHub Secret ALLSPORTSAPI_KEY) au tatizo ni plan ya API.')
        sys.exit(1)
    name, key = chosen
    print('Natumia key ya: %s' % name)
    d_to = datetime.now(timezone.utc).date()
    d_from = d_to - timedelta(days=DAYS)
    print('Kipindi: %s hadi %s (vipande vya siku %d)' % (d_from, d_to, CHUNK_DAYS))
    tot = {}
    sg = sc = None
    for code, lid in LEAGUES.items():
        res, err = fetch_range(key, lid, d_from, d_to)
        if err:
            print('%s: KOSA %s | mechi zilizopatikana kabla ya kosa: %d' % (code, err, len(res)))
            if not res:
                continue
        stat = {}
        for f in res:
            k = str(f.get('event_status') or '(tupu)')
            stat[k] = stat.get(k, 0) + 1
        top = dict(sorted(stat.items(), key=lambda kv: -kv[1])[:6])
        print('%s | mechi zote=%d | hali za mechi=%s' % (code, len(res), top))
        if res:
            print('   funguo za mechi ya kwanza:', sorted(res[0].keys())[:40])
        st, g, c = analyse(res)
        print('   mechi zilizoisha %d | zenye magoli %d -> goalscorers zipo %d, zote zina dakika %d, idadi inalingana na alama %d | '
              'kadi zipo %d (dakika %d, nyekundu %d) | statistics %d (corners %d, yellow %d)' % (
                  st['finished'], st['goal_matches'], st['gs_present'], st['gs_with_minute'], st['gs_count_match'],
                  st['cards_present'], st['cards_with_minute'], st['red_seen'], st['stats_present'], st['stats_corners'], st['stats_yellow']))
        for k, v in st.items():
            tot[k] = tot.get(k, 0) + v
        sg = sg or g
        sc = sc or c
    print('--- JUMLA:', tot)
    if sg:
        print('Mfano wa goalscorer (sehemu za muundo tu):', {k: (v if k in ('time', 'score', 'info') else '...') for k, v in sg.items()})
    if sc:
        print('Mfano wa kadi (sehemu za muundo tu):', {k: (v if k in ('time', 'card', 'info') else '...') for k, v in sc.items()})
    gm = tot.get('goal_matches', 0)
    if gm:
        print('ASILIMIA: goalscorers zenye dakika = %.0f%% | idadi sahihi ya magoli = %.0f%%' % (
            100.0 * tot.get('gs_with_minute', 0) / gm, 100.0 * tot.get('gs_count_match', 0) / gm))


if __name__ == '__main__':
    main()