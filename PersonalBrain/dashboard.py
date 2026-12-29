"""Local dashboard for PersonalBrain (loopback only, port 8765, token/cookie protected)."""
import contextlib, datetime, json, os, secrets, socket, sqlite3, subprocess, time, urllib.request
from pathlib import Path
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
import brain

BASE = Path(__file__).resolve().parent
app = FastAPI(title='PersonalBrain Dashboard')

SERVICES = [
    ('ollama', 'Ollama 本地模型', 11434, 'bge-m3 · qwen2.5:3b'),
    ('ov', 'OpenViking', 1933, None),
    ('dashboard', '运行看板', 8765, None),
    ('worker', '整理 worker', None, None),
    ('sync', '同步任务', None, None),
]


def get_token():
    brain.HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
    tf = brain.HOME / 'dashboard.token'
    try:
        v = tf.read_text().strip()
        if len(v) >= 16:
            return v
    except OSError:
        pass
    v = secrets.token_urlsafe(24)
    tf.write_text(v)
    os.chmod(tf, 0o600)
    return v


def check_auth(req: Request):
    expected = get_token()
    cand = req.headers.get('x-pb-token') or ''
    if not cand:
        auth = req.headers.get('authorization') or ''
        if auth.lower().startswith('bearer '):
            cand = auth[7:].strip()
    if not cand:
        cand = req.query_params.get('token') or ''
    if not cand:
        cand = req.cookies.get('pb_token') or ''
    if not cand or not secrets.compare_digest(cand, expected):
        raise HTTPException(401, 'Unauthorized: missing or invalid dashboard token')


def tcp_check(port, timeout=0.4):
    t = time.monotonic()
    try:
        with socket.create_connection(('127.0.0.1', port), timeout=timeout):
            return True, round((time.monotonic() - t) * 1000, 1)
    except OSError:
        return False, None


def launchd_info(name):
    uid = os.getuid()
    label = 'local.personalbrain.' + name
    try:
        out = subprocess.run(['launchctl', 'print', f'gui/{uid}/{label}'], capture_output=True, text=True, timeout=2).stdout
    except Exception:
        return {}
    info = {}
    for line in out.splitlines():
        line = line.strip()
        for key in ('state', 'pid', 'runs', 'last exit code'):
            if line.startswith(key + ' = '):
                info[key.replace(' ', '_')] = line.split(' = ', 1)[1]
    return info


def ollama_ps(port):
    try:
        req = urllib.request.Request(f'http://127.0.0.1:{port}/api/ps')
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=0.6) as r:
            models = json.load(r).get('models') or []
        return [{'name': m.get('name'), 'size': m.get('size'), 'expires_at': m.get('expires_at')} for m in models]
    except Exception:
        return []


def ov_health():
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open('http://127.0.0.1:1933/health', timeout=0.8) as r:
            d = json.load(r)
        return {'ok': bool(d.get('healthy')), 'version': d.get('version'), 'auth_mode': d.get('auth_mode')}
    except Exception:
        return {'ok': False}


def _project_ctx():
    proj = brain.resolve_project(BASE.parent)
    sc = brain.scope_of(proj)
    return proj, sc, brain.HOME / sc


