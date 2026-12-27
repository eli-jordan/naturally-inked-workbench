"""Listing-template endpoints.

``GET /draft`` is declared before ``GET /{name}``, so ``draft`` is refused as a
name: a template called that could be created and never opened."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from fastapi.responses import Response

from etsy_listings.core.application import listing_template_library as library
from etsy_listings.core.application.listing_template_library import (
    ListingTemplateView,
    TemplateSave,
)
from etsy_listings.core.batches import BatchRecords
from etsy_listings.core.workspace.workspace import Workspace
from etsy_listings.server.api.app_state import App, Shop
from etsy_listings.server.api.editor_projections import editor_detail
from etsy_listings.server.api.schemas import (
    CreateListingTemplateRequest,
    ListingTemplateDetail,
    ListingTemplateSaveResult,
    ListingTemplateSummary,
    PixelSize,
    RenameListingRequest,
    from_object,
)

router = APIRouter(prefix="/api/listing-templates", tags=["listing-templates"])


def _detail(workspace: Workspace, view: ListingTemplateView) -> ListingTemplateDetail:
    return editor_detail(ListingTemplateDetail, workspace, view.template, view)


def _save_result(workspace: Workspace, outcome: TemplateSave) -> ListingTemplateSaveResult:
    return ListingTemplateSaveResult(
        saved=outcome.saved,
        issues=outcome.issues,
        field_errors=outcome.field_errors,
        template=_detail(workspace, outcome.template) if outcome.template is not None else None,
    )


@router.get("")
def list_listing_templates(workspace: Shop, services: App) -> list[ListingTemplateSummary]:
    """Every listing template, as its card on the Listing templates page shows
    it (UI doc §2)."""
    return [
        from_object(
            ListingTemplateSummary,
            card,
            colour_count=len(card.template.colors),
            media=card.template.media,
            design_minimum=PixelSize(width=card.design_minimum[0], height=card.design_minimum[1])
            if card.design_minimum is not None
            else None,
        )
        for card in library.list_listing_templates(workspace, batches=services.batch_store)
    ]


@router.get("/draft")
def listing_template_draft(
    workspace: Shop, from_listing: str | None = None, from_template: str | None = None
) -> ListingTemplateDetail:
    """The template Save as listing template or Clone would write, written
    nowhere: what the *name it* page shows before the seller commits a name
    (UI doc §1)."""
    view = library.draft_listing_template(
        workspace, library.DraftOrigin(listing=from_listing, template=from_template)
    )
    return _detail(workspace, view)


@router.post("")
def create_listing_template(
    workspace: Shop, body: CreateListingTemplateRequest
) -> ListingTemplateSaveResult:
    """Naming the draft is what writes it."""
    outcome = library.create_listing_template(
        workspace,
        body.name,
        library.DraftOrigin(listing=body.from_listing, template=body.from_template),
        document=body.document,
    )
    return _save_result(workspace, outcome)


@router.get("/{name}")
def get_listing_template(workspace: Shop, name: str) -> ListingTemplateDetail:
    view = library.read_listing_template(workspace, name)
    return _detail(workspace, view)


@router.put("/{name}")
def put_listing_template(
    workspace: Shop, name: str, body: dict[str, Any]
) -> ListingTemplateSaveResult:
    """Write the whole document only if it is complete. A malformed or
    incomplete one leaves ``template.yaml`` byte-for-byte as it was, so the
    server always holds the last complete version; the listing-template editor
    keeps the unsaved values on its side."""
    outcome = library.edit_listing_template(workspace, name, body)
    return _save_result(workspace, outcome)


@router.post("/{name}/rename")
def rename_listing_template(
    workspace: Shop, services: App, name: str, body: RenameListingRequest
) -> ListingTemplateDetail:
    """Move a listing template, whole, to a new name. The staging sessions
    and batches made from it follow it."""
    library.rename_listing_template(
        workspace,
        name,
        body.new_name,
        records=BatchRecords(services.staging_store, services.batch_store),
    )
    view = library.read_listing_template(workspace, body.new_name)
    return _detail(workspace, view)


@router.delete("/{name}", status_code=204)
def delete_listing_template(workspace: Shop, name: str) -> Response:
    """Allowed whatever was made from it: batches keep their own frozen copy,
    and a listing never had a link to it (spec, *Completeness and editing*)."""
    library.delete_listing_template(workspace, name)
    return Response(status_code=204)
