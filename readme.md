<p align="center">
  <img src="docs/assets/jarvis-wordmark.png" alt="JARVIS — Operating Companion" width="900">
</p>

<p align="center">
  <strong>A local-first AI system that can see, speak, remember, and act.</strong>
</p>

<p align="center">
  <a href="docs/">Documentation</a> ·
  <a href="docs/PRIVACY.md">Privacy</a> ·
  <a href="https://github.com/mafk21/jarvis/issues">Issues</a>
</p>

<p align="center">
  <a href="https://github.com/mafk21/jarvis/actions/workflows/cross-platform.yml"><img src="https://github.com/mafk21/jarvis/actions/workflows/cross-platform.yml/badge.svg?branch=main" alt="Cross-platform regression"></a>
  <img src="https://img.shields.io/badge/python-3.11%20%7C%203.12-blue" alt="Python 3.11 | 3.12">
  <img src="https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20%7C%20Linux-lightgrey" alt="Windows, macOS, Linux">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-source--available%20(personal%20use)-orange" alt="Source-available, personal use"></a>
</p>

---

## What is JARVIS?

JARVIS turns your computer into an AI-operated workspace. Speak or type a goal and it can understand your screen, use applications, work with files, research, write and run code, coordinate specialist agents, and complete long-running tasks with visible progress.

It is source-available for personal, non-commercial use and runs on **Windows, macOS, and Linux**.

## Features

Everything below exists in this repository. Paths point at the code.

- **Voice, text, and vision.** Native realtime voice with Gemini or OpenAI, hands-free Claude conversations with on-device speech, separate offline speech options, an optional "Hey Jarvis" wake word (`core/wake_word.py`), and screen understanding (`actions/screen_processor.py`).
- **Computer control.** Apps, browser, files, shell, clipboard, keyboard and mouse, and accessibility-based control of apps without an API (`actions/`, `core/native_accessibility.py`).
- **Layered memory.** Profile, preference, project, lesson, and episode layers in local SQLite with ranked recall and recency decay (`core/recall.py`, `memory/`), plus optional screen memory (`core/screen_memory.py`).
- **Long-running tasks.** Durable tasks that survive restarts and finish only when an observable condition is met, with notifications (`core/long_tasks.py`, `actions/long_task.py`).
- **Skills.** Thirteen bundled `SKILL.md` skills (research, daily briefing, focus mode, file organizer, system doctor, and more) in the open Agent Skills format. See [skills/README.md](skills/README.md) to add your own.
- **Connected services.** Optional Google Workspace (Gmail, Calendar), GitHub, Instagram, Telegram, smart-home (Tuya, MQTT), custom REST and webhook connectors, and MCP servers (`actions/cloud_integrations.py`, `core/mcp_adapter.py`, `smart_home/`).
- **Remote control.** A local web dashboard protected by a PIN with a login lockout (`dashboard/`) and a Telegram remote (`core/telegram_bot.py`).
- **Owner control.** Confirmation gates, an encrypted credential vault, undo support, and an action audit log (`core/action_safety.py`, `core/confirm.py`, `core/security_vault.py`, `core/undo.py`).
- **Two editions.** Male and Female editions with the same capabilities; they differ in voice and presentation (`core/soul/`).

## Requirements

Before installing JARVIS, make sure you have:

- **Windows 10/11, macOS, or Linux** on a 64-bit computer.
- **Python 3.11 or 3.12 (64-bit).** Python 3.12 is recommended. Python 3.13+ is not currently supported because some native packages may not provide compatible wheels yet.
- **Git** for cloning and updating the repository.
- **An internet connection** for the initial Python dependencies. The optional automation browser downloads also need internet access.
- **At least 2 GB of free disk space.** Keep 5 GB free for a more comfortable installation; local Ollama models require additional space.
- **A microphone and speakers/headphones** for voice features. Text input can be used without them.
- **At least one supported AI provider** configured during onboarding: Gemini or OpenAI for native realtime voice, Claude for turn-by-turn voice using on-device speech, or a supported local model.

You do **not** need Microsoft Visual C++ Build Tools when using the supported Python 3.12 installation.

### Voice providers

- **Gemini** uses Gemini Live as before.
- **OpenAI** uses the Realtime API with `gpt-realtime-2.1-mini` by default. Your API project needs access to Realtime; the free API tier is not supported. If Realtime is unavailable or you configure a compatible endpoint, Jarvis can use that same endpoint for Chat Completions with on-device speech. That path requires model lookup and Chat Completions support for your chosen text model; it does not call a cloud speech API.
- **Claude** uses a Claude API key and the configured Messages model. Voice is turn-by-turn: Jarvis transcribes what you say on your computer, sends the text to Claude, and speaks the reply with an installed OS voice. You do not need a Gemini or OpenAI key. Select Claude explicitly in the AI provider settings if more than one provider is configured.

