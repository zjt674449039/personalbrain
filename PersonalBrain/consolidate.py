"""Background consolidation: compress events into memory cards, two-stage version decisions, decay, rebuild."""
import hashlib, json, os, re, sqlite3, time, urllib.request
import brain

LLM_URL = os.getenv('PB_CONSOLIDATE_URL', 'http://127.0.0.1:11434/v1')
LLM_MODEL = os.getenv('PB_CONSOLIDATE_MODEL', 'qwen2.5:3b')
KINDS = ('decision', 'preference', 'fact', 'task', 'note')
KIND_MAP = {'决定':'decision','决策':'decision','decision':'decision','偏好':'preference','preference':'preference',
            '事实':'fact','fact':'fact','任务':'task','待办':'task','task':'task','笔记':'note','note':'note'}

CARD_SCHEMA = {
    'type': 'object',
    'properties': {'cards': {'type': 'array', 'items': {
        'type': 'object',
        'properties': {
            'kind': {'type': 'string', 'enum': list(KINDS)},
            'text': {'type': 'string'},
            'rationale': {'type': 'string'},
            'cluster': {'type': 'string'},
            'tags': {'type': 'array', 'items': {'type': 'string'}},
            'importance': {'type': 'number'},
            'refs': {'type': 'array', 'items': {'type': 'integer'}},
            'global': {'type': 'boolean'},
        },
        'required': ['kind', 'text', 'rationale', 'cluster', 'tags', 'importance', 'refs', 'global'],
    }}},
    'required': ['cards'],
}
DECIDE_SCHEMA = {
    'type': 'object',
    'properties': {'action': {'type': 'string', 'enum': ['ADD', 'REINFORCE', 'SUPERSEDE']}, 'target_id': {'type': 'string'}},
    'required': ['action', 'target_id'],
}

NEG_RE = re.compile(r'不用|禁用|不采用|不使用|禁止|关闭|移除|取消|放弃|停用|不启用|下线|去掉|never|disable|disabled|drop|remove', re.I)
TRANS_RE = re.compile(r'改用|改为|换成|替换为|切换为|升级为|收敛后|调整为|迁回', re.I)


def llm_enabled():
    return os.getenv('PB_CONSOLIDATE_LLM', '1') != '0'


def jaccard(a, b):
    if not a or not b: return 0.0
    return len(a & b) / len(a | b)


def normalize_kind(k):
    return KIND_MAP.get(str(k or '').strip().lower(), 'note')


def infer_cluster(text, tags=()):
    blob = (text or '') + ' ' + ' '.join(tags or [])
    for name, pat in [
        ('数据库与存储', r'sqlite|postgres|fts|jsonl|数据库|存储|表结构|wal|索引'),
        ('模型与向量', r'ollama|bge-m3|qwen|openviking|vlm|向量|嵌入|embedding|模型|推理|arm64'),
        ('服务与运维', r'launchd|launchctl|plist|daemon|worker|端口|服务|沙箱|pbinstaller|看板|dashboard'),
        ('客户端与MCP', r'claude|codex|workbuddy|deepseek|mcp|hook|钩子|skill|技能|桥接|bridge'),
        ('安全与同步', r'脱敏|隐私|加密|token|鉴权|backup|备份|purge|擦除|oplog|同步|github'),
        ('编码与规范', r'ruff|black|python|go|rust|格式化|代码风格|规范|测试'),
    ]:
        if re.search(pat, blob, re.I): return name
    return (tags[0][:8] if tags else '常规记忆')


def extract_rationale_rule(text):
    m = re.search(r'(?:因为|由于|原因[是为：:]|理由[是为：:]|考量[是为：:]|为了|旨在|受限于|避免|防止|因\s*)([^。！？\n]{3,120})', text or '')
    if m: return m.group(0).strip()[:140]
    m2 = re.search(r'[（(]([^）)]{4,90})[）)]', text or '')
    if m2 and re.search(r'因|慢|超时|退役|隐私|安全|兼容|避免|防止|优先|限制', m2.group(1)):
        return m2.group(1).strip()[:140]
    return ''


def has_polarity_conflict(new_text, old_text):
    """Detect negation reversal, numeric metric updates, or explicit replacement transitions."""
    n_neg = bool(NEG_RE.search(new_text or ''))
    o_neg = bool(NEG_RE.search(old_text or ''))
    if n_neg != o_neg:
        return True
    n_nums = re.findall(r'\d+(?:\.\d+)?', new_text or '')
    o_nums = re.findall(r'\d+(?:\.\d+)?', old_text or '')
    if n_nums and o_nums and n_nums != o_nums:
        return True
    if TRANS_RE.search(new_text or '') and brain.terms(new_text or '') != brain.terms(old_text or ''):
        return True
    return False


