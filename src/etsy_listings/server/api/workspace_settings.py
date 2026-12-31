from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Header, Request
from fastapi.responses import JSONResponse

from etsy_listings.core.application import (
    settings_save,
    template_position_impact,
    workspace_settings,
)
from etsy_listings.core.application.orders import provider_balances, t3_project
from etsy_listings.core.application.template_position_impact import LimitsImpact
from etsy_listings.core.application.yaml_documents import DocumentView
from etsy_listings.core.clients.etsy.listings import CUSTOM_PROCESSING_DAYS
from etsy_listings.core.config.errors import ConfigLoadError
from etsy_listings.core.config.settings import (
    DEFAULT_PROVIDERS,
    Settings,
    SettingsProblem,
)
from etsy_listings.server.api import app_state
from etsy_listings.server.api.app_state import App, Shop
from etsy_listings.server.api.refusal_status import SaveRefusal, loading_config, patching
from etsy_listings.server.api.schemas import (
    ProcessingTime,
    ProviderBalances,
    T3ProjectStatus,
    TemplatePositionImpactRequest,
    WorkspaceSettingsChanges,
    WorkspaceSettingsResponse,
    from_object,
)

router = APIRouter(prefix="/api/admin/settings", tags=["admin"])


def _response(view: DocumentView[Settings]) -> WorkspaceSettingsResponse:
    """Every section the Admin page edits, defaults included."""
    return from_object(
        WorkspaceSettingsResponse,
        view.model,
        revision=view.revision,
        concurrency=view.model.batch_ai.concurrency,
        weights=view.model.market_seo.weights.model_dump(),
        default_weights=workspace_settings.default_weights(),
        providers=list(view.model.ai.providers)
        + [
            default.model_copy(update={"enabled": False})
            for default in DEFAULT_PROVIDERS
            if default.name not in {p.name for p in view.model.ai.providers}
        ],
        step_limit_minutes=view.model.ai.step_limit_minutes,
        run_limit_minutes=view.model.ai.run_limit_minutes,
        custom_processing=ProcessingTime(
            min_days=CUSTOM_PROCESSING_DAYS[0], max_days=CUSTOM_PROCESSING_DAYS[1]
        ),
    )


@router.get("")
def read_settings(services: App) -> WorkspaceSettingsResponse:
    with loading_config():
        return _response(workspace_settings.read_settings(services.workspace))


_PATHS = {
    "concurrency": workspace_settings.CONCURRENCY,
    "weights": workspace_settings.WEIGHTS,
    "providers": workspace_settings.PROVIDERS,
    "step_limit_minutes": workspace_settings.STEP_LIMIT,
    "run_limit_minutes": workspace_settings.RUN_LIMIT,
    "template_positions": workspace_settings.TEMPLATE_POSITIONS,
    "backup_destinations": workspace_settings.BACKUP_DESTINATIONS,
    "backup_interval_hours": workspace_settings.BACKUP_INTERVAL,
    "backup_retention": workspace_settings.BACKUP_RETENTION,
    "custom_designs": workspace_settings.CUSTOM_DESIGNS,
    "follow_ups": workspace_settings.FOLLOW_UPS,
    "notifications": workspace_settings.NOTIFICATIONS,
}
"""Each patch field to the settings.yaml key it writes."""


@router.patch("")
def edit_settings(
    request: Request,
    services: App,
    body: WorkspaceSettingsChanges,
    if_match: Annotated[str, Header()],
    background: BackgroundTasks,
) -> WorkspaceSettingsResponse:
    """Merge the fields sent into settings.yaml against the ``If-Match`` revision (``absent``
    while there is no file). Coverage jobs the save queues run after the response."""
    changes = {_PATHS[key]: value for key, value in body.model_dump(exclude_unset=True).items()}
    coordinators = settings_save.SettingsCoordinators(
        ai_queue=services.ai.queue,
        backups=services.backups,
        coverage=app_state.after_response(request, background),
    )
    with patching(_PATHS):
        view = settings_save.save_settings(
            services.workspace,
            expected_revision=if_match,
            changes=changes,
            coordinators=coordinators,
        )
    return _response(view)


@router.post("/template-positions/impact", response_model=LimitsImpact)
def template_positions_impact(
    services: App, body: TemplatePositionImpactRequest
) -> LimitsImpact | JSONResponse:
    """A read for Settings' confirmation: who the
    candidate limits would block, and which Marigold templates would need
    model inference to cover them."""
    limits = template_position_impact.candidate_limits(body.limits)
    impact = template_position_impact.template_position_impact(services.workspace, limits)
    if isinstance(impact, SettingsProblem):
        return JSONResponse(
            status_code=422,
            content=SaveRefusal(detail=impact.message).model_dump(),
        )
    return impact


def _status(request: Request, *, write: bool) -> T3ProjectStatus:
    workspace = app_state.workspace(request)
    root = workspace.root
    try:
        project = workspace.capture_settings().custom_designs.design_runs.t3_project
    except ConfigLoadError:
        project = None
    host = t3_project.agent_host(
        app_state.services(request).clients.cli_host,
        project=project,
        title=workspace.defaults.etsy.shop_name or root.name,
    )
    state = t3_project.set_up(root, host) if write else t3_project.check(root, host)
    return T3ProjectStatus(
        root=str(state.root),
        project=project,
        title=workspace.defaults.etsy.shop_name or root.name,
        ready=state.ready,
        gaps=list(state.gaps),
    )


@router.get("/t3-project")
def t3_project_status(request: Request) -> T3ProjectStatus:
    """Whether T3 Code has a project for the workspace, and whether it lets design runs find
    the skill and the ``t3`` command. Each run's brief names the repo and this app."""
    return _status(request, write=False)


@router.post("/t3-project/set-up")
def set_up_t3_project(request: Request) -> T3ProjectStatus:
    """Write what the T3 project lacks and can be written: the project itself (``t3 project add``
    with the shop's name), the skill link, the design runs note in ``AGENTS.md`` (imported by
    ``CLAUDE.md``), and ``.claude/settings.json``'s ``PATH``, with no checkout's
    ``naturally-inked-workbench`` or server address pinned. Answers what is still missing."""
    return _status(request, write=True)


@router.get("/provider-balances")
def read_provider_balances(workspace: Shop) -> ProviderBalances:
    """Kittl's and Kie's balances as the newest design run recorded them; the app can't read
    Kittl itself."""
    seen = provider_balances.last_seen(workspace)
    key_set = provider_balances.kie_key_set(workspace)
    if seen is None:
        return ProviderBalances(kie_key_set=key_set)
    return from_object(
        ProviderBalances,
        seen,
        kie_credits=None if seen.kie is None else seen.kie.credits,
        kie_key_set=key_set,
    )
