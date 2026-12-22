"""Glide browser mode: drive Glide's own Chrome through the Chrome DevTools Protocol (CDP).

Instead of guessing from a screenshot, Glide reads the real page: numbered buttons/links/fields, exact text,
typing straight into the page. Chrome refuses remote control on your normal profile, so Glide uses its own
profile in ~/glide/chrome-profile (log in to your sites there once).
"""
import ctypes
import itertools
import json
import os
import pathlib
import subprocess
import threading
import time
import urllib.parse

import httpx
from websockets.sync.client import connect

PORT = 9333
PROFILE = pathlib.Path(__file__).resolve().parent / "chrome-profile"
CHROME_PATHS = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
]

# Index every visible thing a person could click or type into. Kept on window.__glide so later calls can
# find element N again. Positions are CSS pixels inside the page.
INDEX_JS = r"""
(() => {
  const SEL = 'a[href],button,input:not([type=hidden]),textarea,select,summary,[contenteditable=""],' +
    '[contenteditable=true],[role=button],[role=link],[role=tab],[role=menuitem],[role=option],[role=checkbox],' +
    '[role=row],[role=listitem],[aria-selected],[role=radio],[role=switch],[role=textbox],[role=combobox],[role=searchbox],[role=treeitem],[onclick],[tabindex="0"]';
  const vw = innerWidth, vh = innerHeight, out = [], seen = new Set();
  const label = el => {
    let t = el.getAttribute('aria-label') || el.getAttribute('title') || '';
    if (!t && el.labels && el.labels[0]) t = el.labels[0].innerText;
    if (!t) t = (el.innerText || '').trim();
    if (!t) t = el.getAttribute('placeholder') || el.getAttribute('data-placeholder') || el.getAttribute('alt') || '';
    if (!t && el.querySelector) { const i = el.querySelector('img[alt],svg[aria-label]'); if (i) t = i.getAttribute('alt') || i.getAttribute('aria-label'); }
    if (!t && el.value && el.type !== 'password') t = String(el.value);
    return String(t || '').replace(/\s+/g, ' ').trim().slice(0, 80);
  };
  const kind = el => {
    const r = el.getAttribute('role'), tag = el.tagName.toLowerCase();
    if (el.isContentEditable || tag === 'textarea' || r === 'textbox' || r === 'searchbox') return 'TextBox';
    if (tag === 'input') return ['checkbox','radio'].includes(el.type) ? el.type : (['button','submit','reset'].includes(el.type) ? 'Button' : 'TextBox');
    if (tag === 'select' || r === 'combobox') return 'Select';
    if (tag === 'a' || r === 'link') return 'Link';
    return r ? r[0].toUpperCase() + r.slice(1) : 'Button';
  };
  const cand = [...document.querySelectorAll(SEL)], have = new Set(cand);
  let seenN = 0;                                                 // anything else with a hand cursor (chat rows, cards)
  for (const el of document.body ? document.body.querySelectorAll('div,span,li,img') : []) {
    if (++seenN > 8000) break;
    if (have.has(el)) continue;
    const b = el.getBoundingClientRect();
    if (b.width < 12 || b.height < 12 || b.bottom < 0 || b.top > vh || b.right < 0 || b.left > vw) continue;
    if (getComputedStyle(el).cursor === 'pointer' && el.parentElement && getComputedStyle(el.parentElement).cursor !== 'pointer') cand.push(el);
  }
  for (const el of cand) {
    if (out.length >= 170) break;
    const b = el.getBoundingClientRect();
    if (b.width < 3 || b.height < 3 || b.bottom < 0 || b.right < 0 || b.top > vh || b.left > vw) continue;
    const s = getComputedStyle(el);
    if (s.visibility === 'hidden' || s.display === 'none' || (+s.opacity === 0 && !['checkbox','radio'].includes(el.type))) continue;
    const cx = Math.min(Math.max(b.left + b.width / 2, 1), vw - 1), cy = Math.min(Math.max(b.top + b.height / 2, 1), vh - 1);
    const top = document.elementFromPoint(cx, cy);
    if (top && top !== el && !el.contains(top) && !top.contains(el)) continue;   // covered by something else
    let p = el.parentElement, dup = false;                                          // skip a button inside a counted button
    while (p) { if (seen.has(p) && label(p) === label(el)) { dup = true; break; } p = p.parentElement; }
    if (dup) continue;
    const name = label(el), k = kind(el);
    if (!name && k !== 'TextBox' && k !== 'Select') continue;
    seen.add(el);
    out.push({el, name, kind: k, x: cx, y: cy, focused: document.activeElement === el});
  }
  window.__glide = out.map(o => o.el);
  const fr = devicePixelRatio, side = Math.max(0, (outerWidth - innerWidth) / 2);
  return JSON.stringify({
    title: document.title, url: location.href, scrollY: scrollY, pageH: document.documentElement.scrollHeight, vh,
    origin: {x: screenX + side, y: screenY + outerHeight - innerHeight - side, dpr: fr},
    items: out.map(o => ({name: o.name, kind: o.kind, x: o.x, y: o.y, focused: o.focused}))
  });
})()
"""

