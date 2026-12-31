"""`setup`, driven end to end with scripted answers and a fake Printify.

Prompts are answered by matching on the question's text, so a reordered wizard
does not break every test. See ``tests/support/setup_wizard.py``.
"""

from __future__ import annotations

from typing import Any

import pytest
import typer
import yaml

from etsy_listings.cli import prompts
from etsy_listings.core.application.buyer_messages import BUYER_MESSAGES
from etsy_listings.core.clients.etsy.fakes import FakeEtsyShopClient
from etsy_listings.core.clients.etsy.models import ReturnPolicy
from etsy_listings.core.clients.etsy.models import Shop as EtsyShop
from etsy_listings.core.clients.etsy.tokens import EtsyRefreshBusyError
from etsy_listings.core.clients.etsy.transport import EtsyApiError
from etsy_listings.core.clients.printify.fakes import FakePrintifyClient
from etsy_listings.core.clients.printify.models import Shop
from etsy_listings.core.config.custom_designs import BUYER_MESSAGE_KINDS
from etsy_listings.core.config.secrets import PRINTIFY_TOKEN_VAR
from etsy_listings.core.layers.components import list_components
from etsy_listings.core.workspace import layout
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.setup_wizard import MY_STORE, SetupWizard

CONNECTED = Shop(id=28819281, title="TakeAHikeTees", sales_channel="etsy")
SECOND_STORE = Shop(id=2, title="Second store", sales_channel="etsy")
ETSY_SHOP = EtsyShop(shop_id=12345678, shop_name="TakeAHikeTees", currency_code="USD")
RETURNS = ReturnPolicy(
    return_policy_id=55, accepts_returns=True, accepts_exchanges=False, return_deadline=30
)
EXCHANGES = ReturnPolicy(
    return_policy_id=56, accepts_returns=True, accepts_exchanges=True, return_deadline=14
)
BUYER_MESSAGES_DIR = f"{layout.COMMON_COPY_DIR}/buyer_messages"


def _components(wizard: SetupWizard) -> list[str]:
    workspace = Workspace.discover(root_override=wizard.root)
    return [summary.component.name for summary in list_components(workspace)]


def test_a_fresh_directory_becomes_a_workspace(
    wizard: SetupWizard, capsys: pytest.CaptureFixture[str]
) -> None:
    """The assertion that matters: what `setup` writes, `Workspace.discover`
    reads. One Printify shop is taken without asking, an Etsy shop it cannot
    look up is omitted rather than invented, and the two files that would leak
    a credential are gitignored, since people put a repository around a workspace."""
    wizard.run()

    defaults = wizard.defaults
    assert defaults.printify.require_shop_id() == 28819281
    assert defaults.printify.shop_name == "My new store"
    assert defaults.printify.preferred_print_provider == "Monster Digital"
    assert (defaults.etsy.currency, defaults.etsy.shop_id) == ("NOK", None)
    assert defaults.etsy.listing_defaults.who_made == "someone_else"
    assert not wizard.asked("Printify shop")
    for name in (layout.DESIGNS_DIR, layout.LISTINGS_DIR, layout.MOCKUP_TEMPLATES_DIR):
        assert (wizard.root / name).is_dir()
    env = (wizard.root / layout.ENV_FILE).read_text(encoding="utf-8")
    assert f"{PRINTIFY_TOKEN_VAR}=printify-token-abc" in env
    ignored = (wizard.root / ".gitignore").read_text(encoding="utf-8")
    assert layout.ENV_FILE in ignored
    assert layout.AUTH_DIR in ignored
    assert _components(wizard) == ["Polaroid"]
    for kind in BUYER_MESSAGE_KINDS:
        template = wizard.root / BUYER_MESSAGES_DIR / f"default-{kind}.md"
        assert template.read_bytes() == BUYER_MESSAGES.default_text(kind).encode("utf-8")
    # The Etsy half is skipped rather than failed: a workspace is usable for
    # rendering and Printify long before Etsy is reachable.
    assert "Run `naturally-inked-workbench auth` first" in capsys.readouterr().out


