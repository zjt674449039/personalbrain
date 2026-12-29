"""Create or migrate private configuration and macOS job definitions (idempotent)."""
import json,os,plistlib,secrets,sys
from brain import HOME,BASE,DATA
HOME.mkdir(parents=True,exist_ok=True,mode=0o700)
conf=HOME/'ov.conf'
if not conf.exists():
    settings={'server':{'host':'127.0.0.1','port':1933,'root_api_key':secrets.token_urlsafe(36)},'storage':{'workspace':str(HOME/'viking')},'embedding':{'dense':{'provider':'openai','api_base':'http://127.0.0.1:11434/v1','api_key':'ollama','model':'bge-m3','dimension':1024}},'vlm':{'provider':'openai','api_base':'http://127.0.0.1:11434/v1','api_key':'ollama','model':'qwen2.5:3b','temperature':0,'max_retries':1}}
    with conf.open('x') as f: json.dump(settings,f,indent=2)
else:
    # Idempotent migration: keep existing root_api_key / client.user_key, point embedding+VLM at the single native Ollama (11434).
    cfg=json.loads(conf.read_text())
    cfg.setdefault('embedding',{}).setdefault('dense',{})['api_base']='http://127.0.0.1:11434/v1'
    cfg.setdefault('vlm',{})['api_base']='http://127.0.0.1:11434/v1'
    tmp=conf.with_suffix('.tmp')
    with tmp.open('w') as f: json.dump(cfg,f,indent=2)
    os.chmod(tmp,0o600); os.replace(tmp,conf)
runner=BASE/'.arm64/bin/python'
ollama_candidates=[BASE/'bin/ollama', '/Applications/Ollama.app/Contents/Resources/ollama', '/opt/homebrew/bin/ollama', '/usr/local/bin/ollama']
ollama=next((str(p) for p in ollama_candidates if os.path.exists(p)), 'ollama')
opts={'OPENVIKING_CONFIG_FILE':str(conf),'NO_PROXY':'127.0.0.1,localhost','OLLAMA_NO_CLOUD':'1','LITELLM_LOCAL_MODEL_COST_MAP':'True','DO_NOT_TRACK':'1','PATH':str(BASE/'bin')+':/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin'}
ollama_env=dict(opts,OLLAMA_HOST='127.0.0.1:11434',OLLAMA_MAX_LOADED_MODELS='2',OLLAMA_NUM_PARALLEL='2',OLLAMA_CONTEXT_LENGTH='8192',OLLAMA_KEEP_ALIVE='30m')
# Single native ARM64 Ollama instance serves both bge-m3 embeddings and qwen2.5:3b chat/VLM.
jobs={
 'ollama':([ollama,'serve'],ollama_env,None,HOME),
 'ov':([str(BASE/'.arm64/bin/openviking-server'),'--config',str(conf)],opts,None,HOME),
 'sync':([str(runner),'-E','-s',str(BASE/'brain.py'),'sync'],opts,60,HOME),
 'dashboard':([str(runner),'-m','uvicorn','dashboard:app','--host','127.0.0.1','--port','8765'],opts,None,BASE),
 'worker':([str(runner),'-E','-s',str(BASE/'worker.py')],dict(opts,PB_CONSOLIDATE_URL='http://127.0.0.1:11434/v1',PB_CONSOLIDATE_MODEL='qwen2.5:3b'),None,BASE),
}
for name,(cmd,env,interval,wd) in jobs.items():
    label='local.personalbrain.'+name
    job=dict(Label=label,ProgramArguments=cmd,EnvironmentVariables=env,WorkingDirectory=str(wd),RunAtLoad=True,Umask=0o077,ThrottleInterval=30,StandardErrorPath=str(HOME/(name+'.err')),StandardOutPath=str(HOME/(name+'.out')))
    if interval:job['StartInterval']=interval
    else:job['KeepAlive']={'SuccessfulExit':False}
    path=BASE/'runtime'/(label+'.plist')
    with path.open('wb') as f:plistlib.dump(job,f)
print('Prepared loopback config and local launch definitions; no services registered by this command.')
