"""Every stand-in for a real client answers each of its calls itself. A call it
inherits would run the real request code without a transport."""

from __future__ import annotations

import pytest

from etsy_listings.core.application.simulator.clients import (
    StoredPrintifyOrderClient,
    StoredReceiptClient,
    StoredReviewClient,
)
from etsy_listings.core.clients.etsy.fakes import (
    FakeEtsyListingClient,
    FakeEtsyMarketClient,
    FakeEtsyReceiptClient,
    FakeEtsyReviewClient,
    FakeEtsyShopClient,
)
from etsy_listings.core.clients.etsy.listings import EtsyListingClient
from etsy_listings.core.clients.etsy.market import EtsyMarketClient
from etsy_listings.core.clients.etsy.receipts import EtsyReceiptClient
from etsy_listings.core.clients.etsy.reviews import EtsyReviewClient
from etsy_listings.core.clients.etsy.shops import EtsyShopClient
from etsy_listings.core.clients.printify.cache import CachedCatalogClient
from etsy_listings.core.clients.printify.catalog import CatalogClient
from etsy_listings.core.clients.printify.fakes import (
    FakeCatalogClient,
    FakePrintifyClient,
    FakePrintifyOrderClient,
)
from etsy_listings.core.clients.printify.orders import PrintifyOrderClient
from etsy_listings.core.clients.printify.products import PrintifyClient
from etsy_listings.core.market.cache import CachedEtsyMarketClient


@pytest.mark.parametrize(
    ("double", "real"),
    [
        (FakeEtsyListingClient, EtsyListingClient),
        (FakeEtsyMarketClient, EtsyMarketClient),
        (CachedEtsyMarketClient, EtsyMarketClient),
        (FakeEtsyReceiptClient, EtsyReceiptClient),
        (StoredReceiptClient, EtsyReceiptClient),
        (FakeEtsyReviewClient, EtsyReviewClient),
        (StoredReviewClient, EtsyReviewClient),
        (FakeEtsyShopClient, EtsyShopClient),
        (FakeCatalogClient, CatalogClient),
        (CachedCatalogClient, CatalogClient),
        (FakePrintifyClient, PrintifyClient),
        (FakePrintifyOrderClient, PrintifyOrderClient),
        (StoredPrintifyOrderClient, PrintifyOrderClient),
    ],
)
def test_a_double_inherits_no_call(double: type, real: type) -> None:
    calls = [name for name in dir(real) if not name.startswith("_")]

    assert [name for name in calls if getattr(double, name) is getattr(real, name)] == []