def test_a_re_run_fills_gaps_and_does_not_correct_answers(wizard: SetupWizard) -> None:
    """A name a later run never asks about survives, and pressing enter through
    a re-run keeps every value, because each prompt arrives pre-filled with what
    the file already says. An answer just given wins over the file. Nothing the
    seller edited or deleted comes back."""
    wizard.run()
    shop_file = wizard.root / layout.SHOP_FILE
    document = yaml.safe_load(shop_file.read_text(encoding="utf-8"))
    names = {"shipping_profile": "NOK standard tee", "production_partner": "The Print Provider"}
    document["etsy"]["listing_defaults"] |= names
    shop_file.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    (wizard.root / "graphic-components" / "polaroid.yaml").unlink()
    template = wizard.root / BUYER_MESSAGES_DIR / "default-proof.md"
    template.write_bytes(b"the seller's own words")

    wizard.run({"currency": "USD", "print provider": ""})

    assert (wizard.offered("currency"), wizard.offered("print provider")) == (
        "NOK",
        "Monster Digital",
    )
    assert wizard.defaults.printify.preferred_print_provider is None
    etsy = wizard.defaults.etsy
    assert etsy.currency == "USD"
    assert etsy.listing_defaults.shipping_profile == "NOK standard tee"
    assert etsy.listing_defaults.production_partner == "The Print Provider"
    assert _components(wizard) == []
    assert template.read_bytes() == b"the seller's own words"


def test_the_token_is_verified_before_it_is_stored(wizard: SetupWizard) -> None:
    """A token that cannot read `shops.json` is a question to re-ask, not a
    file to write. Writing it and failing later is how a wizard produces a
    workspace that looks configured and is not."""
    with pytest.raises(typer.Exit):
        wizard.run({"token": "bad-token"}, printify=FakePrintifyClient(auth_fails=True))

    assert wizard.tokens == ["bad-token"]
    assert not (wizard.root / layout.ENV_FILE).exists()
    assert not (wizard.root / layout.SHOP_FILE).exists()


def test_a_token_already_here_is_used_rather_than_asked_for(
    wizard: SetupWizard, monkeypatch: pytest.MonkeyPatch
) -> None:
    wizard.root.mkdir()
    env = wizard.root / layout.ENV_FILE
    env.write_text(f"{PRINTIFY_TOKEN_VAR}=from-file\n", encoding="utf-8")

    wizard.run()
    assert (wizard.tokens, wizard.asked("token")) == (["from-file"], False)

    monkeypatch.setenv(PRINTIFY_TOKEN_VAR, "ambient-token")
    wizard.run()
    assert (wizard.tokens, wizard.asked("token")) == (["ambient-token"], False)


