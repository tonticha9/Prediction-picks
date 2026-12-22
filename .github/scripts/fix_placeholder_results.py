#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
.github/scripts/fix_placeholder_results.py   (hatua 3c-1c, Dec 22 2026)

TATIZO: dataset historical-complete-no-gap ina mechi (mf. Sept 16-20, 2026) zenye matokeo BANDIA: FTR tupu na magoli
yamejazwa 1-1. Job A (hourly_catchup) huchukua mechi za siku 7 za nyuma tu na huondoa mechi zilizopo tayari kwa ufunguo
(tarehe|nyumbani|ugenini), kwa hiyo mechi hizi hazijawahi kusahihishwa. Dataset hiyo hiyo inalisha model kuu na NOTE.

KAZI: inatafuta mechi za zamani zenye FTR tupu, inachukua matokeo halisi kutoka AllSportsAPI (kwa kutumia kazi zilezile
za hourly_catchup.py, kwa hiyo majina rasmi ya timu ni yaleyale), na kusahihisha safu hizo tu. Mechi zisizopatikana
zinaripotiwa; kwa chaguo UNRESOLVED=drop zinaondolewa kwenye dataset (kwa chaguo-msingi zinabaki 'keep').
Haigusi safu nyingine yoyote (odds za fdo_* zinabaki). DRY_RUN=yes (chaguo-msingi) = hakuna kinachopakiwa Kaggle.

