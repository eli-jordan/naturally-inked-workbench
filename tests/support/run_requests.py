"""A run request and the listings it resolves to, as ``Deployments.submit`` takes them."""

from __future__ import annotations

from etsy_listings.core.application.deploy.deployments import Conflict, Deployments
from etsy_listings.core.application.deploy.run import (
    BatchApplyRequest,
    BatchPlanRequest,
    ListingApplyRequest,
    ListingPlanRequest,
    Run,
    RunRequest,
    WorkspaceApplyRequest,
    WorkspacePlanRequest,
)

_TYPES: dict[tuple[str, str], type[RunRequest]] = {
    ("plan", "listings"): ListingPlanRequest,
    ("plan", "workspace"): WorkspacePlanRequest,
    ("plan", "batch"): BatchPlanRequest,
    ("apply", "listings"): ListingApplyRequest,
    ("apply", "workspace"): WorkspaceApplyRequest,
    ("apply", "batch"): BatchApplyRequest,
}

Asked = tuple[RunRequest, tuple[str, ...]]


def plan(*names: str, scope: str = "listings", **fields: object) -> Asked:
    named = {"listings": names} if scope == "listings" else {}
    return _TYPES["plan", scope](kind="plan", scope=scope, **named, **fields), names


def apply(*names: str, scope: str = "listings", expect: object = None, **fields: object) -> Asked:
    body = _TYPES["apply", scope](
        kind="apply", scope=scope, listings=names, expect=expect or {}, **fields
    )
    return body, names


def run_of(deployments: Deployments, asked: Asked) -> Run:
    result = deployments.submit(*asked)
    assert not isinstance(result, Conflict), result
    return result
