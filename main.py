import platform as _platform
import subprocess as _subprocess

# ── Default background subprocesses to CREATE_NO_WINDOW on Windows ───────────
# Hidden helper calls (git, ffprobe, powershell WMI queries, etc.) should not
# flash console windows, EXCEPT when JARVIS explicitly launches a visible user
# app or interactive console (visible_window=True or CREATE_NEW_CONSOLE).
if _platform.system() == "Windows":
    _OrigPopen = _subprocess.Popen
    _subprocess._OrigPopen = _OrigPopen  # type: ignore[attr-defined]
    _CREATE_NEW_CONSOLE = getattr(_subprocess, "CREATE_NEW_CONSOLE", 0x00000010)

    class _Popen(_OrigPopen):
        def __init__(self, args, **kw):
            visible = bool(kw.pop("visible_window", False))
            flags = int(kw.get("creationflags", 0) or 0)
            if not visible and not (flags & _CREATE_NEW_CONSOLE):
                kw["creationflags"] = flags | _subprocess.CREATE_NO_WINDOW
                kw.pop("startupinfo", None)   # drop any stale/shared STARTUPINFO
            super().__init__(args, **kw)

    _subprocess.Popen = _Popen


# ── Console must survive non-UTF-8 code pages ────────────────────────────────
# Every status line in this file carries an emoji, and on a legacy Windows
# console the active code page is the system one — cp1254 in Turkey, cp1251 in
# Russia, cp932 in Japan. Printing an emoji there raises UnicodeEncodeError, and
# because most of these prints sit inside the receive loop it takes the session
# down on startup. Reconfiguring to UTF-8 with a replacement fallback costs
# nothing and makes the app launch the same way in every locale.
import sys as _sys
from core.tasks import keep as _keep_task

for _stream in ("stdout", "stderr"):
    try:
        _s = getattr(_sys, _stream, None)
        if _s is not None and hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass          # pythonw / redirected pipes / anything exotic — never fatal

# ─────────────────────────────────────────────────────────────────────────────

import asyncio
import os
import re
import threading
import time
import json
import sys
import traceback
from collections import deque
from datetime import datetime
from pathlib import Path

import sounddevice as sd
import numpy as np
from google import genai
from google.genai import types
from ui import JarvisUI
from memory.memory_manager import (
    load_memory, update_memory, format_memory_for_prompt,
    save_session_summary, pop_last_session,
    search_memory, set_trim_notifier, remember,
)

# The file-backed tools (open_app, web_search, browser_control, …) are no longer
# imported or declared here — they self-describe via a TOOL dict in their own
# actions/*.py file and are auto-discovered by core.action_loader at startup.
# Only tools that are tied to live-session state stay inline in this file
# (screen_process, close_camera, save_memory, manage_monitor, shutdown_jarvis,
# system_status).
from actions.screen_processor  import _capture_camera, _capture_screen
from actions.system_monitor    import SystemMonitor, get_system_status
from actions.proactive         import ProactiveEngine
from actions.background_monitor import (
    add_monitor, remove_monitor, list_monitors, check_all as monitor_check_all,
)
from core.heartbeat            import HeartbeatEngine, HeartbeatLevel
from core.screen_memory        import (get_screen_memory, screen_memory_search,
                                       CAPTURE_INTERVAL_SEC)
from core.multi_channel        import (get_gateway, start_webhook, multi_channel)
from core.subagents            import subagent
from core.gws_pack             import gws_pack
from core.session_recycle      import (
    SessionRecycler, parse_go_away_seconds,
    CHECK_INTERVAL_SEC as RECYCLE_CHECK_SEC,
)
from core.connection_diagnostics import (
    user_message as _connection_user_message,
    write_failure as _write_connection_failure,
)
from core.live_errors import (
    flatten_error_text as _flatten_error_text,
    is_realtime_send_stall as _is_realtime_send_stall,
    leaf_errors as _leaf_errors,  # noqa: F401  (kept: queue-safety test asserts it is wired)
)
from actions.web_search        import _news as _fetch_news_sync
from memory.config_manager     import (
    get_brief_enabled, get_media_resolution, get_persona, get_proactive_audio_enabled,
    get_push_to_talk_enabled, get_thinking_enabled, get_turn_tuning, get_voice,
    get_wake_word_enabled, save_wake_word_enabled,    get_input_device, get_output_device,
    get_barge_in_enabled, get_grace_period, save_barge_in_enabled, save_grace_period,
)
from core                     import gemini as _gemini
from core.plugin_loader        import discover_plugins
from core                      import undo as undo_stack
from core                      import confirm as confirm_gate
from core                      import update_manager
from core                      import audio_devices
from core.action_loader        import discover_actions, sanitize_tool_parameters
from core.echo                 import EchoGuard, is_voiced_speech, speech_band_level
from core.viseme               import VisemeStream
from core.wake_word            import (
    WakeWordDetector, is_ready as wake_is_ready, install_and_download as wake_install,
)
from core.loop_safety          import (
    out_put_drop_oldest, throttled_loop_exception_handler,
)
from core.skill_loader         import discover_skills
from core.live_common          import *  # noqa: F401,F403  (constants and helpers split out of this file)
from core.live_declarations    import TOOL_DECLARATIONS
from core.live_interaction     import LiveInteractionMixin
from core.live_tools           import LiveToolsMixin
from core.live_audio           import LiveAudioMixin
from core.live_background      import LiveBackgroundMixin

# How long the assistant stays awake with no user speech before it auto-sleeps
# again (wake-word mode only).
WAKE_SLEEP_TIMEOUT = 120.0   # seconds (2 minutes)

def get_base_dir():
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent

BASE_DIR        = get_base_dir()
API_CONFIG_PATH = BASE_DIR / "config" / "api_keys.json"
PROMPT_PATH     = BASE_DIR / "core" / "prompt.txt"
# The conversation's model. A NAME, not a decision: the ladder lives in
# core/gemini.py and this is only whichever rung is currently in use, kept here
# as a module attribute because plugins read it (chat_takeover asks main for it
# so that upgrading the assistant upgrades the plugin too).
#
# It is reassigned on every connect, so a model that runs out of quota is
# stepped over and the assistant keeps talking instead of failing to start.
# gemini-3.1-flash-live-preview SHUTS DOWN 2026-11-17 (Google deprecation);
# gemini-3.8-live is its GA replacement. Ladder lives in core/gemini.py.
LIVE_MODEL          = "models/gemini-3.8-live"
def _describe_tools(declarations) -> str:
    """One line per capability, straight from the live tool declarations.

    Derived rather than written down: the action and plugin registries are
    discovered at startup, so whatever the user has installed is what the model
    is told it can do. Adding a plugin extends this by itself, and removing one
    stops the model from claiming an ability it no longer has.
    """
    lines = []
    for d in declarations or ():
        try:
            name = d.get("name") if isinstance(d, dict) else getattr(d, "name", None)
            desc = (d.get("description") if isinstance(d, dict)
                    else getattr(d, "description", "")) or ""
        except Exception:
            continue
        if not name:
            continue
        desc = " ".join(str(desc).split())
        lines.append(f"- {name}: {desc[:150]}" if desc else f"- {name}")
    return "\n".join(lines)


