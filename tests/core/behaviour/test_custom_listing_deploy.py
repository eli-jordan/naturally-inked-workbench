"""Custom listings deploy through Etsy without a Printify client."""

from __future__ import annotations

import io
import shutil
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import yaml
from PIL import Image

from etsy_listings.core.application.deleted_on_etsy import relink_deleted
from etsy_listings.core.application.listing_reads import kind_lock
from etsy_listings.core.clients.etsy.fakes import FakeEtsyListingClient
from etsy_listings.core.clients.etsy.listings import DraftListing
from etsy_listings.core.clients.etsy.models import Listing, ProductionPartner
from etsy_listings.core.clients.etsy.tokens import EtsyAuthError
from etsy_listings.core.clients.etsy.transport import EtsyApiError
from etsy_listings.core.engine.change import Plan, StagePlan
from etsy_listings.core.engine.context import RunContext
from etsy_listings.core.engine.lock import Lockfile
from etsy_listings.core.engine.run import ListingOutcome, apply_listings, plan_listings
from etsy_listings.core.engine.stages.etsy_draft import EtsyDraftStage
from etsy_listings.core.engine.stages.etsy_personalization import recorded_questions
from etsy_listings.core.engine.stages.etsy_target import etsy_listing_id
from etsy_listings.core.engine.stages.printify_product import PRODUCT_ID_KEY
from etsy_listings.core.errors import ConflictError
from etsy_listings.core.garment_shape.facts import COLOUR_PROPERTY, SIZE_PROPERTY
from etsy_listings.core.workspace.workspace import Workspace

from tests.support.builders import FIXTURE_LISTING as LISTING
from tests.support.builders import (
    a_lock,
    edit_garment_profile,
    edit_listing,
    set_etsy_listing_defaults,
    write_sample,
)
from tests.support.pipeline import a_deployable_context, real_stages

CUSTOM_STAGES = [
    "render",
    "etsy_draft",
    "etsy_inventory",
    "etsy_properties",
    "etsy_personalization",
    "etsy_listing",
    "etsy_media",
    "etsy_videos",
]
PARTNER = ProductionPartner(
    production_partner_id=5785693, partner_name="Monster Digital", location="Miami Gardens, FL"
)
PRINTIFY = ProductionPartner(production_partner_id=4412001, partner_name="Printify")
"""The shop's default partner, which a stock listing names."""
PHOTO = {
    "id": "photo",
    "type": "photo",
    "label": "Upload a clear photo of your pet's face",
    "required": True,
    "fills": "subject",
}
NAME = {
    "id": "name",
    "type": "text",
    "label": "Name on the shirt (optional)",
    "max_length": 12,
    "fills": "name",
}


RED, BLUE = (200, 40, 40), (40, 40, 200)
ATTRIBUTES = {
    148789511893: "Material multi",
    325502675244: "Sleeve length",
    325502675262: "Neckline",
}


def _custom(*questions: dict[str, Any]) -> dict[str, Any]:
    return {
        "brief": "A woodcut badge of the {subject} with {name} below.",
        "questions": list(questions) or [PHOTO, NAME],
    }


def _mockups(*samples: str) -> list[dict[str, Any]]:
    """A mockup of each colour, showing the first proof of the sample named for it."""
    return [
        {"template": "flat-lay-01", "colour": colour, "sample": {"id": sample, "proof": "v1"}}
        for colour, sample in zip(("black", "blue-jean", "ivory", "moss"), samples, strict=False)
    ]


