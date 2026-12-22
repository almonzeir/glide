"""Tests tidy.py on a fake copy: same names as the real Downloads, tiny content. The real folder is only listed."""
import pathlib, sys, tempfile, os, time
import tidy
real = pathlib.Path.home() / "Downloads"
tmp = pathlib.Path(tempfile.mkdtemp()); tidy.LOGS = tmp / "logs"; d = tmp / "Downloads"; d.mkdir()
old = time.time() - 9999
for i, f in enumerate(real.iterdir()):
    if f.is_file():
        (d / f.name).write_bytes(f"{i}-{f.name}".encode()); os.utime(d / f.name, (old, old))
    else:
        (d / f.name).mkdir(); (d / f.name / "inside.png").write_bytes(b"x")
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
back, bad = tidy.undo(d); assert snap() == before and not bad, bad; print("undo put back", back, "- identical to before. tidy OK")
