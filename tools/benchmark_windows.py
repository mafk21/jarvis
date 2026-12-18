"""Measure native Windows Jarvis on a fresh VM only; no live providers or microphone."""
from __future__ import annotations

import json
import os
from pathlib import Path
import platform
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, build_opener

import psutil

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
MIB = 2**20


def disk_bytes(root, exclude=()):
    seen = set()
    total = 0
    for folder, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in exclude]
        for name in files:
            path = Path(folder) / name
            if not path.is_symlink():
                info = path.stat()
                key = (info.st_dev, info.st_ino)
                if not info.st_ino or key not in seen:
                    total += info.st_size
                    seen.add(key)
    return total


def disk(label, root=ROOT):
    report(label, logical_disk_bytes={
        'checkout_without_git': disk_bytes(root, exclude=('.git', '__pycache__')),
        'venv_excluding_system_python': disk_bytes(sys.prefix),
        'playwright_browsers': disk_bytes(os.environ['PLAYWRIGHT_BROWSERS_PATH']),
        'whisper_cache': disk_bytes(os.environ['HF_HOME']),
    })


def report(status, **details):
    print(json.dumps({'status': status, **details}, sort_keys=True), flush=True)


def hud_windows(pids):
    import win32gui
    import win32process

    windows = []

    def check(hwnd, _):
        pid = win32process.GetWindowThreadProcessId(hwnd)[1]
        if pid in pids and win32gui.GetClassName(hwnd).startswith('Chrome_WidgetWin'):
            title = win32gui.GetWindowText(hwnd).lower()
            if title in ('jarvis', 'friday') or title.startswith(('jarvis —', 'jarvis -', 'friday —')):
                windows.append(hwnd)
        return True

    win32gui.EnumWindows(check, None)
    return windows


def browser_state(pids):
    import win32gui

    states = [(win32gui.IsWindowVisible(hwnd), win32gui.IsIconic(hwnd)) for hwnd in hud_windows(pids)]
    return any(v and not i for v, i in states), any(i for _, i in states)


def restore_window(pids):
    import win32con
    import win32gui

    for hwnd in hud_windows(pids):
        if win32gui.IsIconic(hwnd):
            win32gui.PostMessage(hwnd, win32con.WM_SYSCOMMAND, win32con.SC_RESTORE, 0)
            return True
    return False


HUD_STATE_JS = """(() => {
  const label = document.querySelector('[title^="Active 3D volumetric GPU particle count"]');
  const match = /^(\\d+)K 3D$/.exec(label?.textContent?.trim() || '');
  const canvases = document.querySelectorAll('canvas');
  return { visible: document.visibilityState === 'visible', avatar_label_k: match ? Number(match[1]) : null,
    canvases: canvases.length, nonempty_canvas: Array.from(canvases).some(c => c.width > 0 && c.height > 0) };
})()"""
LOOPBACK_OPENER = build_opener(ProxyHandler({}))


def hud_probe(portfile):
    # The isolated runner profile writes the devtools port; never connect to an
    # external host or print target URLs, page text, CDP payloads or commands.
    from websockets.exceptions import WebSocketException
    from websockets.sync.client import connect

    try:
        port = int(portfile.read_text().splitlines()[0])
        if not 0 < port < 65536:
            return None
        with LOOPBACK_OPENER.open(f'http://127.0.0.1:{port}/json/list', timeout=0.6) as req:
            for target in json.load(req):
                if target.get('type') != 'page':
                    continue
                page = urlsplit(target.get('url', ''))
                if page.scheme != 'http' or page.hostname != '127.0.0.1' or page.path != '/':
                    continue
                addr = urlsplit(target.get('webSocketDebuggerUrl', ''))
                if (addr.scheme != 'ws' or addr.hostname != '127.0.0.1' or addr.port != port
                        or addr.username or addr.password
                        or not re.fullmatch(r'/devtools/page/[a-fA-F0-9-]+', addr.path)):
                    continue
                with connect(f'ws://127.0.0.1:{port}{addr.path}', open_timeout=0.6, close_timeout=0.2) as ws:
                    ws.send(json.dumps({'id': 1, 'method': 'Runtime.evaluate',
                                       'params': {'expression': HUD_STATE_JS, 'returnByValue': True}}))
                    result = json.loads(ws.recv(timeout=0.6)).get('result', {}).get('result', {}).get('value')
                    return result if isinstance(result, dict) else None
    except (OSError, ValueError, IndexError, WebSocketException):
        return None
    return None