# Where element N is right now (it may have moved since the list was made), scrolled into view first.
WHERE_JS = r"""
(n => {
  const el = (window.__glide || [])[n];
  if (!el || !el.isConnected) return JSON.stringify({gone: true});
  el.scrollIntoView({block: 'nearest', inline: 'nearest'});
  const b = el.getBoundingClientRect();
  return JSON.stringify({x: b.left + b.width / 2, y: b.top + b.height / 2});
})
"""

TEXT_JS = r"""
(n => {
  const el = n === null ? (document.querySelector('main') || document.body) : (window.__glide || [])[n];
  if (!el) return '';
  return (el.innerText || el.value || '').trim();
})
"""


def _chrome():
    for p in CHROME_PATHS:
        if os.path.exists(p):
            return p
    raise FileNotFoundError("Chrome or Edge not found")


class Browser:
    """One CDP connection to the active tab of Glide's Chrome."""

    def __init__(self):
        self.ws, self.tab_id, self.ids = None, None, itertools.count(1)
        self.lock = threading.RLock()
        self.items, self.origin = [], None

    # ---------------------------------------------------------------- connection
    def running(self):
        try:
            return httpx.get(f"http://127.0.0.1:{PORT}/json/version", timeout=0.4).status_code == 200
        except Exception:
            return False

    def launch(self, url=None):
        if not self.running():
            PROFILE.mkdir(exist_ok=True)
            subprocess.Popen([_chrome(), f"--remote-debugging-port={PORT}", f"--user-data-dir={PROFILE}",
                              "--no-first-run", "--no-default-browser-check", "--start-maximized",
                              "--remote-allow-origins=*", url or "about:blank"],
                             creationflags=0x00000008)  # DETACHED_PROCESS: Chrome outlives Glide
            for _ in range(60):
                if self.running():
                    break
                time.sleep(0.15)
            else:
                raise RuntimeError("Glide's Chrome did not start")
            time.sleep(0.6)
            _PIDS["at"] = 0.0          # new Chrome processes: look them up again
            return True
        return False

    def tabs(self):
        try:
            got = httpx.get(f"http://127.0.0.1:{PORT}/json/list", timeout=1).json()
        except Exception:
            return []
        return [t for t in got if t.get("type") == "page" and not t.get("url", "").startswith("devtools://")]

    def _attach(self, tab):
        if self.ws and self.tab_id == tab["id"]:
            return
        self.close()
        self.ws = connect(tab["webSocketDebuggerUrl"], max_size=50_000_000, open_timeout=3)
        self.tab_id = tab["id"]

    def active_tab(self):
        """The tab the user sees. /json/list puts the most recently focused tab first."""
        tabs = self.tabs()
        if not tabs:
            return None
        visible = [t for t in tabs if self._visible(t)]
        return (visible or tabs)[0]

    def _visible(self, tab):
        try:
            self._attach(tab)
            return self.eval("document.visibilityState") == "visible"
        except Exception:
            return False

    def close(self):
        try:
            if self.ws:
                self.ws.close()
        except Exception:
            pass
        self.ws, self.tab_id = None, None

    def send(self, method, params=None, timeout=15):
        with self.lock:
            i = next(self.ids)
            self.ws.send(json.dumps({"id": i, "method": method, "params": params or {}}))
            end = time.time() + timeout
            while time.time() < end:
                msg = json.loads(self.ws.recv(timeout=max(0.05, end - time.time())))
                if msg.get("id") == i:
                    if "error" in msg:
                        raise RuntimeError(msg["error"].get("message", str(msg["error"])))
                    return msg.get("result", {})
            raise TimeoutError(method)

    def eval(self, expr, timeout=15):
        r = self.send("Runtime.evaluate", {"expression": expr, "returnByValue": True, "awaitPromise": True}, timeout)
        if "exceptionDetails" in r:
            d = r["exceptionDetails"]
            raise RuntimeError((d.get("exception") or {}).get("description") or d.get("text", "script error"))
        return r.get("result", {}).get("value")

    # ---------------------------------------------------------------- reading
    def snapshot(self):
        """Attach to the visible tab and number its clickable elements. Returns None if not available."""
        with self.lock:
            tab = self.active_tab()
            if not tab:
                return None
            self._attach(tab)
            snap = json.loads(self.eval(INDEX_JS))
            self.items, self.origin = snap["items"], snap["origin"]
            snap["tabs"] = [{"title": t.get("title", "")[:60], "url": t.get("url", "")[:80]} for t in self.tabs()]
            return snap

    def screen_point(self, x, y):
        """CSS position inside the page -> physical screen pixels (for the ring and the screenshot grid)."""
        o = self.origin or {"x": 0, "y": 0, "dpr": 1}
        return round((o["x"] + x) * o["dpr"]), round((o["y"] + y) * o["dpr"])

    def text(self, n=None):
        with self.lock:
            return self.eval(f"({TEXT_JS})({'null' if n is None else int(n)})") or ""

    def picture(self, n=None):
        """The picture in element N, or the biggest one on screen, as image bytes."""
        import base64
        with self.lock:
            got = json.loads(self.eval("""(n => {
              const see = i => { const b = i.getBoundingClientRect(); return b.width > 90 && b.height > 70 && b.bottom > 0 &&
                b.right > 0 && b.top < innerHeight && b.left < innerWidth && i.complete && i.naturalWidth > 60; };
              const el = n === null ? null : (window.__glide || [])[n];
              let im = el ? (el.matches('img') ? el : el.querySelector('img')) : null;
              if (!im) { const area = i => { const b = i.getBoundingClientRect(); return b.width * b.height; };
                im = [...document.images].filter(see).sort((a, b) => area(b) - area(a))[0]; }
              if (!im) return '{}';
              const b = im.getBoundingClientRect();
              return JSON.stringify({src: im.currentSrc || im.src, x: b.left + scrollX, y: b.top + scrollY, w: b.width, h: b.height});
            })(%s)""" % ("null" if n is None else int(n))))
            if not got:
                raise LookupError("no picture on this page - open one first")
            src = got["src"]
            try:
                if src.startswith("data:"):
                    return base64.b64decode(src.split(",", 1)[1])
                r = httpx.get(src, timeout=6, follow_redirects=True, headers={"User-Agent": "Mozilla/5.0", "Referer": self.eval("location.href")})
                if r.status_code == 200 and r.headers.get("content-type", "").startswith("image/") and "svg" not in r.headers["content-type"]:
                    return r.content
            except Exception:
                pass
            shot = self.send("Page.captureScreenshot", {"format": "jpeg", "quality": 92, "clip": {        # site refused: photograph it
                "x": got["x"], "y": got["y"], "width": got["w"], "height": got["h"], "scale": 2}})
            return base64.b64decode(shot["data"])

    LIGHT_JS = ("(() => JSON.stringify([location.href, document.readyState, document.querySelectorAll('a,button,input,img').length, "
                "document.documentElement ? document.documentElement.scrollHeight : 0]))()")

    def light(self):
        """Cheap picture of the page state: (address, ready, number of things, height)."""
        with self.lock:
            return json.loads(self.eval(self.LIGHT_JS, timeout=5))

    @staticmethod
    def same_page(a, b):
        """True if nothing important changed between two light() results."""
        return a[0] == b[0] and abs(a[2] - b[2]) <= max(6, a[2] * 0.15) and abs(a[3] - b[3]) <= max(300, a[3] * 0.25)

    def settle(self, max_s=5.0, quiet=0.35):
        """Reflex: return as soon as the page is usable and calm, not after a fixed time."""
        t0, prev, since = time.time(), None, None
        while time.time() - t0 < max_s:
            try:
                cur = self.light()
            except Exception:
                cur = None                       # between two pages
            if cur and cur[1] != "loading" and cur[2] > 3 and prev and self.same_page(prev, cur):
                since = since or time.time()
                if time.time() - since >= quiet:
                    return True
            else:
                since = None
            prev = cur
            time.sleep(0.07)
        return False

    def playing(self):
        """Is a video running on this page?"""
        try:
            return bool(self.eval("[...document.querySelectorAll('video')].some(v => !v.paused && !v.ended && v.clientWidth > 300)", timeout=4))
        except Exception:
            return False

    def page_signature(self):
        with self.lock:
            return self.eval("(() => { const t = document.body ? document.body.innerText : ''; "
                             "return t.length + ':' + t.slice(-300); })()", timeout=5)

    # ---------------------------------------------------------------- acting
    def _where(self, n):
        got = json.loads(self.eval(f"({WHERE_JS})({int(n)})"))
        if got.get("gone"):
            raise LookupError("that element is gone (the page changed) - look again")
        return got["x"], got["y"]

    def click(self, n, clicks=1, button="left"):
        with self.lock:
            x, y = self._where(n)
            self.send("Page.bringToFront")
            self.send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})
            for c in range(1, clicks + 1):
                for t in ("mousePressed", "mouseReleased"):
                    self.send("Input.dispatchMouseEvent", {"type": t, "x": x, "y": y, "button": button, "clickCount": c})
            return self.screen_point(x, y)

    def hover(self, n):
        with self.lock:
            x, y = self._where(n)
            self.send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})
            return self.screen_point(x, y)

    def focused_editable(self):
        with self.lock:
            return bool(self.eval("(() => { const e = document.activeElement; return !!e && (e.isContentEditable || "
                                  "['INPUT','TEXTAREA'].includes(e.tagName)); })()", timeout=5))

    def insert_text(self, text):
        with self.lock:
            self.send("Input.insertText", {"text": text}, timeout=30)

    def press_enter(self):
        with self.lock:
            for t in ("keyDown", "keyUp"):
                self.send("Input.dispatchKeyEvent", {"type": t, "key": "Enter", "code": "Enter",
                                                     "windowsVirtualKeyCode": 13, "text": "\r" if t == "keyDown" else ""})

    def scroll(self, n, direction, amount):
        with self.lock:
            x, y = self._where(n) if n is not None else (400, 400)
            d = 120 * max(1, min(30, int(amount)))
            dx, dy = {"up": (0, -d), "down": (0, d), "left": (-d, 0), "right": (d, 0)}[direction]
            self.send("Input.dispatchMouseEvent", {"type": "mouseWheel", "x": x, "y": y, "deltaX": dx, "deltaY": dy})

    def open(self, url, new_tab=False):
        """Open a URL in Glide's Chrome (starting it if needed) and bring it to the front."""
        url = url if "://" in url else "https://" + url
        if self.launch(url):
            front_window(self)
            return
        with self.lock:
            tab = self.active_tab()
            if new_tab or not tab or tab.get("url", "about:blank") not in ("about:blank", "chrome://newtab/"):
                tab = httpx.put(f"http://127.0.0.1:{PORT}/json/new?{urllib.parse.quote(url, safe='')}", timeout=5).json()
                self._attach(tab)
            else:
                self._attach(tab)
                self.send("Page.navigate", {"url": url})
            self.send("Page.bringToFront")
            front_window(self)

    def switch_tab(self, query):
        q = query.casefold()
        for t in self.tabs():
            if q in t.get("title", "").casefold() or q in t.get("url", "").casefold():
                httpx.get(f"http://127.0.0.1:{PORT}/json/activate/{t['id']}", timeout=3)
                self._attach(t)
                front_window(self)
                return t.get("title", "")
        raise LookupError(f"no open tab matches {query!r}")


