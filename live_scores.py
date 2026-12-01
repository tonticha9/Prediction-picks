"""
live_scores.py: plugin (v3, Dec 1 2026) - HATUA K: matokeo ya LIVE kwenye Dashboard, Zijazo na Value Bets.

Mechi ikianza, kando ya jina la mechi (na juu ya "Other Picks", na kila safu ya Value Bets) inatokea alama nyekundu,
mf. "LIVE 1-0 · 56'" (au "HT 0-0"), na inasasishwa kila dakika hadi mechi iishe ("FT 2-1").
Picks, probability na kila kitu kingine hakibadilishwi: ni alama tu ya matokeo.

Jinsi inavyofanya kazi (nyepesi kwa API):
  - Ukurasa unaomba POST /api/live-scores TU kwa mechi ambazo muda wake umefika (kuanzia dakika 10 kabla ya kuanza hadi saa 3:30 baada).
    Hakuna mechi iliyo kwenye muda huo = hakuna ombi kwa API.
  - Seva inaita AllSportsAPI (met=Livescore) mara moja tu kwa sekunde LIVE_SCORES_TTL (60), na matokeo yanagawanywa kwa kila mtazamaji.
  - Kikomo cha simu kwa siku: LIVE_SCORES_MAX_CALLS (1200). API ikiwa chini, alama ya mwisho inaendelea kuonekana hadi dakika 5.
  - Majina ya timu yanalinganishwa kwa majina rasmi (team_names) na, ikishindikana, kwa ufanano mkubwa.
Render env: LIVE_SCORES_OFF=1 inazima plugin hii kabisa. Kosa lolote halivunji ukurasa.
v2: (1) jina la mechi sasa linasomwa hata ligi tag (NEW · League One) ikiwa ndani ya kichwa; (2) tarehe ya kuanza inasomwa kwa muundo wa
    '01 Dec 2026 · 22:00 EAT'; (3) majina mafupi ya ligi 5 ('Peterboro' = 'Peterborough United') yanalingana kwa mwanzo wa jina;
    (4) ukurasa wa uchunguzi /admin/live-debug (admin tu).
v3: 'requests' haipo kwenye requirements.txt ya Render (ilisababisha kosa 500 na alama kutoonekana); sasa inatumia urllib (Python yenyewe).
    Ukurasa wa debug hauvunjiki tena: kosa lolote linaonyeshwa kwenye ukurasa wenyewe.
"""
import difflib
import json
import os
import re
import threading
import time
from datetime import datetime

from flask import jsonify, request

BASE_URL = 'https://apiv2.allsportsapi.com/football/'
TZ = 'Africa/Dar_es_Salaam'
SCRIPT_MARK = 'lsx-live-v1'
PAGES = ('/', '/upcoming', '/value-bets')

_LOCK = threading.Lock()
_CACHE = {'t': 0.0, 'list': [], 'ok': False, 'day': '', 'calls': 0, 'err': '', 'raw_n': 0, 'raw': [], 'at': ''}


def _env_i(name, default):
    try:
        return int(float(os.environ.get(name, default)))
    except Exception:
        return int(default)


def _redact(text):
    return re.sub(r'(APIkey=)[^&\s)]+', r'\1***', str(text))


def team_key(name):
    try:
        from fixture_times import team_key as tk
        return tk(name)
    except Exception:
        pass
    try:
        import team_names
        c = team_names.canon(str(name or '').strip())
    except Exception:
        c = str(name or '')
    return re.sub(r'[^a-z0-9]+', '', str(c).lower())


def _score(res):
    m = re.match(r'^\s*(\d+)\s*-\s*(\d+)\s*$', str(res or ''))
    return f'{m.group(1)}-{m.group(2)}' if m else None


def parse_live(result):
    """Orodha ya matokeo ya API -> [{hk, ak, score, minute, st}] kwa mechi zinazoendelea (st='live'|'ht') au zilizoisha (st='ft')."""
    out = []
    for ev in result or []:
        try:
            status = str(ev.get('event_status') or '').strip()
            live = str(ev.get('event_live') or '0').strip() == '1'
            low = status.lower()
            score = _score(ev.get('event_final_result'))
            if live:
                if 'half' in low or low in ('ht', 'halftime'):
                    st, minute = 'ht', 'HT'
                else:
                    st = 'live'
                    d = re.sub(r'[^0-9+]', '', status)
                    minute = (d + "'") if d else 'LIVE'
                score = score or '0-0'
            elif low in ('finished', 'after pen.', 'after extra time', 'ft', 'aet'):
                if not score:
                    continue
                st, minute = 'ft', 'FT'
            else:
                continue
            out.append({'hk': team_key(ev.get('event_home_team')), 'ak': team_key(ev.get('event_away_team')),
                        'score': score, 'minute': minute, 'st': st})
        except Exception:
            continue
    return out


