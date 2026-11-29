from core import swallow


def test_note_records_once_and_never_raises(capsys):
    swallow.reset()
    for _ in range(3):
        try:
            raise ValueError("boom")
        except ValueError as e:
            swallow.note("mod", e)
    assert capsys.readouterr().out.count("[swallowed]") == 1
    assert len(swallow.recent()) == 3
    assert sum(swallow.counts().values()) == 3


def test_note_survives_garbage():
    swallow.note("mod", None)  # type: ignore[arg-type]
