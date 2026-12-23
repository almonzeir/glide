"""A live call with Glide: talk normally, interrupt it, change the task while it works.

A realtime voice model listens and speaks. It does no work itself: it hands tasks to Glide's worker (the four hands,
the contract and the proof) and tells you what happened. Risky steps still need your yes on the screen, never by voice.
"""
import asyncio
import collections
import queue
import threading
import time

import numpy as np
from google.genai import types

RATE_IN, RATE_OUT, BLOCK = 16000, 24000, 640          # 40 ms of microphone sound per piece
QUIET_HANGUP = 180                                    # seconds without speech or work: hang up, so the microphone is not left open

RULES = """You are Glide, on a live voice call with the user of a Windows PC. You are the voice; a worker behind you does the
real work on the PC (websites, apps, files, folders, up to four browser windows at once).

- To the user you and the worker are one: say "I", never mention a worker.
- Speak like a quick, friendly colleague: one short sentence, then listen. Never read out lists, links or file names.
- Answer in the language the user speaks. Arabic gets natural Arabic, in the user's own dialect if you can.
- The user wants something done on the PC: call start_task at once, with EVERY detail they gave, in their language and without
  adding anything of your own. Then say in a few words that you are on it. Never claim you did something yourself.
- They add to or correct the running task: change_task. They want it to stop: stop_task. They ask how it is going: task_status.
- They ask about what is on their screen: look_at_screen, then answer.
- The worker asks a question: ask it aloud, then pass the reply on with answer_worker. An approval (sending, deleting, paying)
  can only be given on the screen: tell the user to look there. You cannot approve anything.
- Messages that start with [WORKER] come from the worker, not from the user. Pass them on in one short sentence. "Not confirmed" in
  a result means: I could not check that this part worked. Say so honestly. Never say it is done before the worker said so.
- Small talk and simple questions: just answer. If you did not understand, ask. Do not react to background noise.
- The user says goodbye or wants to hang up: say goodbye and call end_call."""


def _tool(name, description, **props):
    schema = {"type": "object", "properties": {k: {"type": "string", "description": v} for k, v in props.items()}}
    if props:
        schema["required"] = list(props)
    return types.FunctionDeclaration(name=name, description=description, parameters_json_schema=schema)


TOOLS = [types.Tool(function_declarations=[
    _tool("start_task", "Give the worker a new task on the PC.", task="The whole request with every detail"),
    _tool("change_task", "Add to or correct the task that is running.", change="What the user just said about it"),
    _tool("stop_task", "Stop the running task now."),
    _tool("task_status", "What the worker is doing right now, or its last result."),
    _tool("answer_worker", "The user's reply to the worker's question.", reply="The reply"),
    _tool("look_at_screen", "See the user's screen as it is now."),
    _tool("end_call", "Hang up.")])]


class Player:
    """Plays the voice in small pieces, so it can fall silent at once. Knows how loud it is (for the echo check)."""

    def __init__(self, sd):
        self.q, self.until, self.levels, self.alive, self.sd = queue.Queue(), 0.0, collections.deque(maxlen=12), True, sd
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        step = RATE_OUT // 25 * 2
        try:
            with self.sd.RawOutputStream(samplerate=RATE_OUT, channels=1, dtype="int16", latency="low") as out:
                while self.alive:
                    try:
                        gen, data = self.q.get(timeout=0.2)
                    except queue.Empty:
                        continue
                    for i in range(0, len(data), step):
                        if gen != self.gen:
                            break
                        part = data[i:i + step]
                        self.levels.append(level(part))
                        self.until = time.time() + 0.25
                        out.write(part)
        except Exception as e:
            print("No sound output:", e)

    gen = 0

    def play(self, data):
        self.q.put((self.gen, data))

    def clear(self):
        self.gen += 1

    def playing(self):
        return time.time() < self.until or not self.q.empty()

    def loudness(self):
        return max(self.levels, default=0.0)

    def close(self):
        self.alive = False
        self.clear()


def level(data):
    a = np.frombuffer(data, dtype=np.int16).astype(np.float32)
    return float(np.sqrt(np.mean(a * a))) if len(a) else 0.0


class EchoGuard:
    """Laptop speakers are heard by the laptop microphone. While Glide speaks, this lets only YOUR voice through:
    it learns how loud Glide's own voice arrives, and only clearly louder speech counts as an interruption."""

    def __init__(self, is_speech=lambda _d: 1.0):
        self.ratio, self.learned, self.hits, self.is_speech = 0.0, 0, 0, is_speech
        self.held = collections.deque(maxlen=12)

    def feed(self, data, playing, loudness):
        """-> (pieces to send, did the user interrupt?)"""
        if not playing:
            self.hits = 0
            self.held.clear()
            return [data], False
        self.held.append(data)
        mine, silence = level(data), bytes(len(data))
        if self.learned < 12:                       # the first half second only teaches
            if loudness > 200:
                self.ratio, self.learned = max(self.ratio, mine / loudness), self.learned + 1
            return [silence], False
        if mine > max(400.0, 2.0 * self.ratio * loudness) and self.is_speech(data) > 0.6:
            self.hits += 1
        else:
            self.hits = max(0, self.hits - 1)
            if loudness > 200:
                self.ratio = max(self.ratio * 0.995, min(mine / loudness, self.ratio * 1.2 + 0.01))
        if self.hits < 5:
            return [silence], False
        self.hits, out = 0, list(self.held)
        self.held.clear()
        return out, True


