"""Contract first, proof last.

Before the work starts, the request becomes a small contract: what must exist at the end. The AI cannot close a task by
saying "done"; plain code looks at the results (files on disk, folder content, exact words from the page) and closes it.
What is missing goes back as a precise to-do. Only proven work becomes a skill.
"""
import io
import json
import pathlib
import re
import unicodedata

from PIL import Image, ImageStat

CONTRACT_HELP = """Read the user's request and list what must exist when it is finished. Answer with ONE JSON object only:
{"pictures": how many pictures to collect, "screenshots": how many screenshots, "notes": how many text files/notes to save,
 "note_language": language the notes must be written in, in English ("Arabic", "English" ...), or null if not said,
 "folder": name of the folder to put things in or null, "facts": how many separate facts, numbers or headlines must be reported from
 websites or from the screen, "sites": ["domains the user named, or youtube.com / wikipedia.org if named"]}
Count only what the request really asks for; use 0, null or [] when it does not ask. Translating or choosing words is not a fact.
A question with one answer is 1 fact. "3 headlines from A and 3 from B" is 6. Never add things the user did not ask for."""
EMPTY = {"pictures": 0, "screenshots": 0, "notes": 0, "note_language": None, "folder": None, "facts": 0, "sites": []}
DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹٫", "01234567890123456789.")


def first_object(text):
    dec, i = json.JSONDecoder(), text.find("{")
    while i >= 0:
        try:
            d, _ = dec.raw_decode(text[i:])
            if isinstance(d, dict):
                return d
        except ValueError:
            pass
        i = text.find("{", i + 1)
    raise ValueError("no JSON object")


def clean(d):
    """A contract with the right types, whatever the AI wrote."""
    out = dict(EMPTY)
    for k in ("pictures", "screenshots", "notes", "facts"):
        try:
            out[k] = max(0, min(30, int(d.get(k) or 0)))
        except (TypeError, ValueError):
            pass
    out["note_language"] = str(d["note_language"]).strip().title() if d.get("note_language") else None
    out["folder"] = str(d["folder"]).strip() if d.get("folder") else None
    out["sites"] = [re.sub(r"^(https?://)?(www\.)?", "", str(s)).split("/")[0].lower() for s in d.get("sites") or [] if "." in str(s)][:6]
    return out


# ------------------------------------------------------------------ pictures
def picture_print(img):
    """A small fingerprint: near-identical pictures get near-identical prints, at any size."""
    g = img.convert("L").resize((17, 16), Image.LANCZOS)
    px = list(g.getdata())
    return sum(1 << (y * 16 + x) for y in range(16) for x in range(16) if px[y * 17 + x] > px[y * 17 + x + 1])


def picture_problem(img, seen=()):
    """Why this picture is not worth keeping, or None. seen = {fingerprint: name}."""
    if min(img.size) < 120 or max(img.size) < 280:
        return f"too small ({img.width}x{img.height}): open the big preview first"
    if max(ImageStat.Stat(img.convert("L").resize((64, 64))).stddev) < 4:
        return "it is an empty, one-colour picture"
    p = picture_print(img)
    for q, name in dict(seen).items():
        if bin(p ^ q).count("1") <= 14:
            return f"it is the same picture as {name}: choose a different one"
    return None


# ------------------------------------------------------------------ words
SCRIPTS = {"Arabic": "\u0600-\u06ff", "Persian": "\u0600-\u06ff", "Urdu": "\u0600-\u06ff", "Russian": "\u0400-\u04ff", "Hebrew": "\u0590-\u05ff",
           "Hindi": "\u0900-\u097f", "Chinese": "\u4e00-\u9fff", "Japanese": "\u3040-\u30ff\u4e00-\u9fff", "Korean": "\uac00-\ud7af", "Thai": "\u0e00-\u0e7f"}


def right_language(text, language):
    """Is the text mostly in the script of that language? Names and titles may stay in Latin letters."""
    if not language:
        return True
    letters = [c for c in text if c.isalpha()]
    other = sum(bool(re.match("[" + SCRIPTS[language] + "]", c)) for c in letters) if language in SCRIPTS else 0
    if language in SCRIPTS:
        return other >= 0.15 * len(letters)          # original titles may stand beside the translation
    return not any(len(re.findall("[" + r + "]", text)) > 0.5 * max(1, len(letters)) for r in SCRIPTS.values())


