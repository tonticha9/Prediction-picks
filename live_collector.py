"""
live_collector.py: plugin (v1, Dec 2 2026) - HATUA L2: kukusanya data ya LIVE ya mechi zetu kwenye database.

Kwa nini: live prediction (L3-L5) inahitaji historia ya mechi zilizochezwa live (dakika, goli, kadi, shots, corners, lineups ...).
Hatuna historia hiyo, kwa hiyo tunaanza kuikusanya sasa, kiotomatiki, bila wewe kugusa chochote.

Jinsi inavyofanya kazi:
  - Jedwali jipya live_snapshot (linatengenezwa lenyewe): picha moja ya mechi kila dakika 2 (LIVE_COLLECT_EVERY), picha ya HT, na picha ya
    mwisho (FT). Kila picha ina dakika, matokeo na JIBU KAMILI la API la mechi hiyo (limebanwa kwa zlib+base64), kwa hiyo hatupotezi field yoyote
    (statistics, cards, lineups ... chochote API inachotoa).
  - Zinakusanywa mechi ZILIZO KWENYE PICKS ZETU TU (majina yanalinganishwa kama live_scores). LIVE_COLLECT_ALL=1 inakusanya mechi zote za API.
  - Hakuna simu ya ziada kwa API: plugin inashikilia jibu la live_scores.fetch_live (cache ya sekunde 60, kikomo cha simu cha live_scores kinabaki).
    Mtu akiwa hajafungua app, kitanzi cha nyuma (thread) kinaita fetch_live kila dakika 1 TU wakati mechi yetu ipo kwenye muda wake
    (dakika 10 kabla ya kuanza hadi saa 3:45 baada); nje ya muda huo kinaangalia kila dakika 2 bila kupiga API.
  - Picha zaidi ya LIVE_KEEP_DAYS (180) zinafutwa zenyewe kila siku.
  - Admin: /admin/live-data (idadi ya picha, mechi za siku 2 zilizopita, hali ya kitanzi).
  - Kaggle (L5, baadaye): GET /api/internal/live-snapshots?after_id=0&limit=2000 na header X-Kaggle-Token (Render env KAGGLE_LINK_TOKEN, ileile ya admin_api_key).
Render env: LIVE_COLLECT_OFF=1 inazima kabisa; LIVE_COLLECT_THREAD=0 inazima kitanzi cha nyuma (picha zinachukuliwa tu mtu anapofungua app);
            LIVE_COLLECT_EVERY (dakika, 2); LIVE_KEEP_DAYS (180).
Inategemea plugin live_scores (iwe kabla yake kwenye PLUGINS). Kosa lolote halivunji app.
SQL ni ya kawaida (inafanya kazi Postgres/Neon na SQLite); haihitaji requests.
"""
import base64
import hmac
import json
import os
import re
import threading
import time
import zlib
from datetime import datetime, timedelta

from flask import has_app_context, jsonify, request
from sqlalchemy import text

from models import db

TOKEN_ENV = 'KAGGLE_LINK_TOKEN'
MAX_FAILS = 8
BLOCK_SECONDS = 900
MAX_PAYLOAD = 60000
FINISHED = ('finished', 'after pen.', 'after extra time', 'ft', 'aet')

_APP = None
_NS = {}
_LS = None
_FAILS = {}
_SEEN = set()
_IDX = {'t': 0.0, 'pairs': [], 'cache': {}}
_STAT = {'thread': False, 'last_poll': '', 'last_store': '', 'stored': 0, 'err': ''}


def _env_i(name, default):
    try:
        return int(float(os.environ.get(name, default)))
    except Exception:
        return int(default)


def _now_eat():
    try:
        return _NS['now_eat']()
    except Exception:
        return datetime.utcnow() + timedelta(hours=3)


def _in_ctx(fn):
    if has_app_context():
        return fn()
    with _APP.app_context():
        return fn()


# ----------------------------------------------------------------
# Jedwali
# ----------------------------------------------------------------
def _ensure_table():
    pg = 'postgres' in str(db.engine.dialect.name).lower()
    idt = 'BIGSERIAL PRIMARY KEY' if pg else 'INTEGER PRIMARY KEY AUTOINCREMENT'
    db.session.execute(text(
        'CREATE TABLE IF NOT EXISTS live_snapshot (id %s, created TIMESTAMP NOT NULL, ev_key VARCHAR(80) NOT NULL, '
        'bucket INTEGER NOT NULL, home VARCHAR(120), away VARCHAR(120), league VARCHAR(120), minute INTEGER, '
        'status VARCHAR(40), score_h INTEGER, score_a INTEGER, payload TEXT)' % idt))
    db.session.execute(text('CREATE UNIQUE INDEX IF NOT EXISTS uq_live_snapshot ON live_snapshot (ev_key, bucket)'))
    db.session.execute(text('CREATE INDEX IF NOT EXISTS ix_live_snapshot_created ON live_snapshot (created)'))
    db.session.commit()


