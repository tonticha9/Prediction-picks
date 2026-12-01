"""
league_performance.py: plugin (v1, Dec 1 2026) - HATUA J: ukurasa wa ADMIN "Ligi: performance" + kuzima/kuwasha ligi kwa mkono.

Ukurasa: /admin/league-performance (kiungo kinaongezwa kwenye /admin kama kimbo cha "Ligi").
  - Ligi zote 17 zimepangwa kuanzia inayotabirika vizuri hadi ya mwisho (kwa winrate halisi ya picks zilizosettle za siku
    LEAGUE_PERF_DAYS, chaguo-msingi 60; ligi zenye picks < LEAGUE_PERF_MIN_N (30) zinawekwa chini kwa sababu bado hazipimiki).
  - Kila ligi inaonyesha: picks, winrate halisi, probability ya wastani, pengo, siku 14 za mwisho, masoko bora (winrate na idadi ya picks),
    masoko dhaifu, na (kwa ligi 12) masoko bora ya majaribio ya Kaggle.
  - Kitufe cha "Zima" kinaficha ligi hiyo kwenye app yote (Dashboard, Zijazo, Value Bets, History). Picks zake ZINAENDELEA kurekodiwa na
    kusettlewa nyuma ya pazia (hazihusiani na uonyeshaji), kwa hiyo ukurasa unaendelea kupima winrate yake. Ukiona imetulia, unaiwasha tena.
  - Hali ya kuzimwa kiotomatiki (league_gates_live) inaonyeshwa pia, ili ujue ligi imefichwa na nani.
Ligi iliyozimwa kwa mkono inahifadhiwa kwenye AppFlag 'league_manual_off' (orodha ya misimbo, mf. 'T1,G1').
LEAGUE_PERF_OFF=0 (Render env) inazima plugin hii kabisa (hakuna kinachofichwa).
Ikipata kosa lolote, app inaendelea kufanya kazi kama kawaida.
"""
import os
import threading
import time
from datetime import datetime, timedelta
from functools import wraps
from html import escape
from urllib.parse import quote

from flask import redirect, request

FLAG = 'league_manual_off'
_TL = threading.local()
_MEMO = {'t': 0.0, 'data': None}
_OFF = {'t': 0.0, 'v': frozenset()}
_FILT = {'key': None, 'val': None}

LEAGUE_NAMES_FALLBACK = {
    'E0': 'Premier League', 'E1': 'Championship', 'D1': 'Bundesliga', 'SP1': 'La Liga', 'F1': 'Ligue 1',
    'I1': 'Serie A', 'N1': 'Eredivisie', 'B1': 'Pro League', 'P1': 'Primeira Liga', 'T1': 'Süper Lig',
    'G1': 'Super League GR', 'SC0': 'Scottish Prem',
    'NOR': 'Eliteserien', 'MEX': 'Liga MX', 'BRA': 'Brasileirão', 'E2': 'League One', 'EC': 'National League',
}


def _env_i(name, default):
    try:
        return int(float(os.environ.get(name, default)))
    except Exception:
        return int(default)


def _cfg():
    return {
        'on': os.environ.get('LEAGUE_PERF_OFF', '1').strip() != '0',
        'days': _env_i('LEAGUE_PERF_DAYS', 60),
        'min_n': _env_i('LEAGUE_PERF_MIN_N', 30),
        'mkt_n': _env_i('LEAGUE_PERF_MKT_N', 8),
        'ttl': _env_i('LEAGUE_PERF_TTL', 300),
    }


def _names():
    try:
        from league_tools import LEAGUE_NAMES
        return dict(LEAGUE_NAMES)
    except Exception:
        return dict(LEAGUE_NAMES_FALLBACK)


def _norm(s):
    try:
        from league_tools import norm
        return norm(s)
    except Exception:
        return ' '.join(str(s or '').split()).lower()


