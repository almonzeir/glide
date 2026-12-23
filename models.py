"""Any AI model: a cloud provider with your own key, or a free model on this PC (Ollama, LM Studio).

Keys are encrypted by Windows for your user account (DPAPI), so a copied file is useless on another PC.
"""
import base64
import ctypes
import ctypes.wintypes as wt
import json
import os
import pathlib
import threading
import urllib.parse

import httpx

import proof

HOME = pathlib.Path.home()
VAULT = HOME / ".glide" / "keys.dat"
# id: (name, address, environment variable, where to get a key, example model)
PROVIDERS = {
    "openrouter": ("OpenRouter", "https://openrouter.ai/api/v1", "OPENROUTER_API_KEY", "openrouter.ai/keys", "anthropic/claude-haiku-5.5"),
    "anthropic": ("Anthropic", "https://api.anthropic.com/v1", "ANTHROPIC_API_KEY", "console.anthropic.com", "claude-haiku-5-5"),
    "openai": ("OpenAI", "https://api.openai.com/v1", "OPENAI_API_KEY", "platform.openai.com/api-keys", ""),
    "google": ("Google Gemini", "https://generativelanguage.googleapis.com/v1beta/openai", "GEMINI_API_KEY", "aistudio.google.com/apikey", "gemini-3.5-flash-lite"),
    "deepseek": ("DeepSeek", "https://api.deepseek.com", "DEEPSEEK_API_KEY", "platform.deepseek.com/api_keys", ""),
    "ollama": ("Ollama (this PC, free)", "http://localhost:11434/v1", None, None, "qwen3.5:9b"),
    "lmstudio": ("LM Studio (this PC, free)", "http://localhost:1234/v1", None, None, ""),
    "custom": ("Other server", "", "GLIDE_API_KEY", None, ""),
}
OLD_FILES = {"google": ".gemini-key.txt", "openrouter": ".openrouter-key.txt"}


# --------------------------------------------------------------------------- keys

class _Blob(ctypes.Structure):
    _fields_ = [("size", wt.DWORD), ("data", ctypes.POINTER(ctypes.c_char))]


def _dpapi(data, lock):
    fn = ctypes.windll.crypt32.CryptProtectData if lock else ctypes.windll.crypt32.CryptUnprotectData
    src, out = _Blob(len(data), ctypes.cast(ctypes.create_string_buffer(data, len(data)), ctypes.POINTER(ctypes.c_char))), _Blob()
    if not fn(ctypes.byref(src), None, None, None, None, 1, ctypes.byref(out)):
        raise OSError("Windows could not " + ("protect" if lock else "open") + " the saved key")
    try:
        return ctypes.string_at(out.data, out.size)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.cast(out.data, ctypes.c_void_p))


def _vault():
    try:
        return json.loads(_dpapi(base64.b64decode(VAULT.read_bytes()), False))
    except (OSError, ValueError):
        return {}


def save_key(provider, key):
    keys = _vault()
    keys.pop(provider, None)
    if key:
        keys[provider] = key.strip()
    VAULT.parent.mkdir(exist_ok=True)
    VAULT.write_bytes(base64.b64encode(_dpapi(json.dumps(keys).encode(), True)))


def get_key(provider):
    """Environment variable first, then the saved key, then the older text file."""
    env = PROVIDERS.get(provider, (None,) * 5)[2]
    if env and os.environ.get(env):
        return os.environ[env].strip()
    got = _vault().get(provider)
    if not got and provider in OLD_FILES:
        f = HOME / OLD_FILES[provider]
        got = f.read_text(encoding="utf-8-sig").strip() if f.exists() else None
    return got or None


# --------------------------------------------------------------------------- the model

def is_local(url):
    return (urllib.parse.urlsplit(url).hostname or "") in ("localhost", "127.0.0.1", "::1")


def address(cfg):
    pid = cfg.get("provider") or "openrouter"
    url = ((cfg.get("base_url") or "") if pid == "custom" else PROVIDERS[pid][1]).rstrip("/")
    if not url:
        raise ValueError("The server address is missing")
    if not is_local(url) and not url.startswith("https://"):
        raise ValueError("Use an https:// address, so your key and screen are not sent in the open")
    return url