def _same(a, b):
    """Majina mawili (funguo) yanafanana: sawa kabisa, moja ni mwanzo wa lingine (herufi 5+: 'peterboro' / 'peterboroughunited'), au ufanano >= 0.86."""
    if not a or not b:
        return False
    if a == b:
        return True
    if min(len(a), len(b)) >= 5 and (a.startswith(b) or b.startswith(a)):
        return True
    return difflib.SequenceMatcher(None, a, b).ratio() >= 0.86


def match_pairs(pairs, live_list):
    """pairs: [[home, away], ...] -> {'home|away': {score, minute, st}}. Kwanza ufunguo kamili, kisha ufanano (pande zote mbili lazima zifanane)."""
    by_key = {(x['hk'], x['ak']): x for x in live_list}
    res = {}
    for h, a in pairs:
        hk, ak = team_key(h), team_key(a)
        x = by_key.get((hk, ak))
        if x is None and hk and ak:
            for (lh, la), cand in by_key.items():
                if _same(hk, lh) and _same(ak, la):
                    x = cand
                    break
        if x is not None:
            res[f'{h}|{a}'] = {'score': x['score'], 'minute': x['minute'], 'st': x['st']}
    return res


def _http_json(url, params, timeout):
    """GET + JSON kwa maktaba ya Python yenyewe (urllib): app ya Render haina 'requests'."""
    import urllib.parse
    import urllib.request
    req = urllib.request.Request(url + '?' + urllib.parse.urlencode(params),
                                 headers={'User-Agent': 'Mozilla/5.0 (compatible; BraitonPicks/1.0)', 'Accept': 'application/json'})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode('utf-8'))


def fetch_live(ns, requests_mod=None):
    """Orodha ya live (imehifadhiwa sekunde TTL). Inaita API mara moja tu hata watu wengi wakiomba."""
    ttl = _env_i('LIVE_SCORES_TTL', 60)
    now = time.time()
    if now - _CACHE['t'] < ttl:
        return _CACHE['list'], _CACHE['ok']
    with _LOCK:
        now = time.time()
        if now - _CACHE['t'] < ttl:
            return _CACHE['list'], _CACHE['ok']
        today = datetime.utcnow().strftime('%Y-%m-%d')
        if _CACHE['day'] != today:
            _CACHE['day'], _CACHE['calls'] = today, 0
        if _CACHE['calls'] >= _env_i('LIVE_SCORES_MAX_CALLS', 1200):
            _CACHE['t'] = now
            return _CACHE['list'], False
        key = None
        try:
            key = ns['ApiConfig'].get().api_key
        except Exception:
            pass
        key = key or os.environ.get('ALLSPORTSAPI_KEY')
        if not key:
            _CACHE['t'] = now
            return _CACHE['list'], False
        _CACHE['calls'] += 1
        try:
            params = {'met': 'Livescore', 'APIkey': key, 'timezone': TZ}
            if requests_mod is not None:      # kwa majaribio tu
                r = requests_mod.get(BASE_URL, params=params, timeout=12)
                r.raise_for_status()
                data = r.json()
            else:
                data = _http_json(BASE_URL, params, 12)
            res = data.get('result') if isinstance(data, dict) else None
            _CACHE.update(err='', at=datetime.utcnow().strftime('%H:%M:%S'),
                          raw_n=len(res) if isinstance(res, list) else 0,
                          raw=[{k: ev.get(k) for k in ('event_home_team', 'event_away_team', 'event_live', 'event_status', 'event_final_result')}
                               for ev in (res or [])[:3]] if isinstance(res, list) else [])
            if str(data.get('success')) == '1':
                _CACHE.update(list=parse_live(res), ok=True, t=now)
            else:
                # hakuna mechi live (API inaweza kujibu success=0): orodha tupu ni jibu sahihi
                _CACHE.update(list=[], ok=True, t=now)
        except Exception as e:
            print(f'[live_scores] API imeshindwa: {type(e).__name__}: {_redact(e)}')
            _CACHE['err'] = f'{type(e).__name__}: {_redact(e)}'[:300]
            _CACHE['ok'] = False
            _CACHE['t'] = now - ttl + 15   # jaribu tena baada ya sekunde 15
        return _CACHE['list'], _CACHE['ok']