def _hybrid_cfg():
    url = os.getenv('PB_HYBRID_URL', '').strip()
    if url:
        return {'enabled': True, 'api_base': url, 'api_key': os.getenv('PB_HYBRID_KEY', ''), 'model': os.getenv('PB_HYBRID_MODEL', LLM_MODEL)}
    conf = brain.HOME / 'llm.conf'
    if conf.exists():
        try:
            d = json.loads(conf.read_text())
            if d.get('enabled') and d.get('api_base'): return d
        except Exception:
            pass
    return None


def _chat(messages, schema=None, max_tokens=700, timeout=60):
    """Route to optional user-enabled hybrid OpenAI-compatible API (redacted text only) or local native ARM64 Ollama."""
    hyb = _hybrid_cfg()
    if hyb:
        try:
            safe_msgs = [{'role': m['role'], 'content': brain.clean(m['content'])} for m in messages]
            body = {'model': hyb.get('model') or LLM_MODEL, 'messages': safe_msgs, 'temperature': 0, 'max_tokens': max_tokens,
                    'response_format': {'type': 'json_object'}}
            headers = {'Content-Type': 'application/json'}
            if hyb.get('api_key'): headers['Authorization'] = 'Bearer ' + hyb['api_key']
            req = urllib.request.Request(hyb['api_base'].rstrip('/') + '/chat/completions', data=json.dumps(body).encode(), headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                d = json.load(r)
            return ((d.get('choices') or [{}])[0].get('message') or {}).get('content') or ''
        except Exception:
            pass  # seamlessly fall back to local Ollama
    base = LLM_URL.rstrip('/')
    if base.endswith('/v1'): base = base[:-3]
    body = {'model': LLM_MODEL, 'messages': messages, 'stream': False, 'options': {'temperature': 0, 'num_predict': max_tokens}}
    if schema: body['format'] = schema
    req = urllib.request.Request(base + '/api/chat', data=json.dumps(body).encode(), headers={'Content-Type': 'application/json'})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout) as r:
        d = json.load(r)
    return (d.get('message') or {}).get('content') or ''


def heuristic_cards(events):
    """Rule-based fallback used when the local model is disabled, slow or returns garbage."""
    cards = []
    for i, e in enumerate(events):
        text = (e['text'] or '').strip()
        if not text: continue
        if e['role'] == 'assistant' and len(text) < 6: continue
        if re.match(r'^(收到|好的|明白|已记录|ok|原生联调测试[：:]只回复)', text, re.I): continue
        brief = brain.excerpt(text)
        if len(brief) < 4: continue
        kind = 'note'
        if re.search('决定|确定|采用|改用|选择|统一|约束|禁用|启用|decided|adopt', text, re.I): kind = 'decision'
        elif re.search('偏好|喜欢|习惯|不要|避免|一律|prefer|always|never', text, re.I): kind = 'preference'
        elif re.search('下一步|待办|计划|里程碑|todo|next step', text, re.I): kind = 'task'
        elif e['role'] == 'user': kind = 'fact'
        imp = 1.0 if kind in ('decision', 'preference') and e['role'] == 'user' else (0.8 if kind in ('decision', 'preference') else 0.5)
        rat = extract_rationale_rule(text)
        clus = infer_cluster(text)
        cards.append({'kind': kind, 'text': brief[:200], 'rationale': rat, 'cluster': clus,
                      'tags': [], 'importance': imp, 'refs': [i], 'global': kind == 'preference'})
    return cards