class AnyBrain:
    """Speaks the common chat format. Works with tool calls, and with models that only write JSON text."""
    last_cost = 0.0

    def __init__(self, cfg, specs, system, parse, plain=None):
        self.url, self.model = address(cfg), (cfg.get("model") or "").strip()
        if not self.model:
            raise ValueError("Choose a model first")
        self.pid = cfg.get("provider") or "openrouter"
        self.specs, self.system, self.parse, self.plain = specs, system, parse, plain
        self.name, self.last_model, self.on_action, self.hard = self.model.split("/")[-1], self.model, None, False
        key = get_key(self.pid)
        if not key and PROVIDERS[self.pid][2] and self.pid != "custom":
            raise PermissionError(f"{PROVIDERS[self.pid][0]} needs a key")
        head = {"Content-Type": "application/json", **({"Authorization": f"Bearer {key}"} if key else {})}
        self.http = httpx.Client(timeout=180 if is_local(self.url) else 60, headers=head)      # a model on this PC may need a minute to load
        self.simple = False             # the server refused the extra options once: leave them out
        self.lock = threading.Lock()

    def close(self):
        self.http.close()

    def _post(self, messages, tools=None):
        for _ in range(2):
            body = {"model": self.model, "messages": messages}
            if tools:
                body["tools"] = tools
            if not self.simple:
                body["temperature"] = 0.2
                if tools:
                    body["tool_choice"] = "required"
            r = self.http.post(self.url + "/chat/completions", json=body)
            if r.status_code in (400, 422) and not self.simple:
                self.simple = True
                continue
            break
        if r.status_code in (401, 403):
            raise PermissionError(f"{PROVIDERS[self.pid][0]} did not accept the key")
        if r.status_code == 402:
            raise RuntimeError(f"{PROVIDERS[self.pid][0]}: no credit left")
        if r.status_code == 404:
            raise RuntimeError(f"{PROVIDERS[self.pid][0]} does not have the model {self.model}")
        if r.status_code >= 400:
            raise RuntimeError(f"{self.name}: error {r.status_code} {r.text[:140]}")
        d = r.json()
        self.last_cost = (d.get("usage") or {}).get("cost") or 0.0
        return d["choices"][0]["message"]

    def ask(self, text):
        """One question, one JSON object."""
        return proof.first_object(self._post([{"role": "system", "content": self.plain or "Answer with ONE JSON object only."},
                                              {"role": "user", "content": text}]).get("content") or "")

    def step(self, prompt, jpeg, on_status=None):
        tools = [{"type": "function", "function": {"name": n, "description": d, "parameters": {
            "type": "object", "properties": p, **({"required": r} if r else {})}}} for n, d, p, r in self.specs]
        msg = self._post([{"role": "system", "content": self.system()}, {"role": "user", "content": [
            {"type": "text", "text": prompt + "\n\nCall the tools that do the next actions."},
            {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()}}]}], tools)
        names, calls = {t[0] for t in self.specs}, []
        for c in msg.get("tool_calls") or []:
            f = c.get("function") or {}
            try:
                a = f.get("arguments") or {}
                a = json.loads(a) if isinstance(a, str) else a
            except ValueError:
                break                   # unreadable: do what came before it, then look again
            if f.get("name") not in names or not isinstance(a, dict):
                break
            calls.append((f["name"], a))
        said = msg.get("content") or ""
        if not calls and "{" in said:
            calls = [c for c in self.parse(said if "[" in said else f"[{said}]") if c[0] in names]
            said = "" if calls else said
        if not calls:
            raise RuntimeError(f"{self.name} gave no usable action" + (f": {said[:80]}" if said else ""))
        return said.strip(), calls


def installed(cfg):
    """Names of the models a server offers (used by the settings window)."""
    key = get_key(cfg.get("provider"))
    r = httpx.get(address(cfg) + "/models", timeout=6, headers={"Authorization": f"Bearer {key}"} if key else {})
    r.raise_for_status()
    return sorted(m["id"].removeprefix("models/") for m in r.json().get("data") or [] if m.get("id"))