Env: DRY_RUN (yes/no), UNRESOLVED (keep/drop), GRACE_DAYS (chaguo-msingi 2)
"""
import os
import sys
import json
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd

KEEP_COLS = {'Date', 'HomeTeam', 'AwayTeam', 'league'}   # hazibadilishwi kamwe wakati wa kusahihisha
WINDOW_DAYS = 30


def log(msg):
    print(msg, flush=True)


def find_placeholders(df, today, grace_days=2):
    """Safu za mechi za zamani (zaidi ya grace_days) zisizo na FTR."""
    old = df['Date'] < pd.Timestamp(today - timedelta(days=grace_days))
    return df.index[old & df['FTR'].isna()]


def repair(df, df_new, keyfn, today, mode='keep', grace_days=2):
    """Sahihisha safu za placeholder kutoka df_new (mechi zilizokwisha kutoka API).
    Inarudisha (df, resolved_idx, unresolved_idx). Safu nyingine hazibadilishwi."""
    df = df.copy()
    idx = list(find_placeholders(df, today, grace_days))
    if not idx:
        return df, [], []
    ph_keys = list(keyfn(df.loc[idx]))
    new_keys = list(keyfn(df_new)) if len(df_new) else []
    by_key = {}
    by_teams = {}
    for j, k in zip(df_new.index, new_keys):
        by_key.setdefault(k, j)
        d, h, a = k.split('|', 2)
        by_teams.setdefault((h, a), []).append((pd.Timestamp(d), j))
    resolved, unresolved = [], []
    for i, k in zip(idx, ph_keys):
        j = by_key.get(k)
        if j is None:   # tofauti ya tarehe ya siku 1 (saa za maeneo)
            d, h, a = k.split('|', 2)
            for dd, jj in by_teams.get((h, a), []):
                if abs((dd - pd.Timestamp(d)).days) <= 1:
                    j = jj
                    break
        if j is None:
            unresolved.append(i)
            continue
        row = df_new.loc[j]
        for c in df_new.columns:
            if c in KEEP_COLS or c not in df.columns:
                continue
            v = row[c]
            if pd.notna(v):
                df.at[i, c] = v
        resolved.append(i)
    if mode == 'drop' and unresolved:
        df = df.drop(index=unresolved)
    return df, resolved, unresolved


def fetch_results(hc, d_from, d_to):
    """Matokeo yaliyokwisha kwa madirisha ya siku 30 (ili ombi lisiwe kubwa mno)."""
    frames, failed_all = [], []
    cur = d_from
    while cur <= d_to:
        end = min(cur + timedelta(days=WINDOW_DAYS - 1), d_to)
        log(f"   🔍 API: {cur} hadi {end}")
        df_new, failed = hc.fetch_recent_results(cur.isoformat(), end.isoformat())
        if len(df_new):
            frames.append(df_new)
        failed_all.extend(failed)
        cur = end + timedelta(days=1)
    out = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    return out, sorted(set(failed_all))


def main():
    dry = (os.environ.get('DRY_RUN') or 'yes').strip().lower() in ('yes', 'true', '1')
    mode = (os.environ.get('UNRESOLVED') or 'keep').strip().lower()
    mode = 'drop' if mode == 'drop' else 'keep'
    grace = int(os.environ.get('GRACE_DAYS') or 2)
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import hourly_catchup as hc     # kazi zilezile: API, majina rasmi, kaggle

    log(f"🔧 3c-1c: DRY_RUN={dry} | zisizopatikana={mode} | grace={grace} siku")
    hc.download_dataset()
    csv_path = os.path.join('kaggle_dataset', hc.DATASET_CSV)
    df = pd.read_csv(csv_path)
    df['Date'] = pd.to_datetime(df['Date'], format='mixed')
    log(f"   Dataset: {len(df):,} mechi")
    if len(df) < hc.MIN_ROWS:
        log(f"::error::Dataset ina mechi {len(df):,} tu (chini ya {hc.MIN_ROWS:,}). Nasimama.")
        sys.exit(1)

    today = date.today()
    idx = find_placeholders(df, today, grace)
    log(f"   Mechi za zamani zisizo na FTR: {len(idx)}")
    if len(idx) == 0:
        log("✅ Hakuna cha kusahihisha.")
        return
    ph = df.loc[idx]
    log("   Kwa ligi: " + ", ".join(f"{k}={v}" for k, v in ph['league'].value_counts().items()))
    log(f"   Tarehe: {ph['Date'].min().date()} hadi {ph['Date'].max().date()}")

    d_from = ph['Date'].min().date() - timedelta(days=1)
    d_to = min(ph['Date'].max().date() + timedelta(days=1), today)
    df_new, failed = fetch_results(hc, d_from, d_to)
    log(f"   Mechi zilizokwisha kutoka API: {len(df_new)}")
    if failed:
        log(f"::warning::API ilishindwa kwa ligi: {', '.join(failed)} (mechi zao zinaweza kubaki zisizopatikana)")

    df_fixed, resolved, unresolved = repair(df, df_new, hc.canon_keys, today, mode, grace)
    log(f"\n✅ Zimesahihishwa: {len(resolved)} | ❌ Hazikupatikana: {len(unresolved)}")
    for i in resolved[:60]:
        r = df_fixed.loc[i]
        log(f"   ✔ {r['Date'].date()} {r['league']:<4} {r['HomeTeam']} {int(r['FTHG'])}-{int(r['FTAG'])} {r['AwayTeam']} ({r['FTR']})")
    for i in unresolved[:60]:
        r = df.loc[i]
        log(f"   ✖ {r['Date'].date()} {r['league']:<4} {r['HomeTeam']} - {r['AwayTeam']}  (haijapatikana kama imekwisha)")
    if mode == 'drop' and unresolved:
        log(f"   ⚠️ UNRESOLVED=drop: mechi {len(unresolved)} zitaondolewa kwenye dataset.")

    changed = bool(resolved) or (mode == 'drop' and bool(unresolved))
    if not changed:
        log("ℹ️ Hakuna mabadiliko ya kuhifadhi.")
        return
    if dry:
        log("\nℹ️ DRY_RUN=yes: hakuna kilichopakiwa Kaggle. Endesha tena na dry_run=no ukiridhika.")
        return
    if len(df_fixed) < hc.MIN_ROWS:
        log("::error::Matokeo yangekuwa na mechi chache mno; nasimama.")
        sys.exit(1)

    df_fixed = df_fixed.sort_values('Date').reset_index(drop=True)
    df_fixed.to_csv(csv_path, index=False)
    log(f"💾 CSV imehifadhiwa: {len(df_fixed):,} mechi")
    with open(os.path.join('kaggle_dataset', 'dataset-metadata.json'), 'w') as f:
        json.dump({"title": "historical-complete-no-gap", "id": hc.KAGGLE_DATASET,
                   "licenses": [{"name": "CC0-1.0"}]}, f)
    msg = f"Fix placeholder results {datetime.utcnow().isoformat()} (+{len(resolved)} zimesahihishwa, -{len(unresolved) if mode == 'drop' else 0} zimeondolewa)"
    out = hc.run_kaggle_cmd(['datasets', 'version', '-p', 'kaggle_dataset', '-m', msg], fatal=False)
    if out is None:
        log("::error::Upload ya dataset imeshindwa.")
        sys.exit(1)
    log("🎉 Dataset imesasishwa. NOTE Engine na model kuu zitatumia toleo jipya kwenye mzunguko unaofuata.")


if __name__ == '__main__':
    main()
