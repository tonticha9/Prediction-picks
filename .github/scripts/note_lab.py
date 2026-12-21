#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
note_lab.py  (NOTE-M1 Dec 19 2026, M2 Dec 22 2026)  -  MAABARA YA MODEL YA NOTE

Swali moja: je, kumfundisha model "jinsi mechi inavyochezwa" (makadirio ya magoli, corners, kadi na mashuti
yanayojifunzwa kutoka data) kunaboresha masoko 88 ya NOTE kuliko model ya sasa?

M2 (Dec 22): kipimo sasa kinafanyika kwenye MADIRISHA MAWILI YASIYOINGILIANA ya muda (mwaka wa mwisho na mwaka kabla yake).
Soko linachaguliwa kutumia model mpya TU kama limeboreka kwenye madirisha yote mawili; na 'ukweli wa uchaguzi' unapima kama
masoko yaliyochaguliwa kwa dirisha moja yanaendelea kuboreka kwenye dirisha jingine (kama sivyo, ni kelele). Matokeo: promote.json.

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


def window_compare(XA, XB, cat_a, cat_b, Y, df, played, markets, quick, w_start, w_end, label):
    """Linganisha model ya sasa na mpya kwa dirisha moja la mtihani [w_start, w_end); mafunzo = mechi zote za KABLA ya w_start."""
    dates = df['Date'].values; lgs = df['league'].values
    allp = np.where(played)[0]
    tra = allp[dates[allp] < w_start]; ho = allp[(dates[allp] >= w_start) & (dates[allp] < w_end)]
    if len(tra) < 1500 or len(ho) < 300:
        log(f"  {label}: data haitoshi (mafunzo {len(tra)}, mtihani {len(ho)}) - dirisha limerukwa")
        return pd.DataFrame()
    na = int(len(tra) * 0.8); fi, ci = tra[:na], tra[na:]
    log(f"Dirisha {label}: mafunzo {len(tra)}, mtihani {len(ho)} ({str(w_start)[:10]} hadi {str(w_end)[:10]}), masoko {len(markets)} | muda {round(time.time() - T0)}s")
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
            res[tag] = 100 * (1 - ll(p) / ll(base))
        if res is None: continue
        rows.append({'market': m, 'family': ne.family(m), 'n': int(ok.sum()), 'gain_sasa': res['sasa'], 'gain_mpya': res['mpya'],
                     'delta': res['mpya'] - res['sasa']})
        if k % 10 == 0: log(f"  {label}: masoko {k + 1}/{len(markets)} muda {round(time.time() - T0)}s")
    return pd.DataFrame(rows)


