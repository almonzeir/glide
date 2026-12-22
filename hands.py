"""Many hands: several web jobs at the same time, each in its own window with its own AI.

The hands use a separate Chrome (profile hands-profile, no logins). They work inside the page through CDP, so they
never touch the user's mouse or keyboard. They cannot send, post, buy or delete: only the main agent may, with a yes.
"""
import base64
import io
import json
import os
import pathlib
import re
import subprocess
import threading
import time

import httpx
from PIL import Image

import browser
import proof
import skills

PORT = 9334
PROFILE = pathlib.Path(__file__).resolve().parent / "hands-profile"
COLORS = ["#F5B70E", "#4CC9F0", "#7AE582", "#FF7A59"]
FORBIDDEN = re.compile(r"\b(send|post|publish|tweet|submit order|pay|buy|purchase|checkout|place order|delete|remove|sign up|"
                       r"subscribe|log ?in|sign ?in)\b|^\s*(save|share)\s*$|إرسال|ارسال|نشر|شراء|حذف|ادفع", re.I)
TOOLS = ("click", "type_text", "scroll", "open_url", "read_text", "wait", "wait_for", "screenshot", "save_picture", "done")
SAME_WINDOW_JS = """(() => { if (window.__oneWindow) return; window.__oneWindow = 1;
  window.open = u => { if (u) location.href = u; return window; };
  document.addEventListener('click', e => { const a = e.target.closest && e.target.closest('a[target]'); if (a) a.target = '_self'; }, true); })()"""


def _url(path):
    return f"http://127.0.0.1:{PORT}{path}"


class HandBrowser(browser.Browser):
    """One window of the hands' own Chrome."""

    def __init__(self, i, name, rect, scale):
        super().__init__()
        self.tab = None
        mark = f"glide-hand-{i}-{int(time.time() * 1000)}"
        html = (f"<title>{mark}</title><body style='margin:0;height:100vh;display:grid;place-items:center;background:#111;"
                f"color:{COLORS[i % 4]};font:600 64px Segoe UI'>{re.sub(r'[<>&]', '', name)}</body>").replace("#", "%23")
        PROFILE.mkdir(exist_ok=True)
        x, y, w, h = [round(v / scale) for v in rect]
        subprocess.Popen([browser._chrome(), f"--remote-debugging-port={PORT}", f"--user-data-dir={PROFILE}",
                          "--no-first-run", "--no-default-browser-check", "--remote-allow-origins=*", "--hide-crash-restore-bubble",
                          "--autoplay-policy=no-user-gesture-required", "--disable-features=CalculateNativeWinOcclusion",
                          f"--force-device-scale-factor={scale}", f"--window-position={x},{y}", f"--window-size={w},{h}",
                          "--app=data:text/html;charset=utf-8," + html], creationflags=0x00000008)
        end = time.time() + 12
        while time.time() < end and not self.tab:
            time.sleep(0.08)
            try:
                self.tab = next((t for t in httpx.get(_url("/json/list"), timeout=1).json() if t.get("title") == mark), None)
            except Exception:
                pass
        if not self.tab:
            raise RuntimeError("a hand's window did not open")
        self._attach(self.tab)
        self.send("Page.enable")
        self.send("Emulation.setFocusEmulationEnabled", {"enabled": True})      # works without being the front window
        self.send("Page.addScriptToEvaluateOnNewDocument", {"source": SAME_WINDOW_JS})
        win = self.send("Browser.getWindowForTarget")["windowId"]
        self.win, self.scale = win, scale
        self.place(rect)

    def place(self, rect):
        x, y, w, h = [round(v / self.scale) for v in rect]
        self.send("Browser.setWindowBounds", {"windowId": self.win, "bounds": {"left": x, "top": y, "width": w, "height": h}})

    def tabs(self):
        return [self.tab] if self.tab else []

    def active_tab(self):
        return self.tab

    def go(self, url):
        self.send("Page.navigate", {"url": url if "://" in url else "https://" + url}, timeout=20)

    def shot(self, fmt="jpeg"):
        p = {"format": fmt, **({"quality": 70} if fmt == "jpeg" else {})}
        return base64.b64decode(self.send("Page.captureScreenshot", p)["data"])

    def click(self, n, clicks=1, button="left"):
        with self.lock:                 # no bringToFront: the other hands keep working
            x, y = self._where(n)
            self.send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})
            for t in ("mousePressed", "mouseReleased"):
                self.send("Input.dispatchMouseEvent", {"type": t, "x": x, "y": y, "button": "left", "clickCount": 1})

    def quit(self):
        try:
            httpx.get(_url(f"/json/close/{self.tab['id']}"), timeout=2)
        except Exception:
            pass
        self.close()