INSERT_SQL = ('INSERT INTO live_snapshot (created, ev_key, bucket, home, away, league, minute, status, score_h, score_a, payload) '
              'VALUES (:created, :ev_key, :bucket, :home, :away, :league, :minute, :status, :score_h, :score_a, :payload) '
              'ON CONFLICT (ev_key, bucket) DO NOTHING')


def _pack(ev):
    raw = json.dumps(ev, ensure_ascii=False, separators=(',', ':'), default=str)
    b = base64.b64encode(zlib.compress(raw.encode('utf-8'), 6)).decode('ascii')
    return b if len(b) <= MAX_PAYLOAD else ''


def unpack(payload):
    """Kwa Kaggle/majaribio: payload -> dict ya tukio la API."""
    return json.loads(zlib.decompress(base64.b64decode(payload)).decode('utf-8')) if payload else {}


# ----------------------------------------------------------------
# Mechi zetu (picks) na ulinganisho wa majina
# ----------------------------------------------------------------
def _pairs():
    now = time.time()
    if now - _IDX['t'] < 300 and _IDX['t'] > 0:
        return _IDX['pairs']
    try:
        df = _NS['get_data']()['predictions']
        eat = _now_eat()
        lo, hi = eat - timedelta(hours=36), eat + timedelta(hours=30)
        sub = df[(df['match_date'] >= lo) & (df['match_date'] <= hi)][['HomeTeam', 'AwayTeam', 'match_date']].drop_duplicates()
        pairs = [(_LS.team_key(h), _LS.team_key(a), d.to_pydatetime() if hasattr(d, 'to_pydatetime') else d)
                 for h, a, d in zip(sub['HomeTeam'], sub['AwayTeam'], sub['match_date'])]
        _IDX.update(t=now, pairs=pairs, cache={})
    except Exception as e:
        print(f'[live_collector] orodha ya mechi imeshindwa: {type(e).__name__}: {e}')
        _IDX['t'] = now - 240          # jaribu tena baada ya dakika 1
    return _IDX['pairs']


def _is_ours(hk, ak):
    pairs = _pairs()
    ck = (hk, ak)
    if ck in _IDX['cache']:
        return _IDX['cache'][ck]
    hit = False
    for ph, pa, _ko in pairs:
        if (ph == hk and pa == ak) or (_LS._same(hk, ph) and _LS._same(ak, pa)):
            hit = True
            break
    _IDX['cache'][ck] = hit
    return hit


def _need_poll():
    """Je, kuna mechi yetu ndani ya muda wake (dakika 10 kabla ya kuanza hadi saa 3:45 baada)?"""
    eat = _now_eat()
    for _h, _a, ko in _pairs():
        try:
            if ko - timedelta(minutes=10) <= eat <= ko + timedelta(minutes=225):
                return True
        except Exception:
            continue
    return False


# ----------------------------------------------------------------
# Kuhifadhi picha
# ----------------------------------------------------------------
def _classify(ev):
    """-> (st, minute, bucket) ; st = 'live'|'ht'|'ft' au None kama hatuhifadhi."""
    status = str(ev.get('event_status') or '').strip()
    low = status.lower()
    live = str(ev.get('event_live') or '0').strip() == '1'
    every = max(1, _env_i('LIVE_COLLECT_EVERY', 2))
    if live:
        if 'half' in low or low in ('ht', 'halftime'):
            return 'ht', 45, 7777
        m = re.match(r'^(\d{1,3})', status)
        if not m:
            return None, None, None
        minute = int(m.group(1))
        return 'live', minute, minute // every
    if low in FINISHED:
        return 'ft', 90, 9999
    return None, None, None


def _score(ev):
    m = re.match(r'^\s*(\d+)\s*-\s*(\d+)\s*$', str(ev.get('event_final_result') or ''))
    return (int(m.group(1)), int(m.group(2))) if m else (None, None)


