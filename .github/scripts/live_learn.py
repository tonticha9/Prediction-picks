#!/usr/bin/env python3
"""
.github/scripts/live_learn.py  (HATUA 4B + 4C + 4D, Dec 2026)

LIVE MODEL INAJIFUNZA YENYEWE KILA SIKU - bila wewe kugusa chochote.

Inafanya nini (kila siku, kupitia GitHub Actions):
  1. Inasoma live_snapshot kutoka database (DATABASE_URL, ileile ya Job A) - mechi zilizoisha tu.
  2. Kwa kila mechi inaunda "mifano": hali ya mechi dakika fulani + probability ya pre-match (shadow/archive) + MATOKEO HALISI
     ya kila soko (goli, BTTS, 1X2, DC, team goals, kipindi cha 1/2, goli linalofuata, goli ndani ya dakika 10, corners, yellows).
  3. Inajifunza vigezo vya model (PARAMS) kwa kupunguza makosa (log-loss) ya MASOKO YOTE kwa usawa, mechi za karibuni zikipewa uzito zaidi
     (HALF_LIFE_DAYS) ili model isizeeke.
  4. Inajifunza usahihishaji (calibration) wa kila soko na kila kipindi cha mechi (0-29, 30-59, 60+), kwa ulinzi mkali wa overfitting.
  5. KINGA (4D): vigezo vipya vinachapishwa TU kama vinashinda vya sasa kwenye mechi za karibuni ambazo hazikutumika kujifunza.
     Vikishindwa, vya sasa vinabaki. Data ikiwa haitoshi, hakuna kinachobadilika.
  6. Inaandika data/live_params.json (live_predictions inalisoma lenyewe) na data/live_learn_report.json (kipimo cha makosa kwa kila soko).

HATUA 5d (Dec 8 2026): Livescore API haitumi picha ya FT (bucket 9999 = 0), kwa hiyo mechi za live_snapshot hazikuweza kutumika. Sasa matokeo ya mwisho (goli, HT, kadi,
corners/yellows) ya mechi ya live_snapshot yanachukuliwa kutoka hist_events (ev_key ni ile ile) pale picha ya FT haipo.
HATUA 5c (Dec 7 2026): pia inasoma jedwali hist_events (mechi zilizoisha zenye dakika halisi za magoli na kadi). Mechi hizi zinaongeza
mifano ya masoko ya goli/matokeo/BTTS/DC/vipindi/goli linalofuata. HAZINA takwimu za dakika kwa dakika, kwa hiyo hazifundishi corners/kadi
wala shinikizo la mashambulizi (hivyo vinabaki kwa live_snapshot pekee). Mechi inayotumia pre-match probability tu (archive ya shadow);
mechi zisizo na pre-match zinarukwa. Mechi iliyopo pia kwenye live_snapshot inatumia live_snapshot (yenye takwimu), si hist_events.

Env: DATABASE_URL (lazima). Hiari: LEARN_DAYS(150) HALF_LIFE_DAYS(30) MIN_MATCHES(40) MIN_CAL_N(300) STEP_MIN(4) TUNE_N(2500)
     TIME_BUDGET_SEC(1500) MIN_GAIN(0.0003) VAL_FRAC(0.25) DRY_RUN(0)
     USE_HIST(1) HIST_MAX_MATCHES(1200) HIST_STEP_MIN(6) HIST_WEIGHT(0.6)
"""
import base64
import csv
import gzip
import json
import math
import os
import random
import re
import sys
import time
import zlib
from datetime import datetime, timedelta

sys.path.insert(0, os.getcwd())
import live_model as lm   # noqa: E402

try:
    import live_scores as ls   # kwa team_key / _same (ulinganisho wa majina)
except Exception:                # pragma: no cover
    ls = None


def _env_f(name, default):
    try:
        return float(os.environ.get(name, default))
    except Exception:
        return float(default)


LEARN_DAYS = _env_f('LEARN_DAYS', 150)
HALF_LIFE = _env_f('HALF_LIFE_DAYS', 30)
MIN_MATCHES = int(_env_f('MIN_MATCHES', 40))
MIN_CAL_N = int(_env_f('MIN_CAL_N', 300))
STEP_MIN = int(_env_f('STEP_MIN', 4))
TUNE_N = int(_env_f('TUNE_N', 2500))
TIME_BUDGET = _env_f('TIME_BUDGET_SEC', 1500)
MIN_GAIN = _env_f('MIN_GAIN', 0.0003)
VAL_FRAC = _env_f('VAL_FRAC', 0.25)
DRY_RUN = os.environ.get('DRY_RUN', '0') == '1'
USE_HIST = os.environ.get('USE_HIST', '1') != '0'
HIST_MAX_MATCHES = int(_env_f('HIST_MAX_MATCHES', 1200))
HIST_STEP_MIN = max(2, int(_env_f('HIST_STEP_MIN', 6)))
HIST_WEIGHT = _env_f('HIST_WEIGHT', 0.6)
ARCHIVE_DIR = os.environ.get('ARCHIVE_DIR', os.path.join('shadow', 'archive'))
PARAMS_PATH = os.environ.get('PARAMS_PATH', os.path.join('data', 'live_params.json'))
REPORT_PATH = os.environ.get('REPORT_PATH', os.path.join('data', 'live_learn_report.json'))
LOG_PATH = os.environ.get('LOG_PATH', os.path.join('shadow', 'live_learn_log.csv'))
T0 = time.time()