class Hand(threading.Thread):
    MAX_STEPS, MAX_S = 14, 80

    def __init__(self, i, job, rect, ctx):
        super().__init__(daemon=True)
        self.i, self.rect, self.ctx = i, rect, ctx
        self.label = str(job.get("name") or f"Hand {i + 1}")[:40]
        self.url, self.goal = str(job.get("url") or ""), str(job.get("goal") or "")
        self.key = f"HAND {self.url} {self.goal}"
        self.reads, self.saved, self.history, self.trace, self.items = [], [], [], [], []
        self.result, self.ok, self.ai_calls, self.replayed, self.b, self.brain = "", False, 0, 0, None, None
        self.t0 = time.time()
        self.sources, self.quotes, self.visited, self.doubted = [], [], [], False
        self.saved_kinds, self.hint, self.secs = [], "", 0

    # ------------------------------------------------------------ seeing
    def look(self):
        snap = self.b.snapshot()
        self.items = [(x["name"], x["kind"]) for x in snap["items"]]
        self.pos = [(x["x"], x["y"]) for x in snap["items"]]
        if snap["url"] not in self.visited:
            self.visited.append(snap["url"])
        return snap

    def say(self, text):
        self.ctx.ui("hand_title", self.i, self.rect, f"{self.label}: {text}"[:70])

    def out_of_time(self):
        return self.ctx.stop.is_set() or time.time() - self.t0 > self.MAX_S

    # ------------------------------------------------------------ doing
    def do(self, name, a):
        n = int(a["element"]) - 1 if a.get("element") is not None else None
        if n is not None and not 0 <= n < len(self.items):
            return {"error": "no element with that number"}
        if name == "click":
            if n is None:
                return {"error": "click needs an element number"}
            what = f"{self.items[n][0]} {a.get('label', '')}"
            if FORBIDDEN.search(self.items[n][0]) and (self.items[n][1] != "Link" or len(self.items[n][0]) <= 25):
                return {"error": "a hand may not press this button - leave it"}
            self.ctx.ui("hand", self.i, *self.b.screen_point(*self.pos[n]), what[:40])
            time.sleep(self.ctx.flight)
            self.b.click(n)
            time.sleep(0.12)
            self.b.settle(4)
        elif name == "type_text":
            text = str(a.get("text") or "")
            if n is not None:
                self.b.click(n)
            if not self.b.focused_editable():
                return {"error": "no text box is focused: click one first"}
            self.b.insert_text(text)
            if a.get("press_enter"):
                self.b.press_enter()
                time.sleep(0.15)
                self.b.settle(5)
        elif name == "scroll":
            self.b.scroll(n, a.get("direction", "down"), a.get("amount", 5))
            time.sleep(0.25)
        elif name == "open_url":
            self.b.go(a["url"])
            self.b.settle(7)
        elif name == "read_text":
            text = self.b.text(n)
            self.reads.append(text)
            self.sources.append(text)
            return {"chars": len(text)}
        elif name in ("wait", "wait_for"):
            secs = min(10.0, float(a.get("seconds") or 4))
            if name == "wait" and self.b.playing():
                self.ctx.stop.wait(secs)
            else:
                self.b.settle(secs)
        elif name in ("screenshot", "save_picture"):
            data = self.b.picture(n) if name == "save_picture" else self.b.shot("png")
            path = self.ctx.save_image(data, a.get("name") or self.label, name)
            self.saved.append(path)
            self.saved_kinds.append((path, "picture" if name == "save_picture" else "screenshot"))
            self.say(f"saved {len(self.saved)}")
            return {"ok": True, "file": path.name}
        elif name == "done":
            if a.get("quotes"):
                try:
                    self.sources.append(self.b.text())
                except Exception:
                    pass
                quotes = [str(q) for q in (a["quotes"] if isinstance(a["quotes"], list) else [a["quotes"]])]
                self.quotes = [q for q in quotes if any(proof.quoted(q, s) for s in self.sources)]
                false = [q for q in quotes if q not in self.quotes]
                if false and not self.doubted:
                    self.doubted = True
                    return {"error": f"these words are not on the page: {json.dumps(false, ensure_ascii=False)[:300]}. read_text, then finish "
                                     "again with the exact words from the page"}
            self.result, self.ok = str(a.get("result") or a.get("summary") or "Done."), True
        else:
            return {"error": f"a hand cannot use {name}"}
        return {"ok": True}

    def act(self, name, a):
        try:
            out = self.do(name, a)
        except Exception as e:
            out = {"error": str(e)[:160]}
        if name != "done" or "error" in out:
            self.failed = out.get("error")
        self.history.append(f"{len(self.history) + 1}. {name} {json.dumps(a, ensure_ascii=False)[:200]} -> {json.dumps(out, ensure_ascii=False)[:160]}")
        if "error" not in out:
            s = skills.step(name, a, self.items, self.key)
            if s:
                self.trace.append(s)
        return out

    # ------------------------------------------------------------ thinking
    def ask(self, extra=""):
        snap = self.look()
        img = Image.open(io.BytesIO(self.b.shot())).convert("RGB")
        img.thumbnail((1100, 1100))
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=65)
        els = "\n".join(f'[{i}] {k} "{n}"' for i, (n, k) in enumerate(self.items, 1))
        read = f"\n\nREAD RESULT:\n{self.reads[-1][:6500]}" if self.reads else ""
        prompt = (f"JOB: {self.goal}\n\nTHE USER'S WHOLE REQUEST (other hands do the other sites; anything it asks from YOUR site, such as a "
                  f"screenshot, is your job too): {self.ctx.task[:1500]}\n\nDONE SO FAR:\n" + ("\n".join(self.history[-12:]) or "(nothing yet)") +
                  (f"\n\nA SIMILAR JOB WORKED LIKE THIS: {self.hint}" if self.hint and len(self.history) < 3 else "") + read +
                  f"\n\nNOW: \"{snap['title'][:80]}\" {snap['url'][:140]}\nELEMENTS:\n{els}" + extra)
        self.ai_calls += 1
        last = None
        for brain in (self.brain, self.ctx.backup):
            if brain is None:
                continue
            try:
                return [c for c in brain.step(prompt, buf.getvalue())[1] if c[0] in TOOLS]
            except Exception as e:
                last = e
        raise last or RuntimeError("no AI available")

    def replay(self, steps):
        """Do the learned steps. Stops quietly where the page is different; the AI continues from there."""
        for s in steps:
            if self.out_of_time():
                return
            a = dict(s["args"])
            if "target" in s:
                end, n = time.time() + 5, None
                while n is None and time.time() < end and not self.ctx.stop.is_set():
                    self.look()
                    n = skills.find(self.items, s["target"])
                    if n is None:
                        time.sleep(0.2)
                if n is None:
                    return
                a["element"] = n + 1
            if s.get("auto"):
                a["result"] = f"Did the job again. Saved: {', '.join(p.name for p in self.saved) or 'nothing'}."
            if s.get("fresh"):
                calls = self.ask(f"\n\nYou know this job. Do ONLY this now, with fresh content from READ RESULT: {s['name']}. "
                                 f"Its form: {skills.shape(s)}")
                a = next((c[1] for c in calls if c[0] == s["name"]), None)
                if a is None:
                    return
            if "error" in self.act(s["name"], a):
                return
            self.replayed += 1
            if self.ok:
                return

    def run(self):
        try:
            self.say("starting")
            box = {}
            known = (skills.get(self.key) or {}).get("steps")
            self.hint = "" if known else skills.recipe(self.url, self.goal)
            if self.i:
                self.ctx.chrome_up.wait(6)          # the first window starts Chrome, the others join it
            th = threading.Thread(target=lambda: box.__setitem__("brain", self.ctx.make_brain()), daemon=True)
            th.start()
            self.b = HandBrowser(self.i, self.label, self.rect, self.ctx.scale)
            self.ctx.chrome_up.set()
            if self.url:
                self.b.go(self.url)
                self.b.settle(7)
            th.join(5)
            self.brain = box.get("brain")
            if known:
                self.say("I know this one")
                self.replay(known)
            errors = 0
            for _ in range(self.MAX_STEPS):
                if self.ok or self.out_of_time():
                    break
                self.say("thinking")
                calls = self.ask()
                self.say("working")
                for name, a in calls:
                    if self.out_of_time():
                        break
                    if "error" in self.act(name, a):
                        errors += 1
                        break
                    if self.ok:
                        break
                    if name in ("click", "open_url") or (name == "type_text" and a.get("press_enter")):
                        rest = calls[calls.index((name, a)) + 1:]
                        if any(c[1].get("element") is not None for c in rest) and name != "click":
                            break                          # new page: the old numbers mean nothing, look again
                if errors >= 5:
                    break
            if self.ok and self.trace and not skills.FAILED.search(self.result):
                skills.save(self.key, self.trace, round(time.time() - self.t0, 1))
        except Exception as e:
            self.ctx.chrome_up.set()
            self.result = self.result or f"failed: {str(e)[:160]}"
        self.secs = round(time.time() - self.t0, 1)
        self.say("done" if self.ok else "stopped")
        if not self.result:
            self.result = "ran out of time"

    def close(self):
        for x in (self.b and self.b.quit, self.brain and self.brain.close):
            try:
                x and x()
            except Exception:
                pass


