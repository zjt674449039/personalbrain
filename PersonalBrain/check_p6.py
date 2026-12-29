"""Isolated synthetic test for P6: MCP stdio server + generic CLI/hook adapter (WorkBuddy/DeepSeek tags)."""
import asyncio, json, os, subprocess, sys, tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent
PY = str(BASE / '.arm64/bin/python')


async def main():
    from mcp import ClientSession
    from mcp.client.stdio import stdio_client, StdioServerParameters
    with tempfile.TemporaryDirectory(dir=BASE / 'runtime') as d:
        env = dict(os.environ, HOME=d, PB_AGENT='workbuddy', PB_SESSION='mcp-test', PYTHONPATH=str(BASE))
        params = StdioServerParameters(command=PY, args=[str(BASE / 'mcp_server.py')], env=env, cwd=str(BASE))
        async with stdio_client(params) as (r, w):
            async with ClientSession(r, w) as session:
                await session.initialize()
                tools = await session.list_tools()
                names = [t.name for t in tools.tools]
                assert {'memory_search', 'memory_remember', 'memory_list', 'memory_pin', 'memory_archive', 'memory_status'} <= set(names), names
                res = await session.call_tool('memory_remember', {'text': 'MCP 联调合成测试：项目代号白鹭，决定采用 MCP 协议接入。'})
                assert '"id"' in res.content[0].text, res.content[0].text
                res2 = await session.call_tool('memory_search', {'query': '白鹭项目采用什么协议'})
                assert '白鹭' in res2.content[0].text, res2.content[0].text[:200]
                st = json.loads((await session.call_tool('memory_status', {})).content[0].text)
                assert st['events'] == 1 and st['project'].endswith(BASE.parent.name), st
        env2 = dict(env, PB_AGENT='deepseek')
        p = subprocess.run([PY, str(BASE / 'brain.py'), 'remember', 'DeepSeek Harness 合成测试：决定使用 MCP 作为接入方式。'], env=env2, capture_output=True, text=True, check=True)
        eid = p.stdout.strip()
        assert len(eid) == 24, eid
        p = subprocess.run([PY, str(BASE / 'brain.py'), 'context', 'DeepSeek Harness 接入方式'], env=env2, capture_output=True, text=True, check=True)
        assert 'MCP' in p.stdout, p.stdout
        hook_in = json.dumps({'cwd': str(BASE.parent), 'hook_event_name': 'UserPromptSubmit', 'session_id': 'ds1', 'prompt': 'DeepSeek Harness 接入方式是什么？', 'turn_id': 't1'})
        p = subprocess.run([PY, str(BASE / 'brain.py'), 'hook', 'deepseek'], input=hook_in, env=env2, capture_output=True, text=True, check=True)
        out = json.loads(p.stdout or '{}')
        ctx = out.get('hookSpecificOutput', {}).get('additionalContext', '')
        assert 'MCP' in ctx, ctx[:300]
        print('PASS: MCP stdio server (6 tools) + generic CLI remember/context + generic hook(deepseek) + workbuddy agent tag')


asyncio.run(main())
