#!/usr/bin/env python3
"""Background worker: drains the jobs queue for every scope (consolidate/decay/rebuild) and schedules maintenance."""
import contextlib, json, os, time, traceback
import brain, consolidate

INTERVAL = float(os.getenv('PB_WORKER_INTERVAL', '10'))


def tick_scope(db):
    scope = brain.db_scope(db)
    if db.execute("SELECT 1 FROM events WHERE processed=0 AND state='active' LIMIT 1").fetchone():
        mode = 'rule' if os.getenv('PB_CONSOLIDATE_LLM') == '0' else 'llm'
        consolidate.enqueue(db, 'consolidate', {'mode': mode})
    row = db.execute("SELECT value FROM meta WHERE key='last_decay'").fetchone()
    if not row or time.time() - float(row['value']) > 86400:
        consolidate.enqueue(db, 'decay')
    job = db.execute("SELECT * FROM jobs WHERE status='queued' AND run_after<=? ORDER BY id LIMIT 1", (time.time(),)).fetchone()
    if not job: return None
    with db:
        db.execute("UPDATE jobs SET status='running' WHERE id=?", (job['id'],))
    t0 = time.time()
    try:
        res = consolidate.run_job(db, job)
        elapsed = round(time.time() - t0, 2)
        text = json.dumps(res, ensure_ascii=False)
        with db:
            db.execute("UPDATE jobs SET status='done', finished=?, error=NULL, result=? WHERE id=?", (time.time(), text[:4000], job['id']))
        print(time.strftime('%F %T'), scope, 'done', job['kind'], text[:260], 'elapsed', elapsed, flush=True)
    except Exception as exc:
        attempts = (job['attempts'] or 0) + 1
        status = 'failed' if attempts >= 3 else 'queued'
        with db:
            db.execute("UPDATE jobs SET status=?, attempts=?, run_after=?, error=? WHERE id=?",
                       (status, attempts, time.time() + 60 * attempts, (type(exc).__name__ + ': ' + str(exc))[:300], job['id']))
        print(time.strftime('%F %T'), scope, 'job failed', job['kind'], attempts, type(exc).__name__, str(exc)[:160], flush=True)
    return job['kind']


tick = tick_scope


def tick_all():
    did = None
    for name in brain.all_scopes():
        try:
            with contextlib.closing(brain.connect_named(name)) as db:
                while True:
                    k = tick_scope(db)
                    if not k: break
                    did = k
        except Exception:
            traceback.print_exc()
    return did


def main():
    print(time.strftime('%F %T'), 'worker started, interval', INTERVAL, 'scopes', brain.all_scopes(), flush=True)
    while True:
        try:
            while tick_all(): pass
        except Exception:
            traceback.print_exc()
        time.sleep(INTERVAL)


if __name__ == '__main__':
    main()