class Shop:
    """The deployable fixture as a custom listing made by Monster Digital, with no Printify
    client, and an Etsy that knows the shop's ``partners``."""

    def __init__(
        self,
        root: Path,
        etsy: type[FakeEtsyListingClient] = FakeEtsyListingClient,
        partners: tuple[ProductionPartner, ...] = (PARTNER, PRINTIFY),
    ) -> None:
        ctx = a_deployable_context(root)
        set_etsy_listing_defaults(root, who_made="someone_else", production_partner="Printify")
        for sample, ink in (("s1", RED), ("s2", BLUE)):
            write_sample(root, sample, proofs={"v1": ("2026-12-01T10:00:00Z", ink)})
        self.root = root
        self.edit(kind="custom", custom=_custom(), media=_mockups("s1", "s1", "s1", "s1"))
        base = ctx.require_etsy()
        self.etsy = etsy(
            shipping_profiles=list(base.shipping_profiles(0)),
            policies=list(base.return_policies(0)),
            production_partners=list(partners),
        )
        self.workspace = Workspace.discover(root_override=root)
        self.ctx = replace(ctx, workspace=self.workspace, printify=None, etsy=self.etsy)

    def edit(self, **fields: Any) -> None:
        edit_listing(self.root, **fields)

    def edit_profile(self, **fields: Any) -> None:
        edit_garment_profile(self.root, "comfort-colors-1717", **fields)

    def apply(self) -> ListingOutcome:
        return apply_listings(self.ctx, [LISTING], real_stages()).outcomes[0]

    def deploy(self) -> Plan:
        """Applies the listing, which must work, and answers the plan it ran."""
        outcome = self.apply()
        assert outcome.ok, outcome.error
        assert outcome.planned is not None
        return outcome.planned.plan

    def plan(self) -> dict[str, StagePlan]:
        return _planned(self.ctx)

    def working(self) -> list[str]:
        """The stages with work to do, none of them blocked."""
        plans = self.plan()
        assert {name: plan.blocked for name, plan in plans.items() if plan.blocked} == {}
        return [name for name, plan in plans.items() if plan.will_run]

    @property
    def lock(self) -> Lockfile:
        lock = Lockfile.read(self.root / "listings" / LISTING / "state.lock.json")
        assert lock is not None
        return lock

    @property
    def listing_id(self) -> int:
        listing_id = etsy_listing_id(self.lock)
        assert listing_id is not None
        return listing_id

    def live(self) -> Listing:
        listing = self.etsy.get_listing(self.listing_id, include_images=True)
        assert listing is not None
        return listing

    def attributes(self) -> dict[str, tuple[str, ...]]:
        found = self.etsy.get_listing_properties(0, self.listing_id)
        return {ATTRIBUTES[attribute.property_id]: attribute.values for attribute in found}

    def recorded_questions(self) -> dict[int, dict[str, str]]:
        path = self.workspace.generated_file(LISTING)
        recorded: dict[int, dict[str, str]] = yaml.safe_load(path.read_bytes())["personalization"]
        return recorded


def _planned(ctx: RunContext) -> dict[str, StagePlan]:
    planned = plan_listings(ctx, [LISTING], real_stages()).outcomes[0].planned
    assert planned is not None
    return {plan.stage: plan for plan in planned.plan.stage_plans}


@pytest.fixture
def shop(workspace_root: Path) -> Shop:
    return Shop(workspace_root)


@pytest.fixture
def deployed(shop: Shop) -> Shop:
    shop.deploy()
    return shop


# ------------------------------------------------------------ a first deploy


def test_a_first_deploy_runs_the_custom_stages_in_order_and_records_the_listing_id(
    shop: Shop,
) -> None:
    plan = shop.deploy()

    assert [sp.stage for sp in plan.stage_plans] == CUSTOM_STAGES
    ran = [sp.stage for sp in plan.stage_plans if sp.will_run]
    assert ran == CUSTOM_STAGES[:-1], "a listing with no video has no etsy_videos work"
    assert shop.lock.stages_completed == ran
    assert "printify_product_id" not in shop.lock.remote
    [draft] = shop.etsy.created_drafts
    assert (shop.live().state, shop.live().title) == ("draft", draft.title)
    assert draft.production_partner_id == PARTNER.production_partner_id
    [partners] = [p["production_partner_ids"] for p in shop.etsy.updated if "title" in p]
    assert partners == [PARTNER.production_partner_id], "the provider, not the shop's default"
    [profile] = shop.etsy.processing_profiles(0)
    assert (profile.min_processing_days, profile.max_processing_days) == (3, 7)
    assert draft.readiness_state_id == profile.readiness_state_id