JS = r"""
<style>.lsx-b{display:inline-block;margin:4px 0;padding:2px 9px;border-radius:10px;background:#c0392b;color:#fff;font-size:12px;font-weight:700;letter-spacing:.3px}
.lsx-b i{font-style:normal;display:inline-block;width:7px;height:7px;border-radius:50%;background:#fff;margin-right:5px;animation:lsxp 1.2s infinite}
@keyframes lsxp{0%{opacity:1}50%{opacity:.25}100%{opacity:1}}</style>
<script>/* lsx-live-v1 */
(function(){
if(window.__lsxLive)return;window.__lsxLive=1;
var items=[];
function ownText(e){var s='';Array.prototype.forEach.call(e.childNodes,function(n){if(n.nodeType===3)s+=n.nodeValue;});return s.replace(/\s+/g,' ').trim();}
var MON={jan:1,feb:2,mar:3,apr:4,may:5,jun:6,jul:7,aug:8,sep:9,oct:10,nov:11,dec:12};
function p2(x){return ('0'+x).slice(-2);}
function koMs(scope){
  var m=scope&&scope.querySelector('.match-meta');
  if(!m)return null;
  var tx=m.textContent||'',d=null,r=/(\d{4})-(\d{2})-(\d{2}).*?(\d{1,2}):(\d{2})\s*EAT/.exec(tx);
  if(r){d=[r[1],r[2],r[3],r[4],r[5]];}
  else{
    r=/(\d{1,2})\s+([A-Za-z]{3})[A-Za-z]*\s+(\d{4}).*?(\d{1,2}):(\d{2})\s*EAT/.exec(tx);
    if(r&&MON[r[2].toLowerCase()])d=[r[3],p2(MON[r[2].toLowerCase()]),p2(r[1]),r[4],r[5]];
  }
  if(!d)return null;
  var t=Date.parse(d[0]+'-'+d[1]+'-'+d[2]+'T'+p2(d[3])+':'+d[4]+':00+03:00');
  return isNaN(t)?null:t;
}
function collect(){
  var seen=[];
  document.querySelectorAll('.match-teams, div[style*="font-weight:700"]').forEach(function(el){
    var t=ownText(el),i=t.indexOf(' vs ');
    if(i<1||seen.indexOf(el)>=0)return;seen.push(el);
    var scope=el.closest('.match-card')||el.closest('.value-row')||el.parentNode;
    items.push({el:el,scope:scope,h:t.slice(0,i).trim(),a:t.slice(i+4).trim(),ko:koMs(scope),badges:[],seen:false});
  });
}
function maybeLive(it){
  if(it.ko===null)return true;
  var n=Date.now();
  return n>=it.ko-10*60000&&n<=it.ko+210*60000;
}
function clear(it){it.badges.forEach(function(b){if(b.parentNode)b.parentNode.removeChild(b);});it.badges=[];}
function mk(txt){var s=document.createElement('div');s.className='lsx-b';s.innerHTML=txt;return s;}
function render(it,info){
  clear(it);
  if(!info)return;
  it.seen=true;
  var lab=info.st==='ft'?'FT':(info.st==='ht'?'HT':'LIVE');
  var html=(info.st==='ft'?'':'<i></i>')+lab+' '+info.score+(info.st==='live'?' &middot; '+info.minute:'');
  var b1=mk(html);it.el.insertAdjacentElement('afterend',b1);it.badges.push(b1);
  var tg=it.scope&&it.scope.querySelector&&it.scope.querySelector('.toggle-picks');
  if(tg&&tg.parentNode){var b2=mk(html);tg.parentNode.insertBefore(b2,tg);it.badges.push(b2);}
}
function tick(){
  if(document.hidden){setTimeout(tick,30000);return;}
  var act=items.filter(maybeLive);
  if(!act.length){setTimeout(tick,120000);return;}
  var seen={},pairs=[];
  act.forEach(function(it){var k=it.h+'|'+it.a;if(!seen[k]){seen[k]=1;pairs.push([it.h,it.a]);}});
  fetch('/api/live-scores',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({pairs:pairs.slice(0,80)})})
   .then(function(r){return r.json();})
   .then(function(d){
     var live=(d&&d.live)||{};
     act.forEach(function(it){
       var info=live[it.h+'|'+it.a];
       if(info){render(it,info);it.last=info;}
       else if(it.seen&&it.last&&it.ko!==null&&Date.now()>it.ko+165*60000&&it.last.st!=='ft'){it.last={st:'ft',score:it.last.score,minute:'FT'};render(it,it.last);}
     });
   }).catch(function(){}).then(function(){setTimeout(tick,60000);});
}
function start(){collect();if(items.length)tick();}
if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',start);else start();
})();
</script>
"""


def _has_key(ns):
    try:
        return bool(ns['ApiConfig'].get().api_key)
    except Exception:
        return bool(os.environ.get('ALLSPORTSAPI_KEY'))


