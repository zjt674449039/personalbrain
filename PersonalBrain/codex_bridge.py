"""Loopback OpenAI Responses-API bridge for Codex CLI when the local Ollama is too old.

Codex 0.180 only speaks `wire_api = "responses"`; Ollama 0.7.0 only offers
`/v1/chat/completions`.  This bridge listens on 127.0.0.1:4000, converts the
Responses request to a chat completion against local Ollama and streams the
result back as Responses SSE events.  Text output only; tool calls are not
bridged (sufficient for local-memory smoke tests).
"""
import json, os, time, urllib.request, uuid
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

OLLAMA = os.getenv('PB_OLLAMA_URL', 'http://127.0.0.1:11435')
MODEL = os.getenv('PB_BRIDGE_MODEL', 'qwen2.5:3b')
app = FastAPI()


def _text_of(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return ''.join(p.get('text', '') if isinstance(p, dict) else str(p) for p in content)
    return '' if content is None else str(content)


def to_messages(body):
    msgs = []
    ins = body.get('instructions')
    if ins:
        msgs.append({'role': 'system', 'content': str(ins)[:500]})
    inp = body.get('input')
    if isinstance(inp, str):
        msgs.append({'role': 'user', 'content': inp[:2000]})
    elif isinstance(inp, list):
        users = []
        for it in inp:
            if not isinstance(it, dict):
                continue
            t = it.get('type')
            if t == 'function_call_output':
                msgs.append({'role': 'tool', 'content': _text_of(it.get('output'))[:1500]})
            elif t == 'function_call':
                continue
            elif it.get('role') == 'user':
                users.append(_text_of(it.get('content'))[:2000])
            elif it.get('role') == 'developer':
                text = _text_of(it.get('content'))
                if 'PersonalBrain' in text:  # keep only the injected memory block
                    msgs.append({'role': 'system', 'content': text[:2200]})
        if users:
            msgs.append({'role': 'user', 'content': users[-1]})
    return msgs


def chat(messages):
    payload = {'model': MODEL, 'messages': messages, 'temperature': 0, 'max_tokens': 160}
    req = urllib.request.Request(OLLAMA + '/v1/chat/completions', data=json.dumps(payload).encode(),
                                 headers={'Content-Type': 'application/json', 'Authorization': 'Bearer ollama'})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=120) as r:
        d = json.load(r)
    text = (d.get('choices') or [{}])[0].get('message', {}).get('content') or ''
    usage = d.get('usage') or {}
    return text, int(usage.get('prompt_tokens', 0)), int(usage.get('completion_tokens', 0))


def response_obj(rid, text, status, usage):
    item = {'id': 'msg_' + rid[5:], 'type': 'message', 'status': 'completed' if status == 'completed' else 'in_progress',
            'role': 'assistant', 'content': [{'type': 'output_text', 'text': text, 'annotations': []}] if status == 'completed' else []}
    return {'id': rid, 'object': 'response', 'created_at': int(time.time()), 'status': status, 'model': MODEL,
            'output': [item] if status == 'completed' else [],
            'usage': {'input_tokens': usage[0], 'output_tokens': usage[1], 'total_tokens': usage[0] + usage[1]}}


def sse(event, data):
    return 'event: ' + event + '\ndata: ' + json.dumps(data, ensure_ascii=False) + '\n\n'


@app.get('/health/liveliness')
def health():
    return {'status': 'ok'}


@app.post('/v1/responses')
async def responses(request: Request):
    body = await request.json()
    try:
        inp = body.get('input')
        summary = {'instructions': len(str(body.get('instructions') or '')), 'tools': len(body.get('tools') or []),
                   'input': [(it.get('type'), it.get('role'), len(_text_of(it.get('content')) if 'content' in it else str(it.get('output', '')))) for it in inp if isinstance(it, dict)] if isinstance(inp, list) else len(str(inp or ''))}
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'runtime', 'bridge_req.json'), 'w') as f:
            json.dump(summary, f)
    except Exception:
        pass
    rid = 'resp_' + uuid.uuid4().hex[:24]
    try:
        text, pin, pout = chat(to_messages(body))
    except Exception as exc:  # keep Codex error readable
        return JSONResponse({'error': {'message': 'bridge: ' + type(exc).__name__ + ': ' + str(exc)[:200], 'type': 'server_error'}}, status_code=502)
    usage = (pin, pout)
    if not body.get('stream'):
        return JSONResponse(response_obj(rid, text, 'completed', usage))
    item_id = 'msg_' + rid[5:]

    def gen():
        created = response_obj(rid, '', 'in_progress', usage)
        yield sse('response.created', {'type': 'response.created', 'response': created})
        yield sse('response.in_progress', {'type': 'response.in_progress', 'response': created})
        yield sse('response.output_item.added', {'type': 'response.output_item.added', 'output_index': 0,
                                                 'item': {'id': item_id, 'type': 'message', 'status': 'in_progress', 'role': 'assistant', 'content': []}})
        yield sse('response.content_part.added', {'type': 'response.content_part.added', 'item_id': item_id, 'output_index': 0,
                                                  'content_index': 0, 'part': {'type': 'output_text', 'text': '', 'annotations': []}})
        for i in range(0, len(text), 24):
            yield sse('response.output_text.delta', {'type': 'response.output_text.delta', 'item_id': item_id, 'output_index': 0,
                                                     'content_index': 0, 'delta': text[i:i + 24]})
        part = {'type': 'output_text', 'text': text, 'annotations': []}
        yield sse('response.output_text.done', {'type': 'response.output_text.done', 'item_id': item_id, 'output_index': 0,
                                                'content_index': 0, 'text': text})
        yield sse('response.content_part.done', {'type': 'response.content_part.done', 'item_id': item_id, 'output_index': 0,
                                                 'content_index': 0, 'part': part})
        final = response_obj(rid, text, 'completed', usage)
        yield sse('response.output_item.done', {'type': 'response.output_item.done', 'output_index': 0, 'item': final['output'][0]})
        yield sse('response.completed', {'type': 'response.completed', 'response': final})

    return StreamingResponse(gen(), media_type='text/event-stream')
