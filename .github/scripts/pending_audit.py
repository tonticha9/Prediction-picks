"""
.github/scripts/pending_audit.py  (Dec 1 2026)

Uchunguzi wa mara moja: picks za PENDING zilizopita muda lakini hazikupatikana
kwenye dataset. Haibadilishi chochote kwenye database. Inapanga kwa mechi (si
kwa soko) na kusema sababu inayowezekana:
  A = timu hazimo kwenye ligi 12 (huenda ligi 5 mpya, ambazo settle_new5.py inasettle)
  B = mechi ipo kwenye dataset lakini TAREHE tofauti (iliahirishwa/ilihamishwa)
  C = jina la timu linafanana na jina lingine kwenye dataset (tatizo la jina)
  D = ligi 12 lakini mechi haipo kabisa kwenye dataset (haikuchezwa / imeahirishwa)
"""
import os
import sys
import difflib
from collections import defaultdict
from datetime import datetime, timedelta

import pandas as pd

sys.path.insert(0, os.getcwd())

MIN_AGE_DAYS = 2
WINDOW_DAYS = 30


def classify(groups, league_of, ds_pairs, ds_teams):
    """groups: {(date, home, away): n_markets}. Rudisha {(date,home,away): (kundi, maelezo)}."""
    out = {}
    for (d, home, away), n in groups.items():
        if home not in league_of and away not in league_of:
            out[(d, home, away)] = ('A', 'timu hazimo kwenye ligi 12 (huenda ligi 5 mpya)')
            continue
        near = [dd for dd in ds_pairs.get((home, away), []) if abs((dd - d).days) <= WINDOW_DAYS]
        if near:
            near.sort(key=lambda x: abs((x - d).days))
            out[(d, home, away)] = ('B', f"dataset ina mechi hii tarehe {near[0]} (siku {abs((near[0]-d).days)} tofauti)")
            continue
        sugg = []
        for t in (home, away):
            if t not in ds_teams:
                m = difflib.get_close_matches(t, list(ds_teams), n=2, cutoff=0.6)
                sugg.append(f"{t} -> {m if m else 'hakuna jina linalofanana'}")
        if sugg:
            out[(d, home, away)] = ('C', 'jina halimo kwenye dataset: ' + '; '.join(sugg))
        else:
            out[(d, home, away)] = ('D', 'majina yapo, lakini mechi haipo kwenye dataset (imeahirishwa/haikuchezwa?)')
    return out


def main():
    csvs = [f for f in os.listdir('kaggle_dataset') if f.endswith('.csv')] if os.path.isdir('kaggle_dataset') else []
    if not csvs:
        print("::error::Hakuna CSV kwenye kaggle_dataset/")
        sys.exit(1)
    ds = pd.read_csv(os.path.join('kaggle_dataset', csvs[0]))
    ds['Date'] = pd.to_datetime(ds['Date'], format='mixed', errors='coerce')
    ds = ds.dropna(subset=['Date', 'HomeTeam', 'AwayTeam'])
    ds_pairs = defaultdict(list)
    for h, a, d in zip(ds['HomeTeam'], ds['AwayTeam'], ds['Date']):
        ds_pairs[(str(h), str(a))].append(d.date())
    ds_teams = set(map(str, ds['HomeTeam'])) | set(map(str, ds['AwayTeam']))

    league_of = {}
    if os.path.exists('data/team_league_map.csv'):
        tl = pd.read_csv('data/team_league_map.csv')
        league_of = dict(zip(tl['team'].astype(str), tl['league'].astype(str)))

    from app import app
    from models import PredictionRecord
    cutoff = datetime.utcnow() - timedelta(days=MIN_AGE_DAYS)
    groups = defaultdict(int)
    with app.app_context():
        for r in PredictionRecord.query.filter(PredictionRecord.result == 'PENDING',
                                               PredictionRecord.match_date < cutoff).all():
            groups[(r.match_date.date(), r.home_team, r.away_team)] += 1

    res = classify(groups, league_of, ds_pairs, ds_teams)
    total_rows = sum(groups.values())
    print(f"PENDING zilizopita siku {MIN_AGE_DAYS}+: safu {total_rows}, mechi {len(groups)}")
    by_cat = defaultdict(lambda: [0, 0])
    for k, (c, _) in res.items():
        by_cat[c][0] += 1
        by_cat[c][1] += groups[k]
    names = {'A': 'ligi nje ya 12', 'B': 'tarehe tofauti', 'C': 'tatizo la jina', 'D': 'haipo kwenye dataset'}
    for c in 'ABCD':
        if c in by_cat:
            print(f"  {c} ({names[c]}): mechi {by_cat[c][0]}, safu {by_cat[c][1]}")
    for c in 'ABCD':
        items = sorted([(k, v) for k, v in res.items() if v[0] == c], key=lambda x: x[0][0])
        if not items:
            continue
        print(f"\n=== Kundi {c}: {names[c]} (mechi {len(items)}) ===")
        for (d, h, a), (_, why) in items[:25]:
            print(f"  {d} {h} vs {a} [{groups[(d, h, a)]} soko] - {why}")
        if len(items) > 25:
            print(f"  ... na mechi {len(items) - 25} zaidi")


if __name__ == '__main__':
    main()