def register(app, admin_only, app_ns):
    if os.environ.get('LIVE_SCORES_OFF', '0').strip() == '1':
        print('[live_scores] imezimwa (LIVE_SCORES_OFF=1).')
        return

    @app.route('/api/live-scores', methods=['POST'])
    def api_live_scores():
        try:
            body = request.get_json(silent=True) or {}
            pairs = []
            for p in (body.get('pairs') or [])[:80]:
                if isinstance(p, (list, tuple)) and len(p) == 2:
                    pairs.append([str(p[0])[:60], str(p[1])[:60]])
            if not pairs:
                return jsonify({'ok': True, 'live': {}})
            live_list, ok = fetch_live(app_ns)
            return jsonify({'ok': ok, 'live': match_pairs(pairs, live_list)})
        except Exception as e:
            print(f'[live_scores] route imeshindwa: {type(e).__name__}: {_redact(e)}')
            return jsonify({'ok': False, 'live': {}})

    @app.route('/admin/live-debug')
    @admin_only
    def admin_live_debug():
        try:
            return _live_debug_html()
        except Exception:
            import traceback
            from html import escape
            return ('<pre style="white-space:pre-wrap;font-size:12px">live-debug imeshindwa:\n%s</pre>'
                    % escape(_redact(traceback.format_exc())))

    def _live_debug_html():
        from html import escape
        force = request.args.get('refresh') == '1'
        if force:
            _CACHE['t'] = 0.0
        live_list, ok = fetch_live(app_ns)
        rows = []
        try:
            df = app_ns['get_data']()['predictions']
            pairs = sorted({(str(h), str(a)) for h, a in zip(df['HomeTeam'], df['AwayTeam'])})
        except Exception:
            pairs = []
        for x in live_list:
            hit = [f'{h} vs {a}' for h, a in pairs if _same(team_key(h), x['hk']) and _same(team_key(a), x['ak'])]
            rows.append('<tr><td>%s vs %s</td><td>%s %s</td><td>%s</td></tr>' % (
                escape(x['hk']), escape(x['ak']), escape(x['score']), escape(x['minute']),
                ('✅ ' + escape(hit[0])) if hit else '<span style="color:#c0392b">hakuna mechi ya picks yenye jina hili</span>'))
        raw = escape(json.dumps(_CACHE.get('raw') or [], ensure_ascii=False, indent=1))
        html = ('<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
                '<title>Live debug</title><style>body{font-family:system-ui;margin:12px}td,th{border:1px solid #ccc;padding:4px 6px;font-size:13px}table{border-collapse:collapse}</style></head><body>'
                '<p><a href="/admin">&larr; Admin</a> &nbsp; <a href="/admin/live-debug?refresh=1">Onyesha upya (inaita API)</a></p>'
                '<h3>Live scores: uchunguzi</h3>'
                '<p>Plugin: <b>imewashwa</b> &middot; API key: <b>%s</b> &middot; jibu la mwisho la API: <b>%s</b> (saa %s UTC) &middot; simu leo: <b>%d</b>/%d</p>'
                '<p>Matukio yote yaliyorudishwa na API: <b>%d</b> &middot; yanayoonekana live/FT: <b>%d</b> &middot; kosa: %s</p>'
                '<table><tr><th>Mechi (majina ya API)</th><th>Matokeo</th><th>Inalingana na pick ya app?</th></tr>%s</table>'
                '<p>Mifano 3 ya kwanza ya data ya API (sehemu muhimu):</p><pre style="font-size:12px;background:#f4f4f4;padding:6px">%s</pre>'
                '</body></html>') % (
            'ipo' if (app_ns.get('ApiConfig') and _has_key(app_ns)) else '<span style="color:#c0392b">HAIPO</span>',
            'sawa' if ok else '<span style="color:#c0392b">imeshindwa</span>', _CACHE.get('at') or '-',
            _CACHE.get('calls', 0), _env_i('LIVE_SCORES_MAX_CALLS', 1200),
            _CACHE.get('raw_n', 0), len(live_list), escape(_CACHE.get('err') or '-'),
            ''.join(rows) or '<tr><td colspan="3">Hakuna mechi live wala zilizoisha sasa hivi kwenye API.</td></tr>', raw)
        return html

    @app.after_request
    def lsx_inject(resp):
        try:
            if (request.method == 'GET' and request.path in PAGES and resp.status_code == 200
                    and resp.mimetype == 'text/html'):
                body = resp.get_data(as_text=True)
                if SCRIPT_MARK not in body and '</body>' in body:
                    i = body.rfind('</body>')
                    resp.set_data(body[:i] + JS + body[i:])
        except Exception:
            pass
        return resp