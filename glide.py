"""
Glide - an open-source voice and text agent that operates your Windows PC.

One request becomes a contract, up to four browser windows work at the same time, and code checks the result before
Glide may say "done".

Hotkeys (work from any app):
  Ctrl+Alt+G      type a task (Enter to run, Esc to close)
  "Hey Jarvis"    say a task (Ctrl+Alt+H turns listening on/off)
  Ctrl+Alt+M      start / end a live call: talk, interrupt, change the task while it works
  Ctrl+Alt+X      stop at once (or press Esc twice)

Settings: config.json next to this file. Memory: memory.md next to this file.
Try the planner without touching the screen:  python glide.py --plan-steps "open notepad and type hello"
"""
import asyncio
import ctypes
import ctypes.wintypes as wt
import io
import json
import os
import pathlib
import queue
import re
import sys
import threading
import time
import wave

try:  # physical-pixel coordinates everywhere (before any window/screen call)
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    ctypes.windll.user32.SetProcessDPIAware()

_LIB = pathlib.Path(__file__).resolve().parent / "lib"      # packages the installer put next to Glide
if _LIB.is_dir():
    sys.path.insert(0, str(_LIB))
import comtypes
import comtypes.client
import httpx
import keyboard
import mss
import numpy as np
import sounddevice as sd
import tkinter as tk
from PIL import Image
from google import genai
from google.genai import types

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import hands
import models
import proof
import skills
import tidy
import browser  # Glide's own Chrome, driven through the page itself (CDP)
BR = browser.Browser()

HERE = pathlib.Path(__file__).resolve().parent
HOME = pathlib.Path.home()
LOG_DIR = HERE / "logs"
LOG_DIR.mkdir(exist_ok=True)
MEMORY_FILE = HERE / "memory.md"

DEFAULTS = {
    "brain": "max",                      # max (Haiku on your own Claude Code login, free Gemini as backup) | free (Gemini free key only) | custom (provider + model below) | auto (OpenRouter, paid) | jev | gemini
    "provider": "openrouter", "model": "", "base_url": "",     # brain "custom": see models.py. It is never swapped for another AI
    "mode": "act",                       # act | preview (show first, then ask) | guide (you do the steps)
    "ask_every": False,                  # ask before every step that changes anything
    "mcp": False,                        # other agents on this PC may offer tasks (you allow each one)
    "free_models": ["gemini-3.5-flash-lite", "gemini-4-hydrogen", "gemini-3.1-flash-lite"],
    "claude_model": "haiku",
    "hedge_seconds": 3.0,                # no answer after this long: also ask the next free model, first answer wins
    # computer-use worker, tried in order (Haiku: plan+click+type in one ~1.5 s turn, Hydrogen ~4 s)
    "worker_models": ["anthropic/claude-haiku-5.5", "google/gemini-4-hydrogen", "openai/gpt-6.1-terra"],
    "worker_mode": "smart",              # smart = worker model every step | hybrid = cheap models on routine steps
    "jev_model": "typesafe/jev-router",  # last-resort router
    "fast_models": ["openai/gpt-6-luna", "anthropic/claude-haiku-5.5"],  # hybrid mode routine steps
    "review_seconds": 3,                 # pause before send/post/delete clicks (Esc twice cancels)
    "gemini_model": "gemini-3.5-flash-lite",
    "gemini_fallbacks": ["gemini-3.1-flash-lite", "gemini-3.8-flash", "gemini-3.5-flash"],
    "speak": True,                       # say the result out loud
    "demo_mode": False,                  # True = overlay visible to screen recorders (for filming demos)
    "live": False,                       # True = old v3: Gemini Live drives the whole task (weak on long tasks)
    "live_call": True,                   # Ctrl+Alt+M and "Hey Jarvis" start a live call (off = record one command)
    "hands_free": True,                  # always listening for the wake word (Ctrl+Alt+H toggles)
    "wake_word": "hey_jarvis",
    "wake_threshold": 0.5,
    "follow_up_seconds": 8,              # after a task you can keep talking without the wake word
    "live_models": ["gemini-4-live", "gemini-3.8-live", "gemini-3.1-flash-live-preview"],
    "max_steps": 60,
    "shot_width": 1366,
}
CFG_FILE = HERE / "config.json"
if not CFG_FILE.exists():
    CFG_FILE.write_text(json.dumps(DEFAULTS, indent=2))
CFG = {**DEFAULTS, **json.loads(CFG_FILE.read_text(encoding="utf-8"))}


def save_config(new):
    """Change settings now and for next time."""
    CFG.update(new)
    on_disk = {**json.loads(CFG_FILE.read_text(encoding="utf-8")), **new}
    part = CFG_FILE.with_suffix(".part")
    part.write_text(json.dumps(on_disk, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(part, CFG_FILE)

HOTKEY_BAR, HOTKEY_MIC, HOTKEY_STOP, HOTKEY_HANDS = "ctrl+alt+g", "ctrl+alt+m", "ctrl+alt+x", "ctrl+alt+h"
SPEAKING = {"until": 0.0}   # when Glide's own voice stops (so hands-free doesn't hear itself)
YELLOW, INK, CREAM, RED = "#F5B70E", "#111111", "#FAFAF5", "#E5383B"
user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32


def read_key(*names):
    for n in names:
        p = HOME / n
        if p.exists() and p.read_text().strip():
            return p.read_text().strip()
    return None


# =========================================================================== screen

def screen_size():
    return user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)


def _grab():
    with (mss.MSS() if hasattr(mss, "MSS") else mss.mss()) as s:
        raw = s.grab(s.monitors[1])
    return Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")


def screenshot_jpeg():
    img = _grab()
    sw = CFG["shot_width"]
    if img.width > sw:
        img = img.resize((sw, round(img.height * sw / img.width)), Image.BILINEAR)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=70)
    return buf.getvalue()


def wait_until_still(min_s=0.12, max_s=1.2):
    """Wait until the area around the last action stops changing (page loads, menus opening).
    Grabs only a small box around the mouse, so each check costs ~10 ms even on a 4K screen."""
    t0, prev = time.time(), None
    time.sleep(min_s)
    w, h = screen_size()
    cx, cy = LAST_MOUSE["pos"] or (w // 2, h // 2)
    bw, bh = min(w, 1600), min(h, 900)
    box = {"left": max(0, min(w - bw, cx - bw // 2)), "top": max(0, min(h - bh, cy - bh // 2)), "width": bw, "height": bh}
    with (mss.MSS() if hasattr(mss, "MSS") else mss.mss()) as sct:
        while time.time() - t0 < max_s:
            raw = sct.grab(box)
            cur = np.frombuffer(raw.bgra, dtype=np.uint8)[::97].astype(np.int16)
            if prev is not None and np.abs(cur - prev).mean() < 1.0:
                return
            prev = cur
            time.sleep(0.06)


def to_px(x, y):
    w, h = screen_size()
    return (round(max(0, min(1000, float(x))) / 1000 * (w - 1)),
            round(max(0, min(1000, float(y))) / 1000 * (h - 1)))


def to_grid(px, py):
    w, h = screen_size()
    return round(px / (w - 1) * 1000), round(py / (h - 1) * 1000)


def cursor_grid():
    pt = wt.POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    return to_grid(pt.x, pt.y)


# =========================================================================== UI Automation (exact buttons)

UIA_TYPES = {50000: "Button", 50004: "Edit", 50011: "MenuItem", 50007: "ListItem", 50019: "Tab",
             50005: "Link", 50002: "CheckBox", 50003: "ComboBox", 50023: "TreeItem", 50013: "Radio",
             50031: "SplitButton", 50030: "Document", 50020: "Text", 50029: "Row", 50006: "Image", 50024: "Custom"}
NAMELESS_OK = {"Edit", "Document", "ComboBox"}
_tls = threading.local()


def _uia():
    if getattr(_tls, "ia", None) is None:
        comtypes.CoInitialize()
        comtypes.client.GetModule("UIAutomationCore.dll")
        from comtypes.gen.UIAutomationClient import CUIAutomation, IUIAutomation
        ia = comtypes.client.CreateObject(CUIAutomation, interface=IUIAutomation)
        cr = ia.CreateCacheRequest()
        for p in (30003, 30005, 30001, 30022):  # type, name, rect, offscreen
            cr.AddProperty(p)
        cond = None
        for t in UIA_TYPES:
            c = ia.CreatePropertyCondition(30003, t)
            cond = c if cond is None else ia.CreateOrCondition(cond, c)
        _tls.ia, _tls.cr, _tls.cond = ia, cr, cond
    return _tls.ia, _tls.cr, _tls.cond


def list_elements(limit=160):
    """Clickable things in the foreground window + taskbar: [(name, type, px, py)]."""
    out = []
    try:
        ia, cr, cond = _uia()
        hwnds = [user32.GetForegroundWindow(), user32.FindWindowW("Shell_TrayWnd", None)]
        seen = set()
        sw, sh = screen_size()
        for h in hwnds:
            if not h or h in seen:
                continue
            seen.add(h)
            try:
                arr = ia.ElementFromHandle(h).FindAllBuildCache(4, cond, cr)
            except Exception:
                continue
            for i in range(arr.Length):
                try:
                    e = arr.GetElement(i)
                    if e.CachedIsOffscreen:
                        continue
                    r = e.CachedBoundingRectangle
                    w, hh = r.right - r.left, r.bottom - r.top
                    if w <= 2 or hh <= 2 or w * hh > sw * sh * 0.6:
                        continue
                    kind = UIA_TYPES.get(e.CachedControlType, "?")
                    name = (e.CachedName or "").strip().replace("\n", " ")
                    if not name and kind not in NAMELESS_OK:
                        continue
                    if kind in ("Text", "Image", "Custom") and not name:
                        continue
                    cx, cy = (r.left + r.right) // 2, (r.top + r.bottom) // 2
                    if not (0 <= cx < sw and 0 <= cy < sh):
                        continue
                    out.append((name[:50], kind, cx, cy))
                except Exception:
                    continue
    except Exception:
        return []
    # interactive kinds first, plain text last
    out.sort(key=lambda e: e[1] in ("Text", "Image", "Custom"))
    return out[:limit]


TEXT_TYPES = (50020, 50030, 50004, 50007, 50029, 50005, 50000, 50011)  # text, document, edit, listitem, dataitem, link, button, menuitem


def _text_of(e):
    """Best text of one UIA element: TextPattern (pages, chat replies) > ValuePattern (fields) > Name."""
    from comtypes.gen.UIAutomationClient import IUIAutomationTextPattern, IUIAutomationValuePattern
    try:
        p = e.GetCurrentPattern(10014)  # TextPattern
        if p:
            t = p.QueryInterface(IUIAutomationTextPattern).DocumentRange.GetText(200000)
            if t and t.strip():
                return t
    except Exception:
        pass
    try:
        p = e.GetCurrentPattern(10002)  # ValuePattern
        if p:
            t = p.QueryInterface(IUIAutomationValuePattern).CurrentValue
            if t and t.strip():
                return t
    except Exception:
        pass
    try:
        return e.CurrentName or ""
    except Exception:
        return ""


def window_text(max_chars=200000):
    """All readable text of the foreground window, in reading order (exact, no OCR)."""
    try:
        ia, _, _ = _uia()
        root = ia.ElementFromHandle(user32.GetForegroundWindow())
        cr = ia.CreateCacheRequest()
        for p in (30003, 30005):
            cr.AddProperty(p)
        cond = None
        for t in TEXT_TYPES:
            c = ia.CreatePropertyCondition(30003, t)
            cond = c if cond is None else ia.CreateOrCondition(cond, c)
        arr = root.FindAllBuildCache(4, cond, cr)
        docs, parts = [], []
        for i in range(min(arr.Length, 4000)):
            e = arr.GetElement(i)
            kind = e.CachedControlType
            if kind == 50030:                      # web page / document: whole text in one go
                t = _text_of(e)
                if len(t) > 40:
                    docs.append(t)
                continue
            name = (e.CachedName or "").strip()
            if kind == 50004:
                name = _text_of(e).strip() or name
            if name and (not parts or parts[-1] != name):
                parts.append(name)
        text = max(docs, key=len) if docs else ""
        if len(text) < 200:                        # native app or empty page: use the element texts
            text = (text + "\n" + "\n".join(parts)).strip()
        return text[:max_chars]
    except Exception as ex:
        return f"(could not read window text: {ex})"


def use_my_browser(match):
    """Find a tab in the user's OWN browser windows (already logged in), show it, bring the window to the front.
    Returns the tab name, or None if there is no such tab."""
    q = match.casefold().strip()
    browser._pid_in_glide_chrome(-1)
    wins = []

    def cb(h, _):
        pid, cls = wt.DWORD(), ctypes.create_unicode_buffer(64)
        user32.GetWindowThreadProcessId(wt.HWND(h), ctypes.byref(pid))
        user32.GetClassNameW(wt.HWND(h), cls, 64)
        if (user32.IsWindowVisible(wt.HWND(h)) and cls.value in ("Chrome_WidgetWin_1", "MozillaWindowClass")
                and user32.GetWindowTextLengthW(wt.HWND(h)) and pid.value not in browser._PIDS["set"]):
            wins.append(h)
        return True
    user32.EnumWindows(ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)(cb), 0)
    from comtypes.gen.UIAutomationClient import IUIAutomationSelectionItemPattern
    ia, cr, _ = _uia()
    for h in wins:
        try:
            tabs = ia.ElementFromHandle(h).FindAllBuildCache(4, ia.CreatePropertyCondition(30003, 50019), cr)
            for i in range(tabs.Length):
                e = tabs.GetElement(i)
                name = e.CachedName or ""
                if q not in name.casefold():
                    continue
                browser.raise_window(h)
                e.GetCurrentPattern(10010).QueryInterface(IUIAutomationSelectionItemPattern).Select()
                time.sleep(0.4)
                return name
        except Exception:
            continue
    return None


def text_at(px, py):
    try:
        ia, _, _ = _uia()
        e = ia.ElementFromPoint(wt.POINT(int(px), int(py)))
        return _text_of(e).strip()
    except Exception as ex:
        return f"(could not read: {ex})"


def clip_view(text, limit=6000, article=False):
    """Long text for the model: keep the start and (mostly) the end, where new replies appear."""
    text = text.strip()
    if len(text) <= limit:
        return text
    head = limit * 5 // 6 if article else limit // 4      # articles: the facts are at the top
    return text[:head] + f"\n...[{len(text) - limit} chars skipped]...\n" + text[-(limit - head):]


def screen_sig():
    """Tiny fingerprint of the whole screen (~15 ms) for change detection."""
    with (mss.MSS() if hasattr(mss, "MSS") else mss.mss()) as s:
        raw = s.grab(s.monitors[1])
    return np.frombuffer(raw.bgra, dtype=np.uint8)[::211].astype(np.int16)


def foreground_title():
    h = user32.GetForegroundWindow()
    buf = ctypes.create_unicode_buffer(300)
    user32.GetWindowTextW(h, buf, 300)
    return buf.value


# =========================================================================== input

MOUSE = {"left": (0x0002, 0x0004), "right": (0x0008, 0x0010), "middle": (0x0020, 0x0040)}


LAST_MOUSE = {"pos": None}
OURS = []          # cursor positions Glide itself set recently


def mouse_move(px, py):
    LAST_MOUSE["pos"] = (int(px), int(py))
    OURS.append(LAST_MOUSE["pos"])
    del OURS[:-8]
    user32.SetCursorPos(int(px), int(py))


REAL = {"travel": 0, "last": None, "hook": False, "burst": 0, "t": 0.0}   # physical (not injected) mouse movement only


def hotkeys(table):
    """Real Windows shortcuts (RegisterHotKey). Unlike a keyboard hook, Windows never drops them.
    table: {"ctrl+alt+g": function}. Returns the ones another app already owns."""
    taken, ready = [], threading.Event()

    def loop():
        ids = {}
        for i, (combo, fn) in enumerate(table.items(), 1):
            if user32.RegisterHotKey(None, i, 0x4003, ord(combo.split("+")[-1].upper())):   # ctrl + alt, no repeat
                ids[i] = fn
            else:
                taken.append(combo)
        ready.set()
        msg = wt.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == 0x0312 and msg.wParam in ids:
                threading.Thread(target=ids[msg.wParam], daemon=True).start()
    threading.Thread(target=loop, daemon=True).start()
    ready.wait(3)
    return taken


def restart_mouse_hook():
    """Windows can silently drop a mouse hook, so every task starts with a fresh one."""
    if REAL.get("tid"):
        user32.PostThreadMessageW(REAL["tid"], 0x0012, 0, 0)     # WM_QUIT: the old thread removes its hook
    REAL.update(hook=False, last=None, burst=0)
    start_mouse_hook()


def start_mouse_hook():
    """Low-level hook that counts only REAL mouse movement (Windows flags our own moves as injected)."""
    if REAL["hook"]:
        return

    class MSLL(ctypes.Structure):
        _fields_ = [("pt", wt.POINT), ("mouseData", wt.DWORD), ("flags", wt.DWORD), ("time", wt.DWORD),
                    ("extra", ctypes.c_void_p)]
    PROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wt.WPARAM, wt.LPARAM)
    user32.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int, wt.WPARAM, wt.LPARAM]
    user32.CallNextHookEx.restype = ctypes.c_ssize_t
    user32.SetWindowsHookExW.argtypes = [ctypes.c_int, PROC, ctypes.c_void_p, wt.DWORD]
    user32.SetWindowsHookExW.restype = ctypes.c_void_p
    kernel32.GetModuleHandleW.restype = ctypes.c_void_p
    kernel32.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]

    def proc(n, w, l):
        try:
            if n == 0 and w == 0x0200:   # WM_MOUSEMOVE
                info = ctypes.cast(l, ctypes.POINTER(MSLL)).contents
                if not (info.flags & 0x1):      # LLMHF_INJECTED not set = a human moved it
                    p = (info.pt.x, info.pt.y)
                    if p in OURS:       # SetCursorPos from Glide itself is not flagged; skip it
                        REAL["last"] = p
                    elif REAL["last"]:
                        d = abs(p[0] - REAL["last"][0]) + abs(p[1] - REAL["last"][1])
                        now = time.time()
                        REAL["burst"] = d if now - REAL["t"] > 1.0 else REAL["burst"] + d
                        REAL["t"] = now
                        REAL["travel"] += d
                    REAL["last"] = p
        except Exception:
            pass
        return user32.CallNextHookEx(None, n, w, l)

    def loop():
        cb = PROC(proc)
        REAL["tid"] = kernel32.GetCurrentThreadId()
        user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
        hook = user32.SetWindowsHookExW(14, cb, kernel32.GetModuleHandleW(None), 0)
        if hook:
            REAL["hook"] = True
            msg = wt.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                pass
            user32.UnhookWindowsHookEx(hook)
    threading.Thread(target=loop, daemon=True).start()
    time.sleep(0.05)


def user_is_moving(quiet=1.5, min_px=150):
    """True while the user is really using the mouse: one deliberate movement, not a small nudge."""
    return REAL["burst"] > min_px and time.time() - REAL["t"] < quiet


def user_took_mouse():
    """True if the real user moved the mouse (user input wins, like Skydive)."""
    if REAL["hook"]:
        return REAL["travel"] - LAST_MOUSE.get("travel0", REAL["travel"]) > 40
    if LAST_MOUSE["pos"] is None:
        return False
    pt = wt.POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    lx, ly = LAST_MOUSE["pos"]
    moved = abs(pt.x - lx) + abs(pt.y - ly) > 60
    if moved:
        LAST_MOUSE["took"] = ((lx, ly), (pt.x, pt.y), time.strftime("%H:%M:%S"))
    return moved


def mouse_click(px, py, button="left", clicks=1):
    down, up = MOUSE.get(button, MOUSE["left"])
    mouse_move(px, py)
    time.sleep(0.03)
    for _ in range(max(1, int(clicks))):
        user32.mouse_event(down, 0, 0, 0, 0)
        time.sleep(0.02)
        user32.mouse_event(up, 0, 0, 0, 0)
        time.sleep(0.05)


def mouse_drag(p1, p2):
    mouse_move(*p1)
    time.sleep(0.04)
    user32.mouse_event(0x0002, 0, 0, 0, 0)
    for i in range(1, 16):
        t = i / 15
        mouse_move(p1[0] + (p2[0] - p1[0]) * t, p1[1] + (p2[1] - p1[1]) * t)
        time.sleep(0.012)
    user32.mouse_event(0x0004, 0, 0, 0, 0)


def mouse_scroll(px, py, direction, amount):
    mouse_move(px, py)
    delta = 120 * max(1, min(30, int(amount)))
    if direction in ("down", "right"):
        delta = -delta
    flag = 0x0800 if direction in ("up", "down") else 0x01000
    user32.mouse_event(flag, 0, 0, ctypes.c_uint32(delta & 0xFFFFFFFF).value, 0)


