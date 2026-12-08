"""
live_predictions.py: plugin (v1, Dec 2 2026) - HATUA L4: ukurasa wa LIVE PREDICTION + kitufe kipya kwenye menyu.

Kitufe "🔴 Live Prediction" (menyu ya kushoto, chini ya Value Bets) kinafungua /live: kila mechi ya picks zetu inayochezwa sasa inaonyesha
dakika, matokeo na probability za LIVE (zinasasishwa kila sekunde 30):
  - Chaguo za juu sasa (masoko yenye probability kubwa ambayo bado hayajaamuliwa)
  - Goli: over/under 0.5 hadi 4.5, zote zifunge NDIYO/HAPANA (BTTS), goli la kila timu
  - Matokeo: home/sare/away na Double Chance zote (1X, 12, X2)
  - Goli linalofuata na goli ndani ya dakika 10 zijazo
  - Kipindi cha 1 na kipindi cha 2 (goli, BTTS, matokeo)
  - Corners na kadi za njano (jumla ya mechi)
Msingi ni pre-match: probability za model v8 (data/predictions_v8.csv, na archive kwa mechi zilizoanza jana) kisha v6 kwa masoko yaliyokosekana.
Hesabu zote ziko kwenye live_model.py (L3). Vigezo na usahihishaji vilivyojifunzwa (L5) vinasomwa kutoka data/live_params.json ikiwa lipo.
Hakuna simu ya ziada kwa API: plugin inatumia jibu la live_scores.fetch_live (cache ya sekunde 60).
Mechi inayoanza jana usiku na inaendelea baada ya saa sita inaonekana pia (inatafutwa kwenye archive ya v8 ya jana).
Render env: LIVE_PRED_OFF=1 inazima plugin hii. Kosa lolote halivunji app (kitufe kinaondoka tu).
Inategemea: live_scores (PLUGINS kabla yake), live_model.py (faili la L3). Mpangilio: ..., 'live_scores', 'live_collector', 'live_predictions'.
"""
import json
import os
import re
import threading
import time
from datetime import datetime, timedelta

from flask import jsonify, render_template_string

import live_model as lm

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PARAMS_PATH = os.path.join(BASE_DIR, 'data', 'live_params.json')
POLL_SECONDS = 30

V8_MARKETS = (
    'goals_over_05', 'goals_over_15', 'goals_over_25', 'goals_over_35', 'goals_over_45',
    'home_goals_over_05', 'home_goals_over_15', 'home_goals_over_25',
    'away_goals_over_05', 'away_goals_over_15', 'away_goals_over_25',
    'btts', 'home_win', 'away_win', 'dc_1x', 'dc_x2', 'dc_12',
    'corners_over_75', 'corners_over_85', 'corners_over_95', 'corners_over_105', 'corners_over_115',
    'yellows_over_25', 'yellows_over_35', 'yellows_over_45', 'yellows_over_55',
)

_NS = {}
_LS = None
_LOCK = threading.Lock()
_RAW = {'t': 0.0, 'res': []}
_CAND = {'t': 0.0, 'list': [], 'v6': {}}
_PRI = {}
_OUT = {'t': 0.0, 'data': None}
_PAR = {'mtime': None, 'params': None, 'calib': None}
_CFLAG = {}                      # (hk, ak, siku) -> 'avg' ikiwa corners/kadi zimejazwa kwa wastani wa mechi za leo
_AVG = {'t': 0.0, 'v': None}     # wastani wa corners/kadi kutoka mechi za leo zenye pre-match ya v8
CNT_FALLBACK = {'corners': 10.0, 'yellows': 3.8}   # mwisho kabisa, kama hakuna mechi yoyote ya v8 leo


def _now_eat():
    try:
        return _NS['now_eat']()
    except Exception:
        return datetime.utcnow() + timedelta(hours=3)