def test_the_inventory_offers_every_size_and_colour_at_the_listing_price(deployed: Shop) -> None:
    """As on the listings Printify creates: price, quantity and SKU vary by both properties,
    so one sold-out cell doesn't empty the listing's shared stock."""
    inventory = deployed.etsy.get_listing_inventory(deployed.listing_id)

    offers = {
        tuple(value.values[0] for value in product.property_values): product.offerings[0].price
        for product in inventory.products
    }
    assert set(offers) == {
        (size, colour)
        for size in ("S", "M", "L", "XL", "XXL", "XXXL")
        for colour in ("Black", "Blue Jean", "Ivory", "Moss")
    }
    assert {str(price.to_money()) for price in offers.values() if price} == {"349 NOK"}
    assert None not in offers.values()
    both = {SIZE_PROPERTY, COLOUR_PROPERTY}
    assert set(inventory.price_on_property) == both
    assert set(inventory.quantity_on_property) == both
    assert set(inventory.sku_on_property) == both


def test_sizes_read_as_printifys_clothing_sizes_with_no_scale(deployed: Shop) -> None:
    """As on the shop's Printify listings: buyers see "S", not the standard property's
    "S US letter"."""
    product = deployed.etsy.get_listing_inventory(deployed.listing_id).products[0]

    names = {value.property_id: value.property_name for value in product.property_values}
    assert set(names) == {SIZE_PROPERTY, COLOUR_PROPERTY} == {513, 514}
    assert names[SIZE_PROPERTY] == "Clothing sizes"


def test_the_garments_attributes_are_set_as_printify_sets_them(deployed: Shop) -> None:
    """The fixture profile names none, so it gets Comfort Colors 1717's known ones."""
    assert deployed.attributes() == {
        "Material multi": ("Cotton",),
        "Sleeve length": ("Short sleeve",),
        "Neckline": ("Crew",),
    }
    assert {a.value_ids for _, a in deployed.etsy.property_writes} == {(102,), (2668,), (2678,)}


def test_a_profile_with_no_attributes_sets_none(shop: Shop) -> None:
    shop.edit_profile(etsy_attributes=[])

    shop.deploy()

    assert shop.etsy.property_writes == []


def test_the_questions_are_written_and_their_text_recorded_per_etsy_id(deployed: Shop) -> None:
    photo, name = deployed.etsy.get_personalization(deployed.listing_id)

    assert (photo.question_type, photo.question_text, photo.required) == (
        "unlabeled_upload",
        PHOTO["label"],
        True,
    )
    assert photo.max_allowed_files == 1, "Etsy refuses an upload question with no file limit"
    assert (name.question_type, name.max_allowed_characters) == ("text_input", 12)
    assert deployed.recorded_questions() == {
        photo.question_id: {"question": "photo", "text": PHOTO["label"]},
        name.question_id: {"question": "name", "text": NAME["label"]},
    }


# ------------------------------------------------------------ the next deploy

V_NECK = {"property_id": 325502675262, "name": "Neckline", "value_ids": [2679], "values": ["V"]}


@pytest.mark.parametrize(
    ("change", "works"),
    [
        (lambda _: None, []),
        (
            lambda shop: shop.edit(custom=_custom(PHOTO, {**NAME, "max_length": 20})),
            ["etsy_personalization"],
        ),
        (
            lambda shop: shop.edit(price_overrides={"black": {"S": "399 NOK"}}),
            ["etsy_inventory"],
        ),
        (lambda shop: shop.edit_profile(etsy_attributes=[V_NECK]), ["etsy_properties"]),
        # An attribute gone from Etsy is written again.
        (lambda shop: shop.etsy._properties.pop(shop.listing_id), ["etsy_properties"]),
        (
            lambda shop: shop.edit(media=_mockups("s2", "s1", "s1", "s1")),
            ["render", "etsy_media"],
        ),
    ],
    ids=["nothing", "question", "price", "attributes", "attributes-gone", "sample"],
)
def test_a_change_plans_only_its_own_stages(
    deployed: Shop, change: Callable[[Shop], object], works: list[str]
) -> None:
    change(deployed)

    assert deployed.working() == works