# clipboard (for instant typing of long or non-English text)
user32.OpenClipboard.argtypes = [wt.HWND]
user32.GetClipboardData.restype = ctypes.c_void_p
user32.SetClipboardData.argtypes = [wt.UINT, ctypes.c_void_p]
user32.SetClipboardData.restype = ctypes.c_void_p
kernel32.GlobalAlloc.restype = ctypes.c_void_p
kernel32.GlobalAlloc.argtypes = [wt.UINT, ctypes.c_size_t]
kernel32.GlobalLock.restype = ctypes.c_void_p
kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
CF_UNICODETEXT = 13


def _clip_get():
    if not user32.OpenClipboard(None):
        return None
    try:
        h = user32.GetClipboardData(CF_UNICODETEXT)
        if not h:
            return None
        p = kernel32.GlobalLock(h)
        try:
            return ctypes.wstring_at(p)
        finally:
            kernel32.GlobalUnlock(h)
    finally:
        user32.CloseClipboard()


def _clip_set(text):
    data = (text + "\0").encode("utf-16-le")
    for _ in range(10):
        if user32.OpenClipboard(None):
            break
        time.sleep(0.02)
    else:
        return False
    try:
        user32.EmptyClipboard()
        h = kernel32.GlobalAlloc(0x0002, len(data))
        p = kernel32.GlobalLock(h)
        ctypes.memmove(p, data, len(data))
        kernel32.GlobalUnlock(h)
        user32.SetClipboardData(CF_UNICODETEXT, h)
        return True
    finally:
        user32.CloseClipboard()


WEB_SITES = {"youtube": r"youtube|يوتيوب", "google": r"google\.com/search|google (images?|pictures?|photos?|pics?)|(images?|pictures?|pics?|photos?).{0,60}(in|on|from) google|صور.{0,12}(جوجل|قوقل|غوغل)",
         "wikipedia": r"wikipedia|ويكيبيديا", "maps": r"google maps|خرائط"}
PRIVATE = re.compile(r"whats ?app|gmail|e-?mail|inbox|log ?in|sign ?in|my account|واتس|ايميل|إيميل|بريد", re.I)


COMPARE = re.compile(r"\b(compare|versus|vs\.?|both|difference between|which (one )?is (\w+er|more|less))\b|قارن|الفرق بين|أيهما", re.I)


def web_jobs(task):
    """How many different public websites a request covers (0 when it needs the user's own accounts)."""
    if PRIVATE.search(task):
        return 0
    urls = re.findall(r"https?://(?:www\.)?([\w.-]+)|\b(?:www\.)?([\w-]+\.(?:com|org|net|io|ai|gov|edu))\b", task)
    found = {(a or b).lower() for a, b in urls}
    for name, rx in WEB_SITES.items():
        if re.search(rx, task, re.I) and not any(name in d for d in found):
            found.add(name)
    return min(4, len(found))


def is_yes(text):
    return str(text or "").strip(" .!،").casefold() in {"yes", "y", "ok", "okay", "yeah", "yep", "sure", "send", "allow", "نعم", "اي", "أي", "ايوه", "أيوه", "ايوا", "تمام", "موافق", "ارسل", "أرسل"}


def safe_name(text, default):
    return re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", str(text or "")).strip(" .")[:60] or default


def new_file(name, suffix):
    folder = HOME / "Pictures" / "Glide"
    folder.mkdir(parents=True, exist_ok=True)
    stem = re.sub(r"\.(jpe?g|png|webp|txt)$", "", safe_name(name, "file"), flags=re.I)
    path, i = folder / f"{stem}{suffix}", 2
    while path.exists():
        path, i = folder / f"{stem} {i}{suffix}", i + 1
    return path


def copy_files(names, latest=None, exact=None):
    """Files from Downloads/Pictures -> clipboard (CF_HDROP). Returns their names."""
    import struct
    pool = []
    for d in (HOME / "Downloads", HOME / "Pictures", HOME / "Pictures" / "Glide", HOME / "OneDrive" / "Pictures",
              HOME / "Desktop", HOME / "OneDrive" / "Desktop"):
        if d.is_dir():
            pool += [f for f in d.iterdir() if f.is_file() and f.suffix.lower() not in (".tmp", ".crdownload", ".ini")]
    pool.sort(key=lambda f: f.stat().st_mtime, reverse=True)
    picked = [f for f in exact or [] if f.exists()]
    if exact is not None and not picked:
        raise LookupError("nothing was collected in this task yet")
    for n in names:
        q = pathlib.PureWindowsPath(n).name.casefold()
        hit = next((f for f in pool if f.name.casefold() == q), None) or next((f for f in pool if q and q in f.name.casefold()), None)
        if not hit:
            raise LookupError(f"no file like {n!r}; newest: {[f.name for f in pool[:6]]}")
        picked.append(hit)
    if not names and not picked:
        picked = [f for f in pool if f.parent.name != "Glide" and f.suffix.lower() not in (".lnk", ".url")][:max(1, min(10, int(latest or 1)))]
    data = struct.pack("<IiiII", 20, 0, 0, 0, 1) + ("\0".join(str(f) for f in picked) + "\0\0").encode("utf-16-le")
    for _ in range(20):
        if user32.OpenClipboard(None):
            break
        time.sleep(0.03)
    else:
        raise RuntimeError("clipboard is busy")
    try:
        user32.EmptyClipboard()
        h = kernel32.GlobalAlloc(0x0002, len(data))
        p = kernel32.GlobalLock(h)
        ctypes.memmove(p, data, len(data))
        kernel32.GlobalUnlock(h)
        if not user32.SetClipboardData(15, h):
            raise RuntimeError("could not copy the files")
    finally:
        user32.CloseClipboard()
    return [f.name for f in picked]


def take_screenshot():
    """Whole screen -> clipboard image + PNG in Pictures/Glide."""
    img = _grab()
    folder = HOME / "Pictures" / "Glide"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"glide-{time.strftime('%Y%m%d-%H%M%S')}.png"
    img.save(path)
    buf = io.BytesIO()
    img.save(buf, "BMP")
    data = buf.getvalue()[14:]                 # CF_DIB = a BMP without its file header
    for _ in range(20):
        if user32.OpenClipboard(None):
            break
        time.sleep(0.03)
    else:
        raise RuntimeError("clipboard is busy")
    try:
        user32.EmptyClipboard()
        h = kernel32.GlobalAlloc(0x0002, len(data))
        p = kernel32.GlobalLock(h)
        ctypes.memmove(p, data, len(data))
        kernel32.GlobalUnlock(h)
        if not user32.SetClipboardData(8, h):
            raise RuntimeError("could not copy the screenshot")
    finally:
        user32.CloseClipboard()
    return path


def type_fast(text):
    if len(text) <= 12 and text.isascii():
        keyboard.write(text, delay=0.004)
        return
    old = _clip_get()
    if _clip_set(text):
        keyboard.send("ctrl+v")
        time.sleep(0.15)
        if old is not None:
            _clip_set(old)
    else:
        keyboard.write(text, delay=0.004)


# =========================================================================== speech (Jarvis-style replies)

class Voice:
    def __init__(self):
        self.q = queue.Queue()
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        try:
            comtypes.CoInitialize()
            sp = comtypes.client.CreateObject("SAPI.SpVoice")
            sp.Rate = 1
        except Exception:
            return
        while True:
            text = self.q.get()
            try:
                sp.Speak("", 2)          # purge anything still talking
                sp.Speak(text, 1)        # async
            except Exception:
                pass

    def say(self, text):
        if re.search(r"[\u0600-\u06ff]", text or ""):
            if "?" not in text and "\u061f" not in text:
                return      # this PC has no Arabic voice; an English voice cannot read it (the text is shown)
            text = "I have a question. Please look at the screen."
        if CFG.get("speak") and text:
            # so hands-free doesn't take our own voice for a follow-up command (~14 chars/s)
            SPEAKING["until"] = time.time() + 0.6 + len(text) / 14
            self.q.put(text)


# =========================================================================== tools

def P(**props):
    return props


XY = P(x={"type": "number", "description": "0-1000 left->right"}, y={"type": "number", "description": "0-1000 top->bottom"})
EL = {"element": {"type": "integer", "description": "Element number from the list (preferred: exact)"}}

TOOL_SPECS = [
    ("click", "Click an element (by number) or a point.",
     {**EL, **XY, "button": {"type": "string", "enum": ["left", "right", "middle"]},
      "clicks": {"type": "integer", "description": "2 = double click"},
      "label": {"type": "string", "description": "what you click, shown to the user"}}, ["label"]),
    ("hover", "Move the mouse over an element or point.", {**EL, **XY}, []),
    ("drag", "Drag from one point to another.", P(x1={"type": "number"}, y1={"type": "number"},
                                                  x2={"type": "number"}, y2={"type": "number"}), ["x1", "y1", "x2", "y2"]),
    ("type_text", "Type text into the focused field (any language, instant). To paste something you saved, "
                  "give from_note=<note name> instead of text.",
     P(text={"type": "string"}, from_note={"type": "string"}, press_enter={"type": "boolean"}), []),
    ("plan", "Write or update your checklist. Call it FIRST for any task with 2+ parts, and again whenever a "
             "step is finished. Mark finished steps with [x] and the current one with [>].",
     P(steps={"type": "array", "items": {"type": "string"}}), ["steps"]),
    ("read_text", "Read text exactly from the screen (an AI reply, a message, a page, a field). Give an element "
                  "number to read just that element, or nothing for the whole active window. save_as=<name> keeps "
                  "it in NOTES so you can paste it later with type_text from_note.",
     {**EL, "save_as": {"type": "string"}}, []),
    ("read_clipboard", "Get the clipboard text (after you clicked a Copy button or pressed ctrl+c). save_as=<name> "
                       "keeps it in NOTES.", P(save_as={"type": "string"}), []),
    ("wait_for", "Wait for something instead of guessing. until='stable': the screen stops changing (e.g. an AI "
                 "finished writing its reply, an image finished generating). until='appears'/'gone': the given "
                 "text appears in / disappears from the active window.",
     P(until={"type": "string", "enum": ["stable", "appears", "gone"]}, text={"type": "string"},
       timeout={"type": "number", "description": "max seconds (default 30, max 180)"}), ["until"]),
    ("key", "Press a key or shortcut: 'enter', 'ctrl+s', 'alt+tab', 'win', 'ctrl+l', 'f5'.", P(combo={"type": "string"}), ["combo"]),
    ("scroll", "Scroll at an element or point.", {**EL, **XY, "direction": {"type": "string", "enum": ["up", "down", "left", "right"]},
                                                 "amount": {"type": "integer", "description": "wheel notches 1-30"}}, ["direction"]),
    ("open_app", "Open a Windows app by name (Start menu search).", P(name={"type": "string"}), ["name"]),
    ("open_url", "Open a web address in Glide's Chrome (new_tab=true keeps the current page open).",
     P(url={"type": "string"}, new_tab={"type": "boolean"}), ["url"]),
    ("switch_tab", "Show an open tab whose title contains this text, in Glide's Chrome or the user's own browser "
                   "(WhatsApp is open in the user's own browser: use match='WhatsApp').",
     P(match={"type": "string"}), ["match"]),
    ("screenshot", "Take a picture of the whole screen and put it on the clipboard (one step, also saved to a file). "
                   "Then click the message box / document and press key ctrl+v to paste it. Never use the Snipping Tool.", {}, []),
    ("copy_files", "Put saved files (pictures, PDFs) on the clipboard, like Ctrl+C in Explorer. Then click the message box and "
                   "press key ctrl+v: they are attached. files = names in Downloads, Pictures or Desktop (part of a name is enough); "
                   "or latest = N for the N newest saved files. Use this instead of a chat's attach button.",
     P(files={"type": "array", "items": {"type": "string"}}, latest={"type": "integer"},
       collected={"type": "boolean", "description": "everything you saved in this task"}), []),
    ("hand", "Give ONE web job to a helper hand with its own window. Put 2-4 hand actions in the SAME answer: they all run at the same "
             "time (much faster than one after another) and you get their reports in READ RESULT when all are finished. name: short; "
             "url: start page (search pages with the query in the url are best); goal: everything this hand must do, save and report "
             "back. What they save counts as collected. Hands have no logins and cannot send anything.",
     P(name={"type": "string"}, url={"type": "string"}, goal={"type": "string"}), ["name", "url", "goal"]),
    ("write_note", "Only together with hand actions, in the SAME answer: a text file that is written by itself as soon as the hands it "
                   "needs are finished, while the others still work. name: file name; needs: names of the hands whose facts go into it; "
                   "instructions: what to write, how long, in which language.",
     P(name={"type": "string"}, needs={"type": "array", "items": {"type": "string"}}, instructions={"type": "string"}),
     ["name", "needs", "instructions"]),
    ("tidy_downloads", "Tidy the messy Downloads folder in ONE step: every loose file goes into Pictures, Videos, Audio, Documents, Apps or Zips. "
                       "It opens the folder, asks the user, moves the files and checks the result. Nothing is deleted. Never move files one "
                       "by one yourself.", P(), []),
    ("undo_tidy", "Put the Downloads folder back exactly as it was before the last tidy.", P(), []),
    ("save_picture", "Save a picture from the web page in one step (no right-click menus): element = the picture, or nothing = the "
                     "biggest picture on screen. On Google Images: click a result, wait 1, save_picture, then the next result.",
     {**EL, "name": {"type": "string", "description": "short file name"}}, []),
    ("save_note", "Save a text file into what you collected.", P(name={"type": "string"}, text={"type": "string"}), ["name", "text"]),
    ("open_folder", "Create (if needed) a folder on the Desktop, open it in File Explorer with big icons and put everything you "
                    "collected in this task into it (no copy or paste needed).", P(name={"type": "string"}), ["name"]),
    ("wait", "Wait for something slow to load.", P(seconds={"type": "number"}), ["seconds"]),
    ("annotate", "Draw a circle + note on screen WITHOUT clicking (teaching / pointing).",
     {**EL, **XY, "note": {"type": "string"}}, ["note"]),
    ("confirm", "Ask the user to approve a risky action BEFORE doing it. Returns approved.",
     P(action={"type": "string"}), ["action"]),
    ("ask_user", "Ask the user a question when the task is ambiguous.", P(question={"type": "string"}), ["question"]),
    ("remember", "Save a lasting fact about the user's preferences/setup for future tasks.", P(fact={"type": "string"}), ["fact"]),
    ("done", "Finish. summary = what you did, or the answer if the user asked a question (max 2 sentences). quotes = when you report "
             "facts, numbers or headlines you read yourself: for each one the exact words from the page or screen (a program checks "
             "them). If something could not be done, say so honestly.",
     P(summary={"type": "string"}, quotes={"type": "array", "items": {"type": "string"}}), ["summary"]),
]


def gemini_tools():
    return [types.Tool(function_declarations=[
        types.FunctionDeclaration(name=n, description=d, parameters_json_schema={
            "type": "object", "properties": p, **({"required": r} if r else {})})
        for n, d, p, r in TOOL_SPECS])]


def openai_tools():
    return [{"type": "function", "function": {"name": n, "description": d, "parameters": {
        "type": "object", "properties": p, **({"required": r} if r else {})}}} for n, d, p, r in TOOL_SPECS]


SYSTEM = """You are Glide, a fast computer-use agent that operates the user's Windows PC. Each turn you get the
task, your PLAN, your NOTES, what you already did (with results), a screenshot, and a numbered list of
on-screen elements with their positions. Coordinates are a 0-1000 grid over the whole screen (0,0 top-left).

How to act:
- Tasks with 2+ parts: call plan first, keep it updated, and work through it in order. Never redo a step
  marked [x]. Look at DONE SO FAR before acting: if you already typed/sent something, don't do it again.
- Prefer clicking by element number: it is exact. Use x,y only for things not in the list.
- Be fast: call SEVERAL tools in one turn when the outcome is predictable
  (e.g. click the search box, type_text with press_enter). You will see the new screen after.
- Websites: use open_url (it opens Glide's Chrome). When Glide's Chrome is in front you get WEB PAGE ELEMENTS
  read from the page itself: click/type/read them by number, they are exact even when the screenshot is
  unclear. read_text on a page element (or with no element = the whole page) gives its exact text. Use
  new_tab and switch_tab to work across several sites. If a site asks you to log in, ask_user: never type
  passwords. Elements only cover what is on screen: scroll to see more.
- Prefer shortcuts, open_url and open_app over hunting with the mouse. If an app is already open,
  switch to it (click it on the taskbar) instead of opening it again.
- After you ask an AI app (ChatGPT, Claude, Gemini...) something or start anything slow (generating an image,
  loading a page, uploading), call wait_for until='stable' (timeout 60-120) BEFORE reading or moving on.
- To move text between apps: read_text (or click the app's Copy button then read_clipboard) with save_as,
  then type_text from_note in the other app. Check READ RESULT to be sure you got the right text.
  NEVER retype text you only saw in the screenshot: it gets cut off. A "read" step is only done after a
  read_text/read_clipboard call returned the text.
- plan: write it once at the start, together with the first actions. After that call it only when a whole part of
  the task is finished, always together with the next actions. Never reply with only a plan.
- Screenshot to a chat: get the thing on screen, call screenshot, open the chat, click its message box, key ctrl+v,
  wait_for stable, then confirm before sending. To open a chat: click the search box, type the name, click the row.
- Downloaded pictures or files to a chat: copy_files, click the message box, key ctrl+v, wait_for stable, confirm.
- ask_user: one short question. If there are several matches, number them (1, 2, 3) so the user can answer with a number.
- Two or more web lookups, searches or sites that do not depend on each other: answer with one hand action per
  job, all in your first answer. Put every detail of the request in the goals (how many pictures, what to read, screenshots). Never do them one by one.
- With hands, write the WHOLE job in that one answer: all hand actions first, then write_note for each note or text file asked for, then
  open_folder if a folder is asked for. Everything starts by itself the moment what it needs is ready. Do not wait or read in between.
- Collecting things: save_picture / screenshot / save_note keep them; at the end open_folder puts everything
  into the folder by itself (never copy_files or ctrl+v for that). Give each picture a short clear name.
- ctrl+v only pastes what YOU copied in this task (screenshot, copy_files, a Copy button): copy first, then paste.
- Several pages to read: open one, read_text save_as, then the next. Write facts only from READ RESULT, never from memory.
- To move an image between apps: click its copy/download button, then paste with key ctrl+v in the target.
- Before anything risky or hard to undo (sending a message, posting, paying, deleting, overwriting, closing
  unsaved work) call confirm and stop if not approved. Never type passwords or card numbers; ask the user.
- If the user asks you to teach or show something, annotate instead of clicking.
- If the user asks a question about the screen, read_text if needed, then answer it with done.
- If something didn't work, try a DIFFERENT approach; never repeat an action that didn't change the screen.
  If you are truly blocked, ask_user.
- Use remember for lasting preferences the user tells you.
- Call done when finished (summary = what you did or the answer). Reply in the user's language."""


def system_prompt():
    mem = MEMORY_FILE.read_text(encoding="utf-8").strip() if MEMORY_FILE.exists() else ""
    return SYSTEM + (f"\n\nWhat you know about the user:\n{mem}" if mem else "")


# =========================================================================== brains

class Busy(Exception):
    pass


class GeminiBrain:
    name = "Gemini"

    def __init__(self):
        key = models.get_key("google")
        if not key:
            raise PermissionError("no Gemini key")
        self.client = genai.Client(api_key=key, http_options=types.HttpOptions(
            timeout=45000, retry_options=types.HttpRetryOptions(attempts=1)))
        self.model = CFG["gemini_model"]

    def step(self, prompt, jpeg, on_status=None):
        cfg = types.GenerateContentConfig(
            system_instruction=system_prompt(), tools=gemini_tools(), temperature=0.2,
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
            thinking_config=types.ThinkingConfig(thinking_level="low"))
        contents = [types.Content(role="user", parts=[
            types.Part.from_text(text=prompt), types.Part.from_bytes(data=jpeg, mime_type="image/jpeg")])]
        order = [self.model] + [m for m in [CFG["gemini_model"], *CFG["gemini_fallbacks"]] if m != self.model]
        last = None
        for attempt, model in enumerate(order * 2):
            try:
                r = self.client.models.generate_content(model=model, contents=contents, config=cfg)
                self.model = model
                parts = r.candidates[0].content.parts if r.candidates and r.candidates[0].content else []
                said = " ".join(p.text for p in parts if p.text and not getattr(p, "thought", False)).strip()
                calls = [(p.function_call.name, dict(p.function_call.args or {})) for p in parts if p.function_call]
                return said, calls
            except Exception as e:
                last, msg = e, str(e).lower()
                if "thinking" in msg and cfg.thinking_config is not None:
                    cfg.thinking_config = None
                    continue
                if any(s in msg for s in ("503", "unavailable", "429", "overloaded", "resource_exhausted", "500", "timed out")):
                    if on_status:
                        on_status(f"{model} busy - switching...")
                    time.sleep(0.5 + attempt * 0.3)
                    continue
                raise
        raise last

    def transcribe(self, wav):
        last = None
        for model in dict.fromkeys([self.model, CFG["gemini_model"], *CFG["gemini_fallbacks"]]):
            try:
                r = self.client.models.generate_content(model=model, contents=[
                    types.Part.from_bytes(data=wav, mime_type="audio/wav"),
                    "Transcribe this voice command exactly, in the language spoken (Arabic stays in Arabic). "
                    "Output only the transcript, or nothing if there is no speech."],
                    config=types.GenerateContentConfig(temperature=0))
                return (r.text or "").strip()
            except Exception as e:
                last = e
                continue
        raise last


