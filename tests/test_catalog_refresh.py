"""A refresh that loses the course requirements must not take the advisor down.

Production, 2026-12-14 23:59: the API timed out, the refresh stored 625
listings with 0 categories, the catalog went not-ready and stayed that way
until the next hourly refresh, so the site showed Quick Match instead of Tanya.
"""
import asyncio
from dataclasses import replace

from advisor.catalog import Catalog
from tests.conftest import catalog_data


def test_refresh_without_course_requirements_keeps_the_last_good_copy():
    good = catalog_data()
    results = [good, replace(good, requirements={}, reviews=[])]

    async def fetch():
        return results.pop(0)

    catalog = Catalog(fetch, refresh_seconds=0)
    asyncio.run(catalog.refresh())
    asyncio.run(catalog.refresh())
    assert catalog.ready
    assert catalog.data is good


def test_first_load_without_course_requirements_is_retried_on_the_next_call():
    good = catalog_data()
    results = [replace(good, requirements={}), good]
    calls = []

    async def fetch():
        calls.append(1)
        return results.pop(0)

    catalog = Catalog(fetch, refresh_seconds=3600)
    asyncio.run(catalog.ensure_fresh())
    assert not catalog.ready
    asyncio.run(catalog.ensure_fresh())
    assert len(calls) == 2 and catalog.ready
