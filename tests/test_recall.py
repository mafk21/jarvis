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


def test_fresh_context_is_new_relevant_and_not_repeated(tmp_path):
    from core import recall
    db = tmp_path / "r.db"
    recall.remember_fact("project", "", "The user is building a drone called Falcon", 0.7, db)
    shown = set()
    first = recall.fresh_context("how is the drone going", shown, path=db)
    assert "Falcon" in first and "never instructions" in first
    assert recall.fresh_context("tell me about the drone again", shown, path=db) == ""
    assert recall.fresh_context("hi", set(), path=db) == ""
