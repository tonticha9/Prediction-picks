#!/usr/bin/env python3
"""
.github/scripts/db_backup.py  (HATUA 8)
Nakala ya data isiyoweza kujengwa upya: live_snapshot (takwimu za dakika kwa dakika) na hist_events.
SOMA TU: haiandiki wala kufuta chochote kwenye database.
Env: DATABASE_URL (lazima). HOURS (default 36; 0 = jedwali zima). OUT_DIR (default backup_out)
Matokeo: <jedwali>.csv.gz kwa kila jedwali + manifest.json kwenye OUT_DIR.
"""
import csv
import gzip
import json
import os
import sys
from datetime import datetime, timedelta

TABLES = {
    'live_snapshot': ['created', 'ev_key', 'bucket', 'home', 'away', 'league', 'minute', 'status', 'score_h', 'score_a', 'payload'],
    'hist_events': ['ev_key', 'league', 'match_date', 'home', 'away', 'score_h', 'score_a', 'ht_h', 'ht_a',
                    'goals_ok', 'cards_n', 'stats_n', 'payload', 'created'],
}


def get_engine():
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


def _dt(v):
    if v is None or isinstance(v, datetime):
        return v
    return datetime.fromisoformat(str(v))


def _cell(v):
    if v is None:
        return ''
    if isinstance(v, datetime):
        return v.isoformat(sep=' ')
    return v


def main():
    from sqlalchemy import inspect, text
    hours = float(os.environ.get('HOURS') or 36)
    out_dir = os.environ.get('OUT_DIR') or 'backup_out'
    os.makedirs(out_dir, exist_ok=True)
    eng = get_engine()
    insp = inspect(eng)
    now = datetime.utcnow()
    since = (now - timedelta(hours=hours)) if hours > 0 else None
    manifest = {'generated': now.strftime('%Y-%m-%d %H:%M:%S'), 'hours': hours, 'tables': {}}
    print('Nakala: %s | tarehe ya kuanzia: %s' % ('jedwali zima' if since is None else 'saa %g za mwisho' % hours, since or '-'))
    for t, cols in TABLES.items():
        if not insp.has_table(t):
            print('%s: jedwali halipo - nairuka' % t)
            manifest['tables'][t] = {'rows': 0, 'missing': True}
            continue
        base = 'SELECT %s FROM %s' % (', '.join(cols), t)
        path = os.path.join(out_dir, '%s.csv.gz' % t)
        n, last = 0, None
        ci = cols.index('created')
        with eng.connect() as cx:
            q = 'SELECT MIN(created), MAX(created) FROM %s' % t
            qp = {}
            if since is not None:
                q += ' WHERE created >= :s'
                qp['s'] = since
            lo, hi = cx.execute(text(q), qp).fetchone()
        lo, hi = _dt(lo), _dt(hi)
        if lo is not None and since is not None and lo < since:
            lo = since
        with gzip.open(path, 'wt', encoding='utf-8', newline='') as f:
            w = csv.writer(f)
            w.writerow(cols)
            cur = lo
            while cur is not None and hi is not None and cur <= hi:      # siku moja kwa wakati: kumbukumbu ndogo, hakuna cursor ya seva
                nxt = cur + timedelta(days=1)
                with eng.connect() as cx:
                    for row in cx.execute(text(base + ' WHERE created >= :a AND created < :b ORDER BY created'), {'a': cur, 'b': nxt}):
                        w.writerow([_cell(v) for v in row])
                        n += 1
                        last = row[ci]
                cur = nxt
        with eng.connect() as cx:
            total = cx.execute(text('SELECT COUNT(*) FROM %s' % t)).scalar()
        size = os.path.getsize(path)
        print('%s: safu %d zimenakiliwa (jumla kwenye jedwali: %s) | ya mwisho: %s | ukubwa %.1f MB' % (
            t, n, total, last, size / 1048576.0))
        if n == 0:
            print('  ONYO: hakuna safu kwenye kipindi hiki (inawezekana hakuna mechi zilizokusanywa).')
        manifest['tables'][t] = {'rows': n, 'total_in_table': int(total or 0), 'last_created': str(last) if last else None,
                                 'bytes': size}
    # Ukubwa wa database nzima (Supabase ya bure: 500 MB). Onyo likizidi 350 MB, kosa likizidi 450 MB.
    try:
        with eng.connect() as cx:
            if 'postgres' in str(eng.dialect.name).lower():
                db_mb = float(cx.execute(text('SELECT pg_database_size(current_database())')).scalar() or 0) / 1048576.0
                big = cx.execute(text(
                    "SELECT relname, pg_total_relation_size(c.oid) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE c.relkind = 'r' AND n.nspname = 'public' ORDER BY 2 DESC LIMIT 5")).fetchall()
                manifest['db_size_mb'] = round(db_mb, 1)
                print('Ukubwa wa database: %.1f MB (kikomo 500 MB). Jedwali kubwa zaidi: %s' % (
                    db_mb, ', '.join('%s %.1f MB' % (r[0], (r[1] or 0) / 1048576.0) for r in big)))
                if db_mb > 450:
                    print('::error::Database imekaribia kikomo (%.0f MB kati ya 500). Punguza data sasa.' % db_mb)
                elif db_mb > 350:
                    print('::warning::Database ni %.0f MB (kikomo 500 MB). Fuatilia au punguza LIVE_MAX_MB.' % db_mb)
    except Exception as e:
        print('Kupima ukubwa wa database kumeshindwa: %s: %s' % (type(e).__name__, e))
    with open(os.path.join(out_dir, 'manifest.json'), 'w', encoding='utf-8') as f:
        json.dump(manifest, f, indent=1)
    print('Imekamilika. Faili ziko kwenye %s/' % out_dir)


if __name__ == '__main__':
    main()