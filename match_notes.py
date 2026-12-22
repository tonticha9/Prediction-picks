"""
NOTE ya kila mechi (Cross-Market Reference) kwa Dashboard, Zijazo, Value Bets na History.
- Chanzo: data/notes.json (inaandikwa na workflow ya NOTE Engine)
- Nakala ya kudumu: jedwali match_note (ili History ibaki na NOTE ile ya kabla ya mechi)
- Haibadilishi picks, probabilities wala value bets.
- NOTE Scorecard (N2, Dec 22 2026): kauli za NOTE (tags za muhtasari + masoko 'inapendelewa'/'tahadhari') zinahifadhiwa
  kwenye jedwali note_claim KABLA ya mechi kuanza, ili baadaye zilinganishwe na matokeo halisi (note_scorecard.py).
"""
import json
import os
import time
from datetime import datetime, timedelta

from models import db

NOTES_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'notes.json')
_file = {'mtime': None, 'notes': {}}
_synced = {'mtime': None}
# NOTE za siku nzima zinasomwa kwa query MOJA na kukaa kwenye kumbukumbu (dakika 5)
_day_cache = {}
_DAY_TTL = 300


class MatchNote(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    note_key = db.Column(db.String(300), unique=True, nullable=False, index=True)
    data = db.Column(db.Text, nullable=False)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow)


class NoteClaim(db.Model):
    """Kauli moja ya NOTE kwa mechi moja (inagandishwa mechi ikianza).
    kind: 'tag' (kauli ya muhtasari, mf. power:equal), 'fav' (soko linalopendelewa), 'cau' (soko la tahadhari)."""
    __tablename__ = 'note_claim'
    id = db.Column(db.Integer, primary_key=True)
    note_key = db.Column(db.String(300), nullable=False, index=True)
    match_day = db.Column(db.String(10), nullable=False, index=True)
    home_team = db.Column(db.String(120), nullable=False)
    away_team = db.Column(db.String(120), nullable=False)
    kind = db.Column(db.String(10), nullable=False)
    tag = db.Column(db.String(120), nullable=False)
    p = db.Column(db.Float, nullable=True)       # uwezekano ambao NOTE ilidai (fav/cau)
    base = db.Column(db.Float, nullable=True)    # kawaida ya ligi wakati huo (fav/cau)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    __table_args__ = (db.UniqueConstraint('note_key', 'kind', 'tag', name='uq_note_claim'),)


def claims_of(note):
    """Kauli za NOTE kama orodha ya (kind, tag, p, base). Chaguo-msingi tupu kama NOTE ya zamani haina tags."""
    out = []
    for t in note.get('tags') or []:
        out.append(('tag', str(t), None, None))
    for kind, key in (('fav', 'favoured'), ('cau', 'cautious')):
        for it in note.get(key) or []:
            m = it.get('market')
            if m:
                out.append((kind, str(m), it.get('p'), it.get('league_base')))
    return out


def _sync_claims(targets):
    """targets: {note_key: [(kind, tag, p, base), ...]} kwa mechi ambazo hazijaanza. Inabadilisha kauli zilizopo
    kama zimebadilika; mechi iliyoanza haiingii hapa kamwe (kauli zimegandishwa)."""
    if not targets:
        return
    days = sorted({k[:10] for k in targets})
    existing = {}
    for c in NoteClaim.query.filter(NoteClaim.match_day >= days[0]).all():
        existing.setdefault(c.note_key, []).append(c)
    for key, claims in targets.items():
        sig = lambda rows: sorted((r[0], r[1], None if r[2] is None else round(float(r[2]), 4)) for r in rows)
        old = existing.get(key, [])
        if sig([(c.kind, c.tag, c.p, c.base) for c in old]) == sig(claims):
            continue
        for c in old:
            db.session.delete(c)
        db.session.flush()
        parts = key.split('|', 2)
        if len(parts) < 3:
            continue
        seen = set()
        for kind, tag, p, base in claims:
            if (kind, tag) in seen:
                continue
            seen.add((kind, tag))
            db.session.add(NoteClaim(note_key=key, match_day=parts[0], home_team=parts[1], away_team=parts[2],
                                     kind=kind, tag=tag, p=p, base=base))


def _now_eat():
    return datetime.utcnow() + timedelta(hours=3)


def _file_notes():
    try:
        mtime = os.path.getmtime(NOTES_PATH)
        if mtime != _file['mtime']:
            with open(NOTES_PATH, encoding='utf-8') as f:
                _file['notes'] = json.load(f).get('notes', {})
            _file['mtime'] = mtime
    except (OSError, ValueError) as e:
        print(f'[match_notes] notes.json haisomeki: {e}')
    return _file['notes']


