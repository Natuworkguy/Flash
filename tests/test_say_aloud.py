"""say-aloud: a paired phone's shortcut has Flash say words aloud on
this computer, in Flash's own voice."""

import pytest

from flash import voice, web


def test_it_says_the_words_and_tells_why_it_could_not(monkeypatch):
    said = []

    def speak(text, *args, **kwargs):
        said.append(text)
        return "", False

    monkeypatch.setattr(voice, "speak", speak)
    session = web.Session()
    got = web.command(session, {"name": "say-aloud",
                                "text": "  Dinner is ready. "})
    assert got == {"said": "Dinner is ready."}  # nosec B101
    assert said == ["Dinner is ready."]  # nosec B101
    with pytest.raises(ValueError, match="words"):
        web.command(session, {"name": "say-aloud", "text": " "})
    monkeypatch.setattr(voice, "speak",
                        lambda text, *a, **k: ("No speakers.", False))
    with pytest.raises(ValueError, match="No speakers"):
        web.command(session, {"name": "say-aloud", "text": "hi"})
