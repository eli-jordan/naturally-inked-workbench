"""The `etsy_listing` stage, against `FakeEtsyListingClient`.

Isolated from `publish`: the Etsy listing id this stage needs is seeded
straight into the lockfile's `remote` block rather than produced by running
`publish` first, since ADR-0034's within-run threading is `publish`'s own test's
job -- what belongs here is this stage's own resolution, comparison and PATCH.
"""

from __future__ import annotations

import dataclasses
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from etsy_listings.core.clients.etsy.fakes import FakeEtsyListingClient
from etsy_listings.core.clients.etsy.models import ProductionPartner, ShippingProfile, ShopSection
from etsy_listings.core.engine.run import plan_listings
from etsy_listings.core.engine.stages.etsy_listing import EtsyListingStage, ReturnPolicyApplied
from etsy_listings.core.engine.stages.etsy_media import EtsyMediaStage
from etsy_listings.core.engine.stages.etsy_target import EtsyListingNotMintedError

from tests.support.builders import FIXTURE_LISTING as LISTING
from tests.support.builders import (
    a_context,
    a_lock,
    edit_garment_profile,
    edit_listing,
    set_etsy_listing_defaults,
)
from tests.support.pipeline import (
    ETSY_LISTING_ID,
    ETSY_SHOP_ID,
    GARMENT_PROFILE,
    RETURN_POLICY,
    SHIPPING_PROFILE,
    etsy_ready,
    refer_to_common_copy,
    share_common_copy,
)
from tests.support.stages import StageRun

STAGE = EtsyListingStage()
RETRO_TEES, SEASONAL = 44, 99
US_ORIGIN = 998
PARTNER = ProductionPartner(production_partner_id=5785693, partner_name="The Print Provider")
OTHER_PARTNER = ProductionPartner(production_partner_id=5785694, partner_name="Another Printer")


def _a_shop(*partners: ProductionPartner) -> FakeEtsyListingClient:
    etsy = FakeEtsyListingClient(
        shipping_profiles=[
            SHIPPING_PROFILE,
            ShippingProfile(shipping_profile_id=US_ORIGIN, title="US origin"),
        ],
        policies=[RETURN_POLICY],
        production_partners=list(partners),
        sections=[
            ShopSection(shop_section_id=RETRO_TEES, title="Retro Tees"),
            ShopSection(shop_section_id=SEASONAL, title="Seasonal"),
        ],
    )
    etsy.seed_listing(ETSY_LISTING_ID, shop_id=ETSY_SHOP_ID)
    return etsy


def _run(root: Path, etsy: FakeEtsyListingClient) -> StageRun:
    lock = a_lock(remote={"etsy_listing_id": ETSY_LISTING_ID})
    return StageRun(a_context(root, etsy=etsy), [STAGE], lock)


@pytest.fixture
def etsy() -> FakeEtsyListingClient:
    return _a_shop()


@pytest.fixture
def root(workspace_root: Path) -> Path:
    return etsy_ready(workspace_root)


@pytest.fixture
def listing(root: Path, etsy: FakeEtsyListingClient) -> StageRun:
    return _run(root, etsy)


@pytest.fixture
def patched(listing: StageRun) -> StageRun:
    """The same, after a first apply."""
    listing.apply()
    return listing


def _put_in_section(root: Path, section: str) -> None:
    edit_listing(
        root,
        etsy={
            "title": "Take A Hike Tee",
            "description": {"lead": "A retro sunset."},
            "section": section,
        },
    )


# ------------------------------------------------------------------ blocking


@pytest.mark.parametrize(
    ("arrange", "said"),
    [
        (lambda root: edit_listing(root, etsy={"title": "", "description": {"lead": ""}}), "empty"),
        (
            lambda root: refer_to_common_copy(root, "common-copy/missing.md"),
            "common-copy/missing.md",
        ),
        (lambda root: set_etsy_listing_defaults(root, shipping_profile=None), "shipping_profile"),
        (
            lambda root: set_etsy_listing_defaults(root, shipping_profile="Some other profile"),
            SHIPPING_PROFILE.title,
        ),
        (lambda root: set_etsy_listing_defaults(root, who_made="someone_else"), "Shop Manager"),
        (lambda root: _put_in_section(root, "Vintage Tees"), "Vintage Tees"),
    ],
    ids=[
        "empty-copy",
        "missing-common-copy",
        "no-shipping-profile-named",
        "shipping-profile-the-shop-lacks",
        "no-production-partner-in-the-shop",
        "section-the-shop-lacks",
    ],
)
def test_what_etsy_could_not_take_blocks_the_stage_and_sends_nothing(
    root: Path, etsy: FakeEtsyListingClient, arrange, said: str
) -> None:
    arrange(root)
    listing = _run(root, etsy)

    stage_plan = listing.plan()
    listing.apply()

    assert said in (stage_plan.blocked or "")
    assert stage_plan.snapshot is None
    assert etsy.updated == []