def system_text():
    return ("You are one of several hands of Glide. You work alone in ONE browser window on ONE job; other hands do the other jobs. "
            "You see the page (elements by number, plus a picture). Click and type by element number only.\n"
            "- Do the job in as few turns as possible: put every predictable action in one answer.\n"
            "- Pages are already loaded when you see them. Use wait only to let a video play.\n"
            "- Skip ads. Close cookie or consent boxes by rejecting. Never log in, send, post, buy or delete.\n"
            "- Google Images: click a result, then save_picture without an element (saves the big preview); repeat for the next one. "
            "The result numbers stay valid while you do that, so do all pictures in one answer.\n"
            "- Facts come only from READ RESULT (after read_text) or the picture, never from memory.\n"
            "- If the page does not load or blocks you, finish with done and say so.\n"
            "- Finish with done: result = what you did AND every fact the job asked for (complete, with dates and numbers); "
            "quotes = for every fact, the exact words copied from the page (one per fact; a program checks them). No facts asked: no quotes.\n"
            "- Say honestly in result what you could not do.")


def layout(n, area):
    x, y, w, h = area
    if n == 1:
        return [(x, y, w, h)]
    if n == 2:
        return [(x, y, w // 2, h), (x + w // 2, y, w - w // 2, h)]
    cells = [(x, y), (x + w // 2, y), (x, y + h // 2), (x + w // 2, y + h // 2)]
    return [(cx, cy, w // 2, h // 2) for cx, cy in cells[:n]]


class Team:
    """Hands that can be added one by one, while the AI is still writing the next job."""

    def __init__(self, ctx, area, expect=2):
        self.ctx, self.area, self.expect, self.members, self.jobs = ctx, area, max(1, min(4, expect)), [], []
        ctx.chrome_up = threading.Event()
        self.sealed = threading.Event()         # set when no more hands will be added

    def add(self, job):
        key = (str(job.get("url")), str(job.get("goal")))
        if key in self.jobs or len(self.members) >= 4 or not (job.get("url") or job.get("goal")):
            return
        self.jobs.append(key)
        i = len(self.members)
        if i >= self.expect:                    # more jobs than expected: make room
            self.expect = i + 1
            for t, r in zip(self.members, layout(self.expect, self.area)):
                t.rect = r
                try:
                    t.b and t.b.place(r)
                except Exception:
                    pass
        t = Hand(i, job, layout(self.expect, self.area)[i], self.ctx)
        self.members.append(t)
        t.start()

    def wait(self):
        for t in self.members:
            while t.is_alive():
                t.join(0.1)
        return self.members

    def close(self):
        for t in self.members:
            t.close()


def prewarm():
    """Start the hands' Chrome without a window, so the first window opens at once."""
    try:
        httpx.get(_url("/json/version"), timeout=0.3)
    except Exception:
        PROFILE.mkdir(exist_ok=True)
        subprocess.Popen([browser._chrome(), f"--remote-debugging-port={PORT}", f"--user-data-dir={PROFILE}", "--no-first-run",
                          "--no-default-browser-check", "--remote-allow-origins=*", "--no-startup-window",
                          "--autoplay-policy=no-user-gesture-required", "--disable-features=CalculateNativeWinOcclusion"],
                         creationflags=0x00000008)
