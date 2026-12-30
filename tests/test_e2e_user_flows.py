import asyncio
import json
import os
import threading
import time

import httpx
import pytest
import uvicorn

from app.scraper import CendojScraper


def test_user_flow_jurisdiccion_contencioso_administrativo():
    """End-user searches Contencioso-Administrativo (regression for broken selector + label alias)."""
    async def run():
        async with CendojScraper(headless=True) as scraper:
            return await scraper.search(
                query="responsabilidad patrimonial",
                jurisdiccion=["Contencioso-Administrativo"],
            )

    res = asyncio.run(run())
    assert res.total > 0
    assert len(res.results) > 0
    # Verify results are actually Contencioso-Administrativo (CA / STS Contencioso)
    assert any(
        "CA" in (r.roj or "") or "Contencioso" in (r.titulo or "") or "TS" in (r.ecli or "")
        for r in res.results
    )


def test_user_flow_penal_with_unaccented_localizacion():
    """End-user searches Penal in 'Cataluna' without accent."""
    async def run():
        async with CendojScraper(headless=True) as scraper:
            return await scraper.search(
                query="estafa",
                jurisdiccion=["Penal"],
                localizacion=["Cataluna"],
            )

    res = asyncio.run(run())
    assert res.total > 0
    assert len(res.results) > 0


def test_user_flow_social_with_pais_vasco_alias():
    """End-user searches Social in 'Pais Vasco' (regression for nicescroll + accent normalization)."""
    async def run():
        async with CendojScraper(headless=True) as scraper:
            return await scraper.search(
                query="despido",
                jurisdiccion=["Social"],
                localizacion=["Pais Vasco"],
            )

    res = asyncio.run(run())
    assert res.total > 0
    assert len(res.results) > 0


def test_user_flow_norma_picker():
    """End-user filters by legislation/norma (regression for readonly input crash)."""
    async def run():
        async with CendojScraper(headless=True) as scraper:
            return await scraper.search(norma="Ley de Arrendamientos Urbanos")

    res = asyncio.run(run())
    assert res.total > 0
    assert len(res.results) > 0


def test_user_flow_roj_ecli_and_out_of_range_pagination():
    """End-user looks up exact ROJ/ECLI and requests page 2 on a 1-result query."""
    async def run():
        async with CendojScraper(headless=True) as scraper:
            by_roj = await scraper.search(roj="STS 5134/2026")
            by_ecli = await scraper.search(ecli="ES:TS:2026:5134")
            page2 = await scraper.search(roj="STS 5134/2026", page_num=2)
            return by_roj, by_ecli, page2

    by_roj, by_ecli, page2 = asyncio.run(run())
    assert by_roj.total == 1
    assert len(by_roj.results) == 1
    first = by_roj.results[0]
    assert first.roj == "STS 5134/2026"
    assert first.ecli == "ES:TS:2026:5134"
    assert first.fecha == "2026-12-17"
    assert first.sede == "Madrid"
    assert first.n_resolucion == "1941/2026"
    assert first.n_recurso == "1947/2021"
    assert first.resumen and len(first.resumen) > 40

    assert by_ecli.total == 1
    assert by_ecli.results[0].roj == "STS 5134/2026"

    # Page 2 on a 1-result search must return empty immediately without duplicating page 1
    assert page2.total == 1
    assert page2.results == []


def test_user_flow_ponente_and_mixed_date_formats():
    """End-user combines ponente with DD/MM/YYYY and YYYY-MM-DD dates."""
    async def run():
        async with CendojScraper(headless=True) as scraper:
            return await scraper.search(
                ponente="IGNACIO SANCHO GARGALLO",
                fecha_desde="01/01/2026",
                fecha_hasta="2026-12-31",
            )

    res = asyncio.run(run())
    assert res.total > 0
    assert len(res.results) > 0
    for r in res.results:
        if r.fecha:
            assert r.fecha.startswith("2026-")


def test_user_flow_zero_results_returns_empty_cleanly():
    """End-user submits a query with zero matches (regression for singular message + 60s hang)."""
    start = time.time()

    async def run():
        async with CendojScraper(headless=True) as scraper:
            return await scraper.search(query="xyzqwerty99999noexiste")

    res = asyncio.run(run())
    elapsed = time.time() - start
    assert res.total == 0
    assert res.results == []
    assert elapsed < 45.0, f"Zero-results query took too long ({elapsed:.1f}s)"