def front_window(br):
    """Bring the Chrome window itself to the foreground (Page.bringToFront only picks the tab)."""
    user32 = ctypes.windll.user32
    _PIDS["at"] = 0.0
    _pid_in_glide_chrome(-1)                         # refresh the list of Glide Chrome processes
    found = []

    def cb(hwnd, _):
        if user32.IsWindowVisible(hwnd) and user32.GetWindowTextLengthW(hwnd) > 0:
            pid = ctypes.c_ulong()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            cls = ctypes.create_unicode_buffer(64)
            user32.GetClassNameW(hwnd, cls, 64)
            if pid.value in _PIDS["set"] and cls.value == "Chrome_WidgetWin_1":
                found.append(hwnd)                   # EnumWindows goes front to back: first = most recent
        return True

    user32.EnumWindows(ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)(cb), 0)
    if found:
        raise_window(found[0])


def raise_window(h):
    """Bring any window to the front (Windows sometimes needs a few tries)."""
    user32 = ctypes.windll.user32
    h = ctypes.c_void_p(h)
    if user32.GetForegroundWindow() == ctypes.c_int(h.value).value:
        return
    if user32.IsIconic(h):
        user32.ShowWindow(h, 9)
    for _ in range(4):
        user32.keybd_event(0x12, 0, 0, 0)            # a tap of Alt lets us take the foreground
        user32.BringWindowToTop(h)
        user32.SetForegroundWindow(h)
        user32.keybd_event(0x12, 0, 2, 0)
        time.sleep(0.15)
        if user32.GetForegroundWindow() == ctypes.c_int(h.value).value:
            return