def llm_cards(events, timeout=60):
    lines = []
    for i, e in enumerate(events):
        who = '用户' if e['role'] == 'user' else '助手'
        t = re.sub(r'\s+', ' ', e['text'] or '')[:320]
        lines.append('[#%d][%s] %s' % (i, who, t))
    prompt = ('你是长期记忆整理器。从下列编号对话片段中提炼值得长期记住的要点。规则：\n'
              '1) 凡包含技术方案、架构决定、用户偏好、事实结论、待办任务的片段都必须提炼成卡片；仅当整段全是“好的/收到”等纯寒暄回执时才输出空数组。\n'
              '2) text 写清楚结论要点（一句中文，≤80字，不可半截断句）。\n'
              '3) rationale 专门记录“当时为什么这么想 / 权衡依据 / 解决什么痛点或限制”（≤120字；若原文未提及原因则填空字符串 ""）。\n'
              '4) cluster 填写 2-8 字的主题簇名称（将同领域记忆归入统一专题，如“数据库与存储”、“模型与向量”、“服务与运维”、“客户端与MCP”、“安全与同步”、“编码与规范”）。\n'
              '5) 每条独立的决定、偏好、重要事实必须分别生成独立卡片，严禁遗漏任何一个重要片段！refs 必填对应来源片段编号数组（如 [0]）；仅跨所有项目通用的个人偏好/编码习惯设 global=true，凡涉及特定项目、端口、组件选型的内部决定一律设 global=false。\n'
              '只输出 JSON：{"cards":[...]}\n\n' + '\n'.join(lines))
    content = _chat([{'role': 'user', 'content': prompt}], CARD_SCHEMA, max_tokens=900, timeout=timeout)
    d = json.loads(content)  # raises on invalid JSON -> caller records rule_fallback
    cards = []
    for it in (d.get('cards') or [])[:8]:
        if not isinstance(it, dict): continue
        t = str(it.get('text') or '').strip()
        if len(t) < 4: continue
        if re.match(r'^(记录了|好的|已记录|收到|明白|需要做出最终决定|需要执行下一步)', t) and len(t) < 24: continue
        tags = [str(x)[:16] for x in (it.get('tags') if isinstance(it.get('tags'), list) else []) if '=' not in str(x)][:3]
        try: imp = float(it.get('importance', 0.6))
        except Exception: imp = 0.6
        refs = sorted({int(x) for x in (it.get('refs') or []) if isinstance(x, (int, float)) and 0 <= int(x) < len(events)})
        if not refs and len(events) == 1: refs = [0]
        src_concat = ' '.join((events[idx]['text'] or '') for idx in refs)
        rat = str(it.get('rationale') or '').strip()[:140] or extract_rationale_rule(src_concat)
        clus = str(it.get('cluster') or '').strip()[:16] or infer_cluster(t, tags)
        cards.append({'kind': normalize_kind(it.get('kind')), 'text': t[:200], 'rationale': rat, 'cluster': clus,
                      'tags': tags, 'importance': max(0.1, min(1.0, imp)), 'refs': refs, 'global': bool(it.get('global'))})
    return cards


def decide(new_text, new_kind, candidates, timeout=30):
    """Stage-2 LLM decision: ADD / REINFORCE / SUPERSEDE against candidate old cards."""
    lines = ['新记忆卡：[%s] %s' % (new_kind, new_text)]
    for c in candidates:
        lines.append('旧卡 %s [%s] %s' % (c['id'], c['kind'], (c['text'] or '')[:120]))
    prompt = ('判断新记忆卡与旧卡的关系，只输出 JSON。\n'
              '- REINFORCE：旧卡与新卡表达完全一致的事实/决定（同义重复，无极性反转、无数量或方案改变），target_id 填旧卡 id；\n'
              '- SUPERSEDE：新卡是对旧卡同一主题的推翻纠正、极性反转（如启用变禁用）、数量/端口/模型/方案更新，旧卡应保留为历史版本并由新卡取代，target_id 填旧卡 id；\n'
              '- ADD：新卡与旧卡讨论的是不同独立事项，target_id 填空字符串。\n\n' + '\n'.join(lines))
    content = _chat([{'role': 'user', 'content': prompt}], DECIDE_SCHEMA, max_tokens=120, timeout=timeout)
    d = json.loads(content)
    action = str(d.get('action') or 'ADD').upper()
    tid = str(d.get('target_id') or '')
    cmap = {c['id']: c for c in candidates}
    if action in ('REINFORCE', 'SUPERSEDE') and tid in cmap:
        if action == 'REINFORCE' and has_polarity_conflict(new_text, cmap[tid]['text']):
            return 'SUPERSEDE', tid
        return action, tid
    return 'ADD', ''


