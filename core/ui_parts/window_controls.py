"""MainWindow footer, autostart and control toggles (methods moved out of ui.py unchanged)."""
from __future__ import annotations

from core.ui_parts.base import *  # noqa: F401,F403
from core.ui_parts.file_widgets import *  # noqa
from core.ui_parts.hud_widgets import *  # noqa
from core.ui_parts.overlays import *  # noqa
from core.ui_parts.panels import *  # noqa


class WindowControlsMixin:
    def _build_footer(self) -> QWidget:
        w = QWidget()
        w.setFixedHeight(22)
        w.setStyleSheet(f"background: {C.DARK}; border-top: 1px solid {C.BORDER};")
        lay = QHBoxLayout(w); lay.setContentsMargins(14, 0, 14, 0)

        def _fl(txt, color=C.TEXT_MED):
            l = QLabel(txt); l.setFont(QFont("Courier New", 7))
            l.setStyleSheet(f"color: {color}; background: transparent;")
            return l

        lay.addWidget(_fl("[F4] Mute  ·  [F11] Fullscreen"))
        lay.addStretch()
        return w

    def _on_file_selected(self, path: str):
        self._current_file = path
        p    = Path(path)
        cat  = _file_category(p)
        icon, _ = _FILE_ICONS.get(cat, _FILE_ICONS["unknown"])
        size = _fmt_size(p.stat().st_size)
        self._file_hint.setText(f"{icon}  {p.name}  ·  {size}  ·  Tell {self._assistant_name} what to do with it")
        self._log.append_log(f"FILE: {p.name} ({size}) loaded")
        if self.on_text_command:
            msg = (
                f"[FILE_UPLOADED] path={path} | name={p.name} | "
                f"type={p.suffix.lstrip('.')} | size={size} | "
                f"Briefly tell the user you can see the file '{p.name}' "
                f"({size}) has been uploaded and ask what they'd like to do with it."
            )
            threading.Thread(target=self.on_text_command, args=(msg,), daemon=True).start()

    def notify_phone_connected(self) -> None:
        if self._remote_overlay and self._remote_overlay.isVisible():
            self._remote_overlay.mark_connected()

    def _open_remote(self):
        if not self.on_remote_clicked:
            self._log.append_log("SYS: Dashboard not running — remote unavailable.")
            return
        result = self.on_remote_clicked()
        if not result:
            self._log.append_log("SYS: Could not generate remote key.")
            return
        url    = result[0]
        key    = result[1]
        auto   = result[2] if len(result) >= 3 else ""
        manual = result[3] if len(result) >= 4 else url
        if self._remote_overlay:
            self._remote_overlay._do_close()
        cw  = self.centralWidget()
        ow, oh = RemoteKeyOverlay._OW, RemoteKeyOverlay._OH
        ov  = RemoteKeyOverlay(url, key, auto_login_url=auto, manual_url=manual,
                               expiry_secs=600, parent=cw)
        ov.set_new_key_callback(self.on_remote_clicked)
        ov.setGeometry(
            (cw.width()  - ow) // 2,
            (cw.height() - oh) // 2,
            ow, oh,
        )
        ov.closed.connect(lambda: setattr(self, '_remote_overlay', None))
        ov.show()
        self._remote_overlay = ov
        self._log.append_log(f"SYS: Remote key generated — manual: {manual or url}")

    # ── Auto-start ──────────────────────────────────────────────────────────────

    def _check_autostart(self) -> bool:
        """Returns True if auto-start is currently registered on this OS."""
        try:
            if _OS == "Windows":
                import winreg
                key = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                    r"Software\Microsoft\Windows\CurrentVersion\Run", 0, winreg.KEY_READ)
                try:
                    winreg.QueryValueEx(key, "JARVIS_AI")
                    return True
                except FileNotFoundError:
                    return False
                finally:
                    winreg.CloseKey(key)
            elif _OS == "Darwin":
                return (Path.home() / "Library" / "LaunchAgents"
                        / "com.jarvis.assistant.plist").exists()
            else:
                return (Path.home() / ".config" / "autostart" / "jarvis.desktop").exists()
        except Exception:
            return False

    def _toggle_autostart(self):
        currently_on = self._check_autostart()
        try:
            script = str(Path(__file__).resolve().parents[2] / "main.py")
            if _OS == "Windows":
                import winreg
                reg = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                    r"Software\Microsoft\Windows\CurrentVersion\Run", 0, winreg.KEY_ALL_ACCESS)
                if currently_on:
                    winreg.DeleteValue(reg, "JARVIS_AI")
                else:
                    pythonw = Path(sys.executable).parent / "pythonw.exe"
                    exe = str(pythonw if pythonw.exists() else sys.executable)
                    winreg.SetValueEx(reg, "JARVIS_AI", 0, winreg.REG_SZ,
                                      f'"{exe}" "{script}"')
                winreg.CloseKey(reg)
            elif _OS == "Darwin":
                plist_dir = Path.home() / "Library" / "LaunchAgents"
                plist_dir.mkdir(parents=True, exist_ok=True)
                plist = plist_dir / "com.jarvis.assistant.plist"
                if currently_on:
                    plist.unlink(missing_ok=True)
                else:
                    plist.write_text(
                        '<?xml version="1.0" encoding="UTF-8"?>\n'
                        '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
                        '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
                        '<plist version="1.0"><dict>\n'
                        '  <key>Label</key><string>com.jarvis.assistant</string>\n'
                        '  <key>ProgramArguments</key><array>\n'
                        f'    <string>{sys.executable}</string>\n'
                        f'    <string>{script}</string>\n'
                        '  </array>\n'
                        '  <key>RunAtLoad</key><true/>\n'
                        '</dict></plist>\n'
                    )
            else:
                desk_dir = Path.home() / ".config" / "autostart"
                desk_dir.mkdir(parents=True, exist_ok=True)
                desk = desk_dir / "jarvis.desktop"
                if currently_on:
                    desk.unlink(missing_ok=True)
                else:
                    desk.write_text(
                        "[Desktop Entry]\n"
                        f"Name={self._assistant_name}\n"
                        f"Exec={sys.executable} {script}\n"
                        "Type=Application\nTerminal=false\n"
                        "X-GNOME-Autostart-enabled=true\n"
                    )
            enabled = not currently_on
            self._update_autostart_btn(enabled)
            self._log.append_log(
                f"SYS: Auto-start {'enabled' if enabled else 'disabled'}.")
        except Exception as e:
            self._log.append_log(f"ERR: Auto-start failed — {e}")

    def _update_autostart_btn(self, enabled: bool):
        if not hasattr(self, '_autostart_btn'):
            return
        if enabled:
            self._autostart_btn.setText("◉  AUTO-START: ON")
            self._autostart_btn.setStyleSheet(f"""
                QPushButton {{
                    background: #001a08; color: {C.GREEN};
                    border: 1px solid {C.GREEN_D}; border-radius: 3px;
                }}
                QPushButton:hover {{ background: #002010; }}
            """)
        else:
            self._autostart_btn.setText("◉  AUTO-START: OFF")
            self._autostart_btn.setStyleSheet(f"""
                QPushButton {{
                    background: transparent; color: {C.TEXT_DIM};
                    border: 1px solid {C.BORDER}; border-radius: 3px;
                }}
                QPushButton:hover {{ color: {C.TEXT}; border: 1px solid {C.BORDER_B}; }}
            """)

    def _toggle_brief(self):
        from memory.config_manager import get_brief_enabled, save_brief_enabled
        new_val = not get_brief_enabled()
        save_brief_enabled(new_val)
        self._update_brief_btn(new_val)

    # ── Wake word settings ───────────────────────────────────────────────────

    def _wake_state(self) -> dict:
        """Combined state for the two wake-word buttons. Readiness is a cheap,
        deterministic on-disk check now (see core.wake_word.is_ready), so there
        is nothing to cache — the button never flickers to a stale value."""
        if self.wake_get_state:
            try:
                s = self.wake_get_state()
                return {"ready": bool(s.get("ready")),
                        "enabled": bool(s.get("enabled")),
                        "awake": bool(s.get("awake"))}
            except Exception:
                pass
        # Before JarvisLive has wired its callback (drawer built at startup).
        ready, enabled = False, False
        try:
            from core.wake_word import is_ready
            from memory.config_manager import get_wake_word_enabled
            ready, enabled = is_ready(), get_wake_word_enabled()
        except Exception:
            pass
        return {"ready": ready, "enabled": enabled, "awake": True}

    def _refresh_wake_btns(self):
        if not hasattr(self, '_wake_btn'):
            return
        st = self._wake_state()
        _on = f"""
            QPushButton {{ background: #001a08; color: {C.GREEN};
                border: 1px solid {C.GREEN_D}; border-radius: 3px;
                text-align: left; padding: 0 8px; }}
            QPushButton:hover {{ background: #002010; }}"""
        _off = f"""
            QPushButton {{ background: transparent; color: {C.TEXT_DIM};
                border: 1px solid {C.BORDER}; border-radius: 3px;
                text-align: left; padding: 0 8px; }}
            QPushButton:hover {{ color: {C.TEXT}; border: 1px solid {C.BORDER_B}; }}"""
        self._wake_btn.setEnabled(True)
        if not st["ready"]:
            self._wake_btn.setText("⬇  WAKE WORD: DOWNLOAD")
            self._wake_btn.setStyleSheet(_off)
            self._wake_sleep_btn.hide()
        elif st["enabled"]:
            self._wake_btn.setText("🎙  WAKE WORD: ON")
            self._wake_btn.setStyleSheet(_on)
            self._wake_sleep_btn.show()
            self._wake_sleep_btn.setText("😴  SLEEP NOW" if st["awake"] else "👂  WAKE NOW")
            self._wake_sleep_btn.setStyleSheet(_off)
        else:
            self._wake_btn.setText("🎙  WAKE WORD: OFF")
            self._wake_btn.setStyleSheet(_off)
            self._wake_sleep_btn.hide()

    def _refresh_talk_btns(self):
        """Repaint the push-to-talk row from the saved setting."""
        if not hasattr(self, "_ptt_btn"):
            return
        from core.hotkey import chord_label
        from memory.config_manager import get_push_to_talk_enabled
        _on = f"""
            QPushButton {{ background: #001a08; color: {C.GREEN};
                border: 1px solid {C.GREEN_D}; border-radius: 3px;
                text-align: left; padding: 0 8px; }}
            QPushButton:hover {{ background: #002010; }}"""
        _off = f"""
            QPushButton {{ background: transparent; color: {C.TEXT_DIM};
                border: 1px solid {C.BORDER}; border-radius: 3px;
                text-align: left; padding: 0 8px; }}
            QPushButton:hover {{ color: {C.TEXT}; border: 1px solid {C.BORDER_B}; }}"""

        ptt = get_push_to_talk_enabled()
        self._ptt_btn.setText(f"🎚  PUSH-TO-TALK: {chord_label()}" if ptt
                              else "🎚  PUSH-TO-TALK: OFF")
        self._ptt_btn.setStyleSheet(_on if ptt else _off)
        self._ptt_btn.setToolTip(
            "Microphone stays closed until you hold the key — nothing is sent "
            "while you are not holding it." if ptt
            else "Hold a key to talk instead of streaming the mic continuously.")


    def _refresh_hud_btn(self):
        from memory.config_manager import get_hud_style
        face = get_hud_style() == "face"
        # Neither state is "off", so both read as active — this is a choice
        # between two things, not a switch with a disabled side.
        style = f"""
            QPushButton {{ background: {C.PANEL2}; color: {C.PRI};
                border: 1px solid {C.BORDER_A}; border-radius: 3px;
                text-align: left; padding: 0 8px; }}
            QPushButton:hover {{ color: {C.WHITE}; border: 1px solid {C.BORDER_B}; }}"""
        self._hud_btn.setText("🧑  HUD: ANIMATED FACE" if face
                              else "◉  HUD: REACTOR CORE")
        self._hud_btn.setStyleSheet(style)
        self._hud_btn.setToolTip(
            "An animated head that speaks your words and shows what JARVIS is "
            "doing. Tap to switch to the reactor core."
            if face else
            "A reactor core that turns with the state and moves with your voice. "
            "Tap to switch to the animated head.")

    def _toggle_hud_style(self):
        """Swap the centrepiece. Both objects stay in memory, so the change is
        instant and switching back costs nothing."""
        from memory.config_manager import get_hud_style, save_hud_style
        want = "core" if get_hud_style() == "face" else "face"
        save_hud_style(want)
        try:
            self.hud.hud_style = want
            self.hud.update()
        except Exception:
            pass
        self._refresh_hud_btn()
        self._log.append_log(
            "SYS: HUD switched to the animated face." if want == "face"
            else "SYS: HUD switched to the reactor core.")

    def _toggle_ptt(self):
        from memory.config_manager import (get_push_to_talk_enabled,
                                           save_push_to_talk_enabled)
        want = not get_push_to_talk_enabled()
        save_push_to_talk_enabled(want)
        scope = None
        if self.on_push_to_talk:
            try:
                scope = self.on_push_to_talk(want)
            except Exception as e:
                self._log.append_log(f"ERR: Push-to-talk failed — {e}")
                save_push_to_talk_enabled(False)
                want = False
        self._apply_ptt_shortcut(want and scope != "global")
        self._refresh_talk_btns()

    def _apply_ptt_shortcut(self, needed: bool):
        """Bind the chord inside the window when no global hook is available.

        On macOS and Linux there is no dependency-free way to read global key
        state, so the chord is at least live whenever this window has focus.
        Qt gives no key-release for a QShortcut, so a press latches the mic open
        and a short timer closes it; held down, auto-repeat keeps pushing that
        timer out, which behaves like holding a key.
        """
        from PyQt6.QtGui import QKeySequence, QShortcut
        from core.hotkey import qt_sequence

        if not needed:
            sc = getattr(self, "_ptt_sc", None)
            if sc is not None:
                sc.setEnabled(False)
                self._ptt_sc = None
            self._ptt_hold(False)
            return
        if getattr(self, "_ptt_sc", None) is not None:
            return

        self._ptt_release = QTimer(self)
        self._ptt_release.setSingleShot(True)
        self._ptt_release.setInterval(420)
        self._ptt_release.timeout.connect(lambda: self._ptt_hold(False))

        def _press():
            self._ptt_hold(True)
            self._ptt_release.start()

        self._ptt_sc = QShortcut(QKeySequence(qt_sequence()), self)
        self._ptt_sc.setAutoRepeat(True)
        self._ptt_sc.activated.connect(_press)

    def _ptt_hold(self, held: bool):
        """Report a windowed press/release to whoever owns the microphone."""
        cb = getattr(self, "ptt_hold", None)
        if cb:
            try:
                cb(bool(held))
            except Exception:
                pass

    # ── Phase 1: barge-in / grace / pause / region ───────────────────────
    def _refresh_barge_btn(self):
        try:
            from memory.config_manager import get_barge_in_enabled
            on = bool(get_barge_in_enabled())
        except Exception:
            on = False
        if not hasattr(self, "_barge_btn"):
            return
        if on:
            self._barge_btn.setText("◉  BARGE-IN: ON")
            self._barge_btn.setStyleSheet(f"QPushButton{{background:#001a08;color:{C.GREEN};border:1px solid {C.GREEN_D};border-radius:3px;text-align:left;padding:0 8px;}}QPushButton:hover{{background:#002010;}}")
            self._barge_btn.setToolTip("JARVIS will stop speaking when you start talking over it")
        else:
            self._barge_btn.setText("◉  BARGE-IN: OFF")
            self._barge_btn.setStyleSheet(self._BTN_DIM)
            self._barge_btn.setToolTip("Talking while JARVIS speaks will not interrupt it")

    def _toggle_barge(self):
        want = None
        if getattr(self, "on_barge_toggle", None):
            try:
                want = self.on_barge_toggle()
            except Exception as e:
                self.write_log(f"ERR: Barge toggle — {e}")
        if want is None:
            try:
                from memory.config_manager import get_barge_in_enabled, save_barge_in_enabled
                want = not get_barge_in_enabled()
                save_barge_in_enabled(want)
            except Exception:
                pass
        self._refresh_barge_btn()

    def _change_grace(self, v: int):
        if getattr(self, "on_grace_change", None):
            try:
                self.on_grace_change(int(v))
            except Exception:
                pass
        else:
            try:
                from memory.config_manager import save_grace_period
                save_grace_period(int(v))
            except Exception:
                pass

    def _refresh_pause_btn(self):
        if not hasattr(self, "_pause_btn"):
            return
        paused = bool(getattr(self, "_paused_ui", False))
        if paused:
            self._pause_btn.setText("⏸  PAUSED — TAP TO RESUME")
            self._pause_btn.setStyleSheet(f"QPushButton{{background:{C.ACC2};color:#00060a;border:none;border-radius:3px;text-align:left;padding:0 8px;font-weight:bold;}}")
        else:
            self._pause_btn.setText("⏸  PAUSE LISTENING")
            self._pause_btn.setStyleSheet(self._BTN_DIM)

    def _toggle_pause(self):
        want = None
        if getattr(self, "on_pause_toggle", None):
            try:
                want = self.on_pause_toggle()
            except Exception as e:
                self.write_log(f"ERR: Pause — {e}")
        if want is None:
            want = not bool(getattr(self, "_paused_ui", False))
            self._paused_ui = want
        else:
            self._paused_ui = bool(want)
        self._refresh_pause_btn()

    def _do_stop_all(self):
        if getattr(self, "on_stop_all", None):
            try:
                self.on_stop_all()
            except Exception as e:
                self.write_log(f"ERR: Stop — {e}")
        self._paused_ui = False
        self._refresh_pause_btn()
        self.write_log("SYS: Stopped.")

    def _start_region_pick(self):
        if not hasattr(self, "_region_overlay") or self._region_overlay is None:
            self._region_overlay = RegionOverlay()
            self._region_overlay.picked.connect(self._on_region_picked)
            self._region_overlay.cancelled.connect(lambda: self.write_log("SYS: Region cancelled."))
        self._region_overlay.start_pick()
        self.write_log("SYS: Drag to select a region…")

    def _on_region_picked(self, x, y, w, h):
        self.write_log(f"SYS: Region {x},{y} {w}x{h} — capturing…")
        # store last region for repeat
        self._last_region = (int(x), int(y), int(w), int(h))
        # A Silent Ask Crop request carries its question through selection.
        pending_question = str(getattr(self, "_pending_region_question", "") or "").strip()
        self._pending_region_question = ""
        if pending_question and callable(self.on_text_command):
            prompt = (
                f"Use screen_process with angle region and region "
                f"x={int(x)}, y={int(y)}, w={int(w)}, h={int(h)} to answer: {pending_question}"
            )
            threading.Thread(target=self.on_text_command, args=(prompt,), daemon=True).start()
            return
        # ask JarvisLive to capture it via screen_process tool path
        # We synthesize the tool call if the LLM path is not available, otherwise just log a hint
        try:
            # Prefer: inject as a user turn that triggers screen_process with region
            if getattr(self, "_on_region_capture", None):
                self._on_region_capture(int(x), int(y), int(w), int(h))
            else:
                # fallback: capture locally and show preview
                from actions.screen_processor import capture_region_bbox as _crb
                b, mt = _crb(int(x), int(y), int(w), int(h))
                self._cam_preview.show_frame(b)
                cw = self.centralWidget()
                pw = _CameraPreview._W; ph = self._cam_preview.height()
                self._cam_preview.setGeometry(cw.width() - _RIGHT_W - pw - 12, cw.height() - ph - 28, pw, ph)
                self._cam_preview.show(); self._cam_preview.raise_()
        except Exception as e:
            self.write_log(f"ERR: Region capture — {e}")

    def _tick_grace(self):
        if not hasattr(self, "_grace_lbl"):
            return
        try:
            gp = None
            if getattr(self, "get_grace_remaining", None):
                gp = self.get_grace_remaining()
            if gp and gp > 0:
                self._grace_lbl.setText(f"◐  GRACE  {gp:.1f}s — say anything")
                self._grace_lbl.show()
            else:
                self._grace_lbl.hide()
        except Exception:
            pass

    def _refresh_provider_btn(self):
        if not hasattr(self, '_provider_btn'): return
        try:
            from memory.config_manager import get_provider
            prov = get_provider()
        except Exception: prov='auto'
        label = {"auto":"AUTO","gemini":"GEMINI","openai":"OPENAI","local":"LOCAL","ollama":"LOCAL","lmstudio":"LOCAL"}.get(prov, prov.upper())
        self._provider_btn.setText(f"◈  PROVIDER: {label}")
        self._provider_btn.setStyleSheet(self._BTN_DIM)
        self._provider_btn.setToolTip("Tap to cycle provider (auto→gemini→openai→local)")
    def _toggle_provider(self):
        try:
            from memory.config_manager import get_provider, save_provider
            order=["auto","gemini","openai","local"]
            cur=get_provider()
            nxt=order[(order.index(cur) + 1) % len(order)] if cur in order else "auto"
            save_provider(nxt)
        except Exception: pass
        self._refresh_provider_btn()
    def _refresh_offline_btn(self):
        if not hasattr(self, '_offline_btn'): return
        try:
            from memory.config_manager import get_offline_fallback_enabled
            on=get_offline_fallback_enabled()
        except Exception: on=True
        self._offline_btn.setText(f"OFFLINE FALLBACK: {'ON' if on else 'OFF'}")
        on_style=f"QPushButton{{background:#001a08;color:{C.GREEN};border:1px solid {C.GREEN_D};border-radius:3px;text-align:left;padding:0 8px;}}QPushButton:hover{{background:#002010;}}"
        self._offline_btn.setStyleSheet(on_style if on else self._BTN_DIM)
    def _toggle_offline(self):
        try:
            from memory.config_manager import get_offline_fallback_enabled, save_offline_fallback_enabled
            save_offline_fallback_enabled(not get_offline_fallback_enabled())
        except Exception: pass
        self._refresh_offline_btn()
    def _refresh_local_stt_btn(self):
        if not hasattr(self, '_local_stt_btn'): return
        try:
            from memory.config_manager import get_local_stt_enabled
            on=get_local_stt_enabled()
        except Exception: on=False
        self._local_stt_btn.setText(f"LOCAL STT: {'ON' if on else 'OFF'}")
        on_style=f"QPushButton{{background:#001a08;color:{C.GREEN};border:1px solid {C.GREEN_D};border-radius:3px;text-align:left;padding:0 8px;}}QPushButton:hover{{background:#002010;}}"
        self._local_stt_btn.setStyleSheet(on_style if on else self._BTN_DIM)
        self._local_stt_btn.setToolTip("Use local Whisper for transcription when offline")
    def _toggle_local_stt(self):
        try:
            from memory.config_manager import get_local_stt_enabled, save_local_stt_enabled
            save_local_stt_enabled(not get_local_stt_enabled())
        except Exception: pass
        self._refresh_local_stt_btn()
    def _refresh_local_tts_btn(self):
        if not hasattr(self, '_local_tts_btn'): return
        try:
            from memory.config_manager import get_local_tts_enabled
            on=get_local_tts_enabled()
        except Exception: on=False
        self._local_tts_btn.setText(f"LOCAL TTS: {'ON' if on else 'OFF'}")
        on_style=f"QPushButton{{background:#001a08;color:{C.GREEN};border:1px solid {C.GREEN_D};border-radius:3px;text-align:left;padding:0 8px;}}QPushButton:hover{{background:#002010;}}"
        self._local_tts_btn.setStyleSheet(on_style if on else self._BTN_DIM)
        self._local_tts_btn.setToolTip("Speak offline replies via local TTS (pyttsx3/edge-tts)")
    def _toggle_local_tts(self):
        try:
            from memory.config_manager import get_local_tts_enabled, save_local_tts_enabled
            save_local_tts_enabled(not get_local_tts_enabled())
        except Exception: pass
        self._refresh_local_tts_btn()
    def set_offline(self, offline: bool, detail: str = ""):
        if not hasattr(self, '_offline_dot'):
            return
        if offline:
            self._offline_dot.setText(f"◉  OFFLINE  {detail[:18]}".strip())
            self._offline_dot.setStyleSheet(f"color:{C.ACC}; background:rgba(255,107,0,22); border:1px solid {C.ACC}; border-radius:2px; padding:1px 5px;")
            self._offline_dot.show()
            self.write_log(f"SYS: Offline mode — {detail or 'using local LLM'}")
        else:
            self._offline_dot.hide()
            self.write_log("SYS: Back online.")

    def _toggle_wake_word(self):
        st = self._wake_state()
        if not st["ready"]:
            # First time: download openwakeword + model in a worker thread.
            self._wake_btn.setText("⬇  DOWNLOADING… (one-time)")
            self._wake_btn.setEnabled(False)
            def _work():
                try:
                    from core.wake_word import install_and_download
                    ok, msg = install_and_download(
                        logger=lambda m: self._log_sig.emit(f"SYS: {m}"))
                except Exception as e:
                    ok, msg = False, str(e)
                if ok and self.on_wake_toggle:
                    try:
                        self.on_wake_toggle(True)   # auto-enable after a successful download
                    except Exception:
                        pass
                self._wake_dl_sig.emit(ok, msg)
            threading.Thread(target=_work, daemon=True).start()
            return
        # Already downloaded → just flip enabled/disabled through JarvisLive.
        if self.on_wake_toggle:
            try:
                self.on_wake_toggle(not st["enabled"])
            except Exception:
                pass
        self._refresh_wake_btns()

    def _on_wake_install_done(self, ok: bool, msg: str):
        self._log_sig.emit(f"SYS: {'Wake word ready.' if ok else 'Wake word setup failed: ' + msg}")
        self._refresh_wake_btns()

    def _tap_wake_manual(self):
        if self.on_wake_manual:
            try:
                self.on_wake_manual()
            except Exception:
                pass
        self._refresh_wake_btns()

    def _update_brief_btn(self, enabled: bool):
        if not hasattr(self, '_brief_btn'):
            return
        if enabled:
            self._brief_btn.setText("☀  MORNING BRIEF: ON")
            self._brief_btn.setStyleSheet(f"""
                QPushButton {{
                    background: #001a08; color: {C.GREEN};
                    border: 1px solid {C.GREEN_D}; border-radius: 3px;
                    text-align: left; padding: 0 8px;
                }}
                QPushButton:hover {{ background: #002010; }}
            """)
        else:
            self._brief_btn.setText("☀  MORNING BRIEF: OFF")
            self._brief_btn.setStyleSheet(f"""
                QPushButton {{
                    background: transparent; color: {C.TEXT_DIM};
                    border: 1px solid {C.BORDER}; border-radius: 3px;
                    text-align: left; padding: 0 8px;
                }}
                QPushButton:hover {{ color: {C.TEXT}; border: 1px solid {C.BORDER_B}; }}
            """)

    # ── Customization ────────────────────────────────────────────────────────────

    def _open_customize(self):
        cfg = _read_full_config()
        if self._customize_overlay:
            self._customize_overlay.hide()
        cw = self.centralWidget()
        ov = CustomizeOverlay(
            cfg.get("assistant_name", "JARVIS") or "JARVIS",
            cfg.get("user_name", ""),
            cfg.get("ui_color", "") or DEFAULT_UI_COLOR,
            cfg.get("voice_name", ""),
            parent=cw,
        )
        ow, oh = CustomizeOverlay._OW, CustomizeOverlay._OH
        oh = min(oh, cw.height() - 16)
        ov.setGeometry(
            (cw.width()  - ow) // 2,
            (cw.height() - oh) // 2,
            ow, oh,
        )
        ov.on_preview = self._preview_ui_color
        ov.saved.connect(self._apply_name_update)
        ov.show()
        self._customize_overlay = ov

    def _preview_ui_color(self, hex_color: str):
        """Live preview — paints the whole interface the new colour (does NOT write to config)."""
        old = current_palette()
        if apply_ui_accent(hex_color):
            retheme_all_widgets(old, current_palette())

    def _apply_name_update(self, name: str, user_name: str, ui_color: str = "",
                           voice: str = ""):
        """Update all name/theme-dependent UI elements and persist to config."""
        self._assistant_name = name.strip() or "JARVIS"
        display = self._assistant_name.upper()
        self.setWindowTitle(f"{display} — {APP_VERSION}")
        self._title_lbl.setText(display)
        if display in ("JARVIS", "J.A.R.V.I.S"):
            self._sub_lbl.setText("Just A Rather Very Intelligent System")
        else:
            self._sub_lbl.setText("Personal AI Assistant")
        self._log._ai_name_lc = self._assistant_name.lower()
        self.hud._assistant_name = display

        color_changed = False
        if ui_color:
            old = current_palette()
            if apply_ui_accent(ui_color):
                # Live-paint the whole interface (panels, buttons, borders, HUD)
                retheme_all_widgets(old, current_palette())
                color_changed = old["PRI"] != C.PRI

        # Voice change → persist and, if it actually changed, rebuild the Live
        # session so the new voice takes effect (it's fixed at connect time).
        voice_changed = False
        if voice:
            from memory.config_manager import get_voice, save_voice
            if voice != get_voice():
                save_voice(voice)
                voice_changed = True

        try:
            data = _read_full_config()
            data["assistant_name"] = self._assistant_name
            data["user_name"] = user_name.strip()
            if ui_color:
                data["ui_color"] = ui_color.strip().lower()
            API_FILE.write_text(json.dumps(data, indent=4), encoding="utf-8")
            self._log.append_log(f"SYS: Identity updated — {display}")
            if color_changed:
                self._log.append_log(f"SYS: UI colour applied — {ui_color}")
            if voice_changed:
                self._log.append_log(f"SYS: Voice set — {voice}")
        except Exception as e:
            self._log.append_log(f"ERR: Config save failed — {e}")

        if voice_changed and self.on_voice_change:
            self.on_voice_change()

    def _centre_overlay(self, ov) -> None:
        """Place a floating overlay in the middle of the HUD and show it."""
        cw = self.centralWidget()
        ov.adjustSize()
        ov.setGeometry(
            max(0, (cw.width()  - ov.width())  // 2),
            max(0, (cw.height() - ov.height()) // 2),
            ov.width(), ov.height(),
        )
        ov.show()
        ov.raise_()

    # ── Audio devices ────────────────────────────────────────────────────────
