from __future__ import annotations

# The HUD is split across core/ui_parts/. Everything is re-exported here, so
# `from ui import JarvisUI` (and any other name that used to live in this file)
# keeps working.
from core.ui_parts.base import *  # noqa: F401,F403
from core.ui_parts.hud_widgets import *  # noqa: F401,F403
from core.ui_parts.file_widgets import *  # noqa: F401,F403
from core.ui_parts.overlays import *  # noqa: F401,F403
from core.ui_parts.panels import *  # noqa: F401,F403
from core.ui_parts.window_media import WindowMediaMixin
from core.ui_parts.window_system import WindowSystemMixin
from core.ui_parts.window_build import WindowBuildMixin
from core.ui_parts.window_quiz import WindowQuizMixin
from core.ui_parts.window_controls import WindowControlsMixin
from core.ui_parts.window_overlays import WindowOverlaysMixin









class MainWindow(WindowMediaMixin, WindowSystemMixin, WindowBuildMixin, WindowQuizMixin,
                 WindowControlsMixin, WindowOverlaysMixin, QMainWindow):
    _log_sig        = pyqtSignal(str)
    _state_sig      = pyqtSignal(str)
    _content_sig    = pyqtSignal(str, str)   # (title, text) — thread-safe content display
    _reconfig_sig   = pyqtSignal()           # trigger setup overlay from any thread
    _camera_sig     = pyqtSignal(bytes)      # show camera frame preview (small overlay)
    _cam_stream_sig = pyqtSignal(bool)       # True=start live stream, False=stop
    _cam_frame_sig  = pyqtSignal(bytes)      # live camera frame → HUD area
    _video_open_sig  = pyqtSignal(str, str, bool, str)  # video, title, muted, audio
    _wake_btns_sig   = pyqtSignal()          # wake state resolved off-thread
    _video_close_sig = pyqtSignal()
    _video_mute_sig  = pyqtSignal(bool)
    _clipboard_sig  = pyqtSignal(str)        # clipboard text changed (thread-safe)
    _confirm_sig    = pyqtSignal(str, str)   # (title, detail) — irreversible-action gate
    _confirm_hide_sig = pyqtSignal()
    _wake_dl_sig    = pyqtSignal(bool, str)  # wake-word install finished (ok, message)
    _quiz_sig       = pyqtSignal(str, object, object)  # (topic, questions, grader)
    _quiz_hide_sig  = pyqtSignal()
    _review_sig     = pyqtSignal(str, str, object, object)  # document review payload
    _bridge_call_sig = pyqtSignal(object)    # invoke callable on Qt main thread from APEX bridge

    def __init__(self, face_path: str):
        super().__init__()
        self._face_path = face_path

        # Load customization from config
        _cfg = _read_full_config()
        self._assistant_name: str = (_cfg.get("assistant_name") or "JARVIS").strip()
        _display = self._assistant_name.upper()

        # Apply the saved UI colour BEFORE panels/stylesheets are built
        from memory.config_manager import get_ui_color
        _ui_color = get_ui_color()
        if _ui_color and _ui_color.lower() != DEFAULT_UI_COLOR:
            apply_ui_accent(_ui_color)

        self.setWindowTitle(f"{_display} — {APP_VERSION}")
        self.setMinimumSize(_MIN_W, _MIN_H)
        self.resize(_DEFAULT_W, _DEFAULT_H)

        screen = QApplication.primaryScreen().availableGeometry()
        self.move(
            (screen.width()  - _DEFAULT_W) // 2,
            (screen.height() - _DEFAULT_H) // 2,
        )

        self.on_text_command   = None
        self.on_remote_clicked = None   # callable: () -> (url, key) | None
        self.on_interrupt      = None   # callable: () -> None — stop JARVIS mid-speech
        self.on_voice_change   = None   # callable: () -> None — rebuild session with new voice
        self.on_audio_device_change = None  # callable: () -> None — reopen audio streams
        self.on_integrations_change = None  # callable: () -> None — refresh connected accounts prompt
        self._confirm_overlay  = None   # live ConfirmBanner, if one is on screen
        self.get_plugins       = None   # callable: () -> list[dict], set by JarvisLive
        self.get_plugin_settings = None # callable: () -> list[dict] settings schemas, set by JarvisLive
        self.on_wake_toggle    = None   # callable: (enable: bool) -> str, set by JarvisLive
        self.on_wake_manual    = None   # callable: () -> None — manual sleep/wake
        self.on_push_to_talk   = None   # callable: (enable: bool) -> str scope
        self.ptt_hold          = None   # callable: (held: bool) -> None — windowed chord
        self.wake_get_state    = None   # callable: () -> dict {enabled, awake, ready}
        self._muted            = False
        self._current_file: str | None = None
        self._remote_overlay: RemoteKeyOverlay | None = None
        self._customize_overlay: CustomizeOverlay | None = None

        central = QWidget()
        central.setStyleSheet(f"background: {C.BG};")
        self.setCentralWidget(central)

        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._build_header())

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)

        self._left_panel = self._build_left_panel()
        body.addWidget(self._left_panel, stretch=0)

        # Center column: HUD + resizable content panel via QSplitter
        self.hud = HudCanvas(face_path, _display)
        self.hud.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._content_panel = self._build_content_panel()
        self._quiz_panel = self._build_quiz_panel()

        # Live camera container — replaces HUD when camera stream is active
        _cam_cont = QWidget()
        _cam_cont.setStyleSheet("background: #000308;")
        _cam_v = QVBoxLayout(_cam_cont)
        _cam_v.setContentsMargins(0, 0, 0, 0)
        _cam_v.setSpacing(0)
        _cam_hdr = QHBoxLayout()
        _cam_hdr.setContentsMargins(8, 5, 8, 5)
        _cam_title = QLabel("◈  CAMERA FEED")
        _cam_title.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        _cam_title.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        _cam_hdr.addWidget(_cam_title)
        _cam_hdr.addStretch()
        _cam_x = QPushButton("✕  CLOSE")
        _cam_x.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        _cam_x.setCursor(Qt.CursorShape.PointingHandCursor)
        _cam_x.setStyleSheet(f"""
            QPushButton {{
                color: {C.TEXT_DIM}; background: transparent;
                border: none; padding: 2px 6px;
            }}
            QPushButton:hover {{ color: {C.PRI}; }}
        """)
        _cam_x.clicked.connect(self.stop_camera_stream)
        _cam_hdr.addWidget(_cam_x)
        _cam_v.addLayout(_cam_hdr)
        self._cam_live_lbl = QLabel()
        self._cam_live_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._cam_live_lbl.setStyleSheet("background: transparent;")
        self._cam_live_lbl.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        _cam_v.addWidget(self._cam_live_lbl, stretch=1)

        # ── Video surface ────────────────────────────────────────────────
        # Built exactly like the camera page above and stacked beside it,
        # because it is the same idea: something takes the centre of the HUD
        # for a while and then gives it back. Sharing the stack rather than
        # inventing a second mechanism means the avatar, the camera and a video
        # can never be on screen at once.
        self._video_split = False        # is the sound a separate stream?
        self._video_auto_muted = False   # did JARVIS close the mic, or the user?
        # A plain flag rather than reading the widget. video_is_playing() is
        # called from plugin threads, and reading a widget's state from one is
        # not something to rely on; an attribute is.
        self._video_on = False
        self._video_cont = QWidget()
        self._video_cont.setStyleSheet(f"background: {C.BG};")
        _vid_v = QVBoxLayout(self._video_cont)
        _vid_v.setContentsMargins(8, 6, 8, 8)
        _vid_v.setSpacing(4)

        _vid_hdr = QHBoxLayout()
        self._video_title = QLabel("▶  VIDEO")
        self._video_title.setFont(QFont("Courier New", 9, QFont.Weight.Bold))
        self._video_title.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        _vid_hdr.addWidget(self._video_title)
        _vid_hdr.addStretch()

        def _vid_btn(text: str) -> QPushButton:
            b = QPushButton(text)
            b.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setStyleSheet(f"""
                QPushButton {{
                    color: {C.TEXT_DIM}; background: transparent;
                    border: none; padding: 2px 6px;
                }}
                QPushButton:hover {{ color: {C.PRI}; }}
            """)
            return b

        # Muted is the default and the button says so, because a soundtrack
        # talking over JARVIS is the one way this feature could make the
        # assistant worse rather than better.
        self._video_mute_btn = _vid_btn("🔇  SOUND OFF")
        self._video_mute_btn.clicked.connect(self._toggle_video_mute)
        _vid_hdr.addWidget(self._video_mute_btn)

        _vid_x = _vid_btn("✕  CLOSE")
        _vid_x.clicked.connect(self.stop_video)
        _vid_hdr.addWidget(_vid_x)
        _vid_v.addLayout(_vid_hdr)

        if HAVE_VIDEO:
            # A GRAPHICS ITEM, NOT A QVideoWidget.
            #
            # QVideoWidget gets a native window of its own, and a native window
            # is painted by the compositor above every ordinary widget that
            # shares the screen with it — so the settings drawer opened
            # *underneath* the video and raise_() could not help, because the
            # two are not in the same painting order at all. A video item drawn
            # into a QGraphicsView goes through Qt's own painter like any other
            # widget, and anything laid over it stays over it.
            self._video_scene = QGraphicsScene(self)
            self._video_item = QGraphicsVideoItem()
            self._video_scene.addItem(self._video_item)
            self._video_widget = QGraphicsView(self._video_scene)
            self._video_widget.setStyleSheet("background: #000; border: none;")
            self._video_widget.setFrameShape(QGraphicsView.Shape.NoFrame)
            self._video_widget.setHorizontalScrollBarPolicy(
                Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self._video_widget.setVerticalScrollBarPolicy(
                Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self._video_widget.setSizePolicy(
                QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
            )
            _vid_v.addWidget(self._video_widget, stretch=1)

            self._video_audio = QAudioOutput()
            self._video_audio.setMuted(True)
            self._video_player = QMediaPlayer()
            self._video_player.setVideoOutput(self._video_item)
            # Keep the picture filling the view as the window is resized.
            self._video_item.nativeSizeChanged.connect(self._fit_video)
            self._video_player.setAudioOutput(self._video_audio)
            self._video_player.errorOccurred.connect(self._on_video_error)

            # A SECOND player, for sound that arrives separately.
            #
            # YouTube no longer serves a single stream carrying both picture and
            # sound — not for new uploads and not for old ones; checked against
            # three videos including the oldest on the site, and every one of
            # them offered zero combined formats. Picture and sound are two
            # URLs, so they are two players, started together and nudged back
            # into line by the timer below.
            #
            # A local file or a direct video URL still uses the first player
            # alone: one stream, one player, nothing to synchronise.
            self._video_sound = QMediaPlayer()
            self._video_sound_out = QAudioOutput()
            self._video_sound_out.setMuted(True)
            self._video_sound.setAudioOutput(self._video_sound_out)

            self._video_sync = QTimer(self)
            self._video_sync.setInterval(1000)
            self._video_sync.timeout.connect(self._sync_video_sound)
        else:
            self._video_scene = None
            self._video_item = None
            self._video_widget = None
            self._video_player = None
            self._video_audio = None
            self._video_sound = None
            self._video_sound_out = None
            self._video_sync = None
            _miss = QLabel("Video playback is not available in this Qt install.")
            _miss.setAlignment(Qt.AlignmentFlag.AlignCenter)
            _miss.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
            _vid_v.addWidget(_miss, stretch=1)

        # Stack: 0 = animated HUD, 1 = live camera, 2 = video
        self._hud_cam_stack = QStackedWidget()
        self._hud_cam_stack.addWidget(self.hud)
        self._hud_cam_stack.addWidget(_cam_cont)
        self._hud_cam_stack.addWidget(self._video_cont)

        self._center_split = QSplitter(Qt.Orientation.Vertical)
        self._center_split.setStyleSheet(f"""
            QSplitter::handle {{
                background: {C.BORDER};
                height: 4px;
            }}
            QSplitter::handle:hover {{
                background: {C.PRI_DIM};
            }}
        """)
        self._center_split.addWidget(self._hud_cam_stack)
        self._center_split.addWidget(self._content_panel)
        self._center_split.addWidget(self._quiz_panel)
        self._center_split.setStretchFactor(0, 3)
        self._center_split.setStretchFactor(1, 1)
        self._center_split.setCollapsible(0, False)
        body.addWidget(self._center_split, stretch=5)

        self._right_panel = self._build_right_panel()
        body.addWidget(self._right_panel, stretch=0)

        root.addLayout(body, stretch=1)
        root.addWidget(self._build_footer())

        # Quick-access drawer (floating overlay, built after central widget layout is done)
        self._quick_drawer = self._build_quick_drawer()
        self._ctrl_drawer = self._build_controls_drawer()
        self._warm_wake_state()
        self._update_autostart_btn(self._check_autostart())
        from memory.config_manager import get_brief_enabled as _gbe
        self._update_brief_btn(_gbe())

        self._clock_tmr = QTimer(self)
        self._clock_tmr.timeout.connect(self._tick_clock)
        self._clock_tmr.start(1000)
        self._tick_clock()

        # Metric update timer
        self._metric_tmr = QTimer(self)
        self._metric_tmr.timeout.connect(self._update_metrics)
        self._metric_tmr.start(2000)
        self._update_metrics()

        self._log_sig.connect(self._log.append_log)
        self._state_sig.connect(self._apply_state)
        self._content_sig.connect(self._show_content)
        self._reconfig_sig.connect(self._show_setup)
        self._camera_sig.connect(self._show_camera_frame)
        self._confirm_sig.connect(self._show_confirm_banner)
        self._confirm_hide_sig.connect(self._hide_confirm_banner)
        self._cam_stream_sig.connect(self._on_cam_stream)
        self._cam_frame_sig.connect(self._on_cam_frame)
        self._wake_btns_sig.connect(self._refresh_wake_btns)
        self._video_open_sig.connect(self._on_video_open)
        self._video_close_sig.connect(self._on_video_close)
        self._video_mute_sig.connect(self._on_video_mute)
        self._clipboard_sig.connect(self._show_clipboard_panel)
        self._wake_dl_sig.connect(self._on_wake_install_done)
        self._quiz_sig.connect(self._show_quiz)
        self._quiz_hide_sig.connect(self._hide_quiz)
        self._review_sig.connect(self._show_review)
        self._bridge_call_sig.connect(lambda fn: fn() if callable(fn) else None)
        self._cam_stop = threading.Event()

        # Camera preview overlay (child of central widget, positioned in resizeEvent)
        self._cam_preview = _CameraPreview(self.centralWidget())

        # Clipboard panel (child of central widget, bottom-center)
        self._clipboard_panel = ClipboardPanel(self.centralWidget())
        self._clipboard_panel.action_requested.connect(self._on_clipboard_action)
        QApplication.clipboard().dataChanged.connect(self._on_clipboard_changed)

        self._overlay: SetupOverlay | None = None
        self._ready = self._check_config()
        if not self._ready:
            self._show_setup()

        sc_mute = QShortcut(QKeySequence("F4"), self)
        sc_mute.activated.connect(self._toggle_mute)
        sc_full = QShortcut(QKeySequence("F11"), self)
        sc_full.activated.connect(self._toggle_fullscreen)
        sc_intr = QShortcut(QKeySequence("Escape"), self)
        sc_intr.activated.connect(self._do_interrupt)



class _RootShim:
    def __init__(self, app: QApplication):
        self._app = app
    def mainloop(self):
        self._app.exec()
    def protocol(self, *_):
        pass


class JarvisUI:
    def __init__(self, face_path: str, size=None):
        self._app = QApplication.instance() or QApplication(sys.argv)
        self._app.setStyle("Fusion")
        self._win = MainWindow(face_path)
        self._win._on_bg_mode_cb = self.enter_background_mode
        self.root = _RootShim(self._app)
        self._apex_bridge = None
        self._bg_dock = None
        self._classic_mode = False
        self._embedded_hud = False
        self._pending_text_commands: list[str] = []
        from memory.config_manager import (
            get_startup_view_preference,
            get_ui_color,
            is_integrations_onboarding_done,
            is_persona_chosen,
        )
        self._integrations_ready = (
            os.environ.get("JARVIS_SKIP_INTEGRATIONS_PROMPT", "").strip().lower()
            in ("1", "true", "yes")
            or is_integrations_onboarding_done()
        )
        self._persona_selected = (
            os.environ.get("JARVIS_SKIP_PERSONA_PROMPT", "").strip().lower()
            in ("1", "true", "yes")
            or is_persona_chosen()
        )
        startup_pref = get_startup_view_preference()
        self._start_in_notch = bool(
            startup_pref["prompted"]
            and startup_pref["view"] == "notch"
            and self._integrations_ready
            and self._persona_selected
        )
        if self._persona_selected:
            try:
                self._win._preview_ui_color(get_ui_color())
            except Exception:
                pass

        classic_mode = os.environ.get("JARVIS_CLASSIC_UI", "").strip().lower() in (
            "1", "true", "yes",
        )
        no_launch = os.environ.get("JARVIS_HUD_NO_LAUNCH", "").strip().lower() in (
            "1", "true", "yes",
        )

        if classic_mode:
            self._classic_mode = True
            self._win.show()

            def _after_api_key():
                from memory.config_manager import get_persona

                def _after_integrations():
                    self._integrations_ready = True
                    if not self._persona_selected:
                        self._win._show_persona_chooser(get_persona(), self.select_persona)

                if not self._integrations_ready:
                    self._win._show_integrations_chooser(_after_integrations)
                elif not self._persona_selected:
                    self._win._show_persona_chooser(get_persona(), self.select_persona)

            if self._win._ready:
                QTimer.singleShot(50, _after_api_key)
            else:
                self._win._on_after_setup_cb = _after_api_key
        else:
            try:
                from core.apex_bridge import ApexHudBridge, launch_app_window

                self._apex_bridge = ApexHudBridge(
                    self,
                    on_all_windows_closed=self._quit_from_hud,
                    auto_close_on_disconnect=True,
                )
                hud_url = self._apex_bridge.start()

                embedded = False
                if not no_launch and not self._start_in_notch:
                    try:
                        from PyQt6.QtCore import QUrl
                        from PyQt6.QtWebEngineWidgets import QWebEngineView

                        self._apex_bridge._auto_close = False
                        web = QWebEngineView(self._win)
                        web.setUrl(QUrl(hud_url))
                        self._win.setCentralWidget(web)
                        self._win.resize(1440, 920)
                        self._win.show()
                        embedded = True
                    except Exception:
                        embedded = False

                self._embedded_hud = embedded
                if not embedded:
                    # Keep Qt event loop alive without showing the legacy window;
                    # RegionOverlay closing after a capture must not quit QApplication.
                    self._app.setQuitOnLastWindowClosed(False)
                    if self._win._overlay is not None:
                        self._win._overlay.hide()
                    self._win.hide()
                    if not no_launch and not self._start_in_notch:
                        launch_app_window(hud_url)
                # Stop all legacy paint/metric QTimers (~250 Hz combined) so the
                # hidden PyQt6 avatar & canvas consume zero CPU / Python GIL.
                for _tmr in self._win.findChildren(QTimer):
                    _tmr.stop()
                print(f"[APEX-HUD] Desktop HUD online -> {hud_url}")
            except Exception as exc:
                print(f"[APEX-HUD] Falling back to classic UI: {exc}")
                self._apex_bridge = None
                self._classic_mode = True
                self._win.show()

        if self._start_in_notch:
            # The user explicitly chose the notch as their launch surface. Wait
            # until Qt and the local bridge are ready, then enter the same proven
            # background path used by the HUD control.
            QTimer.singleShot(120, self.enter_background_mode)

    def _quit_from_hud(self) -> None:
        if self._apex_bridge is not None and getattr(
            self._apex_bridge, "_background_mode", False
        ):
            return
        try:
            self._win._bridge_call_sig.emit(self._app.quit)
        except Exception:
            pass

    def _ensure_bg_dock(self):
        if self._bg_dock is None:
            from core.background_dock import BackgroundDockWidget
            from memory.config_manager import get_assistant_name, get_persona

            self._bg_dock = BackgroundDockWidget(
                on_send_text=self.send_text_from_dock,
                on_toggle_mute=self._toggle_mute_from_dock,
                on_restore_full=self.exit_background_mode,
                on_interrupt=self._interrupt_from_dock,
                on_crop_question=self._crop_question_from_dock,
            )
            raw_state = "LISTENING"
            if self._apex_bridge is not None:
                raw_state = getattr(self._apex_bridge, "_raw_state", "LISTENING")
                for ln in list(getattr(self._apex_bridge, "_logs", []))[-10:]:
                    self._bg_dock.append_log(ln)
            self._bg_dock.sync_metadata(
                persona=get_persona(),
                assistant_name=get_assistant_name(),
                muted=self.muted,
                state=raw_state,
            )
        return self._bg_dock

    @staticmethod
    def _minimize_chromium_hud_windows() -> None:
        """On Windows, minimize any standalone Chromium --app HUD window when entering background mode."""
        if platform.system() != "Windows":
            return
        try:
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.windll.user32
            WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

            def _cb(hwnd, _lparam):
                if not user32.IsWindowVisible(hwnd):
                    return True
                length = user32.GetWindowTextLengthW(hwnd)
                if length <= 0:
                    return True
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buf, length + 1)
                title = (buf.value or "").strip()
                low = title.lower()
                if title != "JARVIS Mini Dock" and (
                    low == "jarvis"
                    or low.startswith("jarvis —")
                    or low.startswith("jarvis -")
                    or low.startswith("friday —")
                    or "127.0.0.1:" in low
                ):
                    user32.ShowWindow(hwnd, 6)  # SW_MINIMIZE
                return True

            user32.EnumWindows(WNDENUMPROC(_cb), 0)
        except Exception:
            pass

    def enter_background_mode(self) -> None:
        """Thread-safe: hide/minimize main HUD window and dock floating corner button at bottom-right."""
        def _do():
            from memory.config_manager import get_assistant_name, get_persona

            self._app.setQuitOnLastWindowClosed(False)
            if self._apex_bridge is not None:
                self._apex_bridge._background_mode = True
                if self._apex_bridge._close_timer is not None:
                    self._apex_bridge._close_timer.cancel()
            if self._win.isVisible():
                self._win.hide()
            self._minimize_chromium_hud_windows()
            dock = self._ensure_bg_dock()
            from memory.config_manager import get_background_surface

            dock.set_surface_mode(get_background_surface())
            dock.sync_metadata(
                persona=get_persona(),
                assistant_name=get_assistant_name(),
                muted=self.muted,
                state=getattr(self._apex_bridge, "_raw_state", None),
            )
            dock.show_collapsed_in_corner()

        try:
            self._win._bridge_call_sig.emit(_do)
        except Exception:
            pass

    def exit_background_mode(self) -> None:
        """Thread-safe: hide corner dock and restore the full HUD window."""
        def _do():
            if self._apex_bridge is not None:
                self._apex_bridge._background_mode = False
                self._apex_bridge.notify_background_mode(False)
            if self._bg_dock is not None:
                self._bg_dock.hide_dock()
            if self._classic_mode or self._embedded_hud:
                self._win.showNormal()
                self._win.raise_()
                self._win.activateWindow()
            elif self._apex_bridge is not None:
                no_launch = os.environ.get("JARVIS_HUD_NO_LAUNCH", "").strip().lower() in (
                    "1", "true", "yes",
                )
                if not no_launch and len(self._apex_bridge._clients) == 0:
                    from core.apex_bridge import launch_app_window

                    launch_app_window(self._apex_bridge.url)

        try:
            self._win._bridge_call_sig.emit(_do)
        except Exception:
            pass

    def open_silent_ask(self) -> None:
        """Thread-safe compact typed assistant entry point from any application."""
        def _open():
            dock = self._ensure_bg_dock()
            dock.show_collapsed_in_corner()
            dock.expand()
        self._win._bridge_call_sig.emit(_open)

    def _crop_question_from_dock(self, question: str) -> None:
        def _pick():
            self._win._pending_region_question = str(question or "What is this?")
            self._win._start_region_pick()
        self._win._bridge_call_sig.emit(_pick)

    def send_text_from_dock(self, text: str) -> None:
        """Submit typed text from the bottom-right background dock into JARVIS."""
        msg = (text or "").strip()
        if not msg:
            return
        self.write_log(f"You: {msg}")
        self.set_state("THINKING")
        cb = self.on_text_command
        if callable(cb):
            threading.Thread(target=cb, args=(msg,), daemon=True).start()
        else:
            self._pending_text_commands.append(msg)

    def _toggle_mute_from_dock(self) -> None:
        new_muted = not self.muted
        self.muted = new_muted
        self.set_state("MUTED" if new_muted else "LISTENING")
        if self._bg_dock is not None:
            from memory.config_manager import get_assistant_name, get_persona

            self._bg_dock.sync_metadata(
                persona=get_persona(),
                assistant_name=get_assistant_name(),
                muted=new_muted,
            )

    def _interrupt_from_dock(self) -> None:
        cur = getattr(self._apex_bridge, "_raw_state", "LISTENING")
        if cur == "SPEAKING" and callable(self.on_interrupt):
            self.on_interrupt()
            self.set_state("LISTENING")
        elif self.muted:
            self._toggle_mute_from_dock()
        elif callable(self.on_wake_manual):
            threading.Thread(target=self.on_wake_manual, daemon=True).start()

    @property
    def muted(self) -> bool:
        return self._win._muted

    @muted.setter
    def muted(self, v: bool):
        if v != self._win._muted:
            self._win._toggle_mute()
            if self._bg_dock is not None:
                try:
                    from memory.config_manager import get_assistant_name, get_persona

                    self._win._bridge_call_sig.emit(
                        lambda: self._bg_dock.sync_metadata(
                            persona=get_persona(),
                            assistant_name=get_assistant_name(),
                            muted=bool(v),
                        )
                    )
                except Exception:
                    pass

    @property
    def current_file(self) -> str | None:
        return self._win._drop_zone.current_file()

    @property
    def on_text_command(self):
        return self._win.on_text_command

    @on_text_command.setter
    def on_text_command(self, cb):
        self._win.on_text_command = cb
        pending = list(getattr(self, "_pending_text_commands", None) or [])
        if callable(cb) and pending:
            self._pending_text_commands.clear()
            def _flush():
                for msg in pending:
                    try:
                        cb(msg)
                    except Exception:
                        pass
            threading.Thread(target=_flush, daemon=True).start()

    @property
    def on_remote_clicked(self):
        return self._win.on_remote_clicked

    @on_remote_clicked.setter
    def on_remote_clicked(self, cb):
        self._win.on_remote_clicked = cb

    @property
    def on_interrupt(self):
        return self._win.on_interrupt

    @on_interrupt.setter
    def on_interrupt(self, cb):
        self._win.on_interrupt = cb

    @property
    def on_voice_change(self):
        return self._win.on_voice_change

    @on_voice_change.setter
    def on_voice_change(self, cb):
        self._win.on_voice_change = cb

    @property
    def on_audio_device_change(self):
        return self._win.on_audio_device_change

    @on_audio_device_change.setter
    def on_audio_device_change(self, cb):
        self._win.on_audio_device_change = cb

    @property
    def on_integrations_change(self):
        return self._win.on_integrations_change

    @on_integrations_change.setter
    def on_integrations_change(self, cb):
        self._win.on_integrations_change = cb

    def show_confirm(self, title: str, detail: str) -> None:
        """Thread-safe: raise the irreversible-action gate. Called from action
        handlers running in executor threads, so it goes through a signal."""
        self._win._confirm_sig.emit(str(title)[:120], str(detail)[:4000])
        if self._apex_bridge is not None:
            self._apex_bridge.push_confirm(title, detail)

    def hide_confirm(self) -> None:
        """Thread-safe: take the gate down."""
        self._win._confirm_hide_sig.emit()
        if self._apex_bridge is not None:
            self._apex_bridge.hide_confirm()

    @property
    def get_plugins(self):
        return self._win.get_plugins

    @get_plugins.setter
    def get_plugins(self, cb):
        self._win.get_plugins = cb

    @property
    def get_plugin_settings(self):
        return self._win.get_plugin_settings

    @get_plugin_settings.setter
    def get_plugin_settings(self, cb):
        self._win.get_plugin_settings = cb

    @property
    def on_wake_toggle(self):
        return self._win.on_wake_toggle

    @on_wake_toggle.setter
    def on_wake_toggle(self, cb):
        self._win.on_wake_toggle = cb

    @property
    def on_wake_manual(self):
        return self._win.on_wake_manual

    @on_wake_manual.setter
    def on_wake_manual(self, cb):
        self._win.on_wake_manual = cb

    @property
    def wake_get_state(self):
        return self._win.wake_get_state

    @wake_get_state.setter
    def wake_get_state(self, cb):
        self._win.wake_get_state = cb

    def set_audio_level(self, level: float) -> None:
        """Thread-safe: feed a 0.0–1.0 live audio level to the HUD waveform.
        Called from the audio threads; a plain float store is atomic under the
        GIL, so no signal/lock is needed for this cosmetic value."""
        if self._apex_bridge is None or self._win.isVisible():
            try:
                self._win.hud.set_audio_level(level)
            except Exception:
                pass
        if self._bg_dock is not None:
            try:
                self._bg_dock.set_audio_level(level)
            except Exception:
                pass
        if self._apex_bridge is not None:
            try:
                self._apex_bridge.push_audio_level(level)
            except Exception:
                pass

    def glance(self, dx: float, dy: float, hold: float = 1.1) -> None:
        """Ask the avatar to look somewhere for a moment (see HoloAvatar.glance)."""
        try:
            if self._avatar is not None:
                self._avatar.glance(dx, dy, hold)
        except Exception:
            pass

    @property
    def ptt_hold(self):
        return self._win.ptt_hold

    @ptt_hold.setter
    def ptt_hold(self, cb):
        self._win.ptt_hold = cb

    @property
    def on_push_to_talk(self):
        return self._win.on_push_to_talk

    @on_push_to_talk.setter
    def on_push_to_talk(self, cb):
        self._win.on_push_to_talk = cb

    def push_visemes(self, frames, hop: float, at: float) -> None:
        """Thread-safe: post a schedule of (level, openness, width) mouth frames
        for JARVIS's own speech. `at` is the wall-clock time the batch begins to
        sound, not the time of the call. See HudCanvas.push_visemes()."""
        if self._apex_bridge is None or self._win.isVisible():
            try:
                self._win.hud.push_visemes(frames, hop, at)
            except Exception:
                pass
        if self._apex_bridge is not None and frames:
            try:
                peak = max(float(f[0]) for f in frames[:6])
                self._apex_bridge.push_audio_level(peak)
                if self._bg_dock is not None:
                    self._bg_dock.set_audio_level(peak)
            except Exception:
                pass

    def notify_tool_call(self, tool_names) -> None:
        """Light up the corresponding APEX-UI ReasoningWeb circuit spokes."""
        if self._apex_bridge is not None:
            try:
                self._apex_bridge.push_tool_trace(tool_names)
            except Exception:
                pass

    def notify_tool_start(self, task_id: str, tool_name: str, args_summary: str = "") -> None:
        if self._apex_bridge is not None:
            try:
                self._apex_bridge.notify_tool_start(task_id, tool_name, args_summary)
            except Exception:
                pass

    def notify_tool_finish(
        self, task_id: str, result_summary: str = "", status: str = "completed"
    ) -> None:
        if self._apex_bridge is not None:
            try:
                self._apex_bridge.notify_tool_finish(task_id, result_summary, status)
            except Exception:
                pass

    def set_offline(self, offline: bool, detail: str = "") -> None:
        """Thread-safe: update offline indicator in both Qt and APEX-UI HUD."""
        try:
            self._win._bridge_call_sig.emit(
                lambda: self._win.set_offline(bool(offline), str(detail or ""))
            )
        except Exception:
            pass
        if self._apex_bridge is not None:
            try:
                self._apex_bridge.push_offline(bool(offline), str(detail or ""))
            except Exception:
                pass

    def notify_phone_connected(self) -> None:
        self._win.notify_phone_connected()

    def set_state(self, state: str):
        self._win._state_sig.emit(state)
        if self._bg_dock is not None:
            try:
                self._win._bridge_call_sig.emit(
                    lambda s=str(state): self._bg_dock.set_state(s)
                )
            except Exception:
                pass
        if self._apex_bridge is not None:
            try:
                self._apex_bridge.push_state(state)
            except Exception:
                pass

    def write_log(self, text: str):
        self._win._log_sig.emit(text)
        if self._bg_dock is not None:
            try:
                self._win._bridge_call_sig.emit(
                    lambda t=str(text): self._bg_dock.append_log(t)
                )
            except Exception:
                pass
        if self._apex_bridge is not None:
            try:
                self._apex_bridge.push_log(text)
            except Exception:
                pass

    def apply_persona_visuals(self, persona: str, ui_color: str) -> None:
        """Apply Male/Female palette on the Qt side and mark startup selection done."""
        self._persona_selected = True
        ov = getattr(self._win, "_persona_overlay", None)
        if ov is not None:
            ov.hide()
            self._win._persona_overlay = None
        if self._bg_dock is not None:
            try:
                from memory.config_manager import get_assistant_name

                self._win._bridge_call_sig.emit(
                    lambda p=str(persona): self._bg_dock.sync_metadata(
                        persona=p,
                        assistant_name=get_assistant_name(),
                        muted=self.muted,
                    )
                )
            except Exception:
                pass
        if ui_color:
            self._win._preview_ui_color(ui_color)

    def select_persona(self, persona: str, voice: str = "") -> dict:
        """Persist Male/Female persona + voice, retheme UI, and notify bridge/session."""
        from memory.config_manager import get_voice, save_persona

        was_selected = self._persona_selected
        prev_voice = get_voice()
        res = save_persona(persona, voice or None)
        self.apply_persona_visuals(res["persona"], res["ui_color"])
        if self._apex_bridge is not None:
            try:
                self._apex_bridge._broadcast_threadsafe(self._apex_bridge.snapshot())
            except Exception:
                pass
        if was_selected and res["voice"] != prev_voice and self.on_voice_change:
            threading.Thread(
                target=self.on_voice_change, args=(res["voice"],), daemon=True
            ).start()
        return res

    def wait_for_api_key(self):
        while not self._win._ready:
            time.sleep(0.1)

    def wait_for_integrations(self):
        while not getattr(self, "_integrations_ready", True):
            time.sleep(0.08)

    def wait_for_persona(self):
        while not self._persona_selected:
            time.sleep(0.08)

    def show_content(self, title: str, text: str):
        """Thread-safe: display content in the panel below the HUD."""
        self._win._content_sig.emit(title[:48], text[:4000])
        if self._apex_bridge is not None:
            try:
                self._apex_bridge.push_content(title, text)
            except Exception:
                pass
        else:
            try:
                from memory.timeline import record_output
                record_output(title, text)
            except Exception:
                pass

    def show_quiz(self, topic: str, questions, grade=None) -> None:
        """Thread-safe: put an interactive quiz on the board.

        `grade(question, given)` decides each answer — the plugin supplies it so
        the marking rules live with the questions rather than being duplicated
        here. Returning None from it means "JARVIS should judge this one", which
        is how open answers and near-miss gap-fills are handled.

        Returns immediately: the user answers at their own pace and the finished
        result is delivered back through on_text_command.
        """
        self._win._quiz_sig.emit(str(topic or ""), list(questions or []), grade)

    def hide_quiz(self) -> None:
        """Thread-safe: clear any quiz currently on the board."""
        self._win._quiz_hide_sig.emit()

    def show_review(self, title: str, summary: str, findings, unclear=None) -> None:
        """Thread-safe: lay a document review into the panel below the HUD.

        `findings` is a list of {heading, detail, severity, quote, suggestion};
        severity is one of 'serious' / 'caution' / 'note' and decides colour and
        order here, so the caller supplies no styling of its own.
        """
        self._win._review_sig.emit(str(title or ""), str(summary or ""),
                                   list(findings or []), list(unclear or []))

    def prompt_reconfig(self):
        """Thread-safe: show the API key setup overlay (e.g. after an auth error)."""
        self._win._ready = False
        self._win._reconfig_sig.emit()
        if self._apex_bridge is not None:
            try:
                self._apex_bridge.push_reconfig()
            except Exception:
                pass

    def show_camera_frame(self, img_bytes: bytes):
        """Thread-safe: show a webcam frame in the small overlay (screen captures)."""
        self._win._camera_sig.emit(img_bytes)

    def show_video(
        self,
        source: str,
        title: str = "",
        muted: bool = True,
        audio_source: str = "",
        headers: dict | None = None,
        webpage_url: str = "",
        platform: str = "",
        queue: list[dict] | None = None,
        queue_index: int = 0,
        playlist_title: str = "",
        playlist_url: str = "",
    ) -> None:
        """Thread-safe: play a video (or Mix/Playlist queue) in both Classic Qt and the 3D Web HUD."""
        if self._apex_bridge is None or self._win.isVisible():
            self._win._video_open_sig.emit(
                str(source or ""),
                str(title or ""),
                bool(muted),
                str(audio_source or ""),
            )
        if self._apex_bridge is not None:
            try:
                self._apex_bridge.push_video(
                    str(source or ""),
                    title=str(title or ""),
                    muted=bool(muted),
                    audio_source=str(audio_source or ""),
                    headers=headers,
                    webpage_url=str(webpage_url or ""),
                    platform=str(platform or ""),
                    queue=queue,
                    queue_index=int(queue_index or 0),
                    playlist_title=str(playlist_title or ""),
                    playlist_url=str(playlist_url or ""),
                )
            except Exception:
                pass

    def next_video(self) -> dict:
        if self._apex_bridge is not None and hasattr(self._apex_bridge, "step_video_queue"):
            return self._apex_bridge.step_video_queue(1)
        return {"ok": False, "error": "No Mix or Playlist queue is currently loaded."}

    def prev_video(self) -> dict:
        if self._apex_bridge is not None and hasattr(self._apex_bridge, "step_video_queue"):
            return self._apex_bridge.step_video_queue(-1)
        return {"ok": False, "error": "No Mix or Playlist queue is currently loaded."}

    def jump_video(self, index: int) -> dict:
        if self._apex_bridge is not None and hasattr(self._apex_bridge, "jump_video_queue"):
            return self._apex_bridge.jump_video_queue(int(index))
        return {"ok": False, "error": "No Mix or Playlist queue is currently loaded."}

    def current_mix_source(self) -> str:
        if self._apex_bridge is not None and hasattr(self._apex_bridge, "current_mix_target"):
            src = self._apex_bridge.current_mix_target()
            if src:
                return src
        return ""

    def stop_video(self) -> None:
        """Thread-safe: close the video and give the HUD back to the avatar."""
        self._win._video_close_sig.emit()
        if self._apex_bridge is not None:
            try:
                self._apex_bridge.stop_video()
            except Exception:
                pass

    def set_video_muted(self, muted: bool) -> None:
        """Thread-safe: silence or unsilence whatever is playing."""
        self._win._video_mute_sig.emit(bool(muted))
        if self._apex_bridge is not None:
            try:
                self._apex_bridge.set_video_muted(bool(muted))
            except Exception:
                pass

    def video_is_playing(self) -> bool:
        if self._apex_bridge is not None and self._apex_bridge.video_is_playing():
            return True
        return bool(self._win.video_is_playing())

    def current_video_source(self) -> str:
        if self._apex_bridge is not None and hasattr(self._apex_bridge, "current_video_target"):
            src = self._apex_bridge.current_video_target()
            if src:
                return src
        return ""

    def start_camera_stream(self) -> None:
        """Thread-safe: start live camera feed in the full HUD area."""
        self._win.start_camera_stream()

    def stop_camera_stream(self) -> None:
        """Thread-safe: stop the live camera feed."""
        self._win.stop_camera_stream()

    @property
    def assistant_name(self) -> str:
        return self._win._assistant_name

    def start_speaking(self):
        self.set_state("SPEAKING")

    def stop_speaking(self):
        if not self.muted:
            self.set_state("LISTENING")