def overview():
    proj, sc, sdir = _project_ctx()
    paused = (sdir / 'paused').exists()
    services = []
    for name, title, port, model in SERVICES:
        ok, latency = tcp_check(port) if port else (None, None)
        ld = launchd_info(name)
        item = {'name': name, 'title': title, 'port': port, 'model': model, 'ok': ok, 'latency_ms': latency,
                'state': ld.get('state', 'unknown'), 'pid': ld.get('pid'), 'runs': ld.get('runs'),
                'last_exit': ld.get('last_exit_code')}
        if port and name.startswith('ollama') and ok:
            item['loaded'] = ollama_ps(port)
        services.append(item)

    stats = {'total': 0, 'active': 0, 'archived': 0, 'pending': 0, 'today': 0, 'by_agent': {}, 'by_role': {},
             'daily': [], 'jsonl_bytes': 0, 'jsonl_files': 0, 'last_event_ts': None,
             'memories_total': 0, 'memories_active': 0, 'memories_superseded': 0, 'memories_archived': 0,
             'global_memories_active': 0, 'unprocessed': 0,
             'jobs_queued': 0, 'jobs_running': 0, 'jobs_failed': 0, 'jobs_done': 0}
    recent = []
    memories = []
    cluster_counts = {}
    try:
        with contextlib.closing(brain.connect_named(sc)) as db:
            stats['total'] = db.execute('SELECT count(*) FROM events').fetchone()[0]
            stats['active'] = db.execute("SELECT count(*) FROM events WHERE state='active'").fetchone()[0]
            stats['archived'] = db.execute("SELECT count(*) FROM events WHERE state='archived'").fetchone()[0]
            stats['pending'] = db.execute("SELECT count(*) FROM events WHERE state='active' AND synced=0").fetchone()[0]
            today0 = datetime.datetime.combine(datetime.date.today(), datetime.time()).timestamp()
            stats['today'] = db.execute('SELECT count(*) FROM events WHERE ts>=?', (today0,)).fetchone()[0]
            for r in db.execute('SELECT agent, count(*) c FROM events GROUP BY agent ORDER BY c DESC'):
                stats['by_agent'][r['agent']] = r['c']
            for r in db.execute('SELECT role, count(*) c FROM events GROUP BY role ORDER BY c DESC'):
                stats['by_role'][r['role']] = r['c']
            stats['last_event_ts'] = db.execute('SELECT max(ts) FROM events').fetchone()[0]
            base = datetime.date.today()
            counts = {}
            for r in db.execute('SELECT ts FROM events WHERE ts>=?', (today0 - 13 * 86400,)):
                d = datetime.date.fromtimestamp(r['ts']).isoformat()
                counts[d] = counts.get(d, 0) + 1
            stats['daily'] = [{'date': (base - datetime.timedelta(days=i)).isoformat(),
                               'count': counts.get((base - datetime.timedelta(days=i)).isoformat(), 0)} for i in range(13, -1, -1)]
            for r in db.execute('SELECT id,ts,agent,session,role,text,brief,weight,state,synced FROM events ORDER BY ts DESC LIMIT 40'):
                item = dict(r)
                item['date'] = datetime.datetime.fromtimestamp(r['ts']).strftime('%m-%d %H:%M')
                item['brief'] = (r['brief'] or r['text'] or '')[:120]
                item.pop('text', None)
                recent.append(item)
            for r in db.execute("SELECT * FROM memories ORDER BY ts DESC LIMIT 40"):
                item = dict(r)
                item['scope'] = 'project'
                item['date'] = datetime.datetime.fromtimestamp(r['ts']).strftime('%m-%d %H:%M')
                try: item['tags'] = json.loads(r['tags'] or '[]')
                except Exception: item['tags'] = []
                try: item['sources'] = json.loads(r['sources'] or '[]')
                except Exception: item['sources'] = []
                item['pinned'] = bool(r['pinned'])
                if item['state'] == 'active' and item.get('cluster'):
                    cluster_counts[item['cluster']] = cluster_counts.get(item['cluster'], 0) + 1
                memories.append(item)
            for r in db.execute('SELECT state, count(*) c FROM memories GROUP BY state'):
                stats['memories_' + r['state']] = r['c']
                stats['memories_total'] += r['c']
            stats['unprocessed'] = db.execute("SELECT count(*) FROM events WHERE processed=0 AND state='active'").fetchone()[0]
            for r in db.execute('SELECT status, count(*) c FROM jobs GROUP BY status'):
                stats['jobs_' + r['status']] = r['c']
        if (brain.HOME / 'global' / 'events.db').exists():
            with contextlib.closing(brain.connect_named('global')) as gdb:
                stats['global_memories_active'] = gdb.execute("SELECT count(*) FROM memories WHERE state='active'").fetchone()[0]
                for r in gdb.execute("SELECT * FROM memories ORDER BY ts DESC LIMIT 20"):
                    item = dict(r)
                    item['scope'] = 'global'
                    item['date'] = datetime.datetime.fromtimestamp(r['ts']).strftime('%m-%d %H:%M')
                    try: item['tags'] = json.loads(r['tags'] or '[]')
                    except Exception: item['tags'] = []
                    try: item['sources'] = json.loads(r['sources'] or '[]')
                    except Exception: item['sources'] = []
                    item['pinned'] = bool(r['pinned'])
                    if item['state'] == 'active' and item.get('cluster'):
                        cluster_counts[item['cluster']] = cluster_counts.get(item['cluster'], 0) + 1
                    memories.append(item)
    except sqlite3.Error as exc:
        stats['error'] = str(exc)

    memories.sort(key=lambda x: (1 if x.get('pinned') else 0, x.get('ts') or 0), reverse=True)
    for f in sdir.glob('*.jsonl'):
        try:
            stats['jsonl_bytes'] += f.stat().st_size
            stats['jsonl_files'] += 1
        except OSError:
            pass

    clusters = [{'name': k, 'count': v} for k, v in sorted(cluster_counts.items(), key=lambda x: x[1], reverse=True)]
    return {'now': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'), 'project': str(proj),
            'scope': sc, 'store': str(sdir), 'scopes': brain.all_scopes(), 'paused': paused, 'services': services,
            'openviking': ov_health(), 'stats': stats, 'clusters': clusters, 'recent': recent, 'memories': memories[:50]}


