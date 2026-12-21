"""
NOTE Scorecard (N3 + N4, Dec 22 2026)

Kwa kila kauli ya NOTE (tag za muhtasari kama "timu zina uwezo karibu sawa", "magoli mengi yanatarajiwa", na masoko
'inapendelewa' / 'tahadhari'), inaonyesha ilikuwa na ukweli kiasi gani baada ya mechi kwisha:
  - mara ngapi kila soko lilitokea kwenye mechi zenye kauli hiyo, dhidi ya kiwango cha kawaida cha soko hilo
    (kwenye mechi zote zenye NOTE), pamoja na odds za wastani na ROI (stake 1 sawa, kwa picks zenye odds tu);
  - mwonekano wa siku moja au jumla ya kipindi.
Kauli zinatoka jedwali note_claim (zinagandishwa kabla ya mechi); matokeo na odds vinatoka PredictionRecord
(WON/LOST ambavyo Job A tayari inasettle). Haiathiri picks wala value bets.

compute_scorecard() ni kazi safi (pandas tu) ili ijaribiwe bila database.
"""
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd

KEYS = ['match_day', 'home_team', 'away_team']

TAG_LABELS = {
    'power:equal': 'Timu zina uwezo karibu sawa',
    'power:moderate': 'Upande mmoja una nguvu ya wastani zaidi',
    'power:large': 'Upande mmoja una nguvu kubwa zaidi',
    'power:very_large': 'Upande mmoja una nguvu kubwa sana zaidi',
    'side:home': 'Mwenyeji ndiye mwenye nguvu zaidi',
    'side:away': 'Mgeni ndiye mwenye nguvu zaidi',
    'goals:high': 'Magoli mengi yanatarajiwa',
    'goals:low': 'Magoli machache yanatarajiwa',
    'cor:high': 'Corners nyingi zinatarajiwa',
    'cor:low': 'Corners chache zinatarajiwa',
    'yel:high': 'Kadi nyingi za njano zinatarajiwa',
    'yel:low': 'Kadi chache za njano zinatarajiwa',
    'sot:high': 'Mashuti mengi yaliyolenga lango yanatarajiwa',
    'sot:low': 'Mashuti machache yaliyolenga lango yanatarajiwa',
    'rest:short_home': 'Mwenyeji amepumzika siku chache',
    'rest:short_away': 'Mgeni amepumzika siku chache',
}
TAG_ORDER = list(TAG_LABELS)


def tag_label(tag):
    return TAG_LABELS.get(tag, tag)


def _prep_ledger(ledger):
    L = ledger.copy()
    L = L[L['result'].isin(['WON', 'LOST'])].copy()
    L['won'] = (L['result'] == 'WON').astype(float)
    L['real_odds'] = pd.to_numeric(L['real_odds'], errors='coerce')
    return L.drop_duplicates(KEYS + ['market'], keep='last')


def _add_stats(G, base=None):
    G['rate'] = G['hits'] / G['n']
    if base is not None:
        G['base'] = G['market'].map(base)
        b = G['base'].clip(0.01, 0.99)
        G['lift'] = G['rate'] - G['base']
        G['z'] = G['lift'] / np.sqrt(b * (1 - b) / G['n'])
    G['roi'] = G['roi'] * 100
    return G