V8_MARKETS = (
    'goals_over_05', 'goals_over_15', 'goals_over_25', 'goals_over_35', 'goals_over_45',
    'home_goals_over_05', 'home_goals_over_15', 'home_goals_over_25',
    'away_goals_over_05', 'away_goals_over_15', 'away_goals_over_25',
    'btts', 'home_win', 'away_win', 'dc_1x', 'dc_x2', 'dc_12',
    'corners_over_75', 'corners_over_85', 'corners_over_95', 'corners_over_105', 'corners_over_115',
    'yellows_over_25', 'yellows_over_35', 'yellows_over_45', 'yellows_over_55',
)

# vigezo vinavyojifunzwa: (jina, chini, juu, hatua ya kuzidisha/kuongeza, aina)
TUNABLE = (
    ('lead_dn', 0.0, 0.25, 0.02, 'add'), ('trail_up', 0.0, 0.30, 0.03, 'add'), ('late_boost', 0.0, 1.5, 0.2, 'add'),
    ('fav_trail', 0.0, 1.5, 0.2, 'add'), ('red_own', 0.40, 1.0, 0.05, 'add'), ('red_opp', 1.0, 1.8, 0.05, 'add'),
    ('threat_beta', 0.0, 0.6, 0.05, 'add'), ('mom_beta', 0.0, 0.5, 0.04, 'add'), ('bayes_k', 1.0, 30.0, 1.3, 'mul'),
    ('share_1h', 0.35, 0.55, 0.01, 'add'), ('ramp', 1.0, 1.4, 0.04, 'add'), ('threat_k', 2.0, 10.0, 1.2, 'mul'),
    # corners/kadi: mwendo wao wenyewe wa muda, nguvu ya kuamini hesabu iliyoonekana, na hesabu isiyojulikana
    ('corner_a', 1.0, 30.0, 1.3, 'mul'), ('yellow_a', 0.5, 15.0, 1.3, 'mul'), ('cnt_ramp', 1.0, 1.4, 0.04, 'add'),
    ('cnt_share_1h', 0.40, 0.55, 0.01, 'add'), ('miss_zero_w', 0.0, 1.0, 0.1, 'add'),
)


def log(msg):
    print('[live_learn %5.0fs] %s' % (time.time() - T0, msg), flush=True)


def out_of_time(frac=1.0):
    return (time.time() - T0) > TIME_BUDGET * frac


# ================================================================
# 1) DATA: database + archive ya pre-match
# ================================================================
def unpack(payload):
    try:
        return json.loads(zlib.decompress(base64.b64decode(payload)).decode('utf-8')) if payload else {}
    except Exception:
        return {}


def _engine():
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


def _tk(name):
    if ls is not None:
        try:
            return ls.team_key(name)
        except Exception:
            pass
    return re.sub(r'[^a-z0-9]+', '', str(name or '').lower())


def _same(a, b):
    if a == b:
        return True
    if ls is not None:
        try:
            return ls._same(a, b)
        except Exception:
            return False
    return False


_ARCH = {}


def _load_archive(path):
    """-> {siku: [(hk, ak, {soko: probability 0-1})]}"""
    if path in _ARCH:
        return _ARCH[path]
    res = {}
    try:
        with gzip.open(path, 'rt', encoding='utf-8') as f:
            tmp = {}
            for r in csv.DictReader(f):
                try:
                    p = float(r['probability_%']) / 100.0
                except Exception:
                    continue
                d = str(r.get('match_date') or '')[:10]
                tmp.setdefault((d, r['HomeTeam'], r['AwayTeam']), {}).setdefault(r['market'], p)
        for (d, h, a), mk in tmp.items():
            res.setdefault(d, []).append((_tk(h), _tk(a), mk))
    except Exception:
        res = {}
    _ARCH[path] = res
    return res


def priors_for(home, away, day):
    """Probability za pre-match za mechi: v8 kwanza, v6 kwa masoko yaliyokosekana."""
    hk, ak = _tk(home), _tk(away)
    try:
        d0 = datetime.strptime(day, '%Y-%m-%d')
    except Exception:
        return {}
    pri = {}
    for ver in ('v8', 'v6'):
        for back in range(0, 4):
            fday = (d0 - timedelta(days=back)).strftime('%Y-%m-%d')
            arc = _load_archive(os.path.join(ARCHIVE_DIR, '%s_%s.csv.gz' % (fday, ver)))
            hit = None
            for (h, a, mk) in arc.get(day, []):
                if h == hk and a == ak:
                    hit = mk
                    break
            if hit is None:
                for (h, a, mk) in arc.get(day, []):
                    if _same(hk, h) and _same(ak, a):
                        hit = mk
                        break
            if hit is not None:
                for m, p in hit.items():
                    if ver == 'v6' or m in V8_MARKETS:
                        pri.setdefault(m, p)
                break
    return pri


