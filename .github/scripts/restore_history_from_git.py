"""
.github/scripts/restore_notes_from_git.py

Inarudisha NOTE za mechi za nyuma kwenye jedwali match_note kutoka git history ya
data/notes.json. Inaendeshwa pamoja na "Restore History From Git" (database ikiisha/ikibadilishwa).

Kanuni: kwa kila mechi (ufunguo 'YYYY-MM-DD|Home|Away'), inachukua toleo la MWISHO la NOTE
kutoka commit ambayo tarehe yake (EAT) si baada ya siku ya mechi, yaani NOTE ya kabla ya mechi.
Haiandiki juu ya NOTE zilizopo (on conflict do nothing). Salama kurudia.

Env: DATABASE_URL (lazima isipokuwa DRY_RUN), DAYS (default 30), DRY_RUN (yes/no)
"""
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone

T0 = time.time()
EAT = timedelta(hours=3)
DAYS = int(os.environ.get('DAYS') or 30)
DRY = (os.environ.get('DRY_RUN') or 'no').strip().lower() in ('yes', 'true', '1')
DB_URL = (os.environ.get('DATABASE_URL') or '').strip()
GIT_TIMEOUT = 180
CHUNK = 200
NOTES_PATH = 'data/notes.json'


def log(msg):
    print(f"[{time.time() - T0:7.1f}s] {msg}", flush=True)


def run_git(args):
    try:
        r = subprocess.run(['git'] + args, capture_output=True, timeout=GIT_TIMEOUT)
        return r.returncode, r.stdout
    except subprocess.TimeoutExpired:
        log(f"   ⚠️ git {' '.join(args[:2])} imezidi {GIT_TIMEOUT}s - naruka")
        return 1, b''


def list_commits(path, since_iso):
    code, out = run_git(['log', f'--since={since_iso}', '--format=%H|%cI', '--', path])
    if code != 0:
        return []
    rows = []
    for line in out.decode('utf-8', 'ignore').splitlines():
        if '|' not in line:
            continue
        sha, ts = line.split('|', 1)
        try:
            t = datetime.fromisoformat(ts.strip()).astimezone(timezone.utc)
        except Exception:
            continue
        rows.append((sha.strip(), t))
    rows.sort(key=lambda x: x[1])
    return rows


def notes_at(sha):
    code, out = run_git(['show', f'{sha}:{NOTES_PATH}'])
    if code != 0 or not out.strip():
        return {}
    try:
        return json.loads(out.decode('utf-8')).get('notes', {}) or {}
    except Exception as e:
        log(f"   ⚠️ notes.json@{sha[:7]} haisomeki ({e})")
        return {}


def collect(first_day, today, since_iso):
    """Rudisha {ufunguo: note} - toleo la mwisho la kabla ya mechi."""
    latest = {}
    commits = list_commits(NOTES_PATH, since_iso)
    log(f"   Commits za {NOTES_PATH}: {len(commits)}")
    for sha, t in commits:
        commit_day = (t + EAT).date().isoformat()
        for key, note in notes_at(sha).items():
            day = key[:10]
            if first_day.isoformat() <= day <= today.isoformat() and commit_day <= day:
                latest[key] = note
    return latest


def main():
    now_utc = datetime.now(timezone.utc)
    today = (now_utc + EAT).date()
    first_day = today - timedelta(days=DAYS - 1)
    # NOTE za mechi huandikwa wiki kadhaa kabla ya mechi: tazama commits za nyuma zaidi
    since = (now_utc - timedelta(days=DAYS + 45)).strftime('%Y-%m-%dT%H:%M:%SZ')
    log(f"📅 Leo (EAT): {today} | NOTE za mechi {first_day} hadi {today} | DRY_RUN={DRY}")

    latest = collect(first_day, today, since)
    log(f"📦 NOTE za kurudisha: {len(latest):,}")
    if not latest:
        log("ℹ️ Hakuna NOTE za kipindi hiki kwenye git history.")
        return
    if DRY:
        for k in sorted(latest)[:5]:
            log(f"   mfano: {k}")
        log("ℹ️ DRY_RUN=yes - hakuna kilichoandikwa kwenye database.")
        return
    if not DB_URL:
        log("❌ DATABASE_URL haipo (angalia GitHub Secrets).")
        sys.exit(1)

    from sqlalchemy import MetaData, Table, create_engine, inspect, text
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    url = DB_URL
    if url.startswith('postgres://'):
        url = 'postgresql+psycopg2://' + url[len('postgres://'):]
    elif url.startswith('postgresql://'):
        url = 'postgresql+psycopg2://' + url[len('postgresql://'):]
    engine = create_engine(url, pool_pre_ping=True, connect_args={'connect_timeout': 30})
    if 'match_note' not in set(inspect(engine).get_table_names()):
        log("❌ Jedwali 'match_note' halipo. Fungua app (Render) mara moja ili litengenezwe, kisha endesha tena.")
        sys.exit(1)
    table = Table('match_note', MetaData(), autoload_with=engine)
    with engine.connect() as conn:
        before = conn.execute(text('SELECT COUNT(*) FROM match_note')).scalar()
    log(f"   match_note kabla: {before:,}")

    now = datetime.utcnow()
    recs = [{'note_key': k, 'data': json.dumps(v, ensure_ascii=False), 'updated_at': now}
            for k, v in sorted(latest.items())]
    for i in range(0, len(recs), CHUNK):
        with engine.begin() as conn:
            conn.execute(pg_insert(table).on_conflict_do_nothing(index_elements=['note_key']),
                         recs[i:i + CHUNK])
    with engine.connect() as conn:
        after = conn.execute(text('SELECT COUNT(*) FROM match_note')).scalar()
    log(f"✅ match_note: {before:,} -> {after:,}  (+{after - before:,})")


if __name__ == '__main__':
    main()