def test_a_second_deploy_updates_the_same_draft_and_keeps_a_reworded_question_on_record(
    deployed: Shop,
) -> None:
    """Etsy gives every question a new id on each write; an order placed
    before the rewording still names the old text (intake matches by it)."""
    deployed.edit(custom=_custom({**PHOTO, "label": "Your pet's photo"}, NAME))
    deployed.edit_profile(etsy_attributes=[V_NECK])

    deployed.deploy()

    assert len(deployed.etsy.created_drafts) == 1
    assert deployed.attributes()["Neckline"] == ("V",)
    texts = sorted(entry["text"] for entry in deployed.recorded_questions().values())
    assert texts == sorted([PHOTO["label"], NAME["label"], NAME["label"], "Your pet's photo"])


# ------------------------------------------------------------ refusals


def test_a_provider_with_no_production_partner_blocks_the_draft(workspace_root: Path) -> None:
    draft = Shop(workspace_root, partners=()).plan()["etsy_draft"]

    assert "Shop Manager" in (draft.blocked or "")


def test_a_custom_listing_on_a_hoodie_is_refused_at_plan(shop: Shop) -> None:
    """Etsy would take it into the T-shirts category with T-shirt sizes."""
    blueprint = shop.workspace.load_garment_profile("comfort-colors-1717").blueprint
    hoodie = {**blueprint.model_dump(), "title": "Unisex Heavy Blend Hooded Sweatshirt"}
    shop.edit_profile(blueprint=hoodie)

    blocked = shop.plan()["etsy_draft"].blocked

    assert (blocked or "").startswith("Custom designs work on T-shirts only for now")
    assert shop.etsy.created_drafts == []


class _PartnerDroppingEtsy(FakeEtsyListingClient):
    """Etsy accepting the partner id and leaving the draft with none."""

    def create_draft_listing(self, shop_id: int, draft: DraftListing) -> Listing:
        created = super().create_draft_listing(shop_id, draft)
        dropped = created.model_copy(update={"production_partners": ()})
        self.seed_listing(created.listing_id, **dropped.model_dump(exclude={"listing_id"}))
        return dropped


class _NoDeleteScopeEtsy(_PartnerDroppingEtsy):
    """A token granted before listings_d: Etsy answers the cleanup delete with 403."""

    def delete_listing(self, listing_id: int) -> None:
        raise EtsyAuthError("Etsy refused: the token lacks listings_d")


def test_a_draft_etsy_left_without_its_partner_fails_and_leaves_no_draft(
    workspace_root: Path,
) -> None:
    shop = Shop(workspace_root, _PartnerDroppingEtsy)

    error = str(shop.apply().error)

    assert "Monster Digital" in error
    assert "production partner" in error
    assert len(shop.etsy.created_drafts) == 1
    [deleted] = shop.etsy.deleted_listings
    assert shop.etsy.get_listing(deleted) is None
    assert etsy_listing_id(shop.lock) is None


def test_a_draft_without_its_partner_that_can_t_be_deleted_names_the_draft(
    workspace_root: Path,
) -> None:
    shop = Shop(workspace_root, _NoDeleteScopeEtsy)

    error = str(shop.apply().error)

    assert "production partner" in error
    assert "Delete draft" in error
    assert len(shop.etsy.created_drafts) == 1


@pytest.mark.parametrize("kind", ["stock", "custom"])
def test_a_listing_deployed_as_one_kind_cannot_switch_to_the_other(
    workspace_root: Path, kind: str
) -> None:
    if kind == "custom":
        ctx = Shop(workspace_root).ctx
        other: dict[str, Any] = {"kind": "stock", "custom": None}
    else:
        ctx = a_deployable_context(workspace_root)
        other = {"kind": "custom", "custom": _custom()}
    assert apply_listings(ctx, [LISTING], real_stages()).outcomes[0].ok
    edit_listing(workspace_root, **other)

    blocked = [plan.blocked for plan in _planned(ctx).values()]

    assert None not in blocked
    assert f"deployed as a {kind} listing" in (blocked[0] or "")


