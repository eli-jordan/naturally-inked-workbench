from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, override

from pydantic import BaseModel

# jscpd:ignore-start -- S05/S07: the Etsy stages import the same engine names; a shared
# re-export would hide each stage's dependencies.
from etsy_listings.core.clients.etsy.models import Listing as EtsyListing
from etsy_listings.core.clients.etsy.shopcatalog import EtsyShopCatalog
from etsy_listings.core.engine.change import (
    Change,
    Drift,
    FieldChange,
    Verdict,
    drift,
    scalar,
    sequence,
)
from etsy_listings.core.engine.context import RunContext
from etsy_listings.core.engine.lock import Lockfile
from etsy_listings.core.engine.stage import Stage, StageApplyResult
from etsy_listings.core.engine.stages.etsy_settings import EtsySettings, WantedSettings
from etsy_listings.core.engine.stages.etsy_target import (
    etsy_listing_id,
    require_etsy_listing_id,
    require_etsy_shop,
)
from etsy_listings.core.engine.stages.gates import chosen_profile, concrete_description

# jscpd:ignore-end -- dependencies stay explicit in each stage.

NO_SHOP_CONSEQUENCE = "this listing's copy and settings cannot be patched on Etsy"


class ReturnPolicyApplied(BaseModel, extra="ignore", frozen=True):
    accepts_returns: bool
    accepts_exchanges: bool
    within_days: int | None = None

    def describe(self) -> str:
        """Mirrors :meth:`~etsy_listings.core.clients.etsy.models.ReturnPolicy.describe`:
        Etsy gives a return policy no title, so drift is labelled with this."""
        accepted = [
            name
            for name, allowed in (
                ("returns", self.accepts_returns),
                ("exchanges", self.accepts_exchanges),
            )
            if allowed
        ]
        if not accepted:
            return "no returns or exchanges"
        within = f" within {self.within_days} days" if self.within_days else ""
        return f"{' and '.join(accepted)}{within}"


class AppliedEtsyListing(BaseModel, extra="ignore", frozen=True):
    title: str
    description: str
    tags: tuple[str, ...]
    materials: tuple[str, ...]
    shop_section: str | None = None
    shop_section_id: int | None = None
    shipping_profile: str
    shipping_profile_id: int
    return_policy: ReturnPolicyApplied
    return_policy_id: int
    who_made: str
    when_made: str
    is_supply: bool
    production_partners: tuple[str, ...] = ()
    production_partner_ids: tuple[int, ...] = ()
    should_auto_renew: bool
    state: Literal["active", "inactive"] | None = None
    """``None`` until this stage pauses or resumes the listing: first publish
    does not, and a remote pause is not adopted."""


@dataclass(frozen=True)
class EtsyListingDesired:
    document: AppliedEtsyListing
    catalog: EtsyShopCatalog | None = None
    """Lets :func:`_drift` label a live id from what ``desired()`` already
    fetched; its lookups issue no request, so ``plan()`` stays pure."""

    def patch_body(self) -> dict[str, object]:
        body = self.document.model_dump(
            mode="json",
            include={*_SCALARS, *_SEQUENCES, "production_partner_ids"},
            exclude_none=True,
        )
        if not self.document.production_partner_ids:
            del body["production_partner_ids"]
        return body


class EtsyListingFacts(BaseModel, frozen=True):
    """One side of the review, its section and shipping profile named rather than left as ids."""

    title: str | None = None
    description: str | None = None
    tags: tuple[str, ...] = ()
    materials: tuple[str, ...] = ()
    shop_section: str | None = None
    shipping_profile: str | None = None


class EtsyListingSnapshot(BaseModel, frozen=True, use_attribute_docstrings=True):
    desired: EtsyListingFacts
    live: EtsyListingFacts | None
    """``None`` for a listing with no Etsy id at all, not an empty one."""


