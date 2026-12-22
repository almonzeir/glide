"""Muscle memory: a task that worked is saved as steps and replayed next time without asking the AI.

A step remembers WHAT was clicked (its name and kind), not where. If that thing is not on the screen, the replay
stops and the AI carries on from there; the run that works then replaces the old skill.
Only the exact same request matches, so "send it to Anna" can never replay "send it to Ben".
"""
import hashlib
import json
import pathlib
import re
import time

DIR = pathlib.Path(__file__).resolve().parent / "skills"
DYNAMIC = {"type_text": "text", "save_note": "text", "done": "result"}      # arguments the AI may have written itself
FAILED = re.compile(r"\b(could ?n.t|could not|unable|stuck|failed|not (sent|approved|completed|found)|did ?n.t)\b|لم أتمكن|تعذر", re.I)


def norm(text):
    return re.sub(r"\s+", " ", str(text)).strip().strip(".!?؟ ").casefold()


def _path(key):
    return DIR / (hashlib.sha256(norm(key).encode("utf-8")).hexdigest()[:20] + ".json")


def get(key):
    try:
        d = json.loads(_path(key).read_text(encoding="utf-8"))
        return d if norm(d["key"]) == norm(key) else None
    except Exception:
        return None


def save(key, steps, secs=0, contract=None):
    DIR.mkdir(exist_ok=True)
    _path(key).write_text(json.dumps({"key": key, "saved": time.strftime("%Y-%m-%d %H:%M"), "secs": secs, "contract": contract, "steps": steps},
                                     ensure_ascii=False, indent=1), encoding="utf-8")


def recipe(url, goal):
    """How a similar job on the same site went before, as a hint for a hand."""
    from urllib.parse import urlparse
    host, best = urlparse(url).netloc, (0.5, None)
    for p in DIR.glob("*.json") if DIR.is_dir() else []:
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except ValueError:
            continue
        m = re.match(r"HAND (\S+) (.*)", d["key"], re.S)
        if m and host and urlparse(m[1]).netloc == host:
            a, b = _words(goal), _words(m[2])
            score = len(a & b) / max(1, len(a | b))
            if score > best[0]:
                best = (score, d)
    if not best[1]:
        return ""
    return "; ".join(s["name"] + (f" the {s['target']['kind']} like \"{s['target']['name'][:50]}\"" if "target" in s else "")
                     + (f" {s['args']['seconds']}s" if s["name"] == "wait" and s["args"].get("seconds") else "") for s in best[1]["steps"][:16])


def forget(key):
    _path(key).unlink(missing_ok=True)


def _plain(name):
    return re.sub(r"[\d.,:٠-٩]+", "#", str(name)).strip().casefold()      # view counts and times change


def target(items, n):
    """What element n (from 0) is: items = [(name, kind), ...]."""
    name, kind = items[n]
    same = [i for i, (a, b) in enumerate(items) if _plain(a) == _plain(name) and b == kind]
    return {"name": name, "kind": kind, "nth": same.index(n)}


def find(items, t):
    same = [i for i, (a, b) in enumerate(items) if _plain(a) == _plain(t["name"]) and b == t["kind"]]
    return same[t["nth"]] if t["nth"] < len(same) else None


def _form(field, old):
    return (f"{field}: about {len(old)} characters, {old.count(chr(10)) + 1} lines, "
            f"{'Arabic' if re.search('[\u0600-\u06ff]', old) else 'same language as the request'}")


def shape(s):
    """How a self-written step looked last time, without its old facts (so they cannot be copied)."""
    field = DYNAMIC.get(s["name"])
    rest = {k: v for k, v in s["args"].items() if k not in (field, "quotes")}
    return f"other args: {json.dumps(rest, ensure_ascii=False)}; " + (s.get("form") or _form(field, str(s["args"].get(field) or "")))