@pytest.mark.parametrize(
    ("kind", "lock", "says"),
    [
        ("stock", None, None),
        ("stock", {"remote": {PRODUCT_ID_KEY: "p-1"}}, "new listing to design per order"),
        (
            "custom",
            {"applied": {EtsyDraftStage.name: {}}},
            "Make a new listing for one design file",
        ),
        # Switched off its deployed kind: the deploy refuses it, so the way back stays open.
        ("custom", {"remote": {PRODUCT_ID_KEY: "p-1"}}, None),
    ],
    ids=["never-deployed", "stock-deployed", "custom-deployed", "switched-off"],
)
def test_the_editor_locks_the_kind_the_listing_deployed_as(
    workspace_root: Path, kind: Any, lock: dict[str, Any] | None, says: str | None
) -> None:
    workspace = Workspace.discover(root_override=workspace_root)
    if lock is not None:
        a_lock(**lock).write(workspace.lock_file(LISTING))

    reason = kind_lock(workspace, LISTING, kind)

    assert reason is None if says is None else says in (reason or "")


def test_a_question_record_that_doesn_t_read_is_skipped_not_raised(workspace_root: Path) -> None:
    """Intake reads every custom listing's record; one bad file mustn't stop it for all."""
    workspace = Workspace.discover(root_override=workspace_root)
    workspace.generated_file(LISTING).write_bytes(b"questions: [unclosed")

    assert recorded_questions(workspace, LISTING) == {}


# ------------------------------------------------------------ retiring, deleting, relinking


def test_retiring_a_live_custom_listing_deactivates_it_on_etsy(deployed: Shop) -> None:
    deployed.etsy.update_listing(0, deployed.listing_id, {"state": "active"})
    deployed.edit(lifecycle="retired")

    deployed.deploy()

    assert deployed.live().state == "inactive"


def test_deleting_a_draft_custom_listing_deletes_it_on_etsy(deployed: Shop) -> None:
    listing_id = deployed.listing_id
    deployed.edit(lifecycle="deleted")

    [retract] = deployed.deploy().stage_plans

    assert retract.actions[0].description == f"DELETE Etsy listing {listing_id}"
    assert deployed.etsy.get_listing(listing_id) is None
    assert not (deployed.root / "listings" / LISTING).exists()


class _DeletedListingEtsy(FakeEtsyListingClient):
    """Etsy after the seller deleted the draft there: every read of it is a 404."""

    def get_listing_inventory(self, listing_id: int) -> Any:
        if self.get_listing(listing_id) is None:
            raise EtsyApiError(404, error="Listing not found")
        return super().get_listing_inventory(listing_id)


@pytest.fixture
def deleted_on_etsy(workspace_root: Path) -> Shop:
    shop = Shop(workspace_root, _DeletedListingEtsy)
    shop.deploy()
    shop.etsy.delete_listing(shop.listing_id)
    return shop


def test_a_draft_deleted_on_etsy_is_named_at_plan_instead_of_a_404(deleted_on_etsy: Shop) -> None:
    plans = deleted_on_etsy.plan().values()

    [message] = {plan.blocked for plan in plans}
    assert (message or "").startswith("This listing was deleted on Etsy.")
    assert not any(plan.will_run for plan in plans)


def test_deleting_a_listing_already_deleted_on_etsy_wipes_it(deleted_on_etsy: Shop) -> None:
    deleted_on_etsy.edit(lifecycle="deleted")

    deleted_on_etsy.deploy()

    assert not (deleted_on_etsy.root / "listings" / LISTING).exists()


def test_create_it_again_makes_a_new_draft_on_the_next_deploy(deleted_on_etsy: Shop) -> None:
    shop, gone = deleted_on_etsy, deleted_on_etsy.listing_id

    relink_deleted(shop.workspace, LISTING, shop.etsy, "recreate")
    assert "etsy_listing_id" not in shop.lock.remote
    shop.deploy()

    assert shop.listing_id != gone
    assert len(shop.etsy.created_drafts) == 2