def test_no_etsy_shop_id_blocks(workspace_root: Path, etsy: FakeEtsyListingClient) -> None:
    """The fixture workspace has no `etsy.shop_id` by default -- the same
    opt-in-only convention `printify.shop_id` already follows."""
    stage_plan = _run(workspace_root, etsy).plan()

    assert "setup" in (stage_plan.blocked or "")


# ----------------------------------------------------------------- first patch


def test_the_first_plan_says_it_will_patch_and_names_what_it_will_write(
    root: Path, listing: StageRun
) -> None:
    edit_garment_profile(root, GARMENT_PROFILE, materials=["cotton", "polyester"])
    listing.lock = a_lock()

    stage_plan = listing.plan()

    assert stage_plan.will_run
    assert "never been patched" in (stage_plan.reason or "")
    desired = stage_plan.snapshot.desired
    assert (desired.title, desired.description) == ("Take A Hike Tee", "A retro sunset.")
    assert desired.materials == ("cotton", "polyester"), "from the garment profile"
    assert desired.shipping_profile == "NOK standard tee"
    assert stage_plan.snapshot.live is None, "no Etsy id at all yet -- not on Etsy"


def test_apply_patches_the_listing_and_then_has_nothing_to_do(
    etsy: FakeEtsyListingClient, patched: StageRun
) -> None:
    [patch] = etsy.updated
    assert patch["title"] == "Take A Hike Tee"
    assert patch["materials"] == ["cotton"]
    assert patch["shipping_profile_id"] == SHIPPING_PROFILE.shipping_profile_id
    assert patch["return_policy_id"] == RETURN_POLICY.return_policy_id
    assert "production_partner_ids" not in patch
    assert patched.lock.applied["etsy_listing"]["title"] == "Take A Hike Tee"

    stage_plan = patched.plan()
    patched.apply()

    assert stage_plan.will_run is False
    assert stage_plan.snapshot.live == stage_plan.snapshot.desired
    assert stage_plan.snapshot.live.shipping_profile == "NOK standard tee"
    assert len(etsy.updated) == 1


def test_a_common_copy_ref_composes_into_the_patched_description(
    root: Path, etsy: FakeEtsyListingClient, listing: StageRun
) -> None:
    whole_description = share_common_copy(root)

    lock = listing.apply()

    assert etsy.updated[-1]["description"] == whole_description
    assert lock.applied["etsy_listing"]["description"] == whole_description


def test_apply_without_a_listing_id_fails_loudly(
    etsy: FakeEtsyListingClient, listing: StageRun
) -> None:
    listing.lock = a_lock()

    with pytest.raises(EtsyListingNotMintedError):
        listing.apply()
    assert etsy.updated == []


# --------------------------------------------------------------------- drift


@pytest.mark.parametrize(
    ("field", "live", "was", "live_label"),
    [
        ("shipping_profile_id", US_ORIGIN, "NOK standard tee", "US origin"),
        ("shipping_profile_id", 999, "NOK standard tee", None),
        ("shop_section_id", SEASONAL, "Retro Tees", "Seasonal"),
        ("should_auto_renew", True, None, None),
    ],
    ids=["shipping-profile", "profile-the-catalog-does-not-know", "section", "renewal"],
)
def test_a_setting_changed_on_etsy_is_named_on_both_sides_and_put_back(
    root: Path,
    etsy: FakeEtsyListingClient,
    field: str,
    live: int,
    *,
    was: str | None,
    live_label: str | None,
) -> None:
    """Printify republishing attaches its own US-origin profile (risk 13).

    ADR-0038: the last-applied side always has a name, stored beside the id this
    stage resolved. The live side has only an id, named from the shop catalog
    this run already fetched and never guessed at."""
    _put_in_section(root, "Retro Tees")
    listing = _run(root, etsy)
    ours = listing.apply().applied["etsy_listing"][field]
    etsy.update_listing(ETSY_SHOP_ID, ETSY_LISTING_ID, {field: live})

    stage_plan = listing.plan()
    lock = listing.apply()

    assert stage_plan.will_run
    [drift] = stage_plan.drift
    assert (drift.path, drift.live) == (field, live)
    assert (drift.last_applied_label, drift.live_label) == (was, live_label)
    assert etsy.updated[-1][field] == ours
    assert lock.applied["etsy_listing"][field] == ours