_SC = re.compile(r'^\s*(\d+)\s*-\s*(\d+)\s*$')


def _count_cards(ev):
    y = 0
    for c in (ev.get('cards') or []):
        if isinstance(c, dict) and 'yellow' in str(c.get('card') or '').lower():
            y += 1
    return y


def final_outcome(ev):
    sc = _SC.match(str(ev.get('event_final_result') or ''))
    if not sc:
        return None
    ht = _SC.match(str(ev.get('event_halftime_result') or ''))
    sh, sa = lm.parse_stats(ev)
    corners = (sh['corners'] + sa['corners']) if ('corners' in sh and 'corners' in sa) else None
    have_ys = 'yellow' in sh and 'yellow' in sa
    ys = (int(sh['yellow']) + int(sa['yellow'])) if have_ys else 0
    nc = _count_cards(ev)
    yellows = max(nc, ys) if (have_ys or nc > 0) else None      # hakuna chanzo cha kadi = haijulikani (si 0)
    return {'gh': int(sc.group(1)), 'ga': int(sc.group(2)), 'ht': (int(ht.group(1)), int(ht.group(2))) if ht else None,
            'corners': corners, 'yellows': yellows}


def ft_from_hist(slim):
    """Rekodi ya hist_events (slim) -> tukio linalofanana na la API, ili final_outcome() ifanye kazi vilevile."""
    cards = []
    for c in (slim.get('cards') or []):
        if not isinstance(c, dict):
            continue
        side = c.get('side')
        cards.append({'card': c.get('card'), 'time': c.get('t'),
                      'home_fault': 'x' if side == 'h' else '', 'away_fault': 'x' if side == 'a' else ''})
    return {'event_final_result': slim.get('ft'), 'event_halftime_result': slim.get('ht'), 'cards': cards,
            'statistics': slim.get('stats') or [], 'event_date': slim.get('date')}


def build_examples(engine, since):
    """-> orodha ya mifano. Kila mfano: {'pri','st','seed','ctx','t'(siku zilizopita),'mid'}"""
    from sqlalchemy import text
    now = datetime.utcnow()
    with engine.connect() as cx:
        keys = [r[0] for r in cx.execute(text(
            'SELECT DISTINCT ev_key FROM live_snapshot WHERE bucket = 9999 AND created >= :s'), {'s': since}).fetchall()]
    # HATUA 5d: mechi za live_snapshot zisizo na picha ya FT lakini zipo kwenye hist_events (matokeo ya mwisho yanatoka huko)
    extra, have = [], set(keys)
    try:
        with engine.connect() as cx:
            extra = [r[0] for r in cx.execute(text(
                'SELECT DISTINCT s.ev_key FROM live_snapshot s JOIN hist_events h ON h.ev_key = s.ev_key '
                'WHERE s.bucket <> 9999 AND s.created >= :s'), {'s': since}).fetchall() if r[0] not in have]
    except Exception as e:
        log('FT kutoka hist_events imeshindwa (%s: %s) - natumia picha za FT pekee' % (type(e).__name__, e))
        extra = []
    extra_set = set(extra)
    keys = keys + extra
    log('mechi zenye FT: %d (picha ya FT %d, kutoka hist_events %d)' % (len(keys), len(keys) - len(extra), len(extra)))
    examples, used = [], 0
    for mi, key in enumerate(keys):
        if out_of_time(0.25):
            log('muda wa kusoma data umeisha; natumia mechi %d kati ya %d' % (mi, len(keys)))
            break
        with engine.connect() as cx:
            rows = cx.execute(text(
                'SELECT bucket, minute, score_h, score_a, payload, created, home, away FROM live_snapshot '
                'WHERE ev_key = :k ORDER BY minute, bucket'), {'k': key}).fetchall()
        ft = None
        snaps = []
        for b, mn, sh_, sa_, payload, created, home, away in rows:
            if b == 9999:
                ft = unpack(payload)
                continue
            if payload:
                snaps.append((int(mn or 0), b, sh_, sa_, payload, created))
        if not ft and key in extra_set and snaps:
            with engine.connect() as cx:
                hr = cx.execute(text('SELECT payload FROM hist_events WHERE ev_key = :k'), {'k': key}).fetchone()
            slim = unpack(hr[0]) if hr else {}
            ft = ft_from_hist(slim) if slim else None
        if not ft or not snaps:
            continue
        fin = final_outcome(ft)
        if not fin:
            continue
        home, away = rows[0][6], rows[0][7]
        day = str(ft.get('event_date') or '')[:10] or str(rows[0][5])[:10]
        pri = priors_for(home, away, day)
        if len(pri) < 3:
            continue
        snaps.sort(key=lambda s: (s[0], s[1]))
        evs, last_m = [], -99
        for (mn, b, sh_, sa_, payload, created) in snaps:           # punguza: picha moja kila STEP_MIN dakika
            if b != 7777 and mn - last_m < STEP_MIN:
                continue
            ev = unpack(payload)
            st = lm.state_from_event(ev)
            if not st:
                continue
            last_m = mn
            evs.append((mn, st, sh_, sa_, created))
        if len(evs) < 3:
            continue
        used += 1
        age = max(0.0, (now - evs[-1][4]).total_seconds() / 86400.0) if isinstance(evs[-1][4], datetime) else 0.0
        for i, (mn, st, sh_, sa_, created) in enumerate(evs):
            if st['minute'] > 93:
                continue
            # --- kitu kinachofuata: goli linalofuata + goli ndani ya dakika 10
            nxt, g10 = None, None
            if (st['gh'], st['ga']) == (fin['gh'], fin['ga']):
                nxt = 'none'
            else:
                for (m2, st2, _a, _b, _c) in evs[i + 1:]:
                    if (st2['gh'], st2['ga']) != (st['gh'], st['ga']):
                        dh, da = st2['gh'] - st['gh'], st2['ga'] - st['ga']
                        nxt = 'home' if (dh > 0 and da == 0) else ('away' if (da > 0 and dh == 0) else None)
                        break
            if not (st['minute'] < 45 <= st['minute'] + 10):
                tgt = [e for e in evs[i + 1:] if e[0] <= st['minute'] + 10]
                if tgt and tgt[-1][0] >= st['minute'] + 8:
                    g10 = (tgt[-1][1]['gh'], tgt[-1][1]['ga']) != (st['gh'], st['ga'])
                elif (st['gh'], st['ga']) == (fin['gh'], fin['ga']) and st['minute'] >= 80:
                    g10 = False
            # --- mbegu ya momentum: picha ya kwanza ndani ya dirisha (kama live)
            seed = None
            for (m2, st2, _a, _b, _c) in evs[:i]:
                if m2 >= st['minute'] - lm.PARAMS['mom_window']:
                    th, ta = lm._threat(st2['stats_h']), lm._threat(st2['stats_a'])
                    if th is not None and ta is not None:
                        seed = (m2, th, ta)
                    break
            st = dict(st)
            st['key'] = '%s#%d' % (key, i)
            examples.append({'pri': pri, 'st': st, 'seed': seed, 'ctx': {'final': fin, 'next': nxt, 'g10': g10},
                             'age': age, 'mid': key, 'ord': len(examples)})
    log('mechi zilizotumika: %d, mifano: %d' % (used, len(examples)))
    return examples, used