class EtsyListingStage(Stage[EtsyListingDesired, AppliedEtsyListing, EtsyListing]):
    name = "etsy_listing"
    applied_model = AppliedEtsyListing

    @override
    def desired(
        self, ctx: RunContext, listing: str, applied: AppliedEtsyListing | None
    ) -> EtsyListingDesired:
        workspace = ctx.workspace
        require_etsy_shop(ctx, consequence=NO_SHOP_CONSEQUENCE)

        config = workspace.load_listing(listing)
        profile = chosen_profile(workspace, config)
        description = concrete_description(config.etsy, workspace.compose_description)

        listing_defaults = workspace.defaults.etsy.listing_defaults
        settings = EtsySettings.of(ctx).resolve(
            WantedSettings.of(config, profile, listing_defaults), consequence=NO_SHOP_CONSEQUENCE
        )
        section, policy, partner = (
            settings.section,
            settings.return_policy,
            settings.production_partner,
        )
        document = AppliedEtsyListing(
            title=config.etsy.title,
            description=description,
            tags=tuple(config.etsy.tags),
            materials=tuple(profile.materials),
            shop_section=section.title if section is not None else None,
            shop_section_id=section.shop_section_id if section is not None else None,
            shipping_profile=settings.shipping_profile.title,
            shipping_profile_id=settings.shipping_profile.shipping_profile_id,
            return_policy=ReturnPolicyApplied(
                accepts_returns=bool(policy.accepts_returns),
                accepts_exchanges=bool(policy.accepts_exchanges),
                within_days=policy.return_deadline,
            ),
            return_policy_id=policy.return_policy_id,
            who_made=listing_defaults.who_made,
            when_made=listing_defaults.when_made,
            is_supply=listing_defaults.is_supply,
            production_partners=(partner.partner_name or "",) if partner is not None else (),
            production_partner_ids=(partner.production_partner_id,) if partner is not None else (),
            should_auto_renew=(config.etsy.renewal or listing_defaults.renewal) == "auto",
            state=_desired_state(config.lifecycle, applied),
        )
        return EtsyListingDesired(document=document, catalog=settings.catalog)

    @override
    def read_live(
        self, ctx: RunContext, listing: str, lock: Lockfile, applied: AppliedEtsyListing | None
    ) -> EtsyListing | None:
        """Reads the *unscoped* `GET /v3/application/listings/{id}`: the
        shop-scoped path 404s on `GET` (measured)."""
        del applied
        listing_id = etsy_listing_id(lock)
        if listing_id is None:
            return None
        return ctx.read_etsy_listing(listing_id)

    @override
    def plan(
        self,
        desired: EtsyListingDesired,
        applied: AppliedEtsyListing | None,
        live: EtsyListing | None,
    ) -> Verdict:
        if applied is None:
            return Verdict.work(
                "this listing has never been patched -- writing its copy and settings"
            )
        changes = _changes(desired.document, applied)
        return Verdict.reconcile(
            edited="the listing's copy or settings changed" if changes else None,
            drifted="Etsy disagrees with what was last applied -- re-asserting",
            changes=changes,
            drift=_drift(applied, live, desired.catalog),
        )

    @override
    def snapshot(
        self, desired: EtsyListingDesired, live: EtsyListing | None
    ) -> EtsyListingSnapshot:
        desired_facts = EtsyListingFacts.model_validate(desired.document, from_attributes=True)
        live_facts = None
        if live is not None:
            catalog = desired.catalog
            live_facts = EtsyListingFacts(
                title=live.title,
                description=live.description,
                tags=live.tags,
                materials=live.materials,
                shop_section=catalog.shop_section_title(live.shop_section_id) if catalog else None,
                shipping_profile=(
                    catalog.shipping_profile_title(live.shipping_profile_id) if catalog else None
                ),
            )
        return EtsyListingSnapshot(desired=desired_facts, live=live_facts)

    @override
    def apply(
        self,
        ctx: RunContext,
        desired: EtsyListingDesired,
        applied: AppliedEtsyListing | None,
        live: EtsyListing | None,
        lock: Lockfile,
    ) -> StageApplyResult:
        del applied
        listing_id = require_etsy_listing_id(lock, to="patch the listing")

        shop_id = ctx.workspace.defaults.etsy.require_shop_id()
        ctx.emit(f"patching Etsy listing {listing_id}")
        body = desired.patch_body()
        # Birth-only: Etsy will not re-draft, and activating a draft is
        # Shop Manager's. A desired state computed from
        # yaml must not ride along on a listing that is still a draft.
        if live is not None and live.state == "draft":
            body.pop("state", None)
        ctx.require_etsy().update_listing(shop_id, listing_id, body)

        return StageApplyResult(applied=desired.document.model_dump(mode="json"))


