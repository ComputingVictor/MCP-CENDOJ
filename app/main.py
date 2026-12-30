import asyncio
import hashlib
import hmac
import io
import logging
import os
import sys
from contextlib import AsyncExitStack, asynccontextmanager
from typing import List, Optional

# On Windows, set ProactorEventLoopPolicy so that Playwright can create subprocesses inside uvicorn
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.routing import Route

# Load environment variables
load_dotenv()

from app.mcp_server import exportar_resolucion_markdown, mcp
from app.models import SearchResponse
from app.scraper import (
    CendojHttpError,
    CendojScraper,
    ScraperBusyError,
    get_scraper_concurrency_stats,
    scraper_slot,
)

# Set up logging
logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[logging.StreamHandler()],
)
logger = logging.getLogger("cendoj_api")


def _parse_csv_env(name: str) -> Optional[List[str]]:
    raw = os.getenv(name, "").strip()
    if not raw:
        return None
    items = [part.strip() for part in raw.split(",") if part.strip()]
    return items or None


_allowed_hosts = _parse_csv_env("CENDOJ_ALLOWED_HOSTS")
_allowed_origins = _parse_csv_env("CENDOJ_ALLOWED_ORIGINS")

# Expose BOTH modern Streamable HTTP (/mcp) and legacy SSE (/mcp/sse + /mcp/messages/).
# stateless_http=True ensures Streamable HTTP survives Render restarts, cold starts,
# and proxy reconnects without stale session state.
mcp_streamable_app = mcp.http_app(
    path="/mcp",
    transport="streamable-http",
    stateless_http=True,
    allowed_hosts=_allowed_hosts,
    allowed_origins=_allowed_origins,
)
mcp_sse_app = mcp.http_app(
    path="/sse",
    transport="sse",
    allowed_hosts=_allowed_hosts,
    allowed_origins=_allowed_origins,
)


@asynccontextmanager
async def app_lifespan(fastapi_app: FastAPI):
    async with AsyncExitStack() as stack:
        await stack.enter_async_context(mcp_streamable_app.lifespan(fastapi_app))
        await stack.enter_async_context(mcp_sse_app.lifespan(fastapi_app))
        yield


app = FastAPI(
    title="CENDOJ API & MCP Server",
    description="API REST y Servidor MCP para consultar resoluciones judiciales del CENDOJ",
    version="1.1.0",
    lifespan=app_lifespan,
)

# Enable CORS for frontend and remote MCP clients
cors_origins = _allowed_origins or ["*"]
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=cors_origins != ["*"],
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Mcp-Session-Id"],
)


@app.middleware("http")
async def optional_api_key_auth(request: Request, call_next):
    """If CENDOJ_API_KEY is set, require Bearer token or X-API-Key on /api/* and /mcp*."""
    expected_key = os.getenv("CENDOJ_API_KEY", "").strip()
    if not expected_key:
        return await call_next(request)

    path = request.url.path
    public_paths = {"/", "/healthz", "/api/status", "/docs", "/openapi.json", "/redoc"}
    if request.method == "OPTIONS" or path in public_paths:
        return await call_next(request)

    if path.startswith("/api/") or path == "/mcp" or path.startswith("/mcp/"):
        auth_header = request.headers.get("authorization", "")
        bearer_token = auth_header[7:].strip() if auth_header.lower().startswith("bearer ") else ""
        api_key_header = request.headers.get("x-api-key", "").strip()
        provided = bearer_token or api_key_header

        if not provided or not hmac.compare_digest(provided, expected_key):
            return JSONResponse(
                status_code=401,
                content={"detail": "Autenticación requerida. Proporciona Authorization: Bearer <API_KEY> o X-API-Key."},
                headers={"WWW-Authenticate": "Bearer"},
            )

    return await call_next(request)


def _raise_http_for_error(exc: Exception) -> None:
    if isinstance(exc, ValueError):
        raise HTTPException(status_code=400, detail=str(exc))
    if isinstance(exc, ScraperBusyError):
        raise HTTPException(
            status_code=503,
            detail=str(exc),
            headers={"Retry-After": "10"},
        )
    if isinstance(exc, CendojHttpError):
        status = 503 if exc.status_code == 503 else 502
        raise HTTPException(status_code=status, detail=str(exc))
    raise HTTPException(status_code=500, detail=str(exc))