def compute_scorecard(claims, ledger, day=None):
    """claims: DataFrame [match_day, home_team, away_team, kind, tag, p, base]
    ledger: DataFrame [match_day, home_team, away_team, market, result, real_odds]
    day: 'YYYY-MM-DD' kupunguza kwa siku moja (kiwango cha kawaida kinabaki cha kipindi chote).
    Inarudisha dict: meta, tags (tag x soko), tag_matches, market_claims (kind x soko), market_claims_overall (kind)."""
    out = {'meta': {}, 'tags': pd.DataFrame(), 'tag_matches': pd.Series(dtype=int),
           'market_claims': pd.DataFrame(), 'market_claims_overall': pd.DataFrame()}
    if claims is None or len(claims) == 0 or ledger is None or len(ledger) == 0:
        out['meta'] = {'claims': 0 if claims is None else int(len(claims)), 'settled_matches': 0, 'days': 0}
        return out
    L = _prep_ledger(ledger)
    notes_m = claims[KEYS].drop_duplicates()
    U = L.merge(notes_m, on=KEYS)                      # kiwango cha kawaida: mechi zote zenye NOTE
    out['meta'] = {'claims': int(len(claims)), 'notes_matches': int(len(notes_m)),
                   'settled_matches': int(U[KEYS].drop_duplicates().shape[0]),
                   'days': int(U['match_day'].nunique()),
                   'first_day': str(U['match_day'].min()) if len(U) else None,
                   'last_day': str(U['match_day'].max()) if len(U) else None}
    if len(U) == 0:
        return out
    base = U.groupby('market')['won'].mean()

    # ---- kauli za muhtasari (tags) x masoko yote
    T = claims[claims['kind'] == 'tag'][KEYS + ['tag']].drop_duplicates()
    J = T.merge(U, on=KEYS)
    if day:
        J = J[J['match_day'] == day]
    if len(J):
        J = J.copy()
        J['ret'] = np.where(J['real_odds'].notna(), np.where(J['won'] == 1, J['real_odds'] - 1, -1.0), np.nan)
        G = J.groupby(['tag', 'market']).agg(
            n=('won', 'size'), hits=('won', 'sum'), n_odds=('ret', 'count'),
            avg_odds=('real_odds', 'mean'), roi=('ret', 'mean')).reset_index()
        out['tags'] = _add_stats(G, base)
        out['tag_matches'] = J[KEYS + ['tag']].drop_duplicates().groupby('tag').size()

    # ---- masoko 'inapendelewa' / 'tahadhari': ukweli wa kauli yenyewe
    M = claims[claims['kind'].isin(['fav', 'cau'])].rename(columns={'tag': 'market'})
    if len(M):
        MJ = M.merge(L, on=KEYS + ['market'])
        if day:
            MJ = MJ[MJ['match_day'] == day]
        if len(MJ):
            MJ = MJ.copy()
            MJ['ret'] = np.where(MJ['real_odds'].notna(), np.where(MJ['won'] == 1, MJ['real_odds'] - 1, -1.0), np.nan)
            agg = dict(n=('won', 'size'), hits=('won', 'sum'), said=('p', 'mean'), usual=('base', 'mean'),
                       n_odds=('ret', 'count'), avg_odds=('real_odds', 'mean'), roi=('ret', 'mean'))
            o = MJ.groupby('kind').agg(**agg).reset_index()
            o['rate'] = o['hits'] / o['n']; o['roi'] = o['roi'] * 100
            out['market_claims_overall'] = o
            g = MJ.groupby(['kind', 'market']).agg(**agg).reset_index()
            g['rate'] = g['hits'] / g['n']; g['roi'] = g['roi'] * 100
            out['market_claims'] = g
    return out


def rows_for_tag(G, tag, min_n=20, limit=14, show_all=False):
    """Safu za soko kwa tag moja: zenye n ya kutosha, zikipangwa kwa ukubwa wa tofauti."""
    d = G[(G['tag'] == tag) & (G['n'] >= min_n)].copy()
    if d.empty:
        return []
    d['abs_lift'] = d['lift'].abs()
    d = d.sort_values('abs_lift', ascending=False)
    if not show_all:
        d = d.head(limit)
    rows = []
    for r in d.itertuples():
        rows.append({
            'market': r.market.replace('_', ' '), 'n': int(r.n), 'rate': 100 * r.rate, 'base': 100 * r.base,
            'lift': 100 * r.lift, 'odds': (None if pd.isna(r.avg_odds) else float(r.avg_odds)),
            'roi': (None if r.n_odds < 5 or pd.isna(r.roi) else float(r.roi)), 'n_odds': int(r.n_odds),
            'noise': bool(abs(r.z) < 2.0),
        })
    return rows


