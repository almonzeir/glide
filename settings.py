"""The settings window: choose the AI, how careful Glide is, past tasks and the setup check."""
import json
import threading
import tkinter as tk
import webbrowser
from tkinter import ttk

import models

INK, PANEL, LINE, CREAM, SOFT, YELLOW, GREEN, RED = "#0E0E0C", "#1B1A14", "#3A382C", "#FAFAF5", "#B9B6A8", "#F5B70E", "#7AE582", "#FF7A59"
BRAINS = {"max": "Claude Haiku with my Claude Code login", "free": "Free Gemini", "custom": "Another model (my key, or on this PC)"}
MODES = {"act": ("Do it", "Glide does the task."),
         "preview": ("Show me first", "Glide shows what it would do. Nothing happens until you say yes."),
         "guide": ("Teach me", "Glide points at each step and you do it yourself.")}


def past_tasks(folder, n=40):
    rows = []
    for f in sorted(folder.glob("2*.jsonl"), reverse=True)[:n * 2]:
        try:
            lines = f.read_text(encoding="utf-8").splitlines()
            task, last = json.loads(lines[0]).get("task"), json.loads(lines[-1])
        except (OSError, ValueError, IndexError, AttributeError):
            continue
        if task:
            s = f.stem
            rows.append({"when": f"{s[6:8]}.{s[4:6]}. {s[9:11]}:{s[11:13]}", "task": task, "result": str(last.get("result") or "not finished"), "secs": last.get("secs")})
        if len(rows) >= n:
            break
    return rows


