"""
NOTE ya kila mechi (Cross-Market Reference) kwa Dashboard, Zijazo, Value Bets na History.
- Chanzo: data/notes.json (inaandikwa na workflow ya NOTE Engine)
- Nakala ya kudumu: jedwali match_note (ili History ibaki na NOTE ile ya kabla ya mechi)
- Haibadilishi picks, probabilities wala value bets.
"""
import json
import os
from datetime import datetime, timedelta

from models import db

NOTES_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'notes.json')
_file = {'mtime': None, 'notes': {}}
_synced = {'mtime': None}


class MatchNote(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    note_key = db.Column(db.String(300), unique=True, nullable=False, index=True)
    data = db.Column(db.Text, nullable=False)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow)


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
        for key, note in notes.items():
            day = key[:10]
            if day < today:
                continue
            payload = json.dumps(note, ensure_ascii=False)
            row = existing.get(key)
            if row is None:
                db.session.add(MatchNote(note_key=key, data=payload))
                continue
            kickoff = kickoffs.get(key)
            # Siku ya mechi bila saa inayojulikana: acha ile iliyopo
            started = day == today and (kickoff is None or kickoff <= now)
            if not started and row.data != payload:
                row.data = payload
                row.updated_at = datetime.utcnow()
        db.session.commit()
        _synced['mtime'] = _file['mtime']
    except Exception as e:
        db.session.rollback()
        print(f'[match_notes] kuhifadhi kumeshindwa: {type(e).__name__}: {e}')


def note_for(home, away, date_value):
    """NOTE ya mechi moja, au None. Database kwanza, kisha faili (leo/zijazo tu)."""
    day = _day(date_value)
    key = f'{day}|{home}|{away}'
    note = None
    try:
        row = MatchNote.query.filter_by(note_key=key).first()
        if row:
            note = json.loads(row.data)
    except Exception as e:
        db.session.rollback()
        print(f'[match_notes] kusoma kumeshindwa: {e}')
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