_MIN_RE = re.compile(r'^\s*(\d{1,3})')


def _minute_num(t):
    m = _MIN_RE.match(str(t or ''))
    return int(m.group(1)) if m else None


def build_examples_hist(engine, since, skip_mids, ord0=0):
    """HATUA 5c: mifano kutoka hist_events (mechi zilizoisha, dakika halisi za magoli na kadi).
    -> (mifano, idadi ya mechi, maelezo). Hakuna takwimu za dakika kwa dakika, kwa hiyo corners/yellows havifundishwi
    (ctx.final.corners/yellows = None) na shinikizo la mashambulizi halitumiki."""
    from sqlalchemy import inspect, text
    info = {'enabled': True, 'rows': 0, 'skipped_in_live': 0, 'skipped_no_prior': 0, 'used': 0, 'examples': 0}
    if not inspect(engine).has_table('hist_events'):
        log('hist_events: jedwali halipo - nairuka')
        info['reason'] = 'jedwali halipo'
        return [], 0, info
    now = datetime.utcnow()
    with engine.connect() as cx:
        rows = cx.execute(text(
            'SELECT ev_key, match_date, home, away FROM hist_events WHERE goals_ok = 1 AND match_date >= :d '
            'ORDER BY match_date DESC'), {'d': since[:10]}).fetchall()
    info['rows'] = len(rows)
    log('hist_events: mechi %d (kuanzia %s)' % (len(rows), since[:10]))
    examples, used = [], 0
    for (ev_key, match_date, home, away) in rows:
        if used >= HIST_MAX_MATCHES:
            break
        if out_of_time(0.45):
            log('muda umeisha kwa hist_events; natumia mechi %d kati ya %d' % (used, len(rows)))
            break
        if str(ev_key) in skip_mids:
            info['skipped_in_live'] += 1
            continue
        day = str(match_date or '')[:10]
        pri = priors_for(home, away, day)
        if len(pri) < 3:
            info['skipped_no_prior'] += 1
            continue
        with engine.connect() as cx:
            r = cx.execute(text('SELECT payload FROM hist_events WHERE ev_key = :k'), {'k': ev_key}).fetchone()
        ft = unpack(r[0]) if r else {}
        sc = _SC.match(str(ft.get('ft') or ''))
        if not sc:
            continue
        fgh, fga = int(sc.group(1)), int(sc.group(2))
        htm = _SC.match(str(ft.get('ht') or ''))
        ht = (int(htm.group(1)), int(htm.group(2))) if htm else None
        goals = []
        for g in (ft.get('goals') or []):
            mn = _minute_num(g.get('t'))
            gs = _SC.match(str(g.get('s') or ''))
            if mn is None or not gs:
                continue
            goals.append((min(mn, 95), int(gs.group(1)), int(gs.group(2))))
        goals.sort(key=lambda x: (x[0], x[1] + x[2]))
        if goals and (goals[-1][1], goals[-1][2]) != (fgh, fga):
            continue                                    # orodha ya magoli haiishii kwenye alama ya mwisho: data haiaminiki
        if not goals and (fgh + fga) > 0:
            continue
        cards = []
        for c in (ft.get('cards') or []):
            mn = _minute_num(c.get('t'))
            if mn is not None:
                cards.append((min(mn, 95), str(c.get('card') or ''), c.get('side') or ''))
        cards.sort(key=lambda x: x[0])
        fin = {'gh': fgh, 'ga': fga, 'ht': ht, 'corners': None, 'yellows': None}
        try:
            d0 = datetime.strptime(day, '%Y-%m-%d')
            age = max(0.0, (now - d0).total_seconds() / 86400.0 - 0.5)
        except Exception:
            age = 0.0
        evs = []
        for mn in range(HIST_STEP_MIN, 91, HIST_STEP_MIN):
            gh_c = ga_c = 0
            for (gm, h2, a2) in goals:
                if gm <= mn:
                    gh_c, ga_c = h2, a2
                else:
                    break
            ev = {'event_key': '%s#%d' % (ev_key, mn), 'event_status': str(mn), 'event_live': '1',
                  'event_final_result': '%d - %d' % (gh_c, ga_c),
                  'event_halftime_result': ('%d - %d' % ht) if (ht and mn >= 45) else '',
                  'cards': [{'home_fault': 'x' if sd == 'h' else '', 'away_fault': 'x' if sd == 'a' else '',
                             'card': k, 'time': str(cm)} for (cm, k, sd) in cards if cm <= mn],
                  'statistics': []}
            st = lm.state_from_event(ev)
            if not st or st['minute'] > 93:
                continue
            evs.append((mn, st, gh_c, ga_c))
        if len(evs) < 3:
            continue
        used += 1
        for i, (mn, st, gh_c, ga_c) in enumerate(evs):
            nxt, g10 = None, None
            if (gh_c, ga_c) == (fgh, fga):
                nxt = 'none'
            else:
                for (gm, h2, a2) in goals:
                    if gm > mn:
                        dh, da = h2 - gh_c, a2 - ga_c
                        nxt = 'home' if (dh > 0 and da == 0) else ('away' if (da > 0 and dh == 0) else None)
                        break
            if not (st['minute'] < 45 <= st['minute'] + 10) and mn + 10 <= 93:
                g10 = any(mn < gm <= mn + 10 for (gm, _h, _a) in goals)
            st = dict(st)
            st['key'] = 'H%s#%d' % (ev_key, mn)
            examples.append({'pri': pri, 'st': st, 'seed': None, 'ctx': {'final': fin, 'next': nxt, 'g10': g10},
                             'age': age, 'mid': str(ev_key), 'ord': ord0 + len(examples), 'wmul': HIST_WEIGHT})
    info['used'], info['examples'] = used, len(examples)
    log('hist_events: mechi zilizotumika %d (zilizorukwa: kwenye live %d, bila pre-match %d), mifano %d' % (
        used, info['skipped_in_live'], info['skipped_no_prior'], len(examples)))
    return examples, used, info


