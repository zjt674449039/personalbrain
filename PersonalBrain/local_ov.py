"""Optional loopback semantic index. Keep all reverse lookups filtered by local state."""
import json, re, urllib.request, urllib.error, fcntl
from urllib.parse import urlencode
from brain import SCOPE, HOME, encode
URL='http://127.0.0.1:1933'

class LocalOnly(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args):return None
http=urllib.request.build_opener(urllib.request.ProxyHandler({}),LocalOnly())

def root(scope=None):
    return 'viking://resources/pb-' + ('global' if scope == 'global' else (scope or SCOPE))

def api(path, body=None, timeout=10, method=None):
    headers={'Content-Type':'application/json'}
    cfg=json.loads((HOME/'ov.conf').read_text())
    # OpenViking 0.6 api_key mode rejects root keys on tenant-scoped data APIs.
    key=cfg.get('client',{}).get('user_key') or cfg['server'].get('root_api_key')
    if key:headers['X-API-Key']=key
    data=None if body is None else encode(body).encode()
    req=urllib.request.Request(URL+path,data=data,headers=headers,method=method)
    with http.open(req,timeout=timeout) as resp: data=json.load(resp)
    if data.get('status') not in ('ok','success','healthy','ready',None) or data.get('error'): raise ValueError(data.get('status'))
    return data.get('result',data)

def find_scored(text, timeout=1.5, scope=None):
    R = root(scope)
    hits=api('/api/v1/search/find',{'query':text,'target_uri':R,'limit':8},timeout).get('resources',[])
    out=[]
    for h in hits:
        m=re.fullmatch(re.escape(R)+r'/((?:m[0-9a-f]{23})|(?:[0-9a-f]{24}))\.md', h.get('uri',''))
        if m and float(h.get('score',0))>=.48: out.append((m.group(1), float(h.get('score',0))))
    return out

def find(text, timeout=1.5, scope=None):
    return [i for i, s in find_scored(text, timeout, scope)]

def _put(uri, content):
    try: api('/api/v1/content/write',{'uri':uri,'mode':'create','content':content,'wait':False},20)
    except urllib.error.HTTPError as ex:
        if ex.code!=409: raise
        stored=api('/api/v1/content/read?'+urlencode({'uri':uri}))
        if isinstance(stored,dict):stored=stored.get('content')
        if not isinstance(stored,str) or stored.strip()!=content.strip():raise

def put(eid, brief, scope=None):
    _put(root(scope)+'/'+eid+'.md', brief)

def put_memory(mid, kind, text, tags, scope=None, rationale='', cluster=''):
    tag_s=' '.join('#'+str(t) for t in (tags or []))
    head = ('[%s|%s]' % (cluster, kind)) if cluster else ('[%s]' % kind)
    why = (' 原因/背景：' + rationale) if rationale else ''
    _put(root(scope)+'/'+mid+'.md', ('%s %s%s %s' % (head, text, why, tag_s)).strip()[:1200])

def delete(scope, filename):
    uri = root(scope) + '/' + filename
    api('/api/v1/resources?'+urlencode({'uri':uri,'recursive':'false','wait':'true'}), timeout=10, method='DELETE')

def sync(db, scope=None):
    import brain
    scope = scope or brain.db_scope(db)
    sdir = HOME / scope
    sdir.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (sdir/'sync.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        n=0
        rows=db.execute("SELECT id,brief FROM events WHERE state='active' AND synced=0 ORDER BY ts LIMIT 20").fetchall()
        for r in rows:
            if (sdir/'paused').exists(): break
            put(r['id'], (r['brief'] or '')[:1000], scope)
            with db: db.execute('UPDATE events SET synced=1 WHERE id=?',(r['id'],))
            n+=1
        mems=db.execute("SELECT id,kind,text,tags,rationale,cluster FROM memories WHERE state='active' AND synced=0 ORDER BY ts LIMIT 20").fetchall()
        for m in mems:
            if (sdir/'paused').exists(): break
            try: tags=json.loads(m['tags'] or '[]')
            except Exception: tags=[]
            put_memory(m['id'], m['kind'], m['text'], tags, scope, m['rationale'] or '', m['cluster'] or '')
            with db: db.execute('UPDATE memories SET synced=1 WHERE id=?',(m['id'],))
            n+=1
        return n
