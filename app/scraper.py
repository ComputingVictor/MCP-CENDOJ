import asyncio
import io
import logging
import os
import re
import sqlite3
import unicodedata
import weakref
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import httpx
from playwright.async_api import async_playwright
from pypdf import PdfReader

from app.models import JurisprudenciaResult, SearchResponse

logger = logging.getLogger("cendoj_scraper")


class CendojHttpError(RuntimeError):
    """Error lanzado cuando el servidor del CENDOJ responde con un código HTTP de error."""

    def __init__(self, status_code: int, url: str, message: Optional[str] = None):
        self.status_code = status_code
        self.url = url
        if message is None:
            if status_code == 403:
                message = (
                    f"CENDOJ devolvió HTTP 403 Forbidden al acceder a {url}. "
                    "El servidor rechazó la petición (revisa el User-Agent, "
                    "las cabeceras del navegador o un posible bloqueo temporal de IP)."
                )
            elif status_code == 0:
                message = f"CENDOJ no devolvió una respuesta HTTP válida al acceder a {url}."
            else:
                message = f"CENDOJ devolvió HTTP {status_code} al acceder a {url}."
        super().__init__(message)


class ScraperBusyError(RuntimeError):
    """Error lanzado cuando no hay slots libres de navegador dentro del tiempo de espera."""


_LOOP_SEMAPHORES: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, Tuple[int, asyncio.Semaphore]]" = (
    weakref.WeakKeyDictionary()
)
_ACTIVE_SCRAPERS = 0


def get_max_concurrency() -> int:
    raw = os.getenv("CENDOJ_MAX_CONCURRENCY", "2")
    try:
        return max(1, int(raw))
    except ValueError:
        return 2


def get_queue_timeout_seconds() -> float:
    raw = os.getenv("CENDOJ_QUEUE_TIMEOUT_SECONDS", "60")
    try:
        return max(1.0, float(raw))
    except ValueError:
        return 60.0


def get_scraper_concurrency_stats() -> Dict[str, int]:
    return {
        "active": _ACTIVE_SCRAPERS,
        "max_concurrency": get_max_concurrency(),
    }


def _get_loop_semaphore() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    limit = get_max_concurrency()
    cached = _LOOP_SEMAPHORES.get(loop)
    if cached is not None and cached[0] == limit:
        return cached[1]
    sem = asyncio.Semaphore(limit)
    _LOOP_SEMAPHORES[loop] = (limit, sem)
    return sem


@asynccontextmanager
async def scraper_slot(timeout: Optional[float] = None):
    """Limita el número de navegadores Chromium concurrentes para evitar OOM en producción."""
    global _ACTIVE_SCRAPERS
    wait_timeout = get_queue_timeout_seconds() if timeout is None else timeout
    sem = _get_loop_semaphore()
    try:
        await asyncio.wait_for(sem.acquire(), timeout=wait_timeout)
    except asyncio.TimeoutError as exc:
        raise ScraperBusyError(
            f"El servicio de consultas CENDOJ está ocupado (límite de concurrencia: {get_max_concurrency()}). "
            "Inténtalo de nuevo en unos segundos."
        ) from exc

    _ACTIVE_SCRAPERS += 1
    try:
        yield
    finally:
        _ACTIVE_SCRAPERS = max(0, _ACTIVE_SCRAPERS - 1)
        sem.release()


def get_data_dir() -> str:
    env_dir = os.getenv("CENDOJ_DATA_DIR")
    if env_dir:
        return os.path.abspath(env_dir)
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _normalize_token(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value)
    ascii_only = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    cleaned = re.sub(r"[-_/]+", " ", ascii_only.lower())
    return re.sub(r"\s+", " ", cleaned).strip()


