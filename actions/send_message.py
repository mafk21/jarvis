import json
import subprocess
import sys
import time
from pathlib import Path

try:
    import pyautogui
    pyautogui.FAILSAFE = True
    pyautogui.PAUSE    = 0.06
    _PYAUTOGUI = True
except Exception:
    _PYAUTOGUI = False

try:
    import pyperclip
    _PYPERCLIP = True
except ImportError:
    _PYPERCLIP = False

def _base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent

def _get_os() -> str:
    from core.platform_info import get_os
    return get_os()


def _require_pyautogui():
    if not _PYAUTOGUI:
        raise RuntimeError("PyAutoGUI not installed. Run: pip install pyautogui")


def _paste_text(text: str) -> None:
    _require_pyautogui()

    os_name = _get_os()
    paste_hotkey = ("command", "v") if os_name == "mac" else ("ctrl", "v")

    if _PYPERCLIP:
        pyperclip.copy(text)
        time.sleep(0.15)
        pyautogui.hotkey(*paste_hotkey)
        time.sleep(0.1)
    else:
        pyautogui.write(text, interval=0.03)


def _clear_and_paste(text: str) -> None:
    _require_pyautogui()
    os_name = _get_os()
    select_all = ("command", "a") if os_name == "mac" else ("ctrl", "a")
    pyautogui.hotkey(*select_all)
    time.sleep(0.1)
    pyautogui.press("delete")
    time.sleep(0.1)
    _paste_text(text)

def _open_app(app_name: str) -> bool:
    try:
        from actions.open_app import _normalize
        from core.os_control import launch_application
        res = launch_application(app_name=app_name, normalized=_normalize(app_name))
        if res.get("ok"):
            time.sleep(0.2)
            return True
    except Exception as e:
        print(f"[SendMessage] launch_application fallback: {e}")

    os_name = _get_os()

    try:
        if os_name == "mac":
            result = subprocess.run(
                ["open", "-a", app_name],
                capture_output=True, text=True, timeout=10,
            )
            if result.returncode != 0:
                result = subprocess.run(
                    ["open", "-a", f"{app_name}.app"],
                    capture_output=True, text=True, timeout=10,
                )
            time.sleep(2.5)
            return result.returncode == 0
        return False
    except Exception as e:
        print(f"[SendMessage] ⚠️ Could not open {app_name}: {e}")
        return False


def _open_browser_url(url: str) -> bool:
    import webbrowser
    try:
        webbrowser.open(url)
        time.sleep(4.0) 
        return True
    except Exception as e:
        print(f"[SendMessage] ⚠️ Could not open browser: {e}")
        return False

def _search_in_app(query: str) -> None:
    _require_pyautogui()
    os_name = _get_os()
    search_hotkey = ("command", "f") if os_name == "mac" else ("ctrl", "f")

    pyautogui.hotkey(*search_hotkey)
    time.sleep(0.25)
    _clear_and_paste(query)
    time.sleep(0.5)

def _desktop_send(app_name: str, receiver: str, message: str) -> str:
    if not _open_app(app_name):
        return f"Could not open {app_name}."

    time.sleep(0.3)
    _search_in_app(receiver)
    pyautogui.press("enter")
    time.sleep(0.45)

    _paste_text(message)
    time.sleep(0.15)
    pyautogui.press("enter")
    time.sleep(0.2)
    return f"Message sent to {receiver} via {app_name}."

_UNVERIFIED = (" (Unverified: sent by simulated keystrokes, so delivery was not confirmed. Do not claim certainty; ask the user to check the chat.)")


def _not_sent(app: str, receiver: str, why: str) -> str:
    return (f"The message to {receiver} was NOT sent on {app}: {why}. "
            f"Tell the user plainly that it was not sent, and why - do not "
            f"say it was sent.")


def _send_whatsapp(receiver: str, message: str) -> str:
    """WhatsApp goes through the verified driver when there is one.

    _desktop_send below is a sequence of keystrokes with sleeps between them:
    it presses Win, types the app name, presses Ctrl+F, types the contact,
    presses Enter twice and reports success — without ever reading back which
    window received any of that. When the machine is a second slower than the
    sleeps assume, the whole sequence lands somewhere else and the user is
    still told the message was sent.

    plugins/_whatsapp_core.py already drives WhatsApp properly for the calling
    plugins: it finds the real window, opens the conversation, checks the
    conversation is the right person's, types, and confirms the box emptied
    before it says "sent". Using it here costs nothing and removes the one
    failure that matters — a message reported as delivered that never left.

    There is no blind fallback any more. If the driver cannot run, the message
    is NOT sent and the user is told why. A message typed into the wrong window
    is worse than a message that waits.
    """
    try:
        from plugins import _whatsapp_core as wa
    except Exception as e:
        print(f"[SendMessage] WhatsApp driver unavailable ({e}) - refusing blind send.")
        return _not_sent("WhatsApp", receiver, f"the WhatsApp driver is unavailable ({e})")

    try:
        transport, why = wa.get()
    except Exception as e:
        print(f"[SendMessage] WhatsApp driver failed to start ({e}) - refusing blind send.")
        return _not_sent("WhatsApp", receiver, f"the WhatsApp driver failed to start ({e})")

    if transport is None:
        print(f"[SendMessage] {why} - refusing blind send.")
        return _not_sent("WhatsApp", receiver, str(why or "no verified WhatsApp transport"))

    sent, failure = transport.send_message_to(receiver, message)
    if sent:
        return f"Message sent to {receiver} via WhatsApp."
    return (f"The message to {receiver} was NOT sent on WhatsApp: {failure}. "
            f"Tell the user plainly that it was not sent, and why - do not "
            f"say it was sent.")