# ================================================================
# 2) LABELS: matokeo halisi ya kila soko
# ================================================================
_RE_G = re.compile(r'^goals_(over|under)_(\d+\.\d)$')
_RE_T = re.compile(r'^(home|away)_goals_(over|under)_(\d+\.\d)$')
_RE_C = re.compile(r'^(corners|yellows)_over_(\d+\.\d)$')


def label_for(m, c):
    f = c['final']
    gh, ga = f['gh'], f['ga']
    mm = m
    if m.startswith('1h_'):
        if f['ht'] is None:
            return None
        gh, ga = f['ht']
        mm = m[3:]
    elif m.startswith('2h_'):
        if f['ht'] is None:
            return None
        gh, ga = f['gh'] - f['ht'][0], f['ga'] - f['ht'][1]
        mm = m[3:]
        if gh < 0 or ga < 0:
            return None
    r = _RE_G.match(mm)
    if r:
        o = (gh + ga) > float(r.group(2))
        return int(o if r.group(1) == 'over' else not o)
    r = _RE_T.match(mm)
    if r:
        g = gh if r.group(1) == 'home' else ga
        o = g > float(r.group(3))
        return int(o if r.group(2) == 'over' else not o)
    if mm == 'btts_yes':
        return int(gh > 0 and ga > 0)
    if mm == 'btts_no':
        return int(not (gh > 0 and ga > 0))
    if mm == 'home_win':
        return int(gh > ga)
    if mm == 'draw':
        return int(gh == ga)
    if mm == 'away_win':
        return int(ga > gh)
    if mm == 'dc_1x':
        return int(gh >= ga)
    if mm == 'dc_x2':
        return int(ga >= gh)
    if mm == 'dc_12':
        return int(gh != ga)
    r = _RE_C.match(m)
    if r:
        v = f['corners'] if r.group(1) == 'corners' else f['yellows']
        return None if v is None else int(v > float(r.group(2)))
    nx = c['next']
    if m == 'next_goal_home':
        return None if nx is None else int(nx == 'home')
    if m == 'next_goal_away':
        return None if nx is None else int(nx == 'away')
    if m == 'no_more_goals':
        return None if nx is None else int(nx == 'none')
    if m == 'goal_next_10min':
        return None if c['g10'] is None else int(c['g10'])
    return None