def candidates_for(target_db, keys, text, scope):
    cand = {}
    if keys:
        try:
            for r in target_db.execute("SELECT m.* FROM memory_fts f JOIN memories m ON m.id=f.id WHERE memory_fts MATCH ? AND m.state='active' ORDER BY rank LIMIT 8",
                                       (' OR '.join('"' + k + '"' for k in keys),)):
                cand[r['id']] = (r, 0.0)
        except sqlite3.Error:
            pass
    try:
        from local_ov import find_scored
        sem = {mid: score for mid, score in find_scored(text[:200], timeout=1.2, scope=scope) if mid.startswith('m') and score >= 0.55}
    except Exception:
        sem = {}
    if sem:
        q = "SELECT * FROM memories WHERE state='active' AND id IN (%s)" % ','.join('?' * len(sem))
        for r in target_db.execute(q, list(sem)):
            cand[r['id']] = (r, max(sem.get(r['id'], 0), cand.get(r['id'], (None, 0))[1] if r['id'] in cand else 0))
    out = []
    for mid, (m, s) in cand.items():
        sim = jaccard(keys, brain.terms((m['text'] or '') + ' ' + (m['tags'] or '')))
        if sim >= 0.20 or s >= 0.55:
            out.append((sim + s, m))
    out.sort(key=lambda x: x[0], reverse=True)
    return [m for _, m in out[:5]]


def store_card(db, card, source_ids, now=None, scope='project', use_llm=True, stats=None):
    """Insert a memory card after a two-stage ADD/REINFORCE/SUPERSEDE decision. Returns (id or None, action)."""
    now = now or time.time()
    text = re.sub(r'\s+', ' ', card.get('text') or '').strip()[:240]
    if len(text) < 4: return None, 'skip'
    kind = normalize_kind(card.get('kind'))
    tags = [str(t)[:16] for t in (card.get('tags') or [])[:3]]
    rationale = re.sub(r'\s+', ' ', str(card.get('rationale') or '')).strip()[:160]
    cluster = re.sub(r'\s+', ' ', str(card.get('cluster') or '')).strip()[:16] or infer_cluster(text, tags)
    keys = brain.terms(text + ' ' + ' '.join(tags))
    cands = candidates_for(db, keys, text, scope)
    action, tid, mode = 'ADD', '', 'none'
    if cands:
        if use_llm and llm_enabled():
            try:
                action, tid = decide(text, kind, cands); mode = 'llm'
            except Exception:
                action, tid, mode = 'ADD', '', 'rule_fallback'
        else:
            mode = 'rule'
        if mode in ('rule', 'rule_fallback'):
            best = cands[0]
            sim = jaccard(keys, brain.terms((best['text'] or '') + ' ' + (best['tags'] or '')))
            conflict = has_polarity_conflict(text, best['text'])
            if sim >= 0.72 and not conflict:
                action, tid = 'REINFORCE', best['id']
            elif (sim >= 0.35 or (sim >= 0.25 and conflict)) and kind in ('decision', 'preference', 'fact', 'task') and best['kind'] == kind:
                action, tid = 'SUPERSEDE', best['id']
    if stats is not None:
        stats[mode] = stats.get(mode, 0) + 1
        stats[action] = stats.get(action, 0) + 1
    if action == 'REINFORCE' and tid:
        old = db.execute('SELECT * FROM memories WHERE id=?', (tid,)).fetchone()
        if old:
            try: old_src = json.loads(old['sources'] or '[]')
            except Exception: old_src = []
            merged = json.dumps(list(dict.fromkeys(old_src + list(source_ids))))
            keep_rat = rationale if (rationale and not (old['rationale'] or '').strip()) else (old['rationale'] or '')
            keep_clus = (old['cluster'] or '').strip() or cluster
            with db:
                db.execute("UPDATE memories SET weight=MIN(1.6, COALESCE(weight,1)+0.1), hits=COALESCE(hits,0)+1, updated=?, sources=?, rationale=?, cluster=? WHERE id=?",
                           (now, merged, keep_rat, keep_clus, tid))
            return None, 'REINFORCE'
    mid = 'm' + hashlib.sha256(brain.encode([text, now, scope]).encode()).hexdigest()[:23]
    supersedes = None; version = 1
    if action == 'SUPERSEDE' and tid:
        old = db.execute('SELECT * FROM memories WHERE id=?', (tid,)).fetchone()
        if old:
            supersedes = tid; version = (old['version'] or 1) + 1
            if not cluster and (old['cluster'] or '').strip(): cluster = old['cluster']
            with db:
                db.execute("UPDATE memories SET state='superseded', superseded_by=?, updated=? WHERE id=?", (mid, now, tid))
    fts_blob = ' '.join(sorted(brain.terms(text + ' ' + rationale + ' ' + cluster + ' ' + ' '.join(tags))))
    with db:
        db.execute("INSERT INTO memories(id,ts,updated,kind,text,rationale,cluster,tags,sources,weight,pinned,hits,state,supersedes,version,synced) VALUES(?,?,?,?,?,?,?,?,?,?,0,0,'active',?,?,0)",
                   (mid, now, now, kind, text, rationale, cluster, json.dumps(tags, ensure_ascii=False), json.dumps(list(source_ids)), float(card.get('importance', 0.6)), supersedes, version))
        db.execute("INSERT INTO memory_fts VALUES(?,?)", (mid, fts_blob))
    return mid, ('SUPERSEDE' if supersedes else 'ADD')


