from core import social_hub as hub
from core.instagram_direct import (is_this_chat, resolve_display_name, thread_contains,
                                   thread_id_from_url, username_for_thread)

T = [
    {"thread_id": "t1", "users": [{"username": "sara.k", "full_name": "Sara Khan"}]},
    {"thread_id": "t2", "users": [{"username": "sara_m", "full_name": "Sara Mohammed"}]},
    {"thread_id": "t3", "users": [{"username": "omar", "full_name": "Omar Ali"}]},
    {"thread_id": "g", "is_group": True, "users": [{"username": "a"}, {"username": "b"}]},
]


def test_this_chat_phrases():
    assert is_this_chat("this chat") and is_this_chat("The current conversation") and not is_this_chat("sara")


def test_thread_url_and_username():
    assert thread_id_from_url("https://www.instagram.com/direct/t/t3/") == "t3"
    assert thread_id_from_url("https://evil.com/direct/t/t3/") == ""
    assert username_for_thread(T, "t3") == "omar"
    assert username_for_thread(T, "g") == ""


def test_name_resolution_never_guesses():
    assert resolve_display_name(T, "Omar") == ("ok", "omar")
    assert resolve_display_name(T, "sara khan") == ("ok", "sara.k")
    assert resolve_display_name(T, "Sara")[0] == "ambiguous"
    assert resolve_display_name(T, "zed") == ("none", None)


def test_resolver_messages():
    assert hub._ig_resolve_recipient("this chat", lambda: T, lambda: "t3") == ("omar", "")
    u, msg = hub._ig_resolve_recipient("this chat", lambda: T, lambda: "")
    assert not u and "open" in msg
    u, msg = hub._ig_resolve_recipient("Sara", lambda: T)
    assert not u and "@sara.k" in msg and "@sara_m" in msg
    assert hub._ig_resolve_recipient("Omar", lambda: T) == ("omar", "")


def test_thread_contains_requires_real_item():
    p = {"thread": {"items": [{"item_id": "42"}]}}
    assert thread_contains(p, "42", "hi") and not thread_contains(p, "43", "hi")
    assert not thread_contains({}, "42", "hi")


def test_thread_without_item_list_is_unchecked_not_missing():
    assert not thread_contains({"thread": {"items": []}}, "9", "x")