def band_of(minute):
    return 'e' if minute < 30 else ('m' if minute < 60 else 'l')


# ================================================================
# 3) TATHMINI: probability za model dhidi ya matokeo halisi
# ================================================================
def predict(ex, params, calib=None):
    key = ex['st']['key']
    if ex['seed'] is not None:
        lm._HIST[key] = [ex['seed']]
    else:
        lm._HIST.pop(key, None)
    try:
        res = lm.live_probs(ex['pri'], ex['st'], params, calib)
    finally:
        lm._HIST.pop(key, None)
    return res['markets'] if res.get('ok') else {}


def ll(p, y):
    p = min(1 - 1e-4, max(1e-4, p))
    return -math.log(p if y else 1 - p)


def weight(ex):
    return ex.get('wmul', 1.0) * 0.5 ** (ex['age'] / max(1.0, HALF_LIFE))


def collect(examples, params, calib=None):
    """-> {(soko, kipindi): [(p, y, w)]}"""
    out = {}
    for ex in examples:
        pr = predict(ex, params, calib)
        w = weight(ex)
        b = band_of(ex['st']['minute'])
        for m, p in pr.items():
            if p >= 0.9995 or p <= 0.0005:      # imeshaamuliwa na hali ya mechi (si ubashiri)
                continue
            y = label_for(m, ex['ctx'])
            if y is None:
                continue
            out.setdefault((m, b), []).append((p, y, w))
    return out


def macro_loss(coll, min_n=60):
    """Wastani wa makosa ya MASOKO YOTE kwa usawa (kila soko lina uzito sawa)."""
    per = {}
    for (m, b), rows in coll.items():
        s = per.setdefault(m, [0.0, 0.0, 0])
        for p, y, w in rows:
            s[0] += w * ll(p, y)
            s[1] += w
            s[2] += 1
    vals = [s[0] / s[1] for s in per.values() if s[2] >= min_n and s[1] > 0]
    return (sum(vals) / len(vals)) if vals else None, {m: (s[0] / s[1] if s[1] else None, s[2]) for m, s in per.items()}


# ================================================================
# 4) KUJIFUNZA: vigezo (PARAMS)
# ================================================================
def tune_params(train, start):
    rnd = random.Random(7)
    sample = train if len(train) <= TUNE_N else rnd.sample(train, TUNE_N)
    memo = {}
    orig_fit = lm.fit_prior

    def fit_memo(priors, params=None):         # makadirio ya pre-match hayategemei vigezo tunavyojifunza
        k = id(priors)
        if k not in memo:
            memo[k] = orig_fit(priors, params)
        return memo[k]
    lm.fit_prior = fit_memo
    try:
        defaults = dict(lm.PARAMS)

        def objective(P):
            val, _ = macro_loss(collect(sample, P))
            if val is None:
                return 9e9
            reg = 0.0
            for name, lo, hi, step, kind in TUNABLE:
                reg += ((P[name] - defaults[name]) / (hi - lo)) ** 2
            return val + 0.002 * reg

        cur = dict(start)
        best = objective(cur)
        base = best
        log('tuning: mifano %d, makosa ya mwanzo %.5f' % (len(sample), best))
        for rnd_i in range(3):
            improved = False
            shrink = 1.0 if rnd_i == 0 else 0.5 ** rnd_i
            for name, lo, hi, step, kind in TUNABLE:
                if out_of_time(0.7):
                    break
                for sgn in (1, -1):
                    v = cur[name]
                    if kind == 'mul':
                        nv = v * (step ** sgn) if shrink == 1.0 else v * ((step ** shrink) ** sgn)
                    else:
                        nv = v + sgn * step * shrink
                    nv = max(lo, min(hi, nv))
                    if abs(nv - v) < 1e-9:
                        continue
                    trial = dict(cur)
                    trial[name] = nv
                    o = objective(trial)
                    if o < best - 1e-5:
                        cur, best, improved = trial, o, True
                        break
            if not improved or out_of_time(0.7):
                break
        log('tuning imekamilika: makosa %.5f -> %.5f' % (base, best))
        return {k: cur[k] for k, *_ in TUNABLE}
    finally:
        lm.fit_prior = orig_fit