class RouterBrain:
    """A model on OpenRouter. Jev Router picks the best model + reasoning effort for each step."""
    _http = None

    def __init__(self, key, model, name, smart=False):
        self.model, self.name, self.smart = model, name, smart
        if RouterBrain._http is None:  # one shared keep-alive connection for every model
            RouterBrain._http = httpx.Client(timeout=40, headers={
                "Authorization": f"Bearer {key}", "X-Title": "Glide", "Content-Type": "application/json"})
            threading.Thread(target=self._warm, daemon=True).start()
        self.http = RouterBrain._http
        self.last_model = None
        self.last_cost = None

    def _warm(self):
        try:  # open the TLS connection now so the first real step is not slower
            self.http.get("https://openrouter.ai/api/v1/key")
        except Exception:
            pass

    def step(self, prompt, jpeg, on_status=None):
        import base64
        body = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt()},
                {"role": "user", "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()}}]}],
            "tools": openai_tools(),
            "tool_choice": "required",
            "parallel_tool_calls": True,
            "temperature": 0.2,
            "provider": {"data_collection": "deny"},
        }
        if self.smart and "jev" not in self.model:
            body["reasoning"] = {"effort": CFG.get("reasoning", "low")}   # low = fast + cheap, enough for clicking
        if self.model.startswith("openai/"):
            body["service_tier"] = "priority"     # ~0.5 s faster per step
        r = self.http.post("https://openrouter.ai/api/v1/chat/completions", json=body)
        if r.status_code in (401, 402, 403):
            raise PermissionError(f"{self.name}: {r.status_code} {r.text[:120]}")
        if r.status_code >= 429 or r.status_code == 404:
            raise Busy(f"{self.name} unavailable ({r.status_code})")
        r.raise_for_status()
        d = r.json()
        self.last_model = d.get("model")
        self.last_cost = (d.get("usage") or {}).get("cost")
        msg = d["choices"][0]["message"]
        calls = []
        for tc in msg.get("tool_calls") or []:
            try:
                calls.append((tc["function"]["name"], json.loads(tc["function"].get("arguments") or "{}")))
            except Exception:
                pass
        return (msg.get("content") or "").strip(), calls


class FreeBrain:
    """Free Gemini models only. The first good answer wins: if one is slow or busy, the next is asked too."""
    name = "Free Gemini"
    last_cost = 0.0

    def __init__(self, gem):
        self.client, self.cool, self.last_model, self.hard = gem.client, {}, None, False
        self.no_plan = False      # after a plan-only answer the next one must act

    def _ask(self, model, contents, out):
        try:
            cfg = dict(system_instruction=system_prompt(), tools=gemini_tools(), temperature=0.2,
                       automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
                       tool_config=types.ToolConfig(function_calling_config=types.FunctionCallingConfig(
                           mode="ANY", allowed_function_names=[t[0] for t in TOOL_SPECS if t[0] != "plan"] if self.no_plan else None)))
            r = self.client.models.generate_content(model=model, contents=contents, config=types.GenerateContentConfig(**cfg))
            parts = (r.candidates[0].content.parts or []) if r.candidates and r.candidates[0].content else []
            calls = [(p.function_call.name, dict(p.function_call.args or {})) for p in parts if p.function_call]
            said = " ".join(p.text for p in parts if p.text and not getattr(p, "thought", False)).strip()
            out.put((model, (said, calls) if calls or said else RuntimeError("empty answer")))
        except Exception as e:
            out.put((model, e))

    def step(self, prompt, jpeg, on_status=None):
        contents = [types.Content(role="user", parts=[types.Part.from_text(text=prompt),
                                                     types.Part.from_bytes(data=jpeg, mime_type="image/jpeg")])]
        errors = []
        for attempt in range(3):
            order = list(CFG["free_models"])
            if self.hard and len(order) > 1:          # stuck: the stronger model first
                order[0], order[1] = order[1], order[0]
            todo = [m for m in order if self.cool.get(m, 0) <= time.time()]
            out, running, t_end = queue.Queue(), 0, time.time() + 30
            while (todo or running) and time.time() < t_end:
                if todo:
                    threading.Thread(target=self._ask, args=(todo.pop(0), contents, out), daemon=True).start()
                    running += 1
                try:
                    model, got = out.get(timeout=float(CFG["hedge_seconds"]) if todo else max(0.1, t_end - time.time()))
                except queue.Empty:
                    continue
                running -= 1
                if isinstance(got, Exception):
                    errors.append(f"{model}: {str(got)[:120]}")
                    self.cool[model] = time.time() + (45 if "429" in str(got) else 20)
                    continue
                self.last_model = model
                self.no_plan = bool(got[1]) and all(n == "plan" for n, _ in got[1])
                return got
            if on_status:
                on_status("Free AI is busy - trying again...")
            time.sleep(6 if attempt < 2 else 0)
            self.cool.clear()
        raise Busy("the free AI limit is reached or it is busy, try again in a few minutes. " + (errors[-1] if errors else ""))