def store_events(res):
    """Hifadhi picha za mechi zetu kutoka orodha ya matukio ya API. Inarudisha idadi ya safu mpya."""
    if not isinstance(res, list) or not res:
        return 0
    take_all = os.environ.get('LIVE_COLLECT_ALL', '0').strip() == '1'
    created = datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')
    rows = []
    for ev in res:
        try:
            if not isinstance(ev, dict):
                continue
            st, minute, bucket = _classify(ev)
            if st is None:
                continue
            hk, ak = _LS.team_key(ev.get('event_home_team')), _LS.team_key(ev.get('event_away_team'))
            if not take_all and not _is_ours(hk, ak):
                continue
            key = str(ev.get('event_key') or ('%s|%s|%s' % (ev.get('event_date') or '', hk, ak)))[:80]
            if (key, bucket) in _SEEN:
                continue
            sh, sa = _score(ev)
            rows.append({'created': created, 'ev_key': key, 'bucket': bucket,
                         'home': str(ev.get('event_home_team') or '')[:120], 'away': str(ev.get('event_away_team') or '')[:120],
                         'league': str(ev.get('league_name') or '')[:120], 'minute': minute,
                         'status': ('FT' if st == 'ft' else ('HT' if st == 'ht' else str(ev.get('event_status') or '')[:40])),
                         'score_h': sh, 'score_a': sa, 'payload': _pack(ev)})
        except Exception as e:
            print(f'[live_collector] tukio limeshindwa: {type(e).__name__}: {e}')
    if not rows:
        return 0

    def _write():
        try:
            n = 0
            for r in rows:
                res_ = db.session.execute(text(INSERT_SQL), r)
                n += 1 if (getattr(res_, 'rowcount', 1) or 0) > 0 else 0
            db.session.commit()
            if len(_SEEN) > 60000:
                _SEEN.clear()
            for r in rows:
                _SEEN.add((r['ev_key'], r['bucket']))
            _STAT.update(last_store=created, stored=_STAT['stored'] + n, err='')
            return n
        except Exception as e:
            try:
                db.session.rollback()
            except Exception:
                pass
            _STAT['err'] = f'{type(e).__name__}: {e}'[:300]
            print(f'[live_collector] kuhifadhi kumeshindwa: {_STAT["err"]}')
            return 0
    return _in_ctx(_write)


def _on_api(data):
    res = data.get('result') if isinstance(data, dict) else None
    if isinstance(res, list) and res:
        store_events(res)


def _is_pg():
    return 'postgres' in str(db.engine.dialect.name).lower()


def _snapshot_mb():
    """Ukubwa halisi wa data ya live_snapshot (MB). None = haijulikani (si Postgres au kosa)."""
    try:
        if not _is_pg():
            return None
        v = db.session.execute(text('SELECT COALESCE(SUM(pg_column_size(t.*)), 0) FROM live_snapshot t')).scalar()
        return float(v or 0) / 1048576.0
    except Exception as e:
        try:
            db.session.rollback()
        except Exception:
            pass
        print(f'[live_collector] kupima ukubwa kumeshindwa: {type(e).__name__}: {e}')
        return None


def prune():
    """1) Futa zaidi ya LIVE_KEEP_DAYS (default 180). 2) Ukubwa ukizidi LIVE_MAX_MB (default 150),
    futa siku 2 za zamani zaidi mara kwa mara hadi ushuke, lakini acha angalau siku 14 za mwisho.
    Hii inalinda kikomo cha database (500 MB) bila kukisia idadi ya siku."""
    cut = (datetime.utcnow() - timedelta(days=max(7, _env_i('LIVE_KEEP_DAYS', 180)))).strftime('%Y-%m-%d %H:%M:%S')
    cap_mb = max(20, _env_i('LIVE_MAX_MB', 150))

    def _do():
        try:
            db.session.execute(text('DELETE FROM live_snapshot WHERE created < :cut'), {'cut': cut})
            db.session.commit()
        except Exception as e:
            try:
                db.session.rollback()
            except Exception:
                pass
            print(f'[live_collector] prune imeshindwa: {type(e).__name__}: {e}')
            return
        mb = _snapshot_mb()
        if mb is None:
            return
        print(f'[live_collector] live_snapshot: {mb:.1f} MB (kikomo {cap_mb} MB)')
        rounds = 0
        while mb is not None and mb > cap_mb and rounds < 90:
            rounds += 1
            try:
                span = db.session.execute(text(
                    'SELECT EXTRACT(EPOCH FROM (MAX(created) - MIN(created))) FROM live_snapshot')).scalar()
                if span is None or float(span) <= 14 * 86400:
                    print('[live_collector] ukubwa umezidi lakini zimebaki siku 14 tu - sifuti zaidi.')
                    break
                db.session.execute(text(
                    "DELETE FROM live_snapshot WHERE created < (SELECT MIN(created) + INTERVAL '2 days' FROM live_snapshot)"))
                db.session.commit()
            except Exception as e:
                try:
                    db.session.rollback()
                except Exception:
                    pass
                print(f'[live_collector] prune ya ukubwa imeshindwa: {type(e).__name__}: {e}')
                break
            mb = _snapshot_mb()
        if rounds:
            print(f'[live_collector] prune ya ukubwa: raundi {rounds}, sasa {mb if mb is not None else "?"} MB')
    _in_ctx(_do)