def _send_telegram(receiver: str, message: str) -> str:
    return _desktop_send("Telegram", receiver, message) + _UNVERIFIED

def _send_signal(receiver: str, message: str) -> str:
    return _desktop_send("Signal", receiver, message) + _UNVERIFIED


def _send_discord(receiver: str, message: str) -> str:
    return _desktop_send("Discord", receiver, message) + _UNVERIFIED


def _send_instagram(receiver: str, message: str) -> str:
    from core.social_hub import stage_or_send_social_message

    return stage_or_send_social_message("instagram", receiver, message)


def _send_social_hub(plat: str, receiver: str, message: str) -> str:
    from core.social_hub import stage_or_send_social_message

    return stage_or_send_social_message(plat, receiver, message)


def _send_messenger(receiver: str, message: str) -> str:
    _require_pyautogui()

    if not _open_browser_url("https://www.messenger.com/"):
        return "Could not open Messenger in browser."


    _search_in_app(receiver)
    time.sleep(0.5)
    pyautogui.press("down")
    time.sleep(0.3)
    pyautogui.press("enter")
    time.sleep(1.0)

    _paste_text(message)
    time.sleep(0.2)
    pyautogui.press("enter")
    time.sleep(0.3)

    return f"Message sent to {receiver} via Messenger." + _UNVERIFIED

_PLATFORM_MAP = [
    ({"whatsapp", "wp", "wapp"},              _send_whatsapp),
    ({"telegram", "tg"},                      _send_telegram),
    ({"instagram", "ig", "insta"},            _send_instagram),
    ({"snapchat", "snap"},                    lambda r, m: _send_social_hub("snapchat", r, m)),
    ({"tiktok", "tik tok"},                   lambda r, m: _send_social_hub("tiktok", r, m)),
    ({"twitter", "x"},                        lambda r, m: _send_social_hub("x", r, m)),
    ({"reddit"},                              lambda r, m: _send_social_hub("reddit", r, m)),
    ({"signal"},                               _send_signal),
    ({"discord"},                              _send_discord),
    ({"messenger", "facebook", "fb"},         _send_messenger),
]


def _resolve_platform(platform_str: str):
    key = platform_str.lower().strip()
    for keywords, handler in _PLATFORM_MAP:
        if any(k in key for k in keywords):
            return handler
    return lambda r, m: _desktop_send(platform_str.strip().title(), r, m)


def send_message(
    parameters: dict,
    response=None,
    player=None,
    session_memory=None,
) -> str:
    params       = parameters or {}
    receiver     = params.get("receiver", "").strip()
    message_text = params.get("message_text", "").strip()
    platform     = params.get("platform", "whatsapp").strip()

    if not receiver:
        return "Please specify a recipient."
    if not message_text:
        return "Please specify the message content."

    # Route personal social platforms directly through Socials Hub (no PyAutoGUI required!)
    from core.social_hub import normalize_social_platform
    from memory import accounts

    soc_plat = normalize_social_platform(platform)
    if soc_plat in ("instagram", "snapchat", "tiktok", "x", "reddit") or (
        soc_plat == "whatsapp" and accounts.is_service_connected("whatsapp")
    ):
        return _send_social_hub(soc_plat, receiver, message_text)

    if not _PYAUTOGUI:
        return "PyAutoGUI is not installed — cannot control the desktop."

    preview = message_text[:50] + ("…" if len(message_text) > 50 else "")
    print(f"[SendMessage] 📨 {platform} → {receiver}: {preview}")
    if player:
        player.write_log(f"[msg] {platform} → {receiver}")

    try:
        handler = _resolve_platform(platform)
        result  = handler(receiver, message_text)
    except Exception as e:
        result = f"Could not send message: {e}"

    # "NOT sent" contains "sent". The old test read that as a success and put a
    # tick next to a message that never went.
    lowered = result.lower()
    ok = "sent" in lowered and "not sent" not in lowered
    print(f"[SendMessage] {'✅' if ok else '❌'} {result}")
    if player:
        player.write_log(f"[msg] {result}")

    return result


# ── Tool declaration (auto-discovered by core/action_loader.py) ──────────────
TOOL = {
    "name": "send_message",
    "description": (
        "Sends a text message via WhatsApp, Telegram, or another messaging "
        "platform. Write 'message_text' in the USER'S OWN LANGUAGE, exactly "
        "what they asked to be said. If the result says the message was NOT "
        "sent, repeat that plainly along with the reason it gives — never "
        "tell the user a message was sent unless the result said it was."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "receiver": {
                "type": "STRING",
                "description": "Recipient contact name"
            },
            "message_text": {
                "type": "STRING",
                "description": "The message to send"
            },
            "platform": {
                "type": "STRING",
                "description": "Platform: WhatsApp, Telegram, etc."
            }
        },
        "required": [
            "receiver",
            "message_text",
            "platform"
        ]
    },
    "handler": send_message,
    "safety": {
        "risk": "high",
        "permission": "external_communication",
        "confirmation": "required",
        "side_effect": True,
        "reversible": False,
        "verification": "verified",
        "idempotency": "window",
    },
    "behavior": "NON_BLOCKING",
    "scheduling": "WHEN_IDLE",
}
