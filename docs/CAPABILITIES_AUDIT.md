# JARVIS capability audit (overnight pass, Nov 28 2026)

Source: reading the repo at commit 1293193 plus running its test suite (Python 3.10 sandbox; the app itself requires 3.11/3.12).
Nothing here was run against live Instagram, WhatsApp, Windows desktop control or a Gemini key, so "works" means "implemented and covered by tests", not "confirmed live".

## What it can do (implemented, 800+ tests)
- Voice, text and screen understanding on Gemini Live, with OpenAI/Ollama and other provider fallbacks and local STT/TTS.
- Computer control: apps, files, browser, shell, keyboard/mouse, accessibility tree, window/system settings.
- Memory: timeline/brain search, notes, tasks, routines, checkpoints, lecture notes, RAG over local folders.
- Long tasks: durable workflows with checkpoints, pause/resume/revise, timeouts, evidence checks, retry-safe retries, fallback strategies, restart recovery.
- Skills (SKILL.md): 13 bundled skills, progressive loading, propose/approve/rollback with user confirmation.
- Social hub: Instagram, Snapchat, TikTok, X, Reddit, WhatsApp Web through a dedicated browser profile; confirmation gate before sends; audit log.
- Media: YouTube/video playback and download, image generation (Gemini/OpenAI keys).
- Integrations: Google/GitHub/Slack/Notion style accounts, custom REST/webhook/MCP connectors, Telegram remote, Home Assistant.
- Dev: code helper, dev agent (multi-file projects), web studio, GitHub automation, update manager.
- Safety: action safety policy, confirmation gates, encrypted vault, workflow reviewer.

## What it cannot do or does only partly
| Area | State |
|---|---|
| WhatsApp verified sending (`plugins/_whatsapp_core.py`) | File is referenced by code and docs but does not exist. Without a Socials Hub WhatsApp link, sending falls back to blind keystrokes. Now labelled as unverified in the result. |
| WhatsApp via Socials Hub | WhatsApp Web has no auth cookies in the spec (`auth_cookies` is empty), so "signed in" can only be proven by the DOM probe or a saved profile. Needs a live QR test. |
| Instagram send by display name | Refused on purpose. Needs an exact @username or profile link (safety rule), so "message Sara" fails with a message and nothing is sent. |
| Tuya smart-home control | Stub. Never issued commands but reported them as sent. Now reports NOT sent. |
| MQTT | Works only if paho-mqtt and a broker exist. |
| Local Stable Diffusion | Stub. Now reports that no image was made. |
| Generic `Channel.send` (multi_channel) | Base class returns "not implemented"; only subclasses work. |
| Instagram text posts | Not supported by design (needs media). |
| Skill learning | Reliability counters existed but nothing called them. Fixed in this branch (feedback action, lessons, warnings). |
| Python 3.13+ | Unsupported by the launcher. |

## Known test failures on his untouched main
9 tests fail in a Python 3.10 sandbox (launcher/venv, Gemini client pool, background surface, capability overlay, OpenAI-only mode, queue safety, social video clipboard). They fail identically before and after this branch. Not confirmed on Python 3.11/3.12.
