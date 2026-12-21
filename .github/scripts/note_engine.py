#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
note_engine.py  (NOTE v3, Cross-Market Reference)

Inajifunza kutoka historia ghafi ya mechi (hakuna kanuni zilizoandikwa kwa mkono kwa masoko)
na kutoa NOTE ya maneno kwa mechi zijazo -> data/notes.json.
HAIBADILISHI picks, probabilities wala value bets za Braiton Picks.

  prod : python note_engine.py --mode prod  --hist H.csv --pred data/predictions.csv --v8 data/predictions_v8.csv --out data
  check: python note_engine.py --mode check --hist H.csv --arch shadow_archive_merged.csv --cut 2026-10-19
Inahitaji market_evaluator.py (kwenye PYTHONPATH au folda moja).
"""
import os, re, sys, io, json, time, argparse, difflib, unicodedata, urllib.request, datetime as dt
import numpy as np, pandas as pd
from scipy.stats import poisson
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
sys.path.insert(0, os.getcwd()); sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import market_evaluator as me
try:
    import name_match
except ImportError:
    name_match = None

MK = """any_red_card away_goals_over_05 away_goals_over_15 away_goals_over_25 away_goals_under_05 away_goals_under_15 away_goals_under_25 away_win away_win_and_btts away_win_and_cards_over35 away_win_and_corners_over95 away_win_and_over15 away_win_and_over25 booking_pts_over_35 booking_pts_over_45 booking_pts_over_55 booking_pts_under_35 booking_pts_under_45 booking_pts_under_55 both_teams_2plus_cards both_teams_carded btts cards_range_0_2 cards_range_3_5 cards_range_6_8 cards_range_9_20 corners_over_105 corners_over_115 corners_over_75 corners_over_85 corners_over_95 corners_under_105 corners_under_115 corners_under_75 corners_under_85 corners_under_95 dc_12 dc_12_and_btts dc_12_and_over15 dc_12_and_over25 dc_1x dc_1x_and_btts dc_1x_and_over15 dc_1x_and_over25 dc_x2 dc_x2_and_btts dc_x2_and_over15 dc_x2_and_over25 goals_over_05 goals_over_15 goals_over_25 goals_over_35 goals_over_45 goals_under_05 goals_under_15 goals_under_25 goals_under_35 goals_under_45 home_goals_over_05 home_goals_over_15 home_goals_over_25 home_goals_under_05 home_goals_under_15 home_goals_under_25 home_more_cards home_win home_win_and_btts home_win_and_cards_over35 home_win_and_corners_over95 home_win_and_over15 home_win_and_over25 no_cards_ft sot_over_65 sot_over_75 sot_over_85 sot_over_95 sot_under_65 sot_under_75 sot_under_85 sot_under_95 yellows_over_25 yellows_over_35 yellows_over_45 yellows_over_55 yellows_under_25 yellows_under_35 yellows_under_45 yellows_under_55""".split()

NEED = ['Date', 'league', 'FTR', 'HomeTeam', 'AwayTeam', 'FTHG', 'FTAG', 'HTHG', 'HTAG', 'HC', 'AC', 'HY', 'AY', 'HR', 'AR', 'HST', 'AST', 'HS', 'AS', 'HF', 'AF', 'Referee']
T0 = time.time()
def log(*a): print(*a, flush=True)

# ------------------------------------------------------------------ 1) majina ya timu na mechi zijazo
def norm(s):
    s = unicodedata.normalize('NFKD', str(s)).encode('ascii', 'ignore').decode().lower()
    s = re.sub(r'[^a-z0-9 ]', ' ', s)
    s = re.sub(r'\b(fc|afc|cf|sc|ac|the|club|de|calcio)\b', ' ', s)
    return ' '.join(s.split())

def load_raw(path):
    raw = pd.read_parquet(path) if path.endswith('.parquet') else pd.read_csv(path, low_memory=False)
    for c in NEED:
        if c not in raw.columns: raw[c] = np.nan
    return raw[NEED].copy()

# ------------------------------------------------------------------ 1b) historia ya ligi 5 (dataset kuu ina ligi 12 tu)
FD_MAIN = ('E2', 'EC')                 # muundo kamili (mmz4281): magoli, nusu muda, mashuti, corners, kadi, refa
FD_NEW = ('NOR', 'MEX', 'BRA')         # muundo wa 'new': magoli na matokeo tu
FD_URL = 'https://www.football-data.co.uk/'

def fd_get(path):
    req = urllib.request.Request(FD_URL + path, headers={'User-Agent': 'Mozilla/5.0'})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                raw = r.read()
            try: text = raw.decode('utf-8-sig')
            except UnicodeDecodeError: text = raw.decode('latin-1')
            return pd.read_csv(io.StringIO(text), on_bad_lines='skip', low_memory=False)
        except Exception as e:
            err = e; time.sleep(3 * (attempt + 1))
    log(f"::warning::football-data {path} imeshindwa: {type(err).__name__}: {err}")
    return None

def load_extra(raw, today=None):
    """Ongeza historia ya E2, EC, NOR, MEX, BRA. Ligi ambayo tayari ipo kwenye dataset kuu hairudiwi."""
    today = today or dt.date.today()
    last = today.year if today.month >= 7 else today.year - 1
    have = set(raw['league'].dropna().unique())
    parts, counts = [], {}
    for lg in FD_MAIN:
        if lg in have: continue
        for y in range(last - 7, last + 1):
            d = fd_get(f"mmz4281/{y % 100:02d}{(y + 1) % 100:02d}/{lg}.csv")
            if d is None: continue
            d = d.dropna(how='all'); d['league'] = lg
            parts.append(d)
    for lg in FD_NEW:
        if lg in have: continue
        d = fd_get(f"new/{lg}.csv")
        if d is None: continue
        d = d.rename(columns={'Home': 'HomeTeam', 'Away': 'AwayTeam', 'HG': 'FTHG', 'AG': 'FTAG', 'Res': 'FTR'}); d['league'] = lg
        parts.append(d)
    if not parts: return raw, counts
    out = []
    main_names = set(raw['HomeTeam'].dropna()) | set(raw['AwayTeam'].dropna())
    for d in parts:
        d = d.copy()
        d['Date'] = pd.to_datetime(d['Date'], dayfirst=True, format='mixed', errors='coerce')
        for c in NEED:
            if c not in d.columns: d[c] = np.nan
        d = d[NEED].dropna(subset=['Date', 'HomeTeam', 'AwayTeam'])
        d = d[d['Date'] >= pd.Timestamp(last - 7, 7, 1)]
        lg = d['league'].iloc[0] if len(d) else None
        if lg in FD_NEW:      # jina linalofanana na timu ya nchi nyingine lisichanganye Elo/form
            for c in ('HomeTeam', 'AwayTeam'):
                d[c] = [f"{t} ({lg})" if t in main_names else t for t in d[c]]
        if lg: counts[lg] = counts.get(lg, 0) + len(d); out.append(d)
    if not out: return raw, counts
    raw = raw.copy(); raw['Date'] = pd.to_datetime(raw['Date'], errors='coerce')
    log("Historia ya ziada (football-data):", counts)
    return pd.concat([raw] + out, ignore_index=True), counts

def make_fixtures(raw, pred_path):
    """Mechi zijazo kutoka predictions.csv, majina yakilinganishwa na historia."""
    P = pd.read_csv(pred_path)
    P['match_date'] = pd.to_datetime(P['match_date'], errors='coerce').dt.normalize()
    keep = [c for c in ['HomeTeam', 'AwayTeam', 'match_date', 'league'] if c in P.columns]
    P = P[keep].dropna(subset=['HomeTeam', 'AwayTeam', 'match_date']).drop_duplicates()
    if 'league' not in P.columns: P['league'] = np.nan
    R = raw.copy(); R['Date'] = pd.to_datetime(R['Date'], errors='coerce')
    R = R[R['Date'] >= R['Date'].max() - pd.Timedelta(days=1100)]
    by_lg = {l: set(g['HomeTeam']) | set(g['AwayTeam']) for l, g in R.groupby('league')}
    allnames = set().union(*by_lg.values()) if by_lg else set()
    nm_all = {}
    for n in allnames: nm_all.setdefault(norm(n), set()).add(n)
    def find(t, names):
        if t in names: return t
        nm = {}
        for n in names: nm.setdefault(norm(n), set()).add(n)
        k = norm(t)
        if k in nm and len(nm[k]) == 1: return next(iter(nm[k]))
        tk = k.split(); hits = set()
        def pref(a_, b_): return bool(a_) and all(any(y.startswith(x) for y in b_) for x in a_) and (len(a_) > 1 or len(a_[0]) >= 5)
        for kk, v in nm.items():
            if pref(tk, kk.split()) or pref(kk.split(), tk): hits |= v
        if len(hits) == 1: return next(iter(hits))
        c = difflib.get_close_matches(k, list(nm), n=1, cutoff=0.86)
        if c and len(nm[c[0]]) == 1: return next(iter(nm[c[0]]))
        if name_match is not None:
            sc = sorted(((name_match.score(t, re.sub(r' \((NOR|MEX|BRA)\)$', '', n)), n) for n in names), reverse=True)[:2]
            if sc and sc[0][0] >= name_match.ACCEPT and (len(sc) == 1 or sc[0][0] - sc[1][0] >= name_match.AMBIGUOUS_GAP): return sc[0][1]
        return None
    rows, skipped = [], []
    country = lambda l: 'ENG' if l in ('E0', 'E1', 'E2', 'EC') else l
    for r in P.itertuples(index=False):
        lg = r.league if isinstance(r.league, str) and r.league.strip() else None
        hit = None
        if lg is None:                      # predictions bila ligi: tafuta ligi yenye timu zote mbili
            for l in by_lg:
                h, a = find(r.HomeTeam, by_lg[l]), find(r.AwayTeam, by_lg[l])
                if h and a: hit = (l, h, a); break
        elif lg in by_lg:                   # ligi isiyo na historia hairithi ya ligi nyingine
            pool = set().union(*[v for l, v in by_lg.items() if country(l) == country(lg)])
            h = find(r.HomeTeam, by_lg[lg]) or find(r.HomeTeam, pool)
            a = find(r.AwayTeam, by_lg[lg]) or find(r.AwayTeam, pool)
            if h and a: hit = (lg, h, a)
        if hit: rows.append({'Date': r.match_date, 'league': hit[0], 'HomeTeam': hit[1], 'AwayTeam': hit[2], 'disp_home': r.HomeTeam, 'disp_away': r.AwayTeam})
        else: skipped.append(f"{r.HomeTeam} v {r.AwayTeam} ({r.league}, {str(r.match_date)[:10]})")
    fx = pd.DataFrame(rows)
    log(f"Mechi zijazo kwenye predictions: {len(P)} | zimepatana na historia: {len(fx)} | zimerukwa: {len(skipped)}")
    if skipped: log("  zilizorukwa (mfano):", skipped[:8])
    return fx, skipped

# ------------------------------------------------------------------ 2) features (kutoka historia ghafi; za kila mechi zinatumia mechi za KABLA tu)
def learn_elo(df, played, cut=None):
    """Hujifunza K na faida ya nyumbani ya Elo kutoka data (kosa dogo zaidi la makadirio), hakuna namba ya mkono."""
    d = df[played]
    if cut is not None: d = d[d['Date'] < cut]
    H, A = d['HomeTeam'].values, d['AwayTeam'].values; hg, ag = d['FTHG'].values, d['FTAG'].values
    res = np.where(hg > ag, 1.0, np.where(hg == ag, 0.5, 0.0)); gd = np.log1p(np.abs(hg - ag)); n = len(d); st = int(n * 0.4); best = (9e9, 20.0, 60.0)
    for k in (10, 15, 20, 25, 30, 40):
        for hf in (30, 60, 90):
            elo, err, cnt = {}, 0.0, 0
            for i in range(n):
                eh, ea = elo.get(H[i], 1500.0), elo.get(A[i], 1500.0); e = 1 / (1 + 10 ** (-(eh + hf - ea) / 400))
                if i >= st: err += (res[i] - e) ** 2; cnt += 1
                dl = k * (1 + 0.5 * gd[i]) * (res[i] - e); elo[H[i]] = eh + dl; elo[A[i]] = ea - dl
            if cnt and err / cnt < best[0]: best = (err / cnt, float(k), float(hf))
    log(f"Elo imejifunza kutoka data: K={best[1]:.0f}, faida ya nyumbani={best[2]:.0f} (kosa {best[0]:.4f})")
    return best[1], best[2]

def build(df, elo_k=20.0, hfa=60.0):
    ST = {'g': ('FTHG', 'FTAG'), 'ht': ('HTHG', 'HTAG'), 'cor': ('HC', 'AC'), 'yel': ('HY', 'AY'), 'red': ('HR', 'AR'),
          'sot': ('HST', 'AST'), 'sh': ('HS', 'AS'), 'fou': ('HF', 'AF')}
    has_goals = (df['FTHG'].notna() & df['FTAG'].notna()).values
    played = (has_goals & df['FTR'].notna().values)
    log("Mechi:", len(df), "| zilizochezwa:", int(played.sum()), "| zijazo/bila matokeo:", int((~played).sum()))
    def side(d, home):
        o = pd.DataFrame({'mid': d['mid'].values, 'Date': d['Date'].values, 'team': (d['HomeTeam'] if home else d['AwayTeam']).values})
        for k, (h, a) in ST.items():
            f, g_ = (h, a) if home else (a, h)
            o[k + '_f'] = d[f].values; o[k + '_a'] = d[g_].values
        o['pts'] = np.where(o['g_f'] > o['g_a'], 3.0, np.where(o['g_f'] == o['g_a'], 1.0, 0.0))
        o['btts'] = ((o['g_f'] > 0) & (o['g_a'] > 0)).astype(float)
        o['o25'] = ((o['g_f'] + o['g_a']) > 2.5).astype(float)
        o['cards'] = o['yel_f'] + o['yel_a']
        return o
    dp = df[played]
    L = pd.concat([side(dp, True), side(dp, False)]).sort_values(['team', 'Date', 'mid']).reset_index(drop=True)
    fc = [c for c in L.columns if c not in ('mid', 'Date', 'team')]
    S = L[['mid', 'Date', 'team']].copy(); S['n_prev'] = L.groupby('team').cumcount() + 1
    for w in (4, 7, 10, 20):
        r = L.groupby('team', sort=False)[fc].rolling(w, min_periods=2).mean().reset_index(level=0, drop=True)
        r.columns = [f'{c}_r{w}' for c in fc]; S = S.join(r)
    elo, rows = {}, []
    for r in dp.sort_values(['Date', 'mid'])[['mid', 'HomeTeam', 'AwayTeam', 'FTHG', 'FTAG']].itertuples(index=False):
        h, a = r.HomeTeam, r.AwayTeam
        eh, ea = elo.get(h, 1500.0), elo.get(a, 1500.0)
        exp = 1 / (1 + 10 ** (-(eh + hfa - ea) / 400))
        res = 1.0 if r.FTHG > r.FTAG else (0.5 if r.FTHG == r.FTAG else 0.0)
        d = elo_k * (1 + 0.5 * np.log1p(abs(r.FTHG - r.FTAG))) * (res - exp)
        elo[h], elo[a] = eh + d, ea - d
        rows.append((r.mid, h, elo[h])); rows.append((r.mid, a, elo[a]))
    S = S.merge(pd.DataFrame(rows, columns=['mid', 'team', 'elo']), on=['mid', 'team'], how='left')
    def attach(side_col):
        left = df[['mid', 'Date', side_col]].rename(columns={side_col: 'team'}).sort_values('Date')
        right = S.drop(columns=['mid']).copy(); right['last_date'] = right['Date']; right = right.sort_values('Date')
        m = pd.merge_asof(left, right, on='Date', by='team', allow_exact_matches=False)
        m['rest'] = (m['Date'] - m['last_date']).dt.days
        return m.set_index('mid').drop(columns=['Date', 'team', 'last_date']).sort_index()
    X = attach('HomeTeam').add_prefix('h_').join(attach('AwayTeam').add_prefix('a_'))
    M = dp.copy()
    M['lg_tot'] = M['FTHG'] + M['FTAG']; M['lg_home'] = M['FTHG']; M['lg_btts'] = ((M['FTHG'] > 0) & (M['FTAG'] > 0)).astype(float)
    M['lg_o25'] = (M['lg_tot'] > 2.5).astype(float); M['lg_cor'] = M['HC'] + M['AC']; M['lg_yel'] = M['HY'] + M['AY']; M['lg_sot'] = M['HST'] + M['AST']
    lc = ['lg_tot', 'lg_home', 'lg_btts', 'lg_o25', 'lg_cor', 'lg_yel', 'lg_sot']
    M = M.sort_values(['league', 'Date', 'mid'])
    rl = M.groupby('league', sort=False)[lc].rolling(200, min_periods=30).mean().reset_index(level=0, drop=True)
    LG = pd.concat([M[['mid', 'Date', 'league']], rl], axis=1).sort_values('Date')
    lm = pd.merge_asof(df[['mid', 'Date', 'league']].sort_values('Date'), LG.drop(columns=['mid']), on='Date', by='league', allow_exact_matches=False).set_index('mid').sort_index()
    X = X.join(lm[lc])
    Rf = dp[dp['Referee'].notna()].copy()
    Rf['ref_yel'] = Rf['HY'] + Rf['AY']; Rf['ref_red'] = Rf['HR'] + Rf['AR']; Rf['ref_fou'] = Rf['HF'] + Rf['AF']; Rf['ref_g'] = Rf['FTHG'] + Rf['FTAG']; Rf['ref_cor'] = Rf['HC'] + Rf['AC']
    rc = ['ref_yel', 'ref_red', 'ref_fou', 'ref_g', 'ref_cor']
    Rf = Rf.sort_values(['Referee', 'Date', 'mid'])
    rr = Rf.groupby('Referee', sort=False)[rc].rolling(15, min_periods=5).mean().reset_index(level=0, drop=True)
    RF = pd.concat([Rf[['Date', 'Referee']], rr], axis=1).sort_values('Date')
    rm = pd.merge_asof(df[['mid', 'Date', 'Referee']].dropna(subset=['Referee']).sort_values('Date'), RF, on='Date', by='Referee', allow_exact_matches=False).set_index('mid').sort_index()
    X = X.join(rm[rc])
    for c in rc:
        if c not in X.columns: X[c] = np.nan
    X['elo_diff'] = X['h_elo'] - X['a_elo']; X['elo_abs'] = X['elo_diff'].abs()
    for s in ['g_f', 'g_a', 'cor_f', 'yel_f', 'sot_f', 'pts', 'btts', 'o25']:
        X[f'diff_{s}_r10'] = X[f'h_{s}_r10'] - X[f'a_{s}_r10']; X[f'absdiff_{s}_r10'] = X[f'diff_{s}_r10'].abs()
    gpt = (X['lg_tot'] / 2).replace(0, np.nan)
    X['lam_h'] = X['h_g_f_r10'] * X['a_g_a_r10'] / gpt; X['lam_a'] = X['a_g_f_r10'] * X['h_g_a_r10'] / gpt
    k = np.arange(12)
    PH = poisson.pmf(k[None, :], X['lam_h'].values[:, None]); PA = poisson.pmf(k[None, :], X['lam_a'].values[:, None])
    J = PH[:, :, None] * PA[:, None, :]; I, Jj = np.meshgrid(k, k, indexing='ij')
    X['pois_home'] = (J * (I > Jj)).sum((1, 2)); X['pois_draw'] = (J * (I == Jj)).sum((1, 2)); X['pois_away'] = (J * (I < Jj)).sum((1, 2))
    for t in (1, 2, 3, 4): X[f'pois_o{t}5'] = (J * ((I + Jj) > t)).sum((1, 2))
    X['pois_btts'] = (1 - PH[:, 0]) * (1 - PA[:, 0]); X['lam_tot'] = X['lam_h'] + X['lam_a']
    for nm, st, lgc in [('cor', 'cor', 'lg_cor'), ('yel', 'yel', 'lg_yel'), ('sot', 'sot', 'lg_sot')]:
        pt = (X[lgc] / 2).replace(0, np.nan)
        X[f'lam_{nm}_tot'] = (X[f'h_{st}_f_r10'] * X[f'a_{st}_a_r10'] + X[f'a_{st}_f_r10'] * X[f'h_{st}_a_r10']) / pt
    def grp(c):
        if c.startswith('ref_'): return 'refa'
        if c.startswith('lg_'): return 'ligi'
        if c.startswith(('pois_', 'lam_')): return 'poisson'
        if 'elo' in c or c.startswith(('diff_', 'absdiff_')): return 'mizani_nguvu'
        if c.endswith('rest') or '_n_prev' in c: return 'mapumziko_uzoefu'
        if '_cor_' in c: return 'corners'
        if '_yel_' in c or '_red_' in c or '_fou_' in c or '_cards_' in c: return 'kadi_faulo'
        if '_sot_' in c or '_sh_' in c: return 'risasi'
        return 'form_goli_matokeo'
    groups = {}
    for c in X.columns: groups.setdefault(grp(c), []).append(c)
    cols_ = ['FTHG', 'FTAG', 'HTHG', 'HTAG', 'HC', 'AC', 'HY', 'AY', 'HR', 'AR', 'HST', 'AST']
    rows_ = df.loc[played, cols_].to_dict('records'); idx = np.where(played)[0]
    T = np.full((len(df), len(MK)), np.nan, dtype='float32')
    for j, m in enumerate(MK):
        T[idx, j] = [np.nan if v is None else float(v) for v in (me.evaluate_market(m, r) for r in rows_)]
    Y = pd.DataFrame(T, columns=['y_' + m for m in MK])
    act = pd.DataFrame({'goals': df['FTHG'] + df['FTAG'], 'hg': df['FTHG'], 'ag': df['FTAG'], 'cor': df['HC'] + df['AC'],
                        'yel': df['HY'] + df['AY'], 'sot': df['HST'] + df['AST']}).reset_index(drop=True)
    act.loc[~played, :] = np.nan
    log("FEATURES:", X.shape[1], "| MASOKO:", len(MK), "| muda:", round(time.time() - T0), "s")
    return X.reset_index(drop=True), Y, groups, played, act

# ------------------------------------------------------------------ 3) maneno ya NOTE
TH = {'05': '0.5', '15': '1.5', '25': '2.5', '35': '3.5', '45': '4.5', '55': '5.5', '65': '6.5', '75': '7.5', '85': '8.5', '95': '9.5', '105': '10.5', '115': '11.5'}
def part(p, H, A):
    s = {'home_win': f"{H} kushinda", 'away_win': f"{A} kushinda", 'dc_1x': f"{H} kushinda au sare", 'dc_x2': f"{A} kushinda au sare",
         'dc_12': "Hakuna sare (mmoja kushinda)", 'btts': "Timu zote kufunga (BTTS)", 'both_teams_carded': "Timu zote kupewa kadi",
         'both_teams_2plus_cards': "Kila timu kupewa kadi 2 au zaidi", 'any_red_card': "Kadi nyekundu kutokea", 'no_cards_ft': "Hakuna kadi kabisa",
         'home_more_cards': f"{H} kupewa kadi nyingi kuliko {A}"}.get(p)
    if s: return s
    m = re.match(r'^(home_goals|away_goals|goals)_(over|under)_(\d+)$', p)
    if m:
        k, d, t = m.groups(); n = {'05': 1, '15': 2, '25': 3, '35': 4, '45': 5}.get(t)
        who = {'home_goals': H, 'away_goals': A, 'goals': "Mechi"}[k]
        if n is None: return f"{who} magoli {d} {t}"
        if k == 'goals': return f"Magoli ya mechi {n}+" if d == 'over' else f"Magoli ya mechi 0-{n-1}"
        if d == 'over': return f"{who} kufunga magoli {n}+" if n > 1 else f"{who} kufunga"
        return f"{who} kufunga magoli 0-{n-1}" if n > 1 else f"{who} kutofunga"
    m = re.match(r'^(corners|yellows|sot|booking_pts)_(over|under)_(\d+)$', p)
    if m:
        k, d, t = m.groups(); t = t if k == 'booking_pts' else TH.get(t, t); w = 'zaidi ya' if d == 'over' else 'chini ya'
        who = {'corners': "Corners", 'yellows': "Kadi za njano", 'sot': "Mashuti yaliyolenga lango", 'booking_pts': "Pointi za kadi"}[k]
        return f"{who} {w} {t}"
    m = re.match(r'^cards_range_(\d+)_(\d+)$', p)
    if m: return f"Kadi {m.group(1)} hadi {m.group(2)}"
    return p
def label(mk, H, A):
    out = []
    for x in mk.split('_and_'):
        m = re.match(r'^(over|under)(\d+)$', x)
        if m:
            n = {'15': 2, '25': 3}.get(m.group(2))
            out.append((f"magoli ya mechi {n}+" if n else f"magoli zaidi ya {TH.get(m.group(2), m.group(2))}") if m.group(1) == 'over' else f"magoli ya mechi chini ya {TH.get(m.group(2), m.group(2))}")
            continue
        m = re.match(r'^(cards|corners)_over(\d+)$', x)
        if m: out.append(f"{'kadi' if m.group(1) == 'cards' else 'corners'} zaidi ya {TH.get(m.group(2), m.group(2))}"); continue
        out.append(part(x, H, A))
    return " na ".join(out)
def family(m):
    b = re.sub(r'_and_.*$', '', m); b = re.sub(r'_\d+$', '', b)
    return b.replace('_over', '').replace('_under', '')

SF = {'g': 'magoli wanayofunga', 'ht': 'magoli ya kipindi cha 1 wanayofunga', 'cor': 'corners wanazopata', 'yel': 'kadi za njano wanazopewa', 'red': 'kadi nyekundu wanazopewa',
      'sot': 'mashuti yaliyolenga lango wanayopiga', 'sh': 'mashuti wanayopiga', 'fou': 'faulo wanazofanya'}
SA = {'g': 'magoli wanayofungwa', 'ht': 'magoli ya kipindi cha 1 wanayofungwa', 'cor': 'corners wanazoruhusu', 'yel': 'kadi za njano wanazopewa wapinzani', 'red': 'kadi nyekundu wanazopewa wapinzani',
      'sot': 'mashuti yaliyolenga lango wanayoruhusu', 'sh': 'mashuti wanayoruhusu', 'fou': 'faulo wanazofanyiwa'}
SD = {'g_f': 'magoli wanayofunga', 'g_a': 'magoli wanayofungwa', 'cor_f': 'corners wanazopata', 'yel_f': 'kadi za njano', 'sot_f': 'mashuti yaliyolenga lango', 'pts': 'pointi', 'btts': 'mechi za BTTS', 'o25': 'mechi za Over 2.5'}
GN = {'mizani_nguvu': 'Mizani ya nguvu za timu', 'form_goli_matokeo': 'Form ya karibuni', 'poisson': 'Makadirio kutokana na nguvu za timu', 'ligi': 'Mtindo wa ligi', 'refa': 'Refa',
      'corners': 'Corners', 'kadi_faulo': 'Kadi na faulo', 'risasi': 'Mashuti', 'mapumziko_uzoefu': 'Mapumziko na uzoefu'}
POIS = {'pois_home': 'ushindi wa {H}', 'pois_draw': 'sare', 'pois_away': 'ushindi wa {A}', 'pois_o15': 'magoli 2+', 'pois_o25': 'magoli 3+', 'pois_o35': 'magoli 4+', 'pois_o45': 'magoli 5+', 'pois_btts': 'timu zote kufunga'}

# ------------------------------------------------------------------ 4) injini
class Engine:
    LIFT_MIN, TOPN, CONFLICT_MIN, DUP_CORR, REL_MIN = 0.08, 2, 0.10, 0.85, 0.03
    # Vizingiti vya kauli za muhtasari (vinatumika na summary() na tags() ili viwe sawa daima)
    EQ_PCT, VL_PCT, L_PCT, HI_PCT, LO_PCT, REST_PCT = 35, 90, 70, 75, 25, 10

    def __init__(self, df, X, Y, groups, played, act, cut, gain_path, min_gain):
        self.df, self.X, self.act, self.groups = df, X, act, groups
        feat = [c for g in groups.values() for c in g]
        lg_codes = {l: i for i, l in enumerate(sorted(df.loc[played, 'league'].unique()))}
        F = X[feat].copy(); F['league_code'] = df['league'].map(lg_codes).astype('float32').values
        self.cols = feat + ['league_code']; self.cidx = {c: i for i, c in enumerate(self.cols)}; self.lgi = self.cidx['league_code']
        self.XA = F.astype('float32').values; self.YA = Y.values; self.ycols = list(Y.columns)
        self.colg = {c: g for g, v in groups.items() for c in v}
        dates = df['Date'].values
        self.tr = np.where(played & ((dates < np.datetime64(cut)) if cut is not None else True))[0]
        nfit = int(len(self.tr) * 0.8); fit_i, cal_i = self.tr[:nfit], self.tr[nfit:]
        self.med = np.nanmedian(self.XA[self.tr], axis=0)
        cat = [c == 'league_code' for c in self.cols]
        def fit(m, fi, ci):
            yv = self.YA[:, MK.index(m)]
            fm = fi[~np.isnan(yv[fi])]; cm = ci[~np.isnan(yv[ci])]
            if len(fm) < 300 or len(np.unique(yv[fm])) < 2: return None
            clf = HistGradientBoostingClassifier(max_iter=120, learning_rate=0.06, max_leaf_nodes=15, min_samples_leaf=100, l2_regularization=1.0,
                                                 max_bins=64, categorical_features=cat, random_state=0).fit(self.XA[fm], yv[fm])
            pl = LogisticRegression(C=1e6, max_iter=200).fit(clf.decision_function(self.XA[cm]).reshape(-1, 1), yv[cm]) if len(cm) >= 100 and len(np.unique(yv[cm])) == 2 else None
            return (clf, pl)
        # ---- gain inahesabiwa KILA MARA kutoka data (mwaka wa mwisho = mtihani), hakuna faili la mkono
        lgs = df['league'].values; last = df['Date'].values[self.tr[-1]]
        hs = last - np.timedelta64(365, 'D'); tra = self.tr[dates[self.tr] < hs]; ho = self.tr[dates[self.tr] >= hs]
        na = int(len(tra) * 0.8); self.GAIN = {}; self.HO = {}; self.BAD = set(); self.TRUTH = {}
        if len(tra) > 1500 and len(ho) > 300:
            for k, m in enumerate(MK):
                mod = fit(m, tra[:na], tra[na:])
                if mod is None: continue
                yv = self.YA[:, MK.index(m)]; ok = ~np.isnan(yv[ho])
                if ok.sum() < 200: continue
                z = mod[0].decision_function(self.XA[ho][ok]); p = mod[1].predict_proba(z.reshape(-1, 1))[:, 1] if mod[1] is not None else 1 / (1 + np.exp(-z))
                bs = pd.Series(yv[tra][~np.isnan(yv[tra])]).groupby(lgs[tra][~np.isnan(yv[tra])]).mean(); bg = float(np.nanmean(yv[tra]))
                b = np.array([bs.get(l, bg) for l in lgs[ho][ok]]).clip(1e-4, 1 - 1e-4); y = yv[ho][ok]; p = p.clip(1e-4, 1 - 1e-4)
                ll = lambda q: -np.mean(y * np.log(q) + (1 - y) * np.log(1 - q))
                self.GAIN[m] = 100 * (1 - ll(p) / ll(b)); self.HO[m] = mod
            log(f"Gain ya masoko imehesabiwa kiotomatiki (mtihani: mwaka wa mwisho, mechi {len(ho)}) | muda: {round(time.time()-T0)}s")
        elig = [m for m in MK if self.GAIN.get(m, -9 if self.GAIN else 99) >= min_gain]
        log(f"Mechi za kujifunzia: {len(self.tr)} | masoko yanayostahili NOTE: {len(elig)} kati ya {len(MK)}")
        self.MODEL = {}
        for k, m in enumerate(elig):
            mod = fit(m, fit_i, cal_i)
            if mod is None: continue
            self.MODEL[m] = mod
            if k % 20 == 0: log(f"  mafunzo {k+1}/{len(elig)} muda {round(time.time()-T0)}s")
        self.ms = list(self.MODEL)
        log("Models zilizofundishwa:", len(self.ms), "| muda:", round(time.time() - T0), "s")
        self._sorted, self._rel, self._lgavg = {}, {}, {}
        tr = self.tr
        self.COMP = {}
        Ys = self.YA[tr][:, [MK.index(m) for m in self.ms]]
        for i, m in enumerate(self.ms):
            ok = ~np.isnan(Ys[:, [i]]) & ~np.isnan(Ys); both = ((Ys[:, [i]] + Ys) == 1) | ~ok
            self.COMP[m] = [self.ms[j] for j in np.where(both.all(0) & (ok.sum(0) > 1000))[0] if j != i]
        self.REP = {m: max([m] + self.COMP[m], key=lambda t: (self.GAIN.get(t, 0), t == m, t)) for m in self.ms}
        self.cm = pd.DataFrame(Ys, columns=self.ms).corr().abs()
        lgs = df['league'].values
        self.BASEL = {}
        for i, m in enumerate(self.ms):
            s = pd.Series(Ys[:, i]).groupby(lgs[tr]).mean(); self.BASEL[m] = (s.to_dict(), float(np.nanmean(Ys[:, i])))
        self.truth_check(ho, tra, lgs)

    def truth_check(self, ho, tra, lgs):
        """Kujikagua: mwaka wa mwisho ni mtihani. Hujifunza LIFT_MIN, huzima masoko yanayosema uongo, na kuhifadhi ripoti ya uaminifu."""
        if not self.HO or len(ho) < 300: log("Kujikagua: data haitoshi, imerukwa"); return
        Xh, lh = self.XA[ho], lgs[ho]; PR, BS, YY = {}, {}, {}
        for m in self.ms:
            if m not in self.HO or self.REP[m] != m: continue
            clf, pl = self.HO[m]; z = clf.decision_function(Xh); PR[m] = pl.predict_proba(z.reshape(-1, 1))[:, 1] if pl is not None else 1 / (1 + np.exp(-z))
            yv = self.YA[:, MK.index(m)]; ok = ~np.isnan(yv[tra]); sr = pd.Series(yv[tra][ok]).groupby(lgs[tra][ok]).mean(); bg = float(np.nanmean(yv[tra]))
            BS[m] = np.array([sr.get(l, bg) for l in lh]); YY[m] = yv[ho]
        def picks_at(t):
            out = []
            for m in PR:
                ok = ~np.isnan(YY[m]) & (np.abs(PR[m] - BS[m]) >= t)
                if ok.any(): out.append((m, PR[m][ok], BS[m][ok], YY[m][ok]))
            return out
        best = (-9e9, self.LIFT_MIN)
        for t in np.arange(0.05, 0.151, 0.01):
            P = picks_at(t); n = sum(len(x[1]) for x in P)
            if n < 300: continue
            e = np.concatenate([np.sign(x[1] - x[2]) * (x[3] - x[2]) for x in P]); ts = e.mean() / (e.std() / np.sqrt(len(e)) + 1e-9)
            if ts > best[0]: best = (ts, float(round(t, 2)))
        self.LIFT_MIN = best[1]; P = picks_at(self.LIFT_MIN)
        for m, p, b, y in P:
            if len(p) >= 60:
                pb, yb = p.mean(), y.mean(); se = np.sqrt(max(pb * (1 - pb), 1e-6) / len(p))
                if abs(pb - yb) > 2.5 * se: self.BAD.add(m)
        T = {}
        for kind, sg in (('inapendelewa', 1), ('tahadhari', -1)):
            xs = [(p[np.sign(p - b) == sg], b[np.sign(p - b) == sg], y[np.sign(p - b) == sg]) for m, p, b, y in P if m not in self.BAD]
            p_ = np.concatenate([x[0] for x in xs]) if xs else np.array([]); 
            if len(p_) >= 100: T[kind] = {'n': int(len(p_)), 'alisema': round(float(p_.mean()), 4), 'kweli': round(float(np.concatenate([x[2] for x in xs]).mean()), 4), 'kawaida': round(float(np.concatenate([x[1] for x in xs]).mean()), 4)}
        self.TRUTH = T
        log(f"Kujikagua (mwaka wa mwisho): kizingiti cha pengo kimejifunza = {self.LIFT_MIN:.2f} | masoko yaliyozimwa kwa kusema uongo: {len(self.BAD)} {sorted(self.BAD)[:6]} | {T}")

    # --- kokotoo
    def raw_cal(self, m, Xr):
        clf, pl = self.MODEL[m]; z = clf.decision_function(Xr)
        return z, (pl.predict_proba(z.reshape(-1, 1))[:, 1] if pl is not None else 1 / (1 + np.exp(-z)))
    def set_targets(self, ti):
        self.ti = np.asarray(ti); self.XT = self.XA[self.ti]; self.lgT = self.df['league'].values[self.ti]
        PRAW = {m: self.raw_cal(m, self.XT)[1] for m in self.ms}
        self.PR = {m: (PRAW[m] if self.REP[m] == m else 1 - PRAW[self.REP[m]]) for m in self.ms}
        self.BASE = {m: np.array([self.BASEL[m][0].get(l, self.BASEL[m][1]) for l in self.lgT]) for m in self.ms}
    def sorted_col(self, j):
        if j not in self._sorted:
            v = self.XA[self.tr, j]; self._sorted[j] = np.sort(v[~np.isnan(v)])
        return self._sorted[j]
    def pct(self, col, v):
        s = self.sorted_col(self.cidx[col]); return 100.0 * np.searchsorted(s, v, side='right') / max(len(s), 1)
    def lvl(self, p): return f"juu kuliko {p:.0f}% ya mechi nyingine" if p >= 50 else f"chini kuliko {100-p:.0f}% ya mechi nyingine"
    def similar_avg(self, col, v, key):
        p = self.pct(col, v); s = self.sorted_col(self.cidx[col])
        lo, hi = np.percentile(s, [max(p - 7, 0), min(p + 7, 100)])
        x = self.XA[self.tr, self.cidx[col]]; a = self.act[key].values[self.tr]
        sel = (x >= lo) & (x <= hi) & ~np.isnan(a)
        return (float(a[sel].mean()) if sel.sum() >= 30 else None)
    def lg_avg(self, lg, key):
        # wastani wa karibuni wa ligi (mechi 300 za mwisho), unaolingana na features za 'mtindo wa ligi'
        k = (lg, key)
        if k not in self._lgavg:
            ix = self.tr[self.df['league'].values[self.tr] == lg][-300:]
            a = self.act[key].values[ix] if len(ix) >= 30 else self.act[key].values[self.tr][-3000:]
            self._lgavg[k] = float(np.nanmean(a))
        return self._lgavg[k]
    def rel(self, m):
        if m not in self._rel:
            y = self.YA[self.tr, MK.index(m)]; ok = ~np.isnan(y)
            with np.errstate(all='ignore'):
                r = pd.DataFrame(self.XA[self.tr][ok]).corrwith(pd.Series(y[ok])).fillna(0).values
            self._rel[m] = r
        return self._rel[m]

    def desc(self, c, v, H, A, lg):
        p = self.pct(c, v); L = self.lvl(p)
        m = re.match(r'^(h|a)_([a-z0-9]+?)_(f|a)_r(\d+)$', c)
        if m:
            s, st, fa, w = m.groups(); t = H if s == 'h' else A
            return f"{t}: {(SF if fa == 'f' else SA).get(st, st)}, wastani {v:.2f} kwa mechi (mechi {w} za mwisho), {L}"
        m = re.match(r'^(h|a)_(pts|btts|o25|cards)_r(\d+)$', c)
        if m:
            s, st, w = m.groups(); t = H if s == 'h' else A
            return f"{t}: {({'pts': 'pointi', 'btts': 'mechi za BTTS', 'o25': 'mechi za Over 2.5', 'cards': 'kadi kwa mechi'})[st]}, wastani {v:.2f} (mechi {w} za mwisho), {L}"
        if c == 'h_elo': return f"{H}: nguvu (Elo) {v:.0f}, {L}"
        if c == 'a_elo': return f"{A}: nguvu (Elo) {v:.0f}, {L}"
        if c == 'elo_diff': return f"Tofauti ya nguvu (Elo) {H} dhidi ya {A}: {v:+.0f}, {L}"
        if c == 'elo_abs': return f"Tofauti ya nguvu (Elo) kati ya timu ni {v:.0f}, {'kubwa' if p >= 50 else 'ndogo'} kuliko {max(p, 100 - p):.0f}% ya mechi nyingine"
        m = re.match(r'^(absdiff|diff)_(.+)_r10$', c)
        if m:
            k, s = m.groups(); nm = SD.get(s, s)
            return (f"Tofauti ya {nm} kati ya {H} na {A}: {v:+.2f} ({H if v >= 0 else A} wako juu)" if k == 'diff' else f"Tofauti ya {nm} kati ya timu ni {v:.2f}, {'kubwa' if self.pct(c, v) >= 50 else 'ndogo'} kuliko {max(self.pct(c, v), 100 - self.pct(c, v)):.0f}% ya mechi nyingine")
        AV = {'lam_tot': ('goals', 'magoli kwa mechi nzima', 'magoli'), 'lam_cor_tot': ('cor', 'corners kwa mechi nzima', 'corners'),
              'lam_yel_tot': ('yel', 'kadi za njano kwa mechi nzima', 'kadi za njano'), 'lam_sot_tot': ('sot', 'mashuti yaliyolenga lango kwa mechi nzima', 'mashuti yaliyolenga lango'),
              'lam_h': ('hg', f'magoli ya {H}', 'magoli'), 'lam_a': ('ag', f'magoli ya {A}', 'magoli')}
        if c in AV:
            key, nm, unit = AV[c]; a = self.similar_avg(c, v, key); lgv = self.lg_avg(lg, key)
            if a is None: return f"Makadirio ya {nm}, {L}"
            return f"Mechi zenye hali kama hii huwa na wastani wa {unit} {a:.1f} (kawaida ya ligi hii {lgv:.1f}); hali ya mechi hii iko {L}"
        if c in POIS: return f"Hesabu ya magoli (kutokana na nguvu za timu) inaonyesha {POIS[c].format(H=H, A=A)} kwa {100*v:.0f}%, {L}"
        LG = {'lg_tot': 'magoli kwa mechi kwenye ligi', 'lg_home': 'magoli ya nyumbani kwenye ligi', 'lg_btts': 'asilimia ya BTTS kwenye ligi', 'lg_o25': 'asilimia ya Over 2.5 kwenye ligi',
              'lg_cor': 'corners kwa mechi kwenye ligi', 'lg_yel': 'kadi za njano kwa mechi kwenye ligi', 'lg_sot': 'mashuti yaliyolenga lango kwa mechi kwenye ligi'}
        if c in LG: return f"{LG[c]} = {v:.2f}, {L}"
        RF = {'ref_yel': 'kadi za njano', 'ref_red': 'kadi nyekundu', 'ref_fou': 'faulo', 'ref_g': 'magoli', 'ref_cor': 'corners'}
        if c in RF: return f"Wastani wa {RF[c]} kwenye mechi za refa huyu: {v:.2f}, {L}"
        if c.endswith('_rest'): return f"{H if c[0] == 'h' else A}: siku za mapumziko {v:.0f}, {L}"
        return f"{c} = {v:.2f}, {L}"

    def reasons(self, m, t, H, A, lg, used, k=2):
        xr = self.XT[t:t + 1]; clf = self.MODEL[m][0]; z0 = float(clf.decision_function(xr)[0]); r = self.rel(m)
        thr = max(self.REL_MIN, 0.3 * float(np.abs(r).max()))   # sababu zinazohusiana kwa dhati na soko hili tu (zinajifunza kutoka data)
        ok = np.where(~np.isnan(xr[0]) & (np.abs(r) >= thr))[0]; ok = ok[ok != self.lgi]
        if not len(ok): return []
        Xn = np.repeat(xr, len(ok), axis=0); Xn[np.arange(len(ok)), ok] = self.med[ok]
        d = z0 - clf.decision_function(Xn); out, sg, sb = [], set(), set()
        for q in np.argsort(-np.abs(d)):
            if abs(d[q]) < 0.02 or len(out) >= k: break
            j = ok[q]; c = self.cols[j]; sf = np.sign(xr[0, j] - self.med[j])
            if sf == 0 or np.sign(d[q]) != np.sign(r[j]) * sf: continue
            g = self.colg.get(c); b = 'elo' if 'elo' in c else re.sub(r'_r\d+$', '', c)
            if g in sg or b in used or b in sb: continue
            sg.add(g); sb.add(b); out.append((GN.get(g, g), self.desc(c, float(xr[0, j]), H, A, lg), b))
        return out

    def picks(self, t):
        cand = sorted([(m, self.PR[m][t] - self.BASE[m][t]) for m in self.ms if self.REP[m] == m and m not in self.BAD and not np.isnan(self.PR[m][t]) and abs(self.PR[m][t] - self.BASE[m][t]) >= self.LIFT_MIN], key=lambda x: -abs(x[1]))
        fav, cau, fams = [], [], set()
        for m, lift in cand:
            tgt = fav if lift > 0 else cau
            if len(tgt) >= self.TOPN or family(m) in fams: continue
            if any(self.cm.loc[m, x[0]] >= self.DUP_CORR for x in fav + cau): continue
            tgt.append((m, lift)); fams.add(family(m))
        return fav, cau

    def summary(self, t, H, A, lg):
        r = self.X.iloc[self.ti[t]]; S = []
        if np.isnan(r.get('elo_diff', np.nan)): return S
        ed, ea = r['elo_diff'], r['elo_abs']; pa = self.pct('elo_abs', ea)
        if pa < self.EQ_PCT: S.append(f"{H} na {A} zina uwezo wa karibu sawa (tofauti ya Elo {ed:+.0f}, ndogo kuliko {100-pa:.0f}% ya mechi nyingine). Matokeo ya kila upande yanawezekana, na masoko ya ushindi wa wazi yana nafasi ndogo.")
        else:
            fav, und = (H, A) if ed > 0 else (A, H); w = 'kubwa sana' if pa >= self.VL_PCT else ('kubwa' if pa >= self.L_PCT else 'ya wastani')
            S.append(f"{fav} ina nguvu {w} kuliko {und} (tofauti ya Elo {abs(ed):.0f}, kubwa kuliko {pa:.0f}% ya mechi nyingine).")
        for col, key, hi, lo, unit in [('lam_tot', 'goals', "Mechi inatarajiwa kuwa na magoli mengi", "Mechi inatarajiwa kuwa na magoli machache", 'magoli'),
                                       ('lam_cor_tot', 'cor', "Corners nyingi zinatarajiwa", "Corners chache zinatarajiwa", 'corners'),
                                       ('lam_yel_tot', 'yel', "Kadi nyingi za njano zinatarajiwa", "Kadi chache za njano zinatarajiwa", 'kadi za njano'),
                                       ('lam_sot_tot', 'sot', "Mashuti mengi yaliyolenga lango yanatarajiwa", "Mashuti machache yaliyolenga lango yanatarajiwa", 'mashuti yaliyolenga lango')]:
            v = r.get(col, np.nan)
            if np.isnan(v): continue
            p = self.pct(col, v)
            if p >= self.HI_PCT or p <= self.LO_PCT:
                a = self.similar_avg(col, v, key)
                if a is not None: S.append(f"{hi if p >= 75 else lo}: mechi zenye hali kama hii huwa na wastani wa {unit} {a:.1f} (kawaida ya ligi hii {self.lg_avg(lg, key):.1f}).")
        for col, tm in [('h_rest', H), ('a_rest', A)]:
            v = r.get(col, np.nan)
            if not np.isnan(v) and self.pct(col, v) <= self.REST_PCT: S.append(f"{tm} wamepumzika siku {v:.0f} tu, chini kuliko {100-self.pct(col, v):.0f}% ya mechi nyingine.")
        return S[:5]

    def tags(self, t, H, A, lg):
        """Kauli za muhtasari kama TAG zenye muundo ('ufunguo:thamani'), zinazotumia vizingiti vilevile
        vya summary(). Zinahifadhiwa kwenye notes.json ili rekodi ya kila kauli (NOTE Scorecard)
        ifuatiliwe baada ya mechi. Haziathiri picks wala maandishi ya NOTE."""
        r = self.X.iloc[self.ti[t]]; out = []
        if np.isnan(r.get('elo_diff', np.nan)): return out
        ed, ea = r['elo_diff'], r['elo_abs']; pa = self.pct('elo_abs', ea)
        if pa < self.EQ_PCT: out.append('power:equal')
        else:
            out.append('power:very_large' if pa >= self.VL_PCT else ('power:large' if pa >= self.L_PCT else 'power:moderate'))
            out.append('side:home' if ed > 0 else 'side:away')
        for col, key in (('lam_tot', 'goals'), ('lam_cor_tot', 'cor'), ('lam_yel_tot', 'yel'), ('lam_sot_tot', 'sot')):
            v = r.get(col, np.nan)
            if np.isnan(v): continue
            p = self.pct(col, v)
            if p >= self.HI_PCT: out.append(f'{key}:high')
            elif p <= self.LO_PCT: out.append(f'{key}:low')
        for col, side in (('h_rest', 'home'), ('a_rest', 'away')):
            v = r.get(col, np.nan)
            if not np.isnan(v) and self.pct(col, v) <= self.REST_PCT: out.append(f'rest:short_{side}')
        return out

    def note(self, t, H, A, lg, date, v8row=None):
        used = set(); fav, cau = self.picks(t); summ = self.summary(t, H, A, lg)
        T = [f"⚠️ NOTE: {H} v {A} ({lg}, {date})", "", "MUHTASARI WA MECHI"] + [f"• {s}" for s in summ]
        js = {'favoured': [], 'cautious': [], 'conflicts': []}; conf = []
        for title, key, lst in (("INAPENDELEWA", 'favoured', fav), ("TAHADHARI", 'cautious', cau)):
            if not lst: continue
            T += ["", title]
            for m, lift in lst:
                T.append(f"• {label(m, H, A)}: ~{100*self.PR[m][t]:.0f}% (kawaida ya ligi ~{100*self.BASE[m][t]:.0f}%)")
                rs = self.reasons(m, t, H, A, lg, used)
                for g, d, b in rs: T.append(f"    - {g}: {d}"); used.add(b)
                if not rs: T.append("    - (sababu kuu zimeshatajwa hapo juu)")
                js[key].append({'market': m, 'label': label(m, H, A), 'p': round(float(self.PR[m][t]), 4), 'league_base': round(float(self.BASE[m][t]), 4), 'reasons': [f"{g}: {d}" for g, d, _ in rs]})
                if v8row is not None and m in v8row and not np.isnan(v8row[m]) and abs(self.PR[m][t] - v8row[m]) >= self.CONFLICT_MIN:
                    c = f"{label(m, H, A)}: v8 {100*v8row[m]:.0f}% | uchambuzi huu {100*self.PR[m][t]:.0f}% ({100*(self.PR[m][t]-v8row[m]):+.0f})"
                    conf.append(c); js['conflicts'].append(c)
        if conf: T += ["", "▸ ZAIDI (mgongano na v8, uchambuzi wa historia pekee)"] + [f"  {c}" for c in conf]
        tr_ = self.TRUTH
        if 'inapendelewa' in tr_ and 'tahadhari' in tr_:
            T += ["", f"Uaminifu (mwaka uliopita, mechi nyingi): 'inapendelewa' ilisema {100*tr_['inapendelewa']['alisema']:.0f}% na ikawa kweli {100*tr_['inapendelewa']['kweli']:.0f}%; 'tahadhari' ilisema {100*tr_['tahadhari']['alisema']:.0f}% na ikawa kweli {100*tr_['tahadhari']['kweli']:.0f}%."]
        T += ["", "Uchambuzi wa historia pekee. Hauathiri picks wala value bets."]
        js.update({'summary': summ, 'tags': self.tags(t, H, A, lg), 'text': "\n".join(T)}); return js

def load_v8(path):
    try:
        A = pd.read_csv(path)
        if 'ver' in A.columns: A = A[A['ver'] == 'v8']
        pc = 'probability_%' if 'probability_%' in A.columns else ('probability' if 'probability' in A.columns else None)
        if pc is None: return {}
        A['match_date'] = pd.to_datetime(A['match_date'], errors='coerce').dt.normalize()
        W = A.pivot_table(index=['match_date', 'HomeTeam', 'AwayTeam'], columns='market', values=pc, aggfunc='last')
        if W.stack().max() > 1.5: W = W / 100
        return {k: v for k, v in zip(W.index, W.to_dict('records'))}
    except Exception as e:
        log("v8 haikusomeka:", e); return {}

def train(a, raw):
    df = raw.copy(); df['Date'] = pd.to_datetime(df['Date'], errors='coerce')
    for c in NEED[5:-1]: df[c] = pd.to_numeric(df[c], errors='coerce')
    df = df.dropna(subset=['Date', 'HomeTeam', 'AwayTeam']).drop_duplicates(['Date', 'league', 'HomeTeam', 'AwayTeam'], keep='first')
    df = df.sort_values(['Date', 'league', 'HomeTeam']).reset_index(drop=True); df['mid'] = np.arange(len(df))
    cut = pd.Timestamp(a.cut) if a.mode == 'check' else None
    played0 = (df['FTHG'].notna() & df['FTAG'].notna() & df['FTR'].notna()).values
    ek, eh_ = learn_elo(df, played0, cut)
    X, Y, groups, played, act = build(df, ek, eh_)
    E = Engine(df, X, Y, groups, played, act, cut, a.gain, a.min_gain)
    E.elo_k, E.elo_hfa = ek, eh_
    return E, df, X, Y, played

def run_pass(a, hist, fx, W8):
    raw = pd.concat([hist, fx.reindex(columns=NEED)], ignore_index=True)
    E, df, X, Y, played = train(a, raw)
    up = []
    for r in fx.itertuples(index=False):
        m = np.where((df['Date'].values == np.datetime64(r.Date)) & (df['league'].values == r.league) & (df['HomeTeam'].values == r.HomeTeam) & (df['AwayTeam'].values == r.AwayTeam))[0]
        if len(m) and not played[m[0]]: up.append((m[0], r))
    E.set_targets([u[0] for u in up])
    notes, nohist = {}, []
    for t, (mid, r) in enumerate(up):
        row = X.iloc[mid]
        if np.isnan(row.get('h_elo', np.nan)) or np.isnan(row.get('a_elo', np.nan)): nohist.append(f"{r.disp_home} v {r.disp_away}"); continue
        d = str(r.Date)[:10]; v8row = W8.get((pd.Timestamp(r.Date), r.disp_home, r.disp_away))
        js = E.note(t, r.disp_home, r.disp_away, r.league, d, v8row)
        js.update({'home': r.disp_home, 'away': r.disp_away, 'league': r.league, 'date': d}); notes[f"{d}|{r.disp_home}|{r.disp_away}"] = js
    info = {'learned': {'elo_k': E.elo_k, 'elo_hfa': E.elo_hfa, 'lift_min': E.LIFT_MIN, 'disabled_markets': sorted(E.BAD), 'truth_last_year': E.TRUTH}, 'models': len(E.ms), 'train_matches': int(len(E.tr))}
    return notes, nohist, info

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--mode', choices=['prod', 'check'], default='prod'); ap.add_argument('--hist', required=True)
    ap.add_argument('--pred'); ap.add_argument('--v8'); ap.add_argument('--arch'); ap.add_argument('--gain', default=None)  # haitumiki tena; gain inahesabiwa ndani
    ap.add_argument('--out', default='.'); ap.add_argument('--cut', default='2026-10-19'); ap.add_argument('--min-gain', type=float, default=1.0)
    a = ap.parse_args()
    raw = load_raw(a.hist)
    if a.mode == 'check':
        E, df, X, Y, played = train(a, raw); cut = pd.Timestamp(a.cut)
        ti = np.where(played & (df['Date'].values >= np.datetime64(cut)))[0]; E.set_targets(ti)
        rows = []
        for t in range(len(ti)):
            fav, cau = E.picks(t)
            for kind, lst in (('inapendelewa', fav), ('tahadhari', cau)):
                for m, _ in lst:
                    y = Y.iloc[ti[t]]['y_' + m]
                    if not np.isnan(y): rows.append((kind, E.PR[m][t], E.BASE[m][t], y))
        V = pd.DataFrame(rows, columns=['aina', 'p', 'base', 'y'])
        log(f"\nMECHI ZA KUPIMA: {len(ti)} | wastani wa masoko yaliyotajwa kwa mechi: {len(V)/max(len(ti),1):.2f}")
        log("== JE, MANENO YANA UKWELI? ==")
        for k in ['inapendelewa', 'tahadhari']:
            s = V[V['aina'] == k]
            if len(s): log(f"{k}: n={len(s)} | kawaida ya ligi {100*s['base'].mean():.1f}% | uchambuzi ulisema {100*s['p'].mean():.1f}% | ilitokea kweli {100*s['y'].mean():.1f}%")
        W8 = load_v8(a.arch) if a.arch else {}
        rng = np.random.default_rng(7); sel = [int(s) for s in rng.choice(len(ti), size=min(4, len(ti)), replace=False)]
        for t in sel:
            r = df.iloc[ti[t]]; key = (r['Date'], r['HomeTeam'], r['AwayTeam'])
            log("\n" + "=" * 60 + "\n" + E.note(t, r['HomeTeam'], r['AwayTeam'], r['league'], str(r['Date'])[:10], W8.get(key))['text'])
        return
    # ---- prod: mizunguko MIWILI tofauti
    #  A) ligi 12: zinajifunza kutoka dataset kuu pekee (data ya ligi 5 haiingii kabisa)
    #  B) ligi 5 : zinajifunza kutoka data YOTE (ligi 17)
    raw_all, extra = load_extra(raw)
    fx, skipped = make_fixtures(raw_all, a.pred)
    W8 = load_v8(a.v8) if a.v8 else {}
    is_new = fx['league'].isin(FD_MAIN + FD_NEW) if len(fx) else pd.Series(dtype=bool)
    notes, nohist, info = {}, [], {}
    for tag, hist, part in (('ligi12', raw, fx[~is_new] if len(fx) else fx), ('ligi5', raw_all, fx[is_new] if len(fx) else fx)):
        if not len(part): continue
        log(f"\n######## Mzunguko {tag}: mechi zijazo {len(part)}")
        try:
            n_, nh_, info[tag] = run_pass(a, hist, part, W8)
        except Exception as e:
            if tag == 'ligi12': raise
            log(f"::warning::NOTE za ligi 5 zimeshindwa ({type(e).__name__}: {e}) - za ligi 12 zinaandikwa kama kawaida")
            info[tag] = {'error': f"{type(e).__name__}: {e}"}; continue
        notes.update(n_); nohist += nh_
    os.makedirs(a.out, exist_ok=True)
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')
    json.dump({'generated_at': now, 'count': len(notes), 'notes': notes}, open(os.path.join(a.out, 'notes.json'), 'w'), ensure_ascii=False, indent=1)
    main_ = info.get('ligi12', {})
    json.dump({'generated_at': now, 'fixtures_in_predictions': int(len(fx) + len(skipped)), 'notes_written': len(notes), 'skipped_name_mismatch': skipped, 'skipped_no_history': nohist, 'extra_history': extra,
               'learned': main_.get('learned'), 'models': main_.get('models'), 'train_matches': main_.get('train_matches'), 'ligi5': info.get('ligi5'), 'seconds': round(time.time() - T0)},
              open(os.path.join(a.out, 'notes_report.json'), 'w'), ensure_ascii=False, indent=1)
    log(f"\nNOTE zimeandikwa: {len(notes)} | zilizorukwa (majina): {len(skipped)} | bila historia: {len(nohist)} | muda: {round(time.time()-T0)}s")
    for k in list(notes)[:2]: log("\n" + "=" * 60 + "\n" + notes[k]['text'])

if __name__ == '__main__':
    main()
