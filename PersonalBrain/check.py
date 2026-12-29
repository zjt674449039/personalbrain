import json, os, shlex, subprocess, tempfile, time
from pathlib import Path
from brain import BASE,PROJECT,SCOPE

# Exercise the installed hook commands, not an in-process imitation of the adapters.
with tempfile.TemporaryDirectory(dir=BASE/'runtime') as d:
    env=dict(os.environ,HOME=d,PB_OFF='0')
    store=Path(d)/'Library/Application Support/PersonalBrain/v01'/SCOPE
    def hook(a,e,s,**extra):
        cfg=PROJECT/('.claude/settings.local.json' if a=='claude' else '.codex/hooks.json')
        cmd=json.loads(cfg.read_text())['hooks'][e][0]['hooks'][0]['command']
        obj={'cwd':str(PROJECT),'hook_event_name':e,'session_id':s,**extra}
        p=subprocess.run(shlex.split(cmd),env=env,input=json.dumps(obj),text=True,capture_output=True,check=True,timeout=4)
        out=json.loads(p.stdout or '{}'); assert 'systemMessage' not in out,out
        return out.get('hookSpecificOutput',{}).get('additionalContext','')
    def cli(*cmd):return subprocess.check_output([str(BASE/'.arm64/bin/python'),str(BASE/'brain.py'),*cmd],env=env,text=True)
    msg='项目代号：岛屿。决定采用 PostgreSQL。'+''.join('附录%d。'%i for i in range(150))+'调试批号 ZN-8231'
    start=time.monotonic()
    for _ in range(2):hook('claude','UserPromptSubmit','c1',prompt=msg,turn_id='c1t1')
    hook('claude','Stop','c1',last_assistant_message='已记录。')
    assert json.loads(cli('status'))['events']==2
    ctx=hook('codex','SessionStart','x1');assert 'PostgreSQL' in ctx and 'ZN-8231' not in ctx,ctx
    hit=hook('codex','UserPromptSubmit','x1',prompt='岛屿项目选了哪个数据库？',turn_id='x1t1');assert 'PostgreSQL' in hit
    eid=next(r['id'] for r in json.loads(hit.split('\n',1)[1]) if r['source']=='claude')
    assert json.loads(cli('trace',eid))['text']==msg
    assert 'ZN-8231' in hook('codex','UserPromptSubmit','x1',prompt='调试批号原话',turn_id='x1t2')
    hook('codex','Stop','x1',last_assistant_message='下一个里程碑：蓝鹭验收。')
    assert '蓝鹭' in hook('claude','UserPromptSubmit','c2',prompt='蓝鹭',turn_id='c2t1')
    cli('forget',eid);assert 'PostgreSQL' not in cli('search','PostgreSQL');cli('restore',eid)
    assert 'PostgreSQL' in cli('search','PostgreSQL')
    hook('codex','UserPromptSubmit','sec',prompt='[private] secret-note');hook('codex','Stop','sec',last_assistant_message='secret-reply')
    hook('codex','UserPromptSubmit','sec',prompt='api_key=demo_only_123')
    hook('claude','UserPromptSubmit','other',prompt='outside-project',cwd='/tmp')
    cli('pause');assert not hook('claude','SessionStart','c3');cli('resume')
    raw=''.join(f.read_text() for f in store.glob('*.jsonl'))
    assert not any(x in raw for x in ['secret-note','secret-reply','demo_only_123','outside-project'])
    print('PASS: bidirectional hooks, start, prompt, Stop, dedup by turn, excerpt, trace, full text, archive/restore, private turn, redaction, scope, pause; elapsed ms',round((time.monotonic()-start)*1000))
