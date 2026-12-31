"""One account of a service is the default: a name that says no account
runs on it, another one is only used when a name asks for it, and nothing
moves between accounts by itself."""

import pytest

from flash import (
    ai,
    delegation,
    extensions,
    modelaccounts,
    modelchain,
    providers,
    routing,
    sparks,
    web,
    workspace,
)
from tests.test_extensions import install, make

PLAN = "@service-plan/large"
KEY = "@service:key/large-5.5"
KEY_OLD = "@service/large-5.5"


@pytest.fixture
def service(tmp_path, monkeypatch):
    """A key and a plan for the same service. The plan names its models
    without a version, and lacks one the key has."""

    install(tmp_path, make(tmp_path / "service", {
        "name": "service",
        "providers": [
            {"name": "service", "run": ["python", "./p.py"],
             "account": {"group": "service", "label": "Key",
                         "detail": "Billed by use"}},
            {"name": "service-plan", "run": ["python", "./p.py"],
             "account": {"group": "service", "label": "Personal",
                         "detail": "Your plan"}},
            {"name": "other", "run": ["python", "./p.py"]},
        ],
    }, {"p.py": "print('{}')"}))
    offered = {"service": ["large-5.5", "large-5", "huge-1"],
               "service-plan": ["small", "large"], "other": ["large"]}
    monkeypatch.setattr(
        providers, "provider_models", lambda name, wait=True: [
            {"name": n, "capabilities": ["completion", "tools"]}
            for n in offered.get(name, [])])
    monkeypatch.setattr(ai.Config, "host", "http://127.0.0.1:11434")
    monkeypatch.setattr(providers, "CALL_TRIES", 1)
    monkeypatch.setattr(sparks, "fallbacks_for_model", lambda _m: [])
    monkeypatch.setenv("MODEL", KEY_OLD)
    return offered


@pytest.fixture
def asked(monkeypatch):
    """The provider models asked, and those that fail."""

    seen = {"asked": [], "fail": {}}

    def one(model, **_):
        name = providers.name_of(*providers.split(model))
        seen["asked"].append(name)
        if name in seen["fail"]:
            raise providers.ResponseError(seen["fail"][name], 402)
        return {"message": {"content": "hi"}}

    monkeypatch.setattr(providers, "chat", one)
    return seen


def say(client, model, **more):
    return client.chat(model=model, messages=[
        {"role": "user", "content": "hello"}], **more)


def test_with_no_default_names_mean_what_they_did(service):
    assert modelaccounts.settle(KEY_OLD) == KEY_OLD
    assert modelaccounts.settle(PLAN) == PLAN
    assert KEY_OLD in providers.every_model()
    # Naming the account works all the same.
    assert providers.split(KEY) == ("service", "large-5.5")


def test_a_name_that_says_no_account_runs_on_the_default(service):
    modelaccounts.set_default("service", "personal")
    # By another account's name for it, its version left out or not.
    assert providers.split(KEY_OLD) == ("service-plan", "large")
    assert providers.split("@service/large-5") == ("service-plan", "large")
    assert providers.split(PLAN) == ("service-plan", "large")
    # Said on purpose, it stays there, and settling it again changes
    # nothing.
    assert modelaccounts.settle(modelaccounts.settle(KEY)) == KEY
    assert providers.split(KEY) == ("service", "large-5.5")
    # Nobody else's models are touched.
    assert modelaccounts.settle("@other/large") == "@other/large"
    assert modelaccounts.settle("large:7b") == "large:7b"
    assert modelaccounts.settle("auto") == "auto"
    assert modelaccounts.settle("") == ""


def test_the_default_can_be_the_other_one_or_none(service):
    modelaccounts.set_default("service", "Key")
    # The plan's version-less name is the first one with that name.
    assert providers.split(PLAN) == ("service", "large-5.5")
    assert providers.split("@service:personal/large") == (
        "service-plan", "large")
    modelaccounts.set_default("service", "none")
    assert providers.split(PLAN) == ("service-plan", "large")
    with pytest.raises(ValueError, match="no account called 'work'"):
        modelaccounts.set_default("service", "work")
    with pytest.raises(ValueError, match="No service"):
        modelaccounts.set_default("nowhere", "key")