def _codes_from(text):
    return frozenset(x.strip() for x in str(text or '').split(',') if x.strip())


def get_off(ns, force=False):
    """Ligi zilizozimwa kwa mkono (frozenset ya misimbo). Inakumbukwa sekunde 20."""
    if force or time.time() - _OFF['t'] > 20:
        try:
            _OFF['v'] = _codes_from(ns['get_flag'](FLAG, ''))
        except Exception as e:
            print(f'[league_performance] kusoma flag kumeshindwa: {type(e).__name__}: {e}')
        _OFF['t'] = time.time()
    return _OFF['v']


def set_off(ns, codes):
    ns['set_flag'](FLAG, ','.join(sorted(codes)))
    _OFF['v'] = frozenset(codes)
    _OFF['t'] = time.time()
    _MEMO['data'] = None
    _FILT['key'] = None


# ---------------------------------------------------------------- takwimu

def aggregate(rows, tmap, now, days, recent_days=14):
    """rows: vitu vyenye home_team, away_team, market, probability (0-100), result (WON/LOST), match_date.
    Rudisha {ligi: {n, w, sp, n14, w14, mk: {soko: [n, w, sp]}}}. Picks bila ligi inayojulikana zinarukwa."""
    cut = now - timedelta(days=days)
    cut_recent = now - timedelta(days=recent_days)
    out = {}
    for r in rows:
        try:
            if r.probability is None or r.match_date is None or r.match_date < cut:
                continue
            lg = tmap.get(_norm(r.home_team)) or tmap.get(_norm(r.away_team))
            if not lg:
                continue
            won = 1 if r.result == 'WON' else 0
            p = min(max(float(r.probability) / 100.0, 0.0), 1.0)
            a = out.setdefault(lg, {'n': 0, 'w': 0, 'sp': 0.0, 'n14': 0, 'w14': 0, 'mk': {}})
            a['n'] += 1
            a['w'] += won
            a['sp'] += p
            if r.match_date >= cut_recent:
                a['n14'] += 1
                a['w14'] += won
            m = a['mk'].setdefault(r.market, [0, 0, 0.0])
            m[0] += 1
            m[1] += won
            m[2] += p
        except Exception:
            continue
    return out


def build_cards(agg, names, cfg, gates=None):
    """Tengeneza orodha ya ligi zote, zilizopangwa. Kila kipengele ni dict."""
    cards = []
    for code in names:
        a = agg.get(code)
        c = {'code': code, 'name': names[code], 'n': 0, 'wr': None, 'p': None, 'gap': None, 'n14': 0, 'wr14': None,
             'best': [], 'weak': [], 'bt': [], 'measurable': False}
        if a and a['n'] > 0:
            c['n'] = a['n']
            c['wr'] = a['w'] / a['n']
            c['p'] = a['sp'] / a['n']
            c['gap'] = c['wr'] - c['p']
            c['n14'] = a['n14']
            c['wr14'] = (a['w14'] / a['n14']) if a['n14'] else None
            c['measurable'] = a['n'] >= cfg['min_n']
            mk = []
            for name, (n, w, sp) in a['mk'].items():
                if n >= cfg['mkt_n']:
                    mk.append({'market': name, 'n': n, 'wr': w / n, 'p': sp / n})
            mk.sort(key=lambda x: (-x['wr'], -x['n']))
            c['best'] = mk[:4]
            c['weak'] = sorted([x for x in mk if x['wr'] - x['p'] <= -0.08], key=lambda x: x['wr'] - x['p'])[:2]
        if gates:
            try:
                prod = gates.get('prod_names', {})
                bt = []
                for k, g in (gates.get('gates', {}).get(code, {}) or {}).items():
                    if g.get('show') and g.get('pick_n') and g.get('pick_win') is not None:
                        bt.append({'market': prod.get(k, g.get('market', k)), 'n': int(g['pick_n']), 'wr': float(g['pick_win'])})
                bt.sort(key=lambda x: (-x['wr'], -x['n']))
                c['bt'] = bt[:4]
            except Exception:
                pass
        cards.append(c)
    ranked = sorted([c for c in cards if c['measurable']], key=lambda c: (-c['wr'], -c['n']))
    rest = sorted([c for c in cards if not c['measurable']], key=lambda c: -c['n'])
    for i, c in enumerate(ranked + rest, 1):
        c['rank'] = i
    return ranked + rest