def test_production_render_stack_live_rest_and_mcp_e2e(monkeypatch, tmp_path):
    """Simulates production Render deployment with CENDOJ_API_KEY + REST + MCP Streamable HTTP + MCP SSE."""
    api_key = "render-prod-e2e-token"
    monkeypatch.setenv("CENDOJ_API_KEY", api_key)
    monkeypatch.setenv("CENDOJ_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("CENDOJ_MAX_CONCURRENCY", "2")

    port = 18779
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
        pytest.fail("Uvicorn production test server did not start in time")

    auth_headers = {"Authorization": f"Bearer {api_key}"}

    async def verify_live_stack():
        from fastmcp import Client
        from fastmcp.client.transports import SSETransport, StreamableHttpTransport

        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=90.0) as client:
            # 1. Health check public; search requires auth
            assert (await client.get("/healthz")).status_code == 200
            assert (await client.get("/api/search", params={"roj": "STS 5134/2026"})).status_code == 401

            # 2. REST /api/search with Bearer token
            r_search = await client.get(
                "/api/search",
                params={"roj": "STS 5134/2026"},
                headers=auth_headers,
            )
            assert r_search.status_code == 200
            data = r_search.json()
            assert data["total"] == 1
            pdf_url = data["results"][0]["url_pdf"]
            assert pdf_url.startswith("https://www.poderjudicial.es/")

            # 3. REST /api/decision (first call fetches PDF, second call hits SQLite cache fast!)
            r_dec1 = await client.get("/api/decision", params={"pdf_url": pdf_url}, headers=auth_headers)
            assert r_dec1.status_code == 200
            text1 = r_dec1.json()["text"]
            assert len(text1) > 500

            t0 = time.time()
            r_dec2 = await client.get("/api/decision", params={"pdf_url": pdf_url}, headers=auth_headers)
            cache_elapsed = time.time() - t0
            assert r_dec2.status_code == 200
            assert r_dec2.json()["text"] == text1
            assert cache_elapsed < 0.5, f"Expected fast cache hit, got {cache_elapsed:.2f}s"

            # 4. REST /api/decision/download returns real PDF bytes
            r_pdf = await client.get("/api/decision/download", params={"pdf_url": pdf_url}, headers=auth_headers)
            assert r_pdf.status_code == 200
            assert r_pdf.headers["content-type"].startswith("application/pdf")
            assert r_pdf.content.startswith(b"%PDF-")

            # 5. REST /api/decision/export writes Markdown inside CENDOJ_DATA_DIR/exports
            r_exp = await client.get(
                "/api/decision/export",
                params={"pdf_url": pdf_url, "roj": "STS 5134/2026", "filename": "prod_test.md"},
                headers=auth_headers,
            )
            assert r_exp.status_code == 200
            assert r_exp.json()["status"] == "success"
            assert os.path.exists(os.path.join(str(tmp_path), "exports", "prod_test.md"))

        # 6. Real MCP Streamable HTTP client (/mcp) with Bearer auth
        async with Client(
            StreamableHttpTransport(f"http://127.0.0.1:{port}/mcp", headers=auth_headers)
        ) as mcp_http:
            res = await mcp_http.call_tool("buscar_jurisprudencia", {"roj": "STS 5134/2026"})
            payload = json.loads(res.content[0].text)
            assert payload["total"] == 1
            assert payload["results"][0]["ecli"] == "ES:TS:2026:5134"

            # Fast cache hit via MCP tool
            txt_res = await mcp_http.call_tool(
                "obtener_texto_resolucion",
                {"pdf_url": payload["results"][0]["url_pdf"]},
            )
            assert len(txt_res.content[0].text) > 500

        # 7. Real MCP SSE client (/mcp/sse) with Bearer auth
        async with Client(
            SSETransport(f"http://127.0.0.1:{port}/mcp/sse", headers=auth_headers)
        ) as mcp_sse:
            res_sse = await mcp_sse.call_tool("buscar_jurisprudencia", {"ecli": "ES:TS:2026:5134"})
            payload_sse = json.loads(res_sse.content[0].text)
            assert payload_sse["total"] == 1
            assert payload_sse["results"][0]["roj"] == "STS 5134/2026"

    try:
        asyncio.run(verify_live_stack())
    finally:
        server.should_exit = True
        thread.join(timeout=5)
