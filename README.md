<p align="center"><img src="assets/hero.svg" width="100%" alt="Glide. One request. Four hands. Proof at the end."></p>

<h3 align="center">The open-source, Skydive-style agent for Windows that has to prove it's done.</h3>

<p align="center">
<img alt="Windows 11" src="https://img.shields.io/badge/Windows-11-F5B70E?style=flat-square&labelColor=0E0E0C">
<img alt="Python 3.12" src="https://img.shields.io/badge/Python-3.12-4CC9F0?style=flat-square&labelColor=0E0E0C">
<img alt="MIT license" src="https://img.shields.io/badge/License-MIT-7AE582?style=flat-square&labelColor=0E0E0C">
</p>

<p align="center"><a href="#start">Start</a> · <a href="#try-these">Try these</a> · <a href="#how-it-works">How it works</a> · <a href="#safety">Safety</a> · <a href="#honest-limits">Honest limits</a></p>

Say what you want. Glide opens up to **four windows at the same time**, works in all of them, puts the results in a folder, and then **code checks the work** before it may say "done".

<p align="center"><img src="assets/four-hands.png" width="100%" alt="A real run: four hands working on YouTube, Google Images, Anthropic and OpenAI at once"></p>
<p align="center"><sub>A real run, not a mockup. Each hand has its own colour, pointer and label.</sub></p>

## What makes it different

**🖐 Four hands.** Independent web jobs run side by side, each with its own window and its own AI.

**🧾 Proof, not promises.** Your request becomes a contract before the work starts. At the end, code looks at the disk and the page: are there 3 pictures, is any of them a copy, is the note in Arabic, do those exact words stand on the page? What is missing goes back to be finished.

**🧠 It learns the job, not the clicks.** Ask once for news about a product. Then say *"now do the same for the Nubian pyramids"*.

**🧹 It tidies your Downloads.** Hundreds of loose files go into clear folders in one step. Nothing is deleted, and *"undo the tidy"* puts everything back.

**🌍 It understands Arabic and English.** اكتب طلبك بالعربية، وسيجيبك بالعربية.

## How fast

<p align="center"><img src="assets/times.svg" width="100%" alt="Similar four-site jobs: 114 seconds before, 48 seconds with four hands, 30 seconds with no queue"></p>

One or two runs each, with Claude Haiku. Your internet and PC will change the numbers. Run `bench.py` to measure your own.

## Start

You need Windows, [Python 3.12](https://www.python.org/downloads/), Google Chrome and a [free Gemini key](https://aistudio.google.com/apikey).

```bat
git clone https://github.com/almonzeir/glide.git
cd glide
setup.bat
```

1. Save your Gemini key in `C:\Users\<you>\.gemini-key.txt`.
2. For the full experience, install [Claude Code](https://code.claude.com) and sign in with your own account. Glide then thinks with Claude Haiku. Contracts, learned skills and most of our testing depend on it.
3. Double-click `Glide.bat`.

| Press | To |
|---|---|
| `Ctrl` `Alt` `G` | Type a task |
| "Hey Jarvis" | Say a task |
| `Esc` `Esc` | Stop at once |
| `Ctrl` `Alt` `M` | Push to talk |
| `Ctrl` `Alt` `H` | Turn listening on or off |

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

## Safety

- **The hands have no logins.** They use a separate browser, and buttons such as send, buy and delete are blocked for them.
- **Messages need your yes.** In chat and mail apps, only a clear "yes" counts.
- **You can always stop it.** Press Esc twice. If you move the mouse, Glide pauses.
- **Your screen is sent to the AI you use** (Anthropic or Google) while a task runs. Close private windows first.
- Keys, logins, logs and learned skills stay on your PC, and `.gitignore` keeps them out of Git.

An agent that controls a PC can make mistakes. Watch it work, and don't use it for banking or anything you can't undo.

## Honest limits

- This is an early project, tested on **one** Windows 11 PC.
- Without Claude Code it runs on free Gemini only, which has been tested far less with several hands.
- Voice and sending messages worked in earlier versions, but have not been retested in this one.
- Learned skills sometimes choose clumsy search words. We asked for news about Sudan's pyramids and got a football club called Pyramids.
- It has never been raced against Skydive, so we don't claim to beat it.

## Test it

```bat
.venv\Scripts\python test_core.py
.venv\Scripts\python bench.py mine 1 2 5
```

`bench.py` runs real tasks on your screen and judges them from outside, not with Glide's own checker.

## Standing on shoulders

Inspired by OpenAI's Skydive and [Freefall](https://github.com/walidboulanouar/freefall). The ideas have good company in research: [LLMCompiler](https://arxiv.org/abs/2312.04511) (parallel plans), [Agent Workflow Memory](https://arxiv.org/abs/2409.07429) and [PreAct](https://arxiv.org/abs/2606.17929) (reusing jobs), and [The Art of Building Verifiers](https://arxiv.org/abs/2604.06240) (checking agents).

Glide is an independent project, not connected to OpenAI, Anthropic or Google.

**Found a task it fails at? [Open an issue](https://github.com/almonzeir/glide/issues). Those are the most useful ones.**

MIT licensed. If Glide made you smile, a ⭐ helps others find it.