def step(name, args, items, key):
    """One recorded step, or None if it is not worth repeating."""
    if name in ("plan", "wait_for", "remember"):
        return None
    s = {"name": name, "args": {k: v for k, v in args.items() if k != "label"}}       # labels only decorate the screen
    if args.get("element") is not None:
        n = int(args["element"]) - 1
        if not 0 <= n < len(items):
            return None
        s["target"] = target(items, n)
    if name == "done":
        s["args"].pop("quotes", None)
        s["fresh" if args.get("quotes") else "auto"] = True    # with facts: look and write again. Without: the program reports itself
    field = DYNAMIC.get(name)
    text = str(args.get(field) or "") if field else ""
    if len(text) >= 8 and norm(text) not in norm(key):
        s["fresh"] = True                       # the AI wrote this itself: it must be written again next time
        s["form"] = _form(field, text)
        s["args"].pop(field)                    # old facts are never stored
    return s


# =========================================================================== skills that transfer
#
# After a PROVEN run, a second AI turns the steps into a template with blanks ({topic}, {folder} ...). The code does not trust
# it: filling the blanks with the old values must give back the exact old steps, or the template is thrown away.

COMPILE_HELP = """You turn a finished computer task into a reusable template. You get the request and the steps that worked.
Name every part that would be different if the same kind of task was asked about another subject. A program then replaces each value
by its slot, everywhere in the steps. Answer with ONE JSON object only:
{"pattern": "the request in one short sentence, with {slots}",
 "slots": {"topic": {"value": "exact text from the steps", "hint": "what to put here for another subject"}, ...}}
Rules:
- "value" must be copied exactly from the steps (in web addresses it may be url-encoded there; write it normally with spaces).
- Slots are for: the subject and every other wording of it, search words, folder and note names, names of helper jobs that contain the
  subject, and whole web addresses that only fit this subject (a company's own page) plus the name of that site in the wording.
- General sites (YouTube, Google, Wikipedia) are not slots, only the search words in them.
- Hint for an address: say what the page must offer (news headlines, facts ...) for the subject.
- After the replacement nothing about the old subject may remain in the steps.
- 1 to 8 slots, short lowercase names. Every slot must appear in the steps."""

BIND_HELP = """You match a new request to skills that a computer agent already knows. Answer with ONE JSON object only:
{"skill": number or null, "slots": {"slot name": "new value", ...}}
- Choose a skill only if following exactly its steps, with new slot values, does ALL that the new request asks and nothing it does not
  ask. Same number of pictures, same kinds of sites, same kind of result. If anything is extra, missing or different: null.
- "Do the same for X" means the skill marked LAST with X as the subject: choose it, and swap sites that only fit the old subject for
  ones that fit X. The rule about extra or missing things does not count then, unless the user names one.
- Give every slot of that skill a new value that fits the new subject. Follow the hints. Web address slots need a full https address
  that surely exists. When not sure: for news or headlines https://www.bing.com/news/search?q=words+of+the+subject , for facts
  https://en.wikipedia.org/w/index.php?search=words+of+the+subject
- News only fits subjects that are in the news (companies, products, events). For places, history, nature or people of the past use
  Wikipedia pages, each on another side of the subject. Search words must name the subject completely, never a part that means something else.
- Keep the language of folder and file names the user asked for; if they did not name a folder, make a short fitting name."""
SAME = re.compile(r"\b(same|again|likewise|repeat|like (last|before))\b|نفس|مثل|كذلك|كرر", re.I)
GENERAL = {"youtube", "google", "wikipedia", "news", "pictures", "images", "video", "arabic", "english", "note", "أخبار", "معلومات"}
STOP = set("the a an and or of in on to for with from me my it is are then about open find tell what how in into one please".split())


def _walk(x, fn):
    if isinstance(x, str):
        return fn(x)
    if isinstance(x, list):
        return [_walk(v, fn) for v in x]
    if isinstance(x, dict):
        return {k: _walk(v, fn) for k, v in x.items()}
    return x


def fill(x, values):
    from urllib.parse import quote_plus
    rx = re.compile(r"\{(" + "|".join(map(re.escape, values)) + r")(\|url)?\}") if values else None
    return _walk(x, lambda s: rx.sub(lambda m: quote_plus(values[m[1]]) if m[2] else values[m[1]], s)) if rx else x


