from typing import Any

from etsy_listings.core.application.listing_reads import ListingView
from etsy_listings.core.application.listing_template_library import ListingTemplateView
from etsy_listings.core.config.garment_profile import GarmentProfile
from etsy_listings.core.config.listing import Listing
from etsy_listings.core.config.listing_template import ListingTemplate
from etsy_listings.core.workspace.workspace import Workspace
from etsy_listings.server.api.schemas import EditorTabFields, from_object


def editor_detail[M: EditorTabFields](
    model: type[M],
    workspace: Workspace,
    document: Listing | ListingTemplate,
    view: ListingView | ListingTemplateView,
    **computed: object,
) -> M:
    """``document`` as its editor reads it: its own fields, ``view``'s and ``computed``."""
    return from_object(
        model,
        view,
        context={"currency": workspace.defaults.etsy.currency},
        **document.model_dump(mode="json"),
        **garment_fields(view.garment_profile),
        **computed,
    )


def garment_fields(profile: GarmentProfile | None) -> dict[str, Any]:
    return {
        "garment_materials": profile.materials if profile is not None else [],
        "garment_product_type": profile.blueprint.display_title if profile is not None else None,
        "garment_brand": profile.blueprint.brand if profile is not None else None,
        "garment_model": profile.blueprint.model if profile is not None else None,
    }