# ================================================================
# 5) KUJIFUNZA: calibration kwa kila soko na kipindi (a*logit(p)+b)
# ================================================================
def _logit(p):
    p = min(1 - 1e-6, max(1e-6, p))
    return math.log(p / (1 - p))


def fit_ab(rows, lam=60.0):
    """Logistic regression ya uzito yenye ridge kuelekea (a=1, b=0). rows: [(p, y, w)] -> (a, b)"""
    xs = [(_logit(p), y, w) for p, y, w in rows]
    a, b = 1.0, 0.0
    sw = sum(w for _, _, w in xs) or 1.0
    scale = len(xs) / sw                       # w -> uzito wa wastani 1
    for _ in range(25):
        g0 = g1 = 0.0
        h00 = h01 = h11 = 0.0
        for x, y, w in xs:
            w = w * scale
            z = max(-30.0, min(30.0, a * x + b))
            q = 1.0 / (1.0 + math.exp(-z))
            r = q - y
            g0 += w * r * x
            g1 += w * r
            v = w * q * (1 - q)
            h00 += v * x * x
            h01 += v * x
            h11 += v
        g0 += lam * (a - 1.0)
        g1 += lam * b
        h00 += lam
        h11 += lam
        det = h00 * h11 - h01 * h01
        if abs(det) < 1e-12:
            break
        da = (g0 * h11 - g1 * h01) / det
        db = (h00 * g1 - h01 * g0) / det
        a -= max(-1.0, min(1.0, da))
        b -= max(-1.0, min(1.0, db))
        if abs(da) < 1e-6 and abs(db) < 1e-6:
            break
    return max(0.3, min(2.5, a)), max(-2.0, min(2.0, b))


def apply_ab(p, ab):
    z = ab[0] * _logit(p) + ab[1]
    return 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, z))))


def _mean_ll(rows, ab=None):
    s = sw = 0.0
    for p, y, w in rows:
        q = apply_ab(p, ab) if ab else p
        s += w * ll(q, y)
        sw += w
    return s / sw if sw else None


def learn_calib(coll_train, coll_val):
    """-> {'soko@kipindi': [a, b], 'soko': [a, b]}; ni zile tu zinazoshinda kwenye validation (kwa soko, kipindi)."""
    calib = {}
    pooled = {}
    for (m, b), rows in coll_train.items():
        pooled.setdefault(m, []).extend(rows)
    pooled_val = {}
    for (m, b), rows in coll_val.items():
        pooled_val.setdefault(m, []).extend(rows)

    def consider(key, tr, va):
        if len(tr) < MIN_CAL_N or len(va) < 60 or len({y for _, y, _ in tr}) < 2:
            return
        ab = fit_ab(tr)
        base, new = _mean_ll(va), _mean_ll(va, ab)
        if base is not None and new is not None and new < base - 0.0005:
            calib[key] = [round(ab[0], 4), round(ab[1], 4)]
    for m, tr in pooled.items():
        if not lm._is_derived(m):               # soko 'under'/'no'/DC linatokana na kuu: halisahihishwi lenyewe
            consider(m, tr, pooled_val.get(m, []))
    for (m, b), tr in coll_train.items():
        if not lm._is_derived(m):
            consider('%s@%s' % (m, b), tr, coll_val.get((m, b), []))
    return calib


def refit_calib(coll_all, keys):
    out = {}
    pooled = {}
    for (m, b), rows in coll_all.items():
        pooled.setdefault(m, []).extend(rows)
    for key in keys:
        if '@' in key:
            m, b = key.split('@')
            rows = coll_all.get((m, b), [])
        else:
            rows = pooled.get(key, [])
        if len(rows) >= MIN_CAL_N and len({y for _, y, _ in rows}) >= 2:
            ab = fit_ab(rows)
            out[key] = [round(ab[0], 4), round(ab[1], 4)]
    return out


# ================================================================
# 6) MAIN: jifunze -> pima -> chapisha kwa kinga
# ================================================================
def load_current():
    try:
        with open(PARAMS_PATH, encoding='utf-8') as f:
            d = json.load(f)
        pr = {k: float(v) for k, v in (d.get('params') or {}).items() if k in lm.PARAMS}
        cb = {str(k): [float(v[0]), float(v[1])] for k, v in (d.get('calib') or {}).items()
              if isinstance(v, (list, tuple)) and len(v) == 2}
        return pr, cb
    except Exception:
        return {}, {}


def write_json(path, obj):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False, indent=1, sort_keys=True)
    os.replace(tmp, path)


def append_log(row):
    d = os.path.dirname(LOG_PATH)
    if d:
        os.makedirs(d, exist_ok=True)
    new = not os.path.exists(LOG_PATH)
    with open(LOG_PATH, 'a', encoding='utf-8', newline='') as f:
        w = csv.writer(f)
        if new:
            w.writerow(['utc', 'matches', 'examples', 'val_default', 'val_current', 'val_candidate', 'published', 'reason'])
        w.writerow(row)


