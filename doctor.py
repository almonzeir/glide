"""Setup check: what works, what is missing and how to fix it.  python glide.py --doctor [--ping] [--json]"""
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent / "lib"))       # packages the installer put next to Glide
import models

OK, WARN, MISSING = "ok", "warning", "missing"


def checks(cfg, ping=False):
    import glide
    rows = []

    def add(name, state, text, fix=""):
        rows.append({"name": name, "state": state, "text": text, "fix": fix})

    v = sys.getwindowsversion()
    add("Windows", OK if v.build >= 22000 else WARN, f"build {v.build}", "" if v.build >= 22000 else "Glide is tested on Windows 11 only.")
    try:
        import browser
        exe = browser._chrome()      # Chrome, or Edge
        found = bool(exe) and pathlib.Path(exe).exists()
    except Exception:
        found = False
    add("Browser", OK if found else MISSING, "found" if found else "not found", "" if found else "Install it from google.com/chrome")
    smart = []
    try:
        smart, _, gem = glide.make_brains()
    except Exception as e:
        gem = None
        add("AI", MISSING, str(e)[:160], "Open Settings and choose an AI.")
    if smart:
        add("AI", OK, " then ".join(b.name for b in smart))
    elif not any(r["name"] == "AI" for r in rows):
        add("AI", MISSING, "none is set up", "Open Settings and choose an AI.")
    if smart and ping:
        try:
            b = glide.make_ai(plain="Answer with ONE JSON object only.") or smart[0]
            if hasattr(b, "ask"):
                good = isinstance(b.ask('Answer exactly {"ok": true}'), dict)
            else:
                import io
                from PIL import Image
                buf = io.BytesIO()
                Image.new("RGB", (64, 64), "white").save(buf, "JPEG")
                good = bool(b.step("TASK: say hello with done.", buf.getvalue())[1])
            add("AI answer", OK if good else WARN, "it answered" if good else "the answer was not readable")
            b is not smart[0] and b.close()
        except Exception as e:
            add("AI answer", MISSING, str(e)[:160], "Check the key, the model name and your internet.")
    for b in smart:
        hasattr(b, "close") and b.close()
    add("Voice", OK if gem else WARN, "ready" if gem else "off, typing still works", "" if gem else "Voice needs a free Gemini key (aistudio.google.com/apikey).")
    try:
        import sounddevice as sd
        name = sd.query_devices(kind="input")["name"]
        add("Microphone", OK, name)
    except Exception:
        add("Microphone", WARN, "none found", "Connect one, or allow it in Windows Settings > Privacy > Microphone.")
    try:
        import importlib.util           # only look for the files: importing it is slow
        have = any((pathlib.Path(importlib.util.find_spec("openwakeword").origin).parent / "resources" / "models").glob("hey_jarvis*.onnx"))
    except Exception:
        have = False
    add('"Hey Jarvis"', OK if have else WARN, "ready" if have else "listening model missing", "" if have else "Run setup.bat again.")
    return rows


def main(cfg, args):
    rows = checks(cfg, "--ping" in args)
    if "--json" in args:
        print(json.dumps({"healthy": all(r["state"] != MISSING for r in rows), "checks": rows}, ensure_ascii=False, indent=1))
    else:
        for r in rows:
            print(f"[{r['state']:^7}] {r['name']}: {r['text']}" + (f"  ->  {r['fix']}" if r["fix"] else ""))
    return 0 if all(r["state"] != MISSING for r in rows) else 1


if __name__ == "__main__":
    if "--voice-files" in sys.argv:          # used by the installer
        import glide
        glide.get_voice()