@app.get('/', response_class=HTMLResponse)
def index(req: Request):
    resp = HTMLResponse((BASE / 'dashboard.html').read_text(encoding='utf-8'))
    qtok = req.query_params.get('token') or ''
    if qtok and secrets.compare_digest(qtok, get_token()):
        resp.set_cookie('pb_token', qtok, httponly=True, samesite='strict', path='/')
    return resp


@app.get('/manifest.json')
def manifest():
    return JSONResponse({
        'name': 'PersonalBrain 记忆中心',
        'short_name': 'PersonalBrain',
        'start_url': '/',
        'display': 'standalone',
        'background_color': '#f4f5f7',
        'theme_color': '#4f46e5',
    })


@app.post('/api/auth')
async def api_auth(req: Request):
    body = await req.json()
    tok = str(body.get('token') or '').strip()
    if not tok or not secrets.compare_digest(tok, get_token()):
        raise HTTPException(401, 'invalid token')
    resp = JSONResponse({'ok': True})
    resp.set_cookie('pb_token', tok, httponly=True, samesite='strict', path='/')
    return resp


@app.get('/api/overview')
def api_overview(req: Request):
    check_auth(req)
    return JSONResponse(overview())


@app.get('/api/search')
def api_search(req: Request, q: str = ''):
    check_auth(req)
    q = q.strip()
    if not q:
        return JSONResponse({'query': q, 'hits': []})
    _, sc, _ = _project_ctx()
    ids = []
    try:
        from local_ov import find
        ids = list(find(brain.clean(q)[:512], timeout=1.5, scope=sc))
        ids += list(find(brain.clean(q)[:512], timeout=1.5, scope='global'))
    except Exception:
        pass
    with contextlib.closing(brain.connect_named(sc)) as db:
        hits = brain.recall(db, q, None, ids)
    return JSONResponse({'query': q, 'semantic_ids': ids, 'hits': hits})


