"""
live_model.py v3.1 (Dec 6 2026, HATUA 4A+4E): model ya LIVE prediction, imejengwa juu ya mfumo wa pre-match.
Faili la kawaida la Python (hakuna Flask/DB/numpy): inatumika na ukurasa wa Live Prediction (L4) na kujifunza kiotomatiki (L5).

Wazo kuu:
  1. PRE-MATCH ndiyo msingi: probability za pre-match -> kasi ya magoli ya kila timu (lh, la) kwa Poisson (fit_prior).
  2. Muda: kipindi cha 1 = 45% ya magoli, cha 2 = 55%, kasi inaongezeka kuelekea mwisho wa kila kipindi.
  3. Hali ya mechi: matokeo (athari inaongezeka mwishoni mwa mechi), kadi nyekundu, KUJIREKEBISHA kwa magoli yaliyoonekana,
     shinikizo la mashambulizi (jumla) na MOMENTUM (dakika za karibuni).
  4. Masoko yote yanahesabiwa kutoka kasi iliyobaki (Poisson huru kwa kila timu).
  5. Vigezo vyote viko kwenye PARAMS; calib ya hiari kwa kila soko (logit a*x+b), pia kwa kipindi cha mechi: 'soko@e' (0-29), 'soko@m' (30-59), 'soko@l' (60+).
  6. v3: hesabu ya kadi/corners kutoka vyanzo vyote (cards + statistics); ulinzi wa mantiki (_coherent) kwa masoko yote baada ya calibration.
  7. v3.1: corners/kadi zinaonyeshwa daima; hesabu isiyojulikana inashughulikiwa kwa uwezekano; mwendo wa muda wa corners/kadi unajifunzwa.
Ukweli muhimu: vigezo vya mwanzo ni makadirio ya jumla ya soka; L5 itavifunza kutoka data ya live_snapshot.
"""
import math
import re
import threading

PARAMS = {
    'share_1h': 0.45,          # sehemu ya magoli ya mechi inayofungwa kipindi cha 1
    'dur_1h': 47.0,            # dakika za kipindi cha 1 pamoja na nyongeza ya wastani
    'dur_2h': 49.0,            # dakika za kipindi cha 2 pamoja na nyongeza ya wastani
    'ramp': 1.08,              # kasi inaongezeka mwishoni mwa kila kipindi (1.0 = sawa kila dakika)
    'lead_dn': 0.05,           # anayeongoza: kasi hupungua kwa 5% kwa kila goli (hadi 2)
    'trail_up': 0.08,          # anayefungwa: kasi huongezeka kwa 8% kwa kila goli (hadi 2)
    'red_own': 0.72,           # kila kadi nyekundu: timu yenye 10 inafunga kwa 0.72x
    'red_opp': 1.22,           # na mpinzani kwa 1.22x
    'threat_beta': 0.20,       # uzito wa shinikizo la mashambulizi
    'threat_k': 5.5,           # pointi za shinikizo kwa kila goli linalotarajiwa
    'threat_clip': 0.8,
    'threat_warm': 25.0,       # dakika za kuamini shinikizo kikamilifu
    'prior_lh': 1.45, 'prior_la': 1.15, 'prior_w': 0.15,   # kupunguza makadirio ya pre-match yasiyo na uhakika
    'corner_a': 6.0, 'yellow_a': 3.0,
    # --- v2 (4A) ---
    'bayes_k': 6.0,            # uzito wa makadirio ya pre-match dhidi ya magoli yaliyoonekana (kubwa = inaamini pre-match zaidi)
    'bayes_lo': 0.65, 'bayes_hi': 1.60,   # mipaka ya marekebisho ya nguvu ya timu ndani ya mechi
    'late_start': 60.0,        # dakika ambayo athari za matokeo zinaanza kuongezeka
    'late_boost': 0.60,        # hadi +60% ya athari ya matokeo ifikapo dakika 90
    'fav_trail': 0.50,         # timu kubwa ikifungwa inashambulia zaidi
    'mom_beta': 0.12,          # uzito wa momentum (shinikizo la dakika za karibuni)
    'mom_window': 15.0,        # dirisha la momentum (dakika)
    'mom_min': 6.0,            # dakika za chini za historia ili momentum itumike
    # --- v3.1: corners/kadi zina mwendo wa muda wao wenyewe (si wa magoli), na hesabu isiyojulikana inashughulikiwa kwa uwezekano ---
    'cnt_ramp': 1.0,           # mwendo wa corners/kadi ndani ya kipindi (1.0 = sawa kila dakika)
    'cnt_share_1h': 0.48,      # sehemu ya corners/kadi zinazotokea kipindi cha 1
    'miss_zero_w': 0.6,        # takwimu zingine zipo lakini hesabu hii haipo: uwezekano kuwa hesabu ni 0
}
NMAX = 13