def norm(s):
    s = unicodedata.normalize("NFKC", str(s)).translate(DIGITS).casefold()
    s = re.sub(r"[\u064b-\u065f\u0640\u200e\u200f]", "", s)          # Arabic marks
    s = re.sub(r"(?<=\d)[,٬](?=\d)", "", s)                             # 1,234 = 1234
    return " ".join(re.findall(r"\w+(?:\.\d+)?", s))


def quoted(quote, source):
    """Do these words really stand in the source? Small slips are allowed, a changed number is not."""
    q, s = norm(quote), norm(source)
    if len(q) < 2:
        return False
    if f" {q} " in f" {s} ":
        return True
    words, src = q.split(), s.split()
    if len(words) < 4:
        return False
    nums, span = {w for w in words if w[0].isdigit()}, int(len(words) * 1.6) + 2
    rare = min(set(words), key=lambda w: src.count(w) or 10 ** 6)
    for i in [i for i, w in enumerate(src) if w == rare][:60]:
        near = set(src[max(0, i - span):i + span])
        # with numbers: the numbers must be right, the words around them may be shortened. Without: nearly every word must match
        if nums <= near and sum(w in near for w in words) / len(words) >= (0.7 if any(len(n) > 2 for n in nums) else 0.9):
            return True
    return False


def loose_numbers(text, sources):
    """Numbers in the text that stand in none of the sources."""
    have = set(re.findall(r"\d+(?:\.\d+)?", " ".join(norm(s) for s in sources)))
    out = []
    for n in re.findall(r"\d+(?:\.\d+)?", norm(re.sub(r"(?m)^\s*[\d٠-٩]+[.)\-]\s", " ", text))):
        if len(n) > 1 and n not in have and n not in out:
            out.append(n)
    return out


def same_file(path, folder):
    """A file in the folder with exactly the same content, or None."""
    size = path.stat().st_size
    return next((f for f in pathlib.Path(folder).iterdir() if f.is_file() and f.stat().st_size == size and f.read_bytes() == path.read_bytes()), None)


# ------------------------------------------------------------------ the check
def check(contract, files, folder, quotes, sources, visited):
    """Returns [(label, ok, what is missing)]. files = [(path, kind)], sources = texts the program itself read."""
    good = []
    for path, kind in files:
        try:
            path = pathlib.Path(path)
            if kind != "note":
                with Image.open(path) as im:
                    im.verify()
            elif not path.read_text(encoding="utf-8-sig").strip():
                continue
            good.append((path, kind))
        except Exception:
            pass
    out = []
    for key, kind, word in (("pictures", "picture", "picture"), ("screenshots", "screenshot", "screenshot"), ("notes", "note", "note")):
        want, have = contract[key], sum(k == kind for _, k in good)
        if want:
            out.append((f"{have} {word}{'s' * (have != 1)}" + (f" of {want}" if have < want else ""), have >= want,
                        f"{want - have} more {word}(s) must be saved"))
    lang = contract.get("note_language")
    if lang and contract["notes"]:
        texts = [p.read_text(encoding="utf-8-sig") for p, k in good if k == "note"]
        fine = bool(texts) and all(right_language(t, lang) for t in texts)
        out.append((f"written in {lang}", fine, f"the note must be written in {lang} (translate the facts, names may stay): save it again under the same name"))
    if contract["folder"] or folder:
        inside = {p.name for p in pathlib.Path(folder).iterdir()} if folder and pathlib.Path(folder).is_dir() else set()
        there = sum(p.name in inside or same_file(p, folder) is not None for p, _ in good)
        ok = bool(folder) and there == len(good) and there > 0
        out.append((f"{there} files in the folder", ok, f"the folder must be opened with open_folder and hold all {len(good)} collected files"))
    if contract["facts"]:
        proven = list(dict.fromkeys(norm(q) for q in quotes if any(quoted(q, s) for s in sources)))
        n, want = len(proven), contract["facts"]
        out.append((f"{min(n, want)} fact{'s' * (want != 1)} found on the page" + (f" of {want}" if n < want else ""), n >= want,
                    f"{want - n} fact(s) have no proof: read the page, then give the exact words from it in quotes"))
    if contract["sites"]:
        gone = [s for s in contract["sites"] if not any(s in v.lower() for v in visited)]
        out.append((f"{len(contract['sites']) - len(gone)} site{'s' * (len(contract['sites']) != 1)} opened", not gone,
                    "not opened yet: " + ", ".join(gone)))
    return out