def test_lists_name_the_other_account_so_a_pick_says_it(service):
    modelaccounts.set_default("service", "personal")
    listed = providers.every_model()
    assert PLAN in listed and KEY in listed and KEY_OLD not in listed
    found = providers.accounts()
    assert found["service-plan"]["default"] is True
    assert found["service:key"] == {
        "group": "service", "label": "Key", "detail": "Billed by use",
        "route": "service", "default": False}
    # A name kept from before shows as the account it runs on now.
    assert found["service"]["label"] == "Personal"
    assert providers.completion_models([KEY, PLAN]) == {KEY, PLAN}


def test_a_model_the_default_lacks_is_refused_not_moved(service, asked):
    modelaccounts.set_default("service", "personal")
    client = providers.Client(None)
    with pytest.raises(providers.ResponseError) as refused:
        say(client, "@service/huge-1")
    assert "huge-1 is not on Personal" in str(refused.value)
    assert "@service:key/huge-1" in str(refused.value)
    assert asked["asked"] == []
    say(client, "@service:key/huge-1")
    assert asked["asked"] == ["@service/huge-1"]


def test_out_of_usage_stays_on_the_default(service, asked):
    modelaccounts.set_default("service", "personal")
    asked["fail"][PLAN] = "Out of usage until 5 PM."
    client = providers.Client(None)
    # A fallback kept under a name with no account is the same account.
    modelchain.set_fallbacks(PLAN, [KEY_OLD])
    with pytest.raises(providers.ResponseError) as failed:
        say(client, KEY_OLD)
    assert asked["asked"] == [PLAN]
    assert "Out of usage until 5 PM." in str(failed.value)
    assert "was not sent to Key" in str(failed.value)


def test_a_fallback_on_the_other_account_is_used_and_said(service, asked):
    modelaccounts.set_default("service", "personal")
    asked["fail"][PLAN] = "Out of usage."
    # Set under the name from before there was a default.
    modelchain.set_fallbacks(KEY_OLD, [KEY])
    client = providers.Client(None)
    say(client, PLAN)
    assert asked["asked"] == [PLAN, KEY_OLD]
    said = modelchain.notes(client)
    assert len(said) == 1 and "on your Key account (Billed by use)" in said[0]


def test_a_resting_default_is_said_too(service, asked, monkeypatch):
    """The other account goes first while the default one keeps failing:
    nothing failed this time, and it is said all the same."""

    modelaccounts.set_default("service", "personal")
    modelchain.set_fallbacks(PLAN, [KEY])
    monkeypatch.setattr(routing, "resting", lambda m, now=None: m == PLAN)
    client = providers.Client(None)
    say(client, PLAN)
    assert asked["asked"] == [KEY_OLD]
    said = modelchain.notes(client)
    assert "has been failing" in said[0] and "Key account" in said[0]


def test_a_sparks_fallback_takes_no_chat_to_the_other(
        service, asked, monkeypatch):
    modelaccounts.set_default("service", "personal")
    asked["fail"][PLAN] = "Out of usage."
    monkeypatch.setattr(sparks, "fallbacks_for_model",
                        lambda _m: [KEY, "@other/large"])
    client = providers.Client(None)
    say(client, PLAN)
    assert asked["asked"] == [PLAN, "@other/large"]


def test_a_default_that_is_gone_is_refused(service, monkeypatch):
    modelaccounts.set_default("service", "personal")
    both = extensions.providers()
    monkeypatch.setattr(extensions, "providers", lambda: [
        (e, p) for e, p in both if p.name != "service-plan"])
    with pytest.raises(modelaccounts.NotOnAccount, match="not connected"):
        providers.split(KEY_OLD)
    assert modelaccounts.groups()[0]["here"] is False
    assert providers.split(KEY) == ("service", "large-5.5")