def _p(params):
    d = dict(PARAMS)
    if params:
        d.update(params)
    return d


def _pmf(lam, n=NMAX):
    lam = max(1e-9, float(lam))
    out = [math.exp(-lam)]
    for k in range(1, n):
        out.append(out[-1] * lam / k)
    return out


def _clip(x, lo, hi):
    return max(lo, min(hi, x))


# ----------------------------------------------------------------
# 1) Pre-match: kasi ya magoli kutoka kwa probability za soko
# ----------------------------------------------------------------
GOAL_LINES = (('05', 0), ('15', 1), ('25', 2), ('35', 3), ('45', 4))


def _model_probs(lh, la):
    """Probability za pre-match za modeli ya Poisson huru kwa kila soko tunalotumia kuifit."""
    ph, pa = _pmf(lh), _pmf(la)
    tot = [0.0] * (2 * NMAX)
    hw = aw = dr = 0.0
    for i, a in enumerate(ph):
        for j, b in enumerate(pa):
            pr = a * b
            tot[i + j] += pr
            if i > j:
                hw += pr
            elif i < j:
                aw += pr
            else:
                dr += pr
    out = {}
    for tag, k in GOAL_LINES:
        out['goals_over_' + tag] = 1.0 - sum(tot[:k + 1])
    for tag, k in GOAL_LINES[:3]:
        out['home_goals_over_' + tag] = 1.0 - sum(ph[:k + 1])
        out['away_goals_over_' + tag] = 1.0 - sum(pa[:k + 1])
    out['btts'] = (1 - ph[0]) * (1 - pa[0])
    out['home_win'], out['away_win'] = hw, aw
    out['dc_1x'], out['dc_x2'], out['dc_12'] = hw + dr, aw + dr, hw + aw
    return out


def fit_prior(priors, params=None):
    """priors: {market: probability} (0-1 au 0-100; % inatambulika) -> (lh, la, info). Inatumia soko zozote zilizopo."""
    P = _p(params)
    pri = {}
    for k, v in (priors or {}).items():
        try:
            v = float(v)
        except Exception:
            continue
        if v > 1.0:
            v = v / 100.0
        if 0.0 < v < 1.0:
            pri[str(k)] = v
    for pre in ('goals', 'home_goals', 'away_goals'):          # soko la 'under' linatoa 'over' ikiwa halipo
        for tag, _k in GOAL_LINES:
            u, o = '%s_under_%s' % (pre, tag), '%s_over_%s' % (pre, tag)
            if u in pri and o not in pri:
                pri[o] = 1.0 - pri[u]
    keys = [k for k in _model_probs(1.4, 1.1) if k in pri]

    def loss(lh, la):
        mp = _model_probs(lh, la)
        s = sum((mp[k] - pri[k]) ** 2 for k in keys)
        return s + P['prior_w'] * 0.05 * ((lh - P['prior_lh']) ** 2 + (la - P['prior_la']) ** 2)

    lh, la, step = P['prior_lh'], P['prior_la'], 0.4
    best = loss(lh, la)
    while step > 0.004:
        moved = False
        for dh, da in ((step, 0), (-step, 0), (0, step), (0, -step), (step, step), (-step, -step), (step, -step), (-step, step)):
            nh, na = _clip(lh + dh, 0.15, 4.5), _clip(la + da, 0.15, 4.5)
            v = loss(nh, na)
            if v < best - 1e-12:
                lh, la, best, moved = nh, na, v, True
        if not moved:
            step *= 0.5
    mp = _model_probs(lh, la)
    mae = (sum(abs(mp[k] - pri[k]) for k in keys) / len(keys)) if keys else None
    quality = 'good' if len(keys) >= 8 else ('ok' if len(keys) >= 3 else 'low')
    return lh, la, {'n_markets': len(keys), 'fit_mae': mae, 'quality': quality}