def _load_gates():
    import json
    try:
        with open(os.path.join('data', 'league_gates12.json'), encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return None


def compute(ns):
    cfg = _cfg()
    res = {'cards': [], 'error': None, 'at': time.time()}
    try:
        from league_tools import team_league_dict
        db = ns['db']
        PR = ns['PredictionRecord']
        now = datetime.utcnow()
        cut = now - timedelta(days=cfg['days'])
        rows = PR.query.filter(PR.match_date >= cut, PR.result.in_(('WON', 'LOST'))).all()
        rows = [r for r in rows if (getattr(r, 'section', 'prediction') or 'prediction') == 'prediction']
        agg = aggregate(rows, team_league_dict(), now, cfg['days'])
        res['cards'] = build_cards(agg, _names(), cfg, _load_gates())
    except Exception as e:
        try:
            ns['db'].session.rollback()
        except Exception:
            pass
        res['error'] = f'{type(e).__name__}: {e}'
        print(f'[league_performance] imeshindwa kuhesabu: {res["error"]}')
    return res


def get_state(ns, force=False):
    if force or _MEMO['data'] is None or time.time() - _MEMO['t'] > _cfg()['ttl']:
        _MEMO['data'] = compute(ns)
        _MEMO['t'] = time.time()
    return _MEMO['data']


# ---------------------------------------------------------------- kuficha ligi

def entry_league(e, tmap):
    """Ligi ya kipengele cha pick_markets (entries: (soko, prob, odds, tier, row)); row ni pandas Series au PredictionRecord."""
    row = e[4] if len(e) > 4 else None
    if row is None:
        return None
    h = a = None
    try:
        if hasattr(row, 'get'):
            v = row.get('league')
            if v is not None and str(v).strip() not in ('', 'nan', 'None'):
                return str(v).strip()
            h, a = row.get('HomeTeam'), row.get('AwayTeam')
        else:
            h, a = getattr(row, 'home_team', None), getattr(row, 'away_team', None)
    except Exception:
        return None
    return tmap.get(_norm(h)) or tmap.get(_norm(a))


def filter_df(df, off, tmap):
    import pandas as pd
    if df is None or len(df) == 0 or 'HomeTeam' not in df.columns:
        return df
    if 'league' in df.columns:
        lg = df['league'].astype(str).str.strip()
        lg = lg.mask(lg.isin(['', 'nan', 'None']))
    else:
        lg = pd.Series([None] * len(df), index=df.index, dtype=object)
    need = lg.isna()
    if need.any():
        h = df['HomeTeam'].map(lambda t: tmap.get(_norm(t)))
        a = df['AwayTeam'].map(lambda t: tmap.get(_norm(t)))
        lg = lg.where(~need, h.where(h.notna(), a))
    mask = lg.isin(list(off))
    return df[~mask] if bool(mask.any()) else df


def _pct(x):
    return '-' if x is None else '%.1f%%' % (x * 100)


def _chips(items, color):
    if not items:
        return '<span style="color:#95a5a6">-</span>'
    return ' '.join(
        "<span style='display:inline-block;background:#f4f6f8;border-left:3px solid %s;border-radius:4px;padding:2px 6px;margin:2px 3px 2px 0;font-size:12px'>%s <b>%s</b> <small>(%d)</small></span>"
        % (color, escape(str(i['market'])), _pct(i['wr']), i['n']) for i in items)


def render_page(cards, off, auto_off, auto_mkts, cfg, msg='', error=None):
    parts = []
    for c in cards:
        manual = c['code'] in off
        auto = c['code'] in auto_off
        if manual:
            badge = ("IMEZIMWA (na wewe)", '#c0392b')
        elif auto:
            badge = ("IMEFICHWA (kiotomatiki)", '#d68910')
        else:
            badge = ("INAONEKANA", '#1e8449')
        if c['wr'] is None:
            wr_html = '<span style="color:#95a5a6">bado hakuna picks zilizosettle</span>'
        else:
            col = '#1e8449' if c['gap'] >= -0.03 else ('#c0392b' if c['gap'] <= -0.08 else '#d68910')
            wr_html = ("<span style='font-size:22px;font-weight:700;color:%s'>%s</span> <small>winrate</small> &nbsp; "
                       "<small>picks %d &middot; probability %s &middot; pengo %+.1f</small>"
                       % (col, _pct(c['wr']), c['n'], _pct(c['p']), c['gap'] * 100))
        note = ''
        if not c['measurable'] and c['n'] > 0:
            note = "<div style='color:#7f8c8d;font-size:12px'>Picks chache (%d/%d): bado haipimiki kwa uhakika.</div>" % (c['n'], cfg['min_n'])
        recent = ''
        if c['n14']:
            recent = "<div style='font-size:12px;color:#555'>Siku 14 za mwisho: <b>%s</b> (picks %d)</div>" % (_pct(c['wr14']), c['n14'])
        auto_note = ''
        if auto_mkts.get(c['code']):
            auto_note = "<div style='font-size:12px;color:#d68910'>Masoko %d yamezimwa kiotomatiki kwa ligi hii.</div>" % auto_mkts[c['code']]
        bg = '#fdf2f2' if manual else '#fff'
        if manual:
            btn = ("<form method='post' action='/admin/league-performance/toggle' style='margin:6px 0 0'>"
                   "<input type='hidden' name='league' value='%s'><input type='hidden' name='action' value='on'>"
                   "<button style='background:#1e8449;color:#fff;border:0;border-radius:6px;padding:7px 14px;font-size:14px'>Washa tena</button></form>" % escape(c['code']))
            hint = ("<div style='font-size:12px;color:#c0392b;margin-top:4px'>Imefichwa kwenye app, lakini picks zake zinaendelea kupimwa nyuma ya pazia. "
                    "Ikitulia (winrate ya hivi karibuni karibu na probability), iwashe tena.</div>")
        else:
            btn = ("<form method='post' action='/admin/league-performance/toggle' style='margin:6px 0 0' "
                   "onsubmit=\"return confirm('Kuzima %s? Haitaonekana kwenye app hadi uiwashe tena.')\">"
                   "<input type='hidden' name='league' value='%s'><input type='hidden' name='action' value='off'>"
                   "<button style='background:#c0392b;color:#fff;border:0;border-radius:6px;padding:7px 14px;font-size:14px'>Zima ligi hii</button></form>"
                   % (escape(c['name']), escape(c['code'])))
            hint = ''
        bt_html = ''
        if c['bt']:
            bt_html = "<div style='margin-top:4px'><small>Majaribio ya Kaggle:</small> " + _chips(c['bt'], '#2980b9') + '</div>'
        parts.append(
            "<div style='background:%s;border:1px solid #ddd;border-radius:8px;padding:10px;margin:8px 0'>"
            "<div style='display:flex;justify-content:space-between;align-items:center'>"
            "<div><b style='font-size:16px'>#%d &nbsp;%s</b> <small>(%s)</small></div>"
            "<span style='color:%s;font-weight:600;font-size:12px'>%s</span></div>"
            "<div style='margin-top:4px'>%s</div>%s%s%s"
            "<div style='margin-top:4px'><small>Masoko bora (live):</small> %s</div>"
            "<div><small>Masoko dhaifu:</small> %s</div>%s%s%s</div>"
            % (bg, c['rank'], escape(c['name']), escape(c['code']), badge[1], badge[0], wr_html, recent, note, auto_note,
               _chips(c['best'], '#1e8449'), _chips(c['weak'], '#c0392b'), bt_html, hint, btn))
    err = ("<p style='color:#c0392b'>Kosa: %s</p>" % escape(error)) if error else ''
    off_n = len(off)
    head = ("<p>Ligi zimepangwa kuanzia inayotabirika vizuri (winrate halisi ya picks zilizosettle za siku %d) hadi ya mwisho. "
            "Ligi zenye picks chini ya %d ziko chini kwa sababu bado hazipimiki. Winrate kubwa si lazima iwe ligi bora: angalia pia <b>pengo</b> "
            "(winrate ukitoa probability; hasi kubwa = model inajiamini kupita kiasi).</p>" % (cfg['days'], cfg['min_n']))
    plugin_off = '' if cfg['on'] else "<p style='color:#c0392b'><b>Plugin imezimwa</b> (LEAGUE_PERF_OFF=0): hakuna ligi inayofichwa.</p>"
    return ("<!doctype html><html><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<title>Ligi: performance</title><style>body{font-family:system-ui,sans-serif;margin:12px;background:#f6f7f9;color:#222}</style></head><body>"
            "<p><a href='/admin'>&larr; Admin</a> &nbsp; <a href='/admin/league-performance?refresh=1'>Onyesha upya</a> &nbsp; <a href='/admin/league-gates'>Vizingiti vya LIVE</a></p>"
            "<h3>Ligi: performance (%d ligi, %d zimezimwa na wewe)</h3>%s%s%s%s%s</body></html>"
            % (len(cards), off_n, escape(msg) and ("<p style='background:#e8f6ee;padding:6px;border-radius:6px'>%s</p>" % escape(msg)), plugin_off, head, err, ''.join(parts)))


def register(app, admin_only, app_ns):
    from flask import make_response

    tm = {'t': 0.0, 'm': {}}

    def tmap_fn():
        if time.time() - tm['t'] > 600 or not tm['m']:
            try:
                from league_tools import team_league_dict
                tm['m'] = team_league_dict()
            except Exception:
                pass
            tm['t'] = time.time()
        return tm['m']

    def active_off():
        if not _cfg()['on']:
            return frozenset()
        return get_off(app_ns)

    # --- 1) pick_markets: Best Pick / Other Picks (Dashboard, Zijazo, History)
    orig_pm = app_ns.get('pick_markets')
    if orig_pm is not None and not getattr(orig_pm, '_lp_patched', False):
        def pick_markets_lp(entries, settings):
            try:
                off = active_off()
                if not off:
                    return orig_pm(entries, settings)
                tmap = tmap_fn()
                kept = [e for e in entries if (entry_league(e, tmap) or '') not in off]
                if not kept:
                    return []
                return orig_pm(kept, settings)
            except Exception as ex:
                print(f'[league_performance] pick_markets imerudi kwa tabia ya kawaida: {type(ex).__name__}: {ex}')
                return orig_pm(entries, settings)

        pick_markets_lp._lp_patched = True
        app_ns['pick_markets'] = pick_markets_lp

    # --- 2) get_data: inachuja ligi zilizozimwa TU wakati wa kurasa za umma ('/', '/upcoming', '/value-bets').
    #        Kurekodi picks (api/refresh, settle) hakuguswi, kwa hiyo ligi iliyozimwa inaendelea kupimwa.
    orig_gd = app_ns.get('get_data')
    if orig_gd is not None and not getattr(orig_gd, '_lp_patched', False):
        def get_data_lp():
            d = orig_gd()
            try:
                if not getattr(_TL, 'hide', False) or not isinstance(d, dict):
                    return d
                off = active_off()
                if not off:
                    return d
                key = (id(d.get('predictions')), id(d.get('value_bets')), tuple(sorted(off)))
                if _FILT['key'] == key and _FILT['val'] is not None:
                    return _FILT['val']
                tmap = tmap_fn()
                nd = dict(d)
                for k in ('predictions', 'value_bets'):
                    if k in d:
                        nd[k] = filter_df(d[k], off, tmap)
                _FILT['key'] = key
                _FILT['val'] = nd
                _FILT['src'] = (d.get('predictions'), d.get('value_bets'))  # weka vyanzo hai ili id() isibadilike
                return nd
            except Exception as ex:
                print(f'[league_performance] get_data imerudi kwa tabia ya kawaida: {type(ex).__name__}: {ex}')
                return d

        get_data_lp._lp_patched = True
        app_ns['get_data'] = get_data_lp

    def make_wrapper(f):
        @wraps(f)
        def w(*a, **k):
            _TL.hide = True
            try:
                return f(*a, **k)
            finally:
                _TL.hide = False
        w._lp_wrapped = True
        return w

    for rule in list(app.url_map.iter_rules()):
        if rule.rule in ('/', '/upcoming', '/value-bets'):
            f = app.view_functions.get(rule.endpoint)
            if f is not None and not getattr(f, '_lp_wrapped', False):
                app.view_functions[rule.endpoint] = make_wrapper(f)

    # --- 3) kiungo cha "Ligi" kwenye ukurasa wa /admin (hakibadilishi admin.html; kikikosa alama, hakuna kinachobadilika)
    @app.after_request
    def lp_inject_tile(resp):
        try:
            if (request.path == '/admin' and request.method == 'GET' and resp.status_code == 200
                    and resp.mimetype == 'text/html'):
                body = resp.get_data(as_text=True)
                marker = '<a class="ad-tile" href="/admin/ops">'
                if marker in body and '/admin/league-performance' not in body:
                    tile = ('<a class="ad-tile" href="/admin/league-performance"><span class="ic">🏆</span><b>Ligi</b>'
                            '<small>Performance na kuzima ligi</small></a>')
                    resp.set_data(body.replace(marker, tile + marker, 1))
        except Exception:
            pass
        return resp

    # --- 4) kurasa
    @app.route('/admin/league-performance')
    @admin_only
    def admin_league_performance():
        cfg = _cfg()
        st = get_state(app_ns, force=request.args.get('refresh') == '1')
        off = get_off(app_ns, force=True)
        auto_off, auto_mkts = set(), {}
        try:
            import league_gates_live as lgl
            g = lgl.get_state(app_ns)
            auto_off = set((g.get('league_off') or {}).keys())
            for (lg, _mk) in (g.get('off') or {}):
                auto_mkts[lg] = auto_mkts.get(lg, 0) + 1
        except Exception:
            pass
        html = render_page(st['cards'], off, auto_off, auto_mkts, cfg, msg=(request.args.get('msg') or '')[:200], error=st['error'])
        resp = make_response(html)
        resp.headers['Cache-Control'] = 'no-store'
        return resp

    @app.route('/admin/league-performance/toggle', methods=['POST'])
    @admin_only
    def admin_league_performance_toggle():
        code = (request.form.get('league') or '').strip()
        action = (request.form.get('action') or '').strip()
        names = _names()
        if code not in names or action not in ('on', 'off'):
            return redirect('/admin/league-performance?msg=' + quote('Ombi si sahihi'))
        cur = set(get_off(app_ns, force=True))
        if action == 'off':
            cur.add(code)
            msg = '%s imezimwa: haionekani tena kwenye app, inaendelea kupimwa nyuma ya pazia.' % names[code]
        else:
            cur.discard(code)
            msg = '%s imewashwa tena.' % names[code]
        set_off(app_ns, cur)
        return redirect('/admin/league-performance?msg=' + quote(msg))