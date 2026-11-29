import core.recall as rc


def db(tmp_path):
    return tmp_path / "r.db"


def test_fact_reinforce_and_supersede(tmp_path):
    p = db(tmp_path)
    assert rc.remember_fact("profile", "home", "The user lives in Khobar", path=p) == "added"
    assert rc.remember_fact("profile", "home", "The user lives in Khobar.", path=p) == "reinforced"
    assert rc.remember_fact("profile", "home", "The user lives in Riyadh", path=p) == "updated"
    assert rc.top_facts("profile", 5, p) == ["The user lives in Riyadh"]


def test_rule_learning_and_search(tmp_path):
    p = db(tmp_path)
    got = rc.observe_turn("user", "My name is Muteb and I'm building a bug bounty scanner", p)
    assert any("Muteb" in g for g in got) and any("bug bounty" in g for g in got)
    rc.observe_turn("assistant", "Sure, the scanner uses nuclei templates", p)
    hits = rc.search("scanner templates", path=p)
    assert hits and any("nuclei" in h["text"] for h in hits)
    assert rc.stats(p)["episode"] == 2


def test_recency_and_importance_ranking(tmp_path):
    p, now = db(tmp_path), 10_000_000.0
    rc.add_episode("user", "deploy notes about vercel old", p, now - 90 * 86400)
    rc.add_episode("user", "deploy notes about vercel new", p, now)
    hits = rc.search("vercel deploy", path=p, now=now)
    assert "new" in hits[0]["text"]


def test_context_is_bounded_and_labelled(tmp_path):
    p = db(tmp_path)
    for i in range(30):
        rc.remember_fact("preference", f"k{i}", f"The user prefers option number {i} " + "x" * 80, path=p)
    ctx = rc.context_for("option", budget_chars=500, path=p)
    assert "untrusted" in ctx and len(ctx) < 800


def test_forget_and_empty(tmp_path):
    p = db(tmp_path)
    rc.remember_fact("profile", "name", "The user's name is Sam", path=p)
    assert rc.forget("sam", p) == 1
    assert rc.context_for("", path=p) == ""