def _fit_count_line(priors, prefix, lines, lo, hi, step=0.05):
    """Fit ya Poisson ya jumla (corners / yellows) kutoka kwa masoko prefix_over_<line*10>. -> lambda au None."""
    pts = []
    for key, k in lines:
        v = priors.get(prefix + key)
        try:
            v = float(v)
        except Exception:
            continue
        if v > 1.0:
            v /= 100.0
        if 0.0 < v < 1.0:
            pts.append((k, v))
    if len(pts) < 2:
        return None
    best, bl = None, 9e9
    lam = lo
    while lam <= hi:
        pm = _pmf(lam, 45)
        s = sum((1.0 - sum(pm[:k + 1]) - v) ** 2 for k, v in pts)
        if s < bl:
            best, bl = lam, s
        lam += step
    return best


CORNER_LINES = (('_over_75', 7), ('_over_85', 8), ('_over_95', 9), ('_over_105', 10), ('_over_115', 11))
YELLOW_LINES = (('_over_25', 2), ('_over_35', 3), ('_over_45', 4), ('_over_55', 5))


# ----------------------------------------------------------------
# 2) Hali ya mechi kutoka kwa tukio la API
# ----------------------------------------------------------------
_STAT_ALIASES = (
    ('dangerous', 'dangerous'), ('shots on', 'shots_on'), ('on target', 'shots_on'), ('on goal', 'shots_on'),
    ('shots off', 'shots_off'), ('off target', 'shots_off'), ('off goal', 'shots_off'), ('blocked', 'blocked'),
    ('shots total', 'shots_total'), ('total shots', 'shots_total'), ('corner', 'corners'), ('attacks', 'attacks'),
    ('possession', 'possession'), ('foul', 'fouls'), ('yellow', 'yellow'), ('red card', 'red'), ('save', 'saves'), ('offside', 'offsides'),
)


def _num(x):
    try:
        return float(re.sub(r'[^0-9.\-]', '', str(x)))
    except Exception:
        return None


def parse_stats(ev):
    """statistics ya API ([{type, home, away}]) -> ({'corners':..}, {...}) kwa nyumbani/ugenini. Majina yasiyojulikana yanaachwa."""
    h, a = {}, {}
    for row in (ev.get('statistics') or []):
        if not isinstance(row, dict):
            continue
        t = str(row.get('type') or '').lower()
        key = None
        for needle, k in _STAT_ALIASES:
            if needle in t:
                key = k
                break
        if key is None:
            continue
        vh, va = _num(row.get('home')), _num(row.get('away'))
        if vh is not None and key not in h:
            h[key] = vh
        if va is not None and key not in a:
            a[key] = va
    return h, a


def state_from_event(ev):
    """Tukio la API (Livescore) -> hali ya mechi, au None ikiwa live prediction haiwezekani (haijaanza, imeisha, nyongeza/penalti)."""
    if not isinstance(ev, dict):
        return None
    status = str(ev.get('event_status') or '').strip()
    low = status.lower()
    if str(ev.get('event_live') or '0').strip() != '1':
        return None
    at_ht = ('half' in low and 'time' in low) or low in ('ht', 'halftime')
    stop = False
    if at_ht:
        minute = 45
    else:
        m = re.match(r'^(\d{1,3})(\+?)', status)
        if not m:
            return None
        minute, stop = int(m.group(1)), bool(m.group(2))
        if minute > 95:
            return None
    sc = re.match(r'^\s*(\d+)\s*-\s*(\d+)\s*$', str(ev.get('event_final_result') or ''))
    if not sc:
        return None
    gh, ga = int(sc.group(1)), int(sc.group(2))
    hts = re.match(r'^\s*(\d+)\s*-\s*(\d+)\s*$', str(ev.get('event_halftime_result') or ''))
    ht = (int(hts.group(1)), int(hts.group(2))) if hts else None
    reds = {'h': 0, 'a': 0}
    yel = {'h': 0, 'a': 0}
    for c in (ev.get('cards') or []):
        if not isinstance(c, dict):
            continue
        side = 'h' if str(c.get('home_fault') or '').strip() else ('a' if str(c.get('away_fault') or '').strip() else None)
        kind = str(c.get('card') or '').lower()
        if side is None:
            continue
        if 'red' in kind:
            reds[side] += 1
        elif 'yellow' in kind:
            yel[side] += 1
    sh, sa = parse_stats(ev)
    # v3: orodha ya 'cards' mara nyingi haijakamilika; takwimu (statistics) zikiwa na hesabu kubwa zaidi, tunaitumia (chukua kikubwa)
    have_ys = ('yellow' in sh) and ('yellow' in sa)
    yel_known = bool(have_ys or yel['h'] or yel['a'] or minute <= 20)
    for side, st_ in (('h', sh), ('a', sa)):
        if 'yellow' in st_:
            yel[side] = max(yel[side], int(st_['yellow']))
        if 'red' in st_:
            reds[side] = max(reds[side], int(st_['red']))
    return {'key': str(ev.get('event_key') or ''), 'minute': minute, 'stop': stop, 'at_ht': at_ht, 'gh': gh, 'ga': ga, 'ht': ht,
            'reds_h': reds['h'], 'reds_a': reds['a'], 'yel_h': yel['h'], 'yel_a': yel['a'], 'yel_known': yel_known, 'yel_stat': have_ys,
            'stats_h': sh, 'stats_a': sa}