For Claude voice or the OpenAI text fallback, install `faster-whisper` in Jarvis's Python environment (`python -m pip install faster-whisper`). The first launch of this mode downloads the multilingual Whisper `base` weights. Windows uses installed desktop speech voices (System.Speech); macOS uses `say`; Linux uses `espeak-ng` or `espeak`. Install an Arabic voice to hear Arabic replies (on macOS, install Maged). If short Arabic commands are misdetected, you can set the `JARVIS_SPEECH_LANGUAGE` environment variable to `ar` before launching Jarvis. Leave it unset for automatic language detection. If the needed language voice is missing, the reply stays in the transcript and Jarvis reports the speech error. Voice identity, speed, and language quality depend on your device and are not identical to Gemini Live.

## Quick Start

Run these steps in order.

**1. Get the code** (needs [Git](https://git-scm.com/downloads))

```bash
git clone https://github.com/mafk21/jarvis.git
cd jarvis
```

**2. Install Python 3.12** (3.13 and newer are not supported)

```powershell
# Windows (PowerShell)
winget install -e --id Python.Python.3.12
```

```bash
# macOS (Homebrew)
brew install python@3.12

# Ubuntu / Debian
sudo apt install python3.12 python3.12-venv
```

Windows: close and reopen PowerShell after installing.

**3. Set up and run**

```powershell
# Windows (PowerShell)
py -3.12 setup.py
py -3.12 main.py
```

```bash
# macOS or Linux
python3.12 setup.py
python3.12 main.py
```

More detail, launchers and optional packages are below.

## Install

### Windows (PowerShell)

Use Python 3.12 explicitly so Windows does not accidentally launch a newer, unsupported Python installation:

```powershell
git clone https://github.com/mafk21/jarvis.git
cd jarvis
py -3.12 setup.py
py -3.12 main.py
```

If `py -3.12` is unavailable, install Python 3.12 first:

```powershell
winget install -e --id Python.Python.3.12
```

Close and reopen PowerShell after installation, then run the Windows commands above.

### macOS or Linux

```bash
git clone https://github.com/mafk21/jarvis.git
cd jarvis
python3.12 setup.py
python3.12 main.py
```

The setup command installs the required Python packages. It no longer downloads extra browsers by default. The standard HUD uses a supported browser already installed on your system. Configure Gemini, OpenAI, or supported local AI components during onboarding. Credentials and model files are not included in the repository. Optional voice, document, and wake-word packages are listed in `requirements-optional.txt` (`pip install -r requirements-optional.txt`); JARVIS runs without them.

To have Playwright's Chromium and Firefox available for browser automation before going offline, run one of these while connected:

```powershell
# Windows (PowerShell)
py -3.12 setup.py --with-browsers
```

```bash
# macOS / Linux
python3.12 setup.py --with-browsers
```

With the native installer, add `--with-browsers` to `install_jarvis.py --install`. In an already configured Python environment, you can also run `python -m playwright install chromium firefox` without reinstalling the Python packages. Playwright WebKit for Safari automation is a separate optional download (`python -m playwright install webkit`). Existing browser downloads are not removed.

After setup, you can also use the native launcher included for your system:

| Platform | Launcher |
| --- | --- |
| Windows | `Start_JARVIS.bat` |
| macOS | `./Start_JARVIS.command` |
| Linux | `./Start_JARVIS.sh` |

## Local-first, clearly

The interface, orchestration, memory, tools, automations, credential vault, and action history run locally. Cloud models and connected services receive data only when you configure and use them. A completely local setup requires local model, speech-to-text, and text-to-speech components.

Read **[Privacy and Data Flow](docs/PRIVACY.md)** before connecting accounts or enabling remote features.

## Development

```bash
python -m pytest -q
python install_jarvis.py --check
```

CI runs the full suite on Python 3.11 and 3.12 for every pull request.

Install the test tools first: `python -m pip install pytest pytest-asyncio`. Real-browser tests need Playwright browsers and a display.

HUD development and build instructions are in **[apex_ui/README.md](apex_ui/README.md)**.

## Contributing and support

Issues and focused pull requests are welcome. `main` is protected: every change goes through a pull request. Read [CONTRIBUTING.md](CONTRIBUTING.md) before making changes and use [SUPPORT.md](SUPPORT.md) for help and bug-report guidance.

1. Keep Windows, macOS, and Linux behavior aligned.
2. Do not commit credentials, runtime databases, memories, recordings, or generated user data.
3. Run the relevant tests and report real results.
4. Update documentation when behavior changes.

Security vulnerabilities must not be posted publicly. Follow the private reporting process in [SECURITY.md](SECURITY.md).

## Documentation

- [Capabilities audit](docs/CAPABILITIES_AUDIT.md) and [architecture decisions](docs/adr/)
- [Privacy and data flow](docs/PRIVACY.md)
- [Skills](skills/README.md)
- [HUD development](apex_ui/README.md)
- [Releasing](RELEASING.md) and [Roadmap](ROADMAP.md)

## Release status

JARVIS is currently public beta software. Use the latest release, review permissions before approving sensitive actions, and expect rapid changes while installation and packaging mature.

## License

JARVIS is source-available under the [JARVIS Personal-Use License](LICENSE).

You may download, run, study, and modify JARVIS on devices you own or control for personal, non-commercial use. Publishing, redistribution, sublicensing, commercial use, and using JARVIS or its contents to develop or distribute another project are not permitted without separate written permission.

This is not an OSI-approved open-source license. See [LICENSE](LICENSE) for the complete terms.
