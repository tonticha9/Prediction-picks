#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
note_lab.py  (NOTE-M1, Dec 19 2026)  -  MAABARA YA MODEL YA NOTE

Swali moja: je, kumfundisha model "jinsi mechi inavyochezwa" (makadirio ya magoli, corners, kadi na mashuti
yanayojifunzwa kutoka data) kunaboresha masoko 88 ya NOTE kuliko model ya sasa?

HAIBADILISHI chochote cha production (hakuna notes.json, hakuna database). Inasoma historia tu na kuchapisha ripoti.

Mbinu (hakuna kanuni za mkono, kila kitu kinajifunzwa kutoka data):
  Ngazi 1: kwa kila mechi, model zinajifunza kukadiria magoli ya nyumbani/ugenini, corners, kadi za njano na
           mashuti yaliyolenga lango (hasara ya Poisson). Makadirio ya kila mechi yanatoka kwa model iliyofundishwa
           na mechi za KABLA yake tu (vipande vya muda), kwa hiyo hakuna kuvuja kwa data ya baadaye.
  Ngazi 2: makadirio hayo (pamoja na uwezekano wa Poisson unaotokana nayo) yanaongezwa kwenye features za sasa,
           na kila soko linapimwa mara mbili kwa mtihani uleule wa injini (mwaka wa mwisho): model ya sasa dhidi ya
           model yenye ngazi 1. Kipimo = gain dhidi ya wastani wa ligi (log loss), kama kwenye note_engine.py.

  python note_lab.py --hist H.csv [--out lab_out] [--years 12] [--quick]
