"""Default installers retain Playwright bindings without downloading browsers."""
from pathlib import Path
import subprocess
import sys

import pytest

import install_jarvis
import setup


@pytest.mark.parametrize('argv, expected_downloads', [([], 0), (['--with-browsers'], 1)])
def test_setup_browser_download_is_opt_in(monkeypatch, argv, expected_downloads):
    calls = []
    downloads = []
    monkeypatch.setattr(setup, 'OS', 'Linux')
    monkeypatch.setattr(setup, '_run', lambda _label, cmd: calls.append(cmd))
    monkeypatch.setattr(setup, 'install_playwright_browsers', lambda python: downloads.append(python) or True)
    setup.main(argv)
    assert len(calls) == 1
    assert calls[0][:5] == [sys.executable, '-m', 'pip', 'install', '-r']
    assert downloads == [sys.executable] * expected_downloads


@pytest.mark.parametrize('flag', [[], ['--with-browsers']])
def test_native_installer_uses_venv_for_opt_in(monkeypatch, flag):
    python = Path('/example/.venv/bin/python3')
    calls = []
    monkeypatch.setattr(install_jarvis, 'check_environment', lambda: {'python_ok': True})
    monkeypatch.setattr(install_jarvis, 'ensure_venv_and_deps', lambda: python)
    monkeypatch.setattr(install_jarvis, 'write_native_launchers', lambda _: [])
    monkeypatch.setattr(install_jarvis, 'install_playwright_browsers', lambda p: calls.append(p) or True)
    assert install_jarvis.main(['--install', *flag]) == 0
    assert calls == ([python] if flag else [])


@pytest.mark.parametrize('failed', [False, True])
def test_full_browser_pack_and_download_error(monkeypatch, capsys, failed):
    calls = []
    def run(args, *, check):
        calls.append(args)
        assert check
        if failed:
            raise subprocess.CalledProcessError(1, args)
    monkeypatch.setattr(install_jarvis.subprocess, 'run', run)
    assert install_jarvis.install_playwright_browsers('python') is not failed
    assert calls == [['python', '-m', 'playwright', 'install', 'chromium', 'firefox']]
    if failed:
        assert 'JARVIS can still launch' in capsys.readouterr().err
