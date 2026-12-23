<p align="center"><img src="assets/hero.svg" width="100%" alt="Glide. One request. Four hands. Proof at the end."></p>

<h3 align="center">The Windows agent that does four things at once, and has to prove it's done.</h3>

<p align="center">
<img alt="Windows 11" src="https://img.shields.io/badge/Windows-11-F5B70E?style=flat-square&labelColor=0E0E0C">
<img alt="Any model" src="https://img.shields.io/badge/AI-any%20model-4CC9F0?style=flat-square&labelColor=0E0E0C">
<a href="https://github.com/almonzeir/glide/actions/workflows/tests.yml"><img alt="Tests" src="https://img.shields.io/github/actions/workflow/status/almonzeir/glide/tests.yml?style=flat-square&labelColor=0E0E0C&label=tests"></a>
<img alt="MIT license" src="https://img.shields.io/badge/License-MIT-7AE582?style=flat-square&labelColor=0E0E0C">
</p>

<p align="center"><a href="#start">Start</a> · <a href="#try-these">Try these</a> · <a href="#how-it-works">How it works</a> · <a href="#safety">Safety</a> · <a href="#honest-limits">Honest limits</a></p>

Say what you want. Glide opens up to **four windows at the same time**, works in all of them, puts the results in a folder, and then **code checks the work** before it may say "done".

<p align="center"><img src="assets/four-hands.png" width="100%" alt="A real run: four hands working on YouTube, Google Images, Anthropic and OpenAI at once"></p>
<p align="center"><sub>A real run, not a mockup. Each hand has its own colour, pointer and label.</sub></p>

## What makes it different

**🖐 Four hands.** Independent web jobs run side by side, each with its own window and its own AI.

**🧾 Proof, not promises.** Your request becomes a contract before the work starts. At the end, code looks at the disk and the page: are there 3 pictures, is any of them a copy, is the note in Arabic, do those exact words stand on the page? What is missing goes back to be finished.

**📞 A live call.** Talk to it like a colleague. It answers in about half a second, works while you talk, takes *"also add a video"* in the middle of a job and tells you when it's done. You can interrupt it any time.

**🧠 It learns the job, not the clicks.** Ask once for news about a product. Then say *"now do the same for the Nubian pyramids"*.

**🧹 It tidies your Downloads.** Hundreds of loose files go into clear folders in one step. Nothing is deleted, and *"undo the tidy"* puts everything back.

**🌍 It understands Arabic and English.** اكتب طلبك بالعربية، وسيجيبك بالعربية.

## How fast

<p align="center"><img src="assets/times.svg" width="100%" alt="Similar four-site jobs: 114 seconds before, 48 seconds with four hands, 30 seconds with no queue"></p>

One or two runs each, with Claude Haiku. Your internet and PC will change the numbers. Run `bench.py` to measure your own.

## Start

Open **PowerShell** on Windows 11 and paste this line. You don't need Python or admin rights.

```powershell
irm https://raw.githubusercontent.com/almonzeir/glide/main/install.ps1 | iex
```

Glide opens its settings if no AI is ready yet. Pick one:

| AI | Cost | Good to know |
|---|---|---|
| **Claude Haiku** through your own [Claude Code](https://code.claude.com) login | Your Claude plan | Recommended. Almost all testing was done with it |
| **Gemini** | Free key, with limits | Also turns on voice |
| **Your own key**: OpenRouter, Anthropic, OpenAI, Google, DeepSeek or another server | What your provider charges | Choose a model that understands pictures |
| **A model on your PC** with Ollama or LM Studio | Free | Your screen stays on your PC. Slower |

Run the same line again to update. Your settings, history and learned jobs stay.

| Press | To |
|---|---|
| `Ctrl` `Alt` `G` | Type a task |
| "Hey Jarvis" | Start a live call without touching the keyboard |
| `Esc` `Esc` | Stop at once |
| `Ctrl` `Alt` `M` | Start or end a live call |
| `Ctrl` `Alt` `H` | Turn listening on or off |

## You decide how much it may do

<img src="assets/settings.png" width="460" align="right" alt="Glide settings: do it, show me first, teach me, ask me before every step">

**Do it.** Glide does the task.

**Show me first.** You see the steps it would start with. Nothing happens until you say yes.

**Teach me.** Glide points, you click. Good for learning a new app.

**Ask me before every step.** The strictest choice. Every action that changes something waits for you.

Change it from the Glide icon next to the clock. You'll also find your past tasks there, with **Run again**, and **Check my setup**, which tells you what is missing and how to fix it.

<br clear="right">

## Try these

```text
Collect news about SpaceX into a folder called SpaceX: play a YouTube video and take a screenshot,
save 3 pictures from Google, and write the 3 newest headlines from Bing News in a short note.
```
```text
Now do the same for the James Webb telescope
```
```text
Which is higher, Mount Everest or Kilimanjaro, and by how many meters? Check both on Wikipedia.
```
```text
Go to my Downloads and arrange all the mess
```

## How it works

<p align="center"><img src="assets/how.svg" width="100%" alt="The request starts all hands together; the note waits only for the news; the folder fills itself; the contract is compared with the result"></p>

Most agents work in a queue: look, think, click, repeat. Glide's AI writes the whole job once and says what each part *needs*. Every part starts the moment its needs are ready, even while the AI is still writing. The note is written while the video is still playing.

| File | Job |
|---|---|
| `glide.py` | The agent, its voice and everything you see on screen |
| `hands.py` | Up to four windows, each with its own AI |
| `proof.py` | The contract and the checks |
| `skills.py` | Learned jobs, and reusing them for a new subject |
| `browser.py` | Reads and clicks web pages directly |
| `tidy.py` | Sorting Downloads, and undo |
| `call.py` | The live call: a fast voice in front, the hands behind it |
| `models.py` | Any AI model, and your encrypted keys |
| `settings.py`, `doctor.py` | The settings window and the setup check |
| `link.py`, `glide_mcp.py` | Lets Claude Code and other agents offer Glide a task |

## Use it from Claude Code

Turn on **Let Claude Code and other agents use Glide** in the settings, then run this once in PowerShell. It needs Python on your PATH.

```powershell
claude mcp add glide -- python "$env:LOCALAPPDATA\Glide\app\glide_mcp.py"
```

Now Claude Code can hand Glide a task and read back the result with its proof. You allow each task by typing yes on your screen.

## Safety

- **The hands have no logins.** They use a separate browser, and buttons such as send, buy and delete are blocked for them.
- **Messages need your yes.** In chat and mail apps, only a clear "yes" counts.
- **You can always stop it.** Press Esc twice. If you move the mouse, Glide pauses.
- **Your screen is sent to the AI you use** while a task runs. Close private windows first. With a model on your PC it stays there (Ollama models with "cloud" in the name are the exception). During a live call your voice goes to Google Gemini. Approvals are never accepted by voice.
- **A model you picked yourself is never swapped** for another one behind your back.
- Keys saved in the settings are encrypted by Windows. Logins, logs and learned skills stay on your PC, and `.gitignore` keeps them out of Git.

An agent that controls a PC can make mistakes. Watch it work, and don't use it for banking or anything you can't undo.

## Honest limits

- This is an early project, tested on **one** Windows 11 PC.
- Other models are new here. We checked single steps with Gemma 4 on a laptop, but not whole jobs with four hands.
- openSkydive and Open Skydive run on Mac and Linux too. Glide doesn't.
- The live call is new. It passed a rehearsal with computer-made speech. With loud speakers and no headphones it may mishear itself.
- Sending messages worked in an earlier version, but has not been retested in this one.
- Learned skills sometimes choose clumsy search words. We asked for news about Sudan's pyramids and got a football club called Pyramids.
- It has never been raced against Skydive, so we don't claim to beat it.

## Test it

```bat
git clone https://github.com/almonzeir/glide.git
cd glide
setup.bat
py -3.12 test_parts.py
py -3.12 bench.py mine 1 2 5
```

`bench.py` runs real tasks on your screen and judges them from outside, not with Glide's own checker.

## Standing on shoulders

Inspired by OpenAI's Skydive and [Freefall](https://github.com/walidboulanouar/freefall). The choice of models, modes and agent access follows good ideas from [openSkydive](https://github.com/ThinkFlowLab/openSkydive) and [Open Skydive](https://github.com/Valen-Team/open-skydive), written from scratch here. The ideas have good company in research: [LLMCompiler](https://arxiv.org/abs/2312.04511) (parallel plans), [Agent Workflow Memory](https://arxiv.org/abs/2409.07429) and [PreAct](https://arxiv.org/abs/2606.17929) (reusing jobs), and [The Art of Building Verifiers](https://arxiv.org/abs/2604.06240) (checking agents).

Glide is an independent project, not connected to OpenAI, Anthropic or Google.

**Found a task it fails at? [Open an issue](https://github.com/almonzeir/glide/issues). Those are the most useful ones.**

MIT licensed. If Glide made you smile, a ⭐ helps others find it.