def test_auto_and_fast_keep_to_the_default(service, monkeypatch):
    modelaccounts.set_default("service", "personal")
    monkeypatch.setattr(workspace, "favorite_models",
                        lambda _h: [KEY, "@other/large"])
    monkeypatch.delenv("AUTO_MODELS", raising=False)
    assert modelchain.auto_models("h") == ["@other/large"]
    monkeypatch.setenv("AUTO_MODELS", KEY)
    assert modelchain.auto_models("h") == [KEY]
    monkeypatch.setattr(routing, "_load_health", lambda: {
        KEY_OLD: {"samples": 9, "tok_s": 90},
        PLAN: {"samples": 9, "tok_s": 20}})
    assert routing.fastest() == PLAN


def test_a_preset_runs_on_the_default(service, asked):
    modelaccounts.set_default("service", "personal")
    routing.save_preset("mine", {"model": KEY_OLD})
    client = providers.Client(None)
    say(client, "@mine")
    assert asked["asked"] == [PLAN]
    # Kept by the provider it ran on.
    assert PLAN in routing.health()


def test_a_model_said_by_name(service):
    listed = ["@service-plan/large", KEY, "@service:key/huge-1"]
    # No default: two accounts are never guessed between.
    with pytest.raises(ValueError, match="ambiguous"):
        delegation.choose_model("large", [PLAN, "@service/large"])
    modelaccounts.set_default("service", "personal")
    for words in ("large", "Large 5.5", KEY_OLD, PLAN):
        assert delegation.choose_model(words, listed) == PLAN, words
    assert delegation.choose_model(KEY, listed) == KEY
    with pytest.raises(ValueError, match="not on Personal"):
        delegation.choose_model("huge-1", listed)
    assert web.find_model("Large 5.5", listed) == KEY
    assert modelaccounts.picked(KEY, "Large 5.5") == PLAN


def test_the_command_sets_it_and_says_what_stops(service, monkeypatch):
    monkeypatch.setattr(web, "list_models",
                        lambda _ai: providers.every_model())
    monkeypatch.setattr(ai.Config, "model", KEY_OLD)
    session = web.Session()
    before = web.command(session, {"name": "model-account"})
    assert before["groups"][0]["default"] == ""
    said = web.command(session, {"name": "model-account", "arg": "service",
                                 "account": "service-plan"})
    assert said["groups"][0]["label"] == "Personal"
    assert said["groups"][0]["missing"] == []
    # The page is told the model by the account it runs on.
    assert web.command(session, {"name": "model"})["model"] == PLAN
    monkeypatch.setenv("MODEL", "@service/huge-1")
    said = web.command(session, {"name": "model-account", "arg": "service",
                                 "account": "service-plan"})
    assert said["groups"][0]["missing"] == [
        {"model": "huge-1", "used_by": "new chats"}]
    with pytest.raises(ValueError, match="no account called"):
        web.command(session, {"name": "model-account", "arg": "service",
                              "account": "work"})


def test_pins_follow_the_account(service, monkeypatch):
    host = ai.Config.host
    workspace.pin_model(host, KEY_OLD)
    modelaccounts.set_default("service", "personal")
    session = web.Session()
    shown = web.command(session, {"name": "model-pin", "arg": KEY})
    assert shown["favorites"] == [PLAN, KEY]
    shown = web.command(session, {"name": "model-pin", "arg": PLAN,
                                  "on": False})
    assert shown["favorites"] == [KEY]


def test_accounts_with_one_label_go_by_their_own_names(service, monkeypatch):
    both = {"a": {"group": "g", "label": "Mine", "detail": ""},
            "b": {"group": "g", "label": "Mine", "detail": ""}}
    monkeypatch.setattr(providers, "declared_accounts", lambda: both)
    modelaccounts.set_default("g", "a")
    assert modelaccounts.listed_as("b") == "g:b"
    assert providers.split("@g:b/x") == ("b", "x")
    # The service's own name, which no provider has, is its default.
    assert providers.split("@g/x") == ("a", "x")