class Window:
    def __init__(self, root, cfg, save, run, log_dir, scale=1.0, tab=0):
        self.cfg, self.save_cfg, self.run, self.log_dir = cfg, save, run, log_dir
        w = self.w = tk.Toplevel(root)
        w.title("Glide settings")
        w.configure(bg=INK)
        k = self.k = scale
        width, height = int(720 * k), int(640 * k)
        w.geometry(f"{width}x{height}+{(w.winfo_screenwidth() - width) // 2}+{(w.winfo_screenheight() - height) // 2}")
        w.minsize(int(600 * k), int(520 * k))
        st = ttk.Style(w)
        st.theme_use("clam")
        base = ("Segoe UI", 11)
        st.configure(".", background=INK, foreground=CREAM, fieldbackground=PANEL, bordercolor=LINE, lightcolor=LINE, darkcolor=LINE,
                     troughcolor=INK, arrowcolor=CREAM, insertcolor=CREAM, selectbackground=YELLOW, selectforeground=INK, font=base)
        st.configure("TNotebook", borderwidth=0, tabmargins=(int(20 * k), int(14 * k), 0, 0))
        st.configure("TNotebook.Tab", padding=(int(16 * k), int(8 * k)), background=INK, foreground=SOFT, borderwidth=0, font=("Segoe UI Semibold", 11))
        st.map("TNotebook.Tab", background=[("selected", PANEL)], foreground=[("selected", YELLOW)],
               padding=[("selected", (int(16 * k), int(8 * k)))], expand=[("selected", (0, 0, 0, 0))])
        for name in ("TRadiobutton", "TCheckbutton"):
            st.configure(name, background=INK, foreground=CREAM, indicatorsize=int(13 * k), indicatormargin=(0, 0, int(10 * k), 0),
                         indicatorbackground=PANEL, indicatorforeground=PANEL, upperbordercolor=SOFT, lowerbordercolor=SOFT, padding=int(3 * k), font=("Segoe UI Semibold", 11))
            st.map(name, background=[("active", INK)], indicatorbackground=[("selected", YELLOW)],
                   indicatorforeground=[("selected", INK)])
        st.map("TRadiobutton", indicatorforeground=[("selected", YELLOW)])
        st.map("TCombobox", fieldbackground=[("readonly", PANEL)], foreground=[("readonly", CREAM)])
        st.configure("TEntry", padding=int(6 * k))
        st.configure("TCombobox", padding=int(6 * k), arrowsize=int(14 * k), background=PANEL)
        st.configure("TButton", padding=(int(14 * k), int(7 * k)), background=PANEL, foreground=CREAM, font=("Segoe UI Semibold", 11))
        st.map("TButton", background=[("active", LINE)])
        st.configure("Go.TButton", background=YELLOW, foreground=INK)
        st.map("Go.TButton", background=[("active", "#FFCB3A")])
        st.configure("Treeview", background=PANEL, fieldbackground=PANEL, foreground=CREAM, rowheight=int(30 * k), borderwidth=0)
        st.configure("Treeview.Heading", background=INK, foreground=SOFT, relief="flat")
        st.map("Treeview", background=[("selected", YELLOW)], foreground=[("selected", INK)])
        w.option_add("*TCombobox*Listbox.background", PANEL)
        w.option_add("*TCombobox*Listbox.foreground", CREAM)
        nb = self.nb = ttk.Notebook(w)
        nb.pack(fill="both", expand=True)
        for title, build in (("AI", self._ai), ("How it works", self._how), ("History", self._history), ("Check", self._check)):
            page = tk.Frame(nb, bg=INK, padx=int(26 * k), pady=int(20 * k))
            nb.add(page, text=title)
            build(page)
        nb.select(tab)
        w.bind("<Escape>", lambda _e: w.destroy())
        w.lift()
        w.focus_force()

    def text(self, box, words, color=SOFT, pad=0, **more):
        t = tk.Label(box, text=words, bg=INK, fg=color, font=more.pop("font", ("Segoe UI", 10)), justify="left", anchor="w", wraplength=int(640 * self.k))
        t.pack(fill="x", padx=(int(pad * self.k), 0), **more)
        return t

    def later(self, work, show):
        """Slow work in the background, the answer back in the window."""
        box = {}

        def go():
            try:
                box["out"] = work()
            except Exception as e:
                box["out"] = e
        th = threading.Thread(target=go, daemon=True)
        th.start()

        def look():
            if not self.w.winfo_exists():
                return
            self.w.after(100, look) if th.is_alive() else show(box["out"])
        look()

    # ---------------------------------------------------------------- AI
    def _ai(self, p):
        k = self.k
        now = self.cfg.get("brain")
        self.brain = tk.StringVar(self.w, now if now in BRAINS else "custom")
        for key, label in BRAINS.items():
            ttk.Radiobutton(p, text=label, value=key, variable=self.brain, command=self._brain_changed).pack(anchor="w")
        self.box = tk.Frame(p, bg=INK)
        self.box.pack(fill="x", pady=(int(10 * k), 0))
        self.provider = tk.StringVar(self.w)
        self.model = tk.StringVar(self.w)
        self.url = tk.StringVar(self.w, self.cfg.get("base_url") or "")
        self.key = tk.StringVar(self.w)
        self.names = {v[0]: pid for pid, v in models.PROVIDERS.items()}
        self.msg = self.text(p, "", pady=(int(12 * k), 0))
        row = tk.Frame(p, bg=INK)
        row.pack(side="bottom", fill="x")
        ttk.Button(row, text="Save", style="Go.TButton", command=self._save_ai).pack(side="left")
        ttk.Button(row, text="Save and test", command=lambda: self._save_ai(True)).pack(side="left", padx=int(10 * k))
        self._brain_changed()

    def _field(self, label, widget_of):
        tk.Label(self.box, text=label, bg=INK, fg=SOFT, font=("Segoe UI", 10), anchor="w").pack(fill="x", pady=(int(8 * self.k), 2))
        x = widget_of(self.box)
        x.pack(fill="x")
        return x

    def _brain_changed(self):
        for c in self.box.winfo_children():
            c.destroy()
        b = self.brain.get()
        self.key.set("")
        if b == "max":
            self.text(self.box, "Recommended. Install Claude Code and sign in once. Glide uses your own login and its usual limits.")
            self._key_field("google", "Gemini key (free, optional: voice and backup)")
        elif b == "free":
            self.text(self.box, "Costs nothing. Screenshots go to Google, and free limits apply.")
            self._key_field("google", "Gemini key (free)")
        else:
            pid = self.cfg.get("provider") if self.cfg.get("provider") in models.PROVIDERS else "openrouter"
            self.provider.set(models.PROVIDERS[pid][0])
            self.model.set(self.cfg.get("model") or models.PROVIDERS[pid][4])
            c = self._field("Provider", lambda f: ttk.Combobox(f, textvariable=self.provider, values=list(self.names), state="readonly"))
            c.bind("<<ComboboxSelected>>", lambda _e: self._provider_changed(True))
            self.rest = tk.Frame(self.box, bg=INK)
            self.rest.pack(fill="x")
            self._provider_changed()

    def _provider_changed(self, fresh=False):
        for c in self.rest.winfo_children():
            c.destroy()
        whole, self.box = self.box, self.rest
        pid = self.names[self.provider.get()]
        if fresh:
            self.model.set(models.PROVIDERS[pid][4])
            self.key.set("")
        if pid == "custom":
            self._field("Address (ends with /v1)", lambda f: ttk.Entry(f, textvariable=self.url))
        combo = self._field("Model (it must understand pictures)", lambda f: ttk.Combobox(f, textvariable=self.model))
        if pid in ("ollama", "lmstudio"):
            def show(got):
                if isinstance(got, Exception):
                    return self.say(f"{self.provider.get().split(' (')[0]} is not running. Start it, then choose it again here.", RED)
                combo.winfo_exists() and combo.config(values=got)
                self.say(f"{len(got)} models found. Your screen stays on this PC, except with models that have 'cloud' in the name."
                         if got else "It is running, but has no models yet.")
            self.later(lambda: models.installed({"provider": pid}), show)
        if models.PROVIDERS[pid][2]:
            self._key_field(pid, "Key")
        self.box = whole

    def _key_field(self, pid, label):
        self.key_for = pid
        saved = bool(models.get_key(pid))
        self._field(label + ("  (saved, leave empty to keep it)" if saved else ""), lambda f: ttk.Entry(f, textvariable=self.key, show="•"))
        page = models.PROVIDERS[pid][3]
        if page and not saved:
            t = self.text(self.box, f"Get one at {page}", YELLOW, pady=(4, 0))
            t.config(cursor="hand2")
            t.bind("<Button-1>", lambda _e: webbrowser.open("https://" + page))

    def say(self, words, color=SOFT):
        self.msg.winfo_exists() and self.msg.config(text=words, fg=color)

    def _save_ai(self, test=False):
        b, new = self.brain.get(), {}
        try:
            if b == "custom":
                pid = self.names[self.provider.get()]
                new = {"provider": pid, "model": self.model.get().strip(), "base_url": self.url.get().strip()}
                if not new["model"]:
                    raise ValueError("Choose a model first")
                models.address(new)
            if self.key.get().strip():
                models.save_key(self.key_for, self.key.get())
        except (ValueError, OSError) as e:
            return self.say(str(e), RED)
        self.say("Saving...")
        self.later(lambda: self.save_cfg({"brain": b, **new}), lambda out: self._saved(out, test))

    def _saved(self, out, test):
        if isinstance(out, Exception) or out:
            return self.say(str(out), RED)
        if not test:
            return self.say("Saved.", GREEN)
        self.say("Asking the AI...")
        import doctor

        def show(rows):
            if isinstance(rows, Exception):
                return self.say(str(rows), RED)
            r = next((r for r in reversed(rows) if r["name"] in ("AI answer", "AI")), None)
            self.say(("It works. " if r["state"] == "ok" else "") + r["text"] + (". " + r["fix"] if r["fix"] else ""), GREEN if r["state"] == "ok" else RED)
        self.later(lambda: doctor.checks(self.cfg, ping=True), show)

    # ---------------------------------------------------------------- how it works
    def _how(self, p):
        k = self.k
        mode = tk.StringVar(self.w, self.cfg.get("mode") or "act")
        for key, (label, more) in MODES.items():
            ttk.Radiobutton(p, text=label, value=key, variable=mode, command=lambda: self.save_cfg({"mode": mode.get()})).pack(anchor="w")
            self.text(p, more, pad=28, pady=(0, int(6 * k)))
        tk.Frame(p, bg=LINE, height=1).pack(fill="x", pady=int(10 * k))
        for key, label, more in (
                ("ask_every", "Ask me before every step", "The safest choice, and the slowest. Four hands are off while this is on."),
                ("live_call", "Live call", "Ctrl+Alt+M starts and ends it. While it is on, your voice goes to Google Gemini."),
                ("hands_free", 'Listen for "Hey Jarvis"', "Starts the next time you open Glide. Needs a Gemini key."),
                ("speak", "Say the result out loud", ""),
                ("demo_mode", "Show Glide in screen recordings", "Starts the next time you open Glide."),
                ("mcp", "Let Claude Code and other agents use Glide", "They can only ask. You allow each task on screen.")):
            v = tk.BooleanVar(self.w, bool(self.cfg.get(key)))
            c = ttk.Checkbutton(p, text=label, variable=v, command=lambda key=key, v=v: self.save_cfg({key: v.get()}))
            c.v = v
            c.pack(anchor="w")
            if more:
                self.text(p, more, pad=28, pady=(0, int(4 * k)))

    # ---------------------------------------------------------------- history
    def _history(self, p):
        k = self.k
        rows = past_tasks(self.log_dir)
        info = self.text(p, "Choose a task to see its result." if rows else "Nothing yet. Press Ctrl+Alt+G and give Glide a task.", side="bottom", pady=(int(10 * k), 0))
        info.config(height=3, anchor="nw")
        again = ttk.Button(p, text="Run again", style="Go.TButton", state="disabled")
        again.pack(side="bottom", anchor="w", pady=(int(10 * k), 0))
        t = ttk.Treeview(p, columns=("when", "task", "secs"), show="headings", selectmode="browse")
        for c, name, size in (("when", "When", 110), ("task", "Task", 460), ("secs", "Seconds", 80)):
            t.heading(c, text=name, anchor="w")
            t.column(c, width=int(size * k), stretch=c == "task", anchor="w")
        for i, r in enumerate(rows):
            t.insert("", "end", iid=str(i), values=(r["when"], r["task"].replace("\n", " "), r["secs"] if r["secs"] is not None else ""))
        t.pack(fill="both", expand=True)

        def pick(_e=None):
            if t.selection():
                info.config(text=rows[int(t.selection()[0])]["result"][:300])
                again.config(state="normal")

        def go():
            task = rows[int(t.selection()[0])]["task"].split('\n("The same"')[0]
            self.w.destroy()
            self.run(task)
        t.bind("<<TreeviewSelect>>", pick)
        again.config(command=go)

    # ---------------------------------------------------------------- check
    def _check(self, p):
        k = self.k
        area = tk.Frame(p, bg=INK)

        def show(rows):
            for c in area.winfo_children():
                c.destroy()
            if isinstance(rows, Exception):
                return self.text(area, str(rows), RED)
            for r in rows:
                line = tk.Frame(area, bg=INK)
                line.pack(fill="x", pady=int(4 * k))
                good = r["state"] == "ok"
                tk.Label(line, text="✓" if good else "!", bg=INK, fg=GREEN if good else YELLOW if r["state"] == "warning" else RED,
                         font=("Segoe UI", 13, "bold"), width=2).pack(side="left", anchor="n")
                tk.Label(line, text=r["name"], bg=INK, fg=CREAM, font=("Segoe UI Semibold", 11), width=15, anchor="w").pack(side="left", anchor="n")
                tk.Label(line, text=r["text"] + (f"\n{r['fix']}" if r["fix"] else ""), bg=INK, fg=SOFT, font=("Segoe UI", 11), justify="left",
                         anchor="w", wraplength=int(440 * k)).pack(side="left", fill="x")

        def start():
            for c in area.winfo_children():
                c.destroy()
            self.text(area, "Checking...")
            import doctor
            self.later(lambda: doctor.checks(self.cfg, ping=True), show)
        ttk.Button(p, text="Check my setup", style="Go.TButton", command=start).pack(anchor="w", pady=(0, int(14 * k)))
        area.pack(fill="both", expand=True)
        self.text(area, "Checks Chrome, the AI, your microphone and voice. It sends one short question to the AI.")
        self.start_check = start