def _describe_limits(has_vision: bool, has_mic: bool) -> str:
    """The other half of self-knowledge: what is out of reach, and why.

    Derived from how the program is actually built, not from a list of refusals.
    A model that knows its boundaries stops improvising around them, and stating
    them as architecture rather than as rules keeps the answer honest in any
    language.
    """
    out = [
        "- Anything not listed above is outside your reach. Say so in one clause "
        "and offer the nearest thing you can actually do — never mime an action "
        "you cannot take, and never report a result you did not get.",
        "- You act on this machine only. You cannot reach the user's other "
        "devices, accounts or hardware except through the tools listed above.",
        "- You remember what is in the memory block and what has been said this "
        "session. Anything else you were told before is gone unless it was saved.",
    ]
    if has_vision:
        out.append(
            "- Your sight is not continuous. You see nothing until you call a "
            "vision tool, and then only that single frame at that moment — you "
            "cannot watch, monitor or notice something changing on screen.")
    else:
        out.append("- You have no sight at all in this build.")
    if has_mic:
        out.append(
            "- You hear nothing while the microphone is muted, and you cannot "
            "unmute it yourself.")
    return "\n".join(out)


def _render_prompt(template: str, values: dict) -> str:
    """Fill {tokens} in the prompt template.

    A plain replace rather than str.format: the file is meant to be edited by
    hand, and a stray brace in someone's own wording must never take the app
    down at startup.
    """
    out = template or ""
    for key, val in values.items():
        out = out.replace("{" + key + "}", str(val))
    return out


def _get_api_key() -> str:
    try:
        from memory.config_manager import get_api_key
        key = get_api_key()
        if key:
            return key
    except Exception:
        pass
    try:
        with open(API_CONFIG_PATH, "r", encoding="utf-8") as f:
            raw = str(json.load(f).get("gemini_api_key") or "")
        if raw.startswith("enc:v1:"):
            from core.security_vault import decrypt_secret
            return decrypt_secret(raw)
        return raw
    except Exception:
        return ""


def _get_openai_key() -> str:
    try:
        from memory.config_manager import get_openai_key
        return get_openai_key() or ""
    except Exception:
        return ""


def _resolve_live_engine(skip_engine: str = "") -> str:
    try:
        from memory.config_manager import resolve_cloud_engine
        return resolve_cloud_engine(skip_engine=skip_engine)
    except Exception:
        gk = _get_api_key()
        ok = _get_openai_key()
        if ok and not gk:
            return "openai"
        return "gemini"


def _load_system_prompt() -> str:
    try:
        return PROMPT_PATH.read_text(encoding="utf-8")
    except Exception:
        return (
            "You are JARVIS, Tony Stark's AI assistant. "
            "Be concise, direct, and always use the provided tools to complete tasks. "
            "Never simulate or guess results — always call the appropriate tool."
        )




def _inject_inbound(jarvis, channel_id: str, sender: str, text: str) -> None:
    """Inject an inbound multi-channel message into JARVIS's Live session.

    Called from the webhook server thread — uses run_coroutine_threadsafe to
    schedule on the main event loop.
    """
    session = jarvis.session
    if not session:
        print(f"[MultiChannel] Dropped inbound (no session): {channel_id}/{sender}")
        return

    prefixed = f"[{channel_id}] {sender}: {text}"

    async def _deliver():
        try:
            await session.send_client_content(
                turns={"role": "user", "parts": [{"text": prefixed}]},
                turn_complete=True,
            )
            jarvis.ui.write_log(f"[{channel_id}] {sender}: {text[:60]}")
        except Exception as e:
            print(f"[MultiChannel] Inject error: {e}")

    try:
        loop = jarvis._loop
        if loop and loop.is_running():
            asyncio.run_coroutine_threadsafe(_deliver(), loop)
    except Exception as e:
        print(f"[MultiChannel] Inject schedule error: {e}")