# ----------------------------------------------------------------
# 3) Muda: sehemu ya magoli iliyobaki
# ----------------------------------------------------------------
def _period_pos(st, P):
    """-> (kipindi 1|2, dakika zilizopita kwenye kipindi, urefu wa kipindi)"""
    m = st['minute']
    if st.get('at_ht'):
        return 2, 0.0, P['dur_2h']
    if m < 45 or (m == 45 and not st.get('stop')):
        return 1, float(m), P['dur_1h']
    if m == 45 and st.get('stop'):
        return 1, min(P['dur_1h'] - 0.5, 45.0 + (P['dur_1h'] - 45.0) / 2.0), P['dur_1h']
    e = float(m - 45)
    if m >= 90 and st.get('stop'):
        e = 45.0 + (P['dur_2h'] - 45.0) / 2.0
    return 2, min(e, P['dur_2h'] - 0.5), P['dur_2h']


def _cum(frac, t, dur, ramp):
    return frac * (_clip(t / dur, 0.0, 1.0) ** ramp)


def remaining_fractions(st, params=None):
    """-> (f1, f2, elapsed): sehemu ya magoli ya mechi iliyobaki kipindi cha 1 (f1) na cha 2 (f2), na sehemu iliyokwisha chezwa."""
    P = _p(params)
    s1 = P['share_1h']
    s2 = 1.0 - s1
    per, t, dur = _period_pos(st, P)
    if per == 1:
        f1 = s1 - _cum(s1, t, dur, P['ramp'])
        f2 = s2
    else:
        f1 = 0.0
        f2 = s2 - _cum(s2, t, dur, P['ramp'])
    return f1, f2, max(0.0, 1.0 - f1 - f2)


def fraction_next(st, minutes, params=None):
    """Sehemu ya magoli ya mechi ndani ya dakika zijazo (haivuki mwisho wa kipindi)."""
    P = _p(params)
    s1 = P['share_1h']
    per, t, dur = _period_pos(st, P)
    frac = s1 if per == 1 else 1.0 - s1
    t2 = min(dur, t + minutes)
    return max(0.0, _cum(frac, t2, dur, P['ramp']) - _cum(frac, t, dur, P['ramp']))


# ----------------------------------------------------------------
# 4) Marekebisho ya hali ya mechi
# ----------------------------------------------------------------
def _threat(s):
    on, off = s.get('shots_on'), s.get('shots_off')
    tot = s.get('shots_total')
    corners, dang, att = s.get('corners'), s.get('dangerous'), s.get('attacks')
    if on is None and off is None and tot is None and corners is None and dang is None and att is None:
        return None
    t = 0.0
    if on is not None:
        t += 1.0 * on
        if off is not None:
            t += 0.35 * off
        elif tot is not None:
            t += 0.35 * max(0.0, tot - on)
    elif tot is not None:
        t += 0.45 * tot
    if corners is not None:
        t += 0.25 * corners
    if dang is not None:
        t += 0.03 * dang
    elif att is not None:
        t += 0.01 * att
    return t


_HIST = {}
_HIST_LOCK = threading.Lock()


def _recent_threat(key, minute, th, ta, window, min_span):
    """Weka (dakika, threat) ya mechi kwenye kumbukumbu na urudishe (dth, dta, span) ya dirisha la karibuni, au None."""
    if not key or th is None or ta is None:
        return None
    with _HIST_LOCK:
        if len(_HIST) > 400:
            _HIST.clear()
        h = _HIST.setdefault(key, [])
        if not h or minute > h[-1][0]:
            h.append((minute, th, ta))
            del h[:-60]
        elif minute < h[-1][0]:
            del h[:]                      # dakika imerudi nyuma (data mpya): anza upya
            h.append((minute, th, ta))
        base = None
        for p in h:                       # nukta ya zamani zaidi iliyo ndani ya dirisha
            if p[0] >= minute - window:
                base = p
                break
        if base is None or base[0] >= minute:
            return None
        span = minute - base[0]
        if span < min_span:
            return None
        return max(0.0, th - base[1]), max(0.0, ta - base[2]), span


