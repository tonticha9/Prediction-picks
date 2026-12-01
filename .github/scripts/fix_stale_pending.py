"""
.github/scripts/fix_stale_pending.py  (Dec 1 2026)  -  H5

Inarekebisha picks za PENDING zilizokwama (ligi 12 tu). Hatua za usalama:
  - MOVE: mechi iliahirishwa. Dataset ina mechi ileile (timu zile zile, nyumbani/ugenini
    zile zile) tarehe ya BAADAE (siku 2 hadi 30). Tarehe ya rekodi inahamishwa kuwa tarehe
    halisi, kisha hourly_catchup inasettle kama kawaida.
  - VOID: majina ya timu yapo kwenye dataset, lakini mechi haipo kabisa (+/- siku 30) na
    imepita siku 30+ (imeachwa/haikuchezwa). Inawekwa VOID (haihesabiwi kwenye winrate).
  - Mengine hayaguswi: timu za ligi 5 (settle_new5 inasettle), majina yasiyojulikana, na
    mechi changa (chini ya siku 30) bila matokeo.
Kila hatua imechapishwa kwenye log. FIX_DRY_RUN=1 = inaonyesha tu, haiandiki.
"""
import os
import sys
from collections import defaultdict
from datetime import datetime, timedelta

import pandas as pd

sys.path.insert(0, os.getcwd())

MIN_AGE_DAYS = 2
MOVE_MAX_DAYS = 30
VOID_AFTER_DAYS = 30


def decide(d, home, away, today, league_of, ds_pairs, ds_teams):
    """Rudisha ('MOVE', tarehe_mpya) | ('VOID', None) | ('SKIP', sababu)."""
    if home not in league_of and away not in league_of:
        return 'SKIP', 'si ligi 12 (settle_new5)'
    later = sorted(x for x in ds_pairs.get((home, away), []) if 2 <= (x - d).days <= MOVE_MAX_DAYS)
    if later:
        return 'MOVE', later[0]
    near = [x for x in ds_pairs.get((home, away), []) if abs((x - d).days) <= MOVE_MAX_DAYS]
    if near:
        return 'SKIP', 'mechi ipo kwenye dataset karibu na tarehe (itasettlewa na hourly)'
    if home not in ds_teams or away not in ds_teams:
        return 'SKIP', 'jina la timu halimo kwenye dataset (tatizo la jina, si la kuvoidi)'
    if (today - d).days >= VOID_AFTER_DAYS:
        return 'VOID', None
    return 'SKIP', f'mechi haipo bado, subiri hadi siku {VOID_AFTER_DAYS}'


def apply(records, today, league_of, ds_pairs, ds_teams, dry=False):
    groups = defaultdict(list)
    for r in records:
        groups[(r.match_date.date(), r.home_team, r.away_team)].append(r)
    summary = defaultdict(lambda: [0, 0])
    for (d, h, a), rows in sorted(groups.items()):
        act, info = decide(d, h, a, today, league_of, ds_pairs, ds_teams)
        summary[act][0] += 1
        summary[act][1] += len(rows)
        if act == 'MOVE':
            print(f"  MOVE {d} {h} vs {a}: safu {len(rows)} -> tarehe {info}")
            if not dry:
                for r in rows:
                    r.match_date = datetime.combine(info, r.match_date.time())
        elif act == 'VOID':
            print(f"  VOID {d} {h} vs {a}: safu {len(rows)} (mechi haipo kwenye dataset siku {(today - d).days})")
            if not dry:
                for r in rows:
                    r.result = 'VOID'
                    if hasattr(r, 'settled_at'):
                        r.settled_at = datetime.utcnow()
        else:
            print(f"  SKIP {d} {h} vs {a}: safu {len(rows)} - {info}")
    return summary


def main():
    dry = os.environ.get('FIX_DRY_RUN', '0') == '1'
    csvs = [f for f in os.listdir('kaggle_dataset') if f.endswith('.csv')] if os.path.isdir('kaggle_dataset') else []
    if not csvs:
        print("::warning::fix_stale_pending: hakuna CSV kwenye kaggle_dataset/ - sikufanya kitu.")
        return
    if not os.environ.get('DATABASE_URL'):
        print("::warning::fix_stale_pending: DATABASE_URL haipo - sikufanya kitu.")
        return
    ds = pd.read_csv(os.path.join('kaggle_dataset', csvs[0]))
    ds['Date'] = pd.to_datetime(ds['Date'], format='mixed', errors='coerce')
    ds = ds.dropna(subset=['Date', 'HomeTeam', 'AwayTeam'])
    if len(ds) < 10000:
        print(f"::warning::fix_stale_pending: dataset ndogo ({len(ds)} safu) - sikufanya kitu (ulinzi).")
        return
    ds_pairs = defaultdict(list)
    for h, a, d in zip(ds['HomeTeam'], ds['AwayTeam'], ds['Date']):
        ds_pairs[(str(h), str(a))].append(d.date())
    ds_teams = set(map(str, ds['HomeTeam'])) | set(map(str, ds['AwayTeam']))
    league_of = {}
    if os.path.exists('data/team_league_map.csv'):
        tl = pd.read_csv('data/team_league_map.csv')
        league_of = dict(zip(tl['team'].astype(str), tl['league'].astype(str)))
    if not league_of:
        print("::warning::fix_stale_pending: team_league_map.csv haipo - sikufanya kitu.")
        return

    try:
        from app import app
        from models import db, PredictionRecord
        today = (datetime.utcnow() + timedelta(hours=3)).date()
        cutoff = datetime.utcnow() - timedelta(days=MIN_AGE_DAYS)
        with app.app_context():
            recs = PredictionRecord.query.filter(PredictionRecord.result == 'PENDING',
                                                 PredictionRecord.match_date < cutoff).all()
            print(f"fix_stale_pending: PENDING za zamani: safu {len(recs)}" + (" (DRY RUN)" if dry else ""))
            summary = apply(recs, today, league_of, ds_pairs, ds_teams, dry=dry)
            if not dry:
                db.session.commit()
            for k in ('MOVE', 'VOID', 'SKIP'):
                if k in summary:
                    print(f"  {k}: mechi {summary[k][0]}, safu {summary[k][1]}")
    except Exception as e:
        print(f"::warning::fix_stale_pending imeshindwa: {type(e).__name__}: {e}")


if __name__ == '__main__':
    main()