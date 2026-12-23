"""Tests tidy.py on a made-up Downloads folder in a temporary place. Your own files are never read."""
import pathlib, sys, tempfile, os, time
import tidy
tmp = pathlib.Path(tempfile.mkdtemp()); tidy.LOGS = tmp / "logs"; d = tmp / "Downloads"; d.mkdir()
old = time.time() - 9999
KINDS = ("jpg", "jpeg", "png", "webp", "mp4", "mov", "ogg", "mp3", "wav", "pdf", "docx", "pptx", "xlsx", "txt", "zip", "rar", "exe", "msi")
NAMES = [f"{n}.{k}" for k in KINDS for n in ("photo", "photo (1)", "صورة العائلة", "Meeting notes 2026", "a.b.c")]
NAMES += [".env.example", "package.json", "index.html", "desktop.ini", "half finished.png.crdownload", "~$open.docx", "my-firebase-adminsdk-x.json", "no extension"]
for i, name in enumerate(NAMES):
    (d / name).write_bytes(f"{i}-{name}".encode()); os.utime(d / name, (old, old))
for name in ("my project", "old photos"):
    (d / name).mkdir(); (d / name / "inside.png").write_bytes(b"x")
def snap(): return {str(p.relative_to(d)): p.read_bytes() for p in d.rglob("*") if p.is_file()}
before, dirs = snap(), [p.name for p in d.iterdir() if p.is_dir()]
real_ctime = tidy.time.time; tidy.time.time = lambda: real_ctime() + 999      # the fakes were made just now
moves, stay = tidy.plan(d); print("plan:", tidy.counts(moves, d)); print("stay:", [f.name for f in stay])
tidy.time.time = real_ctime
clash = moves[0][1]; clash.parent.mkdir(parents=True, exist_ok=True); clash.write_bytes(b"mine"); lock = open(moves[5][0], "rb")
moved, skipped, log = tidy.apply(d, moves); lock.close(); print("moved", len(moved), "skipped", [(a.name, w) for a, w in skipped])
assert clash.read_bytes() == b"mine", "overwrote a file"
clash.unlink(); assert len(skipped) == 2 and all(ok for _, ok, _ in tidy.check(moved, stay, dirs, d))
assert sorted(snap().values()) == sorted(before.values()), "content changed"
back, bad = tidy.undo(d); assert snap() == before and not bad, bad; assert {".env.example", "package.json", "~$open.docx", "my-firebase-adminsdk-x.json"} <= {f.name for f in stay}
print("undo put back", back, "- identical to before. tidy OK")
