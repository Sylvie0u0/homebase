# Homebase

**A personal AI life assistant for students living away from home — it remembers you, keeps your schedule, and (soon) checks in on you at the right time.**

ChatGPT waits for you to ask. Homebase knows your week: your classes, your deadlines, what you told it last month. You talk to it like a friend; it turns "dentist next Friday at 3" into a calendar event, and remembers that you get nervous before calc exams.

![tests](https://github.com/Sylvie0u0/homebase/actions/workflows/tests.yml/badge.svg)

| Chat | Today | Memory review |
|---|---|---|
| ![chat](docs/screenshots/chat.png) | ![today](docs/screenshots/today.png) | ![memory](docs/screenshots/memory.png) |

*(Screenshots taken in mock mode — no API key needed to try it.)*

## What it does

- **Chat with tool calling.** The model can add, move and delete events, add and check off todos, search its memory, and queue things to remember — standard OpenAI-style function calling, with an agent loop that feeds tool results back to the model.
- **Long-term memory with a human in the loop.** A background summarizer proposes memories from your chats; nothing is stored until you **keep**, **edit** or **skip** it. Skipped proposals are fed back as negative examples, so it learns what *you* don't want remembered.
- **Semantic recall.** Memories are embedded locally (fastembed, on CPU) and pulled into the prompt only when relevant to the current message.
- **Calendars.** Reads Google Calendar (private iCal URL, read-only) and pushes events and timed todos to Apple Calendar over CalDAV, so your iPhone and Apple Watch ring natively.
- **Local-first.** Your data lives in one SQLite file on your own machine. Only the messages themselves are sent to the model provider to generate replies.
- **English and Chinese** (Spanish planned). The app, tool cards and the assistant's default language switch together; time zones are picked from a list (EST — Eastern, PST — Pacific …), with daylight saving handled automatically.
- **Honest about reminders.** The assistant is told exactly what will alert you (Apple Calendar connected or not) and never promises a reminder that won't happen, or invents a time you didn't give.
- **Runs without an API key.** Mock mode answers offline, so anyone can click around (try `todo: buy milk` or `event: dentist`).

## Architecture

```mermaid
flowchart LR
  UI[Web app<br/>vanilla JS] -- "POST /api/chat<br/>(Server-Sent Events)" --> Chat
  subgraph Server [Starlette server]
    Chat[Agent loop] --> Ctx[Prompt builder]
    Chat <--> Tools[Tools<br/>events · todos · memory]
    Ctx --> Mem[(Memory)]
    Ctx --> Sch[(Schedule)]
    Sum[Summarizer<br/>background] --> Cand[(Memory candidates)]
    Cand -- "user keeps / edits / skips" --> Mem
    G[Google iCal import] --> Sch
    Sch --> A[Apple CalDAV push]
  end
  Chat -- "smart model" --> OR[OpenRouter]
  Sum -- "cheap model" --> OR
  Mem <--> Emb[Local embeddings]
  Server --- DB[(SQLite)]
```

## Design decisions

**Prompt layout for caching.** Every request is ordered *stable → volatile*: persona and "always" memories first, then chat history, then the new message with a `<context>` block (current time, schedule, recalled memories) at the very end. Providers bill a cached prefix at a fraction of the normal price, so while you're chatting most of each request is a cache hit. For Anthropic models Homebase sets `cache_control` breakpoints explicitly.

**Model routing.** The main chat uses a capable model (default `anthropic/claude-sonnet-5.5`); background jobs like summarizing use a cheap one (default `deepseek/deepseek-v4-flash`). Both go through OpenRouter, so any model is one setting away and one API key covers everything.

**Guard rails in code, not only in prompts.** The summarizer may propose at most 3 memories per run, the review queue is capped, "temporary" facts are dropped, and duplicates are rejected — enforced in Python, because prompts alone drift.

**Two memory tiers.** *Always* memories (a handful of short facts) go into every prompt; *recall* memories are retrieved by cosine similarity above a threshold. This keeps the prompt small as memory grows.

**Testable by construction.** The model sits behind an `LLMClient` interface with a real OpenRouter client, an offline mock, and a scripted fake used in tests — so the agent loop, tool calling and error handling are tested without network access.

## Try it without installing anything

[![Open in GitHub Codespaces](https://github.com/codespaces/badge.svg)](https://codespaces.new/Sylvie0u0/homebase)

Click the button (you need a free GitHub account), then **Create codespace**. GitHub builds a small cloud machine, installs Homebase and opens it in a new browser tab — about two minutes the first time. It starts in mock mode (free, no API key); try `todo: buy milk` or `event: dentist`. Everything runs in *your* codespace, so your data is yours. Personal GitHub accounts include free Codespaces hours every month; stop or delete the codespace when you're done (github.com/codespaces).

## Quick start

Requires **Python 3.9 or newer** (3.12+ recommended; tests run on 3.9–3.13). Check with `python3 --version`. No suitable Python? [uv](https://docs.astral.sh/uv/) installs one for you: `curl -LsSf https://astral.sh/uv/install.sh | sh`, open a new terminal, then use `uv venv --python 3.12` and `uv pip install -r requirements.txt` in place of the venv / pip lines below.

Run these one line at a time:

```bash
git clone https://github.com/Sylvie0u0/homebase.git
cd homebase
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn homebase.main:app --port 8001
```

Open <http://localhost:8001> **on the same computer**. Without an API key you're in mock mode (offline, free) — try `todo: buy milk` or `event: dentist`.

On Windows, use `py -m venv .venv` and `.venv\Scripts\activate` instead of the third and fourth lines.

**A real model.** Create a key at [openrouter.ai/keys](https://openrouter.ai/keys), then:

```bash
cp .env.example .env
open -e .env
```

put it after `OPENROUTER_API_KEY=`, save, and restart (Ctrl+C, then the `uvicorn` line again). Models can be changed in **Settings**.

**Optional extras** (each is one command, run inside the `homebase` folder with the venv active):

```bash
pip install -r requirements-embed.txt
pip install -r requirements-voice.txt
```

The first gives much better memory recall (a local multilingual model, ~220 MB); the second runs speech recognition for voice calls on your computer (Whisper; the model downloads on first call). Google / Apple Calendar: see **Settings → Calendar**.

**Open it on your phone.** The server only listens on the computer itself. Microphone (calls) and notifications also need HTTPS, so the easiest way is [Tailscale](https://tailscale.com) on both devices plus `tailscale serve`, which gives the computer a private HTTPS address only your own devices can reach:

```bash
tailscale serve --bg --https=8443 8001
```

It prints an address like `https://your-mac.your-tailnet.ts.net:8443` — open that on the phone and add it to the Home Screen. (With the Tailscale Mac app, the command is `/Applications/Tailscale.app/Contents/MacOS/Tailscale`.)

## Tests

```bash
pip install -r requirements-dev.txt
pytest -q
```

The suite runs offline against the mock and scripted models: agent loop and tool calls, streamed tool-call parsing, error classification, prompt layout and cache markers, memory review flow, summarizer guard rails, recurring events across daylight-saving changes, Google iCal parsing (RRULE, EXDATE, edited and cancelled occurrences), CalDAV output, and the HTTP API.

## Project layout

```
homebase/
  main.py         HTTP API, SSE streaming, background jobs
  chat.py         agent loop (model ↔ tools)
  context.py      prompt builder (cache-friendly layout)
  llm.py          OpenRouter client, mock client
  tools.py        tool schemas + handlers
  memory.py       memories, candidates, recall
  summarizer.py   background memory proposals
  embed.py        local embeddings + fallback
  schedule.py     events, todos, recurrence
  i18n.py         languages, time zones
  calendars/      Google iCal import, Apple CalDAV push
prompts/          persona and summarizer prompts
web/              the web app (no build step)
tests/
```

## Roadmap

- **Phase 2 — proactive & voice:** check-ins at the right moment (quiet hours, class times, a cheap model deciding whether to message), Web Push, voice calls (local speech-to-text → LLM → streaming TTS), camera input.
- **Phase 3 — voice-first mode:** a large-text, speak-first mode of the same app for older adults living alone.
- **Evaluation:** a labelled set of "message → memories that should be recalled" to measure retrieval precision@k and tune the threshold.

## Inspired by

<!-- List projects whose ideas you borrowed, with links. -->

## License

MIT