Inahitaji market_evaluator.py na note_engine.py (folda moja au PYTHONPATH).
"""
import os, sys, json, time, argparse
import numpy as np, pandas as pd
from scipy.stats import poisson
from sklearn.ensemble import HistGradientBoostingClassifier, HistGradientBoostingRegressor
from sklearn.linear_model import LogisticRegression
sys.path.insert(0, os.getcwd()); sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import note_engine as ne

log = ne.log
T0 = time.time()
MK = ne.MK


# ------------------------------------------------------------------ data
def prepare(hist_path, years):
    raw = ne.load_raw(hist_path)
    df = raw.copy(); df['Date'] = pd.to_datetime(df['Date'], errors='coerce')
    for c in ne.NEED[5:-1]: df[c] = pd.to_numeric(df[c], errors='coerce')
    df = df.dropna(subset=['Date', 'HomeTeam', 'AwayTeam']).drop_duplicates(['Date', 'league', 'HomeTeam', 'AwayTeam'], keep='first')
    if years:
        df = df[df['Date'] >= df['Date'].max() - pd.Timedelta(days=int(365.25 * years))]
    df = df.sort_values(['Date', 'league', 'HomeTeam']).reset_index(drop=True); df['mid'] = np.arange(len(df))
    played0 = (df['FTHG'].notna() & df['FTAG'].notna() & df['FTR'].notna()).values
    ek, eh = ne.learn_elo(df, played0, None)
    X, Y, groups, played, act = ne.build(df, ek, eh)
    return df, X, Y, groups, played


# ------------------------------------------------------------------ ngazi 1: makadirio yanayojifunzwa
TARGETS = ('hg', 'ag', 'cor', 'yel', 'sot')


def stage1_targets(df):
    return {'hg': df['FTHG'].values.astype(float), 'ag': df['FTAG'].values.astype(float),
            'cor': (df['HC'] + df['AC']).values.astype(float), 'yel': (df['HY'] + df['AY']).values.astype(float),
            'sot': (df['HST'] + df['AST']).values.astype(float)}


def reg_model(cat, quick):
    return HistGradientBoostingRegressor(loss='poisson', max_iter=60 if quick else 150, learning_rate=0.06, max_leaf_nodes=15,
                                         min_samples_leaf=100, l2_regularization=1.0, max_bins=64,
                                         categorical_features=cat, random_state=0)


def stage1_oof(XA, df, played, cat, n_blocks=6, warm=0.35, max_train=30000, quick=False):
    """Makadirio ya kila mechi kutoka model iliyofundishwa na mechi za KABLA ya kipande chake (expanding window)."""
    pidx = np.where(played)[0]; n = len(pidx); start = int(n * warm)
    edges = np.linspace(start, n, n_blocks + 1).astype(int)
    tg = stage1_targets(df); OUT = {k: np.full(len(df), np.nan, dtype='float32') for k in TARGETS}
    for b in range(n_blocks):
        tr = pidx[:edges[b]]; te = pidx[edges[b]:edges[b + 1]]
        if len(tr) > max_train: tr = tr[-max_train:]
        if len(te) == 0: continue
        for k in TARGETS:
            y = tg[k][tr]; ok = ~np.isnan(y)
            if ok.sum() < 500: continue
            OUT[k][te] = reg_model(cat, quick).fit(XA[tr][ok], y[ok]).predict(XA[te])
        log(f"  ngazi 1: kipande {b + 1}/{n_blocks} (mechi {len(te)}) muda {round(time.time() - T0)}s")
    return OUT


def derive(OUT):
    """Makadirio -> features mpya (pamoja na uwezekano wa Poisson unaotokana na magoli yaliyokadiriwa)."""
    eh, ea = OUT['hg'].astype(float), OUT['ag'].astype(float)
    F = {'x_hg': eh, 'x_ag': ea, 'x_tot': eh + ea, 'x_diff': eh - ea, 'x_cor': OUT['cor'], 'x_yel': OUT['yel'], 'x_sot': OUT['sot']}
    ok = ~(np.isnan(eh) | np.isnan(ea)); k = np.arange(12)
    names = ['xp_home', 'xp_draw', 'xp_away', 'xp_o15', 'xp_o25', 'xp_o35', 'xp_btts']
    P = {n: np.full(len(eh), np.nan) for n in names}
    if ok.any():
        PH = poisson.pmf(k[None, :], eh[ok][:, None]); PA = poisson.pmf(k[None, :], ea[ok][:, None])
        J = PH[:, :, None] * PA[:, None, :]; I, Jj = np.meshgrid(k, k, indexing='ij')
        P['xp_home'][ok] = (J * (I > Jj)).sum((1, 2)); P['xp_draw'][ok] = (J * (I == Jj)).sum((1, 2)); P['xp_away'][ok] = (J * (I < Jj)).sum((1, 2))
        for t, nm in ((1, 'xp_o15'), (2, 'xp_o25'), (3, 'xp_o35')): P[nm][ok] = (J * ((I + Jj) > t)).sum((1, 2))
        P['xp_btts'][ok] = (1 - PH[:, 0]) * (1 - PA[:, 0])
    F.update(P)
    names_all = list(F)
    return names_all, np.column_stack([np.asarray(F[n], dtype='float32') for n in names_all])


# ------------------------------------------------------------------ ngazi 2: kipimo cha kila soko
def make_clf(cat, quick):
    return HistGradientBoostingClassifier(max_iter=40 if quick else 120, learning_rate=0.06, max_leaf_nodes=15, min_samples_leaf=100,
                                          l2_regularization=1.0, max_bins=64, categorical_features=cat, random_state=0)


def fit_one(XM, cat, yv, fi, ci, quick):
    fm = fi[~np.isnan(yv[fi])]; cm = ci[~np.isnan(yv[ci])]
    if len(fm) < 300 or len(np.unique(yv[fm])) < 2: return None
    clf = make_clf(cat, quick).fit(XM[fm], yv[fm])
    pl = LogisticRegression(C=1e6, max_iter=200).fit(clf.decision_function(XM[cm]).reshape(-1, 1), yv[cm]) \
        if len(cm) >= 100 and len(np.unique(yv[cm])) == 2 else None
    return clf, pl


def predict(mod, XM):
    clf, pl = mod; z = clf.decision_function(XM)
    return pl.predict_proba(z.reshape(-1, 1))[:, 1] if pl is not None else 1 / (1 + np.exp(-z))


def holdout_compare(XA, XB, cat_a, cat_b, Y, df, played, markets, quick):
    dates = df['Date'].values; lgs = df['league'].values
    tr = np.where(played)[0]; last = dates[tr[-1]]
    hs = last - np.timedelta64(365, 'D'); tra = tr[dates[tr] < hs]; ho = tr[dates[tr] >= hs]
    if len(tra) < 1500 or len(ho) < 300:
        raise SystemExit(f"Data haitoshi kwa mtihani (mafunzo {len(tra)}, mtihani {len(ho)}).")
    na = int(len(tra) * 0.8); fi, ci = tra[:na], tra[na:]
    log(f"Mtihani: mafunzo {len(tra)}, mtihani (mwaka wa mwisho) {len(ho)}, masoko {len(markets)} | muda {round(time.time() - T0)}s")
    rows = []
    for k, m in enumerate(markets):
        yv = Y['y_' + m].values.astype(float)
        ok = ~np.isnan(yv[ho])
        if ok.sum() < 200: continue
        okt = ~np.isnan(yv[tra]); bs = pd.Series(yv[tra][okt]).groupby(lgs[tra][okt]).mean(); bg = float(np.nanmean(yv[tra]))
        base = np.array([bs.get(l, bg) for l in lgs[ho][ok]]).clip(1e-4, 1 - 1e-4); y = yv[ho][ok]
        ll = lambda q: -np.mean(y * np.log(q) + (1 - y) * np.log(1 - q))
        res = {}
        for tag, XM, cat in (('sasa', XA, cat_a), ('mpya', XB, cat_b)):
            mod = fit_one(XM, cat, yv, fi, ci, quick)
            if mod is None: res = None; break
            p = predict(mod, XM[ho][ok]).clip(1e-4, 1 - 1e-4)
            res[tag] = (100 * (1 - ll(p) / ll(base)), ll(p))
        if res is None: continue
        rows.append({'market': m, 'family': ne.family(m), 'n': int(ok.sum()), 'base_rate': float(y.mean()),
                     'gain_sasa': res['sasa'][0], 'gain_mpya': res['mpya'][0], 'delta': res['mpya'][0] - res['sasa'][0],
                     'll_sasa': res['sasa'][1], 'll_mpya': res['mpya'][1]})
        if k % 10 == 0: log(f"  masoko {k + 1}/{len(markets)} muda {round(time.time() - T0)}s")
    return pd.DataFrame(rows)


# ------------------------------------------------------------------ ripoti
def report(R, out):
    os.makedirs(out, exist_ok=True)
    R = R.sort_values('delta', ascending=False).reset_index(drop=True)
    R.to_csv(os.path.join(out, 'note_lab_markets.csv'), index=False)
    n = len(R); better = int((R['delta'] > 0.05).sum()); worse = int((R['delta'] < -0.05).sum())
    sig = (R['delta'].abs() > 0.15).sum()
    fam = R.groupby('family')['delta'].agg(['mean', 'count']).sort_values('mean', ascending=False)
    mean_d = float(R['delta'].mean()); med_d = float(R['delta'].median())
    verdict = 'PANDISHA' if (mean_d > 0.15 and better >= 0.6 * n and worse <= 0.15 * n) else ('MCHANGANYIKO' if mean_d > 0 else 'ACHA')
    log("\n" + "=" * 70)
    log(f"MATOKEO: masoko {n} | yameboreka {better} | yamedhoofika {worse} | tofauti kubwa (>0.15) {int(sig)}")
    log(f"Wastani wa tofauti ya gain: {mean_d:+.3f} pointi | kati: {med_d:+.3f}")
    log(f"Gain wastani: sasa {R['gain_sasa'].mean():.2f}% -> mpya {R['gain_mpya'].mean():.2f}%")
    log("\nFAMILIA (wastani wa tofauti, idadi ya masoko):")
    for f, r in fam.iterrows(): log(f"  {f:<28} {r['mean']:+.3f}  ({int(r['count'])})")
    log("\nMASOKO 12 YALIYOBORESHWA ZAIDI:")
    for r in R.head(12).itertuples(): log(f"  {r.market:<34} {r.gain_sasa:6.2f}% -> {r.gain_mpya:6.2f}%  ({r.delta:+.2f})")
    log("\nMASOKO 8 YALIYODHOOFIKA ZAIDI:")
    for r in R.tail(8).itertuples(): log(f"  {r.market:<34} {r.gain_sasa:6.2f}% -> {r.gain_mpya:6.2f}%  ({r.delta:+.2f})")
    log(f"\nHUKUMU: {verdict}  (PANDISHA = mpya iingie kwenye injini; MCHANGANYIKO = tumia kwa masoko yaliyoboreka tu; ACHA = baki na ya sasa)")
    summary = {'markets': n, 'better': better, 'worse': worse, 'mean_delta': mean_d, 'median_delta': med_d, 'verdict': verdict,
               'gain_sasa': float(R['gain_sasa'].mean()), 'gain_mpya': float(R['gain_mpya'].mean()),
               'families': {f: round(float(r['mean']), 4) for f, r in fam.iterrows()}, 'seconds': round(time.time() - T0)}
    json.dump(summary, open(os.path.join(out, 'note_lab_summary.json'), 'w'), ensure_ascii=False, indent=1)
    return summary


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--hist', required=True); ap.add_argument('--out', default='lab_out')
    ap.add_argument('--years', type=float, default=0, help='tumia miaka N ya mwisho tu (0 = yote)')
    ap.add_argument('--quick', action='store_true', help='mizunguko michache (kwa majaribio ya haraka)')
    ap.add_argument('--max-markets', type=int, default=0)
    a = ap.parse_args()
    df, X, Y, groups, played = prepare(a.hist, a.years)
    feat = [c for g in groups.values() for c in g]
    lg_codes = {l: i for i, l in enumerate(sorted(df.loc[played, 'league'].unique()))}
    F = X[feat].copy(); F['league_code'] = df['league'].map(lg_codes).astype('float32').values
    cols = feat + ['league_code']; XA = F.astype('float32').values
    cat_a = [c == 'league_code' for c in cols]
    log(f"\nNGAZI 1: kufundisha makadirio ya magoli/corners/kadi/mashuti (mechi {int(played.sum())}) ...")
    OUT = stage1_oof(XA, df, played, cat_a, quick=a.quick)
    names, NEWF = derive(OUT)
    XB = np.hstack([XA, NEWF]); cat_b = cat_a + [False] * len(names)
    log(f"Features za msingi {XA.shape[1]} + mpya {len(names)} = {XB.shape[1]} | muda {round(time.time() - T0)}s")
    # ukaguzi wa uaminifu wa makadirio (si kuvuja): uhusiano wa makadirio na matokeo halisi
    tg = stage1_targets(df)
    for k, nm in (('hg', 'x_hg'), ('ag', 'x_ag'), ('cor', 'x_cor'), ('yel', 'x_yel'), ('sot', 'x_sot')):
        e = NEWF[:, names.index(nm)]; ok = played & ~np.isnan(e) & ~np.isnan(tg[k])
        if ok.sum() > 100: log(f"  uhusiano wa makadirio na ukweli ({k}): {np.corrcoef(e[ok], tg[k][ok])[0, 1]:.3f} | wastani makadirio {e[ok].mean():.2f} vs halisi {tg[k][ok].mean():.2f}")
    markets = MK[:a.max_markets] if a.max_markets else MK
    R = holdout_compare(XA, XB, cat_a, cat_b, Y, df, played, markets, a.quick)
    report(R, a.out)


if __name__ == '__main__':
    main()
