import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.scraper import CendojHttpError, CendojScraper


def test_build_user_agent_uses_browser_major_version():
    ua = CendojScraper._build_user_agent("161.0.8219.4")
    assert "Chrome/161.0.0.0" in ua
    assert "HeadlessChrome" not in ua


def test_build_user_agent_enforces_minimum_major():
    for raw_version in (None, "", "invalid", "120.0.0.0", "130.0.6723.58"):
        ua = CendojScraper._build_user_agent(raw_version)
        assert f"Chrome/{CendojScraper.MIN_CHROME_MAJOR}.0.0.0" in ua
        assert "HeadlessChrome" not in ua


def test_build_httpx_headers_match_chrome_major():
    scraper = CendojScraper(headless=True)
    scraper.chrome_major = 151
    scraper.user_agent = scraper._build_user_agent("151.0.7922.34")

    headers = scraper._build_httpx_headers()
    assert "Chrome/151.0.0.0" in headers["User-Agent"]
    assert "HeadlessChrome" not in headers["User-Agent"]
    assert 'v="151"' in headers["Sec-Ch-Ua"]
    assert headers["Sec-Fetch-Mode"] == "navigate"
    assert "es-ES" in headers["Accept-Language"]


def test_search_fails_fast_on_http_403():
    scraper = CendojScraper(headless=True)
    fake_page = AsyncMock()
    fake_page.goto = AsyncMock(return_value=SimpleNamespace(status=403))
    scraper.page = fake_page

    with pytest.raises(CendojHttpError) as exc_info:
        asyncio.run(scraper.search(query="contrato de arrendamiento"))

    assert exc_info.value.status_code == 403
    assert "403 Forbidden" in str(exc_info.value)
    fake_page.wait_for_load_state.assert_not_awaited()
    fake_page.focus.assert_not_awaited()


def test_search_fails_fast_on_http_503_and_none_response():
    scraper = CendojScraper(headless=True)
    fake_page = AsyncMock()
    scraper.page = fake_page

    fake_page.goto = AsyncMock(return_value=SimpleNamespace(status=503))
    with pytest.raises(CendojHttpError) as exc_503:
        asyncio.run(scraper.search(query="test"))
    assert exc_503.value.status_code == 503
    fake_page.focus.assert_not_awaited()

    fake_page.goto = AsyncMock(return_value=None)
    with pytest.raises(CendojHttpError) as exc_none:
        asyncio.run(scraper.search(query="test"))
    assert exc_none.value.status_code == 0
    fake_page.focus.assert_not_awaited()


def test_close_continues_cleanup_when_resource_fails():
    scraper = CendojScraper(headless=True)
    page = AsyncMock()
    page.close = AsyncMock(side_effect=RuntimeError("page already closed"))
    context = AsyncMock()
    browser = AsyncMock()
    playwright = AsyncMock()

    scraper.page = page
    scraper.context = context
    scraper.browser = browser
    scraper.playwright = playwright

    asyncio.run(scraper.close())

    context.close.assert_awaited_once()
    browser.close.assert_awaited_once()
    playwright.stop.assert_awaited_once()
    assert scraper.page is None
    assert scraper.context is None
    assert scraper.browser is None
    assert scraper.playwright is None


def test_download_pdf_bytes_closes_temp_pages_and_raises_http_error(monkeypatch):
    scraper = CendojScraper(headless=True)
    container_page = AsyncMock()
    container_page.goto = AsyncMock(return_value=SimpleNamespace(status=403))
    download_page = AsyncMock()
    download_page.goto = AsyncMock(side_effect=RuntimeError("download failed"))
    download_page.expect_download = lambda timeout=25000: (_ for _ in ()).throw(RuntimeError("no download"))

    context = AsyncMock()
    context.new_page = AsyncMock(side_effect=[container_page, download_page])
    context.cookies = AsyncMock(return_value=[])
    scraper.context = context

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            self.headers = kwargs.get("headers", {})

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def get(self, url):
            assert "HeadlessChrome" not in self.headers["User-Agent"]
            assert "Chrome/120" not in self.headers["User-Agent"]
            return SimpleNamespace(status_code=403, content=b"")

    monkeypatch.setattr("app.scraper.httpx.AsyncClient", FakeAsyncClient)

    with pytest.raises(CendojHttpError) as exc_info:
        asyncio.run(scraper.download_pdf_bytes("https://www.poderjudicial.es/search/AN/openDocument/test/20261223"))

    assert exc_info.value.status_code == 403
    container_page.close.assert_awaited_once()
    download_page.close.assert_awaited_once()