def _record_stats(db, res):
    row = db.execute("SELECT value FROM meta WHERE key='consolidate_stats'").fetchone()
    try: acc = json.loads(row['value']) if row else {}
    except Exception: acc = {}
    acc['batches'] = acc.get('batches', 0) + 1
    acc['events'] = acc.get('events', 0) + res['events']
    acc['new'] = acc.get('new', 0) + res['new']
    acc['llm_batches'] = acc.get('llm_batches', 0) + (1 if res['mode'] == 'llm' else 0)
    acc['rule_fallback_batches'] = acc.get('rule_fallback_batches', 0) + (1 if res['mode'] == 'rule_fallback' else 0)
    acc['rule_batches'] = acc.get('rule_batches', 0) + (1 if res['mode'] == 'rule' else 0)
    for k in ('ADD', 'REINFORCE', 'SUPERSEDE'):
        acc[k] = acc.get(k, 0) + res['actions'].get(k, 0)
    for k in ('llm', 'rule', 'rule_fallback', 'none'):
        acc['decide_' + k] = acc.get('decide_' + k, 0) + res['decisions'].get(k, 0)
    with db: db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('consolidate_stats',?)", (json.dumps(acc, ensure_ascii=False),))


def consolidate(db, use_llm=True, batch=5):
    """Compress one batch of unprocessed events into memory cards. Returns a result dict."""
    rows = db.execute("SELECT * FROM events WHERE processed=0 AND state='active' ORDER BY ts LIMIT ?", (batch,)).fetchall()
    if not rows: return {'new': 0, 'events': 0, 'elapsed': 0.0, 'mode': 'none', 'actions': {}, 'decisions': {}}
    t0 = time.time(); src_scope = brain.db_scope(db)
    if use_llm and llm_enabled():
        try:
            cards = llm_cards(rows); mode = 'llm'
            # Ensure small local 3B models never silently drop explicit high-importance user decisions/preferences
            covered = {idx for c in cards for idx in (c.get('refs') or [])}
            missed = [(i, r) for i, r in enumerate(rows) if i not in covered and r['role'] == 'user' and (r['weight'] or 0) >= 0.9]
            for idx, mr in missed:
                try:
                    sub = llm_cards([mr], timeout=30)
                except Exception:
                    sub = []
                if not sub:
                    sub = heuristic_cards([mr])
                for sc in sub:
                    sc['refs'] = [idx]
                    cards.append(sc)
        except Exception:
            cards = heuristic_cards(rows); mode = 'rule_fallback'
    else:
        cards = heuristic_cards(rows); mode = 'rule'
    stats = {}; new = 0; gdb = None
    try:
        for c in cards:
            refs = c.get('refs') or []
            src_ids = [rows[i]['id'] for i in refs if 0 <= i < len(rows)]
            src_txt = ' '.join((rows[i]['text'] or '') for i in refs if 0 <= i < len(rows))
            proj_bound = bool(re.search(r'本项目|项目\s*[A-Za-z0-9]|内部服务|监听\s*\d+\s*端口|\.py\b|P[0-7]\b|launchd|验证[：:]|已知限制|看板|OpenViking', (c.get('text') or '') + ' ' + src_txt))
            explicit_global = bool(re.search(r'个人偏好|我的偏好|我的习惯|所有项目|跨项目|一律用|全局偏好|personal preference|across projects', (c.get('text') or '') + ' ' + src_txt, re.I))
            if explicit_global and not proj_bound:
                c['kind'] = 'preference'
            to_global = (not proj_bound) and (normalize_kind(c.get('kind')) == 'preference' or (bool(c.get('global')) and explicit_global))
            if to_global:
                if src_scope == 'global': tdb, tscope = db, 'global'
                else:
                    if gdb is None: gdb = brain.connect_named('global')
                    tdb, tscope = gdb, 'global'
            else:
                tdb, tscope = db, src_scope
            mid, act = store_card(tdb, c, src_ids, time.time(), tscope, use_llm=use_llm, stats=stats)
            if mid: new += 1
    finally:
        if gdb is not None: gdb.close()
    with db:
        db.executemany('UPDATE events SET processed=1 WHERE id=?', [(r['id'],) for r in rows])
    res = {'new': new, 'events': len(rows), 'elapsed': round(time.time() - t0, 2), 'mode': mode,
           'actions': {k: stats.get(k, 0) for k in ('ADD', 'REINFORCE', 'SUPERSEDE')},
           'decisions': {k: stats.get(k, 0) for k in ('llm', 'rule', 'rule_fallback', 'none')}}
    _record_stats(db, res)
    return res


