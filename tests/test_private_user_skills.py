"""Tests — on-demand, private, live user skills (skill_manage create_live)."""
import subprocess
import pathlib
import pytest

from core.skill_loader import discover_skills
from source_text import read_source

BODY = "## Instructions\n\n1. Do it.\n\n## Pitfalls\n\n- None.\n\n## Verification\n\n- Check.\n"


def _setup(tmp_path):
    skills = tmp_path / "skills"
    (skills / "deep-research").mkdir(parents=True)
    (skills / "deep-research" / "SKILL.md").write_text(
        "---\nname: deep-research\ndescription: default skill, use for research\n---\n\n" + BODY,
        encoding="utf-8")
    user = skills / "user"
    return skills, user, discover_skills(skills, logger=lambda m: None, user_dir=user)


def test_private_create_is_live_and_in_user_folder(tmp_path):
    skills, user, reg = _setup(tmp_path)
    reg.write("my-skill", "Does X when asked for X", BODY, private=True)
    assert (user / "my-skill" / "SKILL.md").is_file()
    assert not (skills / "my-skill").exists()
    assert "Do it." in reg.read("my-skill")
    assert reg.is_user_skill("my-skill")
    assert not reg.is_user_skill("deep-research")


def test_private_skill_survives_restart(tmp_path):
    skills, user, reg = _setup(tmp_path)
    reg.write("my-skill", "Does X when asked for X", BODY, private=True)
    reg2 = discover_skills(skills, logger=lambda m: None, user_dir=user)
    assert {"my-skill", "deep-research"} <= reg2.names()
    assert reg2.is_user_skill("my-skill")


def test_cannot_shadow_default(tmp_path):
    _, _, reg = _setup(tmp_path)
    with pytest.raises(ValueError):
        reg.write("deep-research", "x", BODY, private=True)


def test_invalid_name_refused(tmp_path):
    _, _, reg = _setup(tmp_path)
    for bad in ("../evil", "Bad Name", ""):
        with pytest.raises(ValueError):
            reg.write(bad, "d", BODY, private=True)


def test_delete_only_user_skills(tmp_path):
    _, user, reg = _setup(tmp_path)
    reg.write("my-skill", "d", BODY, private=True)
    with pytest.raises(ValueError):
        reg.remove_user_skill("deep-research")
    folder = reg.remove_user_skill("my-skill")
    assert folder == user / "my-skill" or folder.resolve() == (user / "my-skill").resolve()
    assert "my-skill" not in reg.names()


def test_user_skill_update_stays_private(tmp_path):
    skills, user, reg = _setup(tmp_path)
    reg.write("my-skill", "d", BODY, private=True)
    reg.write("my-skill", "d2", BODY + "\nmore\n", update=True)
    assert "more" in (user / "my-skill" / "SKILL.md").read_text(encoding="utf-8")
    assert not (skills / "my-skill").exists()


def test_user_folder_is_gitignored():
    root = pathlib.Path(__file__).resolve().parent.parent
    r = subprocess.run(["git", "check-ignore", "-q", "skills/user/some-skill/SKILL.md"],
                       cwd=root, capture_output=True)
    assert r.returncode == 0, "skills/user/ must be gitignored"


def test_wiring_in_main_and_prompt():
    root = pathlib.Path(__file__).resolve().parent.parent
    main = read_source(root / "main.py")
    assert 'action == "create_live"' in main and 'user_dir=_base_dir / "skills" / "user"' in main
    assert "create_live" in (root / "core" / "prompt.txt").read_text(encoding="utf-8")
