"""Realtime send, microphone listening and audio playback: methods moved out of main.JarvisLive unchanged."""
from core.tasks import keep as _keep_task
import asyncio
import time
import traceback
from datetime import datetime
import sounddevice as sd
import numpy as np
from google.genai import types
from core.session_recycle import parse_go_away_seconds
from memory.config_manager import get_input_device, get_output_device
from core import audio_devices
from core.echo import is_voiced_speech, speech_band_level
from core.loop_safety import out_put_drop_oldest
from core.live_common import *  # noqa: F401,F403


class LiveAudioMixin:
    async def _send_realtime(self):
        while True:
            msg = await self.out_queue.get()
            # Drop stale pre-speech ambient/breath packets that were queued just
            # before JARVIS began speaking so they cannot trigger server-side
            # interruption mid-sentence. Confirmed barge-in packets carry
            # "barge": True (and _barge_open_until covers the follow-up phrase).
            with self._speaking_lock:
                _spk = self._is_speaking
            if (
                (_spk or (self.audio_in_queue is not None and not self.audio_in_queue.empty()))
                and not msg.get("barge")
                and not self._phone_active
                and time.monotonic() >= getattr(self, "_barge_open_until", 0.0)
            ):
                continue
            # Gemini 3.x Live rejects the old realtime_input.media_chunks field
            # (what `media=...` maps to) and closes the socket with a 1007. Send
            # mic / phone PCM through the new `audio` field instead. Queue items
            # are {"data": <bytes>, "mime_type": <str>} from _listen_audio and
            # the phone relay.
            #
            # Hard 10 s ceiling per send: a stalled write used to hang here
            # silently while the mic kept filling the queue behind it
            # (QueueFull flood, then a 1006 ping-timeout close). Convert the
            # stall into a normal reconnect instead — the session teardown path
            # is the proven recovery.
            try:
                await asyncio.wait_for(
                    self.session.send_realtime_input(
                        audio=types.Blob(
                            data=msg["data"],
                            mime_type=msg.get("mime_type", "audio/pcm"),
                        )
                    ),
                    timeout=10.0,
                )
                self._realtime_send_stalls = 0
            except asyncio.TimeoutError:
                self._realtime_send_stalls += 1
                raise ConnectionError(
                    "timed out: send_realtime_input stalled >10s — forcing reconnect"
                ) from None

    async def _listen_audio(self):
        print("[JARVIS] 🎤 Mic started")
        loop = asyncio.get_event_loop()

        def callback(indata, frames, time_info, status):
            # ── Wake-word gate + Grace window ───────────────────────────────
            if self._wake_enabled and not self._awake:
                # Grace period: follow-ups within N seconds don't need wake word
                if time.monotonic() < self._grace_until:
                    # treat as awake for this utterance
                    pass
                else:
                    det = self._wake_detector
                    if det is not None:
                        det.feed(indata)
                    return
            with self._speaking_lock:
                jarvis_speaking = self._is_speaking
            if not jarvis_speaking and self.audio_in_queue is not None and not self.audio_in_queue.empty():
                jarvis_speaking = True

            # ── Pause gate ───────────────────────────────────────────────────
            if self._paused:
                return

            # ── Barge-in (two-stage AEC + voiced speech interrupt, ~128 ms) ──
            # While JARVIS speaks:
            #  1) Rolling 256 ms mic ring (`_mic_ring`) retains leading consonants
            #     (/st/ in "Stop", /w/ in "Wait") before the vowel arrives.
            #  2) Low speech-band pre-gate (0.024..0.055) admits quiet desk speech
            #     down to ~115 int16 RMS while rejecting sub-190 Hz wind puffs.
            #  3) `EchoGuard.speech_score` runs linear waveform FDAF + residual
            #     spectral echo suppression + pre-emphasized vocal-fold pitch check
            #     (rejecting breathing, sighs, clicks, hum, and speaker echo).
            #  4) Leaky syllable-bridging `_barge_score` triggers at >= 2.0 (~128 ms
            #     = 2 voiced blocks) and tolerates intra-word consonants (/s/, /t/).
            if jarvis_speaking:
                if not self._barge_enabled:
                    self._barge_blocks = 0
                    self._barge_score = 0.0
                    self._barge_consonant_hold = 0
                    self._barge_preroll.clear()
                    self._mic_ring.clear()
                    return
                try:
                    raw_bytes = indata.tobytes()
                    self._mic_ring.append(raw_bytes)
                    sb_lvl = speech_band_level(indata, SEND_SAMPLE_RATE)
                    min_gate = max(0.024, min(0.055, self._ambient_floor + 0.015))

                    # Always feed EchoGuard so FDAF sample lock & headphone
                    # zero-coupling calibration track every 64 ms mic block.
                    raw_score = self._echo.speech_score(
                        indata, SEND_SAMPLE_RATE, sb_lvl
                    )
                    score_delta = raw_score if sb_lvl >= min_gate else 0.0

                    if score_delta >= 1.0:
                        need = max(2, int(getattr(self._echo, "required_blocks", 2)))
                        self._barge_score += score_delta
                        self._barge_blocks += 1
                        self._barge_consonant_hold = 1
                        self._barge_preroll = list(self._mic_ring)

                        if self._barge_score < float(need):
                            return

                        preroll_frames = list(self._mic_ring)
                        self._mic_ring.clear()
                        self._barge_preroll.clear()
                        self._barge_blocks = 0
                        self._barge_score = 0.0
                        self._barge_consonant_hold = 0
                        # Stop speaker thread immediately on the audio callback thread
                        # without waiting for the asyncio event loop tick.
                        with self._speaking_lock:
                            self._is_speaking = False
                        self._abort_playback.set()
                        self._barge_open_until = time.monotonic() + 2.5
                        print(
                            f"[Barge] ✋ voiced interrupt! sb_lvl={sb_lvl:.2f} "
                            f"amb={self._ambient_floor:.2f} "
                            f"exp={self._echo.gain * self._out_level:.2f} "
                            f"thr={self._echo.threshold:.2f} need={need} "
                            f"sim={self._echo.last_similarity:.2f}"
                        )
                        try:
                            loop.call_soon_threadsafe(self.interrupt)
                        except Exception:
                            pass
                        # Flush rolling 256 ms onset pre-roll unmodified so
                        # Gemini's server-side VAD hears natural audio levels.
                        try:
                            for chunk_bytes in preroll_frames:
                                loop.call_soon_threadsafe(
                                    out_put_drop_oldest,
                                    self.out_queue,
                                    {
                                        "data": chunk_bytes,
                                        "mime_type": "audio/pcm",
                                        "barge": True,
                                    },
                                )
                        except Exception:
                            pass
                        return
                    else:
                        if (
                            self._barge_score > 0.0
                            and self._barge_consonant_hold > 0
                            and sb_lvl >= min_gate * 0.8
                        ):
                            # Intra-word consonant (/s/, /t/, /k/) between syllables
                            self._barge_consonant_hold -= 1
                            self._barge_score = max(0.0, self._barge_score - 0.12)
                        elif self._barge_score > 0.0:
                            self._barge_score = max(0.0, self._barge_score - 0.75)
                            if self._barge_score == 0.0:
                                self._barge_blocks = 0
                                self._barge_consonant_hold = 0
                                self._barge_preroll.clear()
                        return
                except Exception as e:
                    print(f"[Barge] err {e}")
                    return

            # ── Echo tail ────────────────────────────────────────────────────
            # The speaking flag has dropped but the speakers have not finished.
            # Sending this to the model is how an assistant hears itself, decides
            # it was addressed, and answers its own last sentence. The microphone
            # stays OPEN — the guard only drops blocks that are our own voice, so
            # replying the instant it stops still works.
            if self._tail_active():
                try:
                    if not self._echo.is_user_speech(
                            indata, SEND_SAMPLE_RATE, speech_band_level(indata, SEND_SAMPLE_RATE)):
                        return
                    self._tail_until = 0.0      # a real voice ends the tail early
                except Exception:
                    return
            elif self._echo._hist or getattr(self._echo, "_spk_samples_pushed", 0):
                self._echo.reset()

            # Asymmetric true-floor room tracker: follows quiet moments downward
            # quickly (0.20) and creeps upward slowly (0.01) capped at 0.040 so
            # breathing or typing while idle never inflates the barge-in gate.
            try:
                _sb = speech_band_level(indata, SEND_SAMPLE_RATE)
                if _sb < self._ambient_floor:
                    self._ambient_floor = self._ambient_floor * 0.80 + _sb * 0.20
                elif _sb < 0.045 and not is_voiced_speech(indata, SEND_SAMPLE_RATE):
                    self._ambient_floor = min(
                        0.040, self._ambient_floor * 0.99 + _sb * 0.01
                    )
            except Exception:
                pass

            # ── Push-to-talk ─────────────────────────────────────────────────
            # When it is on the microphone is closed by default and the chord
            # opens it, which is the whole point: nothing leaves the machine
            # unless you are holding the key.
            # BUT a barge-in just happened — keep mic hot for 1.5s even if PTT
            # not held, otherwise 'stop' is heard but the follow-up is swallowed.
            if self._ptt_enabled and not self._ptt_held:
                if time.monotonic() >= getattr(self, "_barge_open_until", 0.0):
                    return
            
            if not self.ui.muted and not self._phone_active:
                data = indata.tobytes()
                in_barge_followup = time.monotonic() < getattr(self, "_barge_open_until", 0.0)
                loop.call_soon_threadsafe(
                    out_put_drop_oldest,
                    self.out_queue,
                    {
                        "data": data,
                        "mime_type": "audio/pcm",
                        **({"barge": True} if in_barge_followup else {}),
                    },
                )
                # Feed the live mic level to the HUD so the waveform reacts to
                # the user's actual voice while listening. Purely cosmetic — any
                # failure here must never disturb the mic.
                try:
                    self.ui.set_audio_level(_pcm_level(indata))
                except Exception:
                    pass

        try:
            def _open_mic(dev):
                return sd.InputStream(
                    samplerate=SEND_SAMPLE_RATE,
                    channels=CHANNELS,
                    dtype="int16",
                    blocksize=CHUNK_SIZE,
                    device=dev,
                    callback=callback,
                )

            # Which microphone. resolve() returns None for "system default" and
            # for a saved device that is no longer present — so a headset
            # unplugged since the last run falls back to the built-in mic
            # instead of raising on startup and taking the session with it.
            _mic_name = get_input_device()
            _mic_dev  = audio_devices.resolve(_mic_name, "input")
            if _mic_dev is not None:
                print("[JARVIS] 🎤 Configured input device selected")
            try:
                _mic_stream = _open_mic(_mic_dev)
            except Exception as _e:
                # A device the picker listed but the driver will not open right
                # now — exclusive mode, a webcam already in use, a virtual mic
                # whose source went away. Chosen hardware failing must never
                # mean the assistant cannot hear at all.
                if _mic_dev is None:
                    raise
                print(f"[JARVIS] ⚠️  Selected mic failed ({type(_e).__name__}) — using default")
                self.ui.write_log(
                    f"SYS: Microphone '{_mic_name}' unavailable — using system default."
                )
                _mic_stream = _open_mic(None)

            with _mic_stream:
                print("[JARVIS] 🎤 Mic stream open")
                while True:
                    await asyncio.sleep(0.1)
        except Exception as e:
            print(f"[JARVIS] ❌ Mic: {e}")
            raise

    async def _flush_pending_vision(self) -> bool:
        """Send a captured frame immediately after its tool response.

        The frame is already in hand by the time `screen_process` returns — the
        capture happened inside the tool call. The old flow still made the model
        speak a turn first and only injected the image on that turn's
        turn_complete, which cost a whole extra round trip AND produced two
        spoken answers: one improvised without the picture, then the real one.
        Sending it here means the model has the tool result and the image before
        it generates anything, so the user gets one answer, sooner.
        """
        if not (self._pending_vision and self.session):
            return False

        import base64 as _b64
        img_b, mime_t, question, angle = self._pending_vision
        self._pending_vision = None
        b64 = _b64.b64encode(img_b).decode("ascii")
        print(f"[Vision] 📤 {len(img_b):,} bytes (angle={angle}) → main session")

        # Label the source. Without it the image arrives carrying nothing but
        # the user's own sentence, and a screenshot of this app — which has a
        # face in the middle of it — got read as a photo of the user. What the
        # label *means* is explained once, in the generated [SELF] block.
        src = ("[IMAGE SOURCE: WEBCAM]" if angle == "camera"
               else "[IMAGE SOURCE: SCREEN CAPTURE]")
        await self.session.send_client_content(
            turns={"role": "user", "parts": [
                {"inline_data": {"mime_type": mime_t, "data": b64}},
                {"text": f"{src}\n\n{question}"},
            ]},
            turn_complete=True,
        )

        if self._vision_cam_active:
            # Camera: stay busy until JARVIS has finished speaking the answer,
            # then close the preview.
            self._vision_cam_active    = False
            self._vision_close_pending = True
        else:
            self._vision_busy = False
        return True

    async def _receive_audio(self):
        print("[JARVIS] 👂 Recv started")
        out_buf, in_buf, model_txt_buf = [], [], []

        try:
            while True:
                async for response in self.session.receive():
                    notice = getattr(response, "notice", "")
                    if notice:
                        self.ui.write_log(f"SYS: {notice}")

                    # ── Session resumption ───────────────────────────────────
                    # The server sends this periodically. `resumable` goes false
                    # while a turn is mid-flight — replaying a handle from that
                    # moment is what the flag exists to prevent — so only
                    # resumable handles are kept. This is three lines and it is
                    # the entire fix for "every reconnect forgets everything".
                    _sru = getattr(response, "session_resumption_update", None)
                    if _sru is not None:
                        if getattr(_sru, "resumable", False) and getattr(_sru, "new_handle", None):
                            if self._resume_handle is None:
                                print("[JARVIS] 🔗 Session resumption armed")
                            self._resume_handle = _sru.new_handle

                    # ── Server GoAway notice (Phase 13) ──────────────────────
                    # Google sends GoAway before terminating a long-lived
                    # WebSocket (~15 min ceiling or maintenance roll). Arm the
                    # recycler so we rebuild on the very next speech gap
                    # instead of being cut off mid-sentence.
                    _ga = getattr(response, "go_away", None)
                    if _ga is not None:
                        _left = parse_go_away_seconds(_ga)
                        self._session_recycler.on_go_away(_left)
                        print(f"[SessionRecycle] ⚠️ Server GoAway (time_left={_left}s) — scheduling seamless recycle")

                    if response.data:
                        if self._interrupted:
                            _now_rx = time.monotonic()
                            # Safety release: if >0.65s elapsed since the last
                            # discarded chunk (and >1.0s since interrupt()), the
                            # old cancelled stream already ended without sending
                            # turn_complete — this packet is a brand-new reply!
                            if (
                                _now_rx - getattr(self, "_interrupted_at", 0.0) > 1.0
                                and _now_rx - getattr(self, "_last_interrupted_rx", 0.0) > 0.65
                            ):
                                self._interrupted = False
                            else:
                                self._last_interrupted_rx = _now_rx
                        if not self._interrupted:
                            self._abort_playback.clear()
                            if self._turn_done_event and self._turn_done_event.is_set():
                                self._turn_done_event.clear()
                            # Split into ~40 ms chunks so interrupt() stops audio within ~50 ms
                            # (24000 Hz × 2 bytes/sample × 0.04 s = 1920 bytes per slice)
                            _audio_data = response.data
                            _SLICE = 1920
                            for _i in range(0, len(_audio_data), _SLICE):
                                self.audio_in_queue.put_nowait(_audio_data[_i : _i + _SLICE])

                    if response.server_content:
                        sc = response.server_content

                        # Server-side barge-in: Gemini explicitly confirmed the
                        # old generation is cancelled. Drain local playback AND
                        # clear `_interrupted` immediately — Gemini often streams
                        # the reply to the user's new utterance without sending a
                        # separate turn_complete for the cancelled turn!
                        if getattr(sc, "interrupted", False):
                            if not self._interrupted:
                                self.interrupt(cancel_provider=False)
                            self._interrupted = False
                            in_buf = []
                            out_buf = []
                            model_txt_buf = []
                            self._visemes.reset()

                        _mt = getattr(sc, "model_turn", None)
                        if _mt and getattr(_mt, "parts", None) and not self._interrupted:
                            for _part in _mt.parts:
                                if getattr(_part, "thought", False):
                                    continue
                                _ptxt = getattr(_part, "text", None)
                                if _ptxt:
                                    _cleaned_ptxt = _clean_transcript(_ptxt)
                                    if _cleaned_ptxt and not _is_repeat_chunk(_cleaned_ptxt, model_txt_buf):
                                        model_txt_buf.append(_cleaned_ptxt)

                        if sc.output_transcription and sc.output_transcription.text:
                            if not self._interrupted:
                                txt = _clean_transcript(sc.output_transcription.text)
                                # A turn that involves a tool call passes through
                                # several turn_completes, and the API re-sends the
                                # tail of the transcript across them. Comparing only
                                # against the previous chunk missed that — once
                                # out_buf had been flushed and emptied, the repeat
                                # sailed straight back in, which logged the answer
                                # twice AND made the avatar mouth it twice.
                                if txt and not _is_repeat_chunk(txt, out_buf):
                                    out_buf.append(txt)
                                    # Hand the words to the mouth as they arrive, so
                                    # the avatar can form the consonants the audio
                                    # alone cannot show. Pure string work — it adds
                                    # nothing measurable to the response path.
                                    self._visemes.feed_text(txt)

                        if sc.input_transcription and sc.input_transcription.text:
                            txt = _clean_transcript(sc.input_transcription.text)
                            if txt:
                                # Server is transcribing the user's new utterance —
                                # any subsequent response.data belongs to the new reply!
                                if self._interrupted:
                                    self._interrupted = False
                                    out_buf = []
                                    self._visemes.reset()
                                in_buf.append(txt)
                                self._last_user_speech = time.monotonic()

                        if sc.turn_complete:
                            if self._turn_done_event:
                                self._turn_done_event.set()

                            # If this turn_complete ends an interrupted response, clear the
                            # flag and skip all further processing for that turn.
                            if self._interrupted:
                                self._interrupted = False
                                in_buf  = []
                                out_buf = []
                                model_txt_buf = []
                                self._visemes.reset()
                                continue

                            full_in = " ".join(in_buf).strip()
                            if full_in:
                                self._last_out_logged = ""   # new exchange
                                self.ui.write_log(f"You: {full_in}")
                                self._session_log.append(f"User: {full_in}")
                                _recall_note = self._recall_fresh(full_in)
                                self._recall_observe("user", full_in)
                                if _recall_note:
                                    _keep_task(asyncio.create_task(self._recall_inject(_recall_note)))
                                try:
                                    from memory.timeline import append_turn
                                    append_turn("user", full_in, speaker="You", channel="voice")
                                except Exception:
                                    pass
                                try:
                                    from core.companions import detect_and_record_correction
                                    detect_and_record_correction(full_in)
                                except Exception:
                                    pass
                                if self._dashboard:
                                    _keep_task(asyncio.create_task(self._dashboard.broadcast({
                                        "type": "log", "speaker": "user",
                                        "text": full_in,
                                        "ts": datetime.now().isoformat(),
                                    })))
                            in_buf = []

                            full_out = " ".join(out_buf).strip() or " ".join(model_txt_buf).strip()
                            # Second line of defence: even if a repeat slips
                            # into a *fresh* buffer after a flush, never log the
                            # same answer (or a tail of it) twice in a row.
                            if full_out and len(full_out) >= _REPEAT_MIN and self._last_out_logged:
                                if full_out in self._last_out_logged:
                                    full_out = ""
                            if full_out:
                                self._last_out_logged = full_out
                                self.ui.write_log(f"{self._asst_name}: {full_out}")
                                self._session_log.append(f"{self._asst_name}: {full_out}")
                                self._recall_observe("assistant", full_out)
                                try:
                                    from memory.timeline import append_turn
                                    append_turn("jarvis", full_out, speaker=self._asst_name, channel="voice")
                                except Exception:
                                    pass
                                if self._dashboard:
                                    _keep_task(asyncio.create_task(self._dashboard.broadcast({
                                        "type": "log", "speaker": "jarvis",
                                        "text": full_out,
                                        "ts": datetime.now().isoformat(),
                                    })))
                            out_buf = []
                            model_txt_buf = []
                            if (
                                not self._is_speaking
                                and (self.audio_in_queue is None or self.audio_in_queue.empty())
                                and not self.ui.muted
                                and not self._paused
                            ):
                                self.ui.set_state("LISTENING")

                            if self._vision_close_pending:
                                # This turn_complete IS the vision answer — close camera + release busy flag
                                self._vision_close_pending = False
                                self._vision_busy = False
                                async def _cam_close():
                                    await asyncio.sleep(2.0)
                                    self.ui.stop_camera_stream()
                                _keep_task(asyncio.create_task(_cam_close()))

                    if response.tool_call:
                        self._interrupted = False
                        _keep_task(asyncio.create_task(self._dispatch_tool_call(response.tool_call, session=self.session)))
        except Exception as e:
            print(f"[JARVIS] ❌ Recv: {e}")
            traceback.print_exc()
            raise

    async def _play_audio(self):
        print("[JARVIS] 🔊 Play started")

        _spk_name = get_output_device()
        _spk_dev  = audio_devices.resolve(_spk_name, "output")
        if _spk_dev is not None:
            print("[JARVIS] 🔊 Configured output device selected")

        def _open_spk(dev):
            st = sd.RawOutputStream(
                samplerate=RECEIVE_SAMPLE_RATE,
                channels=CHANNELS,
                dtype="int16",
                blocksize=CHUNK_SIZE,
                device=dev,
            )
            st.start()
            return st

        try:
            stream = _open_spk(_spk_dev)
        except Exception as _e:
            # A chosen output that the host API accepts by name but refuses to
            # open (exclusive mode, wrong sample rate, device asleep) must not
            # cost the user their voice. Fall back to the default and say so.
            if _spk_dev is None:
                raise
            print(f"[JARVIS] ⚠️  Selected output failed ({type(_e).__name__}) — using default")
            self.ui.write_log(f"SYS: Speaker '{_spk_name}' unavailable — using system default.")
            stream = _open_spk(None)

        # Ask the device how far behind the speakers actually are, rather than
        # assuming. This is what the echo tail is sized from, so a machine with a
        # large audio buffer gets a correspondingly longer guard — and one with a
        # tiny buffer is not penalised with a delay it does not need.
        try:
            lat = float(getattr(stream, "latency", 0.0) or 0.0)
            if 0.0 < lat < 1.0:
                self._out_latency = lat
            print(f"[JARVIS] 🔊 Output latency {self._out_latency*1000:.0f} ms "
                  f"→ echo tail {(self._out_latency + _TAIL_MARGIN)*1000:.0f} ms")
        except Exception:
            pass

        def _drain_playback_queue() -> None:
            """Discard queued slices cleanly — never abort a blocking PortAudio
            RawOutputStream on Windows WASAPI/MME, which wedges future writes."""
            while not self.audio_in_queue.empty():
                try:
                    self.audio_in_queue.get_nowait()
                except asyncio.QueueEmpty:
                    break

        idle_ticks = 0
        try:
            while True:
                if self._abort_playback.is_set():
                    self._abort_playback.clear()
                    _drain_playback_queue()
                    if self._is_speaking:
                        self.set_speaking(False)
                    continue

                try:
                    chunk = await asyncio.wait_for(
                        self.audio_in_queue.get(),
                        timeout=0.05
                    )
                except asyncio.TimeoutError:
                    idle_ticks += 1
                    if self._abort_playback.is_set():
                        self._abort_playback.clear()
                        _drain_playback_queue()
                        if self._is_speaking:
                            self.set_speaking(False)
                        continue
                    if self.audio_in_queue.empty() and (
                        (self._turn_done_event and self._turn_done_event.is_set())
                        or self._interrupted
                        or (self._is_speaking and idle_ticks >= 16)
                    ):
                        if self._is_speaking:
                            self.set_speaking(False)
                        if self._turn_done_event and self._turn_done_event.is_set():
                            self._turn_done_event.clear()
                    continue

                idle_ticks = 0
                if self._abort_playback.is_set() or self._interrupted:
                    self._abort_playback.clear()
                    _drain_playback_queue()
                    if self._is_speaking:
                        self.set_speaking(False)
                    continue

                self.set_speaking(True)

                # Batch immediately-available chunks up to ~50 ms (2400 bytes at
                # 24 kHz / 16-bit mono) so draining audio_in_queue halts audible
                # speech within ~50 ms cleanly via normal stream.write().
                batch = bytearray(chunk)
                while len(batch) < 2400:
                    try:
                        batch.extend(self.audio_in_queue.get_nowait())
                    except asyncio.QueueEmpty:
                        break

                # Drive the HUD waveform and the avatar's mouth from JARVIS's
                # own voice. The batch is up to 200 ms long, so we hand over a
                # *schedule* of 20 ms viseme frames instead of a single averaged
                # level and let the HUD play it out in step with the audio.
                try:
                    pcm = np.frombuffer(bytes(batch), dtype=np.int16)
                    hop = _VIS_HOP / RECEIVE_SAMPLE_RATE
                    frames = _pcm_visemes(pcm, sr=RECEIVE_SAMPLE_RATE)
                    # When does this batch become audible? The stream was
                    # started at launch and its callback has been pulling
                    # silence ever since, so the first bytes of a reply reach
                    # the speaker about one callback period later — NOT one
                    # buffer later. `stream.latency` reports the buffer's
                    # capacity, which is how much can be queued ahead, and on
                    # Windows that is commonly 300-500 ms. Anchoring on it put
                    # the entire schedule a buffer late; that is the half second
                    # of lag, and it grew with whatever the device reported.
                    #
                    # After the anchor nothing needs measuring: the device
                    # consumes at exactly realtime, so each batch sounds one
                    # batch-duration after the one before it. The cursor is
                    # re-anchored only when it leaves the range physically
                    # possible — behind `now` means the device drained and this
                    # batch starts a fresh stretch of speech, while further
                    # ahead than the buffer can hold means it has drifted.
                    now = time.time()
                    horizon = self._out_latency + _CURSOR_SLACK
                    if not (now <= self._play_cursor <= now + horizon):
                        self._play_cursor = now + _FIRST_SOUND
                    at = self._play_cursor
                    # Advance by the batch's own duration whether or not it
                    # yielded frames, so a block too short to analyse cannot
                    # shift everything after it out of step with the audio.
                    self._play_cursor += pcm.size / RECEIVE_SAMPLE_RATE
                    if frames:
                        frames = self._visemes.frames(frames, hop)
                        self.ui.push_visemes(frames, hop, at)
                        # Barge-in needs to know what we are playing, not just
                        # how loud: the guard subtracts this from the microphone.
                        self._out_level = max(f[0] for f in frames)
                        self._echo.note_output(pcm, RECEIVE_SAMPLE_RATE,
                                               self._out_level)
                    else:
                        lvl = _pcm_level(pcm)
                        self.ui.set_audio_level(lvl)
                        self._out_level = lvl
                        self._echo.note_output(pcm, RECEIVE_SAMPLE_RATE, lvl)
                except Exception:
                    pass

                try:
                    await asyncio.to_thread(stream.write, bytes(batch))
                    observe_playback = getattr(self.session, "note_playback", None)
                    if callable(observe_playback) and not self._abort_playback.is_set():
                        observe_playback(len(batch))
                except (RuntimeError, asyncio.CancelledError):
                    break   # executor shutting down — exit cleanly
                if self._abort_playback.is_set():
                    self._abort_playback.clear()
                    _drain_playback_queue()
                    if self._is_speaking:
                        self.set_speaking(False)
        except Exception as e:
            print(f"[JARVIS] ❌ Play: {e}")
            raise
        finally:
            self.set_speaking(False)
            stream.stop()
            stream.close()

    # ── Morning briefing ────────────────────────────────────────────────────────