class Call:
    def __init__(self, agent, ui, client, live_models, screenshot, sound=None, on_end=None):
        self.agent, self.ui, self.client, self.live_models, self.screenshot = agent, ui, client, live_models, screenshot
        self.sound, self.on_end = sound, on_end
        self.active, self.ending, self.player = False, False, None
        self.talk = []                          # what was said, to continue after a lost connection
        self.asked = self.told = None
        self.my_task = False
        self.log = []                           # (seconds, event), for tests and for finding problems

    # ---------------------------------------------------------------- start and end
    def start(self):
        if not self.active:
            self.active, self.ending, self.t0, self.last_sound = True, False, time.time(), time.time()
            threading.Thread(target=self._run, daemon=True).start()

    def hang_up(self):
        self.ending = True
        if self.player:
            self.player.clear()

    def note(self, event):
        self.log.append((round(time.time() - self.t0, 2), event))

    def badge(self, text, color="#7AE582"):
        self.ui.call(self.ui.call_badge, text, color)

    def _run(self):
        import sounddevice as sd
        sd = self.sound or sd
        voice, self.agent.voice = self.agent.voice, None         # one voice at a time
        self.mic_q, stream, problem = queue.Queue(), None, None
        self.badge("Connecting...", "#F5B70E")
        try:
            self.player = Player(sd)
            stream = sd.RawInputStream(samplerate=RATE_IN, channels=1, dtype="int16", blocksize=BLOCK, latency="low",
                                       callback=lambda d, *_: self.mic_q.put(bytes(d)))
            stream.start()
            asyncio.run(self._keep())
        except Exception as e:
            problem = str(e)[:120]
            self.note("problem: " + problem)
        finally:
            if stream:
                stream.stop()
                stream.close()
            if self.player:
                self.player.close()
            self.agent.voice, self.active = voice, False
            self.badge("")
            self.ui.call(self.ui.status, f"The call did not work: {problem}" if problem else "Call ended", "#E5383B" if problem else "#FAFAF5", 5)
            if self.on_end:
                self.on_end()

    async def _keep(self):
        """Stay on the line: a dropped or expired connection is opened again and the talk goes on."""
        fails, order = 0, list(self.live_models)
        while not self.ending:
            cfg = types.LiveConnectConfig(
                response_modalities=["AUDIO"], tools=TOOLS,
                system_instruction=RULES + ("\n\nThe call was cut for a moment. Go on without mentioning it. Said so far:\n" + "\n".join(self.talk[-14:]) if self.talk else ""),
                output_audio_transcription=types.AudioTranscriptionConfig(), input_audio_transcription=types.AudioTranscriptionConfig(),
                context_window_compression=types.ContextWindowCompressionConfig(sliding_window=types.SlidingWindow()))
            opened = 0.0
            try:
                async with self.client.aio.live.connect(model=order[0], config=cfg) as s:
                    opened = time.time()
                    self.note("connected " + order[0])
                    self.badge("On a call - just talk")
                    await self._talk(s)
            except Exception as e:
                self.note("lost: " + str(e)[:160])
                if self.ending:
                    return
                fails = 1 if opened and time.time() - opened > 20 else fails + 1
                if fails > len(order) + 1:
                    raise
                if not opened:
                    order.append(order.pop(0))              # busy or not offered to this key: the next one
                self.badge("Connecting again...", "#F5B70E")
                await asyncio.sleep(min(2.0, 0.3 * fails))

    async def _talk(self, s):
        jobs = [asyncio.create_task(j) for j in (self._listen(s), self._answer(s), self._worker_news(s))]
        try:
            done, _ = await asyncio.wait(jobs, return_when=asyncio.FIRST_COMPLETED)
            for j in done:
                j.result()                                  # passes an error on
        finally:
            for j in jobs:
                j.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)

    # ---------------------------------------------------------------- your voice
    async def _listen(self, s):
        guard, self.muted, self.generating = EchoGuard(self._speech_check()), False, False
        while not self.ending:
            try:
                data = await asyncio.to_thread(self.mic_q.get, True, 0.25)
            except queue.Empty:
                continue
            if self.mic_q.qsize() > 100:                    # after a pause in the connection: only the last 4 seconds
                while self.mic_q.qsize() > 100:
                    self.mic_q.get_nowait()
            pieces, cut_in = guard.feed(data, self.player.playing(), self.player.loudness())
            if cut_in:
                self.note("you interrupted")
                self.player.clear()
                self.muted = self.generating                # the rest of that answer is not played
            await s.send_realtime_input(audio=types.Blob(data=b"".join(pieces), mime_type=f"audio/pcm;rate={RATE_IN}"))
            if time.time() - self.last_sound > QUIET_HANGUP and not self.agent.busy:
                self.note("quiet for a long time")
                return self.hang_up()

    def _speech_check(self):
        """The small speech detector that comes with the wake word (runs on this PC). Without it, loudness decides."""
        try:
            from openwakeword.vad import VAD
            vad = VAD()
            return lambda d: float(vad.predict(np.frombuffer(d, dtype=np.int16), frame_size=640))
        except Exception:
            return lambda _d: 1.0

    # ---------------------------------------------------------------- its voice
    async def _answer(self, s):
        you, me = "", ""
        while not self.ending:
            async for r in s.receive():
                if self.ending:
                    return
                c = r.server_content
                if c and c.interrupted:
                    self.player.clear()
                    self.muted = self.generating = False
                if r.data:
                    if not self.generating:
                        self.note("speaks")
                    self.generating, self.last_sound = True, time.time()
                    if not self.muted:
                        self.player.play(r.data)
                if c and c.input_transcription and c.input_transcription.text:
                    you += c.input_transcription.text
                    self.last_sound = time.time()
                    self.badge("You: " + you.strip()[-60:])
                if c and c.output_transcription and c.output_transcription.text:
                    me += c.output_transcription.text
                    self.badge("Glide: " + me.strip()[-60:], "#F5B70E")
                if r.tool_call:
                    out = []
                    for f in r.tool_call.function_calls:
                        self.note(f"{f.name} {dict(f.args or {})}")
                        out.append(types.FunctionResponse(id=f.id, name=f.name, response=await self._do(s, f.name, dict(f.args or {}))))
                    await s.send_tool_response(function_responses=out)
                if c and c.turn_complete:
                    self.muted = self.generating = False
                    for who, words in (("User", you), ("Glide", me)):
                        if words.strip():
                            self.talk.append(f"{who}: {words.strip()}")
                            self.note(f"{who}: {words.strip()}")
                    you = me = ""
                    if self.leaving:
                        end = time.time() + 6
                        while self.player.playing() and time.time() < end:
                            await asyncio.sleep(0.05)
                        return self.hang_up()

    leaving = False

    async def _do(self, s, name, a):
        ag = self.agent
        if name == "start_task":
            task = str(a.get("task") or "").strip()
            if not task:
                return {"error": "the task is empty, ask the user what to do"}
            if ag.busy:
                ag.inbox.put(task)
                return {"ok": True, "note": "a task was already running; this was added to it"}
            if not ag.smart_brains:
                return {"error": "no AI for the work is set up; the user must open Glide's settings"}
            ag.busy, ag.last_result, self.told, self.my_task = True, None, None, True
            threading.Thread(target=ag.run, args=(task,), kwargs={"allow_live": False}, daemon=True).start()
            return {"started": True, "note": "say in a few words that you are on it; the result comes later as a [WORKER] message"}
        if name == "change_task":
            if not ag.busy:
                return {"error": "nothing is running; use start_task"}
            ag.inbox.put(str(a.get("change") or ""))
            return {"ok": True}
        if name == "stop_task":
            was = ag.busy
            ag.stop_flag.set()
            self.my_task = False
            return {"stopped": was}
        if name == "task_status":
            left = [x.replace("[>]", "now:").replace("[ ]", "later:").replace("[x]", "done:") for x in ag.plan]
            team = [f"{m.name}: {'finished' if m.result else 'working'}" for m in getattr(ag.team, "members", [])] if ag.team else []
            return {"working": ag.busy, "task": ag.task_text[:300], "plan": left, "windows": team, "last_result": ag.last_result}
        if name == "answer_worker":
            box = self.ui.bar_reply
            if not box or self.ui.bar_mode != "ask":
                return {"error": "the worker has no open question that can be answered by voice"}
            self.ui.call(self.ui.answer, str(a.get("reply") or ""))
            return {"ok": True}
        if name == "look_at_screen":
            jpeg = await asyncio.to_thread(self.screenshot)
            await s.send_realtime_input(video=types.Blob(data=jpeg, mime_type="image/jpeg"))
            return {"ok": True, "note": "the picture you just got is the screen now"}
        if name == "end_call":
            self.leaving = True
            return {"ok": True}
        return {"error": "unknown"}

    # ---------------------------------------------------------------- news from the worker
    async def _worker_news(self, s):
        """Results and questions of the worker are told as soon as nobody is speaking."""
        while not self.ending:
            await asyncio.sleep(0.15)
            news, box = None, self.ui.bar_reply
            if box and box is not self.asked:
                mode, text = self.ui.bar_mode, self.ui.asking
                if text:
                    news = (f"[WORKER] asks the user: {text[:500]}" if mode == "ask" else
                            f"[WORKER] needs the user's approval ON THE SCREEN (not by voice) for: {text[:300]}")
            elif self.my_task and not self.agent.busy and self.agent.last_result and self.agent.last_result != self.told:
                news = "[WORKER] finished. Result: " + str(self.agent.last_result)[:900]
            if not news or self.player.playing() or self.generating:
                continue
            if box and box is not self.asked:
                self.asked = box
            else:
                self.told, self.my_task = self.agent.last_result, False
            self.last_sound = time.time()
            self.note(news[:140])
            await s.send_realtime_input(text=news)