def process_bucket(proc, root):
    if proc == root:
        return 'python_root'
    name = proc.name().lower()
    if name in ('msedge.exe', 'chrome.exe', 'brave.exe', 'chromium.exe'):
        kind = next((arg[7:] for arg in proc.cmdline() if arg.startswith('--type=')), '')
        return {'renderer': 'browser_renderer', 'gpu-process': 'browser_gpu'}.get(kind, 'browser_other')
    if 'crashpad' in name:
        return 'browser_other'
    return 'other_helper'


def app(mode, window_state_path):
    import asyncio
    from contextlib import asynccontextmanager
    import threading
    from types import SimpleNamespace

    def audit(event, args):
        if event in ('socket.connect', 'socket.getaddrinfo'):
            addr = args[1] if event == 'socket.connect' else args[0]
            host = addr[0] if isinstance(addr, tuple) else addr
            if isinstance(host, str) and host not in ('localhost', '127.0.0.1', '::1'):
                raise OSError('Python network access is restricted to loopback during benchmark')

    sys.addaudithook(audit)
    import httpx
    import numpy as np
    from PyQt6.QtCore import QTimer
    import main
    from core import local_speech_live as local
    from core.live_local_speech import LocalSpeech
    from memory import config_manager as cfg

    def mark(event):
        print(f'BENCH|{event}', flush=True)

    connected, speech_go, speech_done = (threading.Event() for _ in range(3))
    # Use the normal app-mode flags and clean isolated profile, adding only
    # loopback diagnostic access for the outside observer on this disposable VM.
    from core import apex_bridge as apex

    def launch_instrumented(url):
        exe = apex._find_chromium_app_binary()
        if not exe:
            return False
        profile = cfg.CONFIG_DIR / 'apex_hud_profile'
        profile.mkdir(parents=True, exist_ok=True)
        popen = getattr(subprocess, '_OrigPopen', subprocess.Popen)
        popen([exe, f'--app={url}', '--new-window', '--window-size=1440,920',
               f'--user-data-dir={profile}', '--no-first-run', '--no-default-browser-check',
               '--remote-debugging-address=127.0.0.1', '--remote-debugging-port=0'],
              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True

    apex.launch_app_window = launch_instrumented
    main.update_manager.start_startup_check = lambda **_: None
    main.get_brief_enabled = lambda: False
    main.start_webhook = lambda: 'disabled for benchmark'
    cfg.is_configured = lambda: True
    cfg.get_provider = lambda: 'anthropic' if mode == 'claude' else 'gemini'
    persona = os.environ.get('JARVIS_BENCH_PERSONA', 'male')
    cfg.get_persona = lambda: persona
    main.get_persona = cfg.get_persona
    import ui
    ui.get_persona = cfg.get_persona
    main._resolve_live_engine = lambda **_: cfg.get_provider()
    for method in ('wait_for_api_key', 'wait_for_integrations', 'wait_for_persona'):
        setattr(main.JarvisUI, method, lambda self: None)

    async def fake_mic(self):
        # Keep the app's send/receive and UI path; the real device is replaced.
        connected.set()
        if mode == 'claude':
            while not speech_go.is_set():
                await asyncio.sleep(0.05)
            # SAPI generates a fixed, non-user test phrase before timing.
            pcm = self.session.benchmark_pcm
            mark('voice')
            for i in range(0, len(pcm), 2048):
                await self.out_queue.put({'data': pcm[i:i+2048], 'mime_type': 'audio/pcm;rate=16000'})
                await asyncio.sleep(0.064)
            for _ in range(12):
                await self.out_queue.put({'data': bytes(2048), 'mime_type': 'audio/pcm;rate=16000'})
                await asyncio.sleep(0.064)
        await asyncio.Future()

    async def fake_speakers(self):
        while True:
            chunk = await self.audio_in_queue.get()
            if not isinstance(chunk, bytes):
                continue
            await asyncio.sleep(len(chunk) / 48000)
            if mode == 'claude':
                self.session.note_playback(len(chunk))
                if self.session._pending_history is None and self.session._history:
                    speech_done.set()

    main.JarvisLive._listen_audio = fake_mic
    main.JarvisLive._play_audio = fake_speakers

    class FakeGemini:
        async def receive(self):
            await asyncio.Future()
            yield

    @asynccontextmanager
    async def gemini_connect(**_):
        yield FakeGemini()

    main.genai.Client = lambda **_: SimpleNamespace(
        aio=SimpleNamespace(live=SimpleNamespace(connect=gemini_connect)))

    @asynccontextmanager
    async def claude_connect(*, live_config):
        def reply(req):
            payload = {'content': [{'type': 'text', 'text': 'Your example reminder is ready.'}]}
            return httpx.Response(200, json=payload)

        transport = httpx.MockTransport(reply)
        async with httpx.AsyncClient(transport=transport) as client:
            session = local.LocalSpeechLiveSession(
                provider='anthropic', client=client, api_key='mock-only',
                model='mock', instructions='', tool_decls=[])
            await session.start()
            sound = await asyncio.to_thread(LocalSpeech.synthesize, 'Jarvis, set a reminder for tomorrow morning.')
            samples = np.frombuffer(sound, dtype='<i2')
            if not samples.size:
                raise RuntimeError('No synthetic speech generated')
            positions = np.arange(round(samples.size * 2 / 3)) * 1.5
            session.benchmark_pcm = np.interp(positions, np.arange(samples.size), samples).astype('<i2').tobytes()
            mark(f'input_seconds={len(session.benchmark_pcm)/32000:.2f}')
            try:
                yield session
            finally:
                await session.close()

    local.connect_anthropic_live = claude_connect

    original_init = main.JarvisUI.__init__

    def init_ui(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        start = time.monotonic()
        state = 'wait_open'
        since = start

        def change(new):
            nonlocal state, since
            state, since = new, time.monotonic()

        def tick():
            now = time.monotonic()
            bridge = self._apex_bridge
            if now - start > 175:
                mark('invalid_timeout_' + state)
                self._app.exit(1)
                timer.stop()
                return
            if not bridge:
                mark('invalid_no_apex_bridge')
                self._app.exit(1)
                timer.stop()
                return
            # The external monitor checks HWND state; its CPU is outside the app tree.
            try:
                window = json.loads(Path(window_state_path).read_text())
                visible, minimized = window['window']
                surface = window.get('surface') or {}
            except (OSError, ValueError):
                return
            if state == 'wait_open' and connected.is_set() and bridge._had_ws_client and bridge._clients and visible:
                change('settle_open')
            elif state == 'settle_open' and now - since > 9:
                if visible and bridge._clients and surface.get('visible') and surface.get('avatar_label_k'):
                    mark('idle_open')
                    change('idle_open')
                else:
                    change('wait_open')
            elif state in ('idle_open', 'voice') and (not visible or not bridge._clients):
                mark('invalid_hud_lost_during_' + state)
                self._app.exit(1)
                timer.stop()
            elif state == 'idle_open' and now - since > 20:
                if mode == 'claude':
                    change('voice')
                    speech_go.set()
                else:
                    mark('transition')
                    change('wait_hidden')
                    self.enter_background_mode()
            elif state == 'voice' and speech_done.is_set():
                mark('transition')
                change('wait_hidden')
                self.enter_background_mode()
            elif state == 'wait_hidden' and not visible and minimized and self._bg_dock and self._bg_dock.isVisible():
                change('settle_hidden')
            elif state == 'settle_hidden' and now - since > 5:
                if not visible and minimized and self._bg_dock and self._bg_dock.isVisible():
                    mark('idle_hidden')
                    change('idle_hidden')
                else:
                    change('wait_hidden')
            elif state == 'idle_hidden' and (visible or not minimized or not self._bg_dock.isVisible()):
                mark('invalid_background_state_lost')
                self._app.exit(1)
                timer.stop()
            elif state == 'idle_hidden' and now - since > 20:
                mark('restore_request')
                change('wait_restore')
                self.exit_background_mode()
            elif state == 'wait_restore' and visible and not minimized and bridge._clients and (
                surface.get('visible') and surface.get('avatar_label_k') and surface.get('nonempty_canvas')
            ):
                mark('hud_present_after_restore')
                change('settle_restored')
            elif state == 'settle_restored' and now - since > 4:
                if visible and not minimized and bridge._clients and surface.get('nonempty_canvas'):
                    mark('idle_restored')
                    change('idle_restored')
                else:
                    mark('invalid_restore')
                    self._app.exit(1)
                    timer.stop()
            elif state == 'idle_restored' and now - since > 8:
                mark('complete')
                timer.stop()
                self._app.quit()

        timer = QTimer(self._win)
        timer.timeout.connect(tick)
        timer.start(200)

    main.JarvisUI.__init__ = init_ui
    sys.argv = [sys.argv[0], '--skip-integrations']
    main.main()


def phase_report(mode, phase, rows, trial):
    if not rows:
        return
    seconds = sum(row[0] for row in rows)
    buckets = ('python_root', 'browser_renderer', 'browser_gpu', 'browser_other', 'other_helper')
    group_mib = {k: round(statistics.median(row[5].get(k, 0) for row in rows)/MIB, 1) for k in buckets}
    hud = [row[6] for row in rows if row[6] is not None]
    report('phase', **trial, mode=mode, phase=phase, seconds=round(seconds, 2), samples=len(rows),
           processes_median=statistics.median(row[4] for row in rows),
           private_resident_groups_median_MiB=group_mib,
           hud_samples=len(hud),
           avatar_label_k_values=sorted({h['avatar_label_k'] for h in hud if isinstance(h.get('avatar_label_k'), int)}),
           hud_canvas_counts=sorted({h['canvases'] for h in hud if isinstance(h.get('canvases'), int)}),
           hud_visible_samples=sum(h.get('visible') is True for h in hud),
           private_resident_median_MiB=round(statistics.median(row[3] for row in rows)/MIB, 1),
           private_resident_sampled_peak_MiB=round(max(row[3] for row in rows)/MIB, 1),
           summed_working_set_median_MiB=round(statistics.median(row[2] for row in rows)/MIB, 1),
           cpu_average_percent_of_one_logical_core=round(100*sum(row[1] for row in rows)/seconds, 1))


def measure(mode, *, root=ROOT, build="single", repetition=1, persona="male"):
    trial = dict(build=build, repetition=repetition, persona=persona)
    # Keep child output local and emit only benchmark event labels and numeric stats.
    env = {k: v for k, v in os.environ.items() if not any(
        word in k.upper() for word in ('TOKEN', 'SECRET', 'API_KEY', 'PASSWORD'))}
    env.update(JARVIS_HUD_NO_LAUNCH='0', JARVIS_CLASSIC_UI='0',
               JARVIS_SKIP_PERSONA_PROMPT='1', JARVIS_SPEECH_LANGUAGE='en',
               HF_HUB_OFFLINE='1', PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1',
               JARVIS_BENCH_PERSONA=persona)
    env.pop('QT_QPA_PLATFORM', None)
    # Jarvis writes config/profile beside its source. Give each mode an independent copy.
    with tempfile.TemporaryDirectory(prefix='jarvis-benchmark-') as work:
        checkout = Path(work) / 'jarvis'
        shutil.copytree(root, checkout, ignore=shutil.ignore_patterns('.git', '__pycache__'))
        shutil.copyfile(__file__, checkout/'tools'/'benchmark_windows.py')
        logfile = Path(work) / 'child.log'
        statefile = Path(work) / 'window.json'
        last_window_state = None
        next_window_poll = next_probe = 0.0
        surface = None
        restore_started = None
        restore_sent = False
        portfile = checkout/'config'/'apex_hud_profile'/'DevToolsActivePort'
        with logfile.open('wb') as output, logfile.open('rb') as incoming:
            command = [sys.executable, '-u', str(checkout/'tools'/'benchmark_windows.py'),
                       'app', mode, str(statefile)]
            child = subprocess.Popen(command, cwd=checkout, stdout=output, stderr=subprocess.STDOUT, env=env)
            root = psutil.Process(child.pid)
            known = {root}
            samples = {}
            partial = b''
            phase = ''
            completed = False
            prev = {}
            buckets = {}
            start = last = time.monotonic()
            while time.monotonic() - start < 190:
                now = time.monotonic()
                old_phase = phase
                lines = (partial + incoming.read()).split(b'\n')
                partial = lines.pop()
                for line in lines:
                    if line.startswith(b'BENCH|'):
                        event = line.decode('ascii', 'replace').strip().split('|', 1)[1]
                        report('event', **trial, mode=mode, milestone=event)
                        if event in ('idle_open', 'idle_hidden', 'voice', 'transition', 'idle_restored', 'restore_request'):
                            phase = event
                        if event == 'restore_request':
                            restore_started = now
                        if event == 'hud_present_after_restore' and restore_started is not None:
                            report('restore', **trial, mode=mode, restore_to_hud_present_ms=round(1000*(now-restore_started)))
                        if event == 'complete':
                            completed = True
                        if event == 'complete' or event.startswith('invalid_'):
                            break
                if completed or event_invalid(lines) or child.poll() is not None:
                    break
                counts = {}
                group = {}
                rss = uss = cpu = 0
                try:
                    processes = [root, *root.children(recursive=True)]
                except psutil.Error:
                    break
                known.update(processes)
                pids = {proc.pid for proc in processes if proc != root}
                if now >= next_probe:
                    next_probe = now + 1.0
                    surface = hud_probe(portfile)
                if now >= next_window_poll:
                    next_window_poll = now + 0.5
                    try:
                        if restore_started is not None and not restore_sent:
                            restore_sent = restore_window(pids)
                        state = {'window': browser_state(pids), 'surface': surface}
                        if state != last_window_state:
                            statefile.write_text(json.dumps(state))
                            last_window_state = state
                    except OSError:
                        pass
                for proc in processes:
                    try:
                        with proc.oneshot():
                            timer = proc.cpu_times()
                            memory = proc.memory_full_info()
                            counts[proc] = timer.user + timer.system
                            cpu += max(0, counts[proc] - prev.get(proc, counts[proc]))
                            rss += memory.rss
                            uss += memory.uss
                            if proc not in buckets:
                                try:
                                    buckets[proc] = process_bucket(proc, root)
                                except psutil.Error:
                                    buckets[proc] = 'other_helper'
                            kind = buckets[proc]
                            group[kind] = group.get(kind, 0) + memory.uss
                    except psutil.Error:
                        pass
                if phase in ('idle_open', 'idle_hidden', 'voice', 'idle_restored') and phase == old_phase and counts:
                    samples.setdefault(phase, []).append((now-last, cpu, rss, uss, len(counts), group, surface))
                prev, last = counts, now
                time.sleep(0.15)
            for proc in sorted(known, key=lambda p: p == root):
                try:
                    proc.kill()
                except psutil.Error:
                    pass
            psutil.wait_procs(list(known), timeout=10)
            if not completed:
                # Don't publish partial phase metrics as if GUI/voice verification passed.
                report('incomplete', **trial, mode=mode, last_phase=phase or 'startup')
                return False
            for name, rows in samples.items():
                phase_report(mode, name, rows, trial)
            return bool(samples.get('idle_open') and samples.get('idle_hidden') and samples.get('idle_restored') and
                        any(row[6] is not None for row in samples['idle_hidden']) and
                        (mode != 'claude' or samples.get('voice')))


def event_invalid(lines):
    return any(line.startswith(b'BENCH|invalid_') for line in lines)



def command(label, cwd, args, env=None):
    completed = subprocess.run([sys.executable, *args], cwd=cwd, env=env,
                               stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    report('setup_step', step=label, ok=completed.returncode == 0)
    return completed.returncode == 0


def compare(baseline, old_candidate):
    if any((root/'requirements.txt').read_bytes() != (ROOT/'requirements.txt').read_bytes()
           for root in (baseline, old_candidate)):
        raise SystemExit('Cannot compare different core dependencies.')
    work = Path(os.environ['RUNNER_TEMP']) / 'jarvis-benchmark-data'
    work.mkdir(exist_ok=False)
    os.environ.update(HF_HOME=str(work/'whisper'), HF_HUB_DISABLE_XET='1',
                      PLAYWRIGHT_BROWSERS_PATH=str(work/'no-automation-browsers'),
                      PYTHONDONTWRITEBYTECODE='1', PYTHONUTF8='1',
                      PIP_NO_CACHE_DIR='1', PIP_DISABLE_PIP_VERSION_CHECK='1')
    if not command('install_local_speech', ROOT, ['-m', 'pip', 'install', 'faster-whisper==1.2.1']):
        return False
    if not command('prepare_local_speech', ROOT, ['-c', 'from core.live_local_speech import _load_model; _load_model()']):
        return False
    builds = [('baseline', baseline), ('pr157', old_candidate), ('candidate', ROOT)]
    blocks = [('gemini', 'male'), ('claude', 'female'), ('gemini', 'female'), ('claude', 'male')]
    ok = True
    for rep, (mode, persona) in enumerate(blocks):
        order = builds[rep % 3:] + builds[:rep % 3]
        if rep == 3:
            order.reverse()
        for build, root in order:
            ok = measure(mode, root=root, build=build, repetition=rep+1, persona=persona) and ok
    return ok


if __name__ == '__main__':
    if platform.system() != 'Windows' or platform.machine().upper() != 'AMD64':
        raise SystemExit('This draft requires real x64 Windows, not Wine or Linux.')
    if len(sys.argv) > 1 and sys.argv[1] == 'disk':
        disk(sys.argv[2])
    elif len(sys.argv) > 1 and sys.argv[1] == 'app':
        app(sys.argv[2], sys.argv[3])
    else:
        report('machine', platform=platform.platform(), cpu=os.environ.get('PROCESSOR_IDENTIFIER'),
               runner_image=os.environ.get('ImageVersion'), python=platform.python_version(),
               logical_cores=psutil.cpu_count(), os_ram_MiB=round(psutil.virtual_memory().total / MIB))
        if len(sys.argv) == 4 and sys.argv[1] == 'compare':
            raise SystemExit(0 if compare(Path(sys.argv[2]).resolve(), Path(sys.argv[3]).resolve()) else 1)
        modes = sys.argv[1:] or ['gemini', 'claude']
        if any(mode not in ('gemini', 'claude') for mode in modes):
            raise SystemExit('Select gemini or claude.')
        result = [measure(mode) for mode in modes]
        raise SystemExit(0 if all(result) else 1)
