"""Quick checks of the parts that do not need the screen: python test_core.py"""
import pathlib, sys, tempfile
sys.path[:0] = [str(pathlib.Path(__file__).parent / "lib"), str(pathlib.Path(__file__).parent)]
import proof as p, skills as k
from PIL import Image, ImageDraw
src = "Population (2024) 34,058,800. Independence was declared on 31 August 1957 in Kuala Lumpur."
assert p.quoted("34,058,800", src) and p.quoted("declared on ٣١ August 1957", src)
assert not p.quoted("34,158,800", src) and not p.quoted("Independence was declared on 31 August 1967 in Kuala Lumpur", src)
assert p.loose_numbers("1. في 31 أغسطس 1957\n2. السكان 99", [src]) == ["99"]
def pic(n, size=(600, 400)):
    im = Image.new("RGB", size, "white"); d = ImageDraw.Draw(im)
    for i in range(9): d.rectangle([(i * n * 37) % size[0], (i * n * 53) % size[1], (i * n * 37) % size[0] + 90, (i * n * 53) % size[1] + 70], fill=((i * 40) % 255, n * 9 % 255, 90))
    return im
a, b = pic(3), pic(7)
assert p.picture_problem(a.resize((300, 200)), {p.picture_print(a): "a"}) and not p.picture_problem(b, {p.picture_print(a): "a"})
assert p.picture_problem(Image.new("RGB", (500, 500), "red")) and p.picture_problem(pic(3, (90, 90)))
d = pathlib.Path(tempfile.mkdtemp()); (d / "n.txt").write_text("x", encoding="utf-8")
c = p.clean({"notes": "1", "folder": "F", "facts": 1, "sites": ["https://www.wikipedia.org/x"]})
assert [x[1] for x in p.check(c, [(d / "n.txt", "note")], d, ["34,058,800"], [src], ["https://en.wikipedia.org/wiki/M"])] == [True] * 4
assert [x[1] for x in p.check(c, [(d / "gone.txt", "note")], None, ["35 million"], [src], [])] == [False] * 4
steps = [{"name": "hands", "args": {"jobs": [{"name": "YouTube", "url": "https://www.youtube.com/results?search_query=OpenAI+Skydive+demo", "goal": "Find OpenAI Skydive"}]}},
         {"name": "open_folder", "args": {"name": "AI news"}}]
ans = {"pattern": "Collect {topic} into {folder}", "slots": {"topic": {"value": "OpenAI Skydive"}, "folder": {"value": "AI news"}}}
con = p.clean({"folder": "AI news"})
t = k.make_template(ans, "x", steps, con)
got = k.bind({"skill": 1, "slots": {"topic": "Nubian pyramids", "folder": "أهرامات"}}, [{"template": t}])
assert got[0][0]["args"]["jobs"][0]["url"].endswith("Nubian+pyramids+demo") and got[1]["folder"] == "أهرامات"
assert k.bind({"skill": 1, "slots": {"topic": "x"}}, [{"template": t}]) is None
try: k.make_template(ans, "x", steps + [{"name": "x", "args": {"g": "openai page"}}], con); raise SystemExit("leftover not caught")
except ValueError: pass
try: k.make_template(ans, "x", steps + [{"name": "x", "args": {"g": "https://openai.com/n"}}], con); raise SystemExit("tied site not caught")
except ValueError as e: assert "openai.com" in str(e)
s = k.step("save_note", {"name": "n", "text": "سطر أول طويل"}, [], "task")
assert s["fresh"] and "text" not in s["args"] and "Arabic" in k.shape(s)
ev = "Mount Everest is Earth's highest mountain. Its elevation was most recently measured in 2020 as 8,848.86 m (29,031 ft 8+1/2 in)."
assert p.quoted("elevation most recently measured 8,848.86 m", ev) and not p.quoted("elevation most recently measured 8,948.86 m", ev)
assert p.right_language("تقديم Claude Opus 5.6 و Claude Sonnet 5.6 في ديسمبر، وتحديث دستور النموذج", "Arabic") and not p.right_language("أخبار: Introducing Claude Opus 5.6 and Claude Sonnet 5.6, Updating the constitution, Opening an office in Canada", "Arabic")
assert p.right_language("Hello there", "English") and not p.right_language("مرحبا بكم جميعا", "English") and p.right_language("x", None)
print("core checks OK")