def _loop():
    time.sleep(45)
    last_prune = 0.0
    while True:
        wait = 120
        try:
            def _step():
                if _need_poll():
                    _STAT['last_poll'] = datetime.utcnow().strftime('%H:%M:%S')
                    _LS.fetch_live(_NS)
                    return 60
                return 120
            wait = _in_ctx(_step)
            if time.time() - last_prune > 86400:
                prune()
                last_prune = time.time()
        except Exception as e:
            _STAT['err'] = f'{type(e).__name__}: {e}'[:300]
            print(f'[live_collector] kitanzi: {_STAT["err"]}')
        time.sleep(wait)


# ----------------------------------------------------------------
# Usalama wa endpoint ya Kaggle
# ----------------------------------------------------------------
def _ip():
    xff = request.headers.get('X-Forwarded-For', '')
    return xff.split(',')[0].strip() or request.remote_addr or '?'


def _blocked(ip):
    now = time.time()
    hits = [t for t in _FAILS.get(ip, []) if now - t < BLOCK_SECONDS]
    _FAILS[ip] = hits
    return len(hits) >= MAX_FAILS


def register(app, admin_only, app_ns):
    global _APP, _NS, _LS
    if os.environ.get('LIVE_COLLECT_OFF', '0').strip() == '1':
        print('[live_collector] imezimwa (LIVE_COLLECT_OFF=1).')
        return
    try:
        import live_scores as ls
    except Exception as e:
        print(f'[live_collector] live_scores haipo: {type(e).__name__}: {e}')
        return
    _APP, _NS, _LS = app, app_ns, ls
    try:
        with app.app_context():
            _ensure_table()
    except Exception as e:
        print(f'[live_collector] jedwali limeshindwa: {type(e).__name__}: {e}')
        return

    # Shika jibu la API la live_scores (bila simu ya ziada)
    orig = ls._http_json
    if not getattr(orig, '_lc_wrapped', False):
        def wrapped(url, params, timeout):
            data = orig(url, params, timeout)
            try:
                _on_api(data)
            except Exception as e:
                print(f'[live_collector] hook: {type(e).__name__}: {e}')
            return data
        wrapped._lc_wrapped = True
        ls._http_json = wrapped

    @app.route('/api/internal/live-snapshots')
    def live_snapshots_export():
        ip = _ip()
        if _blocked(ip):
            return jsonify({'error': 'too many attempts'}), 429
        expected = (os.environ.get(TOKEN_ENV) or '').strip()
        got = (request.headers.get('X-Kaggle-Token') or '').strip()
        if not expected or not got or not hmac.compare_digest(got.encode(), expected.encode()):
            _FAILS.setdefault(ip, []).append(time.time())
            return jsonify({'error': 'forbidden'}), 403
        try:
            after = int(request.args.get('after_id', '0') or 0)
            limit = max(1, min(3000, int(request.args.get('limit', '2000') or 2000)))
            q = db.session.execute(text(
                'SELECT id, created, ev_key, bucket, home, away, league, minute, status, score_h, score_a, payload '
                'FROM live_snapshot WHERE id > :after ORDER BY id LIMIT :lim'), {'after': after, 'lim': limit}).fetchall()
            rows = [{'id': r[0], 'created': str(r[1]), 'ev_key': r[2], 'bucket': r[3], 'home': r[4], 'away': r[5],
                     'league': r[6], 'minute': r[7], 'status': r[8], 'score_h': r[9], 'score_a': r[10], 'payload': r[11]} for r in q]
            resp = jsonify({'rows': rows, 'last_id': rows[-1]['id'] if rows else after})
            resp.headers['Cache-Control'] = 'no-store'
            return resp
        except Exception as e:
            try:
                db.session.rollback()
            except Exception:
                pass
            print(f'[live_collector] export imeshindwa: {type(e).__name__}: {e}')
            return jsonify({'error': 'server error'}), 500

    @app.route('/admin/live-data')
    @admin_only
    def admin_live_data():
        try:
            return _admin_html()
        except Exception:
            import traceback
            from html import escape
            try:
                db.session.rollback()
            except Exception:
                pass
            return '<pre style="white-space:pre-wrap;font-size:12px">live-data imeshindwa:\n%s</pre>' % escape(traceback.format_exc())

    def _admin_html():
        from html import escape
        tot = db.session.execute(text('SELECT COUNT(*), COUNT(DISTINCT ev_key), MIN(created), MAX(created), SUM(LENGTH(payload)) FROM live_snapshot')).fetchone()
        since = (datetime.utcnow() - timedelta(hours=48)).strftime('%Y-%m-%d %H:%M:%S')
        ms = db.session.execute(text(
            'SELECT ev_key, MIN(home), MIN(away), MIN(league), COUNT(*), MAX(minute), MAX(created) FROM live_snapshot '
            'WHERE created >= :since GROUP BY ev_key ORDER BY MAX(created) DESC LIMIT 80'), {'since': since}).fetchall()
        fin = db.session.execute(text("SELECT COUNT(*) FROM live_snapshot WHERE bucket = 9999")).fetchone()
        rows = ''.join('<tr><td>%s vs %s<br><small>%s</small></td><td>%s</td><td>%s\'</td><td>%s</td></tr>' % (
            escape(str(r[1])), escape(str(r[2])), escape(str(r[3] or '')), r[4], r[5], escape(str(r[6]))) for r in ms)
        mb = float(tot[4] or 0) / 1048576.0
        html = ('<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
                '<title>Live data</title><style>body{font-family:system-ui;margin:12px}td,th{border:1px solid #ccc;padding:4px 6px;font-size:13px}table{border-collapse:collapse}</style></head><body>'
                '<p><a href="/admin">&larr; Admin</a> &nbsp; <a href="/admin/live-debug">Live debug</a></p>'
                '<h3>Data ya live iliyokusanywa (L2)</h3>'
                '<p>Picha zote: <b>%s</b> &middot; mechi: <b>%s</b> &middot; mechi zenye picha ya mwisho (FT): <b>%s</b> &middot; ukubwa wa data: <b>%.1f MB</b></p>'
                '<p>Ya kwanza: %s &middot; ya mwisho: %s (UTC)</p>'
                '<p>Kitanzi cha nyuma: <b>%s</b> &middot; simu ya mwisho ya kitanzi: %s UTC &middot; zilizohifadhiwa tangu app ianze: <b>%s</b> &middot; kosa: %s</p>'
                '<p>Mipangilio: kila dakika <b>%d</b> &middot; kuhifadhi siku <b>%d</b> &middot; mechi zote za API: <b>%s</b></p>'
                '<table><tr><th>Mechi (siku 2 zilizopita)</th><th>Picha</th><th>Dakika ya mwisho</th><th>Mwisho (UTC)</th></tr>%s</table>'
                '</body></html>') % (
            tot[0] or 0, tot[1] or 0, fin[0] or 0, mb, escape(str(tot[2] or '-')), escape(str(tot[3] or '-')),
            'unafanya kazi' if _STAT['thread'] else 'umezimwa', escape(_STAT['last_poll'] or '-'), _STAT['stored'],
            escape(_STAT['err'] or '-'), max(1, _env_i('LIVE_COLLECT_EVERY', 2)), max(7, _env_i('LIVE_KEEP_DAYS', 180)),
            'ndiyo' if os.environ.get('LIVE_COLLECT_ALL', '0').strip() == '1' else 'hapana (picks zetu tu)',
            rows or '<tr><td colspan="4">Bado hakuna picha: zinaanza mechi yetu ikianza.</td></tr>')
        return html

    if os.environ.get('LIVE_COLLECT_THREAD', '1').strip() != '0':
        t = threading.Thread(target=_loop, name='live_collector', daemon=True)
        t.start()
        _STAT['thread'] = True
    print('[live_collector] imewashwa.')