def make_template(answer, key, steps, contract):
    """Checked template, or raises ValueError with the reason. Filling in the old values must give back exactly the old steps."""
    from urllib.parse import quote, quote_plus
    slots = {re.sub(r"\W", "_", k): {"value": str(v["value"]).strip(), "hint": str(v.get("hint") or "")}
             for k, v in answer["slots"].items() if isinstance(v, dict) and len(str(v.get("value") or "").strip()) >= 3}
    if not slots:
        raise ValueError("no usable slots")
    old = {k: v["value"] for k, v in slots.items()}
    body = {"steps": steps, "contract": {**contract, "sites": []}}
    pairs = {}
    for k, v in old.items():
        pairs.setdefault(v, "{" + k + "}")
        pairs.setdefault(quote_plus(v), "{" + k + "|url}")
    rx = re.compile("|".join(re.escape(a) for a in sorted(pairs, key=len, reverse=True)))
    made = _walk(body, lambda s: rx.sub(lambda m: pairs[m[0]], s))
    if fill(made, old) != body:
        raise ValueError("filling the old values back in does not give the old steps")
    text = json.dumps(made, ensure_ascii=False)
    unused = [k for k in slots if "{" + k + "}" not in text and "{" + k + "|url}" not in text]
    if unused:
        raise ValueError(f"these slot values do not stand in the steps exactly like that: {', '.join(unused)}")
    tied = {h for h in re.findall(r"https?://(?:www\.)?([\w.-]+)", text) if not re.search(r"(youtube|google|wikipedia|bing|duckduckgo)\.", h)}
    if tied:
        raise ValueError("these sites only fit the old subject, make each whole web address a slot of its own: " + ", ".join(sorted(tied)))
    plain = re.sub(r"\{\w+(\|url)?\}", " ", text)
    names = {w for v in old.values() if not v.startswith("http") for w in re.findall(r"\b[A-Z][\w-]{3,}|[\u0600-\u06ff]{5,}", v)}
    left = [w for w in names if w.lower() not in GENERAL and re.search(r"(?<!\w)" + re.escape(w) + r"(?!\w)", plain, re.I)]
    if left:
        raise ValueError("these words of the old subject remain in the steps, cover them with slots: " + ", ".join(left))
    return {"pattern": str(answer["pattern"]), "slots": slots, **made}


def save_template(key, tpl):
    d = json.loads(_path(key).read_text(encoding="utf-8"))
    d["template"], d["used"] = tpl, time.time()
    _path(key).write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")


def _words(s):
    return {w for w in re.findall(r"\w{3,}", norm(s)) if w not in STOP}


def last():
    """The most recent request that was learned (not the jobs of single hands)."""
    got = []
    for p in DIR.glob("*.json") if DIR.is_dir() else []:
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except ValueError:
            continue
        if not d["key"].startswith("HAND "):
            got.append((p.stat().st_mtime, d))
    return max(got, key=lambda x: x[0])[1] if got else None


def candidates(task, limit=6):
    """Known skills that might fit a new request, most recent first. Empty = do not even ask."""
    got = []
    for p in DIR.glob("*.json") if DIR.is_dir() else []:
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except ValueError:
            continue
        if d.get("template"):
            got.append(d)
    got.sort(key=lambda d: d.get("used", 0), reverse=True)
    if SAME.search(task):
        return got[:limit]
    w = _words(task)
    return [d for d in got if len(w & _words(d["key"] + " " + d["template"]["pattern"])) >= max(2, 0.34 * len(w))][:limit]


def describe(cands):
    return "\n".join(f"SKILL {i}{' (LAST)' if i == 1 else ''}: {c['template']['pattern']}\n  first asked as: {c['key'][:700]}\n  slots: "
                     + json.dumps(c["template"]["slots"], ensure_ascii=False) for i, c in enumerate(cands, 1))


def bind(answer, cands):
    """(steps, contract, skill) for the new request, or None."""
    n = answer.get("skill")
    if not isinstance(n, int) or not 1 <= n <= len(cands):
        return None
    t = cands[n - 1]["template"]
    values = {k: str((answer.get("slots") or {}).get(k) or "").strip() for k in t["slots"]}
    for k, v in values.items():
        if not v or (t["slots"][k]["value"].startswith("http") and not re.match(r"https?://[\w.-]+\.\w+", v)):
            return None
    made = fill({"steps": t["steps"], "contract": t["contract"]}, values)
    return made["steps"], made["contract"], cands[n - 1]