# ----------------------------------------------------------------
# Vigezo vilivyojifunzwa (L5) - hiari
# ----------------------------------------------------------------
def _load_params():
    try:
        mt = os.path.getmtime(PARAMS_PATH)
    except OSError:
        _PAR.update(mtime=None, params=None, calib=None)
        return None, None
    if _PAR['mtime'] == mt:
        return _PAR['params'], _PAR['calib']
    params, calib = None, None
    try:
        with open(PARAMS_PATH, encoding='utf-8') as f:
            d = json.load(f)
        pr = {k: float(v) for k, v in (d.get('params') or {}).items() if k in lm.PARAMS}
        cb = {}
        for k, v in (d.get('calib') or {}).items():
            if isinstance(v, (list, tuple)) and len(v) == 2:
                cb[str(k)] = [float(v[0]), float(v[1])]
        params, calib = (pr or None), (cb or None)
    except Exception as e:
        print(f'[live_predictions] live_params.json imeshindwa: {type(e).__name__}: {e}')
    _PAR.update(mtime=mt, params=params, calib=calib)
    return params, calib


# ----------------------------------------------------------------
# Mechi zetu (candidates) + pre-match priors
# ----------------------------------------------------------------
def _youth(k):
    return bool(re.search(r'(u1[89]|u2[0-3])$|women$|reserves$|youth$|(?<=[a-z])ii$', k or ''))


def _candidates():
    now = time.time()
    if now - _CAND['t'] < 300 and _CAND['t'] > 0:
        return _CAND['list']
    eat = _now_eat()
    today, yday = eat.date(), eat.date() - timedelta(days=1)
    days = {today.strftime('%Y-%m-%d'), yday.strftime('%Y-%m-%d')}
    seen, v6 = {}, {}

    def add(h, a, d):
        hk, ak = _LS.team_key(h), _LS.team_key(a)
        if not hk or not ak:
            return None
        k = (hk, ak, d)
        if k not in seen:
            seen[k] = {'home': str(h), 'away': str(a), 'day': d, 'hk': hk, 'ak': ak}
        return k

    try:
        df = _NS['get_data']()['predictions']
        dd = df['match_date'].dt.strftime('%Y-%m-%d')
        sub = df[dd.isin(days)]
        for h, a, d, m, p in zip(sub['HomeTeam'], sub['AwayTeam'], dd[sub.index], sub['market'], sub['probability_%']):
            k = add(h, a, d)
            if k:
                v6.setdefault(k, {}).setdefault(str(m), float(p))
    except Exception as e:
        print(f'[live_predictions] predictions imeshindwa: {type(e).__name__}: {e}')
    try:
        import dual_prob as dp
        maps = [dp._load()]
        for back in range(0, 5):
            fday = (today - timedelta(days=back)).strftime('%Y-%m-%d')
            maps.append(dp._load_archive(os.path.join(dp.ARCHIVE_DIR, '%s_v8.csv.gz' % fday)))
        done = set()
        for mp in maps:
            for (h, a, d, _m) in mp:
                if d in days and (h, a, d) not in done:
                    done.add((h, a, d))
                    add(h, a, d)
    except Exception as e:
        print(f'[live_predictions] v8 imeshindwa: {type(e).__name__}: {e}')
    _CAND.update(t=now, list=list(seen.values()), v6=v6)
    _PRI.clear()
    return _CAND['list']


def _find(hk, ak):
    for c in _candidates():
        if _youth(hk) != _youth(c['hk']) or _youth(ak) != _youth(c['ak']):
            continue
        if (c['hk'] == hk and c['ak'] == ak) or (_LS._same(hk, c['hk']) and _LS._same(ak, c['ak'])):
            return c
    return None