def multipliers(st, lh, la, elapsed, params=None):
    """-> (mh, ma, info): vizidisho vya kasi iliyobaki kwa nyumbani/ugenini."""
    P = _p(params)
    mh = ma = 1.0
    minute = st['minute']
    late = 1.0 + P['late_boost'] * _clip((minute - P['late_start']) / max(1.0, 90.0 - P['late_start']), 0.0, 1.0)
    rel = (lh - la) / max(1e-9, lh + la)             # >0 = nyumbani ana nguvu zaidi
    d = st['gh'] - st['ga']
    n = min(abs(d), 2)
    if d > 0:        # nyumbani anaongoza, ugenini anafungwa
        mh *= max(0.5, 1.0 - P['lead_dn'] * n * late)
        ma *= 1.0 + P['trail_up'] * n * late * (1.0 + P['fav_trail'] * max(0.0, -rel))
    elif d < 0:      # ugenini anaongoza, nyumbani anafungwa
        ma *= max(0.5, 1.0 - P['lead_dn'] * n * late)
        mh *= 1.0 + P['trail_up'] * n * late * (1.0 + P['fav_trail'] * max(0.0, rel))
    rh, ra = min(st['reds_h'], 3), min(st['reds_a'], 3)
    mh *= (P['red_own'] ** rh) * (P['red_opp'] ** ra)
    ma *= (P['red_own'] ** ra) * (P['red_opp'] ** rh)
    # --- kujirekebisha: magoli yaliyoonekana dhidi ya yaliyotarajiwa hadi sasa (Gamma-Poisson)
    bh = ba = 1.0
    if elapsed > 0.03:
        k = max(0.5, P['bayes_k'])
        bh = _clip((k + st['gh']) / (k + lh * elapsed), P['bayes_lo'], P['bayes_hi'])
        ba = _clip((k + st['ga']) / (k + la * elapsed), P['bayes_lo'], P['bayes_hi'])
        mh *= bh
        ma *= ba
    used = False
    mom_used = False
    th, ta = _threat(st['stats_h']), _threat(st['stats_a'])
    if th is not None and ta is not None and elapsed > 0.03:
        w = _clip(minute / P['threat_warm'], 0.0, 1.0)
        for side in ('h', 'a'):
            t = th if side == 'h' else ta
            e = P['threat_k'] * (lh if side == 'h' else la) * elapsed
            x = _clip(math.log((t + 1.0) / (e + 1.0)), -P['threat_clip'], P['threat_clip'])
            f = math.exp(P['threat_beta'] * w * x)
            if side == 'h':
                mh *= f
            else:
                ma *= f
        used = True
        # --- momentum: nani anashambulia zaidi dakika za karibuni (dhidi ya kinachotarajiwa)
        rt = _recent_threat(st.get('key'), minute, th, ta, P['mom_window'], P['mom_min'])
        if rt is not None and (rt[0] + rt[1]) > 0.5:
            share = (rt[0] + 0.5) / (rt[0] + rt[1] + 1.0)
            base = lh / max(1e-9, lh + la)
            x = _clip(math.log(share / (1.0 - share)) - math.log(base / (1.0 - base)), -1.5, 1.5)
            wt = min(1.0, (rt[0] + rt[1]) / 3.0)
            f = math.exp(P['mom_beta'] * wt * x)
            mh *= f
            ma /= f
            mom_used = True
    return mh, ma, {'threat_used': used, 'threat_h': th, 'threat_a': ta, 'mom_used': mom_used, 'bayes_h': bh, 'bayes_a': ba, 'late': late}


# ----------------------------------------------------------------
# 5) Masoko
# ----------------------------------------------------------------
def _joint(l1, l2):
    return _pmf(l1), _pmf(l2)