@app.post('/api/remember')
async def api_remember(req: Request):
    check_auth(req)
    body = await req.json()
    text = str(body.get('text') or '').strip()
    scope = 'global' if body.get('scope') == 'global' else 'project'
    if not text:
        raise HTTPException(400, 'empty text')
    _, sc, _ = _project_ctx()
    target_sc = 'global' if scope == 'global' else sc
    with contextlib.closing(brain.connect_named(target_sc)) as db:
        eid = brain.capture(db, 'dashboard', 'web', 'user', text, secrets.token_hex(8))
    return JSONResponse({'id': eid, 'scope': scope})


@app.get('/api/event/{eid}')
def api_event(req: Request, eid: str):
    check_auth(req)
    _, sc, _ = _project_ctx()
    with contextlib.closing(brain.connect_named(sc)) as db:
        d = brain.trace_target(db, eid)
    if not d or d.get('type') != 'event':
        raise HTTPException(404, 'not found')
    d['date'] = datetime.datetime.fromtimestamp(d['ts']).strftime('%Y-%m-%d %H:%M:%S')
    return JSONResponse(d)


@app.post('/api/event/{eid}/{action}')
def api_state(req: Request, eid: str, action: str):
    check_auth(req)
    if action not in ('forget', 'restore'):
        raise HTTPException(400, 'bad action')
    _, sc, _ = _project_ctx()
    with contextlib.closing(brain.connect_named(sc)) as db:
        n = brain.set_event_state(db, eid, action, log_op=True)
    return JSONResponse({'id': eid, 'state': 'archived' if action == 'forget' else 'active', 'changed': n})


@app.get('/api/memory/{mid}')
def api_memory(req: Request, mid: str):
    check_auth(req)
    _, sc, _ = _project_ctx()
    with contextlib.closing(brain.connect_named(sc)) as db:
        tr = brain.trace_target(db, mid)
        if not tr or tr.get('type') != 'memory':
            raise HTTPException(404, 'not found')
        mdb = brain.connect_named('global') if tr['scope'] == 'global' else db
        try:
            m = mdb.execute('SELECT * FROM memories WHERE id=?', (mid,)).fetchone()
            d = dict(m)
        finally:
            if tr['scope'] == 'global':
                mdb.close()
    d['scope'] = tr['scope']
    d['date'] = tr['date']
    d['tags'] = tr['tags']
    d['pinned'] = tr['pinned']
    d['rationale'] = tr['rationale']
    d['cluster'] = tr['cluster']
    d['history'] = tr['history']
    cur_ver = d.get('version') or 1
    d['previous'] = [h for h in tr['history'] if h['id'] != mid and (h.get('version') or 1) <= cur_ver and h['state'] == 'superseded']
    newer = [h for h in tr['history'] if h['id'] != mid and (h.get('version') or 1) >= cur_ver and d.get('state') == 'superseded']
    d['superseded_by_memory'] = newer[-1] if newer else None
    d['source_events'] = tr['source_turns']
    return JSONResponse(d)


@app.post('/api/memory/{mid}/{action}')
def api_memory_action(req: Request, mid: str, action: str):
    check_auth(req)
    if action not in ('pin', 'unpin', 'forget', 'restore'):
        raise HTTPException(400, 'bad action')
    _, sc, _ = _project_ctx()
    changed = 0
    for name in [sc, 'global']:
        if name == 'global' and not (brain.HOME / 'global' / 'events.db').exists():
            continue
        with contextlib.closing(brain.connect_named(name)) as db:
            with db:
                if action in ('pin', 'unpin'):
                    n = db.execute('UPDATE memories SET pinned=? WHERE id=?', (1 if action == 'pin' else 0, mid)).rowcount
                else:
                    n = db.execute('UPDATE memories SET state=? WHERE id=?', ('archived' if action == 'forget' else 'active', mid)).rowcount
            if n:
                if action in ('pin', 'unpin'):
                    brain.oplog(name, action, 'memory', mid)
                else:
                    brain.oplog(name, 'memory_archive', 'memory', mid, {'value': 1 if action == 'forget' else 0})
                changed = n
                break
    return JSONResponse({'id': mid, 'action': action, 'changed': changed})
