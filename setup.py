"""
JARVIS — one-time setup.

Installs the Python dependencies for THIS operating system only: the OS-specific
packages in requirements.txt carry `sys_platform` markers, so a macOS or Linux
user never pulls Windows-only libraries (and vice-versa). Use --with-browsers
to preinstall the optional Chromium and Firefox builds for browser automation.

The optional local wake word is still enabled from the app, and the HUD ships
prebuilt. Neither requires the Playwright browser downloads.
"""
import argparse
import platform
import subprocess
import sys
from pathlib import Path

from install_jarvis import install_playwright_browsers

OS = platform.system()  # "Windows" | "Darwin" | "Linux"
HERE = Path(__file__).resolve().parent

MIN_PY = (3, 11)        # hard floor: below this the syntax used here won't parse
MAX_PY = (3, 12)        # tested line with wheels for the complete dependency set


def _run(label: str, args: list[str]) -> None:
    print(f"\n▶ {label}")
    subprocess.run(args, check=True)


def _check_python() -> None:
    """Fail immediately and clearly rather than deep inside a pip resolver.

    A wrong interpreter is the single most common way this install goes sideways,
    and the error it produces on its own names a wheel, not the real problem.
    """
    v = sys.version_info[:2]
    if v > MAX_PY:
        print(
            f"\n❌ Python {v[0]}.{v[1]} detected, but JARVIS currently supports "
            f"Python {MIN_PY[0]}.{MIN_PY[1]}–{MAX_PY[0]}.{MAX_PY[1]}."
        )
        print(
            "   New Python releases often arrive before native dependency wheels "
            "(for example PyYAML on Windows)."
        )
        if OS == "Windows":
            print("   Install Python 3.12, then run:")
            print("     py -3.12 setup.py")
            print("     py -3.12 main.py")
        else:
            print("   Install Python 3.12, then run:")
            print("     python3.12 setup.py")
            print("     python3.12 main.py")
        print("   Microsoft C++ Build Tools are not required when using Python 3.12.")
        sys.exit(1)
    if v < MIN_PY:
        print(f"\n❌ Python {v[0]}.{v[1]} detected — JARVIS needs at "
              f"least Python {MIN_PY[0]}.{MIN_PY[1]}.")
        print("   Install a supported version and run setup with it, e.g.:")
        print(f"     py -{MIN_PY[0]}.{MIN_PY[1]} setup.py        (Windows)")
        print(f"     python{MIN_PY[0]}.{MIN_PY[1]} setup.py      (macOS / Linux)")
        sys.exit(1)


def _check_assets() -> None:
    """The avatar's face is a shipped file; a truncated clone should say so."""
    face = HERE / "core" / "face_model.obj"
    if not face.exists() or face.stat().st_size < 4096:
        print(
            "\n⚠️  core/face_model.obj is missing or truncated — the avatar will "
            "fall back to the plain glowing core.\n"
            "    Re-clone the repository, or fetch that one file again."
        )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Install JARVIS Python dependencies")
    parser.add_argument(
        "--with-browsers", action="store_true",
        help="also preinstall Playwright Chromium and Firefox for browser automation",
    )
    args = parser.parse_args(argv)
    print(f"⚙  JARVIS setup — detected OS: {OS or 'unknown'}, "
          f"Python {sys.version_info[0]}.{sys.version_info[1]}")
    _check_python()

    # requirements.txt filters OS-specific extras by itself via pip markers.
    _run("Installing Python dependencies (OS-specific extras auto-filtered)…",
         [sys.executable, "-m", "pip", "install", "-r", str(HERE / "requirements.txt")])

    if args.with_browsers:
        if not install_playwright_browsers(sys.executable):
            raise SystemExit(1)
    else:
        print("    Skipped optional Playwright browser downloads. Add --with-browsers to preinstall them.")

    _check_assets()

    # ── OS-specific post-install notes ────────────────────────────────────────
    if OS == "Windows":
        try:
            import win32com.client  # noqa: F401
        except ImportError:
            postinstall = Path(sys.executable).parent / "Scripts" / "pywin32_postinstall.py"
            print(
                "\n⚠️  pywin32 did not register correctly — desktop-shortcut "
                "creation will use a slower fallback. To fix it, run:\n"
                f'    "{sys.executable}" -m pip install --force-reinstall pywin32\n'
                f'    "{sys.executable}" "{postinstall}" -install'
            )
    elif OS == "Linux":
        print(
            "\nℹ️  Linux note — a few voice-controlled OS actions shell out to "
            "native tools. Install the ones you'll use via your package manager:\n"
            "    • volume      → pulseaudio-utils   (pactl)\n"
            "    • brightness  → brightnessctl\n"
            "    • reminders   → systemd (systemd-run) or 'at'\n"
            "    • open URLs   → xdg-utils          (xdg-open)"
        )
    elif OS == "Darwin":
        print(
            "\nℹ️  macOS note — volume, brightness and reminders use the built-in "
            "'osascript' / LaunchAgents, so no extra tools are required.\n"
            "    For Safari automation only: python -m playwright install webkit"
        )

    print("\n✅ Setup complete!")
    print("   1) Launch it:  python main.py")
    print("   2) Paste your free Gemini API key when the setup screen appears.")
    print("   3) (Optional) Enable 'Hey Jarvis' from ⚙ → WAKE WORD.")


if __name__ == "__main__":
    main()