def test_unlink_leaves_the_listing_undeployed_with_no_etsy_ids(deleted_on_etsy: Shop) -> None:
    shop = deleted_on_etsy

    relink_deleted(shop.workspace, LISTING, shop.etsy, "unlink")

    assert not shop.workspace.lock_file(LISTING).exists()
    assert shop.workspace.load_listing(LISTING).kind == "custom"
    assert len(shop.etsy.created_drafts) == 1, "nothing happens until the next deploy"


def test_a_listing_etsy_still_has_cannot_be_recreated_or_unlinked(deployed: Shop) -> None:
    listing_id = deployed.listing_id

    with pytest.raises(ConflictError, match="has no Etsy listing that was deleted on"):
        relink_deleted(deployed.workspace, LISTING, deployed.etsy, "recreate")

    assert deployed.listing_id == listing_id


# ------------------------------------------------------------ mockups and their samples


def _ink(png: bytes) -> str:
    """Which proof's ink the picture shows: only the red one's, only the blue one's, or both."""
    pixels = np.asarray(Image.open(io.BytesIO(png)).convert("RGB")).astype(np.int32)
    red = bool(((pixels[..., 0] - pixels[..., 2]) > 80).any())
    blue = bool(((pixels[..., 2] - pixels[..., 0]) > 80).any())
    return {(True, False): "red", (False, True): "blue"}.get((red, blue), "both or neither")


def _black(sample: str) -> dict[str, Any]:
    [mockup] = _mockups(sample)
    return mockup


def test_each_mockup_uploads_the_proof_of_the_sample_it_chose(shop: Shop) -> None:
    shop.edit(media=_mockups("s1", "s2", "s1", "s2"))

    shop.deploy()

    assert [_ink(upload) for upload in shop.etsy.uploads] == ["red", "blue", "red", "blue"]


def test_a_mockup_whose_sample_was_removed_blocks_the_render(shop: Shop) -> None:
    shutil.rmtree(shop.root / "listings" / LISTING / "samples" / "s1")

    assert "Image 1: sample s1 was removed" in (shop.plan()["render"].blocked or "")


def test_two_mockups_of_one_scene_with_different_samples_render_and_upload_apart(
    shop: Shop,
) -> None:
    shop.edit(media=[_black("s1"), _black("s2")])

    snapshot = shop.plan()["render"].snapshot
    shop.deploy()

    scenes = ["flat-lay-01/black/s1-v1", "flat-lay-01/black/s2-v1"]
    assert snapshot is not None
    assert [(scene.scene, scene.entries) for scene in snapshot.scenes] == [
        (scenes[0], ("flat-lay-01-black",)),
        (scenes[1], ("flat-lay-01-black-2",)),
    ]
    assert list(shop.lock.applied["render"]["scenes"]) == scenes
    assert [_ink(upload) for upload in shop.etsy.uploads] == ["red", "blue"]


def test_changing_one_mockups_sample_replaces_only_its_etsy_image_in_place(shop: Shop) -> None:
    def images() -> list[int]:
        ranked = sorted(shop.live().images, key=lambda image: image.rank or 0)
        return [image.listing_image_id for image in ranked]

    shop.edit(media=[_black("s1"), _black("s1")])
    shop.deploy()
    first, second = images()
    uploaded = len(shop.etsy.uploads)

    media = yaml.safe_load(shop.workspace.listing_file(LISTING).read_bytes())["media"]
    media[1]["sample"] = {"id": "s2", "proof": "v1"}
    shop.edit(media=media)
    shop.deploy()

    [again] = shop.etsy.uploads[uploaded:]
    assert _ink(again) == "blue"
    kept, replaced = images()
    assert kept == first
    assert replaced != second
    manifest = shop.lock.applied["etsy_media"]["manifest"]
    assert [entry["ref"] for entry in manifest] == ["flat-lay-01-black", "flat-lay-01-black-2"]