def _avg_counts(skip_key):
    """Wastani wa corners na kadi za njano (jumla ya mechi) kutoka mechi za leo zenye pre-match ya v8 (Poisson fit).
    Hutumika TU kwa mechi zisizo na pre-match ya corners/kadi (mfano mechi za v6). Hurudi kwa kiwango cha mwisho ikiwa hakuna data."""
    now = time.time()
    if _AVG['v'] is not None and now - _AVG['t'] < 600:
        return _AVG['v']
    vals = {'corners': [], 'yellows': []}
    try:
        import dual_prob as dp
        for c in _candidates()[:60]:
            if (c['hk'], c['ak'], c['day']) == skip_key:
                continue
            for pre, lines, lo, hi, nm in (('corners', lm.CORNER_LINES, 3.0, 20.0, 'corners'), ('yellows', lm.YELLOW_LINES, 0.8, 9.0, 'yellows')):
                pr = {}
                for key, _k in lines:
                    p = dp.v8_prob_on(c['home'], c['away'], c['day'], pre + '_over_' + key.split('_over_')[1], prefer_live=True)
                    if p is not None:
                        pr[pre + key] = p
                lam = lm._fit_count_line(pr, pre, lines, lo, hi)
                if lam is not None:
                    vals[nm].append(lam)
            if len(vals['corners']) >= 25 and len(vals['yellows']) >= 25:
                break
    except Exception as e:
        print(f'[live_predictions] wastani wa corners/kadi umeshindwa: {type(e).__name__}: {e}')
    out = {}
    for nm in ('corners', 'yellows'):
        v = vals[nm]
        out[nm] = (sum(v) / len(v)) if len(v) >= 3 else CNT_FALLBACK[nm]
    _AVG.update(t=now, v=out)
    return out


def _poisson_priors(prefix, lines, mean):
    """Probability za 'over' kwa kila mstari kutoka Poisson ya wastani 'mean' (muundo ule ule ambao live_model hufit)."""
    pm = lm._pmf(mean, 45)
    return {prefix + key: max(0.001, min(0.999, 1.0 - sum(pm[:k + 1]))) for key, k in lines}


def _priors(c):
    key = (c['hk'], c['ak'], c['day'])
    hit = _PRI.get(key)
    if hit and time.time() - hit[0] < 600:
        return hit[1], hit[2]
    pri, n8 = {}, 0
    try:
        import dual_prob as dp
        for m in V8_MARKETS:
            p = dp.v8_prob_on(c['home'], c['away'], c['day'], m, prefer_live=True)
            if p is not None:
                pri[m] = p
        n8 = len(pri)
    except Exception:
        pass
    for m, p in (_CAND['v6'].get(key) or {}).items():
        pri.setdefault(m, p)
    src = 'v8' if n8 >= 8 else ('v8+v6' if n8 else ('v6' if pri else 'hakuna'))
    # Mechi bila pre-match ya corners/kadi (mfano v6): jaza kwa wastani wa mechi za leo ili corners/njano zionekane daima
    flag = None
    if pri:
        has_c = sum(1 for m, _k in lm.CORNER_LINES if 'corners' + m in pri) >= 2
        has_y = sum(1 for m, _k in lm.YELLOW_LINES if 'yellows' + m in pri) >= 2
        if not (has_c and has_y):
            avg = _avg_counts(key)
            if not has_c:
                pri.update(_poisson_priors('corners', lm.CORNER_LINES, avg['corners']))
            if not has_y:
                pri.update(_poisson_priors('yellows', lm.YELLOW_LINES, avg['yellows']))
            flag = 'avg'
    _CFLAG[key] = flag
    _PRI[key] = (time.time(), pri, src)
    return pri, src


# ----------------------------------------------------------------
# Uwasilishaji: masoko -> makundi kwa Kiswahili
# ----------------------------------------------------------------
def _cell(label, p):
    return {'l': label, 'p': round(p * 100.0, 1), 'd': bool(p >= 0.999 or p <= 0.001)}


