"""A provider can say which account of a service it reaches, and Flash
hands that to every model picker with the models."""

import pytest

from flash import ai, extensions, providers, web
from tests.test_extensions import install, make


def two_accounts(tmp_path, account_api=None):
    """One extension with two providers that reach the same service."""

    return make(tmp_path / "two-accounts", {
        "name": "two-accounts",
        "providers": [
            {"name": "service", "run": ["python", "./p.py"],
             "account": account_api if account_api is not None else
             {"group": "service", "label": "API", "detail": "Billed by use"}},
            {"name": "service-plan", "run": ["python", "./p.py"],
             "account": {"group": "service", "label": "Personal",
                         "detail": "Your plan"}},
            {"name": "other", "run": ["python", "./p.py"]},
        ],
    }, {"p.py": "print('{}')"})


def test_a_provider_account_is_read_from_the_manifest(tmp_path):
    ext = extensions.load(two_accounts(tmp_path))
    found = {p.name: p.account for p in ext.providers}
    assert found["service"] == {"group": "service", "label": "API",
                                "detail": "Billed by use"}
    assert found["service-plan"]["label"] == "Personal"
    assert found["other"] is None


@pytest.mark.parametrize("bad", [
    "API",
    {"label": "API"},
    {"group": "Not A Name", "label": "API"},
    {"group": "service"},
    {"group": "service", "label": "x" * 25},
])
def test_a_bad_account_is_refused(tmp_path, bad):
    with pytest.raises(extensions.ExtensionError, match="account"):
        extensions.load(two_accounts(tmp_path, bad))


def test_the_model_answer_carries_the_accounts(tmp_path, monkeypatch):
    install(tmp_path, two_accounts(tmp_path))
    monkeypatch.setattr(ai.Config, "host", "http://127.0.0.1:11434")
    monkeypatch.setattr(web, "list_models", lambda _ai: ["a:1"])

    assert providers.accounts() == {
        "service": {"group": "service", "label": "API",
                    "detail": "Billed by use"},
        "service-plan": {"group": "service", "label": "Personal",
                         "detail": "Your plan"},
    }
    listed = web.command(web.Session(), {"name": "model"})
    assert listed["accounts"] == providers.accounts()
    quick = web.command(web.Session(),
                        {"name": "model", "source": "extensions"})
    assert quick["accounts"] == providers.accounts()


def test_no_accounts_without_extensions(monkeypatch):
    monkeypatch.setattr(ai.Config, "host", "http://127.0.0.1:11434")
    monkeypatch.setattr(web, "list_models", lambda _ai: ["a:1"])
    assert web.command(web.Session(), {"name": "model"})["accounts"] == {}
