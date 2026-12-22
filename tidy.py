"""Tidy a messy folder: loose files go into clear folders. Nothing is deleted, nothing is overwritten, folders that were
already there are never touched, and every move is written down first, so undo() puts everything back."""
import hashlib
import json
import os
import pathlib
import re
import time

LOGS = pathlib.Path(__file__).resolve().parent / "logs" / "tidy"
KINDS = {
    "Pictures": "jpg jpeg png webp gif bmp heic svg tif tiff avif",
    "Videos": "mp4 mov mkv avi webm m4v wmv mpg",
    "Audio": "mp3 ogg opus wav m4a aac flac wma amr",
    "Documents/PDF": "pdf", "Documents/Word": "doc docx odt rtf", "Documents/Slides": "ppt pptx key", "Documents/Sheets": "xls xlsx ods csv",
    "Documents/Notes": "txt md", "Documents/Notebooks": "ipynb tex", "Documents/Contacts": "vcf",
    "Apps": "exe msi apk msix appx", "Zips": "zip rar 7z tar gz",
}
BY_EXT = {"." + e: k for k, v in KINDS.items() for e in v.split()}
STAY = {"readme.md", "requirements.txt", "license.txt"}          # belong to code; other code files have no kind and stay as well


def kind_of(f):
    ext, name = f.suffix.lower(), f.name.lower()
    if name in STAY or name.startswith((".", "~$")):
        return None
    kind = BY_EXT.get(ext)
    if ext in (".mpeg", ".mpga"):                                   # WhatsApp calls sound files .mpeg too
        kind = "Audio" if re.search(r"audio|ptt|\.mp3|voice", name) or f.stat().st_size < 8e6 else "Videos"
    if not kind:
        return None
    if name.startswith("whatsapp"):
        return kind + ("/WhatsApp voice notes" if kind == "Audio" else "/WhatsApp" if "/" not in kind else "")
    if kind == "Pictures" and re.match(r"screenshot|screen shot|لقطة", name):
        return "Pictures/Screenshots"
    return kind


def _free(path, taken):
    """A name that is not used yet: never overwrite."""
    p, i = path, 2
    while p.exists() or str(p).casefold() in taken:
        p, i = path.with_name(f"{path.stem} - {i}{path.suffix}"), i + 1
    taken.add(str(p).casefold())
    return p


def plan(folder):
    """[(from, to)] and what stays, without changing anything."""
    folder = pathlib.Path(folder)
    moves, stay, taken, now = [], [], set(), time.time()
    for f in sorted((x for x in folder.iterdir() if x.is_file()), key=lambda x: x.name.casefold()):
        st = f.stat()
        kind = None if st.st_file_attributes & 0x6 or now - st.st_mtime < 60 and now - st.st_ctime < 60 else kind_of(f)   # hidden, system, still arriving
        if kind:
            moves.append((f, _free(folder / kind / f.name, taken)))
        else:
            stay.append(f)
    moves.sort(key=lambda m: str(m[1].parent))
    return moves, stay


def counts(moves, folder):
    out = {}
    for _, to in moves:
        k = to.relative_to(folder).parts[0]
        out[k] = out.get(k, 0) + 1
    return dict(sorted(out.items(), key=lambda x: -x[1]))


def copies(files):
    """Files with exactly the same content: (how many are extra, their bytes)."""
    size, extra, waste = {}, 0, 0
    for f in files:
        size.setdefault(f.stat().st_size, []).append(f)
    for n, group in size.items():
        if n and len(group) > 1:
            seen = set()
            for f in group:
                h = hashlib.blake2b()
                with open(f, "rb") as fh:
                    while b := fh.read(1 << 22):
                        h.update(b)
                if h.digest() in seen:
                    extra, waste = extra + 1, waste + n
                seen.add(h.digest())
    return extra, waste


def apply(folder, moves, on_move=None, stop=None, pace=0.0):
    """Move the files. Returns (moved, skipped, log file)."""
    folder = pathlib.Path(folder)
    LOGS.mkdir(parents=True, exist_ok=True)
    log = LOGS / f"{time.strftime('%Y%m%d-%H%M%S')}.jsonl"
    moved, skipped = [], []
    new = sorted({d for _, to in moves for d in to.parents if folder in d.parents and not d.exists()})
    with open(log, "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"folder": str(folder), "made": [str(d) for d in new]}, ensure_ascii=False) + "\n")
        for a, b in moves:
            if stop and stop.is_set():
                break
            try:
                size = a.stat().st_size
                b.parent.mkdir(parents=True, exist_ok=True)
                fh.write(json.dumps({"from": str(a), "to": str(b), "size": size}, ensure_ascii=False) + "\n")
                fh.flush()
                os.rename(a, b)                  # same disk: instant, and it fails instead of overwriting
                moved.append((a, b, size))
            except OSError as e:
                skipped.append((a, "open in another program" if getattr(e, "winerror", 0) == 32 else str(e)[:80]))
                continue
            if on_move:
                on_move(len(moved), b)
            time.sleep(pace)
    return moved, skipped, log


def check(moved, stay, folders_before, folder):
    """[(label, ok, missing)] - looks at the disk, not at what we think we did."""
    lost = [a.name for a, b, size in moved if not b.is_file() or b.stat().st_size != size]
    gone = [d for d in folders_before if not (pathlib.Path(folder) / d).is_dir()]
    return [(f"{len(moved) - len(lost)} files sorted", not lost and bool(moved), "files missing: " + ", ".join(lost[:5])),
            ("0 files lost" if not lost else f"{len(lost)} files lost", not lost and all(f.exists() for f in stay), "check the log"),
            (f"{len(folders_before) - len(gone)} old folders untouched", not gone, "folders missing: " + ", ".join(gone[:5]))]


def undo(folder):
    """Put the last tidy of this folder back. Returns (put back, problems)."""
    for log in sorted(LOGS.glob("*.jsonl"), reverse=True):
        rows = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]
        if pathlib.Path(rows[0]["folder"]) != pathlib.Path(folder):
            continue
        back, bad = 0, []
        for r in reversed(rows[1:]):
            a, b = pathlib.Path(r["from"]), pathlib.Path(r["to"])
            if not b.exists():
                if not a.exists():
                    bad.append(b.name)
                continue
            try:
                os.rename(b, a)
                back += 1
            except OSError:
                bad.append(b.name)
        for d in sorted(rows[0]["made"], key=len, reverse=True):
            try:
                os.rmdir(d)                      # only if empty
            except OSError:
                pass
        if not bad:
            log.rename(log.with_suffix(".undone"))
        return back, bad
    return 0, ["nothing to undo"]