def _ou_rows(mk, pre, lines, title):
    rows = []
    for k in lines:
        o, u = mk.get('%sgoals_over_%s' % (pre, k)), mk.get('%sgoals_under_%s' % (pre, k))
        if o is None or u is None or o >= 0.999 or o <= 0.001:
            continue
        rows.append({'t': title % k, 'c': [_cell('Over', o), _cell('Under', u)]})
    return rows


def _team_rows(mk, pre, lines, H, A, tag):
    rows = []
    for who, name in (('home', H), ('away', A)):
        for k in lines:
            o, u = mk.get('%s%s_goals_over_%s' % (pre, who, k)), mk.get('%s%s_goals_under_%s' % (pre, who, k))
            if o is None or u is None or o >= 0.999 or o <= 0.001:
                continue
            rows.append({'t': '%s: %s %s' % (tag, name, k), 'c': [_cell('Over', o), _cell('Under', u)]})
    return rows


def _result_rows(mk, pre, H, A):
    rows = []
    if (pre + 'home_win') in mk:
        rows.append({'t': '1X2', 'c': [_cell(H, mk[pre + 'home_win']), _cell('Sare', mk[pre + 'draw']), _cell(A, mk[pre + 'away_win'])]})
        rows.append({'t': 'Double Chance', 'c': [_cell('1X ' + H + '/Sare', mk[pre + 'dc_1x']), _cell('12 ' + H + '/' + A, mk[pre + 'dc_12']),
                                                  _cell('X2 Sare/' + A, mk[pre + 'dc_x2'])]})
    return rows


def _btts_row(mk, pre, title):
    if (pre + 'btts_yes') not in mk:
        return []
    return [{'t': title, 'c': [_cell('NDIYO', mk[pre + 'btts_yes']), _cell('HAPANA', mk[pre + 'btts_no'])]}]


def _count_rows(mk, pre, title):
    rows = []
    lines = sorted(float(k.split('_over_')[1]) for k in mk if k.startswith(pre + '_over_'))
    for x in lines:
        o = mk['%s_over_%s' % (pre, x)]
        if o >= 0.999 or o <= 0.001:
            continue
        rows.append({'t': '%s %s' % (title, x), 'c': [_cell('Over', o), _cell('Under', 1.0 - o)]})
    return rows


def present(mk, H, A, est=None):
    """-> (groups, top). groups = [{'t','open','rows':[{'t','c':[{'l','p','d'}]}]}]; top = chaguo za juu."""
    g = []
    est = est or {}

    def add(title, rows, opened=False, is_est=False):
        if rows:
            g.append({'t': title, 'open': opened, 'est': bool(is_est), 'rows': rows})
    goals = _ou_rows(mk, '', (0.5, 1.5, 2.5, 3.5, 4.5), 'Goli %s')
    goals += _btts_row(mk, '', 'Zote zifunge (BTTS)')
    add('⚽ Goli', goals, True)
    add('🏆 Matokeo', _result_rows(mk, '', H, A), True)
    nxt = []
    if 'next_goal_home' in mk:
        nxt.append({'t': 'Goli linalofuata', 'c': [_cell(H, mk['next_goal_home']), _cell(A, mk['next_goal_away']), _cell('Hakuna tena', mk['no_more_goals'])]})
        nxt.append({'t': 'Goli ndani ya dakika 10 zijazo', 'c': [_cell('NDIYO', mk['goal_next_10min']), _cell('HAPANA', 1.0 - mk['goal_next_10min'])]})
    add('➡️ Goli linalofuata', nxt, True)
    add('🧤 Goli la kila timu', _team_rows(mk, '', (0.5, 1.5, 2.5), H, A, 'Goli'))
    h1 = _ou_rows(mk, '1h_', (0.5, 1.5), 'Kipindi 1: goli %s') + _btts_row(mk, '1h_', 'Kipindi 1: zote zifunge') + _result_rows(mk, '1h_', H, A)[:1]
    add('1️⃣ Kipindi cha 1', h1)
    h2 = (_ou_rows(mk, '2h_', (0.5, 1.5, 2.5), 'Kipindi 2: goli %s') + _btts_row(mk, '2h_', 'Kipindi 2: zote zifunge')
          + _result_rows(mk, '2h_', H, A)[:1] + _team_rows(mk, '2h_', (0.5,), H, A, 'Kipindi 2'))
    add('2️⃣ Kipindi cha 2', h2)
    add('🚩 Corners (jumla)', _count_rows(mk, 'corners', 'Corners'), False, est.get('corners'))
    add('🟨 Kadi za njano (jumla)', _count_rows(mk, 'yellows', 'Kadi za njano'), False, est.get('yellows'))
    # chaguo za juu: kiini kimoja chenye probability kubwa kwa kila safu, bado hakijaamuliwa
    cand = []
    for grp in g:
        for r in grp['rows']:
            best = max((c for c in r['c'] if not c['d']), key=lambda c: c['p'], default=None)
            if best and 70.0 <= best['p'] < 99.5:
                cand.append({'t': '%s · %s' % (r['t'], best['l']), 'p': best['p']})
    cand.sort(key=lambda x: -x['p'])
    return g, cand[:6]


