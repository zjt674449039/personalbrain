"""Isolated synthetic test for P5.2: dual-layer scope, dynamic project root, precise sources, two-stage versioning, semantic memory recall, MCP memory archive."""
import asyncio, json, os, shutil, sys, tempfile, time
from pathlib import Path

BASE = Path(__file__).resolve().parent
PY = str(BASE / '.arm64/bin/python')
REAL_HOME = Path.home() / 'Library/Application Support/PersonalBrain/v01'

with tempfile.TemporaryDirectory(dir=BASE / 'runtime') as d:
    os.environ['HOME'] = d
    os.environ.pop('PB_PROJECT', None)
    sys.path.insert(0, str(BASE))
    import brain, consolidate, local_ov

    store = Path(d) / 'Library/Application Support/PersonalBrain/v01'
    store.mkdir(parents=True, exist_ok=True)
    # copy only the loopback OV credentials so semantic tests can hit the real local OpenViking
    if (REAL_HOME / 'ov.conf').exists():
        shutil.copy2(REAL_HOME / 'ov.conf', store / 'ov.conf')
        os.chmod(store / 'ov.conf', 0o600)

    projA = Path(d) / 'projA'; projB = Path(d) / 'projB'; projC = Path(d) / 'projC'; projD = Path(d) / 'projD'
    for p in (projA, projB, projC, projD): p.mkdir()

    # ---------- 1) global preference + project A decision; project B recalls preference only ----------
    dbA = brain.connect('project', str(projA))
    brain.capture(dbA, 'claude', 'a1', 'user', '我的个人偏好：所有 Python 工具一律用 ruff 格式化，禁用 black。', 'ta1')
    brain.capture(dbA, 'claude', 'a1', 'user', '项目 A 决定：内部服务统一监听 18080 端口，并使用 Redis 队列。', 'ta2')
    resA = consolidate.consolidate_all(dbA, use_llm=True)
    print('projA consolidate', json.dumps(resA, ensure_ascii=False)[:240])
    assert resA['modes'].get('llm', 0) == 1, resA
    gdb = brain.connect_named('global')
    gmem = [dict(r) for r in gdb.execute("SELECT * FROM memories WHERE state='active'")]
    amem = [dict(r) for r in dbA.execute("SELECT * FROM memories WHERE state='active'")]
    assert any('ruff' in m['text'] and m['kind'] == 'preference' for m in gmem), gmem
    assert any('18080' in m['text'] for m in amem), amem
    assert not any('18080' in m['text'] for m in gmem), 'project decision leaked into global'
    gdb.close()
    dbB = brain.connect('project', str(projB))
    hB = brain.recall(dbB, 'Python 工具应该用什么格式化工具')
    assert hB and any(h.get('scope') == 'global' and 'ruff' in h['content'] for h in hB), hB
    hB2 = brain.recall(dbB, '内部服务监听哪个端口 Redis 队列')
    assert not any('18080' in h['content'] for h in hB2), 'project A decision leaked into project B recall'
    assert not any('18080' in h['content'] for h in brain.recall(dbB, '继续')), 'continue leaked project A'
    dbB.close()
    # hook auto-routes a brand-new project directory (not <PB>) into its own scope DB
    projE = Path(d) / 'projE'; projE.mkdir()
    brain.hook('codex', {'cwd': str(projE), 'hook_event_name': 'UserPromptSubmit', 'session_id': 'e1', 'prompt': '记住：新项目 E 使用 Go 语言。', 'turn_id': 'te1'})
    assert (store / brain.scope_of(projE.resolve()) / 'events.db').exists(), 'hook did not auto-create project scope'
    dbE = brain.connect('project', str(projE))
    assert dbE.execute('SELECT count(*) FROM events').fetchone()[0] == 1
    dbE.close()
    print('ok 1: dual-layer scope + hook auto routing')

    # ---------- 2) two-stage LLM SUPERSEDE + negation polarity guard + Why-Recall ----------
    dbC = brain.connect('project', str(projC))
    brain.capture(dbC, 'claude', 'c1', 'user', '最初想法：决定启用云端向量嵌入服务（因为想省本机内存）。', 'tc0')
    consolidate.consolidate_all(dbC, use_llm=True)
    m_cloud1 = dbC.execute("SELECT * FROM memories WHERE state='active'").fetchone()
    assert m_cloud1 is not None, 'initial cloud decision missing'
    brain.capture(dbC, 'claude', 'c1', 'user', '改主意了：决定禁用云端向量嵌入服务（因为隐私红线要求原始对话与向量一律本地优先，绝不上云）。', 'tc0_fix')
    r_neg = consolidate.consolidate_all(dbC, use_llm=True)
    print('projC negation reversal', json.dumps(r_neg, ensure_ascii=False)[:220])
    m_cloud1_after = dbC.execute('SELECT * FROM memories WHERE id=?', (m_cloud1['id'],)).fetchone()
    m_cloud2 = dbC.execute("SELECT * FROM memories WHERE state='active' AND id!=?", (m_cloud1['id'],)).fetchone()
    assert m_cloud1_after['state'] == 'superseded' and m_cloud2 is not None and m_cloud2['version'] == 2, (dict(m_cloud1_after), dict(m_cloud2) if m_cloud2 else None)
    assert m_cloud2['rationale'] and m_cloud2['cluster'], dict(m_cloud2)

    # Why-Recall: asking "当时为什么禁用云端向量嵌入 / 之前是怎么想的" returns rationale + superseded history + exact turn!
    why_hits = brain.recall(dbC, '当时为什么禁用云端向量嵌入？之前是怎么想的？')
    assert why_hits and why_hits[0]['layer'] == 'memory', why_hits
    assert why_hits[0].get('rationale') and len(why_hits[0].get('history') or []) >= 2, why_hits[0]
    assert any(h.get('layer') == 'source_turn' for h in why_hits), why_hits
    tr = brain.trace_target(dbC, m_cloud2['id'])
    assert tr['type'] == 'memory' and len(tr['history']) == 2 and len(tr['source_turns']) >= 2, tr
    print('ok 2a: negation reversal guard + Why-Recall + trace_target')

    projC2 = Path(d) / 'projC2'; projC2.mkdir()
    dbC2 = brain.connect('project', str(projC2))
    brain.capture(dbC2, 'claude', 'c1', 'user', '后台共运行 8 个 launchd 服务。', 'tc1')
    r1 = consolidate.consolidate_all(dbC2, use_llm=True)
    old = dbC2.execute("SELECT * FROM memories WHERE state='active'").fetchone()
    assert old is not None and '8' in old['text'], old['text'] if old else None
    brain.capture(dbC2, 'claude', 'c1', 'user', '收敛后后台改为运行 5 个 launchd 服务（因为合并为单实例 ARM64 Ollama）。', 'tc2')
    r2 = consolidate.consolidate_all(dbC2, use_llm=True)
    print('projC2 v2', json.dumps(r2, ensure_ascii=False)[:220])
    old2 = dbC2.execute('SELECT * FROM memories WHERE id=?', (old['id'],)).fetchone()
    new = dbC2.execute("SELECT * FROM memories WHERE state='active'").fetchone()
    assert old2['state'] == 'superseded' and old2['superseded_by'] == new['id'], dict(old2)
    assert new['version'] == 2 and new['supersedes'] == old['id'] and '5' in new['text'], dict(new)
    assert len(json.loads(old['sources'])) == 1 and len(json.loads(new['sources'])) == 1 and old['sources'] != new['sources'], (old['sources'], new['sources'])

    # Source-archive cascade: forgetting the sole source event archives the derived memory; restoring restores it
    sole_ev = json.loads(new['sources'])[0]
    brain.set_event_state(dbC2, sole_ev, 'forget', log_op=False)
    assert dbC2.execute('SELECT state FROM memories WHERE id=?', (new['id'],)).fetchone()[0] == 'archived', 'cascade forget failed'
    brain.set_event_state(dbC2, sole_ev, 'restore', log_op=False)
    assert dbC2.execute('SELECT state FROM memories WHERE id=?', (new['id'],)).fetchone()[0] == 'active', 'cascade restore failed'
    dbC.close(); dbC2.close()
    print('ok 2b: two-stage LLM SUPERSEDE (8->5) + precise sources + source-archive cascade')

    # ---------- 3) archived events: semantic memory recall via OpenViking ----------
    dbD = brain.connect('project', str(projD))
    brain.capture(dbD, 'claude', 'd1', 'user', '项目决定：文本向量索引统一使用 BGE-M3 模型，输出维度为 1024 维。', 'td1')
    rD = consolidate.consolidate_all(dbD, use_llm=True)
    mem = dbD.execute("SELECT * FROM memories WHERE state='active'").fetchone()
    assert mem is not None and 'BGE-M3' in mem['text'], rD
    with dbD: dbD.execute("UPDATE events SET state='archived', ts=?", (time.time() - 61 * 86400,))
    scopeD = brain.scope_of(projD.resolve())
    ov_ok = False
    try:
        local_ov.api('/health', timeout=2)
        ov_ok = True
    except Exception:
        pass
    if ov_ok:
        local_ov.sync(dbD, scope=scopeD)
        query = '语义检索用的向量模型选型和向量维度是多少'
        mid = None; deadline = time.time() + 45
        while time.time() < deadline:
            hits = local_ov.find_scored(query, timeout=3, scope=scopeD)
            if any(h[0] == mem['id'] for h in hits):
                mid = mem['id']; break
            time.sleep(2)
        assert mid, 'OpenViking did not index/return the memory resource in time'
        assert dbD.execute("SELECT count(*) FROM events WHERE state='active'").fetchone()[0] == 0
        hD = brain.recall(dbD, query, None, [mid])
        assert hD and hD[0]['layer'] == 'memory' and hD[0]['id'] == mem['id'] and 'BGE-M3' in hD[0]['content'], hD
        print('ok 3: semantic recall of memory card after all events archived (OV hit)')
    else:
        print('WARN: OpenViking not reachable; semantic step skipped')
    dbD.close()

    # ---------- 4) MCP memory_archive supports memory cards (m...) ----------
    from mcp import ClientSession
    from mcp.client.stdio import stdio_client, StdioServerParameters
    env = dict(os.environ, HOME=d, PB_AGENT='workbuddy', PYTHONPATH=str(BASE))
    params = StdioServerParameters(command=PY, args=[str(BASE / 'mcp_server.py')], env=env, cwd=str(BASE))
    async def mcp_test():
        async with stdio_client(params) as (r, w):
            async with ClientSession(r, w) as session:
                await session.initialize()
                res = await session.call_tool('memory_archive', {'target_id': mem['id'], 'archived': True, 'project_dir': str(projD)})
                d1 = json.loads(res.content[0].text)
                assert d1['changed'] == 1 and d1['table'] == 'memories', d1
                res = await session.call_tool('memory_archive', {'target_id': mem['id'], 'archived': False, 'project_dir': str(projD)})
                d2 = json.loads(res.content[0].text)
                assert d2['changed'] == 1 and d2['table'] == 'memories', d2
                res = await session.call_tool('memory_search', {'query': 'Python 格式化工具', 'project_dir': str(projB)})
                txt = res.content[0].text
                assert 'ruff' in txt, txt[:200]
                res_tr = await session.call_tool('memory_trace', {'target_id': m_cloud2['id'], 'project_dir': str(projC)})
                tr_d = json.loads(res_tr.content[0].text)
                assert tr_d['type'] == 'memory' and len(tr_d['history']) == 2, tr_d
    asyncio.run(mcp_test())
    chk = brain.connect('project', str(projD))
    assert chk.execute('SELECT state FROM memories WHERE id=?', (mem['id'],)).fetchone()[0] == 'active'
    chk.close()
    print('ok 4: MCP memory_archive archives/restores memory cards + project_dir search')

    print('PASS: P5.2 dual-layer scope, hook auto-routing, two-stage LLM SUPERSEDE, precise sources, semantic memory recall after decay, MCP memory_archive')
