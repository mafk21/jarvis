"""Tuya stub — uses tinytuya if installed."""
def list_devices():
    try:
        import tinytuya  # noqa: F401
        # Real discovery needs local keys — stub returns hint
        return "tinytuya installed — run tinytuya wizard to link devices, then use smart_home_control service=tuya action=list"
    except ImportError:
        return "tinytuya not installed — pip install tinytuya to enable Tuya control"

def control(device_id: str, command: str, value: str = ""):
    try:
        import tinytuya  # noqa: F401
        return (f"NOT sent: Tuya control of {device_id} is not implemented yet (command {command!r} was not issued). "
                "Do not tell the user the device changed.")
    except Exception as e:
        return f"NOT sent: Tuya not configured: {e}"