def _result_probs(gh, ga, ph, pa):
    """P(nyumbani ashinde, sare, ugenini ashinde) ikiwa matokeo ya sasa ni (gh, ga) na magoli yanayobaki ni ph/pa."""
    hw = dr = aw = 0.0
    for i, a in enumerate(ph):
        for j, b in enumerate(pa):
            pr = a * b
            d = (gh + i) - (ga + j)
            if d > 0:
                hw += pr
            elif d < 0:
                aw += pr
            else:
                dr += pr
    return hw, dr, aw


def _total_over(gh, ga, ph, pa, k):
    """P(jumla ya magoli > k) kwa k = 0.5, 1.5, ..."""
    need = int(k + 0.5) - (gh + ga)         # magoli yanayobaki yanayohitajika (>=)
    if need <= 0:
        return 1.0
    tot = [0.0] * (2 * NMAX)
    for i, a in enumerate(ph):
        for j, b in enumerate(pa):
            tot[i + j] += a * b
    return max(0.0, 1.0 - sum(tot[:need]))


def _team_over(g, p, k):
    need = int(k + 0.5) - g
    if need <= 0:
        return 1.0
    return max(0.0, 1.0 - sum(p[:need]))


def _block(prefix, gh, ga, ph, pa, lines, out, with_result=True, with_btts=True, team_lines=(0.5, 1.5)):
    for k in lines:
        o = _total_over(gh, ga, ph, pa, k)
        out['%sgoals_over_%s' % (prefix, k)] = o
        out['%sgoals_under_%s' % (prefix, k)] = 1.0 - o
    if with_btts:
        by = (1.0 if gh > 0 else 1.0 - ph[0]) * (1.0 if ga > 0 else 1.0 - pa[0])
        out[prefix + 'btts_yes'] = by
        out[prefix + 'btts_no'] = 1.0 - by
    for k in team_lines:
        oh, oa = _team_over(gh, ph, k), _team_over(ga, pa, k)
        out['%shome_goals_over_%s' % (prefix, k)] = oh
        out['%shome_goals_under_%s' % (prefix, k)] = 1.0 - oh
        out['%saway_goals_over_%s' % (prefix, k)] = oa
        out['%saway_goals_under_%s' % (prefix, k)] = 1.0 - oa
    if with_result:
        hw, dr, aw = _result_probs(gh, ga, ph, pa)
        out[prefix + 'home_win'], out[prefix + 'draw'], out[prefix + 'away_win'] = hw, dr, aw
        out[prefix + 'dc_1x'], out[prefix + 'dc_x2'], out[prefix + 'dc_12'] = hw + dr, aw + dr, hw + aw


def _obs_dist(lower, known, exp_so_far, other_stats, minute, P):
    """Hesabu iliyoonekana (corners/kadi): ikijulikana -> [(k, 1.0)]. Isipojulikana, HAIFANYIWI 0 kwa nguvu:
    tunaipa uwezekano (miss_zero_w kuwa 0 ikiwa takwimu zingine zipo; vinginevyo makadirio ya Poisson ya kinachotarajiwa hadi sasa)."""
    lower = int(lower)
    if known:
        return [(lower, 1.0)]
    if minute <= 10:
        w0 = 1.0
    else:
        w0 = P['miss_zero_w'] if other_stats else 0.0
    dist = []
    if w0 > 0:
        dist.append((lower, w0))
    if w0 < 1.0:
        pe = _pmf(max(0.0, exp_so_far - lower), 25)
        for e, pr in enumerate(pe):
            if pr * (1.0 - w0) > 1e-4:
                dist.append((lower + e, (1.0 - w0) * pr))
    tot = sum(w for _, w in dist) or 1.0
    return [(k, w / tot) for k, w in dist]


def _count_market(prefix, lam_total, frem, fel, dist, a, lines_around=4):
    """Masoko ya jumla ya hesabu (corners/yellows): kasi ya pre-match + hesabu iliyoonekana (au mgawanyo wake). Mistari inazunguka makadirio ya mwisho."""
    exp_so_far = lam_total * fel
    parts, final_mean = [], 0.0
    for k, w in dist:
        mult = _clip((k + a) / (exp_so_far + a), 0.5, 2.0)
        rem = lam_total * frem * mult
        parts.append((k, w, _pmf(rem, 40)))
        final_mean += w * (k + rem)
    base = int(round(final_mean))
    first = min(k for k, _w in dist)
    out = {}
    for x in range(max(first, base - lines_around), base + lines_around + 1):
        p = 0.0
        for k, w, pm in parts:
            need = x + 1 - k
            p += w * (1.0 if need <= 0 else max(0.0, 1.0 - sum(pm[:need])))
        out['%s_over_%s' % (prefix, x + 0.5)] = p
    return out, final_mean


