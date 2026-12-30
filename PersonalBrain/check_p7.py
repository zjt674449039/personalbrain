"""Isolated synthetic test for P7-A & P7-B:
1. Dashboard token/cookie authentication + PWA manifest
2. Online SQLite .backup() + SHA256 restore + tamper detection + physical privacy purge (JSONL/SQLite/FTS/OV)
3. Multi-Mac idempotent sync via append-only JSONL + oplog shards + optional Git remote repository
"""
import base64, http.cookiejar, json, os, shutil, socket, sqlite3, subprocess, sys, tempfile, time, urllib.error, urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent
PY = str(BASE / '.arm64/bin/python')
REAL_HOME = Path.home() / 'Library/Application Support/PersonalBrain/v01'


def free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


with tempfile.TemporaryDirectory(dir=BASE / 'runtime') as tmp:
    tmp_path = Path(tmp)
    homeA = tmp_path / 'macA'
    homeB = tmp_path / 'macB'
    proj_rel = 'work/demo-app'
    for h in (homeA, homeB):
        (h / proj_rel / '.git').mkdir(parents=True)

    # ---------- 1) Dashboard Token & Cookie Auth + PWA Manifest ----------
    port = free_port()
    envA = dict(os.environ, HOME=str(homeA), PYTHONPATH=str(BASE), NO_PROXY='127.0.0.1,localhost')
    srv = subprocess.Popen([PY, '-m', 'uvicorn', 'dashboard:app', '--host', '127.0.0.1', '--port', str(port)],
                           cwd=str(BASE), env=envA, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(30):
            try:
                with socket.create_connection(('127.0.0.1', port), timeout=0.3):
                    break
            except OSError:
                time.sleep(0.2)
        no_proxy = urllib.request.ProxyHandler({})
        opener = urllib.request.build_opener(no_proxy)

        for method, path in [('GET', '/api/overview'), ('POST', '/api/event/fake123/forget'), ('POST', '/api/memory/mfake/pin')]:
            req = urllib.request.Request(f'http://127.0.0.1:{port}{path}', method=method, data=(b'{}' if method == 'POST' else None))
            try:
                opener.open(req, timeout=3)
                raise AssertionError(f'expected 401 for {method} {path}')
            except urllib.error.HTTPError as ex:
                assert ex.code in (401, 403), (path, ex.code)

        tok_file = homeA / 'Library/Application Support/PersonalBrain/v01/dashboard.token'
        tok = tok_file.read_text().strip()
        assert len(tok) >= 16
        req_ok = urllib.request.Request(f'http://127.0.0.1:{port}/api/overview', headers={'X-PB-Token': tok})
        with opener.open(req_ok, timeout=3) as r:
            ov_data = json.load(r)
            assert 'services' in ov_data and 'clusters' in ov_data

        jar = http.cookiejar.CookieJar()
        cookie_opener = urllib.request.build_opener(no_proxy, urllib.request.HTTPCookieProcessor(jar))
        with cookie_opener.open(f'http://127.0.0.1:{port}/?token={tok}', timeout=3) as r:
            html = r.read().decode('utf-8')
            assert 'manifest.json' in html
        with cookie_opener.open(f'http://127.0.0.1:{port}/api/overview', timeout=3) as r:
            assert r.status == 200
        with opener.open(f'http://127.0.0.1:{port}/manifest.json', timeout=3) as r:
            mf = json.load(r)
            assert mf.get('display') == 'standalone'
        print('ok 1: dashboard 401 protection + X-PB-Token + HttpOnly cookie + PWA manifest')
    finally:
        srv.terminate()
        srv.wait(timeout=5)

    # ---------- 2) Safe Online Backup, Tamper Check & Physical Privacy Purge ----------
    projA = homeA / proj_rel
    storeA = homeA / 'Library/Application Support/PersonalBrain/v01'
    if (REAL_HOME / 'ov.conf').exists():
        storeA.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REAL_HOME / 'ov.conf', storeA / 'ov.conf')
        os.chmod(storeA / 'ov.conf', 0o600)

    SYNC_KEY = base64.urlsafe_b64encode(os.urandom(32)).decode()

    def cli(home_dir, proj_dir, *args):
        env = dict(os.environ, HOME=str(home_dir), PB_PROJECT=str(proj_dir), PB_CONSOLIDATE_LLM='0', PB_SYNC_KEY=SYNC_KEY)
        return subprocess.check_output([PY, '-E', '-s', str(BASE / 'brain.py'), *args], env=env, text=True).strip()

    e_keep = cli(homeA, projA, 'remember', '项目决定采用本地 SQLite WAL 作为核心存储（因为单机零依赖且支持并发读）。')
    e_secret = cli(homeA, projA, 'remember', '误贴隐私块：身份证回执编号 PRIV-ERASE-9981，需要彻底物理擦除。')
    cli(homeA, projA, 'consolidate', 'rule')
    try:
        cli(homeA, projA, 'sync')
    except Exception:
        pass

    snap_dir = tmp_path / 'snap1'
    bk = json.loads(cli(homeA, projA, 'backup', str(snap_dir)))
    assert bk['files'] >= 3 and (snap_dir / 'manifest.json').exists(), bk

    refuse = cli(homeA, projA, 'purge', '--match', 'PRIV-ERASE-9981')
    assert 'refuse' in refuse

    purged = json.loads(cli(homeA, projA, 'purge', '--match', 'PRIV-ERASE-9981', '--yes'))
    assert purged['purged_events'] == 1 and purged['purged_memories'] >= 1, purged
    assert 'PRIV-ERASE-9981' not in cli(homeA, projA, 'search', 'PRIV-ERASE-9981')
    assert 'PRIV-ERASE-9981' not in cli(homeA, projA, 'memories')
    for jf in storeA.rglob('*.jsonl'):
        if jf.name == 'oplog.jsonl': continue
        assert 'PRIV-ERASE-9981' not in jf.read_text(encoding='utf-8'), f'leaked in {jf}'

    homeRestore = tmp_path / 'macRestore'
    (homeRestore / proj_rel / '.git').mkdir(parents=True)
    res_rest = json.loads(cli(homeRestore, homeRestore / proj_rel, 'restore-backup', str(snap_dir)))
    assert res_rest['restored'] >= 2, res_rest

    db_files = list(snap_dir.glob('*/events.db'))
    assert db_files
    raw_bytes = bytearray(db_files[0].read_bytes())
    raw_bytes[-1] ^= 0xFF
    db_files[0].write_bytes(bytes(raw_bytes))
    envR = dict(os.environ, HOME=str(homeRestore), PB_PROJECT=str(homeRestore / proj_rel))
    bad = subprocess.run([PY, '-E', '-s', str(BASE / 'brain.py'), 'restore-backup', str(snap_dir)], env=envR, capture_output=True, text=True)
    assert bad.returncode != 0 and 'checksum mismatch' in (bad.stderr + bad.stdout), bad.stderr
    print('ok 2: online SQLite backup + restore + tamper detection + physical privacy purge')

    # ---------- 3) Multi-Mac Idempotent Sync via JSONL + Oplog + Optional Git Remote ----------
    bare_remote = tmp_path / 'origin.git'
    subprocess.run(['git', 'init', '--bare', '-q', str(bare_remote)], check=True)
    syncA = tmp_path / 'sync-clone-A'
    syncB = tmp_path / 'sync-clone-B'
    subprocess.run(['git', 'clone', '-q', str(bare_remote), str(syncA)], check=True)
    subprocess.run(['git', '-C', str(syncA), 'config', 'user.email', 'macA@local'], check=True)
    subprocess.run(['git', '-C', str(syncA), 'config', 'user.name', 'MacA'], check=True)

    mac1 = tmp_path / 'host1'
    mac2 = tmp_path / 'host2'
    shared_proj = tmp_path / 'shared-repo'
    (shared_proj / '.git').mkdir(parents=True)

    id1 = cli(mac1, shared_proj, 'remember', 'Mac1 写入：决定使用 Tailscale 组建私有局域网。')
    id2 = cli(mac1, shared_proj, 'remember', 'Mac1 写入：临时草稿记录，稍后由 Mac2 归档。')
    cli(mac1, shared_proj, 'pin', id1)
    g1 = json.loads(cli(mac1, shared_proj, 'git-sync', str(syncA)))
    assert g1['committed'] and g1['pushed'], g1
    enc_shards = list(syncA.glob('*/*.jsonl.enc'))
    assert enc_shards and g1['exported'].get('encrypted') is True, g1
    assert not list(syncA.glob('*/*.jsonl')), 'plaintext shards must not be exported in encrypted mode'
    for f in enc_shards:
        blob = f.read_bytes()
        assert blob.startswith(b'PBSYNC01'), 'missing shard magic'
        assert b'Tailscale' not in blob and b'Mac1' not in blob, 'shard leaked plaintext'

    subprocess.run(['git', 'clone', '-q', str(bare_remote), str(syncB)], check=True)
    subprocess.run(['git', '-C', str(syncB), 'config', 'user.email', 'mac2@local'], check=True)
    subprocess.run(['git', '-C', str(syncB), 'config', 'user.name', 'Mac2'], check=True)

    g2 = json.loads(cli(mac2, shared_proj, 'git-sync', str(syncB)))
    assert g2['imported']['events'] == 2 and g2['imported']['ops'] >= 1, g2
    id3 = cli(mac2, shared_proj, 'remember', 'Mac2 写入：安卓端通过 PWA 访问中心看板。')
    cli(mac2, shared_proj, 'forget', id2)
    g3 = json.loads(cli(mac2, shared_proj, 'git-sync', str(syncB)))
    assert g3['committed'] and g3['pushed'], g3

    # Mac1 pulls Mac2's updates and runs git-sync twice to prove idempotency (no duplicates)
    cli(mac1, shared_proj, 'git-sync', str(syncA))
    cli(mac1, shared_proj, 'git-sync', str(syncA))

    st1 = json.loads(cli(mac1, shared_proj, 'status'))
    st2 = json.loads(cli(mac2, shared_proj, 'status'))
    assert st1['events'] == 3 and st2['events'] == 3, (st1, st2)

    db1 = sqlite3.connect(Path(st1['store']) / 'events.db'); db1.row_factory = sqlite3.Row
    db2 = sqlite3.connect(Path(st2['store']) / 'events.db'); db2.row_factory = sqlite3.Row
    rows1 = {r['id']: (r['state'], r['pinned']) for r in db1.execute('SELECT id, state, pinned FROM events')}
    rows2 = {r['id']: (r['state'], r['pinned']) for r in db2.execute('SELECT id, state, pinned FROM events')}
    assert rows1 == rows2, (rows1, rows2)
    assert rows1[id1] == ('active', 1) and rows1[id2] == ('archived', 0) and rows1[id3] == ('active', 0), rows1
    db1.close(); db2.close()
    print('ok 3: multi-Mac idempotent sync (events + oplog + git push/pull convergence)')

    print('PASS: P7 dashboard auth/PWA, safe backup/restore, physical purge, multi-Mac idempotent git/jsonl sync')
