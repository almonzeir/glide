"""MCP server: Claude Code, Cursor and other agents can offer Glide a task (setup: see README).
It only passes messages to the running Glide app."""
import json
import sys
import time

import link

TASK = {"type": "object", "properties": {"task": {"type": "string", "description": "What to do, in plain words, with every detail"}}, "required": ["task"]}
NONE = {"type": "object", "properties": {}}
TOOLS = [
    {"name": "run_task", "inputSchema": TASK, "description": "Give Glide a task on the user's Windows PC (websites, apps, files). The user sees it, must "
     "allow it on screen, and can stop it with Esc Esc. Waits up to 100 seconds; if it is still working, call get_result."},
    {"name": "get_result", "inputSchema": NONE, "description": "Is Glide still working, and what was the last result? Includes the list of things "
     "Glide checked itself (proof)."},
    {"name": "stop", "inputSchema": NONE, "description": "Stop Glide's current task."},
]


def use(name, args):
    if name == "run_task":
        out = link.call("run", timeout=200, task=str(args.get("task") or ""))
        end = time.time() + 100
        while out.get("started") and time.time() < end:
            time.sleep(1)
            now = link.call("status")
            if now.get("error") or not now.get("working"):
                return now
        return {"working": True, "note": "still working, call get_result later"} if out.get("started") else out
    if name == "get_result":
        return link.call("status")
    if name == "stop":
        return link.call("stop")
    return {"error": "unknown tool"}


def answer(m):
    """One JSON-RPC message in, one out (None for notifications)."""
    if "id" not in m:
        return None
    method, p = m.get("method"), m.get("params") or {}
    if method == "initialize":
        res = {"protocolVersion": p.get("protocolVersion") or "2025-06-18", "capabilities": {"tools": {}}, "serverInfo": {"name": "glide", "version": "1.1"}}
    elif method == "tools/list":
        res = {"tools": TOOLS}
    elif method == "tools/call":
        out = use(p.get("name"), p.get("arguments") or {})
        res = {"content": [{"type": "text", "text": json.dumps(out, ensure_ascii=False)}], "isError": "error" in out}
    elif method == "ping":
        res = {}
    else:
        return {"jsonrpc": "2.0", "id": m["id"], "error": {"code": -32601, "message": "unknown method"}}
    return {"jsonrpc": "2.0", "id": m["id"], "result": res}


def main():
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    for line in sys.stdin:
        try:
            m = json.loads(line)
        except ValueError:
            continue
        out = answer(m) if isinstance(m, dict) else None
        if out:
            print(json.dumps(out, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
