#!/usr/bin/env python3
"""
.github/scripts/db_restore.py  (HATUA 8)
Inarudisha nakala ya db_backup.py kwenye database. SALAMA: inaongeza safu zinazokosekana tu
(ON CONFLICT DO NOTHING); haifuti wala kubadilisha safu zilizopo. Inaweza kurudiwa bila kuongeza nakala.
Env: DATABASE_URL (lazima). IN_DIR (default backup_in). DRY_RUN (default 1 = hesabu tu, 0 = andika)
"""
import csv
import gzip
import os
import sys
from datetime import datetime

csv.field_size_limit(sys.maxsize)

SPEC = {
    'live_snapshot': {
        'cols': ['created', 'ev_key', 'bucket', 'home', 'away', 'league', 'minute', 'status', 'score_h', 'score_a', 'payload'],
        'ints': {'bucket', 'minute', 'score_h', 'score_a'}, 'dts': {'created'}, 'key': 'ev_key, bucket',
    },
    'hist_events': {
        'cols': ['ev_key', 'league', 'match_date', 'home', 'away', 'score_h', 'score_a', 'ht_h', 'ht_a',
                 'goals_ok', 'cards_n', 'stats_n', 'payload', 'created'],
        'ints': {'score_h', 'score_a', 'ht_h', 'ht_a', 'goals_ok', 'cards_n', 'stats_n'}, 'dts': {'created'}, 'key': 'ev_key',
    },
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


def ensure_tables(cx, pg):
    from sqlalchemy import text
    idt = 'BIGSERIAL PRIMARY KEY' if pg else 'INTEGER PRIMARY KEY AUTOINCREMENT'
    cx.execute(text(
        'CREATE TABLE IF NOT EXISTS live_snapshot (id %s, created TIMESTAMP NOT NULL, ev_key VARCHAR(80) NOT NULL, '
        'bucket INTEGER NOT NULL, home VARCHAR(120), away VARCHAR(120), league VARCHAR(120), minute INTEGER, '
        'status VARCHAR(40), score_h INTEGER, score_a INTEGER, payload TEXT)' % idt))
    cx.execute(text('CREATE UNIQUE INDEX IF NOT EXISTS uq_live_snapshot ON live_snapshot (ev_key, bucket)'))
    cx.execute(text('CREATE INDEX IF NOT EXISTS ix_live_snapshot_created ON live_snapshot (created)'))
    cx.execute(text(
        'CREATE TABLE IF NOT EXISTS hist_events (id %s, ev_key VARCHAR(80) NOT NULL, league VARCHAR(20), '
        'match_date VARCHAR(10), home VARCHAR(120), away VARCHAR(120), score_h INTEGER, score_a INTEGER, '
        'ht_h INTEGER, ht_a INTEGER, goals_ok INTEGER, cards_n INTEGER, stats_n INTEGER, payload TEXT, '
        'created TIMESTAMP NOT NULL)' % idt))
    cx.execute(text('CREATE UNIQUE INDEX IF NOT EXISTS uq_hist_events ON hist_events (ev_key)'))
    cx.execute(text('CREATE INDEX IF NOT EXISTS ix_hist_events_date ON hist_events (match_date)'))


def _conv(col, v, spec):
    if v == '' or v is None:
        return None
    if col in spec['ints']:
        return int(float(v))
    if col in spec['dts']:
        return datetime.fromisoformat(v)
    return v


def find_files(root, name):
    out = []
    for d, _dirs, files in os.walk(root):
        if name in files:
            out.append(os.path.join(d, name))
    return sorted(out)


def main():
    from sqlalchemy import text
    in_dir = os.environ.get('IN_DIR') or 'backup_in'
    dry = os.environ.get('DRY_RUN', '1') != '0'
    eng = get_engine()
    pg = 'postgres' in eng.dialect.name
    print('Hali: %s | chanzo: %s' % ('JARIBIO (haiandiki)' if dry else 'KUANDIKA', in_dir))
    if not dry:
        with eng.begin() as cx:
            ensure_tables(cx, pg)
    for t, spec in SPEC.items():
        files = find_files(in_dir, '%s.csv.gz' % t)
        if not files:
            print('%s: faili halipo kwenye nakala - nairuka' % t)
            continue
        cols = spec['cols']
        ins = ('INSERT INTO %s (%s) VALUES (%s) ON CONFLICT (%s) DO NOTHING'
               % (t, ', '.join(cols), ', '.join(':' + c for c in cols), spec['key']))
        read = bad = 0
        before = None
        if not dry:
            with eng.connect() as cx:
                before = cx.execute(text('SELECT COUNT(*) FROM %s' % t)).scalar()
        batch = []
        for fp in files:
            with gzip.open(fp, 'rt', encoding='utf-8', newline='') as f:
                for r in csv.DictReader(f):
                    try:
                        batch.append({c: _conv(c, r.get(c), spec) for c in cols})
                    except Exception:
                        bad += 1
                        continue
                    read += 1
                    if not dry and len(batch) >= 500:
                        with eng.begin() as cx:
                            cx.execute(text(ins), batch)
                        batch = []
        if not dry and batch:
            with eng.begin() as cx:
                cx.execute(text(ins), batch)
        if dry:
            print('%s: safu %d zimesomwa kutoka faili %d (mbovu %d) - hakuna kilichoandikwa' % (t, read, len(files), bad))
        else:
            with eng.connect() as cx:
                after = cx.execute(text('SELECT COUNT(*) FROM %s' % t)).scalar()
            print('%s: safu %d zimesomwa (mbovu %d) | mpya zilizoongezwa %d | jumla sasa %s' % (t, read, bad, after - before, after))


if __name__ == '__main__':
    main()