class JarvisLive(LiveInteractionMixin, LiveToolsMixin, LiveAudioMixin, LiveBackgroundMixin):
    def __init__(self, ui: JarvisUI):
        self.ui             = ui
        self._asst_name     = "JARVIS"       # updated each session from config
        self.session              = None
        self.audio_in_queue       = None
        self.out_queue            = None
        self._loop                     = None
        self._is_speaking         = False
        self._speaking_lock       = threading.Lock()
        self._phone_active        = False   # True while phone mic is streaming; pauses PC mic
        self._pending_vision       = None    # (img_bytes, mime_type, question, angle) to inject after tool response
        self._vision_cam_active    = False   # True if camera was opened for vision → auto-close after response
        self._vision_close_pending = False   # True after vision injected; next turn_complete closes camera
        self._vision_last_time     = 0.0     # monotonic time of last screen_process call (cooldown guard)
        self._vision_busy          = False   # True while a vision capture/inject cycle is in flight
        self._interrupted          = False   # True while draining audio after user interrupt
        self._interrupted_at       = 0.0     # monotonic timestamp when _interrupted was armed
        self._last_interrupted_rx  = 0.0     # monotonic timestamp of last discarded old chunk
        self._abort_playback       = threading.Event()  # Queue-drain signal on interrupt (never aborts PortAudio stream)
        # Transcript-driven mouth shapes for the avatar. Fed from the receive
        # loop as words arrive, drained by the playback loop against the audio.
        self._visemes              = VisemeStream()
        self._last_out_logged      = ""      # de-dupes a re-sent transcript tail
        # Push-to-talk
        self._ptt_enabled          = False
        self._ptt_held             = False
        self._ptt                  = None    # core.hotkey.PushToTalk
        self._out_level            = 0.0     # level of the audio being played right now
        self._echo                 = EchoGuard()
        # `stream.write()` returns when the buffer accepts the audio, not when the
        # speaker has finished with it, so sound is still in the room after the
        # speaking flag drops. Streaming the microphone during that gap is how an
        # assistant ends up answering itself. Measured from the device rather than
        # guessed; see _play_audio.
        self._out_latency          = 0.20    # seconds, replaced with the real value
        self._tail_until           = 0.0     # monotonic time the echo tail expires
        # Wall-clock time at which the audio written next will begin to sound.
        # The mouth is scheduled against this, never against "now": batches are
        # handed to the device far faster than they play, so "now" ran the lips
        # ahead of the words and cut every schedule short. 0 = nothing playing.
        self._play_cursor          = 0.0
        self.ui.on_push_to_talk   = self.set_push_to_talk
        self.ui.ptt_hold          = self._on_ptt
        self.ui.on_text_command   = self._on_text_command
        self.ui.on_remote_clicked = self._make_remote_key
        self.ui.on_interrupt      = self.interrupt
        self.ui.on_voice_change   = self._on_voice_change     # voice picker → rebuild session
        self.ui.on_audio_device_change = self._on_audio_device_change
        self.ui.on_integrations_change = self._on_integrations_change
        self.ui.on_incognito_change = self._on_incognito_change
        self.ui.on_experience_change = lambda: self.request_reconnect(
            keep_context=False, reason="presentation style"
        )
        self.ui.retry_live_connection = self.request_connection_retry
        from core.ambient_hotkey import SilentAskHotkey
        _open_silent_ask = getattr(self.ui, "open_silent_ask", None)
        self._silent_ask_hotkey = SilentAskHotkey(
            _open_silent_ask if callable(_open_silent_ask) else (lambda: None)
        )
        self._silent_ask_scope = (
            self._silent_ask_hotkey.start() if callable(_open_silent_ask) else "unavailable"
        )
        self._retry_connection_requested = threading.Event()
        self._reconnect_event: asyncio.Event | None = None
        self._reconnect_keep = True   # False → next rebuild drops the resumption handle

        # ── Session resumption ─────────────────────────────────────────
        # The server issues a resumption handle every few seconds and reissues
        # it as the conversation moves on. Before this, session_resumption was
        # switched ON in the config and the update was never read, so the handle
        # was thrown away and EVERY reconnect — a dropped packet, a voice change,
        # switching microphone — started an empty session. "Unlimited sessions"
        # leaked through exactly this hole.
        #
        # Deliberately in RAM only, never written to disk. Persisting it would
        # make a fresh launch continue yesterday's conversation, which sounds
        # appealing but breaks the session-summary flow: _save_session_summary
        # runs at shutdown and the morning briefing pops it the next day. A
        # conversation that never ends never produces a summary, and the
        # "yesterday we talked about…" line silently disappears.
        self._resume_handle: str | None = None
        self._turn_done_event: asyncio.Event | None = None
        self._dashboard     = None
        self._briefing_sent    = False          # morning briefing fires once per process
        self._sys_monitor      = SystemMonitor()  # persistent cooldown state
        self._proactive        = ProactiveEngine()
        from core.gaming_mode import GamingModeMonitor
        self._gaming_monitor = GamingModeMonitor(
            lambda state: self.ui.write_log(
                "SYS: Gaming Mode active — proactive interruptions paused; direct JARVIS requests remain available."
                if state.get("active") else "SYS: Gaming Mode ended — normal proactive policy restored."
            )
        )
        self._gaming_monitor.start()
        self._heartbeat        = HeartbeatEngine()   # Phase 4: observe/suggest/act + HEARTBEAT_OK + never-nag-twice
        self._screen_memory    = get_screen_memory()   # Phase 7: screen memory (event-driven capture + FTS5 search)
        self._session_recycler = SessionRecycler()     # Phase 13: proactive 15-min WebSocket recycle
        self._reconnect_silent = False                 # True → silent background recycle (no HUD log spam)
        self._proactive_recycle_pending = False        # True across a background recycle handoff
        self._last_user_speech = time.monotonic()  # updated on every user utterance
        self._session_log: list[str] = []          # conversation turns for end-of-session summary

        # Learning loop (Phase 9): census of tool calls in the current window
        # (restarts after 10 min idle) and a once-per-process hint flag — the
        # model is nudged at most ONE time, matching the never-nag-twice rule.
        self._skill_window_tools = 0
        self._skill_window_start  = 0.0
        self._skill_hinted        = False

        self._enhanced_live = True  # proactive audio; auto-disabled if the server rejects it
        self._tuned_live    = True  # turn-taking / media / thinking knobs; same fallback
        self._strip_tool_behavior = False  # strip behavior field if a fallback Live model rejects it
        self._realtime_send_stalls = 0  # consecutive transport stalls before a successful audio send

        _base_dir = Path(__file__).resolve().parent
        _inline_names = {t["name"] for t in TOOL_DECLARATIONS}

        # File-backed tools: every actions/*.py with a TOOL dict, discovered the
        # same way plugins are. Reserved names = the inline tools above, so an
        # action can never shadow one.
        self._action_registry = discover_actions(
            actions_dir=_base_dir / "actions",
            reserved_names=_inline_names,
            logger=lambda msg: print(f"[Actions] {msg}"),
        )

        # Plugins must not collide with either an inline tool or a discovered action.
        _core_names = _inline_names | self._action_registry.names()
        self._plugin_registry = discover_plugins(
            plugins_dir=_base_dir / "plugins",
            core_tool_names=_core_names,
            # Console gets the full boot transcript; the activity log gets only
            # what the user has to know about. Every plugin loading correctly is
            # the expected case and does not belong in their conversation.
            logger=lambda msg: print(f"[Plugins] {msg}"),
            notify=lambda msg: self.ui.write_log(f"SYS: {msg}"),
        )
        self.ui.get_plugins = self._plugin_registry.list_for_ui
        self.ui.get_plugin_settings = self._plugin_registry.settings_schemas  # ⚙ settings tab
        self.ui.request_say = self.plugin_say   # plugins: mid-task speech channel

        # Skills — the open SKILL.md standard (agentskills.io). Metadata enters
        # the prompt through {skills}; bodies load on demand via skill_read.
        # Same never-raise contract as actions/plugins: a broken folder is
        # logged and skipped.
        self._skill_registry = discover_skills(
            skills_dir=_base_dir / "skills",
            logger=lambda msg: print(f"[Skills] {msg}"),
            user_dir=_base_dir / "skills" / "user",   # private, gitignored
        )

        # Ensure recurring Automations run even in Classic PyQt6 mode (no ApexHudBridge)
        self._classic_auto_scheduler = None
        if getattr(self.ui, "_apex_bridge", None) is None:
            try:
                from core.automations import AutomationScheduler
                self._classic_auto_scheduler = AutomationScheduler(on_log=self.ui.write_log)
                self._classic_auto_scheduler.start()
            except Exception:
                pass

        # Durable condition monitors run in both Classic and APEX modes. The
        # manager itself also emits a native desktop notification; this callback
        # keeps the active conversation/activity log in sync.
        self._long_task_manager = None
        try:
            from core.long_tasks import get_long_task_manager
            self._long_task_manager = get_long_task_manager()
            def _execute_durable_step(tool, params, execution_context=None):
                execution_context = execution_context or {}
                context = {
                    "player": self.ui, "speak": self.speak,
                    "response": None, "session_memory": None,
                    "execution_id": execution_context.get("execution_id"),
                    "cancellation_event": execution_context.get("cancellation_event"),
                }
                if self._action_registry.has(tool):
                    return self._action_registry.run(tool, params, context)
                if self._plugin_registry.has(tool):
                    return self._plugin_registry.run(
                        tool, params, player=self.ui, session_memory=None
                    )
                raise ValueError(
                    f"Tool '{tool}' is not a durable action/plugin. "
                    "Live-session-only tools cannot run after the session disappears."
                )
            self._long_task_manager.set_executor(_execute_durable_step)
            # Affect accepts only evidence-backed application events. The long
            # task manager calls this adapter only for persisted completions;
            # the adapter independently verifies status, ID, and evidence.
            from core.soul.service import record_long_task_completion
            self._long_task_manager.add_notifier(record_long_task_completion)
            if getattr(self.ui, "_apex_bridge", None) is None:
                self._long_task_manager.add_notifier(
                    lambda task: self.ui.write_log(
                        f"SYS: LONG TASK COMPLETE — {task.get('notify_message') or task.get('title')}"
                    )
                )
            self._long_task_manager.start()
        except Exception:
            pass

        # ── Wake word ────────────────────────────────────────────────────────
        # _awake gates the mic (see _listen_audio) and the background speakers.
        # It is True whenever wake word is OFF, so default behaviour is unchanged.
        self._wake_enabled     = get_wake_word_enabled()
        self._awake            = not self._wake_enabled
        self._wake_detector: WakeWordDetector | None = None
        self._wake_sleep_timeout = WAKE_SLEEP_TIMEOUT
        # ── Phase 1: Voice Foundations ───────────────────────────────────
        self._barge_enabled     = get_barge_in_enabled()
        self._grace_until      = 0.0        # monotonic deadline for follow-up without wake word
        self._grace_period      = float(get_grace_period())
        self._paused           = False      # Pause = deaf but reply/task continues
        self._barge_blocks     = 0          # consecutive barge-in positive blocks
        self._barge_score      = 0.0        # leaky syllable-bridging confidence accumulator (triggers >= 2.0)
        self._barge_consonant_hold = 0      # tolerates brief intra-word consonants (/s/, /t/, /k/)
        self._barge_preroll: list[bytes] = []  # candidate voiced blocks held until barge-in confirms
        self._mic_ring: deque[bytes] = deque(maxlen=4)  # 256 ms rolling pre-roll (keeps initial /st/, /w/)
        self._ambient_floor    = 0.0        # adaptive true room floor in 200-3500 Hz (capped at 0.04)
        self._barge_notified   = False      # log once per barge session
        self._barge_open_until = 0.0       # window after barge where PTT is bypassed & quiet voice boosted
        # UI hooks for Phase 1 controls
        self.ui.on_barge_toggle  = self._ui_barge_toggle
        self.ui.on_grace_change  = self._ui_grace_change
        self.ui.on_pause_toggle  = self._ui_pause_toggle
        self.ui.on_stop_all      = self._ui_stop_all
        self.ui.get_barge_state  = lambda: self._barge_enabled
        self.ui.get_grace_period = lambda: self._grace_period
        self.ui.get_pause_state  = lambda: self._paused
        self.ui.get_grace_remaining = lambda: max(0.0, self._grace_until - __import__('time').monotonic()) if self._grace_until else 0.0
        self.ui._on_region_capture = self._ui_region_capture
        # ── Phase 2: Offline & multi-provider ──────────────────────────────
        self._offline_mode = False
        self._offline_q: object = None  # asyncio.Queue when offline
        try:
            from memory.config_manager import get_provider as _gp
            self._provider_name = _gp()
        except Exception:
            self._provider_name = "auto"

        # Restore the saved push-to-talk preference. Doing it here rather than
        # in __init__ means the hotkey thread only exists once there is a
        # session to talk to.
        if get_push_to_talk_enabled():
            try:
                self.set_push_to_talk(True)
            except Exception as e:
                print(f"[JARVIS] ⚠ Push-to-talk unavailable: {e}")
        # UI control surface for the Wake Word settings section.
        self.ui.wake_is_ready    = wake_is_ready          # () -> bool
        self.ui.wake_get_state   = self._wake_state       # () -> dict
        self.ui.on_wake_toggle   = self._ui_wake_toggle   # (enable: bool) -> str
        self.ui.on_wake_manual   = self._ui_wake_manual   # () -> toggle awake/asleep
        self.ui.on_wake_install  = self._ui_wake_install  # () -> (ok, msg)

    # ── Wake word: state machine ─────────────────────────────────────────────

    def _build_config(self) -> types.LiveConnectConfig:
        from datetime import datetime

        # Load customization from config
        try:
            from memory.config_manager import load_api_keys
            _cfg = load_api_keys()
            self._asst_name = (_cfg.get("assistant_name") or "JARVIS").strip()
            selfuser_name = (_cfg.get("user_name") or "").strip()
            _user_name = selfuser_name
        except Exception:
            self._asst_name = "JARVIS"
            _user_name = ""

        try:
            from core.session_privacy import enabled as _incognito_enabled
            _private_session = _incognito_enabled()
        except Exception:
            _private_session = False
        memory     = {} if _private_session else load_memory()
        mem_str    = "" if _private_session else format_memory_for_prompt(memory)
        sys_prompt = _load_system_prompt()

        now      = datetime.now()
        time_str = now.strftime("%A, %B %d, %Y — %I:%M %p")
        time_ctx = (
            f"[CURRENT DATE & TIME]\n"
            f"Right now it is: {time_str}\n"
            f"Use this to calculate exact times for reminders.\n\n"
        )

        # Identity injection — overrides any hardcoded name in prompt.txt
        # Address form is a property of the language being spoken, so it is
        # stated as a principle rather than a two-language lookup — the model
        # already knows the respectful register of whatever language it is in.
        _addr = (f"ADDRESS: Always call the user '{_user_name}'."
                 if _user_name
                 else 'ADDRESS: Address the user with the ordinary respectful form '
                      'for a superior in the language you are currently speaking — '
                      '"sir" in English, its everyday equivalent in any other '
                      'language. Never an archaic or aristocratic form, and never '
                      'the form from a different language than the one you are '
                      'speaking in this sentence.')
        _persona = get_persona()
        _persona_line = (
            "EDITION: Female interface & vocal persona — composed, articulate, steady female operator presence."
            if _persona == "female"
            else "EDITION: Male interface & vocal persona — calm, authoritative, steady male operator presence."
        )
        identity_ctx = (
            f"[IDENTITY]\n"
            f"Your name is {self._asst_name}. "
            f"Always refer to yourself as {self._asst_name}.\n"
            f"{_persona_line}\n"
            f"{_addr}\n\n"
        )

        # Everything the model is told about *itself* is derived here, not
        # written into prompt.txt: the name comes from config, the platform from
        # the host, the capability list from the registries that were just
        # discovered. Rename the assistant, add a plugin or move to another OS
        # and this follows without anyone editing a prompt.
        _raw_decls = (TOOL_DECLARATIONS
                      + self._action_registry.get_tool_declarations()
                      + self._plugin_registry.get_tool_declarations())
        _all_decls = [
            ({
                **d,
                "parameters": sanitize_tool_parameters(
                    d.get("parameters") or {"type": "OBJECT", "properties": {}},
                    is_root=True,
                ),
            } if isinstance(d, dict) else d)
            for d in _raw_decls
        ]
        _names = {(d.get("name") if isinstance(d, dict) else getattr(d, "name", ""))
                  for d in _all_decls}
        sys_prompt = _render_prompt(sys_prompt, {
            "assistant_name": self._asst_name,
            "platform": f"{_platform.system()} {_platform.release()}".strip(),
            "capabilities": _describe_tools(_all_decls),
            # Level 1 of progressive disclosure: one line per skill (name +
            # trigger description). Bodies load later through skill_read.
            "skills": self._skill_registry.get_listing(),
            "limits": _describe_limits(
                has_vision="screen_process" in _names,
                has_mic=True,
            ),
        })

        soul_ctx = _load_soul_context()
        # Soul and both legacy identity sources are mutually exclusive. Keep
        # operational/tool rules while selecting exactly one personality owner.
        try:
            from core.soul.service import reconcile_legacy_prompt
            sys_prompt = reconcile_legacy_prompt(sys_prompt, soul_ctx)
        except Exception as exc:
            print(f"[Soul] Legacy prompt reconciliation failed safely: {type(exc).__name__}: {exc}")
        parts = [time_ctx, soul_ctx if soul_ctx else identity_ctx]
        if _private_session:
            parts.append(
                "[INCOGNITO SESSION]\nDo not save or recall personal memory, saved chat, screen, or camera context. "
                "Do not offer proactive help. Existing stored data is outside this session.\n"
            )
        # Presentation is user-owned and deliberately separate from edition,
        # capability, and safety. Invalid/missing settings fail to the clean,
        # concise Command profile.
        try:
            from core.experience import prompt_context as _experience_prompt
            parts.append(_experience_prompt())
        except Exception:
            pass
        # Shared by Gemini Live and the OpenAI adapters: retain discoverability after restarts.
        try:
            from core.topic_learning import prompt_index
            study_index = prompt_index()
            if study_index:
                parts.append(study_index)
        except Exception:
            pass
        try:
            from memory.accounts import format_connected_for_prompt
            parts.append(format_connected_for_prompt())
        except Exception:
            pass
        if mem_str:
            parts.append(mem_str)
        if not _private_session:
            try:
                from core.recall import context_for
                _rc = context_for("")
                if _rc:
                    parts.append(_rc)
            except Exception:
                pass
        try:
            from memory.taste_manager import format_for_prompt
            taste_context = format_for_prompt()
            if taste_context:
                parts.append(taste_context)
        except Exception:
            pass
        try:
            from memory.timeline import format_timeline_for_prompt
            tl_str = format_timeline_for_prompt(recent_limit=8)
            if tl_str:
                parts.append(tl_str)
        except Exception:
            pass
        # Soul imports the behavior interview and learned rules, but custom
        # skills and active specialist scope must remain available in both paths.
        try:
            from core.companions import format_behavior_and_companion_for_prompt
            beh_str = format_behavior_and_companion_for_prompt(
                include_personalization=not bool(soul_ctx)
            )
            if beh_str:
                parts.append(beh_str)
        except Exception:
            pass
        parts.append(sys_prompt)

        # gemini-3.8-live defaults tool calls to ASYNC (NON_BLOCKING); this
        # app's flow executes the tool and answers with its result, which is
        # the legacy blocking contract. Pin it there per Google's migration
        # guide — only on 3.8, older models reject the field on v1beta.
        if self._strip_tool_behavior or ("gemini-3.8" not in LIVE_MODEL and not self._enhanced_live):
            _all_decls = [
                ({k: v for k, v in d.items() if k != "behavior"}
                 if isinstance(d, dict) else d)
                for d in _all_decls
            ]
        elif "gemini-3.8" in LIVE_MODEL:
            _all_decls = [
                ({**d, "behavior": d.get("behavior") or "BLOCKING"}
                 if isinstance(d, dict) else d)
                for d in _all_decls
            ]

        _raw_voice = get_voice()
        _GEMINI_VOICES = {"Charon", "Fenrir", "Puck", "Orus", "Aoede", "Kore", "Leda", "Zephyr"}
        _gemini_voice = _raw_voice if _raw_voice in _GEMINI_VOICES else (
            "Aoede" if get_persona() == "female" else "Charon"
        )

        cfg = dict(
            response_modalities=["AUDIO"],
            output_audio_transcription={},
            input_audio_transcription={},
            system_instruction="\n".join(parts),
            tools=[{"function_declarations": _all_decls}],
            # Asks the server to issue session-resumption handles. Enabled but
            # NOT yet used: no handle is captured from the resumption update and
            # none is passed back here, so a reconnect starts a fresh session
            # rather than continuing the old one. Left on because the handles
            # cost nothing and are the prerequisite for doing it properly.
            # Hand back the handle captured from the last session_resumption
            # update. `handle=None` is exactly the old behaviour (ask for
            # handles, start fresh), so the first connect of a run is unchanged.
            session_resumption=types.SessionResumptionConfig(
                handle=self._resume_handle
            ),
            # Sliding-window compression: session never dies from a full context
            # window — JARVIS can stay in one conversation for hours
            context_window_compression=types.ContextWindowCompressionConfig(
                sliding_window=types.SlidingWindow(),
            ),
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(
                        voice_name=_gemini_voice
                    )
                )
            ),
        )
        _is38 = "gemini-3.8" in LIVE_MODEL
        if self._enhanced_live:
            # Proactive audio: JARVIS stays silent when speech isn't addressed
            # to it (background chatter, talking to someone else in the room).
            # On gemini-3.8-live proactive audio is ALWAYS ON server-side and
            # the proactivity field is rejected — so it is sent only to the
            # older models where it is still an opt-in.
            # (Affective dialog was dropped: gemini-3.1-flash-live does not
            #  support it, and it never reliably detected tone in practice.
            #  To restore it on a 2.5 native-audio model, add back:
            #  cfg["enable_affective_dialog"] = True )
            if get_proactive_audio_enabled() and not _is38:
                cfg["proactivity"] = types.ProactivityConfig(proactive_audio=True)

        if self._tuned_live:
            cfg.update(self._tuning_config())

        return types.LiveConnectConfig(**cfg)

    def _tuning_config(self) -> dict:
        """The optional knobs, kept apart so one bad field can be dropped wholesale.

        Every one of these is a preview-API field. If a future model release
        stops accepting any of them the connection fails at setup, so the run
        loop turns `_tuned_live` off and reconnects on the plain config rather
        than leaving the user with an assistant that will not start.
        """
        out: dict = {}

        # How long the server waits through a pause before deciding your turn is
        # over. This — not the size of the prompt — is what most of the delay
        # before a reply actually is, and the default has to suit everybody, so
        # it is necessarily cautious.
        turn = get_turn_tuning()
        if turn.get("enabled", True):
            detect = types.AutomaticActivityDetection(
                silence_duration_ms=turn["silence_ms"],
                prefix_padding_ms=turn["prefix_ms"],
            )
            if turn["end_sensitivity"] == "high":
                detect.end_of_speech_sensitivity = types.EndSensitivity.END_SENSITIVITY_HIGH
            elif turn["end_sensitivity"] == "low":
                detect.end_of_speech_sensitivity = types.EndSensitivity.END_SENSITIVITY_LOW
            if turn["start_sensitivity"] == "high":
                detect.start_of_speech_sensitivity = types.StartSensitivity.START_SENSITIVITY_HIGH
            elif turn["start_sensitivity"] == "low":
                detect.start_of_speech_sensitivity = types.StartSensitivity.START_SENSITIVITY_LOW
            out["realtime_input_config"] = types.RealtimeInputConfig(
                automatic_activity_detection=detect)

        # Screenshots and camera frames are tokenised at this resolution and then
        # stay in the session's context. 'medium' keeps on-screen text legible
        # for a fraction of a full-resolution frame.
        res = get_media_resolution()
        if res != "default":
            out["media_resolution"] = {
                "low":    types.MediaResolution.MEDIA_RESOLUTION_LOW,
                "medium": types.MediaResolution.MEDIA_RESOLUTION_MEDIUM,
                "high":   types.MediaResolution.MEDIA_RESOLUTION_HIGH,
            }[res]

        # Thinking is left at the server default deliberately. Forcing the budget
        # to zero was measured on gemini-3.1-flash-live over interleaved trials
        # and did not make the first word arrive sooner — this model does not
        # appear to deliberate on the Live path, so pinning the field only adds a
        # way for a future release to behave differently. Set "thinking_enabled"
        # in config/api_keys.json to true to let it reason instead.
        if get_thinking_enabled() and "gemini-3.8" not in LIVE_MODEL:
            # gemini-3.8-live REJECTS thinking_config/level — omit it there
            # (3.8 does interleaved reasoning without the field).
            out["thinking_config"] = types.ThinkingConfig(thinking_budget=-1)

        return out

    async def run(self):
        self._loop = asyncio.get_event_loop()
        import concurrent.futures as _cf
        self._loop.set_default_executor(
            _cf.ThreadPoolExecutor(max_workers=16, thread_name_prefix="jarvis-worker")
        )
        # Callback errors must never be reprinted in full at mic rate: the
        # printing runs on this loop and starves keepalive pings (2026-10-22
        # flood -> 1006 close). Distinct errors print once; repeats count.
        self._loop.set_exception_handler(throttled_loop_exception_handler)
        self._reconnect_event = asyncio.Event()

        # ── Wire the shared core services to the interface ───────────────────
        # The confirmation gate is useless without a way to ask, and a memory
        # trim is invisible without a way to say so. Both are bound once here
        # rather than passed down through every action signature.
        confirm_gate.bind(
            show = self.ui.show_confirm,
            hide = self.ui.hide_confirm,
            log  = self.ui.write_log,
        )
        set_trim_notifier(self.ui.write_log)

        # Tell the device picker the exact rates the streams open at, from the
        # constants that actually open them — so it can never list a device that
        # cannot be opened at them.
        audio_devices.configure(SEND_SAMPLE_RATE, RECEIVE_SAMPLE_RATE)

        # Enumerate audio devices off-thread. The settings drawer must never pay
        # for host-API enumeration on the Qt thread.
        audio_devices.prefetch()

        # The LAN dashboard is intentionally not started here. It binds a LAN
        # port and opens a firewall rule, so it starts only after the owner
        # explicitly presses Remote Control (see _make_remote_key).

        # Start multi-channel webhook server (inbound from WhatsApp, Discord,
        # Slack, etc.). Injects inbound messages into the Live session.
        try:
            webhook_url = start_webhook()
            get_gateway().set_inbound_inject(
                lambda channel_id, sender, text: _inject_inbound(
                    self, channel_id, sender, text
                )
            )
            print(f"[MultiChannel] 🌐 Webhook: {webhook_url}")
        except Exception as e:
            print(f"[MultiChannel] Webhook disabled: {e}")

        while True:
            active_engine = "gemini"
            pref = "auto"
            _resumed_with = False
            live_model = ""
            try:
                print("[JARVIS] Connecting...")
                if not self._proactive_recycle_pending:
                    self.ui.set_state("THINKING")
                # Pick the configured voice provider. Explicit OpenAI and Claude
                # never fail over to a different provider.
                global LIVE_MODEL
                _forced_eng = getattr(self, "_force_engine_once", "")
                self._force_engine_once = ""
                from memory.config_manager import get_provider
                pref = get_provider()
                resolved_engine = _resolve_live_engine()
                active_engine = resolved_engine if pref in {"openai", "anthropic"} else (_forced_eng or resolved_engine)
                self._active_engine = active_engine

                _resumed_with = self._resume_handle is not None and active_engine == "gemini"
                if active_engine == "openai":
                    from memory.config_manager import get_openai_cfg
                    live_model = get_openai_cfg()["realtime_model"]
                elif active_engine == "anthropic":
                    from memory.config_manager import get_anthropic_cfg
                    live_model = get_anthropic_cfg()["model"]
                else:
                    live_model = _gemini.live_model()
                LIVE_MODEL = live_model
                config = self._build_config()

                if active_engine == "openai":
                    from core.openai_live import connect_openai_live
                    print("[JARVIS] Live engine: OpenAI")
                    live_cm = connect_openai_live(
                        api_key=_get_openai_key(),
                        live_config=config,
                        voice=get_voice(),
                        persona=get_persona(),
                    )
                elif active_engine == "anthropic":
                    from core.local_speech_live import connect_anthropic_live
                    print("[JARVIS] Live engine: Claude with on-device speech")
                    live_cm = connect_anthropic_live(live_config=config)
                else:
                    print("[JARVIS] Live engine: Gemini")
                    # Fresh client on every reconnect — avoids stale HTTP session state.
                    # Older rungs: v1alpha carries the proactivity field.
                    # gemini-3.8-live: GA surface is v1beta (Google's own examples),
                    # and the proactivity field must NOT be sent to it.
                    client = genai.Client(
                        api_key=_get_api_key(),
                        http_options={"api_version": (
                            "v1beta" if "gemini-3.8" in live_model
                            else ("v1alpha" if self._enhanced_live else "v1beta")
                        )}
                    )
                    live_cm = client.aio.live.connect(model=live_model, config=config)

                async with (
                    live_cm as session,
                    asyncio.TaskGroup() as tg,
                ):
                    if active_engine != "gemini" and getattr(session, "model", None):
                        LIVE_MODEL = session.model
                        live_model = session.model
                        if getattr(session, "engine", "").endswith("-local-speech"):
                            label = "Claude" if active_engine == "anthropic" else "OpenAI"
                            self.ui.write_log(f"SYS: {label} connected with on-device speech (turn-by-turn).")
                    self.session          = session
                    self.audio_in_queue   = asyncio.Queue()
                    # 1024-sample mic blocks @16 kHz = 64 ms each, so 64 blocks
                    # ≈ 4 s of ceiling. Drop-oldest (out_put_drop_oldest) keeps
                    # freshness instead of building a stale replay backlog when
                    # the websocket send stalls — 200 (≈13 s) was both too much
                    # latency on recovery and, before PR #7, silent until full.
                    self.out_queue        = asyncio.Queue(maxsize=64)
                    self._turn_done_event = asyncio.Event()
                    self._session_recycler.on_connect()
                    _was_proactive_recycle = self._proactive_recycle_pending
                    self._proactive_recycle_pending = False

                    # Reset transient state that must not carry over from a previous session
                    self._pending_vision       = None
                    self._vision_cam_active    = False
                    self._vision_close_pending = False
                    self._vision_busy          = False
                    self._vision_last_time     = 0.0
                    self._interrupted          = False
                    self._interrupted_at       = 0.0
                    self._last_interrupted_rx  = 0.0
                    self._abort_playback.clear()

                    # Leaving offline? clear banner before new session
                    try:
                        self._exit_offline_mode()
                    except Exception:
                        pass
                    print("[JARVIS] Connected.")

                    if _was_proactive_recycle:
                        # Seamless 15-min background recycle: preserve current
                        # wake/sleep state and keep the HUD chat log noise-free.
                        if self._wake_enabled:
                            self._ensure_wake_detector()
                            self.ui.set_state("LISTENING" if self._awake else "SLEEPING")
                        else:
                            self._awake = True
                            self.ui.set_state("LISTENING")
                        print(
                            f"[SessionRecycle] ♻️ Recycled seamlessly "
                            f"(cycle #{self._session_recycler.recycle_count}, "
                            f"resumed={_resumed_with})"
                        )
                    else:
                        if _resumed_with:
                            # Say it plainly: the difference between "it reconnected"
                            # and "it reconnected and still knows what we were doing"
                            # is the whole point, and it is invisible otherwise.
                            self.ui.write_log("SYS: Reconnected — conversation restored.")

                        # Wake word: if enabled, come up ASLEEP on fresh start,
                        # but keep an already-awake resumed session awake.
                        if self._wake_enabled:
                            self._ensure_wake_detector()
                            if _resumed_with and self._awake:
                                self.ui.set_state("LISTENING")
                            else:
                                self._awake = False
                                self.ui.set_state("SLEEPING")
                                self.ui.write_log("SYS: JARVIS online — sleeping. Say 'Hey Jarvis' to wake me.")
                        else:
                            self._awake = True
                            self.ui.set_state("LISTENING")
                            self.ui.write_log("SYS: JARVIS online.")

                    if self._dashboard:
                        await self._dashboard.broadcast({"type": "status", "state": "active"})

                    self._reconnect_event.clear()  # ignore requests from before this session
                    tg.create_task(self._watch_reconnect())
                    tg.create_task(self._send_realtime())
                    tg.create_task(self._listen_audio())
                    tg.create_task(self._receive_audio())
                    tg.create_task(self._play_audio())
                    tg.create_task(self._run_system_monitor())
                    tg.create_task(self._run_background_monitor())
                    tg.create_task(self._run_proactive_mode())
                    tg.create_task(self._run_heartbeat())
                    tg.create_task(self._run_screen_memory_capture())
                    tg.create_task(self._run_session_recycle())
                    tg.create_task(self._run_sleep_watch())
                    if self._dashboard:
                        tg.create_task(self._relay_phone_audio())

                    # Morning briefing — fires once per process launch (if enabled).
                    # Skipped in wake-word mode: it comes up asleep, and a briefing
                    # would mean talking while "asleep".
                    if not self._briefing_sent and get_brief_enabled() and self._awake:
                        self._briefing_sent = True
                        tg.create_task(self._send_startup_briefing())

            except KeyboardInterrupt:
                raise
            except SystemExit:
                raise
            except BaseException as e:
                # Catches both Exception and BaseExceptionGroup (Python 3.11+
                # TaskGroup raises BaseExceptionGroup when tasks are cancelled
                # externally, which `except Exception` would miss, letting the
                # exception escape the while-loop and causing asyncio.run() to
                # start shutdown — resulting in "executor after shutdown" errors).
                # Voluntary reconnect (voice change) — not an error. Rebuild the
                # session immediately with no backoff and no scary logs.
                if _is_reconnect_signal(e):
                    print("[JARVIS] Voluntary reconnect requested.")
                    if not _keep_context_of(e):
                        # A deliberate clean slate (voice change) — drop the
                        # handle so the next connect really does start empty.
                        self._resume_handle = None
                    self._conn_backoff = 0
                    continue

                self._proactive_recycle_pending = False

                # A resumption handle the server will not accept — expired, or
                # belonging to a session it has since dropped. Without this, the
                # same dead handle would be replayed on every retry and the
                # assistant would never come back at all: the feature meant to
                # survive a reconnect would be the thing preventing one. Drop it
                # once and let the next attempt start clean.
                if _resumed_with and (
                    "resum" in str(e).lower()
                    or "handle" in str(e).lower()
                    or "INVALID_ARGUMENT" in str(e)
                    or "NOT_FOUND" in str(e)
                ):
                    print("[JARVIS] 🔗 Resumption handle rejected — starting a fresh session")
                    self.ui.write_log("SYS: Could not restore the conversation — starting fresh.")
                    self._resume_handle = None
                    self._conn_backoff = 0
                    continue

                # A TaskGroup's own message hides the actionable child error.
                err_str = _flatten_error_text(e)

                # The realtime sender watchdog is a transport recovery signal,
                # not evidence that Gemini rejected turn-taking/media tuning.
                # Previously the substring `realtime_input` incorrectly matched
                # the API-drift branch below, disabled valid features, dumped an
                # alarming ExceptionGroup traceback, and reconnected in a tight
                # loop. Rebuild quietly with bounded consecutive-stall backoff.
                if _is_realtime_send_stall(err_str):
                    delay = min(8.0, 2 ** max(0, self._realtime_send_stalls - 1))
                    print(
                        f"[JARVIS] Realtime audio transport stalled — "
                        f"reconnecting in {delay:g}s."
                    )
                    self.ui.write_log(
                        "NET: Live audio transport paused; reconnecting automatically."
                    )
                    self._conn_backoff = 0
                    await asyncio.sleep(delay)
                    continue

                _network_markers = (
                    "TimeoutError", "timed out", "getaddrinfo", "CancelledError",
                    "ConnectionRefusedError", "OSError", "Cannot connect",
                )
                _looks_like_network = any(marker in err_str for marker in _network_markers)
                try:
                    diagnostic_path = _write_connection_failure(
                        e,
                        engine=getattr(self, "_active_engine", "unknown"),
                    )
                except OSError:
                    diagnostic_path = None
                if _looks_like_network:
                    friendly = _connection_user_message(err_str)
                    print(f"[JARVIS] {friendly}")
                    self.ui.write_log(f"NET: {friendly}")
                    if diagnostic_path is not None:
                        print(f"[JARVIS] Technical details saved to {diagnostic_path}")
                else:
                    # Keep the console concise; the complete redacted traceback is
                    # available in the diagnostic log for support and debugging.
                    if active_engine == "gemini":
                        print(f"[JARVIS] Connection error ({type(e).__name__}): {err_str[:240]}")
                    else:
                        print(f"[JARVIS] Voice connection error ({type(e).__name__})")

                # Out of quota, or this model is not available to this key —
                # step down the ladder and reconnect straight away. If Gemini
                # rungs are exhausted AND an OpenAI key is configured in 'auto'
                # mode, seamlessly fail over to OpenAI Live!
                if getattr(self, "_active_engine", "gemini") == "gemini" and _gemini.note_live_failure(live_model, err_str):
                    nxt = _gemini.live_model()
                    if nxt != live_model:
                        self._tuned_live = True
                        self._enhanced_live = True
                        self._strip_tool_behavior = False
                        self.ui.write_log(
                            f"SYS: Switching to {nxt.split('/')[-1]} — the previous "
                            f"model is unavailable or out of quota."
                        )
                        self._conn_backoff = 0
                        continue
                    elif _get_openai_key() and _resolve_live_engine(skip_engine="gemini") == "openai":
                        self._force_engine_once = "openai"
                        self.ui.write_log(
                            "SYS: Gemini Live rate-limited — failing over seamlessly to OpenAI Live."
                        )
                        self._conn_backoff = 0
                        continue
                    else:
                        self.ui.write_log("SYS: Every live model is rate-limited — retrying.")
                        self._conn_backoff = 15
                        await asyncio.sleep(self._conn_backoff)
                        continue

                if getattr(self, "_active_engine", "") == "openai" and (
                    "429" in err_str or "quota" in err_str.lower() or "rate limit" in err_str.lower()
                ):
                    if _get_api_key() and _resolve_live_engine(skip_engine="openai") == "gemini":
                        self._force_engine_once = "gemini"
                        self.ui.write_log(
                            "SYS: OpenAI Live rate-limited — failing over seamlessly to Gemini Live."
                        )
                        self._conn_backoff = 0
                        continue

                err_low = err_str.lower()
                is_bad_api_key = any(
                    k in err_low
                    for k in (
                        "api key not valid",
                        "api_key_invalid",
                        "api key expired",
                        "invalid api key",
                        "incorrect api key",
                    )
                )

                # Invalid API key — stop hammering the API, prompt re-configuration
                if is_bad_api_key:
                    self.ui.write_log("ERR: API key invalid — please re-enter your key.")
                    self.ui.set_state("SLEEPING")
                    self.ui.prompt_reconfig()
                    while not self.ui._win._ready:
                        await asyncio.sleep(1)
                    print("[JARVIS] New API key saved — reconnecting...")
                    self._conn_backoff = 1
                    continue

                if getattr(self, "_active_engine", "gemini") != "gemini" and not _looks_like_network:
                    self.ui.write_log("ERR: Voice not connected. Check provider access and local speech setup.")

                # Turn-taking / media / thinking knobs rejected by the server
                # (preview API drift) — drop them first, because they are the
                # newest fields and the cheapest to lose.
                if active_engine == "gemini" and self._tuned_live and (
                    "INVALID_ARGUMENT" in err_str
                    or "1007" in err_str
                    or "Unknown name" in err_str
                    or "unexpected keyword" in err_str
                    or "media_resolution" in err_low
                    or "thinking" in err_low
                ):
                    self._tuned_live = False
                    print("[JARVIS] Live tuning rejected — reconnecting without it.")
                    continue

                # Proactive audio rejected by the server (preview API drift) —
                # drop it and reconnect with the plain config.
                if active_engine == "gemini" and self._enhanced_live and (
                    "INVALID_ARGUMENT" in err_str
                    or "1007" in err_str
                    or "proactiv" in err_low
                    or "Unknown name" in err_str
                    or "unexpected keyword" in err_str
                ):
                    self._enhanced_live = False
                    self.ui.write_log(
                        "SYS: Proactive audio unavailable — reconnecting without it."
                    )
                    continue

                # Tool `behavior` or unsupported voice rejected on a fallback model
                if active_engine == "gemini" and not self._strip_tool_behavior and (
                    "INVALID_ARGUMENT" in err_str
                    or "1007" in err_str
                    or "behavior" in err_low
                    or "voice" in err_low
                    or "Unknown name" in err_str
                ):
                    self._strip_tool_behavior = True
                    if "voice" in err_low:
                        try:
                            from memory.config_manager import save_voice
                            save_voice("Aoede" if get_persona() == "female" else "Charon")
                        except Exception:
                            pass
                    print("[JARVIS] Stripping tool behavior / resetting voice — reconnecting.")
                    continue

                # Persistent handshake rejection (1007 / 1008 / INVALID_ARGUMENT)
                # even on stripped config: step down to the next Live model rung
                # instead of falsely blaming the user's API key!
                if active_engine == "gemini" and ("1007" in err_str or "1008" in err_str or "INVALID_ARGUMENT" in err_str):
                    _gemini._cool(live_model, 1800)
                    nxt = _gemini.live_model()
                    if nxt != live_model:
                        self._tuned_live = True
                        self._enhanced_live = True
                        self._strip_tool_behavior = False
                        self.ui.write_log(
                            f"SYS: Switching Live model to {nxt.split('/')[-1]}..."
                        )
                        self._conn_backoff = 0
                        continue

                # Network / timeout errors — log clearly and back off
                is_net_err = _looks_like_network
                if is_net_err:
                    # Phase 2.1 — offer local LLM instead of just backing off
                    try:
                        from memory.config_manager import get_offline_fallback_enabled as _gofe
                        if _gofe() and get_provider() not in {"openai", "anthropic"}:
                            try:
                                self.ui.set_offline(True, "no cloud — trying local LLM")
                            except Exception:
                                pass
                            try:
                                await asyncio.wait_for(
                                    self._run_offline_mode(reason=_connection_user_message(err_str)),
                                    timeout=600,
                                )
                            except asyncio.TimeoutError:
                                pass
                            except Exception as e:
                                print(f"[JARVIS] Offline mode ended: {e}")
                            try:
                                self._exit_offline_mode()
                            except Exception:
                                pass
                            self._conn_backoff = 3
                            continue
                    except Exception:
                        pass
                    _conn_backoff = min(getattr(self, "_conn_backoff", 3) * 2, 60)
                    self._conn_backoff = _conn_backoff
                    self.ui.write_log(
                        f"NET: Retrying automatically in {_conn_backoff}s. "
                        "Use Retry Connection to try immediately."
                    )
                elif "already connected" in err_str:
                    # 1008 — the server still holds the session that just died
                    # on OUR side. It reaps it on its own schedule; hammering a
                    # fresh connect every 3 s only prints the same wall of
                    # errors again. Give it room, then retry.
                    self._conn_backoff = 10
                else:
                    self._conn_backoff = 3
            finally:
                self.session = None
                # Only save if there was a real conversation (≥3 turns)
                if len(self._session_log) >= 3:
                    _keep_task(asyncio.create_task(self._save_session_summary()))

            self.set_speaking(False)
            self.ui.set_state("SLEEPING")

            if self._dashboard:
                await self._dashboard.broadcast({"type": "status", "state": "sleeping"})

            delay = getattr(self, "_conn_backoff", 3)
            print(f"[JARVIS] Reconnecting in {delay}s...")
            await self._wait_before_reconnect(delay)