def _counts(st, inf):
    """Hesabu ya sasa ya kila soko + makadirio ya mwisho wa mechi (FT).
    est=True: hesabu si ya uhakika (API haijatuma takwimu), kwa hiyo namba ni makadirio."""
    rows = []
    gh, ga = st['gh'], st['ga']
    fg = gh + ga + inf.get('exp_rem_home', 0.0) + inf.get('exp_rem_away', 0.0)
    rows.append({'k': 'Goli', 'now': '%d (%d-%d)' % (gh + ga, gh, ga), 'ft': round(fg, 1), 'est': False})
    sh, sa = st.get('stats_h') or {}, st.get('stats_a') or {}
    if 'corners_final_mean' in inf:
        kn = bool(inf.get('corners_known'))
        ch, ca = int(sh.get('corners', 0)), int(sa.get('corners', 0))
        rows.append({'k': 'Corners', 'now': ('%d (%d-%d)' % (ch + ca, ch, ca)) if kn else 'haijulikani',
                     'ft': round(inf['corners_final_mean'], 1), 'est': not kn})
    if 'yellows_final_mean' in inf:
        kn = bool(inf.get('yellows_known'))
        yh, ya = int(st.get('yel_h', 0)), int(st.get('yel_a', 0))
        if kn:
            now = '%d (%d-%d)' % (yh + ya, yh, ya)
        elif yh + ya > 0:
            now = 'angalau %d' % (yh + ya)
        else:
            now = 'haijulikani'
        rows.append({'k': 'Njano', 'now': now, 'ft': round(inf['yellows_final_mean'], 1), 'est': not kn})
    rh, ra = int(st.get('reds_h', 0)), int(st.get('reds_a', 0))
    rows.append({'k': 'Nyekundu', 'now': '%d (%d-%d)' % (rh + ra, rh, ra), 'ft': None, 'est': False})
    return rows


def _minute_label(st):
    if st.get('at_ht'):
        return 'HT'
    return "%d%s'" % (st['minute'], '+' if st.get('stop') else '')


