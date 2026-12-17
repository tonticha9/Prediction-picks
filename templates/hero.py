"""Banner ya juu (takwimu halisi + picha + matokeo ya karibuni) kwa kurasa za watumiaji."""
import os
import time

from models import db, PredictionRecord
from match_result_model import MatchResult

_BASE = os.path.dirname(os.path.abspath(__file__))
_cache = {'at': 0, 'data': None}
IMAGES = ('hero.jpg', 'hero.png', 'hero.webp')


def _build():
    counts = dict(db.session.query(PredictionRecord.result, db.func.count(PredictionRecord.id))
                  .filter(PredictionRecord.section == 'prediction',
                          PredictionRecord.result.in_(['WON', 'LOST']))
                  .group_by(PredictionRecord.result).all())
    won, lost = counts.get('WON', 0), counts.get('LOST', 0)

    ticker = []
    results = (MatchResult.query.filter(MatchResult.fthg.isnot(None), MatchResult.ftag.isnot(None))
               .order_by(MatchResult.match_date.desc()).limit(80).all())
    if results:
        oldest = min(r.match_date for r in results)
        rows = db.session.query(PredictionRecord.match_date, PredictionRecord.home_team,
                                PredictionRecord.away_team).filter(
            PredictionRecord.section == 'prediction', PredictionRecord.result == 'WON',
            PredictionRecord.match_date >= oldest).distinct().all()
        won_keys = {(m.date(), h, a) for m, h, a in rows}
        for r in results:
            if (r.match_date, r.home_team, r.away_team) in won_keys:
                ticker.append({'home': r.home_team, 'away': r.away_team,
                               'score': f'{r.fthg}–{r.ftag}',
                               'date': r.match_date.strftime('%Y-%m-%d')})
            if len(ticker) == 8:
                break

    image = next((n for n in IMAGES if os.path.exists(os.path.join(_BASE, 'static', n))), None)
    return {'won': f'{won:,}', 'rate': round(won * 100 / (won + lost)) if won + lost else None,
            'ticker': ticker, 'image': image}


def hero_data():
    """Inahesabiwa upya kila dakika 10. Ikishindwa, ukurasa unaendelea bila banner."""
    if _cache['data'] is None or time.time() - _cache['at'] > 600:
        try:
            _cache.update(data=_build(), at=time.time())
        except Exception as e:
            db.session.rollback()
            print(f'[hero] imeshindwa: {type(e).__name__}: {e}')
    return _cache['data']


def init_hero(app):
    app.jinja_env.globals['hero_data'] = hero_data
