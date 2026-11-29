from core.apex_bridge import ApexHudBridge


def test_every_route_points_at_a_real_handler():
    for action, names in ApexHudBridge._ACTION_ROUTES.items():
        assert names, action
        for n in names:
            assert callable(getattr(ApexHudBridge, n)), (action, n)


def test_unknown_and_empty_actions_return_error_dicts():
    b = ApexHudBridge.__new__(ApexHudBridge)
    b._ui = None
    for data in ({"action": "no_such_action"}, {}, {"action": None}):
        out = ApexHudBridge.handle_action(b, data)
        assert out["ok"] is False and "Unknown action" in out["error"]


def test_handler_returning_none_falls_through_to_unknown():
    b = ApexHudBridge.__new__(ApexHudBridge)
    b._ui = None
    # these need a live UI object, so without one they do not apply
    out = ApexHudBridge.handle_action(b, {"action": "toggle_mute"})
    assert out["ok"] is False