def _desired_state(
    lifecycle: str | None, applied: AppliedEtsyListing | None
) -> Literal["active", "inactive"] | None:
    if lifecycle == "retired":
        return "inactive"
    if lifecycle == "renew":
        return "active"
    if lifecycle is None and applied is not None and applied.state == "inactive":
        return "active"
    return None


_SCALARS = (
    "title",
    "description",
    "shop_section_id",
    "shipping_profile_id",
    "return_policy_id",
    "who_made",
    "when_made",
    "is_supply",
    "should_auto_renew",
    "state",
)
_SEQUENCES = ("tags", "materials")


def _changes(wanted: AppliedEtsyListing, was: AppliedEtsyListing) -> tuple[Change, ...]:
    changes: list[Change] = []
    for path in _SCALARS:
        change = scalar(path, getattr(wanted, path), getattr(was, path))
        if change is not None:
            changes.append(change)
    for path in _SEQUENCES:
        list_change = sequence(path, list(getattr(wanted, path)), list(getattr(was, path)))
        if list_change is not None:
            changes.append(list_change)
    if set(wanted.production_partner_ids) != set(was.production_partner_ids):
        changes.append(
            FieldChange(
                path="production_partner_ids",
                before=sorted(was.production_partner_ids),
                after=sorted(wanted.production_partner_ids),
            )
        )
    return tuple(changes)


def _drift(
    was: AppliedEtsyListing | None, live: EtsyListing | None, catalog: EtsyShopCatalog | None
) -> tuple[Drift, ...]:
    """Includes Printify re-attaching its own shipping profile after a
    republish. ``catalog`` names only the live side's ids: ``was`` stores a
    name beside each id it resolved."""
    if was is None or live is None:
        return ()
    found = (
        *_field_drifts(was, live),
        *_id_drifts(was, live, catalog),
        _partner_drift(was, live),
    )
    return tuple(each for each in found if each is not None)


def _field_drifts(was: AppliedEtsyListing, live: EtsyListing) -> list[Drift | None]:
    return [
        drift(path, getattr(was, path), getattr(live, path))
        for path in (
            "title",
            "who_made",
            "when_made",
            "is_supply",
            "should_auto_renew",
            "description",
        )
    ]


def _id_drifts(
    was: AppliedEtsyListing, live: EtsyListing, catalog: EtsyShopCatalog | None
) -> list[Drift | None]:
    return [
        drift(
            "shop_section_id",
            was.shop_section_id,
            live.shop_section_id,
            last_applied_label=was.shop_section,
            live_label=catalog.shop_section_title(live.shop_section_id) if catalog else None,
        ),
        drift(
            "shipping_profile_id",
            was.shipping_profile_id,
            live.shipping_profile_id,
            last_applied_label=was.shipping_profile,
            live_label=catalog.shipping_profile_title(live.shipping_profile_id)
            if catalog
            else None,
        ),
        drift(
            "return_policy_id",
            was.return_policy_id,
            live.return_policy_id,
            last_applied_label=was.return_policy.describe(),
            live_label=catalog.return_policy_label(live.return_policy_id) if catalog else None,
        ),
    ]


def _partner_drift(was: AppliedEtsyListing, live: EtsyListing) -> Drift | None:
    live_partner_ids = {p.production_partner_id for p in live.production_partners}
    if set(was.production_partner_ids) == live_partner_ids or not live.production_partners:
        # Etsy returns no partners for "not returned" and "cleared" alike.
        return None
    live_names = sorted(
        partner.partner_name or str(partner.production_partner_id)
        for partner in live.production_partners
    )
    return Drift(
        path="production_partner_ids",
        last_applied=sorted(was.production_partner_ids),
        live=sorted(live_partner_ids),
        last_applied_label=", ".join(sorted(was.production_partners)) or None,
        live_label=", ".join(live_names) or None,
    )
