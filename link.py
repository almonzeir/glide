"""Lets another agent on this PC (Claude Code, Cursor...) give Glide a task. Off until you turn it on in Settings.

Only programs of your own Windows user can read the password in logs/link.json, and Glide still asks you on
screen before it starts a task that came this way.
"""
import hmac
import json
import pathlib
import secrets
import socket
import threading

FILE = pathlib.Path(__file__).resolve().parent / "logs" / "link.json"


class Server:
    """handle(command dict) -> answer dict"""

    def __init__(self, handle):
        self.handle, self.token = handle, secrets.token_urlsafe(32)
        self.sock = socket.create_server(("127.0.0.1", 0))
        FILE.parent.mkdir(exist_ok=True)
        FILE.write_text(json.dumps({"port": self.sock.getsockname()[1], "token": self.token}))
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(c,), daemon=True).start()

    def _one(self, c):
        with c:
            try:
                c.settimeout(10)
                line = c.makefile("rb").readline(100_000)
                d = json.loads(line)
                if not isinstance(d, dict) or not hmac.compare_digest(str(d.get("token") or "").encode(), self.token.encode()):
                    out = {"error": "wrong password"}
                else:
                    c.settimeout(None)
                    out = self.handle(d)
            except Exception as e:
                out = {"error": str(e)[:200]}
            try:
                c.sendall(json.dumps(out, ensure_ascii=False).encode() + b"\n")
            except OSError:
                pass

    def close(self):
        self.sock.close()
        FILE.unlink(missing_ok=True)


def call(command, timeout=60, **more):
    try:
        at = json.loads(FILE.read_text())
        with socket.create_connection(("127.0.0.1", at["port"]), timeout=5) as c:
            c.settimeout(timeout)
            c.sendall(json.dumps({"token": at["token"], "command": command, **more}, ensure_ascii=False).encode() + b"\n")
            return json.loads(c.makefile("rb").readline())
    except (OSError, ValueError, KeyError):
        return {"error": "Glide is not reachable. Start Glide and turn on 'Let Claude Code and other agents use Glide' in its Settings."}
