import hashlib
import logging
import os
import re
from typing import List, Optional

from fastmcp import FastMCP

from app.scraper import CendojScraper, get_data_dir, scraper_slot

logger = logging.getLogger("cendoj_mcp")

# Initialize FastMCP server
mcp = FastMCP("CENDOJ Jurisprudencia")


def _sanitize_filename(filename: Optional[str], default_stem: str, extension: str) -> str:
    ext = extension if extension.startswith(".") else f".{extension}"
    raw = os.path.basename((filename or "").replace("\\", "/")).strip()
    if raw.lower().endswith(ext.lower()):
        raw = raw[: -len(ext)]
    stem = re.sub(r"[^A-Za-z0-9._-]", "", raw).strip("._-")
    if not stem:
        stem = re.sub(r"[^A-Za-z0-9._-]", "", default_stem).strip("._-") or "resolucion"
    return f"{stem}{ext}"


def _resolve_safe_output_path(subdir: str, filename: str) -> str:
    base_dir = os.path.abspath(os.path.join(get_data_dir(), subdir))
    os.makedirs(base_dir, exist_ok=True)
    dest_path = os.path.abspath(os.path.join(base_dir, filename))
    if os.path.commonpath([base_dir, dest_path]) != base_dir:
        raise ValueError("Nombre de archivo no válido.")
    return dest_path


