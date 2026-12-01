"""
live_scores.py: plugin (v1, Dec 1 2026) - HATUA K: matokeo ya LIVE kwenye Dashboard, Zijazo na Value Bets.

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
_CACHE = {'t': 0.0, 'list': [], 'ok': False, 'day': '', 'calls': 0}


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


def match_pairs(pairs, live_list):
    """pairs: [[home, away], ...] -> {'home|away': {score, minute, st}}. Kwanza ufunguo kamili, kisha ufanano mkubwa (>=0.86 pande zote mbili)."""
    by_key = {(x['hk'], x['ak']): x for x in live_list}
    res = {}
    for h, a in pairs:
        hk, ak = team_key(h), team_key(a)
        x = by_key.get((hk, ak))
        if x is None and hk and ak:
            for (lh, la), cand in by_key.items():
                if (difflib.SequenceMatcher(None, hk, lh).ratio() >= 0.86
                        and difflib.SequenceMatcher(None, ak, la).ratio() >= 0.86):
                    x = cand
                    break
        if x is not None:
            res[f'{h}|{a}'] = {'score': x['score'], 'minute': x['minute'], 'st': x['st']}
    return res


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
        rq = requests_mod
        if rq is None:
            import requests as rq
        _CACHE['calls'] += 1
        try:
            r = rq.get(BASE_URL, params={'met': 'Livescore', 'APIkey': key, 'timezone': TZ}, timeout=12)
            r.raise_for_status()
            data = r.json()
            if str(data.get('success')) == '1':
                _CACHE.update(list=parse_live(data.get('result')), ok=True, t=now)
            else:
                # hakuna mechi live (API inaweza kujibu success=0): orodha tupu ni jibu sahihi
                _CACHE.update(list=[], ok=True, t=now)
        except Exception as e:
            print(f'[live_scores] API imeshindwa: {type(e).__name__}: {_redact(e)}')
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
function ownText(e){var n=e.childNodes;if(n.length===1&&n[0].nodeType===3)return n[0].nodeValue.replace(/\s+/g,' ').trim();return '';}
function koMs(scope){
  var m=scope&&scope.querySelector('.match-meta');
  if(!m)return null;
  var r=/(\d{4}-\d{2}-\d{2}).*?(\d{1,2}):(\d{2})\s*EAT/.exec(m.textContent||'');
  if(!r)return null;
  var t=Date.parse(r[1]+'T'+('0'+r[2]).slice(-2)+':'+r[3]+':00+03:00');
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