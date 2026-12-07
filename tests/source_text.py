"""Read main.py / ui.py source together with the modules split out of them.

Several tests assert that a piece of wiring still exists in the source. After
main.py and ui.py were split into smaller modules, that wiring lives in the
split modules, so these tests read the whole group.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_PARTS = {
    "main.py": ["core/live_common.py", "core/live_declarations.py", "core/live_interaction.py",
                "core/live_tools.py", "core/live_audio.py", "core/live_background.py"],
    "ui.py": sorted(str(p.relative_to(ROOT)).replace("\\", "/")
                    for p in (ROOT / "core" / "ui_parts").glob("*.py")),
}


def read_source(path) -> str:
    """Text of main.py or ui.py plus the modules split out of it."""
    path = Path(path)
    text = path.read_text(encoding="utf-8")
    for extra in _PARTS.get(path.name, []):
        text += "\n" + (ROOT / extra).read_text(encoding="utf-8")
    return text