# ------------------------------------------------------------------ ripoti (M2)
def report(R1, R2, out):
    os.makedirs(out, exist_ok=True)
    if R1.empty or R2.empty:
        log("Madirisha mawili hayakukamilika: hakuna uamuzi."); return None
    R = R1.merge(R2, on=['market', 'family'], suffixes=('_1', '_2'))
    R['delta_mean'] = (R['delta_1'] + R['delta_2']) / 2
    R['consistent'] = (R['delta_1'] > 0) & (R['delta_2'] > 0)
    R = R.sort_values('delta_mean', ascending=False).reset_index(drop=True)
    R.to_csv(os.path.join(out, 'note_lab_markets.csv'), index=False)
    n = len(R); adopt = R[R['consistent']]['market'].tolist()
    # UKWEL WA UCHAGUZI: masoko yaliyoboreka kwenye dirisha moja (delta > 0.05), yanaendelea kuboreka kwenye jingine?
    sel12 = R[R['delta_1'] > 0.05]; sel21 = R[R['delta_2'] > 0.05]
    oos_2 = float(sel12['delta_2'].mean()) if len(sel12) else float('nan')
    oos_1 = float(sel21['delta_1'].mean()) if len(sel21) else float('nan')
    corr = float(np.corrcoef(R['delta_1'], R['delta_2'])[0, 1]) if n > 5 else float('nan')
    fam = R.groupby('family')[['delta_1', 'delta_2']].mean()
    fam['both'] = (fam['delta_1'] > 0) & (fam['delta_2'] > 0)
    log("\n" + "=" * 70)
    log(f"MATOKEO M2: masoko {n} | dirisha 1 (mwaka wa mwisho): wastani {R['delta_1'].mean():+.3f} | dirisha 2 (mwaka kabla): wastani {R['delta_2'].mean():+.3f}")
    log(f"Gain wastani: sasa {R['gain_sasa_1'].mean():.2f}% / {R['gain_sasa_2'].mean():.2f}%  ->  mpya {R['gain_mpya_1'].mean():.2f}% / {R['gain_mpya_2'].mean():.2f}%")
    log(f"Uhusiano wa tofauti kati ya madirisha mawili: {corr:+.2f}  (karibu 0 = tofauti ni kelele; juu = ni ya kweli)")
    log(f"Masoko yaliyoboreka kwenye madirisha YOTE MAWILI: {len(adopt)} kati ya {n}")
    log(f"UKWEL WA UCHAGUZI: yaliyochaguliwa kwa dirisha 1 -> dirisha 2: {oos_2:+.3f} pointi ({len(sel12)} masoko) | kinyume: {oos_1:+.3f} ({len(sel21)} masoko)")
    log("\nFAMILIA zilizoboreka kwenye madirisha yote mawili:")
    for f, r in fam[fam['both']].sort_values('delta_1', ascending=False).iterrows(): log(f"  {f:<28} {r['delta_1']:+.3f} / {r['delta_2']:+.3f}")
    log("\nMASOKO YANAYOPENDEKEZWA (yameboreka yote mawili, kwa wastani wa tofauti):")
    for r in R[R['consistent']].head(15).itertuples(): log(f"  {r.market:<34} {r.delta_1:+.2f} / {r.delta_2:+.2f}")
    real = (not np.isnan(oos_2) and not np.isnan(oos_1) and oos_2 > 0.05 and oos_1 > 0.05 and corr > 0.2 and len(adopt) >= 10)
    verdict = 'PANDISHA KWA MASOKO TEULE' if real else 'ACHA (uboreshaji si thabiti; baki na injini ya sasa)'
    log(f"\nHUKUMU M2: {verdict}")
    summary = {'markets': n, 'verdict': verdict, 'adopt': adopt if real else [], 'candidates': adopt, 'delta_window1': float(R['delta_1'].mean()),
               'delta_window2': float(R['delta_2'].mean()), 'delta_corr': corr, 'oos_w1_to_w2': oos_2, 'oos_w2_to_w1': oos_1,
               'seconds': round(time.time() - T0)}
    summary = {k: (None if isinstance(v, float) and np.isnan(v) else v) for k, v in summary.items()}
    json.dump(summary, open(os.path.join(out, 'promote.json'), 'w'), ensure_ascii=False, indent=1)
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
    tg = stage1_targets(df)
    for k, nm in (('hg', 'x_hg'), ('ag', 'x_ag'), ('cor', 'x_cor'), ('yel', 'x_yel'), ('sot', 'x_sot')):
        e = NEWF[:, names.index(nm)]; ok = played & ~np.isnan(e) & ~np.isnan(tg[k])
        if ok.sum() > 100: log(f"  uhusiano wa makadirio na ukweli ({k}): {np.corrcoef(e[ok], tg[k][ok])[0, 1]:.3f} | wastani makadirio {e[ok].mean():.2f} vs halisi {tg[k][ok].mean():.2f}")
    markets = MK[:a.max_markets] if a.max_markets else MK
    dates = df['Date'].values; last = dates[np.where(played)[0][-1]]; day = np.timedelta64(365, 'D')
    end1 = last + np.timedelta64(1, 'D')
    R1 = window_compare(XA, XB, cat_a, cat_b, Y, df, played, markets, a.quick, last - day, end1, 'D1')
    R2 = window_compare(XA, XB, cat_a, cat_b, Y, df, played, markets, a.quick, last - 2 * day, last - day, 'D2')
    report(R1, R2, a.out)


if __name__ == '__main__':
    main()
