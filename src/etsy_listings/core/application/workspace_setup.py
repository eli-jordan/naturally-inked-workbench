from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from etsy_listings.core.ai.brief import default_brief_prompt_text
from etsy_listings.core.ai.market_queries import default_market_queries_prompt_text
from etsy_listings.core.ai.prompt import (
    PromptSync,
    backup_path,
    default_seo_prompt_text,
    sync_prompt,
)
from etsy_listings.core.application.yaml_documents import with_leaves
from etsy_listings.core.config.secrets import PRINTIFY_TOKEN_VAR
from etsy_listings.core.layers.seeds import POLAROID, seed_components, write_seed
from etsy_listings.core.workspace import layout, scaffold
from etsy_listings.core.workspace.atomic import write_yaml_atomic

WORKSPACE_DIRS: tuple[str, ...] = (
    layout.DESIGNS_DIR,
    layout.LISTINGS_DIR,
    layout.GARMENT_PROFILES_DIR,
    layout.PRICING_PLANS_DIR,
    layout.MOCKUP_TEMPLATES_DIR,
    layout.COMMON_MEDIA_DIR,
    layout.COMMON_COPY_DIR,
    layout.TEST_DESIGNS_DIR,
    layout.PROMPTS_DIR,
)
"""The directories a workspace is expected to have.

``.cache/`` is deliberately absent: it is created on demand by whatever writes
into it, and it is the one directory users are invited to delete. Creating it
here would suggest it is structural, which is exactly the misunderstanding
``plan``'s "is the output still there?" check exists to survive.
"""


def missing_directories(root: Path) -> tuple[str, ...]:
    return tuple(name for name in WORKSPACE_DIRS if not (root / name).is_dir())


def create_directories(root: Path) -> tuple[str, ...]:
    created = missing_directories(root)
    for name in created:
        (root / name).mkdir(parents=True, exist_ok=True)
    return created


def add_starter_component(root: Path) -> Path | None:
    """The Polaroid, while the workspace has no components folder: one the seller deleted
    doesn't come back."""
    folder = root / layout.GRAPHIC_COMPONENTS_DIR
    if folder.exists():
        return None
    path = folder / f"{POLAROID}.yaml"
    write_seed(path, seed_components()[POLAROID])
    return path


POD_DEFAULTS: dict[str, Any] = {
    "who_made": "someone_else",
    "when_made": "made_to_order",
    "is_supply": False,
    "renewal": "manual",
}
"""What every print-on-demand t-shirt listing answers (ADR-0028: the shirt
genuinely was made by another company), so a wizard can offer them as one
confirmation rather than four questions.

``who_made: someone_else`` requires a production partner attached to the
listing -- not enforced here, since resolving a *name* to a
partner needs the shop's live list, which `setup` may not be able to reach.
`plan` is where an unresolvable or missing partner blocks."""


@dataclass(frozen=True)
class SetupAnswers:
    printify_shop_id: int
    printify_shop_name: str
    preferred_print_provider: str | None
    currency: str
    who_made: str
    when_made: str
    is_supply: bool
    renewal: str
    etsy_shop_name: str | None = None
    etsy_shop_id: int | None = None
    etsy_shipping_profile: str | None = None
    """Free text: resolving the name needs `shops_r` and a bearer, which
    `setup` may not have, so `EtsyShopCatalog` resolves it at plan time."""
    etsy_return_policy: dict[str, Any] | None = None
    """The three terms, since Etsy gives a policy no title."""
    etsy_production_partner: str | None = None
    """By name; omitted when the shop has exactly one, and free text as
    ``etsy_shipping_profile`` is."""


def shop_yaml_document(answers: SetupAnswers, existing: dict[str, Any] | None) -> dict[str, Any]:
    """``existing`` with the answers: a key ``setup`` doesn't ask about stays, and so does the
    file's value for an answer that isn't known. A blank print provider is an answer: none."""
    defaults = "etsy.listing_defaults."
    leaves = {
        "printify.shop_name": answers.printify_shop_name,
        "printify.shop_id": answers.printify_shop_id,
        "printify.preferred_print_provider": answers.preferred_print_provider,
        "etsy.shop_name": answers.etsy_shop_name,
        "etsy.shop_id": answers.etsy_shop_id,
        "etsy.currency": answers.currency,
        f"{defaults}who_made": answers.who_made,
        f"{defaults}when_made": answers.when_made,
        f"{defaults}is_supply": answers.is_supply,
        f"{defaults}renewal": answers.renewal,
        f"{defaults}shipping_profile": answers.etsy_shipping_profile,
        f"{defaults}production_partner": answers.etsy_production_partner,
        f"{defaults}return_policy": answers.etsy_return_policy,
    }
    known = {
        key: answer
        for key, answer in leaves.items()
        if answer is not None or key == "printify.preferred_print_provider"
    }
    return with_leaves(existing or {}, known, none_removes=True)


SHOP_YAML_HEADER = """\
# This workspace's shop-wide configuration, written by `naturally-inked-workbench setup`.
#
# Safe to edit by hand, comments included -- a later `setup` run changes
# only the values it asks about and leaves the rest of the file as you wrote it.
#
# No credentials live here. Tokens and API keys are in .env, and the Etsy
# OAuth tokens in .auth/, both gitignored and both written by
# `naturally-inked-workbench auth`.
"""

