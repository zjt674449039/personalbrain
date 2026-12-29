#!/usr/bin/env python3
"""MCP (stdio) server exposing PersonalBrain to any MCP-capable client.

Works with WorkBuddy, Claude Code, Codex and other harnesses that speak MCP.
All tools accept optional project_dir / scope ("auto" | "project" | "global").
The server only touches the local store under ~/Library/Application Support/PersonalBrain.
"""
import contextlib, json, os, sys, uuid
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import brain
from mcp.server.mcpserver import MCPServer

mcp = MCPServer(name='personalbrain', instructions='PersonalBrain local long-term memory. Search before answering about past decisions or preferences; store durable facts with memory_remember. Pass project_dir (current workspace path) when known; scope="global" stores cross-project preferences.')


def _agent():
    return os.getenv('PB_AGENT', 'mcp')


def _open(project_dir='', scope='auto'):
    """Return (db, scope_name). auto/project -> project DB; global -> global DB."""
    if scope == 'global':
        return brain.connect_named('global'), 'global'
    name = brain.scope_name('project', project_dir or None)
    return brain.connect_named(name), name


@mcp.tool(description='Search long-term memory (compressed memories first, then raw conversation evidence; merges project + global layers).')
def memory_search(query: str, limit: int = 4, project_dir: str = '', scope: str = 'auto') -> str:
    db, name = _open(project_dir, scope)
    ids = []
    try:
        from local_ov import find
        ids = list(find(brain.clean(query)[:512], timeout=1.5, scope=name))
        if name != 'global':
            ids += list(find(brain.clean(query)[:512], timeout=1.5, scope='global'))
    except Exception:
        pass
    with contextlib.closing(db):
        hits = brain.recall(db, query, None, ids)[:max(1, min(limit, 10))]
    return json.dumps(hits, ensure_ascii=False)


@mcp.tool(description='Store a durable fact, decision or preference from the current conversation. scope="global" for cross-project user preferences.')
def memory_remember(text: str, role: str = 'user', project_dir: str = '', scope: str = 'auto') -> str:
    db, name = _open(project_dir, scope)
    with contextlib.closing(db):
        eid = brain.capture(db, _agent(), os.getenv('PB_SESSION', 'mcp'), role if role in ('user', 'assistant') else 'user', text, uuid.uuid4().hex)
    return json.dumps({'id': eid, 'scope': 'global' if name == 'global' else 'project'}, ensure_ascii=False)


@mcp.tool(description='List compressed long-term memory cards (active and superseded versions).')
def memory_list(limit: int = 15, project_dir: str = '', scope: str = 'auto') -> str:
    lim = max(1, min(limit, 50))
    out = []
    dbs = []
    if scope == 'global':
        dbs = [('global', brain.connect_named('global'))]
    else:
        db, name = _open(project_dir, 'project')
        dbs = [('project', db)]
        if scope == 'auto' and (brain.HOME / 'global' / 'events.db').exists():
            dbs.append(('global', brain.connect_named('global')))
    for label, db in dbs:
        with contextlib.closing(db):
            for r in db.execute('SELECT * FROM memories ORDER BY ts DESC LIMIT ?', (lim,)):
                d = dict(r); d['scope'] = label
                for k in ('tags', 'sources'):
                    try: d[k] = json.loads(d[k] or '[]')
                    except Exception: d[k] = []
                out.append(d)
    out.sort(key=lambda x: x.get('ts') or 0, reverse=True)
    return json.dumps(out[:lim], ensure_ascii=False)