def consolidate_all(db, use_llm=True, max_batches=40):
    total = {'new': 0, 'events': 0, 'elapsed': 0.0, 'batches': 0, 'modes': {}, 'actions': {}, 'decisions': {}}
    for _ in range(max_batches):
        if not db.execute("SELECT 1 FROM events WHERE processed=0 AND state='active' LIMIT 1").fetchone(): break
        r = consolidate(db, use_llm=use_llm)
        if r['mode'] == 'none': break
        total['new'] += r['new']; total['events'] += r['events']; total['elapsed'] = round(total['elapsed'] + r['elapsed'], 2); total['batches'] += 1
        total['modes'][r['mode']] = total['modes'].get(r['mode'], 0) + 1
        for k, v in r['actions'].items(): total['actions'][k] = total['actions'].get(k, 0) + v
        for k, v in r['decisions'].items(): total['decisions'][k] = total['decisions'].get(k, 0) + v
    return total


def decay(db, now=None, event_days=60, memory_days=180):
    """Natural forgetting: archive stale low-value items (original text is never deleted)."""
    now = now or time.time()
    ev_cut = now - event_days * 86400; mem_cut = now - memory_days * 86400
    with db:
        n1 = db.execute("UPDATE events SET state='archived' WHERE state='active' AND COALESCE(pinned,0)=0 AND COALESCE(hits,0)=0 AND COALESCE(weight,0)<=0.4 AND ts<?", (ev_cut,)).rowcount
        n2 = db.execute("UPDATE memories SET state='archived' WHERE state='active' AND COALESCE(pinned,0)=0 AND COALESCE(hits,0)=0 AND COALESCE(weight,1)<=0.5 AND ts<?", (mem_cut,)).rowcount
        db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('last_decay',?)", (str(now),))
    return [n1, n2]


def rebuild(db):
    """Rebuild all local FTS indexes from events and memories (indexes are disposable)."""
    with db:
        db.execute('DELETE FROM cards'); db.execute('DELETE FROM fulltext'); db.execute('DELETE FROM memory_fts')
        for r in db.execute('SELECT id,text,brief FROM events'):
            db.execute('INSERT INTO cards VALUES(?,?)', (r['id'], ' '.join(sorted(brain.terms(r['brief'] or '')))))
            db.execute('INSERT INTO fulltext VALUES(?,?)', (r['id'], ' '.join(sorted(brain.terms(r['text'] or '')))))
        for m in db.execute('SELECT id,text,rationale,cluster,tags FROM memories'):
            blob = (m['text'] or '') + ' ' + (m['rationale'] or '') + ' ' + (m['cluster'] or '') + ' ' + (m['tags'] or '')
            db.execute('INSERT INTO memory_fts VALUES(?,?)', (m['id'], ' '.join(sorted(brain.terms(blob)))))
    return db.execute('SELECT count(*) FROM events').fetchone()[0]


def enqueue(db, kind, payload=None, delay=0):
    if db.execute("SELECT 1 FROM jobs WHERE kind=? AND status IN ('queued','running') LIMIT 1", (kind,)).fetchone(): return False
    now = time.time()
    with db:
        db.execute("INSERT INTO jobs(kind,payload,status,attempts,run_after,created) VALUES(?,?,'queued',0,?,?)", (kind, json.dumps(payload or {}), now + delay, now))
    return True


def run_job(db, job):
    payload = json.loads(job['payload'] or '{}')
    kind = job['kind']
    if kind == 'consolidate': return consolidate_all(db, use_llm=(payload.get('mode', 'llm') != 'rule'))
    if kind == 'decay': return decay(db)
    if kind == 'rebuild': return rebuild(db)
    raise ValueError('unknown job ' + str(kind))