def test_no_catalog_degrades_to_no_live_label_or_live_names(
    etsy: FakeEtsyListingClient, patched: StageRun
) -> None:
    """``catalog`` is only ``None`` for a hand-built ``EtsyListingDesired``
    outside ``desired()`` -- real usage always supplies one. Exercised here
    directly through the stage's own methods, to prove the degradation is a
    missing label, never a crash."""
    etsy.update_listing(ETSY_SHOP_ID, ETSY_LISTING_ID, {"shipping_profile_id": US_ORIGIN})
    ctx, lock = patched.ctx, patched.lock
    applied = lock.parse_applied_for("etsy_listing", STAGE.applied_model)
    live = STAGE.read_live(ctx, LISTING, lock, applied)
    desired = dataclasses.replace(STAGE.desired(ctx, LISTING, applied), catalog=None)

    [drift] = STAGE.plan(desired, applied, live).drift
    assert (drift.last_applied_label, drift.live_label) == ("NOK standard tee", None)

    snapshot = STAGE.snapshot(desired, live)
    assert snapshot.live is not None
    assert snapshot.live.shop_section is None
    assert snapshot.live.shipping_profile is None


def test_the_listings_own_renewal_beats_the_shops(root: Path, etsy: FakeEtsyListingClient) -> None:
    set_etsy_listing_defaults(root, renewal="auto")

    _run(root, etsy).apply()

    assert etsy.updated[-1]["should_auto_renew"] is False


def test_a_partner_is_sent_and_an_empty_live_partner_list_is_not_drift(root: Path) -> None:
    set_etsy_listing_defaults(root, who_made="someone_else")
    etsy = _a_shop(PARTNER)
    listing = _run(root, etsy)
    lock = listing.apply()
    assert etsy.updated[-1]["production_partner_ids"] == [PARTNER.production_partner_id]
    applied = lock.parse_applied_for("etsy_listing", STAGE.applied_model)
    live = STAGE.read_live(listing.ctx, LISTING, lock, applied)
    assert live is not None

    def drifted(*partners: ProductionPartner) -> list[str]:
        on_etsy = live.model_copy(update={"production_partners": list(partners)})
        verdict = STAGE.plan(STAGE.desired(listing.ctx, LISTING, applied), applied, on_etsy)
        return [d.path for d in verdict.drift]

    assert drifted() == []
    assert drifted(OTHER_PARTNER) == ["production_partner_ids"]


def test_naming_another_partner_sends_it(root: Path) -> None:
    named = {"who_made": "someone_else", "production_partner": PARTNER.partner_name}
    set_etsy_listing_defaults(root, **named)
    etsy = _a_shop(PARTNER, OTHER_PARTNER)
    listing = _run(root, etsy)
    listing.apply()

    set_etsy_listing_defaults(root, production_partner=OTHER_PARTNER.partner_name)
    StageRun(a_context(root, etsy=etsy), [STAGE], listing.lock).apply()

    assert [u["production_partner_ids"] for u in etsy.updated] == [[5785693], [5785694]]


def test_a_policy_accepting_neither_describes_as_none() -> None:
    policy = ReturnPolicyApplied(accepts_returns=False, accepts_exchanges=False)

    assert policy.describe() == "no returns or exchanges"


# ------------------------------------------------------------------- requests


def test_plan_deduplicates_shop_catalog_across_listings_and_listing_get_across_stages(
    root: Path,
    etsy: FakeEtsyListingClient,
    listing: StageRun,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    listing.lock.write(root / "listings" / LISTING / "state.lock.json")
    calls: Counter[str] = Counter()

    def count(name: str) -> None:
        real = getattr(etsy, name)

        def counted(*args: Any, **kwargs: Any) -> Any:
            calls[name] += 1
            return real(*args, **kwargs)

        monkeypatch.setattr(etsy, name, counted)

    for name in ("shipping_profiles", "return_policies", "get_listing"):
        count(name)

    report = plan_listings(listing.ctx, [LISTING, LISTING], [STAGE, EtsyMediaStage()])

    assert not report.failed
    assert calls == {
        "shipping_profiles": 1,
        "return_policies": 1,
        # One get_listing(include_images=True) per build_plan, shared by lifecycle,
        # listing and media.
        "get_listing": 2,
    }
