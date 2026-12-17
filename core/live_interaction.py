"""Wake, UI control handlers, text commands, speaking and interruption: methods moved out of main.JarvisLive unchanged."""
from core.tasks import keep as _keep_task
import asyncio
import time
from pathlib import Path
from memory.config_manager import save_wake_word_enabled, save_barge_in_enabled, save_grace_period
from core import gemini as _gemini
from core.wake_word import WakeWordDetector, is_ready as wake_is_ready, install_and_download as wake_install
from core.live_common import *  # noqa: F401,F403


class LiveInteractionMixin:
    def _wake_state(self) -> dict:
        # A loaded, running detector is definitively ready; otherwise fall back
        # to the cheap on-disk model-file check (no Model construction).
        ready = bool(self._wake_detector and self._wake_detector.ready) or wake_is_ready()
        return {"enabled": self._wake_enabled, "awake": self._awake, "ready": ready}

    def _ensure_wake_detector(self) -> bool:
        """Load the detector once (model loads on first start). Idempotent."""
        if self._wake_detector is None:
            self._wake_detector = WakeWordDetector(
                on_detect=self._on_wake_detected,
                logger=lambda m: print(f"[Wake] {m}"),
                notify=lambda m: self.ui.write_log(f"SYS: {m}"),
            )
        if not self._wake_detector.ready:
            return self._wake_detector.start()
        return True

    def _on_wake_detected(self) -> None:
        """Called from the detector thread when 'Hey Jarvis' is heard."""
        self.wake(reason="wake word")

    def wake(self, reason: str = "wake word") -> None:
        # Grace window also wakes — follow-up doesn't need "Hey Jarvis"
        if self._awake:
            return
        self._awake = True
        self._paused = False
        self._grace_until = 0.0
        self._last_user_speech = time.monotonic()   # start the auto-sleep clock now
        if not self.ui.muted:
            self.ui.set_state("LISTENING")
        self.ui.write_log(f"SYS: Awake — {reason}.")

    def sleep(self, reason: str = "timeout") -> None:
        if not self._awake:
            return
        self._awake = False
        self._paused = False
        self._grace_until = 0.0
        self.set_speaking(False)
        self.ui.set_state("SLEEPING")
        self.ui.write_log(f"SYS: Sleeping — {reason}. Say 'Hey Jarvis' to wake me.")

    # ── Phase 1: Pause vs Stop, Barge-in, Grace ──────────────────────────
    def _ui_barge_toggle(self, enable=None) -> str:
        if enable is None:
            self._barge_enabled = not self._barge_enabled
        else:
            self._barge_enabled = bool(enable)
        try:
            save_barge_in_enabled(self._barge_enabled)
        except Exception:
            pass
        self.ui.write_log(f"SYS: Barge-in {'on' if self._barge_enabled else 'off'}.")
        return self._barge_enabled

    def _ui_grace_change(self, seconds: int) -> None:
        try:
            seconds = int(seconds)
        except Exception:
            return
        self._grace_period = float(max(0, min(30, seconds)))
        try:
            save_grace_period(int(self._grace_period))
        except Exception:
            pass
        if hasattr(self.ui, '_grace_spin'):
            try:
                if int(self.ui._grace_spin.value()) != int(self._grace_period):
                    self.ui._grace_spin.setValue(int(self._grace_period))
            except Exception:
                pass

    def _ui_pause_toggle(self) -> str:
        """Pause = deaf but keep replying/working. Resume = listen again."""
        if not self._awake:
            self.wake(reason="pause toggle")
            return "listening"
        self._paused = not self._paused
        if self._paused:
            self.ui.set_state("PAUSED")
            self.ui.write_log("SYS: Paused — listening off, tasks continue. Tap again to resume.")
            return "paused"
        else:
            self.ui.set_state("LISTENING" if not self._is_speaking else "SPEAKING")
            self.ui.write_log("SYS: Resumed — listening.")
            return "listening"

    def _ui_stop_all(self) -> None:
        """Stop = hard stop: drain audio, clear queues, end turn."""
        self._paused = False
        self._grace_until = 0.0
        self.interrupt()
        # also clear pending vision / grace
        self._pending_vision = None
        self._vision_busy = False
        self.ui.write_log("SYS: Stopped — all tasks and audio cleared.")
        try:
            self.ui.set_state("LISTENING" if self._awake else "SLEEPING")
        except Exception:
            pass

    def _ui_region_capture(self, x: int, y: int, w: int, h: int) -> None:
        """Called from UI thread when user drags a region. Injects a vision turn."""
        try:
            import asyncio as _aio  # noqa: F401
            from actions.screen_processor import _capture_region as _cr
            img_b, mime_t = _cr(int(x), int(y), int(w), int(h))
            self._pending_vision = (img_b, mime_t, f"What do you see in this region ({x},{y} {w}x{h})?", "region")
            # show preview
            try:
                self.ui._cam_preview.show_frame(img_b)
                from PyQt6.QtCore import QSizeF as _QS  # noqa: F401
                cw = self.ui.centralWidget()
                pw = 244
                ph = self.ui._cam_preview.height()
                self.ui._cam_preview.setGeometry(cw.width() - 420 - pw - 12, cw.height() - ph - 28, pw, ph)
                self.ui._cam_preview.show(); self.ui._cam_preview.raise_()
            except Exception:
                pass
            # send as a turn if session exists
            async def _send():
                if getattr(self, 'session', None):
                    try:
                        await self.session.send_client_content(
                            turns={"role": "user", "parts": [{"inline_data": {"data": img_b, "mime_type": mime_t}}, {"text": self._pending_vision[2]}]},
                            turn_complete=True,
                        )
                    except Exception as e:
                        print(f"[Region] send failed: {e}")
            try:
                loop = asyncio.get_event_loop()
                if loop.is_running():
                    _keep_task(loop.create_task(_send()))
            except Exception:
                pass
        except Exception as e:
            print(f"[Region] capture failed: {e}")


    async def _run_offline_mode(self, reason: str = "network error") -> None:
        """Local-LLM fallback when Live is unreachable. Text I/O; voice if STT/TTS installed."""
        self._offline_mode = True
        self._offline_q: asyncio.Queue = asyncio.Queue()
        try:
            from memory.config_manager import get_offline_fallback_enabled
            if not get_offline_fallback_enabled():
                self._offline_mode = False
                return
        except Exception:
            pass
        try:
            self.ui.set_offline(True, reason[:120])
            self.ui.set_state("LISTENING")
        except Exception:
            pass
        print(f"[JARVIS] OFFLINE MODE — {reason} — type to chat via local LLM")
        system_prompt = ""
        try:
            from pathlib import Path as _P  # noqa: F401
            for cand in [Path("core/prompt.txt"), Path(__file__).resolve().parent.parent / "core" / "prompt.txt"]:
                if cand.exists():
                    system_prompt = cand.read_text(encoding="utf-8")[:4000]
                    break
        except Exception:
            pass
        soul_ctx = _load_soul_context()
        try:
            from core.soul.service import reconcile_legacy_prompt
            system_prompt = reconcile_legacy_prompt(system_prompt, soul_ctx)
        except Exception as exc:
            print(f"[Soul] Legacy prompt reconciliation failed safely: {type(exc).__name__}: {exc}")
        if soul_ctx:
            system_prompt = soul_ctx + "\n\n" + system_prompt
        history: list[dict] = []
        if system_prompt:
            history.append({"role": "system", "content": system_prompt})
        try:
            from core.llm_client import ensure_ollama_running
            ensure_ollama_running(timeout=8)
        except Exception:
            pass
        consecutive_fails = 0
        while getattr(self, '_offline_mode', False):
            try:
                text = await asyncio.wait_for(self._offline_q.get(), timeout=18.0)
            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:
                break
            text = (text or "").strip()
            if not text:
                continue
            history.append({"role": "user", "content": text})
            self.ui.set_state("THINKING")
            reply = ""
            try:
                try:
                    from core.provider import text as _pt
                    reply = _pt([text], tier="smart", config={"system_instruction": system_prompt}, timeout_ms=20000, default="")
                except Exception:
                    reply = ""
                if not reply:
                    from core.llm_client import call_llm
                    raw = call_llm(history, timeout=60)
                    reply = (raw.get("content") or "").strip()
                if reply:
                    history.append({"role": "assistant", "content": reply})
                    self.ui.write_log(f"JARVIS (offline): {reply}")
                    self.ui.set_state("SPEAKING")
                    try:
                        from memory.config_manager import get_local_tts_enabled
                        if get_local_tts_enabled():
                            from core.local_voice import speak_text
                            import threading as _th
                            _th.Thread(target=lambda: speak_text(reply), daemon=True).start()
                    except Exception:
                        pass
                    await asyncio.sleep(0.2)
                    self.ui.set_state("LISTENING")
                    consecutive_fails = 0
                else:
                    self.ui.write_log("SYS: (offline) No reply — local model may be down. Try: ollama serve && ollama pull llama3.2")
                    consecutive_fails += 1
            except Exception as e:
                self.ui.write_log(f"SYS: Offline error — {e}")
                consecutive_fails += 1
            if len(history) > 12:
                history = history[:1] + history[-10:]
            if consecutive_fails >= 3:
                self.ui.write_log("SYS: Offline model failing — waiting 15s…")
                await asyncio.sleep(15)
                consecutive_fails = 0

    def request_connection_retry(self) -> None:
        """Interrupt offline/backoff waiting so the owner can retry immediately."""
        self._retry_connection_requested.set()
        self._conn_backoff = 0
        if getattr(self, "_offline_mode", False):
            self._offline_mode = False
            loop = getattr(self, "_loop", None)
            queue = getattr(self, "_offline_q", None)
            if loop is not None and queue is not None:
                try:
                    loop.call_soon_threadsafe(queue.put_nowait, "")
                except RuntimeError:
                    pass
        try:
            self.ui.write_log("NET: Retrying the live AI connection now…")
            self.ui.set_offline(False)
        except Exception:
            pass

    async def _wait_before_reconnect(self, delay: float) -> None:
        remaining = max(0.0, float(delay))
        while remaining > 0 and not self._retry_connection_requested.is_set():
            step = min(0.25, remaining)
            await asyncio.sleep(step)
            remaining -= step
        self._retry_connection_requested.clear()

    def _exit_offline_mode(self):
        if getattr(self, '_offline_mode', False):
            self._offline_mode = False
            try:
                self.ui.set_offline(False)
            except Exception:
                pass
            print("[JARVIS] Exiting offline mode — reconnecting to Live")

    async def _run_sleep_watch(self) -> None:
        """Auto-sleep after the configured silence window (wake-word mode only)."""
        while True:
            await asyncio.sleep(5)
            if not self._wake_enabled or not self._awake:
                continue
            with self._speaking_lock:
                speaking = self._is_speaking
            if speaking:
                continue
            if (time.monotonic() - self._last_user_speech) > self._wake_sleep_timeout:
                self.sleep(reason="no speech for 2 minutes")

    # ── Wake word: UI callbacks (called from the Qt thread) ──────────────────

    def _ui_wake_toggle(self, enable: bool) -> str:
        """Enable/disable wake word from the settings UI. Returns a status token:
        'enabled' | 'disabled' | 'need_download'."""
        if enable:
            if not wake_is_ready():
                return "need_download"
            self._wake_enabled = True
            save_wake_word_enabled(True)
            self._ensure_wake_detector()
            self.sleep(reason="wake word enabled")
            return "enabled"
        else:
            self._wake_enabled = False
            save_wake_word_enabled(False)
            self.wake(reason="wake word disabled")
            return "disabled"

    def _ui_wake_manual(self) -> None:
        """Manual sleep/wake button in the UI."""
        if not self._wake_enabled:
            return
        if self._awake:
            self.sleep(reason="you tapped sleep")
        else:
            self.wake(reason="you tapped wake")

    def _ui_wake_install(self) -> tuple[bool, str]:
        """Download openwakeword + the model (runs in a UI worker thread)."""
        # Triggered by the user pressing the button, so its progress is exactly
        # what they are waiting to see.
        return wake_install(logger=lambda m: print(f"[Wake] {m}"),
                            notify=lambda m: self.ui.write_log(f"SYS: {m}"))

    def plugin_say(self, instruction: str) -> None:
        """
        Thread-safe speech channel for plugins: lets a plugin ask JARVIS to
        say something short WHILE its run() is still executing (plugins block
        their executor thread, so they can't speak through the tool response
        until they finish). The instruction is injected into the Live session
        exactly like a proactive check-in; Gemini phrases it naturally in the
        user's language. Silently a no-op when no session is connected.
        """
        loop = getattr(self, "_loop", None)
        if not loop or not self.session:
            return

        async def _say():
            try:
                await self.session.send_client_content(
                    turns={"role": "user", "parts": [{"text": instruction}]},
                    turn_complete=True,
                )
            except Exception as e:
                print(f"[PluginSay] {e}")

        try:
            asyncio.run_coroutine_threadsafe(_say(), loop)
        except Exception as e:
            print(f"[PluginSay] {e}")

    def request_reconnect(
        self,
        keep_context: bool = True,
        reason: str = "",
        silent: bool = False,
    ):
        """Thread-safe: ask the run loop to tear down and rebuild the Live
        session. Called from the Qt thread or background loop tasks. No-op
        until the async loop and reconnect event exist.

        `keep_context=False` drops the resumption handle so the new session
        starts empty — only for changes the server cannot apply to a resumed
        session. `silent=True` suppresses HUD chat log chatter for routine
        proactive 15-min WebSocket recycles."""
        loop = getattr(self, "_loop", None)
        ev   = self._reconnect_event
        self._reconnect_keep   = keep_context
        self._reconnect_reason = reason
        self._reconnect_silent = silent
        if loop and ev is not None:
            loop.call_soon_threadsafe(ev.set)
        elif ev is not None:
            ev.set()

    def _on_voice_change(self, *_args):
        """Voice picker applied.

        The voice is baked into the session at connect time, so a rebuild is
        required. It is rebuilt WITHOUT the resumption handle on purpose:
        resuming restores the server's own session state, and the safe reading
        is that it restores the voice with it — which would make the picker
        appear to do nothing. Losing context here is acceptable because changing
        voice is a deliberate, rare act; losing it on a dropped packet was not."""
        self.request_reconnect(keep_context=False, reason="new voice")

    def _on_audio_device_change(self, *_args):
        """Microphone or speaker changed. Both streams are opened inside the
        session TaskGroup, so they can only be re-opened by rebuilding it —
        but the conversation is kept, which is the whole reason resumption
        landed before this feature did."""
        self.request_reconnect(keep_context=True, reason="audio device")

    def _on_integrations_change(self, *_args):
        """Connected accounts updated mid-session — refresh system prompt silently."""
        self.request_reconnect(keep_context=True, reason="integrations", silent=True)

    def _on_incognito_change(self, enabled: bool):
        """Apply privacy immediately and discard server-side conversation context.

        Blocking capture/persistence is immediate. A fresh Live session ensures
        context loaded before Incognito was enabled is no longer available.
        Disabling also starts fresh so private-session content cannot cross back.
        """
        self.interrupt()
        self._session_log = []
        self.request_reconnect(
            keep_context=False,
            reason="Incognito on" if enabled else "Incognito off",
        )

    async def _watch_reconnect(self):
        """Session-scoped task: when a voluntary reconnect is requested, raise a
        signal that unwinds the TaskGroup so the run loop rebuilds the session."""
        assert self._reconnect_event is not None
        await self._reconnect_event.wait()
        self._reconnect_event.clear()
        keep   = self._reconnect_keep
        reason = getattr(self, "_reconnect_reason", "") or "settings"
        silent = getattr(self, "_reconnect_silent", False)
        self._reconnect_silent = False
        if not silent:
            self.ui.write_log(
                f"SYS: Applying {reason} — reconnecting"
                + ("..." if keep else " (starting a fresh conversation)...")
            )
        raise _ReconnectSignal(keep_context=keep)

    def _make_remote_key(self):
        """Called from Qt main thread when user presses Remote Control."""
        if self._dashboard is None:
            try:
                from dashboard.server import DashboardServer
                self._dashboard = DashboardServer()
                self._dashboard.set_connect_callback(self._on_phone_connected)
                loop = self._loop
                if not loop or not loop.is_running():
                    raise RuntimeError("JARVIS event loop is not running")
                asyncio.run_coroutine_threadsafe(self._dashboard.serve(), loop)
                asyncio.run_coroutine_threadsafe(self._process_dashboard_commands(), loop)
                self.ui.write_log("SYS: Private LAN dashboard started by explicit request.")
            except Exception as exc:
                self._dashboard = None
                self.ui.write_log(
                    "SYS: Dashboard unavailable. "
                    "Run: pip install fastapi \"uvicorn[standard]\" cryptography "
                    f"({exc})"
                )
                return None
        key    = self._dashboard.new_key()
        url    = self._dashboard.get_url()
        manual = self._dashboard.get_manual_url()
        return url, key, f"{url}/auto-login?key={key}", manual

    def _try_lecture_append(self, text: str):
        try:
            import memory.productivity as _prod
            st=_prod.lecture_status()
            if st.get('active'):
                _prod.lecture_append(text)
        except Exception:
            pass

    def _answer_text_fallback(self, text: str) -> None:
        """Guaranteed reply path when Live WebSocket is still reconnecting or
        unavailable: answers via core.gemini / core.provider REST ladder so a
        typed command never hangs or goes unanswered."""
        reply = ""
        soul_ctx = _load_soul_context()
        sys_hint = (
            soul_ctx + "\n\n[CHANNEL]\nAnswer this typed desktop message directly and concisely."
            if soul_ctx else
            f"You are {self._asst_name}, a sharp, concise AI operating companion. "
            "Answer the user's message directly and helpfully."
        )
        try:
            reply = (
                _gemini.text(
                    text,
                    _gemini.FAST,
                    config={"system_instruction": sys_hint},
                    timeout_ms=20_000,
                )
                or ""
            ).strip()
        except Exception as e1:
            print(f"[TextFallback] Gemini/OpenAI REST fallback failed: {e1}")
        if not reply:
            try:
                from core.provider import text as _prov_text
                reply = (
                    _prov_text(
                        text,
                        config={"system_instruction": sys_hint},
                        timeout_ms=20_000,
                    )
                    or ""
                ).strip()
            except Exception as e2:
                print(f"[TextFallback] Provider fallback failed: {e2}")
        if reply:
            self.ui.write_log(f"{self._asst_name}: {reply}")
            self._session_log.append(f"{self._asst_name}: {reply}")
            try:
                from memory.timeline import append_turn
                append_turn("jarvis", reply, speaker=self._asst_name, channel="text")
            except Exception:
                pass
        else:
            self.ui.write_log(
                "SYS: Live connection is reconnecting — please check your network or API key in Settings."
            )
        if not self.ui.muted and not self._paused:
            self.ui.set_state("LISTENING")

    def _apply_experience_command(self, text: str) -> bool:
        """Apply explicit privacy/personality requests without sending them to a model."""
        normalized = " ".join((text or "").casefold().strip().rstrip(".!?").split())
        incognito_on = {"turn on incognito", "enable incognito", "go incognito", "private session"}
        incognito_off = {"turn off incognito", "disable incognito", "leave incognito", "end private session"}
        if normalized in incognito_on | incognito_off:
            from core.session_privacy import set_enabled
            active = normalized in incognito_on
            set_enabled(active)
            self.ui.write_log(f"SYS: Incognito {'on' if active else 'off'}.")
            self._on_incognito_change(active)
            return True

        from core.experience import load_profile, save_profile
        profile = load_profile()
        personality_aliases = {
            "switch to command": "command", "use command": "command",
            "switch to inventor": "inventor", "use inventor": "inventor",
            "switch to sentinel": "sentinel", "use sentinel": "sentinel",
            "switch to companion": "companion", "use companion": "companion",
            "be less energetic": "command",
        }
        language_aliases = {
            "keep it clean": "clean", "don't swear": "clean", "do not swear": "clean",
            "you can swear around me": "adult", "adult language on": "adult",
            "keep profanity casual": "casual", "casual language": "casual",
        }
        personality = personality_aliases.get(normalized)
        language = language_aliases.get(normalized)
        if personality or language:
            saved = save_profile(
                personality=personality or profile.personality,
                language=language or profile.language,
            )
            self.ui.write_log(
                f"SYS: Presentation set to {saved.personality.title()} · {saved.language.title()}."
            )
            self.request_reconnect(keep_context=False, reason="presentation style")
            return True
        return False

    def _on_text_command(self, text: str):
        text = (text or "").strip()
        if not text:
            return
        if self._apply_experience_command(text):
            return
        # Explicitly typing to JARVIS wakes it if wake-word sleep was active
        if self._wake_enabled and not self._awake:
            self.wake(reason="typed command")
        self._last_user_speech = time.monotonic()
        self._session_log.append(f"User: {text}")
        try:
            from memory.timeline import append_turn
            append_turn("user", text, speaker="You", channel="text")
        except Exception:
            pass
        try:
            from core.companions import detect_and_record_correction
            detect_and_record_correction(text)
        except Exception:
            pass
        self._try_lecture_append(text)

        # Offline mode: queue for local LLM
        if getattr(self, '_offline_mode', False):
            try:
                if self._loop and hasattr(self, '_offline_q') and self._offline_q is not None:
                    asyncio.run_coroutine_threadsafe(self._offline_q.put(text), self._loop)
                    return
            except Exception:
                pass

        # Wait briefly (up to 6s) if the Live WebSocket is mid-connect / recycling
        if not self._loop or not self.session:
            for _ in range(30):
                if self._loop and self.session:
                    break
                time.sleep(0.2)

        if self._loop and self.session:
            try:
                fut = asyncio.run_coroutine_threadsafe(
                    self.session.send_client_content(
                        turns={"role": "user", "parts": [{"text": text}]},
                        turn_complete=True
                    ),
                    self._loop
                )
                fut.result(timeout=8.0)
                return
            except Exception as exc:
                print(f"[JARVIS] Live text send failed ({exc}) — using direct fallback")

        # Live session unreachable: answer immediately via REST/Provider fallback
        self._answer_text_fallback(text)

    def _tail_active(self) -> bool:
        """True while the speakers may still be finishing our last sentence."""
        return time.monotonic() < self._tail_until

    def _in_grace(self) -> bool:
        """Follow-up window after Jarvis stops where wake word is not needed."""
        return self._wake_enabled and not self._awake and time.monotonic() < self._grace_until

    def set_speaking(self, value: bool):
        with self._speaking_lock:
            was_speaking = self._is_speaking
            self._is_speaking = value
        if value:
            self._tail_until = 0.0
            # IMPORTANT: _play_audio calls set_speaking(True) on every ~60 ms
            # output batch. Only reset barge-in accumulators on the rising edge
            # (False -> True), NEVER mid-sentence, or ongoing user speech gets
            # wiped every 60 ms and can never reach the barge-in threshold!
            if not was_speaking:
                self._barge_blocks = 0
                self._barge_score = 0.0
                self._barge_consonant_hold = 0
                self._barge_preroll.clear()
                self._mic_ring.clear()
        else:
            # Hold the guard open across the device's own output latency plus a
            # margin for the room. The microphone is NOT muted during it — the
            # guard still lets a genuine reply through, so answering instantly
            # still works. Only our own echo is dropped.
            self._tail_until = time.monotonic() + self._out_latency + _TAIL_MARGIN
            # Grace window: stay reachable for follow-ups without "Hey Jarvis"
            if self._wake_enabled and self._grace_period > 0:
                self._grace_until = time.monotonic() + self._grace_period
        if not value:
            # The echo history is deliberately NOT cleared here: the tail above
            # still needs it to recognise our own voice. It is dropped when the
            # tail expires. What the guard learned about the room always stays.
            self._out_level = 0.0
        if value:
            if not was_speaking:
                self.ui.set_state("SPEAKING")
        elif self._paused:
            self.ui.set_state("PAUSED")
        elif not self.ui.muted:
            self.ui.set_state("LISTENING")

    def set_push_to_talk(self, enabled: bool) -> str:
        """Turn hold-to-talk on or off. Returns the scope actually achieved."""
        from core.hotkey import PushToTalk

        self._ptt_enabled = bool(enabled)
        self._ptt_held = False
        if not enabled:
            if self._ptt is not None:
                self._ptt.stop()
                self._ptt = None
            return "off"

        if self._ptt is None:
            self._ptt = PushToTalk(self._on_ptt)
        scope = self._ptt.start()
        # A window-scoped chord is a real limitation, not a detail — say it once
        # in the log so nobody wonders why it does nothing while another app is
        # focused. Reporting it must never be able to undo the thing it reports.
        try:
            self.ui.write_log(
                f"SYS: Push-to-talk on — hold {self._ptt.label}"
                + ("." if scope == "global"
                   else " (works while this window is focused)."))
        except Exception:
            pass
        return scope

    def _on_ptt(self, held: bool) -> None:
        """Chord pressed or released — may arrive on the hotkey thread."""
        self._ptt_held = held
        if held:
            # Holding the key is also a way to wake it, so push-to-talk works
            # without having to say the wake word first.
            if self._wake_enabled and not self._awake:
                self._awake = True
                self._last_user_speech = time.monotonic()
        try:
            self.ui.set_state("LISTENING" if held else "SLEEPING")
        except Exception:
            pass

    def interrupt(self, *, cancel_provider: bool = True) -> None:
        """Stop JARVIS mid-speech: drain queued audio and open the mic immediately.

        Crucially, Gemini Live streams audio faster than real-time and often
        sends `turn_complete` seconds before local speaker playback finishes.
        If `_turn_done_event` is ALREADY set, the server has zero remaining
        chunks for the old turn — setting `_interrupted = True` in that state
        would silently discard Gemini's NEXT reply to the user's interruption!
        """
        server_already_done = bool(
            self._turn_done_event and self._turn_done_event.is_set()
        )
        now_mono = time.monotonic()
        if server_already_done:
            self._interrupted = False
            self._interrupted_at = 0.0
        else:
            self._interrupted = True
            self._interrupted_at = now_mono
            self._last_interrupted_rx = now_mono
        self._abort_playback.set()
        q = self.audio_in_queue
        if q:
            drained = 0
            while True:
                try:
                    q.get_nowait()
                    drained += 1
                except Exception:
                    break
            if drained:
                print(f"[JARVIS] ✋ Interrupted — {drained} audio chunks discarded")
        self.set_speaking(False)
        # Barge-in must be instant — kill the tail that set_speaking just armed.
        self._tail_until = 0.0
        self._barge_blocks = 0
        self._barge_score = 0.0
        self._barge_consonant_hold = 0
        self._barge_preroll.clear()
        # Keep mic hot & un-gated for the follow-up phrase after interrupt
        self._barge_open_until = max(
            getattr(self, "_barge_open_until", 0.0), now_mono + 2.5
        )
        # The words we were about to mouth are never going to be spoken now.
        self._visemes.reset()
        self._play_cursor = 0.0     # next batch starts a fresh timeline
        # Cancel active OpenAI Realtime / REST generation immediately on barge-in
        _sess_obj = getattr(self, "session", None)
        _loop_obj = getattr(self, "_loop", None)
        _cancel_fn = getattr(_sess_obj, "cancel_response", None) if _sess_obj else None
        if cancel_provider and callable(_cancel_fn) and _loop_obj:
            try:
                asyncio.run_coroutine_threadsafe(_cancel_fn(), _loop_obj)
            except Exception:
                pass
        if self._turn_done_event:
            self._turn_done_event.clear()
        self.ui.write_log("SYS: Interrupted — listening...")

    def speak(self, text: str):
        if not self._loop or not self.session:
            return
        asyncio.run_coroutine_threadsafe(
            self.session.send_client_content(
                turns={"role": "user", "parts": [{"text": text}]},
                turn_complete=True
            ),
            self._loop
        )

    def speak_error(self, tool_name: str, error: str):
        short = str(error)[:120]
        self.ui.write_log(f"ERR: {tool_name} — {short}")
        self.speak(f"Sir, {tool_name} encountered an error. {short}")