def main(engine=None):
    since = (datetime.utcnow() - timedelta(days=LEARN_DAYS)).strftime('%Y-%m-%d %H:%M:%S')
    engine = engine or _engine()
    examples, n_matches = build_examples(engine, since)
    n_live, hist_info = n_matches, {'enabled': USE_HIST}
    if USE_HIST:
        try:
            hx, hn, hinfo = build_examples_hist(engine, since, {e['mid'] for e in examples}, len(examples))
            examples = examples + hx
            n_matches += hn
            hist_info.update(hinfo)
        except Exception as e:
            log('hist_events imeshindwa (%s: %s) - natumia live_snapshot pekee' % (type(e).__name__, e))
            hist_info['error'] = '%s: %s' % (type(e).__name__, e)
    report = {'generated': datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S'), 'matches': n_matches, 'matches_live': n_live,
              'hist': hist_info, 'examples': len(examples), 'published': False}
    if n_matches < MIN_MATCHES:
        report['reason'] = 'data haitoshi bado: mechi %d, zinahitajika %d - hakuna kilichobadilika' % (n_matches, MIN_MATCHES)
        log(report['reason'])
        write_json(REPORT_PATH, report)
        append_log([report['generated'], n_matches, len(examples), '', '', '', 0, report['reason']])
        return report

    # mgawanyo wa muda: mechi za zamani = kujifunza, za karibuni = kuthibitisha (hazitumiki kujifunza)
    mids = []
    for ex in sorted(examples, key=lambda e: -e['age']):
        if ex['mid'] not in mids:
            mids.append(ex['mid'])
    cut = int(len(mids) * (1 - VAL_FRAC))
    train_ids = set(mids[:cut])
    train = [e for e in examples if e['mid'] in train_ids]
    val = [e for e in examples if e['mid'] not in train_ids]
    log('train: mifano %d (mechi %d) | validation: mifano %d (mechi %d)' % (len(train), len(train_ids), len(val), len(mids) - cut))

    cur_params, cur_calib = load_current()
    default_params = dict(lm.PARAMS)
    start = dict(default_params)
    start.update(cur_params)

    memo = {}
    orig_fit = lm.fit_prior

    def fit_memo(priors, params=None):
        k = id(priors)
        if k not in memo:
            memo[k] = orig_fit(priors, params)
        return memo[k]
    lm.fit_prior = fit_memo
    try:
        cand_params = tune_params(train, start)
        cp = dict(start)
        cp.update(cand_params)
        coll_tr = collect(train, cp)
        coll_va_raw = collect(val, cp)
        cand_calib = learn_calib(coll_tr, coll_va_raw)
        log('calibration entries zilizopita validation: %d' % len(cand_calib))

        v_default, _ = macro_loss(collect(val, default_params))
        v_cur, per_cur = macro_loss(collect(val, start, cur_calib or None))
        v_cand, per_cand = macro_loss(collect(val, cp, cand_calib or None))
        report['val'] = {'default': v_default, 'current': v_cur, 'candidate': v_cand}
        log('validation macro log-loss: default=%s current=%s candidate=%s' % (v_default, v_cur, v_cand))

        publish = v_cand is not None and v_cur is not None and v_cand < v_cur - MIN_GAIN
        if publish:
            all_ex = train + val
            coll_all = collect(all_ex, cp)
            final_calib = refit_calib(coll_all, list(cand_calib.keys()))
            final_params = {k: round(float(v), 5) for k, v in cp.items() if k in lm.PARAMS}
            _, per_final = macro_loss(collect(val, cp, final_calib or None))
            payload = {'version': 2, 'generated': report['generated'], 'matches': n_matches, 'params': final_params,
                       'calib': final_calib}
            report['published'] = True
            report['reason'] = 'vigezo vipya vimeshinda vya sasa kwenye mechi za karibuni (%.5f -> %.5f)' % (v_cur, v_cand)
            report['n_calib'] = len(final_calib)
            if not DRY_RUN:
                write_json(PARAMS_PATH, payload)
        else:
            report['reason'] = 'vya sasa vinabaki (kipya hakijashinda kwa kiwango cha kutosha: %s dhidi ya %s)' % (v_cand, v_cur)
            per_final = per_cur
        _, per_def = macro_loss(collect(val, default_params))
        report['per_market'] = {m: {'n': per_final[m][1], 'loss_now': per_final[m][0], 'loss_default': per_def.get(m, (None, 0))[0]}
                                for m in sorted(per_final)}
    finally:
        lm.fit_prior = orig_fit
    log(report['reason'])
    if not DRY_RUN:
        write_json(REPORT_PATH, report)
    append_log([report['generated'], n_matches, len(examples), report['val']['default'], report['val']['current'],
                report['val']['candidate'], int(report['published']), report['reason']])
    return report


if __name__ == '__main__':
    main()