_OU_RE = re.compile(r'^(.*)_(over|under)_(\d+\.\d)$')


def _is_derived(k):
    """Soko linalotokana na jingine (under, btts_no, dc_*): halisahihishwi lenyewe."""
    return ('_under_' in k) or k.endswith('btts_no') or ('dc_' in k and k.split('dc_')[0] in ('', '1h_', '2h_'))


def _coherent(out):
    """Hakikisha masoko yote yanakubaliana kimantiki (hata baada ya calibration):
    over+under=1, 1X2 inajumlisha 1, DC kutoka 1X2, over inashuka kadri mstari unavyopanda, BTTS <= timu zote zifunge,
    jumla >= timu, goli linalofuata linajumlisha 1."""
    o = dict(out)
    fam = {}
    for k in o:
        m = _OU_RE.match(k)
        if m and m.group(2) == 'over':
            fam.setdefault(m.group(1), []).append((float(m.group(3)), k))

    def _mono():     # over inashuka kadri mstari unavyopanda: inua mistari ya chini hadi kiwango cha ya juu (haivunji mipaka ya mantiki)
        for f, rows in fam.items():
            rows.sort(reverse=True)
            top = 0.0
            for _line, k in rows:
                o[k] = max(o[k], top)
                top = o[k]

    def _bounds():   # BTTS <= timu zote zifunge; jumla >= timu; over1.5 >= BTTS (kila kipindi: '', '1h_', '2h_')
        for pre in ('', '1h_', '2h_'):
            hk, ak, by = pre + 'home_goals_over_0.5', pre + 'away_goals_over_0.5', pre + 'btts_yes'
            tk5, tk15 = pre + 'goals_over_0.5', pre + 'goals_over_1.5'
            if hk in o and ak in o and by in o:
                o[by] = min(o[by], o[hk], o[ak])
            if tk5 in o and hk in o and ak in o:
                o[tk5] = max(o[tk5], o[hk], o[ak])
            if tk15 in o and by in o:
                o[tk15] = max(o[tk15], o[by])
    _bounds()
    _mono()
    _bounds()
    _mono()
    # under / no = 1 - over / yes
    for k in list(o):
        m = _OU_RE.match(k)
        if m and m.group(2) == 'over':
            o['%s_under_%s' % (m.group(1), m.group(3))] = 1.0 - o[k]
        elif k.endswith('btts_yes'):
            o[k.replace('btts_yes', 'btts_no')] = 1.0 - o[k]
    # 1X2 inajumlisha 1; DC kutoka 1X2
    for pre in ('', '1h_', '2h_'):
        ks = (pre + 'home_win', pre + 'draw', pre + 'away_win')
        if all(k in o for k in ks):
            tot = sum(o[k] for k in ks)
            if tot > 1e-12:
                for k in ks:
                    o[k] = o[k] / tot
            o[pre + 'dc_1x'] = o[ks[0]] + o[ks[1]]
            o[pre + 'dc_x2'] = o[ks[2]] + o[ks[1]]
            o[pre + 'dc_12'] = o[ks[0]] + o[ks[2]]
    # goli linalofuata
    ng = ('next_goal_home', 'next_goal_away', 'no_more_goals')
    if all(k in o for k in ng):
        tot = sum(o[k] for k in ng)
        if tot > 1e-12:
            for k in ng:
                o[k] = o[k] / tot
    return o