def _parse_cli_persona(argv: list[str]) -> str | None:
    for idx, arg in enumerate(argv):
        low = arg.strip().lower()
        if low in ("--female", "-f"):
            return "female"
        if low in ("--male", "-m"):
            return "male"
        if low == "--persona" and idx + 1 < len(argv):
            val = argv[idx + 1].strip().lower()
            if val in ("male", "female"):
                return val
        if low.startswith("--persona="):
            val = low.split("=", 1)[1].strip()
            if val in ("male", "female"):
                return val
    return None


def main():
    cli_persona = _parse_cli_persona(sys.argv[1:])
    skip_int = any(a.strip().lower() == "--skip-integrations" for a in sys.argv[1:])
    if skip_int:
        os.environ["JARVIS_SKIP_INTEGRATIONS_PROMPT"] = "1"
    ui = JarvisUI("face.png")
    if cli_persona:
        ui.select_persona(cli_persona)

    # Update checks are independent of provider setup. Bind the owner-only HUD
    # gate and check in the background as soon as the interface exists, so a
    # slow/offline Git host never delays first paint or onboarding.
    confirm_gate.bind(show=ui.show_confirm, hide=ui.hide_confirm, log=ui.write_log)
    update_manager.start_startup_check(player=ui, log=ui.write_log)

    def runner():
        ui.wait_for_api_key()
        ui.wait_for_integrations()
        ui.wait_for_persona()
        jarvis = JarvisLive(ui)
        try:
            asyncio.run(jarvis.run())
        except KeyboardInterrupt:
            print("\n🔴 Shutting down...")

    threading.Thread(target=runner, daemon=True).start()
    ui.root.mainloop()

if __name__ == "__main__":
    main()