@mcp.tool(
    name="buscar_jurisprudencia",
    description="Busca resoluciones y sentencias judiciales en el portal del CENDOJ de España usando filtros avanzados.",
)
async def buscar_jurisprudencia(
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
    page: int = 1,
) -> str:
    """
    Busca sentencias judiciales en el CENDOJ con filtros detallados.

    Args:
        query: Texto libre para buscar en las sentencias (ej. 'cláusula suelo', 'despido improcedente') (opcional).
        fecha_desde: Fecha de inicio del rango de búsqueda en formato YYYY-MM-DD o DD/MM/AAAA (opcional).
        fecha_hasta: Fecha de fin del rango de búsqueda en formato YYYY-MM-DD o DD/MM/AAAA (opcional).
        jurisdiccion: Lista de jurisdicciones a filtrar. Valores válidos: 'Civil', 'Penal', 'Contencioso-Administrativo' (o 'Contencioso'), 'Social', 'Militar', 'Especial' (opcional).
        roj: Identificador ROJ de la resolución (ej. 'STS 2849/2026') (opcional).
        ecli: Identificador ECLI de la resolución (ej. 'ES:TS:2026:2849') (opcional).
        n_resolucion: Número de la resolución (ej. '437/2026') (opcional).
        n_recurso: Número del recurso judicial (ej. '4115/2023') (opcional).
        ponente: Nombre del Magistrado ponente (opcional).
        norma: Ley o norma jurídica de interés (ej. 'Ley de Arrendamientos Urbanos', 'Código Civil') (opcional).
        localizacion: Lista de Comunidades/Ciudades Autónomas a filtrar (ej. 'Cataluña', 'Madrid', 'Andalucía', 'Castilla y León') (opcional).
        page: Número de página de resultados a recuperar (por defecto es 1).
    """
    logger.info(
        f"MCP Tool buscar_jurisprudencia called with query='{query}', roj='{roj}', ecli='{ecli}', "
        f"page={page}, jurisdiccion={jurisdiccion}, localizacion={localizacion}"
    )
    try:
        # Validate parameters before occupying a browser concurrency slot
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
                response = await scraper.search(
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
                return response.model_dump_json(indent=2)
    except Exception as e:
        logger.error(f"Error in buscar_jurisprudencia: {e}", exc_info=True)
        return f"Error al buscar jurisprudencia en CENDOJ: {str(e)}"


@mcp.tool(
    name="obtener_texto_resolucion",
    description="Descarga un PDF de sentencia de CENDOJ y extrae su texto plano.",
)
async def obtener_texto_resolucion(pdf_url: str) -> str:
    """
    Descarga y extrae el texto plano de una resolución judicial a partir de su enlace directo PDF del CENDOJ.

    Args:
        pdf_url: El enlace de descarga directa del archivo PDF devuelto por la herramienta de búsqueda.
    """
    logger.info(f"MCP Tool obtener_texto_resolucion called with url='{pdf_url}'")
    try:
        validated_url = CendojScraper.validate_pdf_url(pdf_url)
        cached = CendojScraper.get_cached_pdf_text(validated_url)
        if cached is not None:
            return cached

        async with scraper_slot():
            async with CendojScraper() as scraper:
                return await scraper.download_pdf_text(validated_url)
    except Exception as e:
        logger.error(f"Error in obtener_texto_resolucion: {e}", exc_info=True)
        return f"Error al descargar y extraer texto del PDF: {str(e)}"


@mcp.tool(
    name="descargar_pdf_resolucion",
    description="Descarga el archivo PDF original de una resolución judicial del CENDOJ y lo guarda en el servidor/espacio de trabajo local.",
)
async def descargar_pdf_resolucion(pdf_url: str, filename: Optional[str] = None) -> str:
    """
    Descarga y guarda localmente una sentencia judicial en formato PDF a partir de su enlace de descarga.

    Args:
        pdf_url: El enlace de descarga directa del archivo PDF del CENDOJ.
        filename: Nombre de archivo opcional para guardarlo (por defecto se autogenerará un nombre único).
    """
    logger.info(f"MCP Tool descargar_pdf_resolucion called with url='{pdf_url}' and filename='{filename}'")
    try:
        validated_url = CendojScraper.validate_pdf_url(pdf_url)
        url_hash = hashlib.md5(validated_url.encode("utf-8")).hexdigest()[:8]
        safe_name = _sanitize_filename(filename, f"resolucion_{url_hash}", ".pdf")
        dest_path = _resolve_safe_output_path("downloads", safe_name)

        async with scraper_slot():
            async with CendojScraper() as scraper:
                pdf_bytes = await scraper.download_pdf_bytes(validated_url)

        with open(dest_path, "wb") as f:
            f.write(pdf_bytes)

        return f"PDF descargado y guardado correctamente en: {dest_path}"
    except Exception as e:
        logger.error(f"Error in descargar_pdf_resolucion: {e}", exc_info=True)
        return f"Error al descargar la resolución PDF: {str(e)}"


@mcp.tool(
    name="exportar_resolucion_markdown",
    description="Descarga el contenido de una resolución judicial, extrae su texto y lo exporta a un archivo Markdown estructurado con todos sus metadatos.",
)
async def exportar_resolucion_markdown(
    pdf_url: str,
    titulo: Optional[str] = None,
    fecha: Optional[str] = None,
    organo: Optional[str] = None,
    sede: Optional[str] = None,
    ponente: Optional[str] = None,
    roj: Optional[str] = None,
    ecli: Optional[str] = None,
    n_recurso: Optional[str] = None,
    n_resolucion: Optional[str] = None,
    filename: Optional[str] = None,
) -> str:
    """
    Descarga una sentencia, extrae su texto plano y genera un reporte Markdown completo en el espacio de trabajo local.

    Args:
        pdf_url: Enlace directo al PDF en CENDOJ.
        titulo: Título o resumen del fallo (opcional).
        fecha: Fecha del fallo (opcional).
        organo: Órgano judicial (opcional).
        sede: Sede judicial (opcional).
        ponente: Magistrado ponente (opcional).
        roj: Identificador ROJ (opcional).
        ecli: Código ECLI (opcional).
        n_recurso: Número de recurso (opcional).
        n_resolucion: Número de resolución (opcional).
        filename: Nombre de archivo de destino (opcional).
    """
    logger.info(f"MCP Tool exportar_resolucion_markdown called for PDF: {pdf_url}")
    try:
        validated_url = CendojScraper.validate_pdf_url(pdf_url)
        text = CendojScraper.get_cached_pdf_text(validated_url)
        if text is None:
            async with scraper_slot():
                async with CendojScraper() as scraper:
                    text = await scraper.download_pdf_text(validated_url)

        md_content = f"# Resolución Judicial: {titulo or 'Sentencia CENDOJ'}\n\n"
        md_content += "## Metadatos\n"
        md_content += f"* **Fecha**: {fecha or 'No disponible'}\n"
        md_content += f"* **Órgano**: {organo or 'No disponible'}\n"
        md_content += f"* **Sede**: {sede or 'No disponible'}\n"
        md_content += f"* **Magistrado Ponente**: {ponente or 'No disponible'}\n"
        md_content += f"* **Número de Resolución**: {n_resolucion or 'No disponible'}\n"
        md_content += f"* **Número de Recurso**: {n_recurso or 'No disponible'}\n"
        md_content += f"* **ROJ**: {roj or 'No disponible'}\n"
        md_content += f"* **ECLI**: {ecli or 'No disponible'}\n"
        md_content += f"* **Enlace PDF original**: [{validated_url}]({validated_url})\n\n"
        md_content += "---\n\n"
        md_content += "## Texto Completo de la Resolución\n\n"
        md_content += text

        url_hash = hashlib.md5(validated_url.encode("utf-8")).hexdigest()[:8]
        clean_roj = "".join(c for c in (roj or "") if c.isalnum() or c in (" ", "_", "-")).replace(" ", "_")
        default_stem = f"sentencia_{clean_roj or url_hash}"
        safe_name = _sanitize_filename(filename, default_stem, ".md")
        dest_path = _resolve_safe_output_path("exports", safe_name)

        with open(dest_path, "w", encoding="utf-8") as f:
            f.write(md_content)

        return f"Resolución exportada exitosamente a Markdown en: {dest_path}"
    except Exception as e:
        logger.error(f"Error in exportar_resolucion_markdown: {e}", exc_info=True)
        return f"Error al exportar resolución a Markdown: {str(e)}"
