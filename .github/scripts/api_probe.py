#!/usr/bin/env python3
"""
.github/scripts/api_probe.py  (HATUA 5 - jaribio dogo, SOMA TU: haiandiki chochote popote)

Swali moja: je, AllSportsAPI inarudisha dakika za MAGOLI na KADI kwa mechi ZILIZOISHA (Fixtures)?
Kama ndiyo, tunaweza kuijaza historia ya maelfu ya mechi ili live model ijifunze athari za matokeo/kadi/muda.
Inaomba ligi 4 tu kwa siku chache zilizopita (maombi ~4) na kuchapisha muhtasari kwenye log. Key haichapishwi.
Env: ALLSPORTSAPI_KEY (lazima), DAYS (21)
"""
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone

import requests

KEY = os.environ.get('ALLSPORTSAPI_KEY') or ''
BASE = 'https://apiv2.allsportsapi.com/football/'
LEAGUES = {'E0': 152, 'SP1': 302, 'I1': 207, 'D1': 175}
DAYS = int(os.environ.get('DAYS', '21'))


def redact(s):
    s = str(s)
    if KEY:
        s = s.replace(KEY, '***')
    return re.sub(r'(APIkey=)[^&\s)]+', r'\1***', s)


def get_fixtures(lid, d_from, d_to):
    for attempt in range(3):
        try:
            r = requests.get(BASE, params={'met': 'Fixtures', 'APIkey': KEY, 'leagueId': lid, 'from': d_from, 'to': d_to}, timeout=40)
            if r.status_code < 400:
                return r.json()
            print('   HTTP', r.status_code, r.reason)
            if r.status_code < 500 and r.status_code != 429:
                break
        except Exception as e:
            print('   kosa:', redact(e))
        time.sleep(2 * (attempt + 1))
    return None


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


def main():
    if not KEY:
        print('ALLSPORTSAPI_KEY haipo kwenye secrets')
        sys.exit(1)
    d_to = datetime.now(timezone.utc).date()
    d_from = d_to - timedelta(days=DAYS)
    print('Kipindi: %s hadi %s' % (d_from, d_to))
    tot = {}
    sg = sc = None
    for code, lid in LEAGUES.items():
        data = get_fixtures(lid, str(d_from), str(d_to))
        if not data:
            print('%s: hakuna jibu' % code)
            continue
        res = data.get('result') or []
        st, g, c = analyse(res)
        print('%s: mechi zilizoisha %d | zenye magoli %d -> goalscorers zipo %d, zote zina dakika %d, idadi inalingana na alama %d | '
              'kadi zipo %d (dakika %d, nyekundu %d) | statistics %d (corners %d, yellow %d)' % (
                  code, st['finished'], st['goal_matches'], st['gs_present'], st['gs_with_minute'], st['gs_count_match'],
                  st['cards_present'], st['cards_with_minute'], st['red_seen'], st['stats_present'], st['stats_corners'], st['stats_yellow']))
        for k, v in st.items():
            tot[k] = tot.get(k, 0) + v
        sg = sg or g
        sc = sc or c
        time.sleep(0.3)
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