def _day(value):
    """Inapokea datetime/date au maandishi '18 Dec 2026' / '2026-12-18'."""
    if hasattr(value, 'strftime'):
        return value.strftime('%Y-%m-%d')
    text = str(value).strip()
    try:
        return datetime.strptime(text, '%d %b %Y').strftime('%Y-%m-%d')
    except ValueError:
        return text[:10]


def sync_notes(kickoffs=None):
    """Hifadhi NOTE kwenye database. NOTE ya mechi iliyoanza HAIBADILISHWI."""
    notes = _file_notes()
    if not notes or _file['mtime'] == _synced['mtime']:
        return
    kickoffs = kickoffs or {}
    now = _now_eat()
    today = now.strftime('%Y-%m-%d')
    try:
        existing = {r.note_key: r for r in MatchNote.query.filter(
            MatchNote.note_key >= today).all()}
        claim_targets = {}
        for key, note in notes.items():
            day = key[:10]
            if day < today:
                continue
            payload = json.dumps(note, ensure_ascii=False)
            row = existing.get(key)
            kickoff = kickoffs.get(key)
            # Siku ya mechi bila saa inayojulikana: acha ile iliyopo
            started = day == today and (kickoff is None or kickoff <= now)
            if row is None:
                db.session.add(MatchNote(note_key=key, data=payload))
                if not started:
                    claim_targets[key] = claims_of(note)
                continue
            if not started:
                if row.data != payload:
                    row.data = payload
                    row.updated_at = datetime.utcnow()
                claim_targets[key] = claims_of(note)
        try:
            with db.session.begin_nested():
                _sync_claims(claim_targets)
        except Exception as e:
            # Kauli zikishindwa kuhifadhiwa, NOTE zenyewe bado zinahifadhiwa (savepoint inarudishwa peke yake)
            print(f'[match_notes] kuhifadhi kauli (note_claim) kumeshindwa: {type(e).__name__}: {e}')
        db.session.commit()
        _synced['mtime'] = _file['mtime']
        _day_cache.clear()
    except Exception as e:
        db.session.rollback()
        print(f'[match_notes] kuhifadhi kumeshindwa: {type(e).__name__}: {e}')


def _day_notes(day):
    """{note_key: data} za siku moja: query moja tu badala ya moja kwa kila mechi."""
    hit = _day_cache.get(day)
    if hit and time.time() - hit[0] < _DAY_TTL:
        return hit[1]
    try:
        nxt = (datetime.strptime(day, '%Y-%m-%d') + timedelta(days=1)).strftime('%Y-%m-%d')
        rows = db.session.query(MatchNote.note_key, MatchNote.data).filter(
            MatchNote.note_key >= day, MatchNote.note_key < nxt).all()
    except Exception as e:
        db.session.rollback()
        print(f'[match_notes] kusoma kumeshindwa: {e}')
        return {}
    if len(_day_cache) > 30:
        _day_cache.clear()
    data = dict(rows)
    _day_cache[day] = (time.time(), data)
    return data


def note_for(home, away, date_value):
    """NOTE ya mechi moja, au None. Database kwanza, kisha faili (leo/zijazo tu)."""
    day = _day(date_value)
    key = f'{day}|{home}|{away}'
    note = None
    raw = _day_notes(day).get(key)
    if raw:
        try:
            note = json.loads(raw)
        except ValueError:
            pass
    if note is None and day >= _now_eat().strftime('%Y-%m-%d'):
        note = _file_notes().get(key)
    if not note:
        return None

    lines = str(note.get('text', '')).split('\n')
    if lines and 'NOTE:' in lines[0]:
        lines = lines[1:]
    main, extra, in_extra = [], [], False
    for line in lines:
        if line.startswith('▸ ZAIDI'):
            in_extra = True
            continue
        if line.startswith('Uaminifu'):
            in_extra = False
        (extra if in_extra else main).append(line)
    return {'main': '\n'.join(main).strip(), 'extra': '\n'.join(extra).strip()}


def init_match_notes(app, get_data):
    """Sajili note_for kwenye templates na uhifadhi NOTE mpya kila faili inapobadilika."""
    app.jinja_env.globals['note_for'] = note_for

    @app.before_request
    def _sync_match_notes():
        _file_notes()
        if _file['mtime'] == _synced['mtime']:
            return
        kickoffs = {}
        try:
            df = get_data()['predictions']
            for r in df[['HomeTeam', 'AwayTeam', 'match_date']].drop_duplicates().itertuples():
                if r.match_date.hour or r.match_date.minute:
                    key = f"{r.match_date:%Y-%m-%d}|{r.HomeTeam}|{r.AwayTeam}"
                    kickoffs[key] = r.match_date.to_pydatetime()
        except Exception as e:
            print(f'[match_notes] saa za mechi hazikupatikana: {e}')
        sync_notes(kickoffs)