def build():
    """Mechi zote za picks zetu zinazochezwa sasa na probability zao za live."""
    live_list, ok = _LS.fetch_live(_NS)
    params, calib = _load_params()
    out = []
    for ev in list(_RAW['res']):
        try:
            st = lm.state_from_event(ev)
            if not st:
                continue
            H, A = str(ev.get('event_home_team') or ''), str(ev.get('event_away_team') or '')
            c = _find(_LS.team_key(H), _LS.team_key(A))
            if not c:
                continue
            pri, src = _priors(c)
            pr = lm.live_probs(pri, st, params, calib)
            if not pr.get('ok'):
                continue
            inf = pr['info']
            est = {'corners': not inf.get('corners_known', False), 'yellows': not inf.get('yellows_known', False)}
            groups, top = present(pr['markets'], H, A, est)
            out.append({'id': str(ev.get('event_key') or (c['hk'] + '|' + c['ak'])), 'home': H, 'away': A, 'league': str(ev.get('league_name') or ''),
                        'minute': _minute_label(st), 'score': '%d-%d' % (st['gh'], st['ga']), 'src': src, 'quality': inf['prior']['quality'],
                        'cprior': _CFLAG.get((c['hk'], c['ak'], c['day'])),
                        'groups': groups, 'top': top, 'counts': _counts(st, inf),
                        'note': 'Kasi ya pre-match: %s %.2f, %s %.2f · marekebisho ya sasa: %s x%.2f, %s x%.2f%s' % (
                            H, inf['lh_prior'], A, inf['la_prior'], H, inf['mult_home'], A, inf['mult_away'],
                            ' · shinikizo la mashambulizi limetumika' if inf.get('threat_used') else '')})
        except Exception as e:
            print(f'[live_predictions] mechi imeshindwa: {type(e).__name__}: {e}')
    out.sort(key=lambda m: (m['league'], m['home']))
    age = time.time() - _RAW['t'] if _RAW['t'] else None
    return {'ok': bool(ok), 'updated': int(time.time()), 'age': (None if age is None else int(age)), 'matches': out, 'poll': POLL_SECONDS}


def get_output():
    now = time.time()
    if _OUT['data'] is not None and now - _OUT['t'] < 20:
        return _OUT['data']
    with _LOCK:
        now = time.time()
        if _OUT['data'] is not None and now - _OUT['t'] < 20:
            return _OUT['data']
        try:
            data = build()
        except Exception as e:
            print(f'[live_predictions] build imeshindwa: {type(e).__name__}: {e}')
            data = {'ok': False, 'updated': int(now), 'age': None, 'matches': [], 'poll': POLL_SECONDS}
        _OUT.update(t=time.time(), data=data)
        return data