def _update(target_id, column, value, project_dir='', scope='auto'):
    """Update pinned/state on a memory card or event across project (and global for memories)."""
    changed = 0; table = None; where = None
    db, name = _open(project_dir, scope)
    with contextlib.closing(db):
        with db:
            if column == 'pinned':
                n = db.execute('UPDATE memories SET pinned=? WHERE id=?', (value, target_id)).rowcount
                if n: changed, table, where = n, 'memories', name
                else:
                    n = db.execute('UPDATE events SET pinned=? WHERE id=?', (value, target_id)).rowcount
                    if n: changed, table, where = n, 'events', name
            else:
                n = db.execute('UPDATE memories SET state=? WHERE id=?', (value, target_id)).rowcount
                if n: changed, table, where = n, 'memories', name
                else:
                    n = brain.set_event_state(db, target_id, 'forget' if value == 'archived' else 'restore', log_op=False)
                    if n: changed, table, where = n, 'events', name
    if not changed and name != 'global':
        with contextlib.closing(brain.connect_named('global')) as gdb:
            with gdb:
                if column == 'pinned':
                    n = gdb.execute('UPDATE memories SET pinned=? WHERE id=?', (value, target_id)).rowcount
                else:
                    n = gdb.execute('UPDATE memories SET state=? WHERE id=?', (value, target_id)).rowcount
                if n: changed, table, where = n, 'memories', 'global'
    if changed and where:
        op = ('pin' if value else 'unpin') if column == 'pinned' else ('memory_archive' if table == 'memories' else ('forget' if value == 'archived' else 'restore'))
        extra = {'value': 1 if value else 0} if op == 'memory_archive' else None
        try: brain.oplog(where, op, 'memory' if table == 'memories' else 'event', target_id, extra)
        except Exception: pass
    return changed, table


@mcp.tool(description='Pin or unpin a memory card or event so it is always recalled.')
def memory_pin(target_id: str, pinned: bool = True, project_dir: str = '', scope: str = 'auto') -> str:
    changed, table = _update(target_id, 'pinned', int(pinned), project_dir, scope)
    return json.dumps({'id': target_id, 'pinned': bool(pinned), 'changed': changed, 'table': table})


@mcp.tool(description='Archive (soft forget) or restore a memory card (m...) or event by id. Original text is never deleted.')
def memory_archive(target_id: str, archived: bool = True, project_dir: str = '', scope: str = 'auto') -> str:
    changed, table = _update(target_id, 'state', 'archived' if archived else 'active', project_dir, scope)
    return json.dumps({'id': target_id, 'archived': bool(archived), 'changed': changed, 'table': table})


@mcp.tool(description='Trace why a decision/memory was made: returns rationale, full historical version evolution chain, and exact raw conversation turns.')
def memory_trace(target_id: str, project_dir: str = '', scope: str = 'auto') -> str:
    db, _ = _open(project_dir, scope)
    with contextlib.closing(db):
        res = brain.trace_target(db, target_id)
    return json.dumps(res or {'error': 'not found', 'id': target_id}, ensure_ascii=False)


@mcp.tool(description='Show PersonalBrain storage and consolidation status.')
def memory_status(project_dir: str = '', scope: str = 'auto') -> str:
    db, name = _open(project_dir, scope)
    with contextlib.closing(db):
        d = {'scope': name, 'project': str(brain.resolve_project(project_dir or None)), 'store': str(brain.HOME / name),
             'events': db.execute('SELECT count(*) FROM events').fetchone()[0],
             'active_events': db.execute("SELECT count(*) FROM events WHERE state='active'").fetchone()[0],
             'memories': db.execute("SELECT count(*) FROM memories WHERE state='active'").fetchone()[0],
             'superseded': db.execute("SELECT count(*) FROM memories WHERE state='superseded'").fetchone()[0],
             'pending_sync': db.execute("SELECT count(*) FROM events WHERE synced=0 AND state='active'").fetchone()[0],
             'unprocessed': db.execute("SELECT count(*) FROM events WHERE processed=0 AND state='active'").fetchone()[0]}
    if (brain.HOME / 'global' / 'events.db').exists():
        with contextlib.closing(brain.connect_named('global')) as gdb:
            d['global_memories'] = gdb.execute("SELECT count(*) FROM memories WHERE state='active'").fetchone()[0]
    d['scopes'] = brain.all_scopes()
    return json.dumps(d, ensure_ascii=False)


if __name__ == '__main__':
    mcp.run('stdio')