FIELD_COMMENTS: dict[str, str] = {
    "printify": "Where products are created. `setup` reads these from your token.",
    "printify.shop_name": "the shop's name in Printify -- so the id below is checkable",
    "printify.shop_id": "every product call is scoped to this",
    "printify.preferred_print_provider": (
        "by name, not id; preselected by `new` when it offers this garment"
    ),
    "etsy": "The shop listings are published to, and the defaults every listing inherits.",
    "etsy.shop_name": "the shop's name on Etsy",
    "etsy.shop_id": "resolved from the name above",
    "etsy.currency": (
        "read from the Etsy shop; every price in this workspace must be written in it"
    ),
    "etsy.listing_defaults": (
        "every field a listing inherits -- override any of these in a listing's own etsy: block"
    ),
    "etsy.listing_defaults.who_made": (
        "i_did | someone_else | collective -- someone_else needs a production_partner below"
    ),
    "etsy.listing_defaults.when_made": "made_to_order for print-on-demand",
    "etsy.listing_defaults.is_supply": "false for a finished item",
    "etsy.listing_defaults.renewal": (
        "manual | auto -- whether a listing renews itself after four months"
    ),
    "etsy.listing_defaults.shipping_profile": (
        "by name, not id -- resolved against the shop's shipping profiles when a listing is planned"
    ),
    "etsy.listing_defaults.return_policy": (
        "by its terms, not an id -- Etsy gives the resource no title"
    ),
    "etsy.listing_defaults.production_partner": (
        "by name; omit if the shop has exactly one -- required alongside who_made: someone_else"
    ),
}
"""One line per field, in the file itself.

`shop.yaml` is the one file in a workspace people open by hand, and every
value in it is either an opaque number or a term of art from somebody's API.
A comment costs a line and saves a trip to the documentation."""


def render_shop_yaml(document: dict[str, Any]) -> str:
    """Comments are woven into ``safe_dump``'s output because optional keys
    come and go. An existing ``shop.yaml`` is never re-rendered."""
    dumped = yaml.safe_dump(document, sort_keys=False, allow_unicode=True)
    lines: list[str] = []
    ancestors: list[tuple[int, str]] = []
    for line in dumped.splitlines():
        indent = len(line) - len(line.lstrip(" "))
        comment = FIELD_COMMENTS.get(_dotted_path(line, indent, ancestors))
        if comment:
            if indent == 0:
                lines.append("")
            lines.append(f"{' ' * indent}# {comment}")
        lines.append(line)
    return SHOP_YAML_HEADER + "\n".join(lines) + "\n"


def _dotted_path(line: str, indent: int, ancestors: list[tuple[int, str]]) -> str:
    """Updates ``ancestors``, the ``(indent, key)`` stack, in place."""
    stripped = line.strip()
    if ":" not in stripped or stripped.startswith("-"):
        return ""
    key = stripped.split(":", 1)[0]
    if not key:
        return ""
    while ancestors and ancestors[-1][0] >= indent:
        ancestors.pop()
    path = ".".join([*(k for _, k in ancestors), key])
    ancestors.append((indent, key))
    return path


PACKAGED_PROMPTS: tuple[tuple[str, Callable[[], str], str], ...] = (
    (layout.SEO_PROMPT_FILE, default_seo_prompt_text, "AI SEO"),
    (layout.BRIEF_PROMPT_FILE, default_brief_prompt_text, "design brief"),
    (layout.MARKET_QUERIES_PROMPT_FILE, default_market_queries_prompt_text, "market queries"),
)
"""Every prompt `setup` ships: its file under ``prompts/``, its packaged
default, and the name a report gives it. A file in ``prompts/`` that is not
here is the seller's own and `setup` never touches it."""


@dataclass(frozen=True)
class PackagedPrompt:
    where: str
    label: str
    backup: str
    """Where a replaced prompt was kept, whether or not this run replaced it --
    a ``differs`` report names it as where ``--replace-prompts`` would put it."""
    outcome: PromptSync


def sync_packaged_prompts(root: Path, *, replace: bool) -> tuple[PackagedPrompt, ...]:
    outcomes: list[PackagedPrompt] = []
    for filename, default_text, label in PACKAGED_PROMPTS:
        path = root / layout.PROMPTS_DIR / filename
        outcomes.append(
            PackagedPrompt(
                where=f"{layout.PROMPTS_DIR}/{filename}",
                label=label,
                backup=f"{layout.PROMPTS_DIR}/{backup_path(path).name}",
                outcome=sync_prompt(path, default_text(), replace=replace),
            )
        )
    return tuple(outcomes)


def read_shop_document(root: Path) -> dict[str, Any] | None:
    path = root / layout.SHOP_FILE
    if not path.is_file():
        return None
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    return loaded if isinstance(loaded, dict) else None


def save_setup(
    root: Path,
    *,
    printify_token: str,
    answers: SetupAnswers,
    existing: dict[str, Any] | None,
) -> Path:
    scaffold.write_env_value(root, PRINTIFY_TOKEN_VAR, printify_token)
    # shop.yaml last: it is the file that makes the directory a workspace.
    path = root / layout.SHOP_FILE
    document = shop_yaml_document(answers, existing)
    write_yaml_atomic(path, document, new=lambda: render_shop_yaml(document))
    return path
