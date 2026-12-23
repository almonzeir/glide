"""Checks models, modes, settings and the agent link without touching the screen: python test_parts.py"""
import http.server, json, os, pathlib, sys, tempfile, threading, types
sys.path[:0] = [str(pathlib.Path(__file__).parent / "lib"), str(pathlib.Path(__file__).parent)]
import glide as g, glide_mcp, link, models

tmp = pathlib.Path(tempfile.mkdtemp())
models.VAULT, models.HOME, link.FILE = tmp / "keys.dat", tmp, tmp / "link.json"
for v in ("GEMINI_API_KEY", "OPENROUTER_API_KEY", "OPENAI_API_KEY"):
    os.environ.pop(v, None)

# keys: encrypted on disk, readable by us, removable
models.save_key("openai", "test-key-123")
assert models.get_key("openai") == "test-key-123" and b"test-key-123" not in models.VAULT.read_bytes()
models.save_key("openai", "")
assert models.get_key("openai") is None
for bad in ("http://example.com/v1", "http://localhost.evil.com/v1", ""):
    try:
        models.address({"provider": "custom", "base_url": bad}); raise SystemExit("unsafe address accepted: " + bad)
    except ValueError:
        pass

# any model: a pretend server that refuses extra options once, then answers with a tool call, then with plain text
seen, answers = [], []
class Fake(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        seen.append(body)
        code, msg = (400, None) if "tool_choice" in body else (200, answers.pop(0))
        out = json.dumps({"choices": [{"message": msg}]} if msg else {"error": "no"}).encode()
        self.send_response(code); self.send_header("Content-Length", str(len(out))); self.end_headers(); self.wfile.write(out)
    def log_message(self, *_): pass
srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fake)
threading.Thread(target=srv.serve_forever, daemon=True).start()
g.CFG.update(brain="custom", provider="custom", base_url=f"http://127.0.0.1:{srv.server_port}/v1", model="pretend", mode="act", ask_every=False)
b = g.make_ai()
answers[:] = [{"tool_calls": [{"function": {"name": "key", "arguments": '{"combo":"f5"}'}}]},
              {"content": '```json\n[{"name":"open_app","args":{"name":"Notepad"}}]\n```'}, {"content": 'Sure: {"notes": 1}'}]
assert b.step("x", b"jpg")[1] == [("key", {"combo": "f5"})] and len(seen) == 2
assert b.step("x", b"jpg")[1] == [("open_app", {"name": "Notepad"})]
assert g.make_ai(plain=g.CLERK).__class__ is models.AnyBrain and len(b.specs) > len(g.make_ai(hand=True).specs)
b2 = g.make_ai(plain=g.CLERK); b2.simple = True
assert b2.ask("q") == {"notes": 1}
models.save_key("google", "pretend")
smart, fast, gem = g.make_brains()
assert gem and [type(x) for x in smart + fast] == [models.AnyBrain] * 2, "your own model must never fall back to a cloud"

# modes: nothing changes on the PC without a yes
done = []
class UI:
    def __init__(self, say): self.say, self.asked = say, []
    def ask(self, mode, text, typed=False): self.asked.append(text); return self.say
    def call(self, f, *a): pass
    status = ring = question = clear = None
def agent(mode, every, say):
    a = object.__new__(g.Agent)
    a.ui, a.voice, a.mode, a.careful, a.step_ok, a.elements, a.notes, a.web = UI(say), None, mode, mode == "guide" or every, False, [], {}, None
    a.stop_flag, a.approved_until, a._do = threading.Event(), 0, lambda n, x: done.append((n, a.step_ok)) or {"ok": True}
    return a
a = agent("act", True, None)
assert a.execute("key", {"combo": "enter"}).get("approved") is False and not done
assert a.execute("read_text", {})["ok"] and done.pop() == ("read_text", False) and len(a.ui.asked) == 1
a = agent("act", True, True)
assert a.execute("key", {"combo": "enter"})["ok"] and done.pop() == ("key", True) and a.step_ok is False
for n, _d, _p, _r in g.TOOL_SPECS:                       # every tool is either on the harmless list or asks
    a = agent("act", True, None); a.execute(n, {"x": 1, "y": 1})
    assert bool(done) == (n in g.HARMLESS), n
    done.clear()
a = agent("guide", False, True)
a.stop_flag.set()
assert "error" in a.execute("key", {"combo": "enter"}) and "error" in a.execute("tidy_downloads", {}) and not done
assert not g.is_yes("") and not g.is_yes("no") and g.is_yes("yes")

# other agents: only with the password, and through the MCP server
got = []
s = link.Server(lambda d: got.append(d["command"]) or {"working": False, "result": "ok"})
assert link.call("status")["result"] == "ok"
real = link.FILE.read_text(); link.FILE.write_text(json.dumps({**json.loads(real), "token": "wrong"}))
assert "error" in link.call("run", task="x") and got == ["status"]
link.FILE.write_text(real)
assert glide_mcp.answer({"method": "notifications/initialized"}) is None
assert glide_mcp.answer({"id": 1, "method": "initialize", "params": {}})["result"]["serverInfo"]["name"] == "glide"
assert len(glide_mcp.answer({"id": 2, "method": "tools/list"})["result"]["tools"]) == 3
assert '"ok"' in glide_mcp.answer({"id": 3, "method": "tools/call", "params": {"name": "get_result"}})["result"]["content"][0]["text"]
s.close()
assert "error" in link.call("status")
import pystray
pystray.Icon.run_detached = lambda self, *_: None                    # build the menu without showing it
icon = g.tray(types.SimpleNamespace(call=None, root=None), types.SimpleNamespace(busy=False), lambda *_: 0, lambda: 0, lambda: 0, lambda: 0)
assert sum(1 for i in icon.menu.items if i.radio) == 3

# live call: Glide's own voice from the speakers is not you; clearly louder speech is
import call, numpy as np
def tone(v): return (np.sin(np.arange(640) / 6) * v * 1.414).astype(np.int16).tobytes()
e = call.EchoGuard()
assert e.feed(tone(900), False, 0) == ([tone(900)], False)
assert not any(e.feed(tone(500 + i % 5 * 20), True, 5000)[1] for i in range(300)), "heard itself"
heard = [e.feed(tone(3000), True, 5000) for _ in range(5)]
assert heard[-1][1] and len(heard[-1][0]) == 12 and heard[0] == ([bytes(1280)], False)
names = {f.name for f in call.TOOLS[0].function_declarations}
assert "answer_worker" in names and not any("approve" in n or "confirm" in n for n in names)
srv.shutdown()
print("parts checks OK")