def test_an_account_with_no_shops_says_what_to_do(
    wizard: SetupWizard, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(typer.Exit):
        wizard.run(shops=[])

    assert "printify.com" in capsys.readouterr().err
    assert not (wizard.root / layout.SHOP_FILE).exists()


# ------------------------------------------------------------------ the Etsy shop


@pytest.mark.parametrize(
    ("run", "said"),
    [
        # Printify names a connected shop after the Etsy shop it publishes to,
        # so the selection the user just made *is* the answer.
        (
            {"shops": [CONNECTED], "etsy": FakeEtsyShopClient([ETSY_SHOP])},
            "matched from the connected Printify shop 'TakeAHikeTees'",
        ),
        # An API store has no Etsy name to match on. An Etsy account owns exactly
        # one shop, and the stored consent says which account.
        (
            {"etsy": FakeEtsyShopClient(owned=ETSY_SHOP)},
            "the shop the signed-in Etsy account owns",
        ),
        # The last resort, and still not a number: the user names the shop, the
        # search turns it into an id.
        (
            {
                "answers": {"Etsy shop name": "TakeAHikeTees"},
                "etsy": FakeEtsyShopClient([ETSY_SHOP]),
                "user_id": None,
            },
            "found TakeAHikeTees (12345678)",
        ),
    ],
    ids=["connected", "signed in", "typed"],
)
def test_the_etsy_shop_is_found_without_its_number(
    wizard: SetupWizard, capsys: pytest.CaptureFixture[str], run: dict[str, Any], said: str
) -> None:
    wizard.run(**run)

    etsy = wizard.defaults.etsy
    assert (etsy.require_shop_id(), etsy.shop_name) == (12345678, "TakeAHikeTees")
    # A workspace configured in a currency the shop does not sell in is a
    # disagreement nothing surfaces until a price lands wrong.
    assert wizard.offered("currency") == "USD"
    out = capsys.readouterr().out
    assert said in out
    assert "Etsy shop      TakeAHikeTees (12345678)" in out
    assert f"Printify shop  {wizard.defaults.printify.shop_name} (28819281)" in out
    assert "run `naturally-inked-workbench new`" in out


@pytest.mark.parametrize(("name", "said"), [("", ""), ("NoSuchShop", "no shop called")])
def test_a_shop_not_found_leaves_the_ids_unset(
    wizard: SetupWizard, capsys: pytest.CaptureFixture[str], name: str, said: str
) -> None:
    vintage = EtsyShop(shop_id=7, shop_name="TakeAHikeVintage")
    etsy = FakeEtsyShopClient([vintage])

    wizard.run({"Etsy shop name": name}, shops=[CONNECTED], etsy=etsy, user_id=None)

    assert wizard.asked("Etsy shop name")
    assert said in capsys.readouterr().out
    assert wizard.defaults.etsy.shop_id is None


BUSY_HINT = "Try `setup` again shortly"
AUTH_HINT = "`auth` then `setup` fixes this"


@pytest.mark.parametrize(
    ("failure", "hint"),
    [
        (EtsyRefreshBusyError("Refresh still running. Try again shortly."), BUSY_HINT),
        (EtsyApiError(503, error="upstream unavailable"), AUTH_HINT),
    ],
    ids=["refresh busy", "refused"],
)
def test_an_etsy_failure_during_discovery_is_never_fatal_to_setup(
    wizard: SetupWizard,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    failure: Exception,
    hint: str,
) -> None:
    def fails(_user_id: int) -> EtsyShop | None:
        raise failure

    etsy = FakeEtsyShopClient()
    monkeypatch.setattr(etsy, "shop_by_owner", fails)

    wizard.run(etsy=etsy)

    assert wizard.defaults.printify.shop_id == MY_STORE.id
    assert wizard.defaults.etsy.shop_id is None
    out = capsys.readouterr().out
    assert f"Could not read the Etsy shop: {failure}" in out
    assert [each for each in (BUSY_HINT, AUTH_HINT) if each in out] == [hint]


def test_a_shop_with_exactly_one_return_policy_needs_no_question(
    wizard: SetupWizard, capsys: pytest.CaptureFixture[str]
) -> None:
    """zero-config path: the shop's only policy is used without
    asking, and `shop.yaml` need not name it at all -- the stages resolve it
    live the same way."""
    wizard.run(etsy=FakeEtsyShopClient(owned=ETSY_SHOP, policies=[RETURNS]))

    assert "returns within 30 days" in capsys.readouterr().out
    assert wizard.defaults.etsy.listing_defaults.return_policy is None


# ------------------------------------------------------------------ every question


EVERY_ANSWER = {
    "Printify shop": "Second store",
    "return policy": "returns and exchanges",
    "print-on-demand defaults": False,
    "Who made": "collective",
    "When was": "2020_2025",
    "supply": True,
    "renew": "auto",
    "shipping profile": "NOK standard tee",
    "production partner": "The Print Provider",
}


def _widest_run(wizard: SetupWizard, answers: dict[str, Any]) -> list[str]:
    """The widest run `setup` has, and what it asked: two Printify shops, the print-on-demand
    defaults declined, and an Etsy shop with two return policies."""
    etsy = FakeEtsyShopClient(owned=ETSY_SHOP, policies=[RETURNS, EXCHANGES])
    script = wizard.run(EVERY_ANSWER | answers, shops=[MY_STORE, SECOND_STORE], etsy=etsy)
    return list(script.asked)


def test_every_answer_is_written_as_given(wizard: SetupWizard) -> None:
    """Writing products into the wrong shop is not worth risking to save a
    prompt. The profile and the partner are free text, not picked from a live
    list: resolving either against the shop needs `shops_r` and a bearer, which
    `setup` may not have -- that happens once per run in `EtsyShopCatalog`, at
    plan time."""
    _widest_run(wizard, {})

    assert wizard.defaults.printify.require_shop_id() == 2
    given = wizard.defaults.etsy.listing_defaults
    assert (given.who_made, given.when_made) == ("collective", "2020_2025")
    assert (given.is_supply, given.renewal) == (True, "auto")
    assert "someone_else" in wizard.script.rows_offered["Who made the item?"]
    assert given.shipping_profile == "NOK standard tee"
    assert given.production_partner == "The Print Provider"
    policy = given.return_policy
    assert policy is not None
    assert (policy.accepts_exchanges, policy.within_days) == (True, 14)


def test_cancelling_any_question_setup_asks_leaves_no_workspace(wizard: SetupWizard) -> None:
    """Every question is a place the user can walk away, and walking away must
    leave no shop.yaml -- that file is what makes a directory a workspace, so
    writing one for an abandoned run is how the next command inherits a
    half-answered configuration.

    The questions are taken from a completed run rather than listed: a list
    maintained by hand beside a wizard that grows is a list that is wrong.
    """
    parent = wizard.root
    wizard.root = parent / "probe"
    questions = _widest_run(wizard, {})
    assert len(questions) > 1

    for index, question in enumerate(questions):
        wizard.root = parent / f"cancelled-at-{index}"
        # The full question text: `Scripted` lets an exact match win outright,
        # so this cancels precisely this one and answers the rest normally.
        with pytest.raises(prompts.Cancelled):
            _widest_run(wizard, {question: None})

        # The credential is written only once every question is answered.
        for name in (layout.SHOP_FILE, layout.ENV_FILE):
            assert not (wizard.root / name).exists(), f"cancelling {question!r} left a {name}"