PAGE = """{% extends 'base.html' %}
{% block content %}
<style>
  .lp-head{display:flex;align-items:center;justify-content:space-between;margin-bottom:6px}
  .lp-sub{font-size:12px;color:var(--text-dim);margin-bottom:14px;line-height:1.5}
  .lp-card{background:rgba(255,255,255,.05);border:1px solid rgba(255,255,255,.12);border-radius:14px;padding:12px;margin-bottom:14px}
  .lp-teams{font-weight:800;font-size:16px}
  .lp-meta{font-size:12px;color:var(--text-dim);margin:2px 0 8px}
  .lp-live{display:inline-block;padding:2px 9px;border-radius:10px;background:#c0392b;color:#fff;font-size:12px;font-weight:700;margin-right:6px}
  .lp-top{display:flex;flex-wrap:wrap;gap:6px;margin:6px 0 4px}
  .lp-chip{padding:5px 10px;border-radius:999px;background:rgba(16,185,129,.18);border:1px solid rgba(16,185,129,.5);font-size:12px;font-weight:700}
  .lp-card details{margin-top:8px;border-top:1px solid rgba(255,255,255,.08);padding-top:6px}
  .lp-card summary{cursor:pointer;font-weight:700;font-size:14px;padding:4px 0}
  .lp-row{margin:6px 0}
  .lp-rt{font-size:12px;color:var(--text-dim);margin-bottom:3px}
  .lp-cells{display:flex;gap:6px}
  .lp-cell{flex:1;position:relative;overflow:hidden;border-radius:8px;border:1px solid rgba(255,255,255,.14);padding:6px 8px;font-size:12px;font-weight:700;min-width:0}
  .lp-cell .lp-bar{position:absolute;left:0;top:0;bottom:0;background:rgba(99,102,241,.35);z-index:0}
  .lp-cell.hi .lp-bar{background:rgba(16,185,129,.45)}
  .lp-cell.lo .lp-bar{background:rgba(255,255,255,.12)}
  .lp-cell span{position:relative;z-index:1;display:block;word-break:break-word}
  .lp-cell.done{opacity:.55}
  .lp-cnt{display:flex;flex-wrap:wrap;gap:6px;margin:4px 0 6px}
  .lp-cc{padding:4px 9px;border-radius:8px;background:rgba(255,255,255,.07);border:1px solid rgba(255,255,255,.16);font-size:12px;font-weight:700}
  .lp-cc.est{border-color:rgba(245,158,11,.6);color:#f59e0b}
  .lp-est{font-size:11px;color:#f59e0b;font-weight:700;margin-left:6px}
  .lp-note{font-size:11px;color:var(--text-dim);margin-top:8px;line-height:1.4}
  .lp-warn{font-size:12px;color:#f59e0b;margin-top:4px}
  .lp-empty{padding:24px 8px;text-align:center;color:var(--text-dim)}
</style>
<div class="lp-head"><h2 style="margin:0;">🔴 Live Prediction</h2></div>
<div class="lp-sub">Probability za mechi zinazoendelea sasa, zinasasishwa kila sekunde 30. Kila asilimia ni uwezekano wa <b>mwisho wa mechi (full time)</b>, kwa kuzingatia hali ya sasa na muda uliobaki. Msingi ni pre-match ya model; zinabadilika kulingana na dakika, matokeo, kadi na mashambulizi.
  Alama ya <b>makadirio</b> (rangi ya machungwa) inamaanisha hesabu ya sasa haijulikani kwa uhakika (API haijatuma takwimu), kwa hiyo namba ni makadirio.
  Ni makadirio ya takwimu, si hakikisho. <span id="lp-upd"></span></div>
<div id="lp-root"><div class="lp-empty">Inapakia...</div></div>
<script>
(function(){
var root=document.getElementById('lp-root'),upd=document.getElementById('lp-upd');
var open={};
function el(t,c,x){var e=document.createElement(t);if(c)e.className=c;if(x!==undefined)e.textContent=x;return e;}
function cls(c){return 'lp-cell '+(c.p>=70?'hi':(c.p<40?'lo':''))+(c.d?' done':'');}
function render(d){
  var keep={};Array.prototype.forEach.call(root.querySelectorAll('details'),function(x){if(x.getAttribute('data-k'))open[x.getAttribute('data-k')]=x.open;});
  root.innerHTML='';
  if(upd){var t=new Date(d.updated*1000);upd.textContent='Imesasishwa '+('0'+t.getHours()).slice(-2)+':'+('0'+t.getMinutes()).slice(-2)+':'+('0'+t.getSeconds()).slice(-2);}
  if(!d.matches.length){root.appendChild(el('div','lp-empty',d.ok?'Hakuna mechi ya picks zetu inayochezwa sasa hivi. Ukurasa huu utajaza wenyewe mechi ikianza.':'Data ya live haipatikani kwa sasa. Jaribu tena baada ya dakika moja.'));return;}
  d.matches.forEach(function(m){
    var card=el('div','lp-card');
    card.appendChild(el('div','lp-teams',m.home+' vs '+m.away));
    var meta=el('div','lp-meta');var b=el('span','lp-live','LIVE '+m.minute+' · '+m.score);meta.appendChild(b);meta.appendChild(document.createTextNode(m.league));
    card.appendChild(meta);
    if(m.counts&&m.counts.length){var cn=el('div','lp-cnt');m.counts.forEach(function(c){var t=c.k+' '+c.now+(c.ft!==null&&c.ft!==undefined?' → FT ~'+c.ft:'')+(c.est?' (makadirio)':'');cn.appendChild(el('div','lp-cc'+(c.est?' est':''),t));});card.appendChild(cn);}
    if(m.quality==='low')card.appendChild(el('div','lp-warn','Pre-match ya mechi hii haipo ya kutosha: makadirio ni ya kawaida ya ligi, yachukue kwa tahadhari.'));
    if(m.cprior==='avg')card.appendChild(el('div','lp-warn','Corners na kadi: pre-match ya mechi hii haipo, kwa hiyo makadirio ya mwanzo ni wastani wa mechi nyingine za leo. Yachukue kwa tahadhari.'));
    if(m.top&&m.top.length){var tp=el('div','lp-top');m.top.forEach(function(x){tp.appendChild(el('div','lp-chip',x.t+' '+x.p+'%'));});
      var dt=el('details');dt.open=true;var sm=el('summary',null,'🎯 Chaguo za juu sasa');dt.appendChild(sm);dt.appendChild(tp);card.appendChild(dt);}
    m.groups.forEach(function(g){
      var k=m.id+'|'+g.t;var dt=el('details');dt.setAttribute('data-k',k);dt.open=(k in open)?open[k]:g.open;
      var sm2=el('summary',null,g.t);if(g.est){sm2.appendChild(el('span','lp-est','makadirio'));}dt.appendChild(sm2);
      g.rows.forEach(function(r){var row=el('div','lp-row');row.appendChild(el('div','lp-rt',r.t));var cs=el('div','lp-cells');
        r.c.forEach(function(c){var ce=el('div',cls(c));var bar=el('div','lp-bar');bar.style.width=Math.max(0,Math.min(100,c.p))+'%';ce.appendChild(bar);ce.appendChild(el('span',null,c.l+' '+c.p+'%'));cs.appendChild(ce);});
        row.appendChild(cs);dt.appendChild(row);});
      card.appendChild(dt);});
    card.appendChild(el('div','lp-note',m.note+' · msingi: '+m.src));
    root.appendChild(card);
  });
}
function load(){
  if(document.hidden){setTimeout(load,15000);return;}
  fetch('/api/live-predictions').then(function(r){return r.json();}).then(render).catch(function(){}).then(function(){setTimeout(load,30000);});
}
load();
})();
</script>
{% endblock %}
"""


