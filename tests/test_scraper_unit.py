import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.mcp_server import _sanitize_filename
from app.scraper import CendojHttpError, CendojScraper, ScraperBusyError, scraper_slot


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


def test_validate_pdf_url_allows_only_poderjudicial():
    valid = CendojScraper.validate_pdf_url(
        "  https://www.poderjudicial.es/search/AN/openDocument/abc/20261223  "
    )
    assert valid == "https://www.poderjudicial.es/search/AN/openDocument/abc/20261223"
    assert CendojScraper.validate_pdf_url("https://poderjudicial.es/search/indexAN.jsp").startswith("https://")

    for bad_url in (
        "",
        "   ",
        "file:///etc/passwd",
        "javascript:alert(1)",
        "http://169.254.169.254/latest/meta-data/",
        "http://127.0.0.1:8000/api/status",
        "https://evil.com/www.poderjudicial.es",
        "https://poderjudicial.es.evil.com/doc.pdf",
        "https://user:pass@www.poderjudicial.es/doc.pdf",
    ):
        with pytest.raises(ValueError):
            CendojScraper.validate_pdf_url(bad_url)


def test_normalize_jurisdiccion_handles_aliases_and_rejects_invalid():
    assert CendojScraper.normalize_jurisdiccion(
        ["Contencioso-Administrativo", "contencioso", "CIVIL", "Laboral", "Especial"]
    ) == ["CONTENCIOSO", "CIVIL", "SOCIAL", "ESPECIAL"]

    with pytest.raises(ValueError, match="Jurisdicción no válida"):
        CendojScraper.normalize_jurisdiccion(["Mercantil"])


def test_normalize_localizacion_handles_accents_aliases_and_rejects_invalid():
    assert CendojScraper.normalize_localizacion(
        ["Andalucia", "Cataluna", "Pais Vasco", "Valencia", "Castilla-La Mancha", "Islas Baleares", "Madrid"]
    ) == [
        "chkCOM_ANDALUCÍA",
        "chkCOM_CATALUÑA",
        "chkCOM_PAÍS_VASCO",
        "chkCOM_COMUNIDAD_VALENCIANA",
        "chkCOM_CASTILLA_LA_MANCHA",
        "chkCOM_BALEARES",
        "chkCOM_MADRID",
    ]

    with pytest.raises(ValueError, match="Localización no válida"):
        CendojScraper.normalize_localizacion(["Valladolid"])


def test_validate_search_params_dates_page_and_empty():
    params = CendojScraper.validate_search_params(
        query="  cláusula suelo  ",
        fecha_desde="2026-01-05",
        fecha_hasta="31/12/2026",
        jurisdiccion=["Contencioso-Administrativo"],
        localizacion=["Pais Vasco"],
        page_num=2,
    )
    assert params["query"] == "cláusula suelo"
    assert params["formatted_desde"] == "05/01/2026"
    assert params["formatted_hasta"] == "31/12/2026"
    assert params["jur_values"] == ["CONTENCIOSO"]
    assert params["loc_ids"] == ["chkCOM_PAÍS_VASCO"]

    with pytest.raises(ValueError, match="al menos un criterio"):
        CendojScraper.validate_search_params()

    with pytest.raises(ValueError, match="mayor o igual a 1"):
        CendojScraper.validate_search_params(query="test", page_num=0)

    with pytest.raises(ValueError, match="Formato de fecha_desde"):
        CendojScraper.validate_search_params(query="test", fecha_desde="2026/13/45")

    with pytest.raises(ValueError, match="no puede ser posterior"):
        CendojScraper.validate_search_params(query="test", fecha_desde="2026-12-31", fecha_hasta="2026-01-01")


def test_sanitize_filename_prevents_traversal_and_hidden_names():
    assert _sanitize_filename("../../../etc/passwd", "fallback", ".pdf") == "passwd.pdf"
    assert _sanitize_filename("..", "fallback", ".pdf") == "fallback.pdf"
    assert _sanitize_filename("///", "fallback", ".md") == "fallback.md"
    assert _sanitize_filename(".pdf", "fallback", ".pdf") == "fallback.pdf"
    assert _sanitize_filename("sentencia_123.pdf", "fallback", ".pdf") == "sentencia_123.pdf"
    assert _sanitize_filename("mi informe!.md", "fallback", ".md") == "miinforme.md"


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
    fake_page.fill.assert_not_awaited()


def test_search_fails_fast_on_http_503_and_none_response():
    scraper = CendojScraper(headless=True)
    fake_page = AsyncMock()
    scraper.page = fake_page

    fake_page.goto = AsyncMock(return_value=SimpleNamespace(status=503))
    with pytest.raises(CendojHttpError) as exc_503:
        asyncio.run(scraper.search(query="test"))
    assert exc_503.value.status_code == 503
    fake_page.fill.assert_not_awaited()

    fake_page.goto = AsyncMock(return_value=None)
    with pytest.raises(CendojHttpError) as exc_none:
        asyncio.run(scraper.search(query="test"))
    assert exc_none.value.status_code == 0
    fake_page.fill.assert_not_awaited()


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
        asyncio.run(
            scraper.download_pdf_bytes("https://www.poderjudicial.es/search/AN/openDocument/test/20261223")
        )

    assert exc_info.value.status_code == 403
    container_page.close.assert_awaited_once()
    download_page.close.assert_awaited_once()


def test_download_pdf_bytes_rejects_non_pdf_html_payload(monkeypatch):
    scraper = CendojScraper(headless=True)
    container_page = AsyncMock()
    container_page.goto = AsyncMock(return_value=SimpleNamespace(status=500))
    download_page = AsyncMock()
    download_page.expect_download = lambda timeout=25000: (_ for _ in ()).throw(RuntimeError("no download"))

    context = AsyncMock()
    context.new_page = AsyncMock(side_effect=[container_page, download_page])
    context.cookies = AsyncMock(return_value=[])
    scraper.context = context

    class FakeHtmlClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def get(self, url):
            return SimpleNamespace(status_code=200, content=b"<html><body>Error page " + b"x" * 200 + b"</body></html>")

    monkeypatch.setattr("app.scraper.httpx.AsyncClient", FakeHtmlClient)

    with pytest.raises(RuntimeError, match="PDF válido"):
        asyncio.run(
            scraper.download_pdf_bytes("https://www.poderjudicial.es/search/AN/openDocument/test/20261223")
        )


def test_scraper_slot_enforces_concurrency_limit(monkeypatch):
    monkeypatch.setenv("CENDOJ_MAX_CONCURRENCY", "1")

    async def run():
        async with scraper_slot(timeout=1.0):
            with pytest.raises(ScraperBusyError):
                async with scraper_slot(timeout=0.05):
                    pass

    asyncio.run(run())
