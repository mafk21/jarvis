"""Startup briefing, memory recall, monitors and background loops: methods moved out of main.JarvisLive unchanged."""
from core.tasks import keep as _keep_task
import asyncio
import time
from datetime import datetime
from memory.memory_manager import load_memory, save_session_summary, pop_last_session
from actions.background_monitor import list_monitors, check_all as monitor_check_all
from core.heartbeat import HeartbeatLevel
from core.screen_memory import CAPTURE_INTERVAL_SEC
from core.session_recycle import CHECK_INTERVAL_SEC as RECYCLE_CHECK_SEC
from actions.web_search import _news as _fetch_news_sync
from core.loop_safety import out_put_drop_oldest
from core.live_common import *  # noqa: F401,F403


class LiveBackgroundMixin:
    async def _send_startup_briefing(self) -> None:
        """
        Two-phase briefing optimized for speed:
          Phase 1 — instant greeting (no tools) → speech starts in <1s
          Phase 2 — news pre-fetched in a background thread while Phase 1 plays,
                    delivered as ready text (no Gemini tool-call round-trip) and
                    shown on the UI content panel. Waits for turn_complete event
                    instead of a fixed sleep so there is no unnecessary gap.
        """
        memory   = load_memory()
        identity = memory.get("identity", {})

        def _val(k: str) -> str:
            e = identity.get(k, {})
            return (e.get("value", "") if isinstance(e, dict) else str(e)).strip()

        lang = _val("language")
        name = _val("name")
        time_str = datetime.now().strftime("%H:%M")

        # Start fetching news immediately — runs in parallel while phase 1 plays
        loop = asyncio.get_event_loop()
        news_future = loop.run_in_executor(None, _fetch_news_sync, "top world news today")

        await asyncio.sleep(0.3)
        if not self.session:
            return

        # ── Phase 1: instant greeting ─────────────────────────────────────────
        # The briefing fires before the user has said anything, so the
        # remembered language is the only signal there is. It is a starting
        # point, not a setting: the moment they reply, their language wins.
        lang_clause = (f" Speak this greeting in {lang}, then follow the "
                       f"user's own language from their first reply onward."
                       if lang else "")
        name_clause = f" Address the user as {name}." if name else ""

        # Inject last session context if available — pop removes it so it's never repeated
        last = await asyncio.to_thread(pop_last_session)
        session_clause = ""
        if last:
            try:
                _delta = (datetime.now() - datetime.strptime(last["date"], "%Y-%m-%d")).days
                _when  = "earlier today" if _delta == 0 else ("yesterday" if _delta == 1 else f"{_delta} days ago")
            except Exception:
                _when = "last time"
            session_clause = (
                f" Also briefly and naturally mention that {_when}: {last['summary']}"
            )

        p1 = (
            f"Greet the user warmly, mention it is {time_str}, and say you are fetching today's news now.{session_clause} "
            f"Keep it to 2 short sentences max. Do not call any tools.{lang_clause}{name_clause}"
        )

        # Clear the turn-done event so we can wait for Phase 1 to finish
        if self._turn_done_event:
            self._turn_done_event.clear()

        await self.session.send_client_content(
            turns={"role": "user", "parts": [{"text": p1}]},
            turn_complete=True,
        )
        print("[JARVIS] Briefing phase 1 (greeting) sent.")

        # ── Phase 2: fire as soon as Phase 1 audio is done ───────────────────
        async def _deliver_news():
            try:
                lang_str = (f" Speak in {lang} unless the user has since "
                            f"spoken another language, in which case use theirs."
                            if lang else "")

                # Wait for news fetch (already running) and Phase 1 turn-complete
                # in parallel — whichever takes longer determines the wait time
                news_done   = asyncio.wrap_future(news_future)
                turn_waited = False
                if self._turn_done_event:
                    try:
                        await asyncio.wait_for(self._turn_done_event.wait(), timeout=6.0)
                        turn_waited = True
                    except asyncio.TimeoutError:
                        pass

                # Extra buffer: turn_complete fires when Gemini finishes *generating*
                # Phase 1, but audio may still be playing.  Waiting a beat here
                # prevents Phase 2 audio from arriving while Phase 1 is mid-sentence
                # (which sounds like a "repeated first response" to the user).
                if turn_waited:
                    await asyncio.sleep(0.8)
                else:
                    await asyncio.sleep(1.0)

                try:
                    news_text = await asyncio.wait_for(news_done, timeout=8.0)
                except Exception as e:
                    self.ui.write_log(f"SYS: News fetch timed out/failed: {e!r}")
                    news_text = ""

                if not self.session:
                    return

                failed = (not news_text) or news_text.startswith(
                    ("No news found", "Search failed", "Please provide")
                )
                if not failed:
                    # Show on UI content panel immediately
                    self.ui.show_content("NEWS — top world news today", news_text)

                    p2 = (
                        f"[BRIEFING] Here are today's top news headlines:\n{news_text}\n\n"
                        "Pick ONE headline, summarise it in one sentence, then say the full list "
                        f"is displayed on screen. Do not call any tools.{lang_str}"
                    )
                else:
                    self.ui.write_log(
                        f"SYS: News unavailable — backend returned: {news_text[:120]!r}"
                    )
                    p2 = (
                        "News headlines could not be fetched right now. "
                        f"Let the user know briefly.{lang_str}"
                    )

                await self.session.send_client_content(
                    turns={"role": "user", "parts": [{"text": p2}]},
                    turn_complete=True,
                )
                print("[JARVIS] Briefing phase 2 (news) sent.")
            except Exception as e:
                print(f"[Briefing] Phase 2 error: {e}")
                print(f"[JARVIS] Briefing phase 2 failed: {e}")
                self.ui.write_log("SYS: Could not fetch the news for the briefing.")

        _keep_task(asyncio.create_task(_deliver_news()))

    # ── Session memory ──────────────────────────────────────────────────────────

    def _recall_fresh(self, text: str) -> str:
        """Relevant long-term notes for this turn that were not shown yet; "" if none."""
        try:
            from core.session_privacy import enabled as _inc
            if _inc():
                return ""
            from memory.config_manager import get_adaptive_learning_enabled
            if not get_adaptive_learning_enabled():
                return ""
            from core.recall import fresh_context
            if not hasattr(self, "_recall_shown"):
                self._recall_shown = set()
            return fresh_context(text, self._recall_shown)
        except Exception as e:
            print(f"[Recall] per-turn lookup failed: {e}")
            return ""

    async def _recall_inject(self, note: str) -> None:
        """Add the note to the live session as context only; it does not trigger a reply."""
        try:
            if self.session is not None:
                await self.session.send_client_content(
                    turns={"role": "user", "parts": [{"text": note}]},
                    turn_complete=False,
                )
        except Exception as e:
            print(f"[Recall] per-turn injection failed: {e}")

    def _recall_observe(self, role: str, text: str) -> None:
        """Feed the layered recall store; skipped in incognito or when learning is off."""
        try:
            from core.session_privacy import enabled as _inc
            if _inc():
                return
            from memory.config_manager import get_adaptive_learning_enabled
            if not get_adaptive_learning_enabled():
                return
            from core.recall import observe_turn
            observe_turn(role, text)
        except Exception:
            pass

    async def _save_session_summary(self) -> None:
        """Summarise the current session in 1-2 sentences and save to long_term.json."""
        try:
            from core.session_privacy import enabled as incognito_enabled
            if incognito_enabled():
                self._session_log = []
                return
        except Exception:
            pass
        log = self._session_log
        if len(log) < 3:          # need at least one exchange to be worth saving
            return
        self._session_log = []    # reset immediately so the next session starts clean
        try:
            from memory.config_manager import get_adaptive_learning_enabled
            if not get_adaptive_learning_enabled():
                return
        except Exception:
            pass

        memory = load_memory()
        lang_entry = memory.get("identity", {}).get("language", {})
        lang = (lang_entry.get("value", "") if isinstance(lang_entry, dict) else str(lang_entry)).strip()
        lang = lang or "English"

        convo = "\n".join(log[-40:])   # cap at last 40 turns to stay within token budget
        prompt = (
            f"Summarize this conversation in 1-2 sentences in {lang}. "
            "Focus on what the user accomplished or discussed. "
            "Output ONLY the summary text, nothing else:\n\n" + convo
        )
        try:
            from core import gemini
            summary = await asyncio.to_thread(
                gemini.text, prompt, gemini.SMART, None, 30_000,
            )
            if summary:
                save_session_summary(summary, lang)
        except Exception as e:
            print(f"[Memory] ⚠️ Session summary failed: {e}")

    # ── System monitor ──────────────────────────────────────────────────────────

    async def _run_system_monitor(self) -> None:
        """Background task: voice alerts when metrics exceed thresholds."""
        while True:
            await asyncio.sleep(10)
            alert = await asyncio.to_thread(self._sys_monitor.check)
            if not alert or not self.session or not self._awake:
                continue
            # Don't interrupt an active conversation
            with self._speaking_lock:
                speaking = self._is_speaking
            if speaking or (time.monotonic() - self._last_user_speech) < 10:
                continue
            try:
                await self.session.send_client_content(
                    turns={"role": "user", "parts": [{"text": alert}]},
                    turn_complete=True,
                )
            except Exception as e:
                print(f"[Monitor] ⚠️ Could not send alert: {e}")

    # ── Background monitor ──────────────────────────────────────────────────────

    async def _run_background_monitor(self) -> None:
        """Check user-configured topics once per day; speak alerts when new headlines appear."""
        await asyncio.sleep(300)          # wait 5 min after startup before first check
        while True:
            if self.session and self._awake:
                # Don't interrupt if user spoke recently or JARVIS is mid-sentence
                with self._speaking_lock:
                    speaking = self._is_speaking
                recent_speech = (time.monotonic() - self._last_user_speech) < 30
                if not speaking and not recent_speech:
                    try:
                        alerts = await asyncio.to_thread(monitor_check_all)
                        memory = load_memory()
                        lang_e = memory.get("identity", {}).get("language", {})
                        lang   = (lang_e.get("value", "") if isinstance(lang_e, dict) else str(lang_e)).strip() or "English"
                        for alert in alerts:
                            msg = (
                                f"{alert}\n\n"
                                f"Inform the user about this development naturally in {lang}. "
                                "One brief sentence only."
                            )
                            await self.session.send_client_content(
                                turns={"role": "user", "parts": [{"text": msg}]},
                                turn_complete=True,
                            )
                            print("[JARVIS] Monitor alert sent.")
                            await asyncio.sleep(6)   # gap between consecutive alerts
                    except Exception as e:
                        print(f"[Monitor] ⚠️ Background check error: {e}")
            await asyncio.sleep(1800)     # check every 30 minutes

    # ── Proactive mode ──────────────────────────────────────────────────────────

    async def _run_proactive_mode(self) -> None:
        """
        Background task: periodically checks if the user has been silent long enough,
        then hands time + memory context to Gemini so it can decide what (if anything)
        to say proactively. No hardcoded rules — Gemini makes the call.
        """
        while True:
            await asyncio.sleep(60)   # evaluate once per minute

            if not self.session or not self._awake:
                continue

            with self._speaking_lock:
                speaking = self._is_speaking
            if speaking:
                continue

            if not self._proactive.should_trigger(self._last_user_speech):
                continue
            from core import proactive_permissions
            proactive_policy = proactive_permissions.load()
            if not proactive_permissions.allowed(proactive_policy):
                continue

            self._proactive.mark_triggered()

            try:
                memory       = await asyncio.to_thread(load_memory)
                monitors     = await asyncio.to_thread(list_monitors)
                recent_turns = self._session_log[-8:] if self._session_log else []
                memory, monitors, recent_turns = proactive_permissions.filter_context(
                    memory, monitors or None, recent_turns or None, proactive_policy,
                )
                prompt = self._proactive.build_prompt(
                    memory       = memory,
                    monitors     = monitors,
                    recent_turns = recent_turns,
                )
                await self.session.send_client_content(
                    turns={"role": "user", "parts": [{"text": prompt}]},
                    turn_complete=True,
                )
                proactive_permissions.record()
                print("[JARVIS] Proactive check-in.")
            except Exception as e:
                print(f"[Proactive] ⚠️ {e}")

    # ── Heartbeat ────────────────────────────────────────────────────────────────
    #
    # Phase 4 — heartbeat autonomy. Runs once a minute; decides at the
    # observe/suggest/act level whether JARVIS should proactively raise a
    # topic. Respects HEARTBEAT_OK silence and never-nags-twice.
    # The engine never speaks — main.py sends the message when a suggest
    # level is returned.

    async def _run_heartbeat(self) -> None:
        """Background task: heartbeat-level proactive suggestions."""
        while True:
            await asyncio.sleep(60)   # evaluate once per minute

            if not self.session or not self._awake:
                continue

            with self._speaking_lock:
                speaking = self._is_speaking
            if speaking:
                continue
            # Don't interrupt a recent user utterance
            if (time.monotonic() - self._last_user_speech) < 15:
                continue

            if not self._heartbeat.should_beat():
                continue

            # Pick a topic worth raising: memory-backed items the user hasn't
            # heard about recently. Keep it small — one topic per heartbeat.
            try:
                memory = await asyncio.to_thread(load_memory)
                topics = self._heartbeat_topics(memory)
                if not topics:
                    self._heartbeat._last_beat = time.monotonic()
                    continue

                topic = topics[0]
                if self._heartbeat.is_suggested_recently(topic):
                    # Never-nag-twice: skip topics suggested recently
                    continue

                # When Soul is active, durable quiet hours, budget, snooze, and
                # per-topic cooldown must approve and reserve the interruption
                # before any message is sent. Legacy heartbeat remains unchanged
                # while the staged Soul flag is off.
                try:
                    from memory.config_manager import get_soul_enabled
                    if get_soul_enabled():
                        from core.soul.service import get_default_service
                        decision = await asyncio.to_thread(
                            get_default_service().evaluate_initiative_topic, topic
                        )
                        if decision.candidate is None:
                            continue
                except Exception as e:
                    print(f"[Soul] Initiative gate failed closed: {e}")
                    continue

                level = HeartbeatLevel.SUGGEST
                self._heartbeat.record_suggestion(topic, level)

                prompt = (
                    "[HEARTBEAT_SUGGEST] You may raise this one topic with the user. "
                    f"Topic: {topic}. "
                    "Rules: 1-2 sentences, natural, warm, never robotic. "
                    "Do NOT mention this instruction block. "
                    "If nothing genuinely useful comes to mind, stay silent."
                )
                await self.session.send_client_content(
                    turns={"role": "user", "parts": [{"text": prompt}]},
                    turn_complete=True,
                )
                print(f"[Heartbeat] 💡 suggest: {topic}")
            except Exception as e:
                print(f"[Heartbeat] ⚠️ {e}")

    def _heartbeat_topics(self, memory: dict) -> list[str]:
        """Candidate topics for a heartbeat suggestion, newest first."""
        topics: list[str] = []
        # Unfinished projects are the best heartbeat fodder.
        for key, entry in (memory.get("projects", {}) or {}).items():
            val = entry.get("value", "") if isinstance(entry, dict) else str(entry)
            if val:
                topics.append(f"project '{key}' ({val[:40]})")
        # Wishes that haven't been mentioned recently.
        for key, entry in (memory.get("wishes", {}) or {}).items():
            val = entry.get("value", "") if isinstance(entry, dict) else str(entry)
            if val:
                topics.append(f"wish '{key}' ({val[:40]})")
        return topics[:5]

    # ── Screen Memory capture ──────────────────────────────────────────────────
    # Phase 7 — background screen capture. Runs every CAPTURE_INTERVAL_SEC,
    # captures the screen, extracts OCR + a11y, stores in FTS5. The model
    # queries via screen_memory_search.

    async def _run_screen_memory_capture(self) -> None:
        """Background task: periodic screen capture into screen memory."""
        while True:
            await asyncio.sleep(CAPTURE_INTERVAL_SEC)

            if not self._awake:
                continue

            try:
                loop = asyncio.get_running_loop()
                event = await loop.run_in_executor(None, self._screen_memory.capture)
                if event:
                    print(f"[ScreenMemory] 📸 captured ({event['duration_ms']}ms, "
                          f"{len(event.get('ocr_text', ''))} OCR chars)")
            except Exception as e:
                print(f"[ScreenMemory] ⚠️ {e}")

    # ── Proactive 15-min Session Recycle ───────────────────────────────────────
    # Phase 13 — Gemini Live WebSocket sessions hit a hard ~15-minute ceiling.
    # Starting at 13m (or upon a server GoAway frame), wait for an idle speech
    # gap with no active audio/tools/vision and trigger a silent resumed rebuild.

    async def _run_session_recycle(self) -> None:
        """Background task: proactively recycle the Live WebSocket before 15m."""
        while True:
            await asyncio.sleep(RECYCLE_CHECK_SEC)

            if not self.session:
                continue

            with self._speaking_lock:
                speaking = self._is_speaking

            audio_queued = bool(
                self.audio_in_queue is not None and not self.audio_in_queue.empty()
            )
            speech_age = max(0.0, time.monotonic() - self._last_user_speech)

            should, reason = self._session_recycler.should_recycle(
                is_speaking=speaking,
                audio_queued=audio_queued,
                last_user_speech_age=speech_age,
                vision_busy=bool(self._vision_busy),
                has_resume_handle=bool(self._resume_handle),
            )
            if should:
                self._session_recycler.mark_recycled(reason)
                age_min = self._session_recycler.session_age() / 60.0
                print(
                    f"[SessionRecycle] ♻️ Recycling Live session at {age_min:.1f}m "
                    f"({reason}; resume={'yes' if self._resume_handle else 'no'})"
                )
                self._proactive_recycle_pending = True
                self.request_reconnect(
                    keep_context=True,
                    reason=reason,
                    silent=True,
                )
                return

    # ── Phone audio relay ────────────────────────────────────────────────────────

    async def _relay_phone_audio(self) -> None:
        """Forward phone mic PCM chunks from dashboard queue into the Gemini Live session."""
        q = self._dashboard._phone_audio_queue
        while True:
            try:
                chunk = await asyncio.wait_for(q.get(), timeout=1.0)
            except asyncio.TimeoutError:
                # No audio for 1 s → phone mic inactive, give PC mic back
                self._phone_active = False
                continue
            self._phone_active = True   # phone is streaming — silence PC mic
            with self._speaking_lock:
                speaking = self._is_speaking
            if not speaking and not self.ui.muted:
                out_put_drop_oldest(self.out_queue, chunk)

    def _on_phone_connected(self) -> None:
        self.ui.write_log("SYS: Phone connected via Remote Dashboard.")
        self.ui.notify_phone_connected()

    # ── dashboard command relay ─────────────────────────────────────────────

    async def _process_dashboard_commands(self) -> None:
        while True:
            try:
                text = await asyncio.wait_for(
                    self._dashboard._command_queue.get(), timeout=0.5
                )
                if not text:
                    continue
                # Wait up to 8s for session to become ready after a wake
                for _ in range(80):
                    if self.session:
                        break
                    await asyncio.sleep(0.1)
                if self.session:
                    # A remote command is deliberate control and the phone user
                    # has no desktop WAKE button — so it wakes JARVIS if asleep.
                    if self._wake_enabled and not self._awake:
                        self.wake(reason="remote command")
                    await self.session.send_client_content(
                        turns={"role": "user", "parts": [{"text": text}]},
                        turn_complete=True,
                    )
                    self.ui.write_log(f"[Web]: {text}")
                else:
                    print(f"[Dashboard] Dropped command (no session): {text}")
            except asyncio.TimeoutError:
                pass
            except Exception as e:
                print(f"[Dashboard] Command error: {e}")
                await asyncio.sleep(0.5)

    # ── main loop ───────────────────────────────────────────────────────────
