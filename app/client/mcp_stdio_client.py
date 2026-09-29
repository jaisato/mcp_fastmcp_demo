from __future__ import annotations
import asyncio, os, sys
from typing import Any
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORKSPACE = os.path.dirname(ROOT)  # raíz del proyecto (padre de app/): debe estar en PYTHONPATH

def server_script(name: str) -> str:
    return os.path.join(ROOT, 'mcp_servers', f'{name}_server.py')

async def call_tool(server_name: str, tool_name: str, args: dict[str, Any]) -> Any:
    env = os.environ.copy()
    existing = env.get('PYTHONPATH')
    env['PYTHONPATH'] = WORKSPACE if not existing else WORKSPACE + os.pathsep + existing
    params = StdioServerParameters(command=sys.executable, args=[server_script(server_name)], env=env)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.call_tool(tool_name, args)
            contents=[]
            for c in result.content:
                if hasattr(c, 'text'):
                    contents.append(c.text)
                else:
                    contents.append(str(c))
            return {'is_error': result.isError, 'content': contents}

def call_tool_sync(server_name: str, tool_name: str, args: dict[str, Any]) -> Any:
    return asyncio.run(call_tool(server_name, tool_name, args))