class CendojScraper:
    # CENDOJ's results widget is JS-driven and can take 15-30s on a cold load, so
    # the wait must be comfortably above real-world latency to avoid flaky timeouts.
    RESULTS_TIMEOUT_MS = 60000
    # poderjudicial.es rejects HeadlessChrome and outdated Chrome (< 131) UAs with HTTP 403.
    MIN_CHROME_MAJOR = 136
    DEFAULT_ACCEPT_LANGUAGE = "es-ES,es;q=0.9,en;q=0.8"
    ALLOWED_DOMAINS = ("poderjudicial.es",)

    JURISDICCION_MAP: Dict[str, str] = {
        "civil": "CIVIL",
        "penal": "PENAL",
        "contencioso": "CONTENCIOSO",
        "contencioso administrativo": "CONTENCIOSO",
        "social": "SOCIAL",
        "laboral": "SOCIAL",
        "militar": "MILITAR",
        "especial": "ESPECIAL",
    }

    COMUNIDAD_MAP: Dict[str, str] = {
        "andalucia": "chkCOM_ANDALUCÍA",
        "aragon": "chkCOM_ARAGÓN",
        "asturias": "chkCOM_ASTURIAS",
        "principado de asturias": "chkCOM_ASTURIAS",
        "baleares": "chkCOM_BALEARES",
        "islas baleares": "chkCOM_BALEARES",
        "illes balears": "chkCOM_BALEARES",
        "canarias": "chkCOM_CANARIAS",
        "islas canarias": "chkCOM_CANARIAS",
        "cantabria": "chkCOM_CANTABRIA",
        "castilla la mancha": "chkCOM_CASTILLA_LA_MANCHA",
        "castilla y leon": "chkCOM_CASTILLA_Y_LEÓN",
        "castilla leon": "chkCOM_CASTILLA_Y_LEÓN",
        "cataluna": "chkCOM_CATALUÑA",
        "catalunya": "chkCOM_CATALUÑA",
        "ceuta": "chkCOM_CEUTA",
        "ciudad autonoma de ceuta": "chkCOM_CEUTA",
        "comunidad valenciana": "chkCOM_COMUNIDAD_VALENCIANA",
        "comunitat valenciana": "chkCOM_COMUNIDAD_VALENCIANA",
        "valencia": "chkCOM_COMUNIDAD_VALENCIANA",
        "pais valenciano": "chkCOM_COMUNIDAD_VALENCIANA",
        "extremadura": "chkCOM_EXTREMADURA",
        "galicia": "chkCOM_GALICIA",
        "la rioja": "chkCOM_LA_RIOJA",
        "rioja": "chkCOM_LA_RIOJA",
        "madrid": "chkCOM_MADRID",
        "comunidad de madrid": "chkCOM_MADRID",
        "melilla": "chkCOM_MELILLA",
        "ciudad autonoma de melilla": "chkCOM_MELILLA",
        "murcia": "chkCOM_MURCIA",
        "region de murcia": "chkCOM_MURCIA",
        "navarra": "chkCOM_NAVARRA",
        "comunidad foral de navarra": "chkCOM_NAVARRA",
        "pais vasco": "chkCOM_PAÍS_VASCO",
        "euskadi": "chkCOM_PAÍS_VASCO",
    }

    VALID_COMUNIDADES = (
        "Andalucía",
        "Aragón",
        "Asturias",
        "Baleares",
        "Canarias",
        "Cantabria",
        "Castilla-La Mancha",
        "Castilla y León",
        "Cataluña",
        "Ceuta",
        "Comunidad Valenciana",
        "Extremadura",
        "Galicia",
        "La Rioja",
        "Madrid",
        "Melilla",
        "Murcia",
        "Navarra",
        "País Vasco",
    )

    def __init__(self, headless: Optional[bool] = None):
        # Allow override from env variable CENDOJ_HEADLESS, defaulting to True if not set
        if headless is None:
            env_headless = os.getenv("CENDOJ_HEADLESS", "true").lower()
            self.headless = env_headless == "true"
        else:
            self.headless = headless

        self.playwright = None
        self.browser = None
        self.context = None
        self.page = None
        self.chrome_major = self.MIN_CHROME_MAJOR
        self.user_agent = os.getenv("CENDOJ_USER_AGENT") or self._build_user_agent()
        self.base_url = "https://www.poderjudicial.es/search/indexAN.jsp"
        self._init_cache()

    @classmethod
    def _extract_chrome_major(cls, browser_version: Optional[str] = None) -> int:
        if browser_version:
            match = re.match(r"(\d+)", str(browser_version).strip())
            if match:
                return max(int(match.group(1)), cls.MIN_CHROME_MAJOR)
        return cls.MIN_CHROME_MAJOR

    @classmethod
    def _build_user_agent(cls, browser_version: Optional[str] = None) -> str:
        major = cls._extract_chrome_major(browser_version)
        return (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            f"AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36"
        )

    @classmethod
    def validate_pdf_url(cls, pdf_url: str) -> str:
        if not pdf_url or not isinstance(pdf_url, str) or not pdf_url.strip():
            raise ValueError("La URL del PDF no puede estar vacía.")
        cleaned = pdf_url.strip()
        parsed = urlparse(cleaned)
        if parsed.scheme not in ("http", "https"):
            raise ValueError("La URL del PDF debe usar el protocolo http o https.")
        if parsed.username or parsed.password:
            raise ValueError("La URL del PDF no puede incluir credenciales.")
        host = (parsed.hostname or "").lower()
        if not host or not any(host == d or host.endswith(f".{d}") for d in cls.ALLOWED_DOMAINS):
            raise ValueError(
                "URL no permitida: solo se admiten enlaces del portal oficial poderjudicial.es."
            )
        return cleaned

    @classmethod
    def normalize_jurisdiccion(cls, jurisdicciones: List[str]) -> List[str]:
        normalized: List[str] = []
        for item in jurisdicciones:
            if not item or not item.strip():
                continue
            key = _normalize_token(item)
            mapped = cls.JURISDICCION_MAP.get(key)
            if not mapped:
                raise ValueError(
                    f"Jurisdicción no válida: '{item}'. Valores válidos: "
                    "Civil, Penal, Contencioso-Administrativo (o Contencioso), Social, Militar, Especial."
                )
            if mapped not in normalized:
                normalized.append(mapped)
        return normalized

    @classmethod
    def normalize_localizacion(cls, localizaciones: List[str]) -> List[str]:
        checkbox_ids: List[str] = []
        for item in localizaciones:
            if not item or not item.strip():
                continue
            key = _normalize_token(item)
            checkbox_id = cls.COMUNIDAD_MAP.get(key)
            if not checkbox_id:
                raise ValueError(
                    f"Localización no válida: '{item}'. CENDOJ filtra por Comunidad/Ciudad Autónoma. "
                    f"Valores válidos: {', '.join(cls.VALID_COMUNIDADES)}."
                )
            if checkbox_id not in checkbox_ids:
                checkbox_ids.append(checkbox_id)
        return checkbox_ids

    @classmethod
    def parse_and_format_date(cls, d_str: Optional[str], field_name: str = "fecha") -> Tuple[Optional[datetime], Optional[str]]:
        if not d_str or not str(d_str).strip():
            return None, None
        raw = str(d_str).strip()
        for fmt in ("%Y-%m-%d", "%d/%m/%Y"):
            try:
                parsed = datetime.strptime(raw, fmt)
                return parsed, parsed.strftime("%d/%m/%Y")
            except ValueError:
                continue
        raise ValueError(
            f"Formato de {field_name} no válido: '{raw}'. Usa YYYY-MM-DD o DD/MM/AAAA."
        )

    def _build_httpx_headers(self) -> Dict[str, str]:
        return {
            "User-Agent": self.user_agent,
            "Accept-Language": self.DEFAULT_ACCEPT_LANGUAGE,
            "Sec-Ch-Ua": (
                f'"Google Chrome";v="{self.chrome_major}", '
                f'"Chromium";v="{self.chrome_major}", "Not_A Brand";v="24"'
            ),
            "Sec-Fetch-Mode": "navigate",
        }

    def _check_response(self, response: Any, url: str) -> None:
        if response is None:
            raise CendojHttpError(0, url)
        if response.status >= 400:
            logger.error(f"CENDOJ returned HTTP {response.status} for {url}")
            raise CendojHttpError(response.status, url)

    def _init_cache(self):
        try:
            cache_dir = os.path.join(get_data_dir(), ".cache")
            os.makedirs(cache_dir, exist_ok=True)
            self.cache_db = os.path.join(cache_dir, "cendoj_cache.db")
            conn = sqlite3.connect(self.cache_db)
            cursor = conn.cursor()
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS pdf_text_cache (
                    pdf_url TEXT PRIMARY KEY,
                    text TEXT,
                    cached_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            conn.commit()
            conn.close()
        except Exception as e:
            logger.warning(f"Failed to initialize SQLite cache: {e}")
            self.cache_db = None

    def _get_cached_text(self, pdf_url: str) -> Optional[str]:
        if not hasattr(self, "cache_db") or not self.cache_db:
            return None
        try:
            conn = sqlite3.connect(self.cache_db)
            cursor = conn.cursor()
            cursor.execute("SELECT text FROM pdf_text_cache WHERE pdf_url = ?", (pdf_url,))
            row = cursor.fetchone()
            conn.close()
            if row:
                logger.info(f"Cache hit for PDF URL: {pdf_url}")
                return row[0]
        except Exception as e:
            logger.warning(f"Error reading from cache: {e}")
        return None

    def _set_cached_text(self, pdf_url: str, text: str):
        if not hasattr(self, "cache_db") or not self.cache_db:
            return
        try:
            conn = sqlite3.connect(self.cache_db)
            cursor = conn.cursor()
            cursor.execute("""
                INSERT OR REPLACE INTO pdf_text_cache (pdf_url, text)
                VALUES (?, ?)
            """, (pdf_url, text))
            conn.commit()
            conn.close()
            logger.info(f"Saved text to cache for PDF URL: {pdf_url}")
        except Exception as e:
            logger.warning(f"Error writing to cache: {e}")

    @classmethod
    def get_cached_pdf_text(cls, pdf_url: str) -> Optional[str]:
        """Consulta el caché SQLite sin iniciar Chromium (ideal para respuestas instantáneas)."""
        cleaned = cls.validate_pdf_url(pdf_url)
        cache_db = os.path.join(get_data_dir(), ".cache", "cendoj_cache.db")
        if not os.path.exists(cache_db):
            return None
        try:
            conn = sqlite3.connect(cache_db)
            cursor = conn.cursor()
            cursor.execute("SELECT text FROM pdf_text_cache WHERE pdf_url = ?", (cleaned,))
            row = cursor.fetchone()
            conn.close()
            if row:
                logger.info(f"Fast cache hit (no browser launch) for PDF URL: {cleaned}")
                return row[0]
        except Exception as e:
            logger.warning(f"Error reading fast cache: {e}")
        return None

    async def __aenter__(self):
        await self.start()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        await self.close()

    async def start(self):
        logger.info(f"Starting Playwright scraper (headless={self.headless})...")
        self.playwright = await async_playwright().start()
        self.browser = await self.playwright.chromium.launch(
            headless=self.headless,
            args=[
                "--no-sandbox",
                "--disable-dev-shm-usage",
                "--disable-gpu",
            ],
        )
        self.chrome_major = self._extract_chrome_major(self.browser.version)
        self.user_agent = os.getenv("CENDOJ_USER_AGENT") or self._build_user_agent(self.browser.version)
        self.context = await self.browser.new_context(
            viewport={"width": 1280, "height": 1000},
            locale="es-ES",
            user_agent=self.user_agent,
            extra_http_headers={
                "Accept-Language": self.DEFAULT_ACCEPT_LANGUAGE,
            },
        )
        self.page = await self.context.new_page()

    async def close(self):
        logger.info("Closing Playwright scraper...")
        for attr, method in (
            ("page", "close"),
            ("context", "close"),
            ("browser", "close"),
            ("playwright", "stop"),
        ):
            resource = getattr(self, attr, None)
            if resource is not None:
                try:
                    await getattr(resource, method)()
                except Exception as e:
                    logger.warning(f"Error closing Playwright {attr}: {e}")
                finally:
                    setattr(self, attr, None)

    async def _dismiss_modal(self):
        try:
            modal = self.page.locator("#modalAvisoLegal")
            if await modal.is_visible():
                close_button = modal.locator('button.close, button[data-dismiss="modal"]').first
                if await close_button.is_visible():
                    logger.info("Dismissing Aviso Legal modal...")
                    await close_button.click(timeout=2000)
                    await modal.wait_for(state="hidden", timeout=3000)
        except Exception as e:
            logger.warning(f"Error dismissing modal (might not be present): {e}")

    def _format_date(self, d_str: str) -> Optional[str]:
        _, formatted = self.parse_and_format_date(d_str)
        return formatted

    async def _select_norma(self, norma: str) -> None:
        logger.info(f"Selecting Norma via CENDOJ picker: '{norma}'")
        await self.page.click("#frmBusquedajurisprudencia_lnchnorma")
        search_input = self.page.locator("#searchNormaForm_TEXTNorma")
        await search_input.wait_for(state="visible", timeout=10000)
        await search_input.fill(norma)
        await search_input.dispatch_event("keyup")

        try:
            outcome = await self.page.wait_for_function(
                """() => {
                    const container = document.querySelector('#layoutNormaResults');
                    if (!container) return null;
                    if (container.querySelector('input.normacheck')) return 'found';
                    const totalEl = container.querySelector('#searchNormaForm_totalhitsNorma');
                    if (totalEl && parseInt(totalEl.value, 10) === 0) return 'empty';
                    const txt = (container.innerText || '').toLowerCase();
                    if (txt.includes('no se ha encontrado') || txt.includes('sin resultados')) return 'empty';
                    return null;
                }""",
                timeout=15000,
            )
            state = await outcome.json_value()
        except Exception as exc:
            await self._close_norma_picker()
            raise ValueError(
                f"No se pudo buscar la norma '{norma}' en el buscador de legislación del CENDOJ."
            ) from exc

        if state != "found":
            await self._close_norma_picker()
            raise ValueError(f"No se encontró ninguna norma en CENDOJ para '{norma}'.")

        await self.page.locator("#layoutNormaResults label.check-label").first.click()
        await self.page.wait_for_timeout(300)
        await self._close_norma_picker()

    async def _close_norma_picker(self) -> None:
        try:
            dismiss = self.page.locator("#normas a.dissmis").first
            if await dismiss.is_visible():
                await dismiss.click(timeout=2000)
                await self.page.wait_for_timeout(300)
        except Exception as e:
            logger.warning(f"Error closing norma picker: {e}")

    async def _select_jurisdicciones(self, jur_values: List[str]) -> None:
        logger.info(f"Selecting jurisdictions: {jur_values}")
        jur_group = self.page.locator("select#frmBusquedajurisprudencia_JURISDICCION + div.btn-group")
        dropdown_btn = jur_group.locator("button.multiselect").first
        if await dropdown_btn.count() == 0:
            raise RuntimeError("No se encontró el selector de jurisdicción en el formulario del CENDOJ.")

        await dropdown_btn.click()
        await self.page.wait_for_timeout(300)
        for val in jur_values:
            checkbox = jur_group.locator(f'ul.multiselect-container input[type="checkbox"][value="{val}"]').first
            if await checkbox.count() == 0:
                raise ValueError(f"La opción de jurisdicción '{val}' no está disponible en CENDOJ.")
            if not await checkbox.is_checked():
                await checkbox.check(force=True)
        await dropdown_btn.click()
        await self.page.wait_for_timeout(300)

    async def _select_localizaciones(self, checkbox_ids: List[str]) -> None:
        logger.info(f"Selecting locations: {checkbox_ids}")
        dropdown_btn = self.page.locator("button#COMUNIDADmultiselec").first
        if await dropdown_btn.count() == 0:
            raise RuntimeError("No se encontró el selector de localización en el formulario del CENDOJ.")

        await dropdown_btn.click()
        await self.page.wait_for_timeout(300)
        for chk_id in checkbox_ids:
            checkbox = self.page.locator(f'input[id="{chk_id}"]').first
            if await checkbox.count() == 0:
                raise ValueError(f"La localización '{chk_id}' no está disponible en CENDOJ.")
            if not await checkbox.is_checked():
                await checkbox.evaluate("el => el.click()")
                await self.page.wait_for_timeout(150)
        await dropdown_btn.click()
        await self.page.wait_for_timeout(300)

    async def _parse_total_results(self) -> int:
        results_container = self.page.locator("#jurisprudenciaresults")
        text = await results_container.inner_text() if await results_container.count() > 0 else await self.page.inner_text("body")
        total_match = re.search(r"(\d[\d\.]*)\s+resultados?", text, re.IGNORECASE)
        if total_match:
            total = int(total_match.group(1).replace(".", ""))
            logger.info(f"Total results: {total}")
            return total
        titles_count = await self.page.locator('div#jurisprudenciaresults_searchresults a[id^="ref-"]').count()
        logger.info(f"Could not parse total results string, using visible count: {titles_count}")
        return titles_count

    @classmethod
    def validate_search_params(
        cls,
        query: Optional[str] = None,
        fecha_desde: Optional[str] = None,
        fecha_hasta: Optional[str] = None,
        jurisdiccion: Optional[List[str]] = None,
        roj: Optional[str] = None,
        ecli: Optional[str] = None,
        n_resolucion: Optional[str] = None,
        n_recurso: Optional[str] = None,
        ponente: Optional[str] = None,
        norma: Optional[str] = None,
        localizacion: Optional[List[str]] = None,
        page_num: int = 1,
    ) -> Dict[str, Any]:
        if page_num < 1:
            raise ValueError("El número de página debe ser mayor o igual a 1.")

        cleaned_query = query.strip() if query else None
        cleaned_roj = roj.strip() if roj else None
        cleaned_ecli = ecli.strip() if ecli else None
        cleaned_n_resolucion = n_resolucion.strip() if n_resolucion else None
        cleaned_n_recurso = n_recurso.strip() if n_recurso else None
        cleaned_ponente = ponente.strip() if ponente else None
        cleaned_norma = norma.strip() if norma else None

        parsed_desde, formatted_desde = cls.parse_and_format_date(fecha_desde, "fecha_desde")
        parsed_hasta, formatted_hasta = cls.parse_and_format_date(fecha_hasta, "fecha_hasta")
        if parsed_desde and parsed_hasta and parsed_desde > parsed_hasta:
            raise ValueError("fecha_desde no puede ser posterior a fecha_hasta.")

        jur_values = cls.normalize_jurisdiccion(jurisdiccion) if jurisdiccion else []
        loc_ids = cls.normalize_localizacion(localizacion) if localizacion else []

        has_criteria = any([
            cleaned_query,
            formatted_desde,
            formatted_hasta,
            jur_values,
            cleaned_roj,
            cleaned_ecli,
            cleaned_n_resolucion,
            cleaned_n_recurso,
            cleaned_ponente,
            cleaned_norma,
            loc_ids,
        ])
        if not has_criteria:
            raise ValueError(
                "Debe especificar al menos un criterio de búsqueda "
                "(query, roj, ecli, ponente, norma, fechas, jurisdiccion o localizacion)."
            )

        return {
            "query": cleaned_query,
            "formatted_desde": formatted_desde,
            "formatted_hasta": formatted_hasta,
            "jur_values": jur_values,
            "roj": cleaned_roj,
            "ecli": cleaned_ecli,
            "n_resolucion": cleaned_n_resolucion,
            "n_recurso": cleaned_n_recurso,
            "ponente": cleaned_ponente,
            "norma": cleaned_norma,
            "loc_ids": loc_ids,
            "page_num": page_num,
        }

    async def search(
        self,
        query: Optional[str] = None,
        fecha_desde: Optional[str] = None,
        fecha_hasta: Optional[str] = None,
        jurisdiccion: Optional[List[str]] = None,
        roj: Optional[str] = None,
        ecli: Optional[str] = None,
        n_resolucion: Optional[str] = None,
        n_recurso: Optional[str] = None,
        ponente: Optional[str] = None,
        norma: Optional[str] = None,
        localizacion: Optional[List[str]] = None,
        page_num: int = 1,
    ) -> SearchResponse:
        params = self.validate_search_params(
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
            page_num=page_num,
        )
        query = params["query"]
        formatted_desde = params["formatted_desde"]
        formatted_hasta = params["formatted_hasta"]
        jur_values = params["jur_values"]
        roj = params["roj"]
        ecli = params["ecli"]
        n_resolucion = params["n_resolucion"]
        n_recurso = params["n_recurso"]
        ponente = params["ponente"]
        norma = params["norma"]
        loc_ids = params["loc_ids"]

        logger.info(f"Navigating to CENDOJ search form: {self.base_url}")
        response = await self.page.goto(self.base_url, wait_until="domcontentloaded")
        self._check_response(response, self.base_url)
        await self.page.wait_for_load_state("networkidle")

        await self._dismiss_modal()

        # Fill free-text query directly without letting autocomplete overwrite the user's terms
        if query:
            logger.info(f"Filling search query: '{query}'")
            await self.page.fill("input#frmBusquedajurisprudencia_TEXT", query)

        # Fill advanced fields if provided
        if roj:
            logger.info(f"Filling ROJ: '{roj}'")
            await self.page.fill("input#frmBusquedajurisprudencia_ROJ", roj)
        if ecli:
            logger.info(f"Filling ECLI: '{ecli}'")
            await self.page.fill("input#frmBusquedajurisprudencia_ECLI", ecli)
        if n_resolucion:
            logger.info(f"Filling Nº Resolución: '{n_resolucion}'")
            await self.page.fill("input#frmBusquedajurisprudencia_NUMERORESOLUCION", n_resolucion)
        if n_recurso:
            logger.info(f"Filling Nº Recurso: '{n_recurso}'")
            await self.page.fill("input#frmBusquedajurisprudencia_NUMERORECURSO", n_recurso)
        if ponente:
            logger.info(f"Filling Ponente: '{ponente}'")
            await self.page.fill("input#frmBusquedajurisprudencia_PONENTE", ponente)
        if norma:
            await self._select_norma(norma)

        # Fill dates if provided
        if formatted_desde:
            logger.info(f"Filling fecha_desde: '{formatted_desde}'")
            await self.page.fill("input#frmBusquedajurisprudencia_FECHARESOLUCIONDESDE", formatted_desde)

        if formatted_hasta:
            logger.info(f"Filling fecha_hasta: '{formatted_hasta}'")
            await self.page.fill("input#frmBusquedajurisprudencia_FECHARESOLUCIONHASTA", formatted_hasta)

        # Select jurisdictions and locations
        if jur_values:
            await self._select_jurisdicciones(jur_values)
        if loc_ids:
            await self._select_localizaciones(loc_ids)

        # Trigger search
        logger.info("Clicking search button...")
        await self.page.click("button#srcjur_search")

        # Wait for results, explicit zero-results container, or CENDOJ validation/error alert
        logger.info("Waiting for search results container to load...")
        try:
            state_handle = await self.page.wait_for_function(
                """() => {
                    if (document.querySelector('div#jurisprudenciaresults_searchresults a[id^="ref-"]')) {
                        return { status: 'results' };
                    }
                    if (document.querySelector('div.noresults')) {
                        return { status: 'noresults' };
                    }
                    for (const modalId of ['errorsModal', 'warnModal']) {
                        const modal = document.getElementById(modalId);
                        if (modal && modal.offsetParent !== null) {
                            return { status: 'error', message: (modal.innerText || '').trim() };
                        }
                    }
                    const container = document.querySelector('#jurisprudenciaresults');
                    if (container && !container.querySelector('center.loading')) {
                        const txt = (container.innerText || '').trim();
                        const lower = txt.toLowerCase();
                        if (
                            lower.includes('no se ha encontrado ningún resultado') ||
                            lower.includes('no se han encontrado resultados') ||
                            lower.includes('sin resultados')
                        ) {
                            return { status: 'noresults' };
                        }
                        if (lower.includes('no se ha podido atender su petición')) {
                            return { status: 'error', message: txt };
                        }
                    }
                    return null;
                }""",
                timeout=self.RESULTS_TIMEOUT_MS,
            )
            outcome = await state_handle.json_value()
        except Exception as e:
            logger.error(f"Timeout waiting for results: {e}")
            raise RuntimeError(
                f"Tiempo de espera agotado esperando resultados del CENDOJ: {e}"
            ) from e

        if outcome["status"] == "noresults":
            logger.info("Search returned 0 results.")
            return SearchResponse(total=0, results=[])

        if outcome["status"] == "error":
            err_msg = outcome.get("message") or "CENDOJ rechazó la consulta."
            logger.warning(f"CENDOJ returned validation/error message: {err_msg}")
            raise RuntimeError(f"CENDOJ no pudo procesar la búsqueda: {err_msg}")

        total = await self._parse_total_results()

        # Handle pagination if page_num > 1
        if page_num > 1:
            pagination_info = await self.page.evaluate(
                """() => {
                    const input = document.querySelector('input[name="gotopage"]');
                    const container = document.querySelector('#jurisprudenciaresults');
                    const text = container ? (container.innerText || '') : '';
                    const maxMatch = text.match(/Página[\\s\\S]{0,40}?de\\s+(\\d+)/i);
                    const firstLink = document.querySelector('div#jurisprudenciaresults_searchresults a[id^="ref-"]');
                    return {
                        hasPaginator: input !== null,
                        maxPages: maxMatch ? parseInt(maxMatch[1], 10) : null,
                        firstId: firstLink ? firstLink.id : null,
                    };
                }"""
            )

            if not pagination_info["hasPaginator"]:
                logger.info(f"Requested page {page_num}, but search only has 1 page of results.")
                return SearchResponse(total=total, results=[])

            max_pages = pagination_info.get("maxPages")
            if max_pages is not None and page_num > max_pages:
                logger.info(f"Requested page {page_num}, but CENDOJ only exposes {max_pages} pages.")
                return SearchResponse(total=total, results=[])

            logger.info(f"Navigating to page {page_num}...")
            # CENDOJ paginates through the JS helper `goToPage(...)`, reached from a
            # hidden page selector. The anchor tags are inside a `display:none`
            # dropdown, so Playwright cannot click them; call the helper instead.
            jumped = await self.page.evaluate(
                """(target) => {
                    if (typeof goToPage !== 'function') return false;
                    goToPage('jurisprudencia', target);
                    return true;
                }""",
                page_num,
            )

            if not jumped:
                logger.warning("goToPage() no está disponible; se intenta con el selector de página.")
                goto_input = self.page.locator('input[name="gotopage"]').first
                await goto_input.fill(str(page_num))
                await goto_input.press("Enter")

            try:
                await self.page.wait_for_function(
                    """({target, prevFirstId}) => {
                        const loader = document.querySelector('div.loading-results, center.loading');
                        if (loader && loader.offsetParent !== null) return false;
                        const input = document.querySelector('input[name="gotopage"]');
                        const firstLink = document.querySelector('div#jurisprudenciaresults_searchresults a[id^="ref-"]');
                        if (!firstLink) return false;
                        const current = input ? parseInt(input.value, 10) : null;
                        if (current === target) return true;
                        return prevFirstId !== null && firstLink.id !== prevFirstId;
                    }""",
                    arg={"target": page_num, "prevFirstId": pagination_info.get("firstId")},
                    timeout=self.RESULTS_TIMEOUT_MS,
                )
            except Exception as e:
                raise RuntimeError(
                    f"No se pudo cargar la página {page_num} de resultados: {e}"
                ) from e

            # Confirm the widget actually moved to the requested page instead of
            # silently returning page 1 results.
            current_page = await self.page.evaluate(
                """() => {
                    const input = document.querySelector('input[name="gotopage"]');
                    return input ? parseInt(input.value, 10) : null;
                }"""
            )
            if current_page is not None and current_page != page_num:
                raise RuntimeError(
                    f"Se solicitó la página {page_num} pero CENDOJ devolvió la página {current_page}."
                )

            total = await self._parse_total_results()

        # Parse result cards
        results: List[JurisprudenciaResult] = []
        cards_locator = self.page.locator('div#jurisprudenciaresults_searchresults div.searchresult')
        count = await cards_locator.count()
        logger.info(f"Parsing {count} visible result items...")

        for i in range(count):
            try:
                card = cards_locator.nth(i)
                title_el = card.locator('a[id^="ref-"]').first
                if await title_el.count() == 0:
                    continue

                title_text = (await title_el.inner_text()).strip()
                href = await title_el.get_attribute("href")

                if href and not href.startswith("http"):
                    href = (
                        f"https://www.poderjudicial.es{href}"
                        if href.startswith("/")
                        else f"https://www.poderjudicial.es/search/{href}"
                    )

                raw_id = await title_el.get_attribute("id")
                doc_id = raw_id.replace("ref-", "") if raw_id else f"doc_{i}"

                # Fetch metadata attributes
                roj_val = await title_el.get_attribute("data-roj")
                fechares = await title_el.get_attribute("data-fechares")
                fecha = None
                if fechares and len(fechares) == 8 and fechares.isdigit():
                    fecha = f"{fechares[:4]}-{fechares[4:6]}-{fechares[6:8]}"

                # Parse metadata text fields with strict field-boundary lookaheads
                metadatos_el = card.locator("div.metadatos")
                ecli_val = None
                n_resolucion_val = None
                sede = None
                ponente_val = None
                n_recurso_val = None

                if await metadatos_el.count() > 0:
                    meta_text = await metadatos_el.inner_text()
                    boundary = r"(?=\s{2,}|\n|\r|Municipio:|Ponente:|Nº Recurso:|Nº de Resolución:|Fecha:|$)"

                    ecli_match = re.search(r"ECLI:\s*([^\s\n\r]+)", meta_text, re.IGNORECASE)
                    if ecli_match:
                        ecli_val = ecli_match.group(1).strip()

                    res_match = re.search(rf"Nº de Resolución:\s*(.+?){boundary}", meta_text, re.IGNORECASE)
                    if res_match:
                        n_resolucion_val = res_match.group(1).strip()

                    mun_match = re.search(rf"Municipio:\s*(.+?){boundary}", meta_text, re.IGNORECASE)
                    if mun_match:
                        sede = mun_match.group(1).strip()

                    pon_match = re.search(rf"Ponente:\s*(.+?){boundary}", meta_text, re.IGNORECASE)
                    if pon_match:
                        ponente_val = pon_match.group(1).strip()

                    rec_match = re.search(r"Nº Recurso:\s*([^\s\n\r]+)", meta_text, re.IGNORECASE)
                    if rec_match:
                        n_recurso_val = rec_match.group(1).strip()

                # Resolve organo from title
                if " - ROJ:" in title_text:
                    left = title_text.split(" - ROJ:", 1)[0]
                    organo = left.split(", a ", 1)[0].strip() if ", a " in left else left.strip()
                else:
                    organo = title_text.strip()

                # Retrieve full summary (use text_content for display:none hidden summary)
                resumen = None
                hidden_summary_el = card.locator("div.hddnsummary").first
                if await hidden_summary_el.count() > 0:
                    resumen = (await hidden_summary_el.text_content() or "").strip()
                if not resumen:
                    summary_el = card.locator("div.summary").first
                    if await summary_el.count() > 0:
                        resumen = (await summary_el.inner_text()).strip()

                if resumen:
                    resumen = re.sub(r"^(?:Resumen\s+Automático|RESUMEN)\s*:\s*", "", resumen, flags=re.IGNORECASE)
                    resumen = re.sub(r"\s*\(.*?\)\s*Ver más.*$", "", resumen, flags=re.IGNORECASE)
                    resumen = re.sub(r"\s*Ver más.*$", "", resumen, flags=re.IGNORECASE)
                    resumen = resumen.strip() or None

                results.append(
                    JurisprudenciaResult(
                        id=doc_id,
                        titulo=title_text,
                        fecha=fecha,
                        organo=organo,
                        sede=sede,
                        ponente=ponente_val,
                        n_recurso=n_recurso_val,
                        n_resolucion=n_resolucion_val,
                        roj=roj_val,
                        ecli=ecli_val,
                        url_pdf=href,
                        resumen=resumen,
                    )
                )
            except Exception as e:
                logger.error(f"Error parsing item {i}: {e}", exc_info=True)
                continue

        return SearchResponse(total=total, results=results)

    async def download_pdf_bytes(self, pdf_url: str) -> bytes:
        validated_url = self.validate_pdf_url(pdf_url)
        logger.info(f"Resolving real PDF URL from container: {validated_url}")

        # Navigate to the PDF container URL first to resolve the real PDF location
        real_pdf_url = None
        temp_page = None
        try:
            logger.info("Resolving real PDF URL from container page...")
            temp_page = await self.context.new_page()
            container_response = await temp_page.goto(validated_url, wait_until="domcontentloaded", timeout=15000)
            if container_response is not None and container_response.status >= 400:
                logger.warning(f"Container page returned HTTP {container_response.status} for {validated_url}")
            else:
                await temp_page.wait_for_load_state("networkidle")
                # Find direct PDF link or embedded object data attribute
                real_pdf_el = temp_page.locator('object[data*="accessToPDF"], a[href*="accessToPDF"]')
                if await real_pdf_el.count() > 0:
                    element = real_pdf_el.first
                    tag_name = await element.evaluate("el => el.tagName.toLowerCase()")
                    if tag_name == "object":
                        real_pdf_url = await element.get_attribute("data")
                    else:
                        real_pdf_url = await element.get_attribute("href")
        except Exception as e:
            logger.warning(f"Failed resolving real PDF URL from page container: {e}")
        finally:
            if temp_page is not None:
                try:
                    await temp_page.close()
                except Exception:
                    pass

        # Resolve real PDF URL path and validate domain again
        if real_pdf_url:
            if not real_pdf_url.startswith("http"):
                real_pdf_url = (
                    f"https://www.poderjudicial.es{real_pdf_url}"
                    if real_pdf_url.startswith("/")
                    else f"https://www.poderjudicial.es/search/{real_pdf_url}"
                )
            real_pdf_url = self.validate_pdf_url(real_pdf_url)
            logger.info(f"Resolved real PDF URL successfully: {real_pdf_url}")
        else:
            logger.info("Could not resolve specific real PDF URL, falling back to container URL")
            real_pdf_url = validated_url

        # Download PDF bytes using Playwright page context
        pdf_bytes = None
        temp_page = None
        try:
            logger.info(f"Downloading PDF bytes via Playwright navigation from: {real_pdf_url}...")
            temp_page = await self.context.new_page()
            async with temp_page.expect_download(timeout=25000) as download_info:
                await temp_page.goto(real_pdf_url)
            download = await download_info.value
            download_path = await download.path()
            with open(download_path, "rb") as f:
                pdf_bytes = f.read()
            logger.info("Downloaded PDF bytes via Playwright expect_download successfully.")
        except Exception as e:
            logger.warning(f"Playwright download failed: {e}. Trying httpx fallback...")
        finally:
            if temp_page is not None:
                try:
                    await temp_page.close()
                except Exception:
                    pass

        # Fallback to httpx using playwright session cookies
        if not pdf_bytes:
            try:
                cookies = await self.context.cookies()
                cookie_dict = {c["name"]: c["value"] for c in cookies}
                headers = self._build_httpx_headers()
                async with httpx.AsyncClient(
                    cookies=cookie_dict,
                    headers=headers,
                    follow_redirects=True,
                    timeout=20.0,
                ) as client:
                    response = await client.get(real_pdf_url)
                    if response.status_code == 200:
                        pdf_bytes = response.content
                    else:
                        raise CendojHttpError(response.status_code, real_pdf_url)
            except CendojHttpError:
                raise
            except Exception as e:
                logger.error(f"Fallback download also failed: {e}")
                raise RuntimeError(f"No se pudo descargar la sentencia: {e}") from e

        if not pdf_bytes or len(pdf_bytes) < 100 or b"%PDF" not in pdf_bytes[:1024]:
            raise RuntimeError("El archivo descargado del CENDOJ está vacío o no es un PDF válido.")

        return pdf_bytes

    async def download_pdf_text(self, pdf_url: str) -> str:
        validated_url = self.validate_pdf_url(pdf_url)
        logger.info(f"Downloading PDF resolution from: {validated_url}")

        # Check cache first
        cached_text = self._get_cached_text(validated_url)
        if cached_text:
            return cached_text

        pdf_bytes = await self.download_pdf_bytes(validated_url)

        # Extract text using PyPDF
        logger.info("Extracting text from PDF...")
        try:
            pdf_file = io.BytesIO(pdf_bytes)
            reader = PdfReader(pdf_file)
            text_parts = []
            for page in reader.pages:
                text = page.extract_text()
                if text:
                    text_parts.append(text)

            full_text = "\n".join(text_parts)
            logger.info(f"Extracted {len(full_text)} characters.")
            self._set_cached_text(validated_url, full_text)
            return full_text
        except Exception as e:
            logger.error(f"Error parsing PDF file: {e}")
            raise RuntimeError(f"Error de lectura en el formato PDF: {e}") from e