def build_sections(result, min_n=20, show_all=False):
    G = result['tags']
    sections = []
    if len(G):
        tm = result['tag_matches']
        tags = sorted(tm.index, key=lambda t: (TAG_ORDER.index(t) if t in TAG_ORDER else 99, t))
        for t in tags:
            sections.append({'tag': t, 'label': tag_label(t), 'matches': int(tm[t]),
                             'rows': rows_for_tag(G, t, min_n=min_n, show_all=show_all)})
    return sections


def build_market_claim_rows(df, limit=10, min_n=10):
    rows = []
    if df is None or len(df) == 0:
        return rows
    d = df[df['n'] >= min_n].copy()
    d['gap'] = (d['rate'] - d['said']).abs()
    for r in d.sort_values('n', ascending=False).head(limit).itertuples():
        rows.append({'kind': r.kind, 'market': r.market.replace('_', ' '), 'n': int(r.n), 'said': 100 * r.said,
                     'usual': 100 * r.usual, 'rate': 100 * r.rate,
                     'roi': (None if r.n_odds < 5 or pd.isna(r.roi) else float(r.roi))})
    return rows


def register_note_scorecard(app, admin_only):
    """Ukurasa wa Admin: /admin/note-scorecard"""
    from flask import render_template, request
    from models import db, PredictionRecord
    from match_notes import NoteClaim

    @app.route('/admin/note-scorecard')
    @admin_only
    def admin_note_scorecard():
        today = (datetime.utcnow() + timedelta(hours=3)).date()
        try:
            span = max(7, min(365, int(request.args.get('days', 90))))
        except ValueError:
            span = 90
        try:
            min_n = max(5, min(500, int(request.args.get('min_n', 20))))
        except ValueError:
            min_n = 20
        show_all = request.args.get('all') == '1'
        day = request.args.get('day') or None
        start = today - timedelta(days=span)
        error = None
        result = None
        days_list = []
        try:
            cl = NoteClaim.query.filter(NoteClaim.match_day >= start.isoformat(),
                                        NoteClaim.match_day <= today.isoformat()).all()
            claims = pd.DataFrame([{'match_day': c.match_day, 'home_team': c.home_team, 'away_team': c.away_team,
                                    'kind': c.kind, 'tag': c.tag, 'p': c.p, 'base': c.base} for c in cl])
            lo = datetime.combine(start, datetime.min.time())
            hi = datetime.combine(today + timedelta(days=1), datetime.min.time())
            q = db.session.query(PredictionRecord.match_date, PredictionRecord.home_team, PredictionRecord.away_team,
                                 PredictionRecord.market, PredictionRecord.result, PredictionRecord.real_odds).filter(
                PredictionRecord.section == 'prediction', PredictionRecord.match_date >= lo,
                PredictionRecord.match_date < hi, PredictionRecord.result.in_(('WON', 'LOST'))).all()
            ledger = pd.DataFrame([{'match_day': r[0].strftime('%Y-%m-%d'), 'home_team': r[1], 'away_team': r[2],
                                    'market': r[3], 'result': r[4], 'real_odds': r[5]} for r in q])
            result = compute_scorecard(claims, ledger, day=day)
            days_list = sorted(set(claims['match_day']), reverse=True) if len(claims) else []
        except Exception as e:
            db.session.rollback()
            error = f'{type(e).__name__}: {str(e)[:200]}'
        sections = build_sections(result, min_n=min_n, show_all=show_all) if result else []
        mc_all = result['market_claims_overall'] if result else None
        overall = []
        if mc_all is not None and len(mc_all):
            for r in mc_all.itertuples():
                overall.append({'kind': r.kind, 'n': int(r.n), 'said': 100 * r.said, 'usual': 100 * r.usual,
                                'rate': 100 * r.rate,
                                'roi': (None if r.n_odds < 5 or pd.isna(r.roi) else float(r.roi))})
        mc_rows = build_market_claim_rows(result['market_claims']) if result else []
        return render_template('note_scorecard.html', meta=(result or {}).get('meta', {}), sections=sections,
                               overall=overall, mc_rows=mc_rows, error=error, day=day, days_list=days_list,
                               span=span, min_n=min_n, show_all=show_all, page='admin')