def is_glide_chrome_foreground(br):
    """True when the window in front is Glide's own Chrome (not the user's normal Chrome)."""
    if not br.running():
        return False
    user32 = ctypes.windll.user32
    hwnd = user32.GetForegroundWindow()
    pid = ctypes.c_ulong()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    try:
        info = httpx.get(f"http://127.0.0.1:{PORT}/json/version", timeout=0.4).json()
    except Exception:
        return False
    # The CDP browser process owns every Glide Chrome window; compare command lines via the window's exe.
    h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid.value)
    if not h:
        return False
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = ctypes.c_ulong(1024)
        ctypes.windll.kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size))
        exe = buf.value.lower()
    finally:
        ctypes.windll.kernel32.CloseHandle(h)
    if not (exe.endswith("chrome.exe") or exe.endswith("msedge.exe")):
        return False
    return _pid_in_glide_chrome(pid.value) and bool(info)


_PIDS = {"at": 0.0, "set": set()}


def _pid_in_glide_chrome(pid):
    """Chrome processes started with Glide's profile folder (cached for 5 s)."""
    if time.time() - _PIDS["at"] > 5:
        try:
            out = subprocess.run(["powershell", "-NoProfile", "-Command",
                                  "Get-CimInstance Win32_Process -Filter \"Name='chrome.exe' or Name='msedge.exe'\" | "
                                  "Where-Object { $_.CommandLine -like '*glide*chrome-profile*' } | ForEach-Object { $_.ProcessId }"],
                                 capture_output=True, text=True, timeout=8, creationflags=0x08000000).stdout
            _PIDS["set"] = {int(x) for x in out.split() if x.isdigit()}
            _PIDS["at"] = time.time()
        except Exception:
            pass
    return pid in _PIDS["set"]
