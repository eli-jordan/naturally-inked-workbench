"""`setup`, driven with scripted answers, a fake Printify and, when given, a fake Etsy.

No terminal and no network. What a test asserts is the workspace left on disk
-- the files `new` and `plan` will actually read -- and what was asked and said
on the way, rather than the internal sequencing.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from etsy_listings.cli.setup import run_setup
from etsy_listings.core.application.shop_discovery import EtsyAccess
from etsy_listings.core.clients.etsy.fakes import FakeEtsyShopClient
from etsy_listings.core.clients.printify.fakes import FakePrintifyClient
from etsy_listings.core.clients.printify.models import Shop
from etsy_listings.core.config.defaults import Defaults
from etsy_listings.core.workspace.workspace import Workspace

from tests.support import scripted

MY_STORE = Shop(id=28819281, title="My new store", sales_channel="disconnected")

ANSWERS: scripted.Answers = {
    "token": "printify-token-abc",
    "currency": "NOK",
    "print provider": "Monster Digital",
    "print-on-demand defaults": True,
    "shipping profile": "",
    "production partner": "",
}
"""What the shortest run asks: one Printify shop, no Etsy credentials, the defaults taken."""


class SetupWizard:
    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root = root
        self._monkeypatch = monkeypatch
        self.script = scripted.Scripted({})
        self.tokens: list[str] = []
        """The tokens the latest run built a Printify client from."""

    def run(
        self,
        answers: scripted.Answers | None = None,
        *,
        shops: Sequence[Shop] = (MY_STORE,),
        printify: FakePrintifyClient | None = None,
        etsy: FakeEtsyShopClient | None = None,
        user_id: int | None = 99,
        **options: Any,
    ) -> scripted.Scripted:
        """One run, with ``answers`` over :data:`ANSWERS`. Without ``etsy`` the workspace has no
        Etsy credentials, the state before `auth` has run."""
        self.script = scripted.install(self._monkeypatch, {**ANSWERS, **(answers or {})})
        self.tokens = []
        client = printify or FakePrintifyClient(list(shops))

        def client_for(token: str) -> FakePrintifyClient:
            self.tokens.append(token)
            return client

        access = None if etsy is None else EtsyAccess(etsy, user_id)
        run_setup(self.root, client_factory=client_for, etsy_access=lambda _root: access, **options)
        return self.script

    @property
    def defaults(self) -> Defaults:
        """`shop.yaml` as every later command reads it."""
        return Workspace.discover(root_override=self.root).defaults

    def asked(self, fragment: str) -> bool:
        return any(fragment.lower() in question.lower() for question in self.script.asked)

    def offered(self, fragment: str) -> str:
        """What the one text prompt matching ``fragment`` arrived pre-filled with."""
        [default] = [
            default
            for question, default in self.script.defaults_offered.items()
            if fragment.lower() in question.lower()
        ]
        return default