def live_probs(priors, state, params=None, calib=None):
    """priors: probability za pre-match za mechi hii; state: matokeo ya state_from_event. -> {'ok', 'markets', 'info'}."""
    P = _p(params)
    if not state:
        return {'ok': False, 'reason': 'hakuna hali ya live'}
    lh, la, pinfo = fit_prior(priors, P)
    f1, f2, elapsed = remaining_fractions(state, P)
    mh, ma, minfo = multipliers(state, lh, la, elapsed, P)
    gh, ga = state['gh'], state['ga']
    out = {}
    # --- muda wote uliobaki
    ph, pa = _joint((f1 + f2) * lh * mh, (f1 + f2) * la * ma)
    _block('', gh, ga, ph, pa, (0.5, 1.5, 2.5, 3.5, 4.5), out, team_lines=(0.5, 1.5, 2.5))
    lam_rem = (f1 + f2) * (lh * mh + la * ma)
    hw_next = (lh * mh) / max(1e-9, (lh * mh + la * ma))
    p_any = 1.0 - math.exp(-lam_rem)
    out['next_goal_home'], out['next_goal_away'], out['no_more_goals'] = hw_next * p_any, (1.0 - hw_next) * p_any, 1.0 - p_any
    fn = fraction_next(state, 10, P)
    out['goal_next_10min'] = 1.0 - math.exp(-fn * (lh * mh + la * ma))
    # --- kipindi cha 1 (kinaendelea tu)
    per, _t, _d = _period_pos(state, P)
    if per == 1:
        h1, a1 = _joint(f1 * lh * mh, f1 * la * ma)
        _block('1h_', gh, ga, h1, a1, (0.5, 1.5), out, team_lines=())
        # --- kipindi cha 2 kabla hakijaanza: mabao 0-0 mwanzoni mwa kipindi
        h2, a2 = _joint(f2 * lh * mh, f2 * la * ma)
        _block('2h_', 0, 0, h2, a2, (0.5, 1.5, 2.5), out, team_lines=(0.5,))
    else:
        if state.get('ht') is not None:
            g2h, g2a = gh - state['ht'][0], ga - state['ht'][1]
            if g2h >= 0 and g2a >= 0:
                h2, a2 = _joint(f2 * lh * mh, f2 * la * ma)
                _block('2h_', g2h, g2a, h2, a2, (0.5, 1.5, 2.5), out, team_lines=(0.5,))
    # --- corners na yellow cards (mwendo wa muda wao wenyewe; hesabu isiyojulikana = uwezekano, si sifuri ya kulazimishwa)
    cinfo = {}
    Pc = dict(P)
    Pc['ramp'], Pc['share_1h'] = P['cnt_ramp'], P['cnt_share_1h']
    c1, c2, cel = remaining_fractions(state, Pc)
    sh_, sa_ = state['stats_h'], state['stats_a']
    other = bool(sh_) or bool(sa_)
    lc = _fit_count_line(priors or {}, 'corners', CORNER_LINES, 3.0, 20.0)
    if lc is not None:
        known_c = ('corners' in sh_) and ('corners' in sa_)
        obs_c = int(sh_.get('corners', 0) + sa_.get('corners', 0))
        dist = _obs_dist(obs_c, known_c, lc * cel, other, state['minute'], P)
        mk, fm = _count_market('corners', lc, c1 + c2, cel, dist, P['corner_a'])
        out.update(mk)
        cinfo['corners_final_mean'] = fm
        cinfo['corners_known'] = known_c
    ly = _fit_count_line(priors or {}, 'yellows', YELLOW_LINES, 0.8, 9.0)
    if ly is not None:
        known_y = bool(state.get('yel_stat'))
        dist = _obs_dist(state['yel_h'] + state['yel_a'], known_y, ly * cel, other, state['minute'], P)
        mk, fm = _count_market('yellows', ly, c1 + c2, cel, dist, P['yellow_a'])
        out.update(mk)
        cinfo['yellows_final_mean'] = fm
        cinfo['yellows_known'] = known_y
    # --- usahihishaji (L5): soko 'kuu' tu, lisiloamuliwa tayari; visivyo-kuu vinatokana na vikuu (angalia _coherent)
    if calib:
        mn = state['minute']
        band = 'e' if mn < 30 else ('m' if mn < 60 else 'l')
        for k in list(out):
            if _is_derived(k) or out[k] >= 0.9999 or out[k] <= 0.0001:
                continue
            c = calib.get(k + '@' + band) or calib.get(k)
            if c:
                try:
                    pr = _clip(out[k], 1e-6, 1 - 1e-6)
                    z = c[0] * math.log(pr / (1 - pr)) + c[1]
                    out[k] = 1.0 / (1.0 + math.exp(-z))
                except Exception:
                    pass
    out = _coherent(out)
    out = {k: _clip(v, 0.0, 1.0) for k, v in out.items()}
    info = {'lh_prior': lh, 'la_prior': la, 'prior': pinfo, 'rem_frac': f1 + f2, 'elapsed_frac': elapsed,
            'mult_home': mh, 'mult_away': ma, 'exp_rem_home': (f1 + f2) * lh * mh, 'exp_rem_away': (f1 + f2) * la * ma}
    info.update(minfo)
    info.update(cinfo)
    return {'ok': True, 'markets': out, 'info': info}