@app.get("/", summary="Información general del servicio")
async def root():
    return {
        "service": "CENDOJ API & MCP Server",
        "status": "healthy",
        "endpoints": {
            "health": "/healthz",
            "status": "/api/status",
            "docs": "/docs",
            "rest_search": "/api/search",
            "rest_decision": "/api/decision",
            "rest_download": "/api/decision/download",
            "mcp_streamable_http": "/mcp",
            "mcp_sse": "/mcp/sse",
        },
    }


@app.get("/healthz", summary="Health check ligero para Render / balanceadores")
async def healthz():
    return {"status": "ok"}


@app.get("/api/status", summary="Verificar estado del servicio")
async def get_status():
    return {
        "status": "healthy",
        "headless": os.getenv("CENDOJ_HEADLESS", "true").lower() == "true",
        "service": "CENDOJ API & MCP",
        "auth_enabled": bool(os.getenv("CENDOJ_API_KEY", "").strip()),
        "scraper": get_scraper_concurrency_stats(),
        "mcp_transports": {
            "streamable_http": "/mcp",
            "sse": "/mcp/sse",
        },
    }


@app.get("/api/search", response_model=SearchResponse, summary="Buscar resoluciones judiciales")
async def search_jurisprudencia(
    query: Optional[str] = Query(None, description="Texto libre a buscar"),
    fecha_desde: Optional[str] = Query(None, description="Fecha de inicio (YYYY-MM-DD o DD/MM/AAAA)"),
    fecha_hasta: Optional[str] = Query(None, description="Fecha de fin (YYYY-MM-DD o DD/MM/AAAA)"),
    jurisdiccion: Optional[List[str]] = Query(
        None,
        description="Filtrar por jurisdicciones (Civil, Penal, Contencioso-Administrativo/Contencioso, Social, Militar, Especial)",
    ),
    roj: Optional[str] = Query(None, description="Filtrar por número de ROJ"),
    ecli: Optional[str] = Query(None, description="Filtrar por identificador ECLI"),
    n_resolucion: Optional[str] = Query(None, description="Filtrar por número de resolución"),
    n_recurso: Optional[str] = Query(None, description="Filtrar por número de recurso"),
    ponente: Optional[str] = Query(None, description="Filtrar por magistrado ponente"),
    norma: Optional[str] = Query(None, description="Filtrar por legislación o norma de interés"),
    localizacion: Optional[List[str]] = Query(
        None,
        description="Filtrar por Comunidades Autónomas (ej. Andalucía, Madrid, Cataluña)",
    ),
    page: int = Query(1, ge=1, description="Número de página (1-indexed)"),
):
    logger.info(
        f"REST API search request: query='{query}', roj='{roj}', ecli='{ecli}', page={page}, "
        f"jurisdiccion={jurisdiccion}, localizacion={localizacion}"
    )
    try:
        CendojScraper.validate_search_params(
            query=query,
            fecha_desde=fecha_desde,
            fecha_hasta=fecha_hasta,
            jurisdiccion=jurisdiccion,
            roj=roj,
            ecli=ecli,
            n_resolucion=n_resolucion,
            n_recurso=n_recurso,
            ponente=ponente,
            norma=norma,
            localizacion=localizacion,
            page_num=page,
        )
        async with scraper_slot():
            async with CendojScraper() as scraper:
                return await scraper.search(
                    query=query,
                    fecha_desde=fecha_desde,
                    fecha_hasta=fecha_hasta,
                    jurisdiccion=jurisdiccion,
                    roj=roj,
                    ecli=ecli,
                    n_resolucion=n_resolucion,
                    n_recurso=n_recurso,
                    ponente=ponente,
                    norma=norma,
                    localizacion=localizacion,
                    page_num=page,
                )
    except Exception as e:
        logger.error(f"Error in REST API search: {e}", exc_info=True)
        _raise_http_for_error(e)


