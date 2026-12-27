"""The stage's view of ``config/listing_validation.py``'s rules: the same checks,
raising a :class:`~etsy_listings.core.engine.stage.StageBlockedError` for an ``Issue``."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence

from etsy_listings.core.config import listing_validation as rules
from etsy_listings.core.config.artwork import DesignMap, Resolved, Tone, resolve
from etsy_listings.core.config.description import DescriptionConfig
from etsy_listings.core.config.garment_profile import GarmentProfile
from etsy_listings.core.config.listing import EtsyListingConfig, Listing
from etsy_listings.core.config.listing_validation import Issue
from etsy_listings.core.engine.stage import StageBlockedError
from etsy_listings.core.garment_shape.facts import GarmentShape, garment_shape
from etsy_listings.core.workspace.common_copy import CommonCopyError
from etsy_listings.core.workspace.workspace import Workspace


def concrete_description(
    config: EtsyListingConfig, compose: Callable[[DescriptionConfig], str]
) -> str:
    refuse(rules.check_copy_is_concrete(title=config.title, lead=config.description.lead))
    try:
        return compose(config.description)
    except CommonCopyError as exc:
        raise StageBlockedError(str(exc)) from exc


def refuse(issues: Sequence[Issue]) -> None:
    """Raises the first blocking issue's message alone: the stage already attributes
    it, and ``tab`` names a UI tab a CLI user is not looking at."""
    blocking = next((issue for issue in issues if issue.severity == "block"), None)
    if blocking is not None:
        raise StageBlockedError(blocking.message)


def chosen_profile(workspace: Workspace, listing: Listing) -> GarmentProfile:
    refuse(rules.check_garment_profile_chosen(listing.garment_profile))
    return workspace.load_garment_profile(listing.garment_profile)


def custom_garment_shape(listing: Listing, profile: GarmentProfile) -> GarmentShape:
    """The shape a custom stage writes the listing's garment as, or why it has none."""
    refuse(rules.check_custom_garment("custom", listing.garment_profile, profile))
    shape = garment_shape(profile)
    assert shape is not None, "a garment with no shape is refused for a custom listing"
    return shape


def resolved_design(
    design: DesignMap, colour: str | None, tones: Mapping[str, Tone], *, where: str
) -> Resolved:
    resolution = resolve(design, colour, tones)
    if isinstance(resolution, Resolved):
        return resolution
    subject = f"colour {colour!r}" if colour is not None else "a scene that names no colour"
    raise StageBlockedError(
        f"{where}: no design resolves for {subject}. Check the listing's design: and the "
        f"colours this template depicts."
    )