def register(app, admin_only, app_ns):
    global _NS, _LS
    if os.environ.get('LIVE_PRED_OFF', '0').strip() == '1':
        print('[live_predictions] imezimwa (LIVE_PRED_OFF=1).')
        return
    try:
        import live_scores as ls
    except Exception as e:
        print(f'[live_predictions] live_scores haipo: {type(e).__name__}: {e}')
        return
    _NS, _LS = app_ns, ls

    orig = ls._http_json

    def wrapped(url, params, timeout):
        data = orig(url, params, timeout)
        try:
            res = data.get('result') if isinstance(data, dict) else None
            if isinstance(res, list):
                _RAW.update(t=time.time(), res=res)
        except Exception:
            pass
        return data
    ls._http_json = wrapped

    @app.route('/live')
    def live_prediction_page():
        return render_template_string(PAGE, page='live')

    @app.route('/api/live-predictions')
    def api_live_predictions():
        resp = jsonify(get_output())
        resp.headers['Cache-Control'] = 'no-store'
        return resp

    @app.after_request
    def lp_nav(resp):
        """Weka kitufe cha Live Prediction kwenye menyu (chini ya Value Bets) kwenye kila ukurasa wa HTML wenye menyu."""
        try:
            if resp.status_code == 200 and resp.mimetype == 'text/html':
                body = resp.get_data(as_text=True)
                if 'id="navDrawer"' in body and 'href="/live"' not in body:
                    m = re.search(r'💰 Value Bets</a>', body)
                    if m:
                        link = '\n    <a href="/live" class="%s">🔴 Live Prediction</a>' % ('active' if request_path_is_live() else '')
                        resp.set_data(body[:m.end()] + link + body[m.end():])
        except Exception:
            pass
        return resp

    def request_path_is_live():
        from flask import request
        return request.path == '/live'
    print('[live_predictions] imewashwa.')