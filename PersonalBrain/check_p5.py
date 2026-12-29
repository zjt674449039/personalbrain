"""Isolated synthetic test for P5: consolidation, dedup, supersede versions, pin, reinforcement, decay, rebuild, worker queue."""
import json, os, sys, tempfile, time
from pathlib import Path

BASE = Path(__file__).resolve().parent
with tempfile.TemporaryDirectory(dir=BASE / 'runtime') as d:
    os.environ['HOME'] = d
    os.environ['PB_CONSOLIDATE_LLM'] = '0'
    sys.path.insert(0, str(BASE))
    import brain, consolidate, worker

    db = brain.connect()
    e1 = brain.capture(db, 'claude', 's1', 'user', '项目决定采用 PostgreSQL 作为主数据库。', 't1')
    time.sleep(0.01)
    e2 = brain.capture(db, 'codex', 's2', 'user', '项目改用 SQLite 作为主数据库。', 't2')
    time.sleep(0.01)
    e3 = brain.capture(db, 'claude', 's3', 'user', '项目改用 SQLite 作为主数据库。', 't3')

    # worker queue: pending events -> enqueue consolidate -> run to completion
    k = worker.tick(db)
    while k:
        k = worker.tick(db)
    mems = {r['id']: dict(r) for r in db.execute('SELECT * FROM memories')}
    assert len(mems) == 2, mems
    active = [m for m in mems.values() if m['state'] == 'active']
    old = [m for m in mems.values() if m['state'] == 'superseded']
    assert len(active) == 1 and len(old) == 1
    new = active[0]
    assert new['version'] == 2 and new['supersedes'] == old[0]['id'] and old[0]['superseded_by'] == new['id'], new
    assert 'SQLite' in new['text'] and 'PostgreSQL' in old[0]['text']
    assert new['hits'] >= 1 and new['weight'] > 1.0, new  # duplicate event reinforced the card
    assert db.execute('SELECT count(*) FROM events WHERE processed=1').fetchone()[0] == 3
    job = db.execute("SELECT * FROM jobs WHERE kind='consolidate' ORDER BY id DESC LIMIT 1").fetchone()
    assert job['status'] == 'done', dict(job)

    # recall: compressed memory first, old version must not be returned
    hits = brain.recall(db, '项目主数据库用的是什么')
    assert hits and hits[0]['layer'] == 'memory' and 'SQLite' in hits[0]['content'], hits
    assert all('PostgreSQL' not in h['content'] for h in hits if h['layer'] == 'memory')
    h0 = db.execute('SELECT hits FROM memories WHERE id=?', (new['id'],)).fetchone()[0]
    assert h0 >= new['hits'] + 1, 'recall should reinforce the memory card'

    # pinned memory is recalled on "继续" even without keyword match
    with db: db.execute('UPDATE memories SET pinned=1 WHERE id=?', (new['id'],))
    cont = brain.recall(db, '继续')
    assert any(h['layer'] == 'memory' and h['id'] == new['id'] and h['pinned'] for h in cont), cont
    with db: db.execute('UPDATE memories SET pinned=0 WHERE id=?', (new['id'],))

    # natural forgetting: old low-value events archived, pinned kept, original text kept
    e4 = brain.capture(db, 'codex', 's4', 'assistant', '旧的临时调试输出，没有长期价值。', 't4')
    e5 = brain.capture(db, 'codex', 's5', 'assistant', '被置顶的旧约定内容。', 't5')
    with db:
        db.execute('UPDATE events SET ts=?, weight=0.35, hits=0, pinned=0 WHERE id=?', (time.time() - 100 * 86400, e4))
        db.execute('UPDATE events SET ts=?, weight=0.35, hits=0, pinned=1 WHERE id=?', (time.time() - 100 * 86400, e5))
    n1, n2 = consolidate.decay(db)
    assert n1 == 1 and n2 == 0, (n1, n2)
    assert db.execute('SELECT state FROM events WHERE id=?', (e4,)).fetchone()[0] == 'archived'
    assert db.execute('SELECT state FROM events WHERE id=?', (e5,)).fetchone()[0] == 'active'
    raw = ''.join(f.read_text() for f in (brain.DATA).glob('*.jsonl'))
    assert '旧的临时调试输出' in raw, 'archived original text must remain in JSONL'

    # index rebuild: wipe FTS tables, rebuild, search still works
    with db:
        db.execute('DELETE FROM cards'); db.execute('DELETE FROM fulltext'); db.execute('DELETE FROM memory_fts')
    assert brain.recall(db, 'SQLite 主数据库') == [] or all(h['layer'] != 'memory' for h in brain.recall(db, 'SQLite 主数据库'))
    consolidate.rebuild(db)
    hits2 = brain.recall(db, 'SQLite 主数据库')
    assert hits2 and hits2[0]['layer'] == 'memory', hits2

    # new fact after rebuild is still consolidated by worker
    e6 = brain.capture(db, 'claude', 's6', 'user', '决定把部署目标统一为 ARM64 原生环境。', 't6')
    while worker.tick(db): pass
    assert db.execute("SELECT count(*) FROM memories WHERE state='active' AND text LIKE '%ARM64%'").fetchone()[0] == 1

    print('PASS: P5 consolidation, dedup reinforcement, supersede versioning, tiered recall, pin, decay(archive+pin), rebuild, worker queue')
