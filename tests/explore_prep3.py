import asyncio, json, os
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
async def call(s, tool, **a):
    r = await s.call_tool(tool, a)
    t = "".join(c.text for c in r.content if getattr(c, "type", "") == "text")
    try: return r.isError, json.loads(t)
    except Exception: return r.isError, t
async def main():
    p = StdioServerParameters(command=os.path.join(ROOT, ".venv", "Scripts", "python.exe"), args=[os.path.join(ROOT, "server.py")])
    async with stdio_client(p) as (rd, wr):
        async with ClientSession(rd, wr) as s:
            await s.initialize()
            _, la = await call(s, "list_actions", filter="", limit=1000)
            acts = la["actions"]; print("total", la["total_matches"], len(acts))
            for key in ["prep", "Prep", "Stab", "Adjust", "Rez", "Output", "Input", "Tab", "tab", "Lens", "ImgP", "Img", "Distort", "Apply"]:
                print(f"[{key}]", [a for a in acts if key in a][:60])
asyncio.run(main())