class ClaudeMaxBrain:
    """Claude Haiku through the Claude Code app you are signed in to (your Max plan, personal use only).
    Glide never sees the login: it only talks to claude.exe. One process stays open, so a step takes ~1 s;
    it is replaced after a few steps so old screenshots don't pile up."""
    name = "Haiku (Max)"
    last_cost = 0.0
    TURNS = 8

    def __init__(self, specs=None, system=None, spare=True, tag="", plain=None):
        import shutil
        self.plain, self.on_action = plain, None        # plain: answers questions with JSON instead of actions
        self.specs, self.system, self.keep_spare, self.tag = specs or TOOL_SPECS, system or system_prompt, spare, tag
        npm = shutil.which("claude.cmd")
        found = [pathlib.Path(npm).parent / "node_modules/@anthropic-ai/claude-code/bin/claude.exe"] if npm else []
        found += [pathlib.Path(p) for p in (shutil.which("claude.exe"), HOME / ".local/bin/claude.exe") if p]
        self.exe = next((p for p in found if p.exists()), None)       # the .cmd wrapper cuts long prompts, so the .exe is needed
        if not self.exe:
            raise FileNotFoundError("Claude Code is not installed")
        self.cwd = HERE / "claude-cwd"                  # an empty folder: no project files or settings
        self.cwd.mkdir(exist_ok=True)
        self.last_model, self.hard, self.p, self.spare, self.turns = None, False, None, None, 0
        self.lock = threading.Lock()
        import atexit
        atexit.register(self.close)
        self.spare = self._start()

    @staticmethod
    def hand_tools():
        specs = [t for t in TOOL_SPECS if t[0] in hands.TOOLS and t[0] != "done"]
        specs.append(("done", "Finish the job.", P(result={"type": "string"}, quotes={"type": "array", "items": {"type": "string"}}), ["result"]))
        return specs

    @classmethod
    def for_hand(cls):
        return cls(cls.hand_tools(), hands.system_text, spare=False, tag="-hand")

    def _start(self):
        import subprocess
        acts = "\n".join(f"{n} {json.dumps(list(p))} required={json.dumps(r)} - {d}" for n, d, p, r in self.specs)
        f = HERE / f"claude-system{self.tag}.txt"
        text = self.plain or (
            "You are the planning part of a desktop program. The program performs the actions you write.\n"
            "Always answer with ONE JSON array of actions and nothing else. Each item is {\"name\": ..., \"args\": {...}}.\n"
            "Put every action you can predict in one array. The program sends you a new screen afterwards.\n\n"
            + self.system() + "\n\nACTIONS (name, args):\n" + acts +
            '\n\nExample: [{"name":"plan","args":{"steps":["[>] Search","[ ] Open it"]}},'
            '{"name":"click","args":{"element":1,"label":"Search"}},'
            '{"name":"type_text","args":{"text":"cats","press_enter":true}}]')
        if not f.exists() or f.read_text(encoding="utf-8") != text:      # several hands start at once: never rewrite it under them
            f.write_text(text, encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("ANTHROPIC_", "CLAUDE"))}  # plan login, never an API key
        p = subprocess.Popen([str(self.exe), "-p", "--model", CFG["claude_model"], "--input-format", "stream-json",
                              "--output-format", "stream-json", "--verbose", "--include-partial-messages", "--tools", "", "--setting-sources", "",
                              "--strict-mcp-config", "--no-session-persistence", "--system-prompt-file", str(f)],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                             encoding="utf-8", cwd=self.cwd, env=env, creationflags=0x08000000)
        p.out = queue.Queue()

        def read():
            for line in p.stdout:
                p.out.put(line)
            p.out.put(None)
        threading.Thread(target=read, daemon=True).start()
        return p

    def close(self):
        for p in (self.p, self.spare):
            try:
                p.kill()
            except Exception:
                pass
        self.p = self.spare = None

    def new_task(self):
        """Forget the previous task."""
        with self.lock:
            self._swap()

    def _swap(self):
        if self.p and self.turns == 0 and self.p.poll() is None:
            return
        old, self.p, self.turns = self.p, self.spare or self._start(), 0
        self.spare = self._start() if self.keep_spare else None
        if old:
            old.kill()

    def _send(self, content):
        if not self.p or self.p.poll() is not None or self.turns >= self.TURNS:
            self._swap()
        self.turns += 1
        self.p.stdin.write(json.dumps({"type": "user", "message": {"role": "user", "content": content}}) + "\n")
        self.p.stdin.flush()
        t_end = time.time() + (45 if self.plain else 20)
        buf, pos = "", 0
        while True:
            try:
                line = self.p.out.get(timeout=max(0.1, t_end - time.time()))
            except queue.Empty:
                self.p.kill()
                raise Busy("Haiku took too long")
            if line is None:
                raise Busy("Claude Code closed")
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if d.get("type") == "stream_event" and self.on_action:       # act on each action as soon as it is written
                buf += ((d.get("event") or {}).get("delta") or {}).get("text") or ""
                while True:
                    m = re.compile(r'\{\s*"name"').search(buf, pos)
                    if not m:
                        break
                    try:
                        x, size = json.JSONDecoder().raw_decode(buf[m.start():])
                    except ValueError:
                        break                                              # not complete yet
                    pos = m.start() + size
                    if isinstance(x.get("args"), dict):
                        self.on_action(x["name"], x["args"])
                continue
            if d.get("type") == "system" and d.get("model"):
                self.last_model = d["model"]
                if d.get("apiKeySource") not in (None, "none"):
                    self.p.kill()
                    raise Busy("Claude Code is using an API key, not the Max plan - not used")
            if d.get("type") == "result":
                if d.get("is_error"):
                    self.p.kill()
                    raise Busy("Haiku (Max): " + str(d.get("result"))[:140])
                return str(d.get("result") or "")

    @staticmethod
    def mend(text):
        """Fix wrong or missing closing brackets, the usual slip in long nested answers."""
        out, stack, quoted, esc = [], [], False, False
        for ch in text[max(0, text.find("[")):]:
            if quoted:
                out.append(ch)
                quoted, esc = not (ch == '"' and not esc), ch == "\\" and not esc
                continue
            if ch == '"':
                quoted = True
            elif ch in "[{":
                stack.append("]" if ch == "[" else "}")
            elif ch in "]}":
                if ch not in stack:
                    continue                             # one too many
                while stack[-1] != ch:
                    out.append(stack.pop())
                stack.pop()
            out.append(ch)
            if not stack:
                break
        return "".join(out) + ('"' if quoted else "") + "".join(reversed(stack))

    @staticmethod
    def parse(text):
        names = {t[0]: t[2] for t in TOOL_SPECS}
        try:
            json.JSONDecoder().raw_decode(text[max(0, text.find("[")):])
        except ValueError:
            try:
                fixed = ClaudeMaxBrain.mend(text)
                json.loads(fixed)
                text = fixed
            except ValueError:
                pass
        dec, i = json.JSONDecoder(), text.find("[")
        items = None
        while i >= 0:
            try:
                items, _ = dec.raw_decode(text[i:])
                if isinstance(items, list) and items and all(isinstance(x, dict) for x in items):
                    break
            except ValueError:
                pass
            items, i = None, text.find("[", i + 1)
        calls = []
        for x in items or []:
            n = x.get("name") or x.get("action")
            a = x.get("args") if isinstance(x.get("args"), dict) else {k: v for k, v in x.items() if k not in ("name", "action", "args")}
            if n not in names:
                break                     # unknown action: do what came before it, then look again
            calls.append((n, a))
        if not calls:                         # no clean list: pick up the separate actions one by one
            i = text.find("{")
            while i >= 0:
                try:
                    x, size = dec.raw_decode(text[i:])
                except ValueError:
                    x, size = None, 1
                if isinstance(x, dict) and x.get("name") in names and isinstance(x.get("args"), dict):
                    calls.append((x["name"], x["args"]))
                    i = text.find("{", i + size)
                else:
                    i = text.find("{", i + 1)
        return calls

    def ask(self, text):
        """One question, one JSON object."""
        with self.lock:
            self._swap()                      # every question starts with an empty memory
            return proof.first_object(self._send([{"type": "text", "text": text}]))

    def step(self, prompt, jpeg, on_status=None):
        import base64
        img = {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": base64.b64encode(jpeg).decode()}}
        with self.lock:
            text = self._send([{"type": "text", "text": prompt + "\n\nThis is the screen NOW. JSON array of the next actions:"}, img])
            calls = self.parse(text)
            if not calls and "[" in text:
                try:
                    json.JSONDecoder().raw_decode(text[text.find("["):])
                    why = "unknown action name"
                except ValueError as e:
                    why = f"invalid JSON: {e}"
                with open(LOG_DIR / "unreadable.txt", "a", encoding="utf-8") as f:
                    f.write(f"{time.strftime('%F %T')} {why}\n{text}\n\n")
                calls = self.parse(self._send([{"type": "text", "text": f"NOTHING was done: your answer was not readable ({why}). "
                                                "Send the same actions again as one valid JSON array."}]))
            if not calls or all(n == "plan" for n, _ in calls):
                more = self.parse(self._send([{"type": "text", "text": "Now the JSON array of actions that DO the current step (not plan)."}]))
                calls += [c for c in more if c[0] != "plan"]
        if not calls:
            raise RuntimeError("Haiku gave no usable action: " + text[:80])
        return "", calls


CLERK = "You are a careful clerk inside a program. Answer every message with ONE JSON object and nothing else: no explanation, no markdown."


def make_ai(plain=None, hand=False, spare=True):
    """A separate AI of the kind you chose: plain = answers with JSON (contracts, notes), hand = works in one window.
    None if that kind cannot be split up (the free Gemini setup)."""
    if CFG["brain"] == "max":
        return ClaudeMaxBrain.for_hand() if hand else ClaudeMaxBrain(plain=plain, tag="-clerk" if plain else "", spare=spare)
    if CFG["brain"] != "custom":
        return None
    specs = ClaudeMaxBrain.hand_tools() if hand else TOOL_SPECS
    return models.AnyBrain(CFG, specs, hands.system_text if hand else system_prompt, ClaudeMaxBrain.parse, plain)


def make_brains():
    """Returns (smart brains, fast brains, gemini). Each list is tried in order until one answers."""
    try:
        gem = GeminiBrain()                 # also writes down what you say
    except PermissionError:
        gem = None
    if CFG["brain"] == "custom":            # your choice only: a model on this PC must never turn into a cloud one
        b = make_ai()
        return [b], [b], gem
    if CFG["brain"] in ("max", "free"):
        brains = [FreeBrain(gem)] if gem else []
        if CFG["brain"] == "max":
            try:
                brains.insert(0, ClaudeMaxBrain())
            except Exception as e:
                print("Claude Max not available:", e)
        return brains, brains, gem
    key = models.get_key("openrouter")
    backup = [gem] if gem else []
    if CFG["brain"] == "gemini" or not key:
        return backup, backup, gem
    jev = RouterBrain(key, CFG["jev_model"], "Jev", smart=True)
    fast = [RouterBrain(key, m, m.split("/")[-1]) for m in CFG["fast_models"]]
    if CFG["brain"] == "jev":
        return [jev, *fast, *backup], [jev, *fast, *backup], gem
    workers = [RouterBrain(key, m, m.split("/")[-1], smart=True) for m in CFG["worker_models"]]
    smart = [*workers, jev, *backup]
    if CFG.get("worker_mode") == "hybrid":
        return smart, [*fast, *workers, *backup], gem
    return smart, smart, gem


# =========================================================================== overlay + command bar

TRANSPARENT = "#010203"


def win_ex_style(hwnd, add):
    st = user32.GetWindowLongW(hwnd, -20)
    user32.SetWindowLongW(hwnd, -20, st | add)


def exclude_from_capture(hwnd):
    if CFG.get("demo_mode"):
        return   # demo mode: rings + labels show up in screen recordings
    try:
        user32.SetWindowDisplayAffinity(hwnd, 0x11)
    except Exception:
        pass


FLIGHT_S = 0.28          # how long the companion takes to reach its target


class UI:
    def __init__(self, root):
        self.root = root
        self.q = queue.Queue()
        w, h = screen_size()
        self.w, self.h = w, h
        self.scale = max(1.0, h / 1080)

        ov = tk.Toplevel(root)
        ov.overrideredirect(True)
        ov.geometry(f"{w}x{h}+0+0")
        ov.attributes("-topmost", True)
        ov.configure(bg=TRANSPARENT)
        ov.attributes("-transparentcolor", TRANSPARENT)
        self.cv = tk.Canvas(ov, width=w, height=h, bg=TRANSPARENT, highlightthickness=0)
        self.cv.pack()
        ov.update_idletasks()
        hwnd = int(ov.wm_frame(), 16)
        win_ex_style(hwnd, 0x80000 | 0x20 | 0x80 | 0x08000000)
        exclude_from_capture(hwnd)
        self.ov = ov

        s = self.scale
        bar = tk.Toplevel(root)
        bar.overrideredirect(True)
        bw, bh = int(760 * s), int(64 * s)
        bar.geometry(f"{bw}x{bh}+{(w - bw) // 2}+{int(h * 0.12)}")
        bar.attributes("-topmost", True)
        bar.configure(bg=INK, highlightthickness=3, highlightbackground=YELLOW)
        self.prompt = tk.Label(bar, text="Glide", fg=YELLOW, bg=INK, font=("Segoe UI Semibold", 13))
        self.prompt.pack(side="left", padx=(16, 8))
        self.entry = tk.Entry(bar, font=("Segoe UI", 15), bg=INK, fg=CREAM, insertbackground=YELLOW, relief="flat")
        self.entry.pack(side="left", fill="both", expand=True, padx=(0, 16), pady=12)
        self.entry.bind("<Return>", self._submit)
        self.entry.bind("<Escape>", self._cancel)
        bar.update_idletasks()
        bhwnd = int(bar.wm_frame(), 16)
        win_ex_style(bhwnd, 0x80)
        exclude_from_capture(bhwnd)
        bar.withdraw()
        self.bar = bar
        self.bar_mode = None
        self.bar_reply = None
        self.asking = ""
        self.comp_at = self.flight = None
        self.on_task = None
        self._status_job = None
        root.after(25, self._pump)

    def call(self, fn_, *a):
        self.q.put((fn_, a))

    def _pump(self):
        try:
            while True:
                fn_, a = self.q.get_nowait()
                fn_(*a)
        except queue.Empty:
            pass
        self.root.after(25, self._pump)

    def status(self, text, color=YELLOW, hide_after=None):
        self.cv.delete("status")
        if self._status_job:
            self.root.after_cancel(self._status_job)
            self._status_job = None
        if not text:
            return
        x, y = self.w // 2, self.h - int(90 * self.scale)
        t = self.cv.create_text(x, y, text=text, fill=INK, font=("Segoe UI Semibold", 15), tags="status",
                                width=int(self.w * 0.6))
        x1, y1, x2, y2 = self.cv.bbox(t)
        r = self.cv.create_rectangle(x1 - 22, y1 - 12, x2 + 22, y2 + 12, fill=color, outline=INK, width=3, tags="status")
        self.cv.tag_raise(t, r)
        if hide_after:
            self._status_job = self.root.after(int(hide_after * 1000), lambda: self.status(""))

    def hand(self, i, px, py, label=""):
        """Hand number i flies to its target; every hand has its own colour."""
        tag, color, k = f"hand{i}", hands.COLORS[i % 4], self.scale
        self.hand_at = getattr(self, "hand_at", {})
        x0, y0 = self.hand_at.get(i, (px, py - 200 * k))
        self.hand_at[i] = (px, py)
        t0, lift = time.perf_counter(), min(120 * k, 0.2 * (abs(px - x0) + abs(py - y0)))

        def frame():
            if self.hand_at.get(i) != (px, py):
                return
            t = min(1.0, (time.perf_counter() - t0) / FLIGHT_S)
            e = 1 - (1 - t) ** 3
            x, y = x0 + (px - x0) * e, y0 + (py - y0) * e - lift * 4 * e * (1 - e)
            self.cv.delete(tag)
            pts = [(0, 0), (0, 30), (8, 23), (14, 35), (20, 32), (14, 21), (25, 20)]
            self.cv.create_polygon([v for p in pts for v in (x + p[0] * k, y + p[1] * k)], fill=color, outline=INK, width=max(2, int(2 * k)), tags=tag)
            if t < 1:
                self.root.after(14, frame)
            else:
                r = 24 * k
                self.cv.create_oval(px - r, py - r, px + r, py + r, outline=color, width=max(3, int(3 * k)), tags=tag)
        frame()

    def hand_title(self, i, rect, text):
        tag, color, k = f"handt{i}", hands.COLORS[i % 4], self.scale
        self.cv.delete(tag)
        x, y, w, h = rect
        m = int(2 * k)
        self.cv.create_rectangle(x + m, y + m, x + w - m, y + h - m, outline=color, width=max(3, int(3 * k)), tags=tag)
        t = self.cv.create_text(x + w // 2, y + h - int(24 * k), text=text, fill=INK, font=("Segoe UI Semibold", 12), tags=tag)
        b = self.cv.bbox(t)
        r = self.cv.create_rectangle(b[0] - 18, b[1] - 8, b[2] + 18, b[3] + 8, fill=color, outline=INK, width=2, tags=tag)
        self.cv.tag_raise(t, r)

    def receipt(self, rows):
        """The proof: each promised thing gets its tick, one after the other."""
        self.cv.delete("receipt")
        if not rows:
            return
        k = self.scale
        w, line, pad = int(430 * k), int(38 * k), int(16 * k)
        x, y = self.w - w - int(40 * k), int(60 * k)
        self.cv.create_rectangle(x, y, x + w, y + pad * 2 + line * (len(rows) + 1), fill=INK, outline=YELLOW, width=max(3, int(3 * k)), tags="receipt")
        self.cv.create_text(x + pad, y + pad + line // 2, text="Checked by Glide", anchor="w", fill=YELLOW, font=("Segoe UI Semibold", 15), tags="receipt")
        token = self.receipt_token = object()

        def show(i=0):
            if self.receipt_token is not token:
                return
            if i == len(rows):
                self.root.after(9000, lambda: self.receipt_token is token and self.cv.delete("receipt"))
                return
            text, ok = rows[i]
            cy = y + pad + line * (i + 1) + line // 2
            r, c = int(11 * k), "#7AE582" if ok else "#FF7A59"
            self.cv.create_oval(x + pad, cy - r, x + pad + 2 * r, cy + r, fill=c, outline="", tags="receipt")
            cx, u = x + pad + r, r / 11
            pts = [(-5, 0), (-1, 4), (6, -4)] if ok else [(-4, -4), (4, 4)]
            self.cv.create_line([v for a, b in pts for v in (cx + a * u, cy + b * u)], fill=INK, width=max(2, int(3 * k)), tags="receipt")
            self.cv.create_text(x + pad + 3 * r, cy, text=text, anchor="w", fill=CREAM, font=("Segoe UI", 14), tags="receipt")
            self.root.after(260, show, i + 1)
        show()

    def hands_clear(self):
        self.hand_at = {}
        for i in range(4):
            self.cv.delete(f"hand{i}")
            self.cv.delete(f"handt{i}")

    GLOW = ["#F5B70E", "#FFD75A", "#FAFAF5", "#FFD75A", "#F5B70E", "#E58A00", "#C96A00", "#E58A00"]

    def glow(self, on):
        """A light that runs around the screen edge while Glide is in control."""
        self.cv.delete("glow")
        self.glowing = token = object() if on else None
        if not on:
            return
        k, w, h, n = self.scale, self.w, self.h, 24
        m = max(4, int(5 * k))
        pts = [(i * w / n, m / 2) for i in range(n + 1)] + [(w - m / 2, i * h / 14) for i in range(1, 15)] + \
              [(w - i * w / n, h - m / 2) for i in range(1, n + 1)] + [(m / 2, h - i * h / 14) for i in range(1, 15)]
        segs = [self.cv.create_line(*pts[i], *pts[i + 1], width=m, fill=YELLOW, tags="glow", capstyle="projecting") for i in range(len(pts) - 1)]
        shown = [None] * len(segs)

        def tick(p=0):
            if self.glowing is not token:
                return
            for i, sg in enumerate(segs):
                c = self.GLOW[((i - p) // 3) % len(self.GLOW)]
                if c != shown[i]:
                    self.cv.itemconfig(sg, fill=c)
                    shown[i] = c
            self.root.after(70, tick, p + 1)
        tick()

    def _draw_companion(self, x, y, trail=()):
        self.cv.delete("comp")
        k = self.scale
        for i, (tx, ty) in enumerate(trail):
            r = (2 + i * 1.3) * k
            self.cv.create_oval(tx - r, ty - r, tx + r, ty + r, fill=YELLOW, outline="", tags="comp")
        pts = [(0, 0), (0, 30), (8, 23), (14, 35), (20, 32), (14, 21), (25, 20)]
        self.cv.create_polygon([v for p in pts for v in (x + p[0] * k, y + p[1] * k)], fill=YELLOW, outline=INK,
                               width=max(2, int(2 * k)), joinstyle="round", tags="comp")

    def ring(self, px, py, label="", color=YELLOW, tag="ring"):
        """The companion flies in an arc to the target, then the ring lands on it."""
        if tag != "ring":
            return self._land(px, py, label, color, tag)
        self.cv.delete("ring")
        pt = wt.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        x0, y0 = self.comp_at or (pt.x, pt.y)
        self.flight = flight = object()
        t0, dur = time.perf_counter(), FLIGHT_S
        lift = min(220 * self.scale, 0.25 * (abs(px - x0) + abs(py - y0)))
        path = []

        def frame():
            if self.flight is not flight:
                return
            t = min(1.0, (time.perf_counter() - t0) / dur)
            e = 1 - (1 - t) ** 3
            x, y = x0 + (px - x0) * e, y0 + (py - y0) * e - lift * 4 * e * (1 - e)
            path.append((x, y))
            self._draw_companion(x, y, path[-7:-1] if t < 1 else ())
            self.comp_at = (x, y)
            if t < 1:
                self.root.after(12, frame)
            else:
                self._land(px, py, label, color, "ring")
        frame()

    def _land(self, px, py, label, color, tag):
        self.cv.delete(tag)
        s = self.scale
        for rad, wdt in ((26 * s, 5), (40 * s, 2)):
            self.cv.create_oval(px - rad, py - rad, px + rad, py + rad, outline=color, width=wdt, tags=tag)
        if label:
            t = self.cv.create_text(px + 48 * s, py, text=label, anchor="w", fill=INK,
                                    font=("Segoe UI Semibold", 12), tags=tag)
            x1, y1, x2, y2 = self.cv.bbox(t)
            r = self.cv.create_rectangle(x1 - 8, y1 - 4, x2 + 8, y2 + 4, fill=color, outline="", tags=tag)
            self.cv.tag_raise(t, r)

    def clear(self, tag=None):
        if not tag or tag == "ring":
            self.flight = None
            self.cv.delete("comp")
            self.comp_at = None if not tag else self.comp_at
        if tag:
            self.cv.delete(tag)
        else:
            for t in ("ring", "comp", "status", "question", "receipt"):
                self.cv.delete(t)
            for it in self.cv.find_all():               # notes drawn on the screen; the glow stays
                if "glow" not in self.cv.gettags(it):
                    self.cv.delete(it)

    def show_bar(self, mode="task", label="Glide", preset=""):
        self.bar_mode = mode
        self.prompt.config(text=label)
        self.entry.delete(0, "end")
        if preset:
            self.entry.insert(0, preset)
            self.entry.select_range(0, "end")
        self.bar.deiconify()
        self.bar.lift()
        self.bar.attributes("-topmost", True)
        hwnd = int(self.bar.wm_frame(), 16)
        user32.keybd_event(0x12, 0, 0, 0)  # Alt tap lets us take focus
        user32.keybd_event(0x12, 0, 2, 0)
        user32.SetForegroundWindow(hwnd)
        self.bar.focus_force()
        self.entry.focus_set()

    def _submit(self, _e=None):
        text = self.entry.get().strip()
        mode = self.bar_mode
        self.bar.withdraw()
        if mode == "task":
            if text and self.on_task:
                self.on_task(text)
        elif self.bar_reply:
            ev, holder = self.bar_reply
            holder["value"] = text if mode == "ask" else (text.lower() not in ("n", "no", "cancel", "stop", "لا"))
            ev.set()

    def _cancel(self, _e=None):
        mode = self.bar_mode
        self.bar.withdraw()
        if mode in ("ask", "confirm") and self.bar_reply:
            ev, holder = self.bar_reply
            holder["value"] = "" if mode == "ask" else False
            ev.set()

    def answer(self, text):
        """An answer that was spoken in a live call. Only for questions, never for approvals."""
        if self.bar_mode == "ask" and self.bar_reply:
            self.entry.delete(0, "end")
            self.entry.insert(0, text)
            self._submit()

    def call_badge(self, text, color="#7AE582"):
        """The line at the top while a live call is on."""
        self.cv.delete("call")
        if not text:
            return
        k = self.scale
        t = self.cv.create_text(self.w // 2, int(34 * k), text=text, fill=CREAM, font=("Segoe UI Semibold", 13), tags="call")
        x1, y1, x2, y2 = self.cv.bbox(t)
        b = self.cv.create_rectangle(x1 - 40 * k, y1 - 9 * k, x2 + 18 * k, y2 + 9 * k, fill=INK, outline=color, width=3, tags="call")
        self.cv.create_oval(x1 - 26 * k, (y1 + y2) / 2 - 6 * k, x1 - 14 * k, (y1 + y2) / 2 + 6 * k, fill=color, outline="", tags="call")
        self.cv.tag_raise(t, b)

    def question(self, text, hint):
        """The whole question in a big box right under the typing bar."""
        self.cv.delete("question")
        if not text:
            return
        k = self.scale
        x, y = self.w // 2, int(self.h * 0.12 + 64 * k + 40 * k)
        t = self.cv.create_text(x, y, text=text, fill=INK, font=("Segoe UI Semibold", 17), tags="question",
                                width=int(700 * k), anchor="n", justify="center")
        b = self.cv.bbox(t)
        t2 = self.cv.create_text(x, b[3] + int(12 * k), text=hint, fill=INK, font=("Segoe UI", 12), tags="question", anchor="n")
        b2 = self.cv.bbox(t2)
        pad = int(20 * k)
        box = self.cv.create_rectangle(x - int(380 * k), b[1] - pad, x + int(380 * k), b2[3] + pad, fill=YELLOW,
                                       outline=INK, width=4, tags="question")
        self.cv.tag_raise(t, box)
        self.cv.tag_raise(t2, box)

    def ask(self, mode, text, typed=False):
        """typed: a yes must be typed, so an Enter meant for another window cannot say it by accident."""
        ev, holder = threading.Event(), {}
        self.asking = text
        self.bar_reply = (ev, holder)
        self.call(self.status, "")
        if mode == "confirm":
            self.call(self.question, text, ("Type yes, then Enter" if typed else "Enter = yes") + "      Esc = no")
            self.call(self.show_bar, mode, "Allow?", "" if typed else "yes")
        else:
            self.call(self.question, text, "Type your answer above, then press Enter")
            self.call(self.show_bar, mode, "Your answer:")
        try:
            import winsound
            winsound.MessageBeep(0x30)
        except Exception:
            pass
        ev.wait()
        self.call(self.question, "", "")
        self.bar_reply = None
        value = holder.get("value")
        if mode == "confirm":           # only a clear yes counts; "no", or anything else, is a no
            return value if is_yes(value) else None
        return value



# =========================================================================== instant commands (no AI: free, <0.1 s)

import urllib.parse

SITES = {"youtube": "youtube.com", "google": "google.com", "gmail": "mail.google.com", "facebook": "facebook.com",
         "instagram": "instagram.com", "whatsapp": "web.whatsapp.com", "twitter": "x.com", "x": "x.com",
         "linkedin": "linkedin.com", "chatgpt": "chatgpt.com", "claude": "claude.ai", "github": "github.com",
         "netflix": "netflix.com", "tiktok": "tiktok.com", "maps": "maps.google.com", "google maps": "maps.google.com",
         "drive": "drive.google.com", "google drive": "drive.google.com", "upwork": "upwork.com",
         "يوتيوب": "youtube.com", "جوجل": "google.com", "قوقل": "google.com", "واتساب": "web.whatsapp.com",
         "انستقرام": "instagram.com", "فيسبوك": "facebook.com"}
KEYS = {"close": "alt+f4", "close this": "alt+f4", "close this window": "alt+f4", "close it": "alt+f4",
        "اغلق": "alt+f4", "سكر": "alt+f4", "minimize": "win+down", "minimise": "win+down", "maximize": "win+up",
        "show desktop": "win+d", "desktop": "win+d", "screenshot": "win+shift+s", "take a screenshot": "win+shift+s",
        "lock": "win+l", "lock my pc": "win+l", "lock the pc": "win+l", "switch window": "alt+tab", "next window": "alt+tab",
        "copy": "ctrl+c", "paste": "ctrl+v", "undo": "ctrl+z", "redo": "ctrl+y", "save": "ctrl+s",
        "select all": "ctrl+a", "new tab": "ctrl+t", "close tab": "ctrl+w", "refresh": "f5", "reload": "f5",
        "go back": "alt+left", "back": "alt+left", "full screen": "f11", "fullscreen": "f11",
        "volume up": "volume up", "volume down": "volume down", "mute": "volume mute", "unmute": "volume mute",
        "play": "play/pause media", "pause": "play/pause media", "next song": "next track", "next track": "next track",
        "task manager": "ctrl+shift+esc", "settings": "win+i", "file explorer": "win+e", "explorer": "win+e"}
COMPOUND = re.compile(r"\b(and|then|after|but|with|if|و|ثم|بعدين)\b|,", re.I)


def instant(task):
    """Simple one-step commands handled locally. Returns [(tool, args)] or None (= ask the AI)."""
    t = task.strip().rstrip(".!؟?").strip()
    low = re.sub(r"^(please|pls|glide|hey glide|can you|could you)\s+", "", t.lower()).strip()
    if low in ("screenshot", "take a screenshot", "take screenshot", "صور الشاشة"):
        return [("screenshot", {})]
    if low in KEYS:
        return [("key", {"combo": KEYS[low]})]
    m = re.fullmatch(r"scroll (up|down)( a lot)?", low)
    if m:
        return [("scroll", {"direction": m.group(1), "amount": 15 if m.group(2) else 6})]
    m = re.fullmatch(r"(?:search youtube for|youtube search|search on youtube for|play) (.+?)(?: on youtube)?", low)
    if m and (low.startswith(("search youtube", "youtube search", "search on youtube")) or low.endswith("on youtube")):
        return [("open_url", {"url": "https://www.youtube.com/results?search_query=" + urllib.parse.quote(m.group(1))})]
    m = re.fullmatch(r"(?:google|search for|search google for|search|ابحث عن|ابحث) (.+)", low)
    if m and not COMPOUND.search(m.group(1)):
        return [("open_url", {"url": "https://www.google.com/search?q=" + urllib.parse.quote(m.group(1))})]
    if COMPOUND.search(low):
        return None
    m = re.fullmatch(r"(?:open|launch|start|run|go to|visit|take me to|افتح|شغل|روح) (.+)", low)
    if not m:
        return None
    target = re.sub(r"^(the|my)\s+", "", m.group(1)).strip()
    target = re.sub(r"\s+(app|website|site|page)$", "", target)
    if target in SITES:
        return [("open_url", {"url": "https://" + SITES[target]})]
    if re.fullmatch(r"[\w-]+(\.[\w-]+)+(/\S*)?", target):
        return [("open_url", {"url": target})]
    if target in KEYS:
        return [("key", {"combo": KEYS[target]})]
    if len(target.split()) <= 4:
        return [("open_app", {"name": target})]
    return None


# =========================================================================== live mode (Skydive-style)

class LiveUnavailable(Exception):
    pass


class Speaker:
    """Plays the live model's own voice (24 kHz PCM) without blocking."""
    def __init__(self):
        self.q = queue.Queue()
        self.alive = True
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        try:
            with sd.RawOutputStream(samplerate=24000, channels=1, dtype="int16") as out:
                while self.alive:
                    try:
                        chunk = self.q.get(timeout=0.2)
                    except queue.Empty:
                        continue
                    if chunk is None:
                        break
                    SPEAKING["until"] = max(SPEAKING["until"], time.time()) + len(chunk) / 48000 + 0.05
                    out.write(chunk)
        except Exception:
            pass

    def play(self, data):
        self.q.put(data)

    def clear(self):
        try:
            while True:
                self.q.get_nowait()
        except queue.Empty:
            pass
        SPEAKING["until"] = time.time() + 0.3

    def close(self, drain=True):
        if not drain:
            self.clear()
        self.q.put(None)   # the player thread finishes what's queued, then stops


LIVE_EXTRA = """

LIVE SESSION: you see a screen frame plus the element list at the start, and after every batch of actions
the tool response contains "screen_now" (window + elements) and a fresh frame is streamed to you.
Act immediately through tools. Speak only when you must ask the user something or when finishing,
and then in at most one short sentence (it costs time). If the user speaks, their voice IS the task."""


class LiveMixin:
    def _now_text(self, el_text):
        w, h = screen_size()
        return (f"NOW: window \"{foreground_title()}\", screen {w}x{h}, cursor {cursor_grid()}.\n"
                f"ELEMENTS:\n{el_text or '(none readable - use x,y from the frame)'}")

    def run_live(self, task=None, mic=None, log=None):
        """Returns (result, history). Raises LiveUnavailable if nothing was done yet and live can't run."""
        return asyncio.run(self._live(task, mic, log))

    async def _live(self, task, mic, log):
        last = None
        for model in CFG["live_models"]:
            cfg = types.LiveConnectConfig(
                response_modalities=["AUDIO"], tools=gemini_tools(),
                system_instruction=system_prompt() + LIVE_EXTRA,
                output_audio_transcription=types.AudioTranscriptionConfig(),
                input_audio_transcription=types.AudioTranscriptionConfig(),
                realtime_input_config=types.RealtimeInputConfig(
                    automatic_activity_detection=types.AutomaticActivityDetection(disabled=True)),
                context_window_compression=types.ContextWindowCompressionConfig(sliding_window=types.SlidingWindow()))
            started = {"acted": False}
            try:
                async with self.live_client.aio.live.connect(model=model, config=cfg) as s:
                    self.live_model = model
                    return await self._live_session(s, task, mic, log, started)
            except LiveUnavailable:
                raise
            except Exception as e:
                last = e
                if started["acted"]:
                    return f"Error: {str(e)[:150]}", []
                continue
        raise LiveUnavailable(str(last)[:200])

    async def _pump_mic(self, s, mic, speaker_box):
        """Streams every push-to-talk turn into the session. START/None mark when you press Ctrl+Alt+M."""
        talking = False
        while True:
            try:
                item = await asyncio.to_thread(mic.q.get, True, 0.25)
            except queue.Empty:
                continue
            if item == "START":
                if speaker_box.get("sp"):
                    speaker_box["sp"].clear()       # you talk -> it stops talking (user first)
                if not talking:
                    await s.send_realtime_input(activity_start=types.ActivityStart())
                    talking = True
            elif item is None:
                if talking:
                    await s.send_realtime_input(activity_end=types.ActivityEnd())
                    talking = False
            elif talking:
                await s.send_realtime_input(audio=types.Blob(data=item, mime_type="audio/pcm;rate=16000"))

    async def _live_session(self, s, task, mic, log, started):
        speaker = Speaker() if (CFG.get("speak") and not self.dry_run) else None
        speaker_box = {"sp": speaker}
        pump = asyncio.create_task(self._pump_mic(s, mic, speaker_box)) if mic is not None else None
        heard, history = [], []
        prev_calls, repeats, step = None, 0, 0
        self.live_active = True
        try:
            jpeg, el = await asyncio.to_thread(self.observe)
            await s.send_realtime_input(video=types.Blob(data=jpeg, mime_type="image/jpeg"))
            if task:
                await s.send_client_content(turns=types.Content(role="user", parts=[
                    types.Part(text=f"TASK: {task}\n{self._now_text(el)}")]), turn_complete=True)
            else:
                await s.send_client_content(turns=types.Content(role="user", parts=[
                    types.Part(text=f"The user is saying the task out loud now.\n{self._now_text(el)}")]), turn_complete=False)
            t_turn = time.time()
            while step < CFG["max_steps"]:
                calls, spoken, got_any = None, [], False
                try:
                    # waits for the model; while you're still talking (push-to-talk) it just keeps listening
                    async with asyncio.timeout(None if (mic is not None and mic.recording) else 30):
                        async for r in s.receive():
                            if self.stop_flag.is_set():
                                break
                            if r.data:
                                got_any = True
                                if speaker:
                                    speaker.play(r.data)
                            sc = r.server_content
                            if sc:
                                if sc.input_transcription and sc.input_transcription.text:
                                    heard.append(sc.input_transcription.text)
                                    self._ui("status", "You: " + "".join(heard)[-90:])
                                if sc.output_transcription and sc.output_transcription.text:
                                    spoken.append(sc.output_transcription.text)
                                    got_any = True
                                if sc.interrupted and speaker:
                                    speaker.clear()
                            if r.tool_call:
                                calls = r.tool_call.function_calls
                                break
                            if sc and sc.turn_complete:
                                break
                except TimeoutError:
                    return ("".join(spoken).strip() or "Done."), history
                if self.stop_flag.is_set():
                    return "Stopped.", history
                if not calls:
                    if not got_any or (mic is not None and mic.recording):
                        continue          # empty end-of-turn marker, or you're still talking
                    said = "".join(spoken).strip()
                    if said.endswith("?"):
                        self.awaiting_answer = True
                        self._ui("status", said + "   (just answer)", YELLOW)
                        continue          # it asked you something: wait for your answer
                    return (said or "Done."), history
                step += 1
                self.awaiting_answer = False
                think_s = time.time() - t_turn
                if log:
                    log.write(json.dumps({"step": step, "brain": "Live", "model": self.live_model, "think_s": round(think_s, 2),
                                          "heard": "".join(heard)[-300:], "said": "".join(spoken),
                                          "calls": [{"name": c.name, "args": dict(c.args or {})} for c in calls]},
                                         ensure_ascii=False) + "\n")
                    log.flush()
                if self.dry_run:
                    print(f"[Live {self.live_model}  think {think_s:.2f}s] {''.join(spoken)}")
                    for c in calls:
                        print("  ->", c.name, json.dumps(dict(c.args or {}), ensure_ascii=False))
                    return "dry run", history
                sig = [(c.name, dict(c.args or {})) for c in calls]
                repeats = repeats + 1 if sig == prev_calls else 0
                prev_calls = sig
                if repeats >= 2:  # stuck: hand over to the smart (Jev) loop
                    self.live_task_text = task or "".join(heard)
                    raise LiveUnavailable("stuck")
                responses, finished, result = [], False, None
                for c in calls:
                    args = dict(c.args or {})
                    out = await asyncio.to_thread(self.execute, c.name, args)
                    started["acted"] = True
                    history.append(f"{len(history) + 1}. {c.name} {json.dumps(args, ensure_ascii=False)} -> {json.dumps(out, ensure_ascii=False)}")
                    responses.append(types.FunctionResponse(id=c.id, name=c.name, response=out))
                    if c.name == "done":
                        finished, result = True, out.get("summary", "Done.")
                        break
                    if user_took_mouse():
                        return "Stopped - you took over the mouse.", history
                if finished:
                    await s.send_tool_response(function_responses=responses)
                    if speaker:
                        # let it finish speaking: keep playing until a turn ends AFTER new audio arrived
                        heard_audio, t_end = False, time.time()
                        try:
                            async with asyncio.timeout(10):
                                while not heard_audio and time.time() - t_end < 10:
                                    async for r in s.receive():
                                        if r.data:
                                            speaker.play(r.data)
                                            heard_audio = True
                                        if r.server_content and r.server_content.turn_complete:
                                            break
                                    if not heard_audio and time.time() - t_end > 2.5:
                                        break
                        except TimeoutError:
                            pass
                    return result, history
                await asyncio.to_thread(wait_until_still)
                jpeg, el = await asyncio.to_thread(self.observe)
                await s.send_realtime_input(video=types.Blob(data=jpeg, mime_type="image/jpeg"))
                responses[-1].response = {**(responses[-1].response or {}), "screen_now": self._now_text(el)}
                await s.send_tool_response(function_responses=responses)
                t_turn = time.time()
            return f"Gave up after {CFG['max_steps']} steps.", history
        finally:
            self.live_active = False
            self.awaiting_answer = False
            if pump:
                pump.cancel()
            if mic is not None and mic.recording:
                mic.stop()
            if speaker:
                speaker.close(drain=not self.stop_flag.is_set())


# =========================================================================== agent

HARMLESS = {"plan", "read_text", "read_clipboard", "wait_for", "wait", "annotate", "confirm", "ask_user", "done"}      # change nothing on the PC
ONE_BY_ONE = "The user approves every single step. The hand and write_note actions are off: do the task yourself, step by step."
GUIDE_HELP = ("GUIDE MODE: the user does the task and you teach. Each action you give is shown to the user, who does it; then you see the new "
              "screen. Give ONE action per answer, with a clear label. The hand, write_note, folder and save actions are off.")
CHAT_APPS = re.compile(r"whatsapp|telegram|messenger|instagram|discord|slack|teams|gmail|mail\.google|outlook|linkedin|"
                       r"x\.com|twitter|facebook|واتساب", re.I)
SEND_WORDS = re.compile(r"\b(send|post|publish|reply|tweet|submit)\b|إرسال|ارسال|ارسل|نشر", re.I)
RISKY = re.compile(r"\b(send|post|publish|share|delete|remove|pay|buy|purchase|place order|submit|"
                   r"إرسال|ارسال|أرسل|ارسل|نشر|انشر|حذف|احذف|شراء|ادفع)\b", re.I)


class Agent(LiveMixin):
    def __init__(self, ui=None, voice=None, dry_run=False):
        self.ui, self.voice, self.dry_run = ui, voice, dry_run
        self.web, self.web_error = None, None
        self.stop_flag = threading.Event()
        self.busy, self.task_text, self.expect_hands, self.save_lock = False, "", 2, threading.Lock()
        self.elements = []
        self.injecting = 0.0
        self.mode, self.careful, self.step_ok, self.last_result = "act", False, False, None
        self.live_model = None
        self.live_task_text = None
        LAST_MOUSE["travel0"] = REAL["travel"]
        self.live_active = False
        self.awaiting_answer = False
        self.mic = None
        self.worker_active = False      # the v4 step worker is running a task
        self.inbox = queue.Queue()      # things you said/typed while it works (corrections)
        self.plan, self.notes, self.last_read, self.collected = [], {}, None, []
        self.reads, self.hand_log = [], None
        self.approved_until = 0.0
        self.last_request, self.smart_brains, self.clerk, self.learner, self.pool = None, [], None, None, []
        self._fresh_state()
        self.load_ai()
        if not dry_run:
            start_mouse_hook()

    def load_ai(self):
        """Start the AI chosen in the settings. Returns what is wrong, or None."""
        for b in [*self.smart_brains, self.clerk, self.learner, *self.pool]:
            if hasattr(b, "close"):
                b.close()
        self.cooldown = {}              # brain name -> time it may be tried again
        self.smart_brains, self.fast_brains, self.gemini, self.clerk, self.learner, self.pool = [], [], None, None, None, []
        try:
            self.smart_brains, self.fast_brains, self.gemini = make_brains()
            self.clerk = make_ai(plain=CLERK)
        except Exception as e:
            if not self.smart_brains:
                return str(e)
        self.live_client = genai.Client(api_key=models.get_key("google"), http_options={"api_version": "v1beta"}) if self.gemini else None
        return None if self.smart_brains else "No AI is set up yet"

    def _fresh_state(self):
        self.kinds, self.prints, self.sources, self.quotes, self.visited = {}, {}, [], [], []
        self.note_jobs, self.note_log, self.proven = {}, {}, None
        self.folder, self.filled, self.number_doubt, self.team, self.receipt = None, False, False, None, []
        self.contract, self.contract_ready = dict(proof.EMPTY), threading.Event()

    # ------------------------------------------------------------------ contract and proof
    def _read_contract(self, task):
        """Runs beside the work, so it costs no time."""
        ready = self.contract_ready

        def go():
            try:
                got = proof.clean(self.clerk.ask(proof.CONTRACT_HELP + "\n\nREQUEST:\n" + task))
                if ready is self.contract_ready:
                    self.contract = got
            except Exception:
                pass
            ready.set()
        if self.clerk:
            threading.Thread(target=go, daemon=True).start()
        else:
            ready.set()

    def _bind(self, task):
        """Is this a job Glide already knows, with another subject? Returns (steps, contract, skill) or None."""
        cands = [] if PRIVATE.search(task) or not self.clerk else skills.candidates(task)
        if not cands:
            return None
        self._ui("status", "Do I know this one?")
        try:
            return skills.bind(self.clerk.ask(f"{skills.BIND_HELP}\n\n{skills.describe(cands)}\n\nNEW REQUEST:\n{task}"), cands)
        except Exception:
            return None

    def _collect(self, path, kind):
        self.collected.append(path)
        self.kinds[path] = kind
        if self.folder:
            self._fill_folder()

    def _keep_picture(self, img, name, kind):
        """Save a picture only if it is worth having: not empty, not tiny, not a copy of one we have."""
        with self.save_lock:
            why = proof.picture_problem(img, self.prints) if kind == "picture" else \
                proof.picture_problem(img) if min(img.size) >= 120 else None
            if why:
                raise ValueError(f"not saved: {why}")
            path = new_file(name, ".jpg" if kind == "picture" else ".png")
            img.save(path, **({"quality": 93} if kind == "picture" else {}))
            if kind == "picture":
                self.prints[proof.picture_print(img)] = path.name
            return path

    def _fill_folder(self):
        """Everything collected goes into the open folder, one file after the other."""
        import shutil
        for f in self.collected:
            if f.exists() and not (self.folder / f.name).exists() and not proof.same_file(f, self.folder):
                shutil.copy2(f, self.folder / f.name)
                time.sleep(0.12 if self.ui else 0)
        self.filled = True

    def _show_folder(self, folder):
        """The folder on screen, large, with pictures as icons."""
        os.startfile(folder)
        for i in range(40):
            time.sleep(0.15)
            if folder.name.casefold() in foreground_title().casefold():
                break
            h = user32.FindWindowW("CabinetWClass", None)
            if h and i > 8:
                browser.raise_window(h)
        user32.ShowWindow(user32.GetForegroundWindow(), 3)
        time.sleep(0.4)
        if folder.name.casefold() in foreground_title().casefold():
            keyboard.send("ctrl+shift+2")                               # large icons
            time.sleep(0.3)

    def _tidy(self):
        folder = pathlib.Path(CFG.get("downloads_dir") or HOME / "Downloads")
        moves, stay = tidy.plan(folder)
        if not moves:
            return {"ok": True, "note": "Downloads is already tidy: no loose files to sort"}
        old = [d.name for d in folder.iterdir() if d.is_dir()]
        self._show_folder(folder)
        groups = tidy.counts(moves, folder)
        text = ", ".join(f"{n} {k}" for k, n in groups.items())
        if not (self.ui and self.ui.ask("confirm", f"Tidy Downloads? {len(moves)} loose files into folders: {text}. Nothing is deleted and you can undo it.")):
            return {"approved": False}
        seen = {}

        def on_move(n, to):
            k = to.relative_to(folder).parts[0]
            seen[k] = seen.get(k, 0) + 1
            if n % 6 == 0 or n == len(moves):
                self._ui("status", f"{n} of {len(moves)}     " + "   ".join(f"{a} {b}" for a, b in seen.items()))
        moved, skipped, _log = tidy.apply(folder, moves, on_move, self.stop_flag, pace=min(0.04, 16 / len(moves)))
        self.proven = tidy.check(moved, stay, old, folder)
        self._show_folder(folder)
        return {"ok": True, "moved": len(moved), "groups": groups, "left_where_they_were": len(stay) + len(skipped),
                "why": "unfinished downloads, code files, or open in another program", "next": "done: tell the user in one sentence, and that 'undo the tidy' puts it back"}

    def _prove(self, quotes=()):
        """Compare what was promised with what is really there."""
        if self.proven:
            self.receipt = self.proven
            return self.proven
        self.contract_ready.wait(8)
        if self.contract["folder"] and not self.folder and self.collected:
            self.execute("open_folder", {"name": self.contract["folder"]})
        if self.folder:
            self._fill_folder()
        try:
            if browser.is_glide_chrome_foreground(BR):
                self.sources.append(BR.text())
        except Exception:
            pass
        self.quotes += [str(q) for q in (quotes if isinstance(quotes, (list, tuple)) else [quotes])]
        rows = proof.check(self.contract, [(p, self.kinds.get(p, "file")) for p in self.collected], self.folder, self.quotes, self.sources,
                           self.visited)
        self.receipt = rows
        return rows

    def _learn(self, task, trace, secs, template=None):
        """Only proven work gets here. The template for other subjects is made in the background."""
        skills.save(task, trace, secs, self.contract)
        if PRIVATE.search(task) or not self.clerk:
            return
        contract = dict(self.contract)

        def go():
            if not self.learner:               # its own AI: studying an old job must never hold up a new one
                self.learner = make_ai(plain=CLERK, spare=False)
            if template:
                return skills.save_template(task, template)
            q = f"{skills.COMPILE_HELP}\n\nREQUEST:\n{task}\n\nSTEPS:\n{json.dumps(trace, ensure_ascii=False)}\n\nRESULT CONTRACT:\n{json.dumps(contract, ensure_ascii=False)}"
            why = ""
            for _ in range(4):
                got = None
                try:
                    got = self.learner.ask(q + why)
                    skills.save_template(task, skills.make_template(got, task, trace, contract))
                    return
                except Exception as e:                # it sees its own answers and every reason so far, so it gets better each time
                    why += f"\n\nYou answered: {json.dumps(got, ensure_ascii=False)[:1500]}\nRejected: {str(e)[:300]}. Keep what was good and fix this."
                    with open(LOG_DIR / "templates.txt", "a", encoding="utf-8") as f:
                        f.write(f"{time.strftime('%F %T')} {task[:80]!r}: {e}\n")
        self.learning = threading.Thread(target=go, daemon=True)
        self.learning.start()

    def _warm_hands(self, n):
        """Start the helpers' browser and AIs before they are asked for."""
        def one():
            try:
                self.pool.append(ClaudeMaxBrain.for_hand())
            except Exception:
                pass
        for _ in range(n - len(self.pool)):
            threading.Thread(target=one, daemon=True).start()
        threading.Thread(target=hands.prewarm, daemon=True).start()

    def _hand_brain(self):
        try:
            return self.pool.pop()
        except IndexError:
            return make_ai(hand=True)

    def _ui(self, fn_name, *a):
        if self.ui:
            self.ui.call(getattr(self.ui, fn_name), *a)

    def observe(self):
        """Screenshot + element list in parallel."""
        if CFG.get("demo_mode") and self.ui:
            self.ui.call(self.ui.clear, "ring")
            time.sleep(0.05)
        self.web = None
        if CFG.get("browser_mode", True):
            try:
                if browser.is_glide_chrome_foreground(BR):
                    self.web = BR.snapshot()
                    if self.web["url"] not in self.visited:
                        self.visited.append(self.web["url"])
            except Exception as e:
                self.web = None
                self.web_error = str(e)[:120]
        box = {}
        if not self.web:
            th = threading.Thread(target=lambda: box.__setitem__("el", list_elements()))
            th.start()
        jpeg = screenshot_jpeg()
        lines = []
        if self.web:
            # the page's own elements: element N -> the Nth item on the page (clicked through Chrome itself)
            self.elements = [(it["name"], "web:" + it["kind"], *BR.screen_point(it["x"], it["y"])) for it in self.web["items"]]
            w = self.web
            lines.append(f"WEB PAGE: \"{w['title'][:80]}\" {w['url'][:120]}  (scrolled {round(w['scrollY'])} of "
                         f"{round(max(0, w['pageH'] - w['vh']))} px)")
            lines.append("TABS: " + " | ".join(f"{t['title'] or t['url']}" for t in w["tabs"][:8]))
            lines.append("WEB PAGE ELEMENTS:")
            for i, (name, kind, px, py) in enumerate(self.elements, 1):
                gx, gy = to_grid(px, py)
                focus = " (focused)" if self.web["items"][i - 1].get("focused") else ""
                lines.append(f"[{i}] {kind[4:]} \"{name}\" ({gx},{gy}){focus}")
            return jpeg, "\n".join(lines)
        th.join(2.5)
        self.elements = box.get("el", [])
        for i, (name, kind, px, py) in enumerate(self.elements, 1):
            gx, gy = to_grid(px, py)
            lines.append(f"[{i}] {kind} \"{name}\" ({gx},{gy})")
        return jpeg, "\n".join(lines)

    def _web_el(self, a):
        """Page element index if this action targets a web element by number, else None."""
        if not getattr(self, "web", None) or a.get("element") is None:
            return None
        try:
            n = int(a["element"])
        except (TypeError, ValueError):
            return None
        return n - 1 if 1 <= n <= len(self.elements) and self.elements[n - 1][1].startswith("web:") else None

    def think(self, prompt, jpeg, smart=True):
        """smart=True: Jev (decides best model) first. smart=False: fast Gemini first, Jev as backup."""
        last = RuntimeError("No AI is set up yet. Open Settings from the Glide icon next to the clock.")
        brains = list(self.smart_brains if smart else self.fast_brains)
        ready = [b for b in brains if self.cooldown.get(b.name, 0) <= time.time()] or brains
        for b in ready:
            try:
                said, calls = b.step(prompt, jpeg, on_status=lambda s: self._ui("status", s))
                return b, said, calls
            except Exception as e:
                last = e
                if isinstance(e, (Busy, httpx.TimeoutException)):
                    self.cooldown[b.name] = time.time() + 90   # overloaded: skip it for a while
                if isinstance(e, PermissionError) and isinstance(b, RouterBrain):  # bad key: stop trying OpenRouter this session
                    self.smart_brains = [x for x in self.smart_brains if not isinstance(x, RouterBrain)] or [g for g in [self.gemini] if g]
                    self.fast_brains = [x for x in self.fast_brains if not isinstance(x, RouterBrain)] or [g for g in [self.gemini] if g]
                    self._ui("status", "OpenRouter key problem - using Gemini")
                continue
        raise last

    def run_voice(self, mic):
        """Voice task: stream the microphone straight into the live model (no transcription step)."""
        self.busy = True
        self.stop_flag.clear()
        LAST_MOUSE["pos"] = None
        log = open(LOG_DIR / f"{time.strftime('%Y%m%d-%H%M%S')}-voice.jsonl", "w", encoding="utf-8")
        history = []
        self.live_task_text = None
        LAST_MOUSE["travel0"] = REAL["travel"]
        try:
            if CFG.get("live") and self.live_client:
                try:
                    result, history = self.run_live(None, mic, log)
                    return self._finish(result, log, spoken_by_model=True)
                except LiveUnavailable as e:
                    log.write(json.dumps({"live_unavailable": str(e)}) + "\n")
            # fallback: wait for the user to finish, transcribe, run the normal loop
            while mic.recording and not self.stop_flag.is_set():
                time.sleep(0.05)
            text = self.live_task_text or ""
            if not text:
                wav = mic.stop_wav()
                text = self.gemini.transcribe(wav) if wav and self.gemini else ""
        except Exception as e:
            return self._finish(f"Error: {e}", log)
        log.close()
        self.busy = False
        if not text:
            self._ui("status", "Didn't catch that", RED, 3)
            return "Didn't catch that"
        return self.run(text, allow_live=False)

    def _finish(self, result, log, spoken_by_model=False):
        try:
            log.write(json.dumps({"result": result}, ensure_ascii=False) + "\n")
            log.close()
        except Exception:
            pass
        self.busy = False
        self._ui("clear", "ring")
        self._ui("status", result, CREAM, 6)
        if self.voice and not spoken_by_model and not str(result).startswith("Error"):
            self.voice.say(result)
        return result

    def _prompt(self, task, history, el_text, warning, said_now):
        w, h = screen_size()
        older = len(history) - 15
        done = ("\n".join(([f"({older} earlier actions not shown)"] if older > 0 else []) + history[-15:])
                or "(nothing yet)")
        notes = "\n".join(f"- {k}: {clip_view(v, 300)!r} ({len(v)} chars)" for k, v in self.notes.items()) or "(none)"
        parts = [f"TASK: {task}"]
        if said_now:
            parts.append("THE USER JUST SAID (this changes or adds to the task, follow it): " + " / ".join(said_now))
        parts += [f"PLAN:\n" + ("\n".join(self.plan) or "(no plan yet)"), f"NOTES:\n{notes}", f"DONE SO FAR:\n{done}"]
        if self.last_read is not None:
            parts.append(f"READ RESULT (from your last read):\n{clip_view(self.last_read, article=bool(re.search(r"wikipedia\.org|//(www\.)?(anthropic|openai)\.com", (self.web or {}).get("url") or "")))}")
        old = [(k, v) for k, v in self.reads[-4:] if v != self.last_read]
        if old:                 # what was read stays known, so it never has to go back to look again
            parts.append("READ EARLIER (no need to open these again):\n" + "\n".join(f"## {k}\n{v[:900]}" for k, v in old))
        if warning:
            parts.append("WARNING: " + warning)
        parts.append(f"NOW: window \"{foreground_title()}\", screen {w}x{h}, cursor {cursor_grid()}."
                     f"\nELEMENTS:\n{el_text or '(none readable - use x,y from the screenshot)'}")
        return "\n\n".join(parts)

    def _status_plan(self):
        if not self.plan:
            return
        cur = next((s for s in self.plan if s.lstrip().startswith("[>]")), None) or \
            next((s for s in self.plan if not s.lstrip().startswith("[x]")), None)
        if cur:
            n_done = sum(s.lstrip().startswith("[x]") for s in self.plan)
            self._ui("status", f"{n_done}/{len(self.plan)}  " + cur.replace("[>]", "").replace("[ ]", "").strip()[:80])

    def run(self, task, allow_live=True):
        self.busy, self.task_text, self.last_result = True, task, None
        self.mode = "act" if self.dry_run else CFG.get("mode") or "act"
        self.careful = not self.dry_run and (self.mode == "guide" or bool(CFG.get("ask_every")))      # one visible step at a time
        self.stop_flag.clear()
        LAST_MOUSE["pos"] = None
        if not self.dry_run:
            restart_mouse_hook()
        LAST_MOUSE["travel0"] = REAL["travel"]
        self.plan, self.notes, self.last_read, self.collected = [], {}, None, []
        self.reads, self.hand_log = [], None
        self._fresh_state()
        self._ui("receipt", [])
        self._ui("glow", True)
        for b in self.smart_brains:
            if hasattr(b, "new_task"):
                threading.Thread(target=b.new_task, daemon=True).start()
        while not self.inbox.empty():
            self.inbox.get_nowait()
        log = open(LOG_DIR / f"{time.strftime('%Y%m%d-%H%M%S')}.jsonl", "w", encoding="utf-8")
        log.write(json.dumps({"task": task, "v": 4}, ensure_ascii=False) + "\n")
        self._ui("status", f"Glide: {task[:80]}")
        history, result = [], "Stopped."
        t_task = time.time()
        trouble, prev_sig, prev_calls, cost = True, None, None, 0.0
        spoken_live = False
        stuck, warning, idle_plans = 0, "", 0
        recent_labels = []
        recent = []                      # signatures of recent actions (catches A,B,A,B loops too)
        try:
            if self.mode == "preview" and not self._preview(task):
                result = "Nothing was done."
                return result
            quick = instant(task)
            if quick:
                if self.dry_run:
                    print("[instant - no AI]", quick)
                    return quick
                for n, a in quick:
                    out = self.execute(n, a)
                result = "Done." if "error" not in out else "Stopped." if self.stop_flag.is_set() else "Nothing was done." if out.get("approved") is False else f"Error: {out['error']}"
                history.append(f"instant {quick}")
                return result
            if allow_live and CFG.get("live") and self.live_client and not self.careful:
                try:
                    result, history = self.run_live(task, self.mic, log)
                    if self.dry_run:
                        return result
                    spoken_live = True
                    return result
                except LiveUnavailable as e:
                    log.write(json.dumps({"live_unavailable": str(e)}) + "\n")
                    self._ui("status", "Switching to step mode...")
            self.worker_active = True
            trace, learnable, relooks = [], True, 0
            skill, bound, rejected, whole = (skills.get(task) if CFG.get("learn", True) and not self.careful else None), None, 0, False
            self.expect_hands = max(2, web_jobs(task))
            if not self.careful and web_jobs(task) >= 2 or skill and any(s["name"] == "hands" for s in skill["steps"]):
                self._warm_hands(self.expect_hands)
            known = skill and skill["steps"]
            if skill:
                self.contract = skill.get("contract") or self.contract
                self.contract_ready.set()
            elif CFG.get("learn", True) and not self.careful:
                bound = self._bind(task)
                if bound:
                    known, self.contract, _src = bound
                    self.contract_ready.set()
                    log.write(json.dumps({"bound": _src["key"][:80], "steps": known}, ensure_ascii=False) + "\n")
            before_this = None
            if not known and skills.SAME.search(task):
                before_this = self.last_request or skills.last()
            if before_this:                     # no ready skill: at least the AI must know what "the same" means
                task += f"\n(\"The same\" means like this earlier request, but about the new subject, with sites that fit it: {before_this['key'][:1200]})"
                self.task_text = task
            if not self.contract_ready.is_set():
                self._read_contract(task)
            for b in self.smart_brains:
                b.on_action = None if self.careful else self._early_hand
            if known:
                trace, whole = self._replay(known, task, history, log)
                c = self.contract
                if whole and c["pictures"] + c["screenshots"] + c["notes"] and all(ok for _, ok, _ in self._prove()):
                    what = ", ".join(t for t, _, _ in self.receipt)
                    result = (f"تم: {what}" if re.search("[\u0600-\u06ff]", task) else f"Done: {what}.")      # proven: no need to ask the AI
                    if bound:
                        self._learn(task, trace, round(time.time() - t_task, 1), bound[2]["template"])
                    return result
            if self.careful:
                learnable = False
                warning = GUIDE_HELP if self.mode == "guide" else ONE_BY_ONE
            elif before_this and any(s["name"] == "hands" for s in before_this["steps"]):
                self.expect_hands = 4
                self._warm_hands(4)
                warning = "Do the whole job with hand actions, all together, like the earlier request."
            elif not known and web_jobs(task) >= 2:
                warning = (f"This request covers {web_jobs(task)} different websites and nothing has been started yet. Start your answer "
                           "directly with the hand actions (no plan before them), one per website, all together, even if the request numbers "
                           "them or says 'new tab'.")
            elif not known and web_jobs(task) == 1 and not PRIVATE.search(task):
                if COMPARE.search(task):
                    warning = "This needs facts from two or more different pages. Start your answer with one hand action per page, all together."
                elif re.search(WEB_SITES["google"], task, re.I):
                    warning = "Give this to one hand (it is faster with pictures): start your answer with one hand action, then open_folder if asked."
                    self.expect_hands = 1
                if warning:
                    self._warm_hands(self.expect_hands)
            for step in range(1, CFG["max_steps"] + 1):
                if self.stop_flag.is_set():
                    break
                said_now = []
                while not self.inbox.empty():
                    said_now.append(self.inbox.get_nowait())
                if said_now:
                    history.append(f"   USER SAID: {' / '.join(said_now)}")
                    trouble = True
                t0 = time.time()
                before = self._light()            # think while the page finishes; checked again after the answer
                jpeg, el_text = self.observe()
                t_obs = time.time() - t0
                sig = hash((el_text, foreground_title()))
                prompt = self._prompt(task, history, el_text, warning, said_now)
                read_before, self.last_read = self.last_read, None
                brain, said, calls = self.think(prompt, jpeg, smart=trouble or step == 1)
                if self.careful:              # several windows at once cannot be approved or taught step by step
                    calls = [c for c in calls if c[0] not in ("hand", "hands", "write_note")] or [("plan", {"steps": self.plan or ["[>] " + task[:80]]})]
                jobs = [a for n, a in calls if n == "hand"]
                if jobs:                      # all hands start together; what comes after needs their reports, so look again first
                    whole_job = {"jobs": jobs}
                    if any(n == "write_note" for n, _ in calls):
                        whole_job["notes"] = [a for n, a in calls if n == "write_note"]
                    if any(n == "open_folder" for n, _ in calls):
                        whole_job["folder"] = next(a.get("name") for n, a in calls if n == "open_folder")
                    calls = [c for c in calls if c[0] == "plan"][:1] + [("hands", whole_job)]
                if not self.web and el_text:
                    self.sources = self.sources[-40:] + [el_text]          # what stood on the screen counts as a source too
                if self._yield_to_user() and not self.team:     # the screen may have changed: look again before acting
                    cost += getattr(brain, "last_cost", None) or 0
                    self.last_read = read_before
                    history.append("   (paused while the user used the mouse; the screen may have changed)")
                    log.write(json.dumps({"paused": step}) + "\n")
                    continue
                if before and self.web and relooks < 2 and not self.team:
                    after = self._light()
                    if after and not BR.same_page(before, after):    # the page moved on: that answer is out of date
                        relooks += 1
                        self.last_read = read_before
                        log.write(json.dumps({"relook": step}) + "\n")
                        BR.settle(3)
                        continue
                relooks = 0
                cost += getattr(brain, "last_cost", None) or 0
                t_think = time.time() - t0 - t_obs
                log.write(json.dumps({"step": step, "brain": brain.name, "model": getattr(brain, "last_model", None) or getattr(brain, "model", None),
                                      "obs_s": round(t_obs, 2), "think_s": round(t_think, 2), "said": said, "warning": warning,
                                      "calls": [{"name": n, "args": a} for n, a in calls]}, ensure_ascii=False) + "\n")
                log.flush()
                if self.dry_run:
                    print(f"[{brain.name}  look {t_obs:.2f}s  think {t_think:.2f}s  {len(self.elements)} elements] {said}")
                    for n, a in calls:
                        print("  ->", n, json.dumps(a, ensure_ascii=False))
                    return calls
                if not calls:
                    result = said or "Done."
                    break
                # ---- loop breaker: same actions again on an unchanged screen, or the same action over and over
                call_sig = json.dumps([(n, {k: v for k, v in a.items() if k != "label"}) for n, a in calls], sort_keys=True)
                acting = [c for c in calls if c[0] not in ("plan", "read_text", "read_clipboard", "wait_for", "done")]
                repeat_same = call_sig == prev_calls and sig == prev_sig
                names = [str(a.get("label") or "").lower() for n, a in acting if n == "click" and a.get("label")]
                same_label = any(recent_labels.count(x) >= 2 for x in names)
                repeat_many = same_label or any(c[0] not in ("scroll", "wait") for c in acting) and recent.count(call_sig) >= 2
                for b in self.smart_brains:
                    b.hard = bool(repeat_same or repeat_many)      # stuck: next answer from the stronger model
                if repeat_same or repeat_many:
                    stuck += 1
                    if same_label:
                        recent_labels = [x for x in recent_labels if x not in names]
                    if stuck >= 3:
                        result = "I got stuck and stopped so I don't loop. Last step: " + (self.plan and next(
                            (s for s in self.plan if not s.lstrip().startswith("[x]")), "") or call_sig[:80])
                        break
                    warning = ("You are about to repeat " + ", ".join(n for n, _ in calls) + " which you already did "
                               f"{recent.count(call_sig) + 1}x. It is NOT working. Check DONE SO FAR, then do something "
                               "different (wait_for, read_text, a shortcut, scroll, or ask_user).")
                    history.append(f"   (blocked a repeated action: {call_sig[:120]})")
                    trouble, prev_calls, prev_sig = True, call_sig, sig
                    continue          # don't execute the repeat; re-think with the warning
                if not acting and all(c[0] == "plan" for c in calls) and idle_plans >= 1:
                    stuck += 1
                    warning = "You only updated the plan again. Stop planning and ACT on the current step now."
                    trouble, prev_calls, prev_sig = True, call_sig, sig
                    for n, a in calls:
                        self.execute(n, a)
                    idle_plans += 1
                    continue
                careful_note = (GUIDE_HELP if self.mode == "guide" else ONE_BY_ONE) if self.careful else ""
                idle_plans = idle_plans + 1 if (not acting and all(c[0] == "plan" for c in calls)) else 0
                warning = careful_note
                stuck = max(0, stuck - 1) if acting else stuck
                trouble = False
                prev_sig, prev_calls = sig, call_sig
                recent = (recent + [call_sig])[-8:]
                recent_labels = (recent_labels + names)[-6:]
                finished = False
                for n, a in calls:
                    if self.stop_flag.is_set():
                        break
                    if self._yield_to_user():
                        history.append(f"   (paused for the user before {n}; it was NOT done, look again)")
                        break
                    items = self._items()
                    self.hand_log = None
                    out = self.execute(n, a)
                    if n in ("read_text", "read_clipboard") and self.last_read:
                        self.reads.append((str(a.get("save_as") or n), self.last_read))
                        self.sources.append(self.last_read)
                    if self.hand_log:
                        log.write(json.dumps({"hands": self.hand_log, "notes": self.note_log}, ensure_ascii=False) + "\n")
                        log.flush()
                    if "error" in out:
                        trouble = True
                    else:
                        try:
                            s = skills.step(n, a, items, task)
                        except Exception:
                            s = None
                        if s:
                            trace.append(s)
                    if n == "hands" and "error" not in out and (a.get("folder") or a.get("notes")):
                        # the whole job was in one answer: if the proof is complete, there is nothing left to think about
                        self.contract_ready.wait(8)
                        c = self.contract
                        if c["pictures"] + c["screenshots"] + c["notes"] and (c["notes"] or not c["facts"]) and not out["unfinished"]:
                            if all(ok for _, ok, _ in self._prove()):
                                log.write(json.dumps({"proof": [(t, ok) for t, ok, _ in self.receipt], "one_answer": True}, ensure_ascii=False) + "\n")
                                what = ", ".join(t for t, _, _ in self.receipt)
                                finished, result = True, f"تم: {what}" if re.search("[\u0600-\u06ff]", task) else f"Done: {what}."
                                self._learn(task, trace, round(time.time() - t_task, 1))
                                break
                    if n in ("tidy_downloads", "undo_tidy"):
                        learnable = False                   # the files are different every time
                    if n == "ask_user" or out.get("approved") is False:
                        learnable = False           # your answer may differ next time
                    shown = {k: (v if k != "text" else clip_view(v, 160)) for k, v in out.items()}
                    history.append(f"{len(history) + 1}. {n} {json.dumps(a, ensure_ascii=False)[:300]} -> {json.dumps(shown, ensure_ascii=False)[:300]}")
                    if n == "done":
                        rows = self._prove(a.get("quotes") or [])
                        missing = [m for _, ok, m in rows if not ok]
                        log.write(json.dumps({"proof": [(t, ok) for t, ok, _ in rows]}, ensure_ascii=False) + "\n")
                        gives_up = skills.FAILED.search(str(out.get("summary")))
                        if missing and rejected < (1 if gives_up else 2):
                            rejected += 1
                            self._ui("status", "Not finished yet: " + missing[0][:70])
                            history.append("   (NOT accepted as done: " + "; ".join(missing) + ")")
                            warning = ("The result was checked and is not complete: " + "; ".join(missing) + ". Do only what is missing, then done. "
                                       "If it is impossible, say so honestly in done.")
                            trouble, prev_calls = True, None
                            break
                        finished, result = True, out.get("summary", "Done.")
                        if missing and not gives_up:
                            result += " (Not confirmed: " + "; ".join(t for t, ok, _ in rows if not ok) + ")"
                        if learnable and not missing and len(trace) > 1 and CFG.get("learn", True) and not gives_up:
                            self._learn(task, trace, round(time.time() - t_task, 1), bound and whole and bound[2]["template"])
                        break
                    if out.get("approved") is False:
                        history.append("   (user declined - do not do it)")
                if finished or self.stop_flag.is_set():
                    break
                if said:
                    history.append(f"   note: {said[:200]}")
                self._status_plan()
                if acting and not (self.web and browser.is_glide_chrome_foreground(BR)):
                    wait_until_still()
            else:
                result = f"Gave up after {CFG['max_steps']} steps."
        except Exception as e:
            result = f"Error: {e}"
        finally:
            self.worker_active = False
            if not PRIVATE.search(task) and not self.stop_flag.is_set() and "trace" in locals() and trace:
                self.last_request = {"key": task.split("\n(\"The same\"")[0], "steps": trace}       # what "the same" points to, proven or not
            for b in self.smart_brains:
                b.on_action = None
            if self.team:                                 # stopped in the middle
                self.stop_flag.set()
                self.team.close()
                self.team = None
                self._ui("hands_clear")
            while self.pool:
                self.pool.pop().close()
            if self.receipt:
                self._ui("receipt", [(t, ok) for t, ok, _ in self.receipt])
            log.write(json.dumps({"result": result, "secs": round(time.time() - t_task, 1), "cost_usd": round(cost, 5),
                                  "plan": self.plan}, ensure_ascii=False) + "\n")
            log.close()
            self.last_result = result
            self.busy = False
            self._ui("glow", False)
            self._ui("clear", "ring")
            self._ui("status", result, CREAM, 6)
            if self.voice and not spoken_live and not str(result).startswith("Error"):
                self.voice.say(result)
        return result

    def _review(self, label):
        """Skydive-style pause before send/post/delete: a few seconds to cancel with Esc twice."""
        if self.dry_run or self.step_ok or time.time() < self.approved_until or not self.ui:
            return True
        secs = float(CFG.get("review_seconds", 3))
        t_end = time.time() + secs
        while time.time() < t_end:
            if self.stop_flag.is_set():
                return False
            self._ui("status", f"About to: {label[:50]}  ({t_end - time.time():.0f}s)  Esc Esc = cancel", RED)
            time.sleep(0.1)
        return True

    def _yield_to_user(self):
        """Pause while the user moves the mouse, continue when they stop. True = we paused (look again)."""
        if self.mode == "guide" or not user_is_moving():        # in guide mode the mouse is yours
            return False
        self._ui("status", "Paused - you have the mouse. I'll continue when you stop.", CREAM)
        while user_is_moving() and not self.stop_flag.is_set():
            time.sleep(0.1)
        if self.web and not self.stop_flag.is_set() and not browser.is_glide_chrome_foreground(BR):
            browser.front_window(BR)
        self._status_plan()
        return True

    def _team(self, expect):
        """The running team of hands, or a new one."""
        import types as _t
        if self.team:
            return self.team
        r = wt.RECT()
        user32.SystemParametersInfoW(0x30, 0, ctypes.byref(r), 0)          # the screen without the taskbar
        area = (r.left, r.top, r.right - r.left, r.bottom - r.top)

        def save_image(data, name, kind):
            return self._keep_picture(Image.open(io.BytesIO(data)).convert("RGB"), name, "picture" if kind == "save_picture" else "screenshot")

        ctx = _t.SimpleNamespace(
            ui=self._ui, stop=self.stop_flag, save_image=save_image, flight=FLIGHT_S if self.ui else 0,
            task=self.task_text, scale=max(1.0, round(area[2] / (2 if expect > 1 else 1) / 1500 * 4) / 4),
            make_brain=self._hand_brain,
            backup=next((b for b in self.smart_brains if isinstance(b, FreeBrain)), None))
        self.team = hands.Team(ctx, area, expect)
        return self.team

    def _early_hand(self, name, args):
        """Called while the AI is still writing: a finished hand job starts right away."""
        if name == "write_note" and self.team and self.busy and not self.stop_flag.is_set():
            return self._start_note(args)
        if name == "hand" and self.busy and not self.stop_flag.is_set() and not self.dry_run:
            self._team(self.expect_hands).add(args)
            self._ui("status", f"{len(self.team.members)} hand{'s' * (len(self.team.members) > 1)} working")

    def _start_note(self, spec):
        """A note waits only for the hands it needs, then writes itself."""
        key = str(spec.get("name"))
        if key in self.note_jobs:
            return
        team, box = self.team, {}
        # hands named later in the same answer are already in the team: the AI writes all hands first
        need = {proof.norm(n) for n in (spec.get("needs") or [])}

        def go():
            try:
                box["t0"] = time.time()
                team.sealed.wait(25)                                   # every hand of this answer is known now
                members = [t for t in team.members if proof.norm(t.label) in need] or list(team.members)
                for t in members:
                    while t.is_alive():
                        t.join(0.1)
                if self.stop_flag.is_set():
                    return
                box["ready"] = time.time()
                facts = "\n\n".join(f"### {t.label}\n{t.result[:2500]}\nexact words from the page: {json.dumps(t.quotes, ensure_ascii=False)[:1500]}" for t in members)
                sources, why = [x for t in members for x in t.sources + [t.result]] + [self.task_text], ""
                writer = self.clerk or make_ai(plain=CLERK, spare=False)
                for _ in range(2):
                    text = str(writer.ask(f"Write a text file for this request: {self.task_text[:1500]}\n\nWHAT TO WRITE: {spec.get('instructions')}\n\n"
                                          + (f"LANGUAGE OF THE TEXT: {self.contract['note_language']}\n\n" if self.contract.get("note_language") else "") +
                                          f"Use only these facts, never your memory. If something is missing, say so in the text.\n{facts}{why}\n\n"
                                          'Answer: {"text": "the whole text of the file"}')["text"])
                    odd = proof.loose_numbers(text, sources)
                    lang = self.contract.get("note_language")
                    if not proof.right_language(text, lang):
                        why = f"\n\nYour last text was not in {lang}. Write it in {lang}; only names stay as they are."
                        continue
                    if not odd:
                        break
                    why = f"\n\nYour last text had numbers that are not in the facts: {', '.join(odd[:8])}. Correct them."
                path = new_file(key, ".txt")
                path.write_text(text, encoding="utf-8-sig")
                box["path"], box["done"] = path, time.time()
                self._ui("status", f"Written: {path.stem}")
            except Exception as e:
                box["error"] = str(e)[:160]
        box["thread"] = threading.Thread(target=go, daemon=True)
        self.note_jobs[key] = box
        box["thread"].start()

    def _hands(self, jobs, notes=(), folder=None):
        """Several web jobs at once, and everything that depends on them. Their answers become the READ RESULT."""
        t0 = time.time()
        team = self._team(len(jobs))
        for j in jobs:
            if isinstance(j, dict):
                team.add(j)
        if not team.members:
            self.team = None
            return {"error": "jobs is empty"}
        self._ui("status", f"{len(team.members)} hand{'s' * (len(team.members) > 1)} working")
        for n in notes:
            self._start_note(n)
        team.sealed.set()
        try:
            members = team.wait()
            for t in members:
                for p, kind in t.saved_kinds:
                    self._collect(p, kind)
                self.notes[t.label] = t.result
                self.sources += t.sources
                self.quotes += t.quotes
                self.visited += t.visited
            if self.ui:
                time.sleep(0.4)
        finally:
            self.team = None
            team.close()
            self._ui("hands_clear")
        team = members
        written = []
        for key, box in self.note_jobs.items():
            while box["thread"].is_alive() and not self.stop_flag.is_set():
                box["thread"].join(0.1)
            if box.get("path"):
                self._collect(box["path"], "note")
                written.append(box["path"].name)
        self.note_log = {k: {"waited_for_hands_s": round(b.get("ready", 0) - t0, 1), "written_s": round(b.get("done", 0) - t0, 1), "error": b.get("error")}
                         for k, b in self.note_jobs.items()}
        self.note_jobs = {}
        if folder and not self.stop_flag.is_set():
            self.execute("open_folder", {"name": folder})
        text = "\n\n".join(f"### {t.label} ({'done' if t.ok else 'NOT finished'})\n{t.result[:1800]}"
                           + ("\nchecked words from the page: " + json.dumps(t.quotes, ensure_ascii=False)[:900] if t.quotes else "") for t in team)
        self.last_read = text
        self.reads.append(("hands", text))
        self.hand_log = [{"hand": t.label, "ok": t.ok, "secs": t.secs, "ai": t.ai_calls, "learned_steps": t.replayed,
                          "saved": [p.name for p in t.saved], "result": t.result[:400], "steps": t.history} for t in team]
        if self.stop_flag.is_set():
            return {"error": "stopped"}
        if not any(t.ok for t in team):
            return {"error": "no hand finished: " + text[:200]}
        return {"ok": True, "secs": round(time.time() - t0, 1), "collected": len(self.collected),
                "notes_written": written, "folder": self.folder and self.folder.name, "results": "in READ RESULT", "unfinished": [t.label for t in team if not t.ok]}

    # ------------------------------------------------------------------ muscle memory
    def _items(self):
        return [(e[0], e[1]) for e in self.elements]

    def _replay(self, steps, task, history, log):
        """Do the learned steps without the AI. Returns (steps done, all of them done?)."""
        done, whole = [], False
        self._ui("status", "I know how to do this")
        for s in steps:
            if self.stop_flag.is_set():
                break
            if self._yield_to_user():
                history.append("   (paused for the user; the screen may have changed)")
            name, a = s["name"], dict(s["args"])
            if name == "done":
                continue
            if "target" in s:
                end, n = time.time() + 5, None
                while n is None and time.time() < end and not self.stop_flag.is_set():
                    self.observe()
                    n = skills.find(self._items(), s["target"])
                    if n is None:
                        time.sleep(0.2)
                if n is None:
                    history.append(f"   (learned step {name} {s['target']['name']!r}: not on the screen now. Continue the task yourself)")
                    break
                a["element"] = n + 1
            if s.get("fresh"):
                reads = "\n\n".join(f"## {k}\n{v[:3000]}" for k, v in self.reads[-4:])
                try:
                    _b, _s, calls = self.think(
                        f"TASK: {task}\n\nYou are repeating a task you know. Do ONLY ONE action now: {name}, with fresh content from the "
                        f"new READ RESULT.\nIts form: {skills.shape(s)}\n\n"
                        f"READ RESULT:\n{reads}", screenshot_jpeg())
                    a = next(c[1] for c in calls if c[0] == name)
                except Exception:
                    history.append(f"   (learned steps stopped before {name}. Continue the task yourself)")
                    break
            self.hand_log = None
            out = self.execute(name, a)
            if name in ("read_text", "read_clipboard") and self.last_read:
                self.reads.append((str(a.get("save_as") or name), self.last_read))
            if self.hand_log:
                log.write(json.dumps({"hands": self.hand_log}, ensure_ascii=False) + "\n")
            history.append(f"{len(history) + 1}. {name} {json.dumps(a, ensure_ascii=False)[:300]} -> {json.dumps(out, ensure_ascii=False)[:300]}")
            log.write(json.dumps({"learned": name, "ok": "error" not in out}, ensure_ascii=False) + "\n")
            log.flush()
            if "error" in out or out.get("approved") is False:
                break
            done.append(s)
        else:
            whole = not self.stop_flag.is_set()
        return done, whole

    def _send_blocked(self, name, a):
        """Nothing is sent from a chat or mail app without your yes. Returns an error dict or None."""
        where = (foreground_title() + " " + ((self.web or {}).get("url") or "")).lower()
        if not CHAT_APPS.search(where):
            return None
        label = str(a.get("label") or "")
        if name == "click" and a.get("element"):
            try:
                label += " " + self.elements[int(a["element"]) - 1][0]
            except Exception:
                pass
        sends = ((name == "key" and re.search(r"enter|return", str(a.get("combo", "")), re.I))
                 or (name == "type_text" and (a.get("press_enter") or "\n" in str(a.get("text") or "")))
                 or (name == "click" and SEND_WORDS.search(label)))
        if not sends or self.step_ok or time.time() < self.approved_until:
            return None
        if self.web and name != "click":
            try:                                # Enter in a search box only searches
                if BR.eval("(() => { const e = document.activeElement; return !!e && /search|بحث/i.test("
                           "(e.getAttribute('aria-label')||'') + (e.getAttribute('placeholder')||'') + (e.type||'')); })()"):
                    return None
            except Exception:
                pass
        if not self.web and name != "click":
            try:
                if re.search(r"search|بحث", _uia()[0].GetFocusedElement().CurrentName or "", re.I):
                    return None
            except Exception:
                pass
        if self.execute("confirm", {"action": "send this message now"}).get("approved"):
            return None
        return {"error": "not sent: the user did not approve. Do not try again; finish with done."}

    def _wait_page(self, timeout=10):
        """After opening a URL: wait for the page to finish loading (Glide's Chrome only)."""
        BR.settle(min(timeout, 7))

    def _light(self):
        """State of the page in Glide's Chrome, or None when another window is in front."""
        try:
            return BR.light() if self.web and browser.is_glide_chrome_foreground(BR) else None
        except Exception:
            return None

    def _wait_for(self, until, text, timeout):
        timeout = min(180, max(1, float(timeout or 30)))
        t0, prev, still_since = time.time(), None, None
        needle = (text or "").casefold().strip()
        if until in ("appears", "gone") and not needle:
            until = "stable"
        self._ui("status", f"Waiting ({until}{': ' + text[:30] if needle else ''})...")
        time.sleep(0.4)
        web = bool(self.web) and browser.is_glide_chrome_foreground(BR)
        try:
            chat = web and re.search(r"chatgpt|claude\.ai|gemini\.google|copilot|perplexity|grok", BR.light()[0])
        except Exception:
            chat = True
        if web and until == "stable" and not chat:         # a normal page: ready when calm. AI chats: when the answer stops growing
            BR.settle(min(timeout, 8))
            return {"ok": True, "waited_s": round(time.time() - t0, 1)}
        while time.time() - t0 < timeout:
            if self.stop_flag.is_set():
                return {"error": "stopped"}
            if web:
                # read the page itself: an AI reply is finished when its text stops growing for 2.5 s
                try:
                    if until == "stable":
                        cur = BR.page_signature()
                        if cur == prev:
                            still_since = still_since or time.time()
                            if time.time() - still_since >= 2.5:
                                return {"ok": True, "waited_s": round(time.time() - t0, 1)}
                        else:
                            still_since = None
                        prev = cur
                        time.sleep(0.4)
                    else:
                        found = needle in BR.text().casefold()
                        if found == (until == "appears"):
                            return {"ok": True, "waited_s": round(time.time() - t0, 1)}
                        time.sleep(0.5)
                    continue
                except Exception:
                    web = False     # page went away: fall back to watching the screen
            if until == "stable":
                cur = screen_sig()
                if prev is not None and np.abs(cur - prev).mean() < 0.6:
                    still_since = still_since or time.time()
                    if time.time() - still_since >= 1.6:
                        return {"ok": True, "waited_s": round(time.time() - t0, 1)}
                else:
                    still_since = None
                prev = cur
                time.sleep(0.3)
            else:
                found = needle in window_text().casefold()
                if found == (until == "appears"):
                    return {"ok": True, "waited_s": round(time.time() - t0, 1)}
                time.sleep(0.6)
        return {"ok": False, "timeout": True, "waited_s": round(time.time() - t0, 1)}

    def _point(self, a):
        el = a.get("element")
        if el is not None:
            try:
                el = int(el)
                if 1 <= el <= len(self.elements):
                    _, _, px, py = self.elements[el - 1]
                    return px, py
            except (TypeError, ValueError):
                pass
        if "x" in a and "y" in a:
            return to_px(a["x"], a["y"])
        raise ValueError("need an element number or x,y")

    def _preview(self, task):
        """Show what Glide would do first. True = the user says: do it."""
        if instant(task):
            calls = instant(task)
        else:
            jpeg, el = self.observe()
            _b, _s, calls = self.think(self._prompt(task, [], el, "Answer with every action you can predict. This is only shown to the user first.", []), jpeg)
        rows = [self._in_words(n, a) for n, a in calls if n not in ("plan", "done", "wait", "wait_for")][:9]
        plan = next((a.get("steps") for n, a in calls if n == "plan"), None)
        if not rows and isinstance(plan, list):
            rows = [re.sub(r"\[.\]\s*", "", str(x))[:90] for x in plan[:9]]
        if self.stop_flag.is_set() or not self.ui:
            return False
        return bool(self._ask_back("confirm", "I would start like this:\n\n" + "\n".join(f"{i}. {r}" for i, r in enumerate(rows, 1)) + "\n\nDo it now?"))

    def _in_words(self, name, a):
        what = str(a.get("label") or "")
        if a.get("element") and not what:
            try:
                what = self.elements[int(a["element"]) - 1][0]
            except Exception:
                pass
        text = a.get("text") or (f"the text saved as {a['from_note']!r}" if a.get("from_note") else "")
        words = {"click": f"Click {what!r}" if what else "Click the marked place", "hover": f"Point at {what or 'the marked place'}",
                 "type_text": f"Type: {text}" + ("  then press Enter" if a.get("press_enter") else ""), "key": f"Press {a.get('combo')}",
                 "scroll": f"Scroll {a.get('direction')}", "open_app": f"Open {a.get('name')}", "open_url": f"Open {a.get('url')}",
                 "drag": "Drag to the marked place", "hand": f"New window, {a.get('name')}: {a.get('goal')}", "write_note": f"Write a note: {a.get('name')}",
                 "open_folder": f"Put everything in the folder {a.get('name')!r}", "switch_tab": f"Go to the tab {a.get('match')!r}",
                 "tidy_downloads": "Sort the Downloads folder", "undo_tidy": "Put the Downloads folder back", "save_picture": "Save this picture",
                 "screenshot": "Take a screenshot", "save_note": f"Save a note: {a.get('name')}", "remember": f"Remember: {a.get('fact')}"}
        return re.sub(r"\s*\n\s*", " / ", str(words.get(name) or f"{name} {json.dumps(a, ensure_ascii=False)}"))[:300]

    def _ask_back(self, mode, text):
        """Ask, then give the keyboard back to the window you were in."""
        hwnd = user32.GetForegroundWindow()
        got = self.ui.ask(mode, text)
        user32.SetForegroundWindow(hwnd)
        time.sleep(0.15)
        return got

    def _show_step(self, name, a):
        """Guide mode: point at the step and wait until the user has done it."""
        if name not in ("click", "hover", "drag", "scroll", "type_text", "key", "open_app", "open_url"):
            return {"error": f"guide mode: {name} is not possible. Show the user how to do it with click, type_text, key or open_app"}
        if name == "type_text" and a.get("from_note"):
            a = {**a, "text": self.notes.get(a["from_note"], "")}
        words, spot = self._in_words(name, a), None
        if name in ("click", "hover", "drag"):
            spot = to_px(a["x2"], a["y2"]) if name == "drag" else self._point(a)
            self._ui("ring", *spot, str(a.get("label") or ""))
        self._ui("question", words, "Your turn. Press the right Ctrl key when you are done.      Esc Esc = stop")
        if self.voice:
            self.voice.say(words[:120])
        end, near, pt = time.time() + 300, 60 * max(1.0, screen_size()[1] / 1080), wt.POINT()
        try:
            while user32.GetAsyncKeyState(0xA3) & 0x8000 and time.time() < end:
                time.sleep(0.02)
            while time.time() < end and not self.stop_flag.wait(0.015):
                if user32.GetAsyncKeyState(0xA3) & 0x8000:
                    return {"ok": True, "done_by": "the user"}
                if name == "click" and user32.GetAsyncKeyState(1) & 0x8000:
                    user32.GetCursorPos(ctypes.byref(pt))
                    if abs(pt.x - spot[0]) < near and abs(pt.y - spot[1]) < near:
                        time.sleep(0.5)
                        return {"ok": True, "done_by": "the user"}
            return {"error": "the user stopped" if self.stop_flag.is_set() else "the user has not done this yet"}
        finally:
            self._ui("question", "", "")
            self._ui("clear", "ring")

    def execute(self, name, a):
        """Every action goes through here: first the mode you chose, then the action itself."""
        if name in HARMLESS or not self.careful:
            return self._do(name, a)
        if not self.ui:
            return {"error": "nobody is here to approve this step"}
        try:
            if self.mode == "guide":
                return self._show_step(name, a)
            if name in ("click", "hover"):
                self._ui("ring", *self._point(a), str(a.get("label") or ""))
            where = foreground_title()[:80]
            if not self._ask_back("confirm", self._in_words(name, a) + (f"\n\nin: {where}" if where not in ("", "tk", "Glide") else "")):
                return {"error": "the user said no to this step. Try another way or finish with done", "approved": False}
            self.step_ok = True
            return self._do(name, a)
        except Exception as e:
            return {"error": str(e)[:200]}
        finally:
            self.step_ok = False

    def _do(self, name, a):
        try:
            blocked = self._send_blocked(name, a)
            if blocked:
                return blocked
            if name == "click":
                px, py = self._point(a)
                label = a.get("label", "")
                if not label and a.get("element"):
                    try:
                        label = self.elements[int(a["element"]) - 1][0]
                    except Exception:
                        pass
                self._ui("ring", px, py, label)
                self._ui("status", f"Click: {label}")
                if RISKY.search(label or "") and not self._review(label):
                    return {"error": "cancelled by the user - do not do it"}
                if self.ui:
                    time.sleep(FLIGHT_S)          # let the companion land before the click
                web = self._web_el(a)
                if web is not None:
                    BR.click(web, int(a.get("clicks", 1) or 1), a.get("button", "left"))
                    return {"ok": True, "via": "page"}
                time.sleep(0.12)
                mouse_click(px, py, a.get("button", "left"), a.get("clicks", 1))
            elif name == "plan":
                steps = a.get("steps") or []
                if isinstance(steps, str):
                    steps = [s for s in steps.split("\n") if s.strip()]
                self.plan = [str(s)[:160] for s in steps][:20]
                # some models write the mark at the end: "Open X [x]" -> "[x] Open X"
                self.plan = [re.sub(r"^(.*\S)\s*(\[[x> ]\])\s*$", r"\2 \1", s) if not s.lstrip().startswith("[") else s for s in self.plan]
                self._status_plan()
            elif name == "read_text":
                self._ui("status", "Reading...")
                web = self._web_el(a)
                if web is not None or (self.web and not a.get("element") and "x" not in a):
                    text = BR.text(web)
                elif a.get("element"):
                    px, py = self._point(a)
                    text = text_at(px, py)
                else:
                    text = window_text()
                self.last_read = text
                if a.get("save_as"):
                    self.notes[str(a["save_as"])] = text
                return {"chars": len(text), "saved_as": a.get("save_as"), "text": text[:400]}
            elif name == "read_clipboard":
                time.sleep(0.15)
                text = _clip_get() or ""
                self.last_read = text
                if a.get("save_as"):
                    self.notes[str(a["save_as"])] = text
                return {"chars": len(text), "saved_as": a.get("save_as"), "text": text[:400]}
            elif name == "wait_for":
                return self._wait_for(a.get("until", "stable"), a.get("text", ""), a.get("timeout", 30))
            elif name == "hover":
                px, py = self._point(a)
                self._ui("ring", px, py)
                web = self._web_el(a)
                if web is not None:
                    BR.hover(web)
                else:
                    mouse_move(px, py)
            elif name == "drag":
                p1, p2 = to_px(a["x1"], a["y1"]), to_px(a["x2"], a["y2"])
                self._ui("ring", *p2, "drag")
                mouse_drag(p1, p2)
            elif name == "type_text":
                text = a.get("text") or ""
                if a.get("from_note"):
                    if a["from_note"] not in self.notes:
                        return {"error": f"no note named {a['from_note']!r}; notes: {list(self.notes)}"}
                    text = self.notes[a["from_note"]]
                if not text:
                    return {"error": "nothing to type"}
                self._ui("status", f"Typing: {text[:50]}")
                if self.web and BR.focused_editable():
                    BR.insert_text(text)            # straight into the page: any language, no clipboard
                    if a.get("press_enter"):
                        time.sleep(0.05)
                        BR.press_enter()
                    return {"ok": True, "via": "page"}
                type_fast(text)
                if a.get("press_enter"):
                    time.sleep(0.05)
                    keyboard.send("enter")
            elif name == "key":
                self._ui("status", f"Key: {a['combo']}")
                self.injecting = time.time()
                keyboard.send(a["combo"])
                time.sleep(0.15)              # let the app react, or the first letter typed next gets lost
            elif name == "scroll":
                px, py = self._point(a) if ("element" in a or "x" in a) else (screen_size()[0] // 2, screen_size()[1] // 2)
                self._ui("ring", px, py, f"scroll {a['direction']}")
                if self.web and "x" not in a:
                    BR.scroll(self._web_el(a), a["direction"], a.get("amount", 5))
                    return {"ok": True, "via": "page"}
                mouse_scroll(px, py, a["direction"], a.get("amount", 5))
            elif name == "open_app":
                self._ui("status", f"Opening {a['name']}")
                keyboard.send("win")
                time.sleep(0.5)
                type_fast(a["name"])
                time.sleep(0.8)
                front = user32.GetForegroundWindow()
                keyboard.send("enter")
                t_open = time.time()
                while time.time() - t_open < 4 and not (foreground_title() and user32.GetForegroundWindow() != front):
                    time.sleep(0.05)
                wait_until_still(max_s=1.0)
            elif name == "open_url":
                self._ui("status", f"Opening {a['url']}")
                if "whatsapp" in a["url"].lower():     # you are logged in to WhatsApp in your own browser
                    tab = use_my_browser("whatsapp")
                    if tab:
                        return {"ok": True, "tab": tab, "note": "opened in the user's own browser, already logged in"}
                if CFG.get("browser_mode", True):
                    BR.open(a["url"], bool(a.get("new_tab")))
                    self._wait_page()
                else:
                    os.startfile(a["url"] if "://" in a["url"] else "https://" + a["url"])
                    time.sleep(1.0)
            elif name == "screenshot":
                self._ui("clear")
                time.sleep(0.15)
                path = take_screenshot()
                self._collect(path, "screenshot")
                self._ui("status", "Screenshot taken")
                return {"ok": True, "on_clipboard": True, "file": str(path)}
            elif name == "tidy_downloads":
                return self._tidy()
            elif name == "undo_tidy":
                folder = pathlib.Path(CFG.get("downloads_dir") or HOME / "Downloads")
                back, bad = tidy.undo(folder)
                self._show_folder(folder)
                self.proven = [(f"{back} files put back", bool(back) and not bad, "not put back: " + ", ".join(bad[:5]))]
                return {"ok": True, "put_back": back} if back and not bad else {"error": f"put back {back}, problems: {', '.join(bad[:5])}"}
            elif name == "hands":
                return self._hands(a.get("jobs") or [], a.get("notes") or [], a.get("folder"))
            elif name == "save_picture":
                if not self.web:
                    return {"error": "save_picture works on pages in Glide's Chrome (open_url)"}
                data = BR.picture(self._web_el(a))
                img = Image.open(io.BytesIO(data)).convert("RGB")
                path = self._keep_picture(img, a.get("name") or "picture", "picture")
                self._collect(path, "picture")
                self._ui("status", f"Collected {len(self.collected)}: {path.stem}")
                return {"ok": True, "file": path.name, "size": f"{img.width}x{img.height}", "collected": len(self.collected)}
            elif name == "save_note":
                odd = proof.loose_numbers(a["text"], [*self.sources, self.task_text])
                if odd and not self.number_doubt:
                    self.number_doubt = True
                    return {"error": f"not saved: these numbers are in nothing you read: {', '.join(odd[:8])}. Correct them, or save again if you "
                                     "calculated or rounded them yourself"}
                lang = self.contract.get("note_language")
                if not proof.right_language(a["text"], lang) and self.contract["notes"]:
                    return {"error": f"not saved: the user wants this text in {lang}. Write it in {lang} (names may stay as they are)"}
                stem = safe_name(a["name"], "note").casefold()
                path = next((p for p in self.collected if self.kinds.get(p) == "note" and p.stem.casefold() == stem), None)
                if path:                                   # a correction replaces the note of this task, also in the folder
                    path.write_text(a["text"], encoding="utf-8-sig")
                    if self.folder and (self.folder / path.name).exists():
                        (self.folder / path.name).write_text(a["text"], encoding="utf-8-sig")
                    return {"ok": True, "replaced": path.name}
                path = new_file(a["name"], ".txt")
                path.write_text(a["text"], encoding="utf-8-sig")
                self._collect(path, "note")
                self._ui("status", f"Collected {len(self.collected)}: {path.stem}")
                return {"ok": True, "file": path.name, "collected": len(self.collected)}
            elif name == "open_folder":
                desk = HOME / "OneDrive" / "Desktop"
                folder = (desk if desk.is_dir() else HOME / "Desktop") / safe_name(a["name"], "Glide")
                folder.mkdir(exist_ok=True)
                os.startfile(folder)
                for _ in range(40):
                    time.sleep(0.15)
                    if folder.name.casefold() in foreground_title().casefold():
                        break
                    h = user32.FindWindowW("CabinetWClass", None)
                    if h and _ > 8:
                        browser.raise_window(h)
                else:
                    return {"error": "the folder window did not come to the front"}
                user32.ShowWindow(user32.GetForegroundWindow(), 3)      # maximized
                time.sleep(0.5)
                keyboard.send("ctrl+shift+1")                           # extra large icons
                time.sleep(0.3)
                self.folder = folder
                self._fill_folder()
                return {"ok": True, "folder": folder.name, "already_inside": [f.name for f in self.collected]}
            elif name == "copy_files" and self.filled and (a.get("collected") or all(
                    any(pathlib.Path(str(n)).stem.casefold() == f.stem.casefold() for f in self.collected) for n in a.get("files") or [""])):
                return {"ok": True, "note": "everything is already in the folder"}
            elif name == "key" and self.filled and str(a.get("combo")).lower().replace(" ", "") == "ctrl+v" and \
                    self.folder.name.casefold() in foreground_title().casefold():
                return {"ok": True, "note": "everything is already in the folder"}
            elif name == "copy_files":
                got = copy_files(a.get("files") or [], a.get("latest"), self.collected if a.get("collected") else None)
                return {"ok": True, "on_clipboard": got, "next": "click the message box, key ctrl+v"}
            elif name == "switch_tab":
                tab = use_my_browser(a["match"]) if "whatsapp" in a["match"].lower() else None
                if not tab:
                    try:
                        tab = BR.switch_tab(a["match"])
                    except LookupError:
                        tab = use_my_browser(a["match"])
                        if not tab:
                            raise
                return {"ok": True, "tab": tab}
            elif name == "wait":
                secs = min(10, max(0.2, float(a.get("seconds", 1))))
                if browser.is_glide_chrome_foreground(BR):
                    if BR.playing():
                        self.stop_flag.wait(secs)          # let the video play
                    else:
                        BR.settle(secs)
                elif not self.stop_flag.wait(min(secs, 0.4)):
                    wait_until_still(max_s=max(0.2, secs - 0.4))
            elif name == "annotate":
                px, py = self._point(a)
                self._ui("ring", px, py, a["note"], YELLOW, f"note{px}_{py}")
            elif name == "confirm":
                if not self.ui:
                    return {"approved": False}
                if self.voice:
                    self.voice.say("Should I " + a["action"] + "?")
                ok = bool(self.ui.ask("confirm", a["action"][:400]))
                if ok:
                    self.approved_until = time.time() + 30   # you just approved: no second pause
                return {"approved": ok}
            elif name == "ask_user":
                if not self.ui:
                    return {"answer": ""}
                if self.voice:
                    self.voice.say(a["question"])
                return {"answer": self.ui.ask("ask", a["question"][:600]) or ""}
            elif name == "remember":
                with open(MEMORY_FILE, "a", encoding="utf-8") as f:
                    f.write(f"- {a['fact'].strip()}\n")
            elif name == "done":
                return {"summary": a.get("summary", "Done.")}
            else:
                return {"error": f"unknown tool {name}"}
            return {"ok": True}
        except Exception as e:
            return {"error": str(e)[:200]}


# =========================================================================== voice input

class Mic:
    RATE = 16000

    def __init__(self):
        self.frames, self.stream = [], None
        self.q = queue.Queue()      # "START", audio chunks, None (= you finished speaking)
        self.recording = False

    def _cb(self, d, *_):
        self.frames.append(d.copy())
        self.q.put(d.tobytes())

    def start(self):
        self.frames = []
        self.q.put("START")
        self.stream = sd.InputStream(samplerate=self.RATE, channels=1, dtype="int16", blocksize=1600, callback=self._cb)
        self.stream.start()
        self.recording = True

    def stop(self):
        if self.stream:
            self.stream.stop()
            self.stream.close()
            self.stream = None
        self.recording = False
        self.q.put(None)

    def begin_external(self):
        """Hands-free: the always-on listener drives this mic instead of the keyboard."""
        self.frames = []
        self.q.put("START")
        self.recording = True

    def feed(self, chunk):
        self.frames.append(chunk.reshape(-1, 1))
        self.q.put(chunk.tobytes())

    def drain(self):
        try:
            while True:
                self.q.get_nowait()
        except queue.Empty:
            pass

    def stop_wav(self):
        if self.stream:
            self.stop()
        if not self.frames:
            return None
        audio = np.concatenate(self.frames)
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(self.RATE)
            wf.writeframes(audio.tobytes())
        return buf.getvalue()


# =========================================================================== hands-free (wake word, all local)

def send_correction(agent, ui, wav):
    """Something you said while the worker is busy: transcribe it and hand it to the running task."""
    def go():
        try:
            text = agent.gemini.transcribe(wav) if wav and agent.gemini else ""
        except Exception:
            text = ""
        if text:
            agent.inbox.put(text)
            ui.call(ui.status, f"Got it: {text[:70]}", YELLOW, 3)
        else:
            ui.call(ui.status, "Didn't catch that", RED, 2)
    threading.Thread(target=go, daemon=True).start()


def _skip_unused_part():
    """openwakeword loads scikit-learn for a feature Glide does not use, and some PCs block those files."""
    import types as _t
    stub = _t.ModuleType("openwakeword.custom_verifier_model")
    stub.train_custom_verifier = None
    sys.modules.setdefault("openwakeword.custom_verifier_model", stub)


def get_voice():
    """Download the small "Hey Jarvis" listening model (runs on this PC). Called once by setup.bat."""
    _skip_unused_part()
    from openwakeword.utils import download_models
    download_models(["hey_jarvis_v0.1"])


class HandsFree:
    """Always listening ON THIS PC for the wake word ("Hey Jarvis"). Nothing leaves the PC until it hears it.
    After the wake word, your voice streams into the live session; a local speech detector ends your turn."""
    CHUNK = 1280  # 80 ms at 16 kHz
    fresh = False

    def __init__(self, agent, ui, mic):
        _skip_unused_part()
        from openwakeword.model import Model
        from openwakeword.vad import VAD
        self.wake = Model(wakeword_models=[CFG["wake_word"]], inference_framework="onnx")
        self.vad = VAD()
        self.agent, self.ui, self.mic = agent, ui, mic
        self.inq = queue.Queue()
        self.enabled = True
        self.listening = False          # we are streaming your turn right now
        self.follow_until = 0.0
        self.was_busy = False
        self.stream = None
        self.t_start = self.t_voice = 0.0
        self.spoke = False
        self.cont_until = 0.0
        self.call = None                # a live call (call.py), if switched on

    def start(self):
        self.stream = sd.InputStream(samplerate=16000, channels=1, dtype="int16", blocksize=self.CHUNK,
                                     callback=lambda d, *_: self.inq.put(d[:, 0].copy()))
        self.stream.start()
        threading.Thread(target=self._loop, daemon=True).start()

    def toggle(self):
        self.enabled = not self.enabled
        if not self.enabled and self.listening:
            self._end_turn()
        return self.enabled

    def _speech(self, chunk):
        try:
            return float(self.vad.predict(chunk, frame_size=640))
        except Exception:
            return 0.0

    def _begin_turn(self):
        a = self.agent
        if a.busy and not (a.live_active or a.worker_active):
            return False
        self.wake.reset()
        self.correction = False
        if not a.busy:
            self.mic.drain()
            self.mic.begin_external()
            threading.Thread(target=a.run_voice, args=(self.mic,), daemon=True).start()
        elif a.live_active:
            self.mic.begin_external()   # talking to it mid-task (live session hears it directly)
        else:
            self.mic.drain()
            self.mic.begin_external()   # mid-task correction for the worker: transcribed into its inbox
            self.correction = True
        self.listening, self.t_start, self.t_voice, self.spoke = True, time.time(), time.time(), False
        try:
            import winsound
            winsound.MessageBeep(0x40)
        except Exception:
            pass
        self.ui.call(self.ui.status, "Listening...", RED)
        return True

    def _end_turn(self):
        self.cont_until = time.time() + 2.0   # if you keep talking right away, it's the same request
        self.listening = False
        self.mic.recording = False
        self.mic.q.put(None)
        self.wake.reset()
        if getattr(self, "correction", False):
            self.correction = False
            if self.spoke:
                send_correction(self.agent, self.ui, self.mic.stop_wav())

    def _loop(self):
        while True:
            chunk = self.inq.get()
            now = time.time()
            busy = self.agent.busy
            if self.was_busy and not busy:
                self.follow_until = now + CFG["follow_up_seconds"]
            self.was_busy = busy
            if not self.enabled:
                continue
            if self.call and self.call.active:
                self.follow_until, self.fresh = 0.0, True      # the call has its own microphone
                continue
            if self.fresh:
                self.wake.reset()
                self.fresh = False
            if self.listening:
                self.mic.feed(chunk)
                if self._speech(chunk) > 0.5:
                    self.spoke, self.t_voice = True, now
                silence = now - self.t_voice
                if (self.spoke and silence > 1.2) or now - self.t_start > 25 or (not self.spoke and now - self.t_start > 6):
                    self._end_turn()
                    self.ui.call(self.ui.status, "Got it..." if self.spoke else "", YELLOW)
                continue
            if now < SPEAKING["until"]:
                continue               # don't listen to our own voice
            try:
                score = float(self.wake.predict(chunk)[CFG["wake_word"]])
            except Exception:
                score = 0.0
            if score >= CFG["wake_threshold"]:
                if self.call and CFG.get("live_call"):
                    self.wake.reset()
                    self.call.start()
                else:
                    self._begin_turn()
                continue
            if self.call and CFG.get("live_call"):
                continue
            # no wake word needed right after a task, or when it asked you a question
            follow = ((not busy and now < self.follow_until) or (self.agent.live_active and self.agent.awaiting_answer)
                      or (self.agent.live_active and now < self.cont_until))
            if follow and self._speech(chunk) > 0.7:
                if self._begin_turn():
                    self.spoke = True
                    self.mic.feed(chunk)   # keep the first syllable


# =========================================================================== main

def tray(ui, agent, open_settings, on_bar, on_stop, on_mic):
    """The Glide icon next to the clock."""
    import pystray
    from PIL import ImageDraw
    img = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((0, 0, 255, 255), 56, fill=INK)
    d.polygon([(74, 46), (74, 196), (112, 160), (142, 220), (172, 206), (143, 148), (196, 142)], fill=YELLOW)
    item, menu = pystray.MenuItem, pystray.Menu

    def mode(key, label):          # (pystray accepts only functions with 0-2 arguments)
        return item(label, lambda: save_config({"mode": key}), checked=lambda _i: (CFG.get("mode") or "act") == key, radio=True)

    def quit_all(icon, _i):
        agent.stop_flag.set()
        icon.stop()
        ui.call(ui.root.quit)
    import settings
    icon = pystray.Icon("Glide", img, "Glide", menu(
        item("Give a task  (Ctrl+Alt+G)", lambda: on_bar(), default=True),
        item("Live call  (Ctrl+Alt+M)", lambda: on_mic()),
        item("Stop  (Esc Esc)", lambda: on_stop(), enabled=lambda _i: agent.busy),
        menu.SEPARATOR,
        *[mode(key, label) for key, (label, _more) in settings.MODES.items()],
        menu.SEPARATOR,
        item("Settings", lambda: open_settings(0)), item("History", lambda: open_settings(2)), item("Check my setup", lambda: open_settings(3)),
        menu.SEPARATOR, item("Quit", quit_all)))
    icon.run_detached()
    return icon


def main():
    if "--doctor" in sys.argv:
        import doctor
        sys.exit(doctor.main(CFG, sys.argv))
    if len(sys.argv) > 2 and sys.argv[1] in ("--plan", "--plan-steps"):
        # --plan tries Live first, --plan-steps tests the step loop; neither touches the screen
        print(Agent(dry_run=True).run(" ".join(sys.argv[2:]), allow_live=sys.argv[1] == "--plan"))
        return

    # only one Glide at a time (several copies would all react to the same hotkeys)
    kernel32.CreateMutexW(None, False, "Local\\Glide.SingleInstance")
    if kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
        user32.MessageBoxW(None, "Glide is already running.\nUse Ctrl+Alt+G or Ctrl+Alt+M.", "Glide", 0x40)
        return

    root = tk.Tk()
    root.withdraw()
    ui = UI(root)
    voice = Voice()
    agent = Agent(ui, voice)
    mic = Mic()
    state = {"recording": False}

    def start_task(text):
        if not agent.smart_brains:
            open_settings(0)
            return
        if agent.busy:
            ui.call(ui.status, "Busy - press Ctrl+Alt+X to stop first", RED, 3)
            return
        threading.Thread(target=agent.run, args=(text,), daemon=True).start()

    ui.on_task = start_task
    win, served, one = {"w": None}, {"s": None}, threading.Lock()

    def from_agent(d):
        """A command from another agent on this PC (link.py)."""
        if d.get("command") == "status":
            return {"working": agent.busy, "task": agent.task_text, "result": agent.last_result, "proof": [{"what": t, "ok": ok} for t, ok, _ in agent.receipt]}
        if d.get("command") == "stop":
            on_stop()
            return {"ok": True}
        task = str(d.get("task") or "").strip()[:4000]
        if d.get("command") != "run" or not task:
            return {"error": "unknown command or empty task"}
        if not one.acquire(blocking=False):
            return {"error": "Glide is already asking the user about another task"}
        try:
            if agent.busy or ui.bar_reply:
                return {"error": "Glide is busy"}
            shown = task if len(task) <= 900 else task[:900] + f"\n... and {len(task) - 900} more characters"
            if not ui.ask("confirm", "Another program wants Glide to do this:\n\n" + shown, typed=True):
                return {"error": "the user did not allow it"}
            if agent.busy:
                return {"error": "Glide is busy"}
            agent.busy, agent.last_result = True, None
            threading.Thread(target=agent.run, args=(task,), daemon=True).start()
            return {"started": True}
        finally:
            one.release()

    def serve():
        import link
        if CFG.get("mcp") and not served["s"]:
            served["s"] = link.Server(from_agent)
        elif not CFG.get("mcp") and served["s"]:
            served["s"].close()
            served["s"] = None

    def apply(new):
        """From the settings window. Returns what is wrong, or None."""
        ai = "brain" in new
        if ai and agent.busy:
            return "Glide is working. Stop it first, then save."
        save_config(new)
        if "mcp" in new:
            serve()
        problem = agent.load_ai() if ai else None
        phone.client = agent.live_client
        return problem

    def show_settings(tab=0):
        import settings
        if win["w"] and win["w"].w.winfo_exists():
            win["w"].nb.select(tab)
            win["w"].w.lift()
            return
        win["w"] = settings.Window(root, CFG, apply, start_task, LOG_DIR, ui.scale, tab)
        exclude_from_capture(int(win["w"].w.wm_frame(), 16))

    def open_settings(tab=0):
        ui.call(show_settings, tab)

    def on_bar():
        if not agent.busy:
            ui.call(ui.show_bar, "task", "Glide")

    agent.mic = mic

    import call
    try:
        _skip_unused_part()             # the call uses the small speech detector of the wake word
    except Exception:
        pass
    phone = call.Call(agent, ui, None, CFG["live_models"], screenshot_jpeg)

    def on_mic():
        if not agent.gemini:
            ui.call(ui.status, "Voice needs a free Gemini key: open Settings", RED, 4)
            return
        if phone.active:
            phone.hang_up()
            return
        if CFG.get("live_call"):
            phone.client = agent.live_client
            phone.start()
            return
        if not mic.recording:
            if agent.busy and not (agent.live_active or agent.worker_active):
                return
            state["correction"] = agent.busy and agent.worker_active
            try:
                if not agent.busy or state["correction"]:
                    mic.drain()
                mic.start()
            except Exception as e:
                ui.call(ui.status, f"Mic error: {e}", RED, 4)
                return

            ui.call(ui.status, "Listening...  press Ctrl+Alt+M when you're done", RED)
            if not agent.busy:
                threading.Thread(target=agent.run_voice, args=(mic,), daemon=True).start()
        elif state.get("correction"):
            state["correction"] = False
            send_correction(agent, ui, mic.stop_wav())
        else:
            mic.stop()
            ui.call(ui.status, "Got it...")

    def on_stop():
        agent.stop_flag.set()
        phone.my_task = False
        ui.call(ui.status, "Stopping...", RED)

    hands = None
    if CFG.get("hands_free") and agent.gemini:
        try:
            hands = HandsFree(agent, ui, mic)
            phone.client = agent.live_client
            hands.call = phone
            hands.start()
        except Exception as e:
            ui.call(ui.status, f"Hands-free off: {str(e)[:60]}", RED, 6)
            hands = None

    def on_hands():
        if hands:
            on = hands.toggle()
            ui.call(ui.status, 'Hands-free ON - say "Hey Jarvis"' if on else "Hands-free OFF (Glide is not listening)",
                    YELLOW if on else CREAM, 3)
    taken = hotkeys({HOTKEY_BAR: on_bar, HOTKEY_MIC: on_mic, HOTKEY_STOP: on_stop, HOTKEY_HANDS: on_hands})

    esc = {"t": 0.0}

    def watch_esc():     # Esc twice quickly = stop. Reads the key directly, so nothing can drop it
        down = False
        while True:
            time.sleep(0.015 if agent.busy else 0.1)
            now, pressed = time.time(), bool(user32.GetAsyncKeyState(0x1B) & 0x8000)
            if pressed and not down and agent.busy and now - agent.injecting > 0.5:
                if now - esc["t"] < 0.6:
                    on_stop()
                esc["t"] = now
            down = pressed
    threading.Thread(target=watch_esc, daemon=True).start()

    try:
        tray(ui, agent, open_settings, on_bar, on_stop, on_mic)
    except Exception as e:
        print("No icon next to the clock:", e)
    serve()
    hint = 'say "Hey Jarvis", or ' if hands else ""
    ui.call(ui.status, f"Glide ready - {hint}Ctrl+Alt+G to type", YELLOW, 5)
    if not agent.smart_brains:
        open_settings(0)
    if taken:
        ui.call(ui.status, "Another app is using: " + ", ".join(taken), RED, 8)
    root.mainloop()


if __name__ == "__main__":
    main()
