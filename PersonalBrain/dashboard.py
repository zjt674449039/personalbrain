"""Local dashboard for PersonalBrain (loopback only, port 8765, token/cookie protected)."""
import contextlib, datetime, json, os, re, secrets, socket, sqlite3, subprocess, time, urllib.request
from pathlib import Path
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
import brain

BASE = Path(__file__).resolve().parent
app = FastAPI(title='PersonalBrain Dashboard')
ALL_SCOPE = '__all__'
_ACK_RE = re.compile(r'^(收到|好的|好|明白|继续|ok|已记录|已归档|已删除|请继续|已处理|测试[，,。.]?\s*$)')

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


def load_labels():
    try:
        data = json.loads((brain.HOME / 'labels.json').read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _latest_scope(labels):
    """Most recently active labeled project scope (so the dashboard opens on the project just written to)."""
    best = None
    for name in labels:
        if not re.fullmatch(r'[0-9a-f]{16}', name):
            continue
        p = brain.HOME / name / 'events.db'
        if not p.exists():
            continue
        try:
            with contextlib.closing(sqlite3.connect(str(p))) as db:
                row = db.execute("SELECT max(ts) FROM events WHERE state='active'").fetchone()
            ts = row[0] if row else None
        except sqlite3.Error:
            continue
        if ts and (best is None or ts > best[0]):
            best = (ts, name)
    return best[1] if best else None


def _project_ctx(req=None):
    """Scope from ?scope=/cookie pb_scope, else the most recently active labeled project, else this dashboard's own project."""
    labels = load_labels()
    cands = []
    if req is not None:
        cands = [req.query_params.get('scope'), req.cookies.get('pb_scope')]
    for c in cands:
        if c and re.fullmatch(r'[0-9a-f]{16}', c) and (brain.HOME / c / 'events.db').exists():
            proj = (labels.get(c) or {}).get('project') or c
            return proj, c, brain.HOME / c
    sc = _latest_scope(labels)
    if sc:
        return labels[sc]['project'], sc, brain.HOME / sc
    proj = brain.resolve_project(BASE.parent)
    sc = brain.scope_of(proj)
    brain.register_scope_label(sc, proj)
    return proj, sc, brain.HOME / sc


def _selected_scope(req):
    if req is None:
        return ''
    return req.query_params.get('scope') or req.cookies.get('pb_scope') or ''


def _scope_label(name, labels):
    if name == 'global':
        return '全局'
    rec = labels.get(name) or {}
    return rec.get('label') or name[:8]


def _scope_holding(ident):
    """Find which scope db contains this event/memory id (used by the all-projects view)."""
    if not ident:
        return None
    table = 'memories' if str(ident).startswith('m') else 'events'
    for name in brain.all_scopes():
        p = brain.HOME / name / 'events.db'
        if not p.exists():
            continue
        try:
            with contextlib.closing(sqlite3.connect(str(p))) as db:
                if db.execute(f'SELECT 1 FROM {table} WHERE id=?', (ident,)).fetchone():
                    return name
        except sqlite3.Error:
            continue
    return None


def _scope_file_list(name, labels):
    out = []
    d = brain.HOME / name
    if not d.exists():
        return out
    for f in sorted(d.glob('*.jsonl')):
        try:
            st = f.stat()
        except OSError:
            continue
        out.append({'scope': name, 'label': _scope_label(name, labels), 'name': f.name,
                    'size': st.st_size, 'mtime': datetime.datetime.fromtimestamp(st.st_mtime).strftime('%m-%d %H:%M')})
    return out


def _scope_choice(req):
    """No explicit scope chosen -> open on the all-projects console view."""
    return _selected_scope(req) or ALL_SCOPE


def _consolidation_stats(scope_names):
    """Aggregate consolidate jobs (last 24h) for throughput / ETA / LLM-fallback ratio + recent job list."""
    now = time.time()
    labels = load_labels()
    out = {'jobs_llm_ok': 0, 'jobs_rule_fallback': 0, 'jobs_recent_events': 0, 'jobs_recent_elapsed': 0.0,
           'jobs_last_done_at': None, 'jobs_last_batches': 0, 'jobs_running_since': None,
           'jobs_running_scope': None, 'jobs_rate_per_min': 0.0, 'jobs_recent': []}
    small = [0, 0.0]
    job_items = []
    for name in scope_names:
        p = brain.HOME / name / 'events.db'
        if not p.exists():
            continue
        try:
            with contextlib.closing(brain.connect_named(name)) as db:
                rows = db.execute("SELECT id,status,created,finished,attempts,result,error FROM jobs WHERE kind='consolidate' ORDER BY id DESC LIMIT 40").fetchall()
        except sqlite3.Error:
            continue
        lbl = _scope_label(name, labels)
        for r in rows:
            if r['status'] == 'running' and out['jobs_running_since'] is None:
                out['jobs_running_since'] = r['created']
                out['jobs_running_scope'] = name
            res = {}
            if r['status'] == 'done' and r['result']:
                try:
                    res = json.loads(r['result'] or '{}')
                except Exception:
                    res = {}
            ev = int(res.get('events') or 0)
            el = float(res.get('elapsed') or 0)
            job_items.append({'id': r['id'], 'scope': lbl, 'status': r['status'],
                              'created': datetime.datetime.fromtimestamp(r['created']).strftime('%m-%d %H:%M:%S') if r['created'] else '',
                              'finished': datetime.datetime.fromtimestamp(r['finished']).strftime('%m-%d %H:%M:%S') if r['finished'] else '',
                              'elapsed': round(el, 1), 'events': ev, 'batches': int(res.get('batches') or 0),
                              'modes': res.get('modes') or {}, 'actions': res.get('actions') or {},
                              'attempts': r['attempts'] or 0, 'error': (r['error'] or '')[:160]})
            if r['status'] != 'done' or not r['finished'] or now - r['finished'] > 86400:
                continue
            if ev <= 0:
                continue
            if ev >= 5:
                out['jobs_recent_events'] += ev
                out['jobs_recent_elapsed'] += el
            else:
                small[0] += ev
                small[1] += el
            for m, n in (res.get('modes') or {}).items():
                if m == 'llm':
                    out['jobs_llm_ok'] += int(n)
                elif m == 'rule_fallback':
                    out['jobs_rule_fallback'] += int(n)
            if out['jobs_last_done_at'] is None or r['finished'] > out['jobs_last_done_at']:
                out['jobs_last_done_at'] = r['finished']
                out['jobs_last_batches'] = int(res.get('batches') or 0)
    if out['jobs_recent_elapsed'] <= 0 and small[1] > 0:
        out['jobs_recent_events'], out['jobs_recent_elapsed'] = small
    if out['jobs_recent_elapsed'] > 0:
        out['jobs_rate_per_min'] = round(out['jobs_recent_events'] / out['jobs_recent_elapsed'] * 60, 1)
    out['jobs_recent_elapsed'] = round(out['jobs_recent_elapsed'], 1)
    job_items.sort(key=lambda x: x.get('finished') or x.get('created') or '', reverse=True)
    out['jobs_recent'] = job_items[:12]
    return out


def _finish_stats(stats, scope_names):
    stats.update(_consolidation_stats(scope_names))
    un = stats.get('unprocessed') or 0
    rate = stats.get('jobs_rate_per_min') or 0
    stats['jobs_eta_min'] = round(un / rate, 1) if un and rate > 0 else None
    cnt = stats.get('_wcnt') or 0
    stats['memories_avg_weight'] = round((stats.get('_wsum') or 0) / cnt, 2) if cnt else 0
    mem_active = stats.get('memories_active') or 0
    stats['memories_uncat_pct'] = round((stats.get('memories_uncat') or 0) / mem_active * 100) if mem_active else 0
    for k in ('_wsum', '_wcnt'):
        stats.pop(k, None)
    return stats


def _finalize_focus_stats(stats, focus_cards, superseded):
    stats['focus_cards'] = focus_cards
    rows = sorted(superseded, key=lambda x: x.get('updated') or 0, reverse=True)[:10]
    for r in rows:
        r['date'] = datetime.datetime.fromtimestamp(r.get('updated') or r.get('ts') or 0).strftime('%m-%d %H:%M')
    stats['recent_superseded'] = rows


def _clusters_from_info(cluster_info):
    items = sorted(cluster_info.values(), key=lambda x: (-x['count'], -(x.get('latest_ts') or 0)))
    for c in items:
        ts = c.get('latest_ts') or 0
        c['latest_date'] = datetime.datetime.fromtimestamp(ts).strftime('%m-%d %H:%M') if ts else ''
    return items


def _overview_all():
    labels = load_labels()
    names = brain.all_scopes()
    stats = {'total': 0, 'active': 0, 'archived': 0, 'pending': 0, 'today': 0, 'by_agent': {}, 'by_role': {},
             'daily': [], 'daily_memories': [], 'by_scope': [], 'jsonl_bytes': 0, 'jsonl_files': 0, 'last_event_ts': None,
             'memories_total': 0, 'memories_active': 0, 'memories_superseded': 0, 'memories_archived': 0,
             'memories_today': 0, 'memories_never_hit': 0, 'memories_orphan': 0, 'memories_uncat': 0,
             'quality_short': 0, 'quality_ack': 0, 'quality_no_rationale': 0,
             '_wsum': 0.0, '_wcnt': 0, 'global_memories_active': 0, 'unprocessed': 0,
             'jobs_queued': 0, 'jobs_running': 0, 'jobs_failed': 0, 'jobs_done': 0}
    recent, memories, cluster_counts, counts, mcounts, scope_rows, cluster_info = [], [], {}, {}, {}, {}, {}
    focus_cards, superseded_list = {}, []
    all_files = []
    today0 = datetime.datetime.combine(datetime.date.today(), datetime.time()).timestamp()
    start30 = today0 - 29 * 86400
    for name in names:
        sdir = brain.HOME / name
        if not (sdir / 'events.db').exists():
            continue
        is_global = name == 'global'
        all_files.extend(_scope_file_list(name, labels))
        for f in sdir.glob('*.jsonl'):
            try:
                stats['jsonl_bytes'] += f.stat().st_size
                stats['jsonl_files'] += 1
            except OSError:
                pass
        try:
            with contextlib.closing(brain.connect_named(name)) as db:
                stats['total'] += db.execute('SELECT count(*) FROM events').fetchone()[0]
                stats['active'] += db.execute("SELECT count(*) FROM events WHERE state='active'").fetchone()[0]
                stats['archived'] += db.execute("SELECT count(*) FROM events WHERE state='archived'").fetchone()[0]
                stats['pending'] += db.execute("SELECT count(*) FROM events WHERE state='active' AND synced=0").fetchone()[0]
                stats['today'] += db.execute('SELECT count(*) FROM events WHERE ts>=?', (today0,)).fetchone()[0]
                for r in db.execute('SELECT agent, count(*) c FROM events GROUP BY agent'):
                    stats['by_agent'][r['agent']] = stats['by_agent'].get(r['agent'], 0) + r['c']
                for r in db.execute('SELECT role, count(*) c FROM events GROUP BY role'):
                    stats['by_role'][r['role']] = stats['by_role'].get(r['role'], 0) + r['c']
                ts = db.execute('SELECT max(ts) FROM events').fetchone()[0]
                if ts and (stats['last_event_ts'] is None or ts > stats['last_event_ts']):
                    stats['last_event_ts'] = ts
                for r in db.execute('SELECT ts FROM events WHERE ts>=?', (today0 - 13 * 86400,)):
                    d = datetime.date.fromtimestamp(r['ts']).isoformat()
                    counts[d] = counts.get(d, 0) + 1
                for r in db.execute('SELECT ts FROM memories WHERE ts>=?', (today0 - 13 * 86400,)):
                    d = datetime.date.fromtimestamp(r['ts']).isoformat()
                    mcounts[d] = mcounts.get(d, 0) + 1
                stats['memories_today'] += db.execute('SELECT count(*) FROM memories WHERE ts>=?', (today0,)).fetchone()[0]
                stats['memories_never_hit'] += db.execute("SELECT count(*) FROM memories WHERE state='active' AND (hits IS NULL OR hits=0)").fetchone()[0]
                stats['memories_orphan'] += db.execute("SELECT count(*) FROM memories WHERE state='active' AND (sources IS NULL OR sources='' OR sources='[]')").fetchone()[0]
                stats['memories_uncat'] += db.execute("SELECT count(*) FROM memories WHERE state='active' AND (cluster IS NULL OR cluster='' OR cluster='常规记忆')").fetchone()[0]
                wr = db.execute("SELECT count(*) c, avg(weight) w FROM memories WHERE state='active'").fetchone()
                stats['_wsum'] += (wr['w'] or 0) * (wr['c'] or 0)
                stats['_wcnt'] += (wr['c'] or 0)
                for r in db.execute("SELECT id, cluster, text, ts, rationale FROM memories WHERE state='active'"):
                    cname = (r['cluster'] or '').strip() or '未分簇'
                    ci = cluster_info.setdefault(cname, {'name': cname, 'count': 0, 'latest_ts': 0, 'latest_text': '', 'latest_id': '', 'daily': [0] * 30})
                    ci['count'] += 1
                    ts = r['ts'] or 0
                    if ts > ci['latest_ts']:
                        ci['latest_ts'] = ts
                        ci['latest_text'] = (r['text'] or '')[:160]
                        ci['latest_id'] = r['id']
                    di = int((ts - start30) // 86400)
                    if 0 <= di < 30:
                        ci['daily'][di] += 1
                    txt = (r['text'] or '').strip()
                    if len(txt) < 12:
                        stats['quality_short'] += 1
                    if _ACK_RE.search(txt):
                        stats['quality_ack'] += 1
                    if not (r['rationale'] or '').strip():
                        stats['quality_no_rationale'] += 1
                fc = {}
                for r in db.execute("SELECT id, text, cluster, pinned, hits, ts FROM memories WHERE state='active' ORDER BY pinned DESC, hits DESC, ts DESC"):
                    cn = (r['cluster'] or '').strip() or '未分簇'
                    lst = fc.setdefault(cn, [])
                    if len(lst) < 3:
                        lst.append({'id': r['id'], 'text': (r['text'] or '')[:160], 'pinned': bool(r['pinned']), 'hits': r['hits'] or 0, 'ts': r['ts'] or 0})
                for cn, lst in fc.items():
                    dest = focus_cards.setdefault(cn, [])
                    dest.extend(lst)
                    dest.sort(key=lambda x: (1 if x['pinned'] else 0, x.get('hits') or 0, x.get('ts') or 0), reverse=True)
                    del dest[3:]
                for r in db.execute("SELECT id, text, cluster, ts, updated FROM memories WHERE state='superseded' ORDER BY COALESCE(updated, ts) DESC LIMIT 10"):
                    superseded_list.append({'id': r['id'], 'text': (r['text'] or '')[:160], 'cluster': r['cluster'] or '', 'ts': r['ts'] or 0, 'updated': r['updated'] or r['ts'] or 0})
                scope_rows[name] = {'events': db.execute('SELECT count(*) FROM events').fetchone()[0],
                                    'memories': db.execute("SELECT count(*) FROM memories WHERE state='active'").fetchone()[0]}
                for r in db.execute('SELECT id,ts,agent,session,role,text,brief,weight,state,synced FROM events ORDER BY ts DESC LIMIT 40'):
                    item = dict(r)
                    item['date'] = datetime.datetime.fromtimestamp(r['ts']).strftime('%m-%d %H:%M')
                    item['brief'] = (r['brief'] or r['text'] or '')[:120]
                    item.pop('text', None)
                    item['scope_label'] = _scope_label(name, labels)
                    recent.append(item)
                for r in db.execute('SELECT * FROM memories ORDER BY ts DESC LIMIT 40'):
                    item = dict(r)
                    item['scope'] = 'global' if is_global else 'project'
                    item['scope_label'] = _scope_label(name, labels)
                    item['date'] = datetime.datetime.fromtimestamp(r['ts']).strftime('%m-%d %H:%M')
                    try: item['tags'] = json.loads(r['tags'] or '[]')
                    except Exception: item['tags'] = []
                    try: item['sources'] = json.loads(r['sources'] or '[]')
                    except Exception: item['sources'] = []
                    item['pinned'] = bool(r['pinned'])
                    item['new_today'] = (r['ts'] or 0) >= today0
                    if item['state'] == 'active' and item.get('cluster'):
                        cluster_counts[item['cluster']] = cluster_counts.get(item['cluster'], 0) + 1
                    memories.append(item)
                for r in db.execute('SELECT state, count(*) c FROM memories GROUP BY state'):
                    key = 'memories_' + r['state']
                    if key in stats:
                        stats[key] += r['c']
                    stats['memories_total'] += r['c']
                if is_global:
                    stats['global_memories_active'] = db.execute("SELECT count(*) FROM memories WHERE state='active'").fetchone()[0]
                stats['unprocessed'] += db.execute("SELECT count(*) FROM events WHERE processed=0 AND state='active'").fetchone()[0]
                for r in db.execute('SELECT status, count(*) c FROM jobs GROUP BY status'):
                    key = 'jobs_' + r['status']
                    if key in stats:
                        stats[key] += r['c']
        except sqlite3.Error:
            continue
    base = datetime.date.today()
    stats['daily'] = [{'date': (base - datetime.timedelta(days=i)).isoformat(),
                       'count': counts.get((base - datetime.timedelta(days=i)).isoformat(), 0)} for i in range(13, -1, -1)]
    stats['daily_memories'] = [{'date': (base - datetime.timedelta(days=i)).isoformat(),
                                'count': mcounts.get((base - datetime.timedelta(days=i)).isoformat(), 0)} for i in range(13, -1, -1)]
    stats['by_scope'] = [{'name': _scope_label(n, labels), 'scope': n, 'events': v['events'], 'memories': v['memories']}
                         for n, v in sorted(scope_rows.items(), key=lambda kv: kv[1]['events'], reverse=True)]
    _finish_stats(stats, names)
    _finalize_focus_stats(stats, focus_cards, superseded_list)
    memories.sort(key=lambda x: (1 if x.get('pinned') else 0, x.get('ts') or 0), reverse=True)
    recent.sort(key=lambda x: x.get('ts') or 0, reverse=True)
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
    clusters = _clusters_from_info(cluster_info)
    return {'now': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'), 'project': '全部项目（所有作用域）',
            'scope': ALL_SCOPE, 'store': str(brain.HOME), 'scopes': names, 'labels': labels, 'paused': False,
            'services': services, 'openviking': ov_health(), 'stats': stats, 'clusters': clusters,
            'recent': recent[:80], 'memories': memories[:80], 'files': all_files}


def overview(req=None):
    if _scope_choice(req) == ALL_SCOPE:
        return _overview_all()
    proj, sc, sdir = _project_ctx(req)
    labels = load_labels()
    if sc in labels and labels[sc].get('project'):
        proj = labels[sc]['project']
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
             'daily': [], 'daily_memories': [], 'by_scope': [], 'jsonl_bytes': 0, 'jsonl_files': 0, 'last_event_ts': None,
             'memories_total': 0, 'memories_active': 0, 'memories_superseded': 0, 'memories_archived': 0,
             'memories_today': 0, 'memories_never_hit': 0, 'memories_orphan': 0, 'memories_uncat': 0,
             'quality_short': 0, 'quality_ack': 0, 'quality_no_rationale': 0,
             '_wsum': 0.0, '_wcnt': 0, 'global_memories_active': 0, 'unprocessed': 0,
             'jobs_queued': 0, 'jobs_running': 0, 'jobs_failed': 0, 'jobs_done': 0}
    recent = []
    memories = []
    cluster_counts = {}
    cluster_info = {}
    focus_cards = {}
    superseded_list = []
    mcounts = {}
    global_events = 0
    try:
        with contextlib.closing(brain.connect_named(sc)) as db:
            stats['total'] = db.execute('SELECT count(*) FROM events').fetchone()[0]
            stats['active'] = db.execute("SELECT count(*) FROM events WHERE state='active'").fetchone()[0]
            stats['archived'] = db.execute("SELECT count(*) FROM events WHERE state='archived'").fetchone()[0]
            stats['pending'] = db.execute("SELECT count(*) FROM events WHERE state='active' AND synced=0").fetchone()[0]
            today0 = datetime.datetime.combine(datetime.date.today(), datetime.time()).timestamp()
            start30 = today0 - 29 * 86400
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
            for r in db.execute('SELECT ts FROM memories WHERE ts>=?', (today0 - 13 * 86400,)):
                d = datetime.date.fromtimestamp(r['ts']).isoformat()
                mcounts[d] = mcounts.get(d, 0) + 1
            stats['memories_today'] = db.execute('SELECT count(*) FROM memories WHERE ts>=?', (today0,)).fetchone()[0]
            stats['memories_never_hit'] = db.execute("SELECT count(*) FROM memories WHERE state='active' AND (hits IS NULL OR hits=0)").fetchone()[0]
            stats['memories_orphan'] = db.execute("SELECT count(*) FROM memories WHERE state='active' AND (sources IS NULL OR sources='' OR sources='[]')").fetchone()[0]
            stats['memories_uncat'] = db.execute("SELECT count(*) FROM memories WHERE state='active' AND (cluster IS NULL OR cluster='' OR cluster='常规记忆')").fetchone()[0]
            wr = db.execute("SELECT count(*) c, avg(weight) w FROM memories WHERE state='active'").fetchone()
            stats['_wsum'] += (wr['w'] or 0) * (wr['c'] or 0)
            stats['_wcnt'] += (wr['c'] or 0)
            for r in db.execute("SELECT id, cluster, text, ts, rationale FROM memories WHERE state='active'"):
                cname = (r['cluster'] or '').strip() or '未分簇'
                ci = cluster_info.setdefault(cname, {'name': cname, 'count': 0, 'latest_ts': 0, 'latest_text': '', 'latest_id': '', 'daily': [0] * 30})
                ci['count'] += 1
                ts = r['ts'] or 0
                if ts > ci['latest_ts']:
                    ci['latest_ts'] = ts
                    ci['latest_text'] = (r['text'] or '')[:160]
                    ci['latest_id'] = r['id']
                di = int((ts - start30) // 86400)
                if 0 <= di < 30:
                    ci['daily'][di] += 1
                txt = (r['text'] or '').strip()
                if len(txt) < 12:
                    stats['quality_short'] += 1
                if _ACK_RE.search(txt):
                    stats['quality_ack'] += 1
                if not (r['rationale'] or '').strip():
                    stats['quality_no_rationale'] += 1
            fc = {}
            for r in db.execute("SELECT id, text, cluster, pinned, hits, ts FROM memories WHERE state='active' ORDER BY pinned DESC, hits DESC, ts DESC"):
                cn = (r['cluster'] or '').strip() or '未分簇'
                lst = fc.setdefault(cn, [])
                if len(lst) < 3:
                    lst.append({'id': r['id'], 'text': (r['text'] or '')[:160], 'pinned': bool(r['pinned']), 'hits': r['hits'] or 0, 'ts': r['ts'] or 0})
            for cn, lst in fc.items():
                dest = focus_cards.setdefault(cn, [])
                dest.extend(lst)
                dest.sort(key=lambda x: (1 if x['pinned'] else 0, x.get('hits') or 0, x.get('ts') or 0), reverse=True)
                del dest[3:]
            for r in db.execute("SELECT id, text, cluster, ts, updated FROM memories WHERE state='superseded' ORDER BY COALESCE(updated, ts) DESC LIMIT 10"):
                superseded_list.append({'id': r['id'], 'text': (r['text'] or '')[:160], 'cluster': r['cluster'] or '', 'ts': r['ts'] or 0, 'updated': r['updated'] or r['ts'] or 0})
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
                item['new_today'] = (r['ts'] or 0) >= today0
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
                global_events = gdb.execute("SELECT count(*) FROM events WHERE state='active'").fetchone()[0]
                for r in gdb.execute("SELECT id, cluster, text, ts, rationale FROM memories WHERE state='active'"):
                    cname = (r['cluster'] or '').strip() or '未分簇'
                    ci = cluster_info.setdefault(cname, {'name': cname, 'count': 0, 'latest_ts': 0, 'latest_text': '', 'latest_id': '', 'daily': [0] * 30})
                    ci['count'] += 1
                    ts = r['ts'] or 0
                    if ts > ci['latest_ts']:
                        ci['latest_ts'] = ts
                        ci['latest_text'] = (r['text'] or '')[:160]
                        ci['latest_id'] = r['id']
                    di = int((ts - start30) // 86400)
                    if 0 <= di < 30:
                        ci['daily'][di] += 1
                    txt = (r['text'] or '').strip()
                    if len(txt) < 12:
                        stats['quality_short'] += 1
                    if _ACK_RE.search(txt):
                        stats['quality_ack'] += 1
                    if not (r['rationale'] or '').strip():
                        stats['quality_no_rationale'] += 1
                fc = {}
                for r in gdb.execute("SELECT id, text, cluster, pinned, hits, ts FROM memories WHERE state='active' ORDER BY pinned DESC, hits DESC, ts DESC"):
                    cn = (r['cluster'] or '').strip() or '未分簇'
                    lst = fc.setdefault(cn, [])
                    if len(lst) < 3:
                        lst.append({'id': r['id'], 'text': (r['text'] or '')[:160], 'pinned': bool(r['pinned']), 'hits': r['hits'] or 0, 'ts': r['ts'] or 0})
                for cn, lst in fc.items():
                    dest = focus_cards.setdefault(cn, [])
                    dest.extend(lst)
                    dest.sort(key=lambda x: (1 if x['pinned'] else 0, x.get('hits') or 0, x.get('ts') or 0), reverse=True)
                    del dest[3:]
                for r in gdb.execute("SELECT * FROM memories ORDER BY ts DESC LIMIT 20"):
                    item = dict(r)
                    item['scope'] = 'global'
                    item['date'] = datetime.datetime.fromtimestamp(r['ts']).strftime('%m-%d %H:%M')
                    try: item['tags'] = json.loads(r['tags'] or '[]')
                    except Exception: item['tags'] = []
                    try: item['sources'] = json.loads(r['sources'] or '[]')
                    except Exception: item['sources'] = []
                    item['pinned'] = bool(r['pinned'])
                    item['new_today'] = (r['ts'] or 0) >= today0
                    if item['state'] == 'active' and item.get('cluster'):
                        cluster_counts[item['cluster']] = cluster_counts.get(item['cluster'], 0) + 1
                    memories.append(item)
        stats['daily_memories'] = [{'date': (base - datetime.timedelta(days=i)).isoformat(),
                                    'count': mcounts.get((base - datetime.timedelta(days=i)).isoformat(), 0)} for i in range(13, -1, -1)]
        stats['by_scope'] = [{'name': _scope_label(sc, labels), 'scope': sc, 'events': stats['total'], 'memories': stats['memories_active']},
                             {'name': '全局', 'scope': 'global', 'events': global_events, 'memories': stats['global_memories_active']}]
        _finish_stats(stats, [sc] + (['global'] if (brain.HOME / 'global' / 'events.db').exists() else []))
        _finalize_focus_stats(stats, focus_cards, superseded_list)
    except sqlite3.Error as exc:
        stats['error'] = str(exc)

    memories.sort(key=lambda x: (1 if x.get('pinned') else 0, x.get('ts') or 0), reverse=True)
    for f in sdir.glob('*.jsonl'):
        try:
            stats['jsonl_bytes'] += f.stat().st_size
            stats['jsonl_files'] += 1
        except OSError:
            pass

    clusters = _clusters_from_info(cluster_info)
    files = _scope_file_list(sc, labels) + _scope_file_list('global', labels)
    return {'now': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'), 'project': str(proj),
            'scope': sc, 'store': str(sdir), 'scopes': brain.all_scopes(), 'labels': labels, 'paused': paused, 'services': services,
            'openviking': ov_health(), 'stats': stats, 'clusters': clusters, 'recent': recent, 'memories': memories[:50], 'files': files}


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
    return JSONResponse(overview(req))


@app.get('/api/search')
def api_search(req: Request, q: str = ''):
    check_auth(req)
    q = q.strip()
    if not q:
        return JSONResponse({'query': q, 'hits': []})
    if _scope_choice(req) == ALL_SCOPE:
        hits, seen = [], set()
        try:
            from local_ov import find as finder
        except Exception:
            finder = None
        for name in brain.all_scopes():
            if not (brain.HOME / name / 'events.db').exists():
                continue
            ids = []
            if finder is not None:
                try:
                    ids = list(finder(brain.clean(q)[:512], timeout=1.2, scope=name))
                except Exception:
                    ids = []
            with contextlib.closing(brain.connect_named(name)) as db:
                for h in brain.recall(db, q, None, ids):
                    if h['id'] in seen:
                        continue
                    seen.add(h['id'])
                    h['scope_label'] = _scope_label(name, load_labels())
                    if h['id'] in ids:
                        h['semantic'] = True
                    hits.append(h)
        return JSONResponse({'query': q, 'semantic_ids': sorted({x for h in hits if h.get('semantic') for x in [h['id']]}), 'hits': hits[:30]})
    _, sc, _ = _project_ctx(req)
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
    if _scope_choice(req) == ALL_SCOPE:
        sc = _latest_scope(load_labels()) or brain.scope_of(brain.resolve_project(BASE.parent))
    else:
        _, sc, _ = _project_ctx(req)
    target_sc = 'global' if scope == 'global' else sc
    with contextlib.closing(brain.connect_named(target_sc)) as db:
        eid = brain.capture(db, 'dashboard', 'web', 'user', text, secrets.token_hex(8))
    return JSONResponse({'id': eid, 'scope': scope})


@app.get('/api/event/{eid}')
def api_event(req: Request, eid: str):
    check_auth(req)
    if _scope_choice(req) == ALL_SCOPE:
        sc = _scope_holding(eid)
        if not sc:
            raise HTTPException(404, 'not found')
    else:
        _, sc, _ = _project_ctx(req)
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
    if _scope_choice(req) == ALL_SCOPE:
        sc = _scope_holding(eid)
        if not sc:
            raise HTTPException(404, 'not found')
    else:
        _, sc, _ = _project_ctx(req)
    with contextlib.closing(brain.connect_named(sc)) as db:
        n = brain.set_event_state(db, eid, action, log_op=True)
    return JSONResponse({'id': eid, 'state': 'archived' if action == 'forget' else 'active', 'changed': n})


@app.get('/api/memory/{mid}')
def api_memory(req: Request, mid: str):
    check_auth(req)
    if _scope_choice(req) == ALL_SCOPE:
        sc = _scope_holding(mid)
        if not sc:
            raise HTTPException(404, 'not found')
    else:
        _, sc, _ = _project_ctx(req)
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
    if _scope_choice(req) == ALL_SCOPE:
        found = _scope_holding(mid)
        names = [found] if found else []
    else:
        _, sc, _ = _project_ctx(req)
        names = [sc, 'global']
    changed = 0
    for name in names:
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


@app.post('/api/memory/{mid}/cluster')
async def api_memory_cluster(req: Request, mid: str):
    check_auth(req)
    body = await req.json()
    cluster = str(body.get('cluster') or '').strip()[:24]
    if not cluster:
        raise HTTPException(400, 'empty cluster')
    sc = _scope_holding(mid)
    if not sc:
        raise HTTPException(404, 'not found')
    with contextlib.closing(brain.connect_named(sc)) as db:
        with db:
            n = db.execute('UPDATE memories SET cluster=?, updated=? WHERE id=?', (cluster, time.time(), mid)).rowcount
    if n:
        brain.oplog(sc, 'memory_cluster', 'memory', mid, {'value': cluster})
    return JSONResponse({'id': mid, 'cluster': cluster, 'changed': n})


@app.post('/api/memories/batch')
async def api_memories_batch(req: Request):
    check_auth(req)
    body = await req.json()
    ids = [str(x) for x in (body.get('ids') or [])][:300]
    action = str(body.get('action') or '')
    if action not in ('forget', 'restore', 'pin', 'unpin'):
        raise HTTPException(400, 'bad action')
    changed = 0
    for mid in ids:
        sc = _scope_holding(mid)
        if not sc:
            continue
        with contextlib.closing(brain.connect_named(sc)) as db:
            with db:
                if action in ('pin', 'unpin'):
                    n = db.execute('UPDATE memories SET pinned=? WHERE id=?', (1 if action == 'pin' else 0, mid)).rowcount
                else:
                    n = db.execute('UPDATE memories SET state=? WHERE id=?', ('archived' if action == 'forget' else 'active', mid)).rowcount
        if n:
            if action in ('pin', 'unpin'):
                brain.oplog(sc, action, 'memory', mid)
            else:
                brain.oplog(sc, 'memory_archive', 'memory', mid, {'value': 1 if action == 'forget' else 0})
            changed += n
    return JSONResponse({'changed': changed, 'action': action})


@app.get('/raw/event/{eid}')
def raw_event(req: Request, eid: str):
    """Show the raw JSONL line that holds this event (with file path and line number)."""
    check_auth(req)
    if not re.fullmatch(r'[0-9a-f]{24}', eid or ''):
        raise HTTPException(400, 'bad event id')
    sc = _scope_holding(eid)
    if not sc:
        raise HTTPException(404, 'not found')
    d = brain.HOME / sc
    for f in sorted(d.glob('*.jsonl')):
        try:
            lines = f.read_text(encoding='utf-8', errors='replace').splitlines()
        except OSError:
            continue
        for i, line in enumerate(lines, 1):
            if eid not in line:
                continue
            try:
                if json.loads(line).get('id') != eid:
                    continue
            except Exception:
                continue
            head = '# file: %s\n# line: %d / %d\n# scope: %s\n' % (f, i, len(lines), sc)
            try:
                line_ts = json.loads(line).get('ts')
                with contextlib.closing(brain.connect_named(sc)) as _db:
                    _row = _db.execute('SELECT ts FROM events WHERE id=?', (eid,)).fetchone()
                if _row and line_ts and abs((_row['ts'] or 0) - line_ts) > 60:
                    head += '# note: 归档行 ts=%.0f 为写入时刻；看板/召回使用的原始时间已回填为 %.0f (%s)\n' % (
                        line_ts, _row['ts'], datetime.datetime.fromtimestamp(_row['ts']).strftime('%Y-%m-%d %H:%M'))
            except Exception:
                pass
            head += '\n'
            return PlainTextResponse(head + line + '\n', media_type='text/plain; charset=utf-8')
    with contextlib.closing(brain.connect_named(sc)) as db:
        r = db.execute('SELECT * FROM events WHERE id=?', (eid,)).fetchone()
    if not r:
        raise HTTPException(404, 'not found')
    return PlainTextResponse('# JSONL line not found (maybe archived); events.db record:\n' + json.dumps(dict(r), ensure_ascii=False, indent=1) + '\n',
                             media_type='text/plain; charset=utf-8')


@app.get('/raw/file/{scope}/{name}')
def raw_file(req: Request, scope: str, name: str):
    """Serve a raw JSONL archive file (inline text, auth via cookie/token)."""
    check_auth(req)
    if scope not in brain.all_scopes():
        raise HTTPException(404, 'unknown scope')
    if not re.fullmatch(r'[0-9A-Za-z_.\-]+\.jsonl', name or ''):
        raise HTTPException(404, 'bad file name')
    d = (brain.HOME / scope).resolve()
    p = (d / name).resolve()
    if p.parent != d or not p.exists():
        raise HTTPException(404, 'not found')
    try:
        text = p.read_text(encoding='utf-8', errors='replace')
    except OSError:
        raise HTTPException(404, 'unreadable')
    body = '# file: %s\n# lines: %d\n\n%s' % (p, text.count('\n'), text)
    return PlainTextResponse(body, media_type='text/plain; charset=utf-8')


@app.get('/api/day/{day}')
def api_day(req: Request, day: str):
    """Day drill-down: events and memory cards created on a date (for clicking the 14-day chart bars)."""
    check_auth(req)
    if day == 'today':
        d0 = datetime.date.today()
    else:
        try:
            d0 = datetime.date.fromisoformat(day)
        except Exception:
            raise HTTPException(400, 'bad date')
    start = datetime.datetime.combine(d0, datetime.time()).timestamp()
    end = start + 86400
    labels = load_labels()
    if _scope_choice(req) == ALL_SCOPE:
        names = brain.all_scopes()
    else:
        _, sc, _ = _project_ctx(req)
        names = [sc, 'global']
    events, memories = [], []
    ev_total = mem_total = 0
    for name in names:
        if not (brain.HOME / name / 'events.db').exists():
            continue
        try:
            with contextlib.closing(brain.connect_named(name)) as db:
                ev_total += db.execute("SELECT count(*) FROM events WHERE ts>=? AND ts<? AND state='active'", (start, end)).fetchone()[0]
                for r in db.execute("SELECT id,ts,agent,role,brief,text FROM events WHERE ts>=? AND ts<? AND state='active' ORDER BY ts LIMIT 80", (start, end)):
                    events.append({'id': r['id'], 'ts': r['ts'], 'time': datetime.datetime.fromtimestamp(r['ts']).strftime('%H:%M'),
                                   'agent': r['agent'], 'role': r['role'],
                                   'brief': (r['brief'] or r['text'] or '')[:140], 'scope_label': _scope_label(name, labels)})
                mem_total += db.execute("SELECT count(*) FROM memories WHERE ts>=? AND ts<?", (start, end)).fetchone()[0]
                for r in db.execute("SELECT id,ts,kind,text,cluster FROM memories WHERE ts>=? AND ts<? ORDER BY ts LIMIT 60", (start, end)):
                    memories.append({'id': r['id'], 'ts': r['ts'], 'time': datetime.datetime.fromtimestamp(r['ts']).strftime('%H:%M'),
                                     'kind': r['kind'], 'text': r['text'], 'cluster': r['cluster'] or '',
                                     'scope_label': _scope_label(name, labels)})
        except sqlite3.Error:
            continue
    events.sort(key=lambda x: x['ts'])
    memories.sort(key=lambda x: x['ts'])
    return JSONResponse({'date': d0.isoformat(), 'event_total': ev_total, 'memory_total': mem_total,
                         'events': events[:120], 'memories': memories[:80]})


@app.get('/api/memories')
def api_memories(req: Request, page: int = 1, size: int = 12, cluster: str = '', flag: str = '',
                 only_new: int = 0, never: int = 0, uncat: int = 0, group: int = 0):
    """Server-side paged / filtered memory-card list (active cards only)."""
    check_auth(req)
    labels = load_labels()
    if _scope_choice(req) == ALL_SCOPE:
        names = brain.all_scopes()
    else:
        _, sc, _ = _project_ctx(req)
        names = [sc, 'global']
    today0 = datetime.datetime.combine(datetime.date.today(), datetime.time()).timestamp()
    all_items = []
    for name in names:
        if not (brain.HOME / name / 'events.db').exists():
            continue
        try:
            with contextlib.closing(brain.connect_named(name)) as db:
                for r in db.execute("SELECT * FROM memories WHERE state='active'"):
                    item = dict(r)
                    item['scope'] = 'global' if name == 'global' else 'project'
                    item['scope_label'] = _scope_label(name, labels)
                    try: item['tags'] = json.loads(r['tags'] or '[]')
                    except Exception: item['tags'] = []
                    try: item['sources'] = json.loads(r['sources'] or '[]')
                    except Exception: item['sources'] = []
                    item['pinned'] = bool(r['pinned'])
                    item['new_today'] = (r['ts'] or 0) >= today0
                    item['date'] = datetime.datetime.fromtimestamp(r['ts']).strftime('%m-%d %H:%M') if r['ts'] else ''
                    all_items.append(item)
        except sqlite3.Error:
            continue

    def keep(m):
        c = (m.get('cluster') or '').strip()
        if cluster:
            if cluster == '__uncat':
                if c not in ('', '常规记忆'):
                    return False
            elif c != cluster:
                return False
        if uncat and c not in ('', '常规记忆'):
            return False
        if only_new and not m.get('new_today'):
            return False
        if never and (m.get('hits') or 0) > 0:
            return False
        if flag:
            txt = (m.get('text') or '').strip()
            if flag == 'short' and len(txt) >= 12:
                return False
            if flag == 'ack' and not _ACK_RE.search(txt):
                return False
            if flag == 'no_rationale' and (m.get('rationale') or '').strip():
                return False
        return True

    items = [m for m in all_items if keep(m)]
    items.sort(key=lambda m: (1 if m.get('pinned') else 0, m.get('ts') or 0), reverse=True)
    total = len(items)
    if group:
        page = 1
        pages = 1
        items = items[:400]
    else:
        size = max(1, min(100, int(size or 12)))
        pages = max(1, (total + size - 1) // size)
        page = max(1, min(int(page or 1), pages))
        items = items[(page - 1) * size: page * size]
    return JSONResponse({'total': total, 'page': page, 'pages': pages, 'size': size,
                         'group': bool(group), 'items': items})


def _git_sync_status():
    repo = brain.HOME / 'sync-repo'
    out = {'dir': str(repo), 'exists': repo.exists(), 'is_git': (repo / '.git').exists(),
           'remote': '', 'last_commit': '', 'last_time': '', 'pending': 0,
           'key': (brain.HOME / 'sync.key').exists(), 'encrypted': True}
    if out['is_git']:
        try:
            out['remote'] = subprocess.run(['git', '-C', str(repo), 'remote', 'get-url', 'origin'],
                                           capture_output=True, text=True, timeout=5).stdout.strip()
            r = subprocess.run(['git', '-C', str(repo), 'log', '-1', '--format=%cI%x1f%s'],
                               capture_output=True, text=True, timeout=5).stdout.strip()
            if '\x1f' in r:
                out['last_time'], out['last_commit'] = r.split('\x1f', 1)
        except Exception:
            pass
    pending = 0
    for name in brain.all_scopes():
        p = brain.HOME / name / 'events.db'
        if not p.exists():
            continue
        try:
            with contextlib.closing(brain.connect_named(name)) as db:
                row = db.execute("SELECT value FROM meta WHERE key='exported_event_ids'").fetchone()
                exported = set(json.loads(row['value'])) if row else set()
                for (eid,) in db.execute('SELECT id FROM events'):
                    if eid not in exported:
                        pending += 1
        except sqlite3.Error:
            continue
    out['pending'] = pending
    return out


@app.get('/api/sync/status')
def api_sync_status(req: Request):
    check_auth(req)
    return JSONResponse(_git_sync_status())


@app.post('/api/sync/run')
async def api_sync_run(req: Request):
    check_auth(req)
    try:
        res = brain.git_sync()
        return JSONResponse({'ok': True, 'result': res, 'status': _git_sync_status()})
    except Exception as exc:
        return JSONResponse({'ok': False, 'error': str(exc)[:300], 'status': _git_sync_status()})