@app.get("/api/decision", summary="Descargar PDF y extraer su texto")
async def get_decision_text(
    pdf_url: str = Query(..., description="URL directa del archivo PDF del CENDOJ"),
):
    logger.info(f"REST API decision request for: {pdf_url}")
    try:
        validated_url = CendojScraper.validate_pdf_url(pdf_url)
        cached = CendojScraper.get_cached_pdf_text(validated_url)
        if cached is not None:
            return {"url": validated_url, "text": cached}

        async with scraper_slot():
            async with CendojScraper() as scraper:
                text = await scraper.download_pdf_text(validated_url)
                return {"url": validated_url, "text": text}
    except Exception as e:
        logger.error(f"Error in REST API decision text extraction: {e}", exc_info=True)
        _raise_http_for_error(e)


@app.get("/api/decision/download", summary="Descargar el archivo PDF original de la sentencia")
async def download_decision_pdf(
    pdf_url: str = Query(..., description="URL directa del archivo PDF del CENDOJ"),
):
    logger.info(f"REST API download PDF request for: {pdf_url}")
    try:
        validated_url = CendojScraper.validate_pdf_url(pdf_url)
        async with scraper_slot():
            async with CendojScraper() as scraper:
                pdf_bytes = await scraper.download_pdf_bytes(validated_url)

        url_hash = hashlib.md5(validated_url.encode("utf-8")).hexdigest()[:8]
        filename = f"resolucion_{url_hash}.pdf"

        return StreamingResponse(
            io.BytesIO(pdf_bytes),
            media_type="application/pdf",
            headers={"Content-Disposition": f"attachment; filename={filename}"},
        )
    except Exception as e:
        logger.error(f"Error in REST API PDF download: {e}", exc_info=True)
        _raise_http_for_error(e)


@app.get("/api/decision/export", summary="Exportar sentencia a archivo Markdown en el servidor")
async def export_decision_markdown(
    pdf_url: str = Query(..., description="URL del PDF en CENDOJ"),
    titulo: Optional[str] = Query(None, description="Título del fallo"),
    fecha: Optional[str] = Query(None, description="Fecha del fallo"),
    organo: Optional[str] = Query(None, description="Órgano judicial"),
    sede: Optional[str] = Query(None, description="Sede judicial"),
    ponente: Optional[str] = Query(None, description="Magistrado ponente"),
    roj: Optional[str] = Query(None, description="Identificador ROJ"),
    ecli: Optional[str] = Query(None, description="Código ECLI"),
    n_recurso: Optional[str] = Query(None, description="Número de recurso"),
    n_resolucion: Optional[str] = Query(None, description="Número de resolución"),
    filename: Optional[str] = Query(None, description="Nombre de archivo opcional"),
):
    logger.info(f"REST API export Markdown request for: {pdf_url}")
    try:
        CendojScraper.validate_pdf_url(pdf_url)
        result_message = await exportar_resolucion_markdown(
            pdf_url=pdf_url,
            titulo=titulo,
            fecha=fecha,
            organo=organo,
            sede=sede,
            ponente=ponente,
            roj=roj,
            ecli=ecli,
            n_recurso=n_recurso,
            n_resolucion=n_resolucion,
            filename=filename,
        )
        if result_message.startswith("Error "):
            raise RuntimeError(result_message)
        return {"status": "success", "message": result_message}
    except Exception as e:
        logger.error(f"Error in REST API markdown export: {e}", exc_info=True)
        _raise_http_for_error(e)


# Register Streamable HTTP routes directly at both /mcp and /mcp/ (no 307 redirects
# and no 404 on trailing slash), and mount legacy SSE (/mcp/sse and /mcp/messages/) under /mcp.
logger.info("Mounting MCP Streamable HTTP (/mcp) and SSE (/mcp/sse) endpoints...")
for _route in mcp_streamable_app.routes:
    app.router.routes.append(_route)
    if isinstance(_route, Route) and _route.path == "/mcp":
        app.router.routes.append(
            Route("/mcp/", endpoint=_route.endpoint, methods=list(_route.methods or []))
        )
app.mount("/mcp", mcp_sse_app)
