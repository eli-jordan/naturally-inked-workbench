"""What the app knows of each Pinterest sign-in beside its tokens (``KV_PINTEREST_AUTH``): which
one it is, whether Pinterest refused it, whether the seller was told, and until when Pinterest
wants no calls. The server and the CLI share it."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from pydantic import AwareDatetime, BaseModel

from etsy_listings.core.clients.pinterest.oauth import Environment
from etsy_listings.core.workspace.sqlite import KV_PINTEREST_AUTH
from etsy_listings.core.workspace.state_kv import KvStore
from etsy_listings.core.workspace.workspace import Workspace


class PinterestAuthIssue(BaseModel, extra="forbid", frozen=True):
    """Pinterest refused the sign-in, and only a new one helps."""

    reason: str
    at: AwareDatetime


class EnvironmentAuth(BaseModel, extra="forbid", frozen=True):
    generation: int = 0
    """Raised by every sign-in and every disconnect, so that what an earlier sign-in was still
    waiting for can be told apart and dropped."""
    issue: PinterestAuthIssue | None = None
    pushed_at: AwareDatetime | None = None
    """When the seller was told that this environment needs them. A sign-in clears it."""
    paused_until: AwareDatetime | None = None


class _AuthState(BaseModel, extra="forbid", frozen=True):
    production: EnvironmentAuth = EnvironmentAuth()
    sandbox: EnvironmentAuth = EnvironmentAuth()


_STATE = KvStore(KV_PINTEREST_AUTH, _AuthState, warn="as if no sign-in was ever refused")


def read(workspace: Workspace, environment: Environment) -> EnvironmentAuth:
    found = _STATE.read(workspace, _AuthState())
    return found.production if environment is Environment.PRODUCTION else found.sandbox


def update(
    workspace: Workspace,
    environment: Environment,
    change: Callable[[EnvironmentAuth], dict[str, object]],
) -> None:
    field = environment.value

    def changed(state: _AuthState) -> _AuthState:
        held: EnvironmentAuth = getattr(state, field)
        return state.model_copy(update={field: held.model_copy(update=change(held))})

    _STATE.update(workspace, _AuthState, changed)


def signed_in(workspace: Workspace, environment: Environment) -> None:
    """After the new tokens are written. A pause Pinterest asked for still stands."""
    _begin(workspace, environment, told_at=None)


def signed_out(workspace: Workspace, environment: Environment, *, now: datetime) -> None:
    """The seller's own doing, so nobody needs to tell them."""
    _begin(workspace, environment, told_at=now)


def _begin(workspace: Workspace, environment: Environment, *, told_at: datetime | None) -> None:
    update(
        workspace,
        environment,
        lambda held: {"generation": held.generation + 1, "issue": None, "pushed_at": told_at},
    )
