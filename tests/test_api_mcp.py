import asyncio
import os
import sys
import threading
import time

import httpx
import pytest
import uvicorn

from app.main import app, app_lifespan
from app.scraper import CendojHttpError, ScraperBusyError


def test_health_and_root_endpoints():
    async def run():
        async with app_lifespan(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport,
                base_url="https://mcp-cendoj.onrender.com",
            ) as client:
                r_root = await client.get("/")
                assert r_root.status_code == 200
                body = r_root.json()
                assert body["endpoints"]["mcp_streamable_http"] == "/mcp"
                assert body["endpoints"]["mcp_sse"] == "/mcp/sse"

                r_health = await client.get("/healthz")
                assert r_health.status_code == 200
                assert r_health.json() == {"status": "ok"}

                r_status = await client.get("/api/status")
                assert r_status.status_code == 200
                st = r_status.json()
                assert st["status"] == "healthy"
                assert "scraper" in st
                assert st["scraper"]["max_concurrency"] >= 1

    asyncio.run(run())


def test_api_validation_errors_return_400_or_422_without_launching_browser(monkeypatch):
    def fail_if_called(*args, **kwargs):
        raise AssertionError("CendojScraper should not be instantiated on invalid inputs")

    monkeypatch.setattr("app.main.CendojScraper.__init__", fail_if_called)

    async def run():
        async with app_lifespan(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
                # Empty search -> 400
                assert (await client.get("/api/search")).status_code == 400
                # Invalid jurisdiction -> 400
                assert (await client.get("/api/search", params={"query": "test", "jurisdiccion": "Invalida"})).status_code == 400
                # Invalid location -> 400
                assert (await client.get("/api/search", params={"query": "test", "localizacion": "Narnia"})).status_code == 400
                # Invalid date -> 400
                assert (await client.get("/api/search", params={"query": "test", "fecha_desde": "ayer"})).status_code == 400
                # Inverted date range -> 400
                assert (
                    await client.get(
                        "/api/search",
                        params={"query": "test", "fecha_desde": "2026-12-31", "fecha_hasta": "2026-01-01"},
                    )
                ).status_code == 400
                # Page < 1 -> 422 from FastAPI Query(ge=1)
                assert (await client.get("/api/search", params={"query": "test", "page": 0})).status_code == 422
                # SSRF on decision endpoints -> 400
                for ep in ("/api/decision", "/api/decision/download", "/api/decision/export"):
                    r = await client.get(ep, params={"pdf_url": "http://169.254.169.254/latest/meta-data/"})
                    assert r.status_code == 400, f"{ep} should reject non-poderjudicial URL"
                    r2 = await client.get(ep, params={"pdf_url": "file:///etc/passwd"})
                    assert r2.status_code == 400

    asyncio.run(run())


def test_api_maps_upstream_and_busy_errors_to_502_and_503(monkeypatch):
    class FakeBlockedScraper:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def search(self, **kwargs):
            raise CendojHttpError(403, "https://www.poderjudicial.es/search/indexAN.jsp")

    monkeypatch.setattr("app.main.CendojScraper", type("S", (FakeBlockedScraper,), {
        "validate_search_params": staticmethod(lambda **kw: kw),
    }))

    async def run_502():
        async with app_lifespan(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
                r = await client.get("/api/search", params={"query": "test"})
                assert r.status_code == 502
                assert "403 Forbidden" in r.json()["detail"]

    asyncio.run(run_502())

    class FakeBusyCtx:
        async def __aenter__(self):
            raise ScraperBusyError("Ocupado")

        async def __aexit__(self, *args):
            return False

    monkeypatch.setattr("app.main.scraper_slot", lambda: FakeBusyCtx())

    async def run_503():
        async with app_lifespan(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
                r = await client.get("/api/search", params={"query": "test"})
                assert r.status_code == 503
                assert r.headers.get("retry-after") == "10"

    asyncio.run(run_503())


def test_optional_api_key_auth_protects_api_and_mcp_while_keeping_health_public(monkeypatch):
    monkeypatch.setenv("CENDOJ_API_KEY", "super-secret-render-key")

    async def run():
        async with app_lifespan(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport,
                base_url="https://mcp-cendoj.onrender.com",
                follow_redirects=False,
            ) as client:
                # Public endpoints remain open for Render health checks
                assert (await client.get("/healthz")).status_code == 200
                st = await client.get("/api/status")
                assert st.status_code == 200
                assert st.json()["auth_enabled"] is True

                # Protected endpoints reject missing/wrong credentials
                assert (await client.get("/api/search", params={"query": "test"})).status_code == 401
                assert (
                    await client.get(
                        "/api/search",
                        params={"query": "test"},
                        headers={"Authorization": "Bearer wrong-key"},
                    )
                ).status_code == 401

                init_payload = {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-03-26",
                        "capabilities": {},
                        "clientInfo": {"name": "test", "version": "1.0"},
                    },
                }
                headers_json = {"Accept": "application/json, text/event-stream"}
                assert (await client.post("/mcp", json=init_payload, headers=headers_json)).status_code == 401

                # Valid Bearer token works on both /mcp and /mcp/ without 307 redirect or 404
                for mcp_path in ("/mcp", "/mcp/"):
                    r_ok = await client.post(
                        mcp_path,
                        json=init_payload,
                        headers={**headers_json, "Authorization": "Bearer super-secret-render-key"},
                    )
                    assert r_ok.status_code == 200, f"Expected 200 on POST {mcp_path}, got {r_ok.status_code}"

                # Valid X-API-Key reaches endpoint validation (400 empty search instead of 401)
                r_key = await client.get("/api/search", headers={"X-API-Key": "super-secret-render-key"})
                assert r_key.status_code == 400

    asyncio.run(run())


def test_mcp_streamable_http_and_sse_and_stdio_clients_protocol():
    port = 18771
    config = uvicorn.Config("app.main:app", host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    for _ in range(40):
        try:
            if httpx.get(f"http://127.0.0.1:{port}/healthz", timeout=1).status_code == 200:
                break
        except Exception:
            time.sleep(0.15)
    else:
        server.should_exit = True
        pytest.fail("Uvicorn test server did not start in time")

    async def verify_clients():
        from fastmcp import Client
        from fastmcp.client.transports import SSETransport, StdioTransport, StreamableHttpTransport

        expected_tools = {
            "buscar_jurisprudencia",
            "obtener_texto_resolucion",
            "descargar_pdf_resolucion",
            "exportar_resolucion_markdown",
        }

        # 1. Streamable HTTP client (/mcp)
        async with Client(StreamableHttpTransport(f"http://127.0.0.1:{port}/mcp")) as c:
            tools = {t.name for t in await c.list_tools()}
            assert expected_tools.issubset(tools)
            res = await c.call_tool("buscar_jurisprudencia", {})
            assert "al menos un criterio" in str(res)

        # 2. Legacy SSE client (/mcp/sse)
        async with Client(SSETransport(f"http://127.0.0.1:{port}/mcp/sse")) as c:
            tools = {t.name for t in await c.list_tools()}
            assert expected_tools.issubset(tools)
            res = await c.call_tool("obtener_texto_resolucion", {"pdf_url": "file:///etc/passwd"})
            assert "http o https" in str(res)

        # 3. Real Stdio client (python run.py mcp)
        project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        async with Client(
            StdioTransport(command=sys.executable, args=[os.path.join(project_root, "run.py"), "mcp"])
        ) as c:
            tools = {t.name for t in await c.list_tools()}
            assert expected_tools.issubset(tools)
            res = await c.call_tool("buscar_jurisprudencia", {"jurisdiccion": ["Invalida"]})
            assert "Jurisdicción no válida" in str(res)

    try:
        asyncio.run(verify_clients())
    finally:
        server.should_exit = True
        thread.join(timeout=5)
