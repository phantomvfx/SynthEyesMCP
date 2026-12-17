"""Exploratory: auto-picked 12 cones + Alembic exporter options."""
import asyncio, json, os
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
SNI = os.path.join(HERE, "data", "out", "twopass", "exr_twopass_v002.sni")
OUT = os.path.join(HERE, "data", "out", "abc12"); os.makedirs(OUT, exist_ok=True)
async def call(s, tool, **a):
    r = await asyncio.wait_for(s.call_tool(tool, a), 600)
    t = "".join(c.text for c in r.content if getattr(c, "type", "") == "text")
    try: v = json.loads(t)
    except Exception: v = t
    print(">>", tool, {k: x for k, x in a.items() if k != "code"}, "\n   ->", r.isError, json.dumps(v)[:3000], flush=True)
    return r.isError, v
async def main():
    p = StdioServerParameters(command=os.path.join(ROOT, ".venv", "Scripts", "python.exe"), args=[os.path.join(ROOT, "server.py")])
    async with stdio_client(p) as (rd, wr):
        async with ClientSession(rd, wr) as s:
            await s.initialize()
            e, v = await call(s, "open_scene", path=SNI)
            if e or not v.get("opened"): return
            await call(s, "add_layout_cones")
            e, v = await call(s, "export", export_type="Alembic 1.5+", export_file=os.path.join(OUT, "x.abc"), options={"?list": 1})
            # dropdown choices for every Boxer in the alembic dialog
            hl = "hlev.ConfigureExport('Alembic 1.5+', r'%s')" % os.path.join(OUT, "y.abc")
            await call(s, "run_python", code="""
def walk(m, path):
    for i in range(int(m.Count())):
        n = m.NameByPos(i)
        if m.HasSubMenu(i): r = walk(m.SubMenuByPos(i), path + [n])
        else: r = m.IDByPos(i) if n == 'Alembic 1.5+' else None
        if r: return r
mid = walk(hlev.TopMenu('File').SubMenuByName('Export'), [])
%s
hlev.PerformActionByIDAndContinue(mid)
mid""" % hl)
            import asyncio as aio; await aio.sleep(2)
            await call(s, "popup_click", control="&Save")
            await aio.sleep(1.5)
            e, v = await call(s, "run_python", code="""
w = hlev.Popup(); out = {'title': w.Name()}; prev = None
for c in w.BreadthFirst()[1:]:
    if c.Class() == 'Textr': prev = c.Name()
    elif c.Class() in ('Boxer','Chekr','Spinner','REdit'):
        d = {'cls': c.Class(), 'val': c.Name()}
        if c.Class() == 'Boxer':
            n = int(float(c.OptionCount())); d['opts'] = [c.OptionText(i) for i in range(n)]
        out[str(prev if c.Class() != 'Chekr' else c.Name()) + '#%d' % c.ID()] = d
out""")
            await call(s, "popup_click", control="Cancel")
            await call(s, "close_syntheyes", discard_changes=True)
asyncio.run(main())
