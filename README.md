# MCP-CENDOJ: Servidor MCP y API para el Buscador de Jurisprudencia

<img width="1024" height="1024" alt="MCP-CENDOJ" src="https://github.com/user-attachments/assets/4b6746ba-85af-4199-9a45-3bd0121a8b9c" />


Este proyecto proporciona una **API REST (FastAPI)** y un **Servidor MCP (Model Context Protocol)** para buscar y consultar sentencias y resoluciones judiciales del **CENDOJ** (Centro de Documentación Judicial de España).

Dado que el CENDOJ no dispone de una API pública y protege sus búsquedas con Javascript interactivo, este servicio utiliza **Playwright** para simular búsquedas reales de forma automatizada y robusta, devolviendo resultados limpios en formato JSON y abstrayendo la descarga y extracción de texto de los PDFs de sentencias.

---

## Servidor en Producción (Render)

El servidor está desplegado en **Render** y disponible en:

*   **URL base:** [https://mcp-cendoj.onrender.com](https://mcp-cendoj.onrender.com)
*   **MCP Streamable HTTP (recomendado):** `https://mcp-cendoj.onrender.com/mcp`
*   **MCP SSE (legacy):** `https://mcp-cendoj.onrender.com/mcp/sse`
*   **Documentación API REST (Swagger):** [https://mcp-cendoj.onrender.com/docs](https://mcp-cendoj.onrender.com/docs)
*   **Estado / Health Check:** [https://mcp-cendoj.onrender.com/api/status](https://mcp-cendoj.onrender.com/api/status) · [https://mcp-cendoj.onrender.com/healthz](https://mcp-cendoj.onrender.com/healthz)

Ejemplo de conexión directa desde clientes MCP compatibles con Streamable HTTP (Cursor, VS Code, Claude, MCP Inspector):
```json
{
  "mcpServers": {
    "cendoj-jurisprudencia": {
      "url": "https://mcp-cendoj.onrender.com/mcp"
    }
  }
}
```

> [!NOTE]
> El portal oficial `poderjudicial.es` puede aplicar bloqueos **HTTP 403 Forbidden** a rangos de IP de proveedores cloud/datacenter (como los servidores de Render en Frankfurt). Si al consultar en la instancia cloud recibes un `HTTP 403`, se recomienda ejecutar el servidor en local o en un host con IP en España.

---

## Características

*   **Buscador Automatizado (Playwright):** Automatiza la navegación, la aceptación del Aviso Legal, la simulación de escritura secuencial para activar el buscador y la selección de la sugerencia del CENDOJ para evitar las limitaciones de búsqueda.
*   **API REST con FastAPI:**
    *   `GET /healthz`: Health check ligero para balanceadores y Render.
    *   `GET /api/status`: Verifica la salud, concurrencia activa y endpoints MCP del servicio.
    *   `GET /api/search`: Realiza búsquedas avanzadas con parámetros:
        *   `query`: Texto libre opcional.
        *   `fecha_desde` / `fecha_hasta`: Rango de fechas (`YYYY-MM-DD` o `DD/MM/AAAA`).
        *   `jurisdiccion`: `Civil`, `Penal`, `Contencioso-Administrativo` (o `Contencioso`), `Social`, `Militar`, `Especial`.
        *   `roj`: Identificador ROJ (ej. `STS 2849/2026`).
        *   `ecli`: Código ECLI (ej. `ES:TS:2026:2849`).
        *   `n_resolucion`: Número de resolución.
        *   `n_recurso`: Número de recurso.
        *   `ponente`: Nombre del magistrado ponente.
        *   `norma`: Legislación o norma de interés (usa el buscador de disposiciones del CENDOJ).
        *   `localizacion`: Lista de Comunidades/Ciudades Autónomas (ej. `Andalucía`, `Cataluña`, `Madrid`, `Castilla y León`).
        *   `page`: Número de página (1-indexed).
    *   `GET /api/decision`: Resuelve el contenedor de documentos del CENDOJ, descarga el archivo PDF y extrae su texto plano (con caché SQLite).
    *   `GET /api/decision/download`: Descarga el PDF original de la resolución.
    *   `GET /api/decision/export`: Exporta la resolución con sus metadatos a un archivo Markdown.
*   **Servidor MCP (Model Context Protocol):**
    *   Soporte para modo **Stdio** (para clientes locales de escritorio como Cursor y Claude Desktop).
    *   Soporte para modo **Streamable HTTP** en `/mcp` (estándar remoto recomendado para producción en Render, modo stateless) y **SSE (Server-Sent Events)** en `/mcp/sse` para compatibilidad con clientes legacy.
    *   Herramientas expuestas:
        *   `buscar_jurisprudencia`: Realiza búsquedas con todos los filtros detallados (query, roj, ecli, ponente, recurso, resolución, norma, jurisdicción, localización, fechas, paginación).
        *   `obtener_texto_resolucion`: Descarga un PDF y extrae su texto completo.
        *   `descargar_pdf_resolucion`: Descarga y guarda el PDF original.
        *   `exportar_resolucion_markdown`: Exporta la sentencia y sus metadatos a Markdown.
*   **Compatibilidad con Windows:** Parcheado para evitar problemas con la política del bucle de eventos (`NotImplementedError` en subprocess) en entornos Windows.

---

## Requisitos Previos

*   Python 3.10 o superior instalado.
*   Navegador Chromium de Playwright instalado en el sistema.

---

## Instalación y Configuración (Rápida)

Para facilitar la configuración en Windows, hemos incluido scripts que automatizan todo el proceso:

1.  **Ejecutar configuración automática:**
    Haz doble clic en el archivo **`setup.bat`** (o ejecútalo desde tu consola). Este script se encargará de:
    *   Crear el entorno virtual `.venv`.
    *   Instalar y actualizar todas las dependencias (`requirements.txt`).
    *   Instalar el navegador Chromium requerido por Playwright.
    *   Crear el archivo de configuración `.env` por defecto.

2.  **Registrar en Clientes MCP (Automático):**
    Una vez finalizado el setup, ejecuta la utilidad de instalación automática para vincular el servidor MCP con tus clientes locales:
    ```powershell
    .venv\Scripts\python.exe install_mcp.py
    ```
    Este comando detectará la ruta absoluta de tu repositorio y **registrará automáticamente** el servidor CENDOJ en las configuraciones globales de:
    *   **Claude Desktop** (`claude_desktop_config.json`)
    *   **Antigravity IDE** (`mcp_config.json`)

---

## Instalación y Configuración Manual (Alternativa)

Si no deseas utilizar los scripts de automatización, puedes inicializar el proyecto manualmente siguiendo estos pasos:

1.  **Crear el entorno virtual de Python:**
    ```powershell
    python -m venv .venv
    ```

2.  **Activar el entorno virtual:**
    *   **En Windows (PowerShell):**
        ```powershell
        .venv\Scripts\Activate.ps1
        ```
    *   **En macOS/Linux o Git Bash:**
        ```bash
        source .venv/bin/activate
        ```

3.  **Instalar dependencias:**
    ```powershell
    pip install --upgrade pip
    pip install -r requirements.txt
    ```

4.  **Instalar el navegador Chromium para Playwright:**
    ```powershell
    playwright install chromium
    ```

5.  **Crear el archivo de configuración `.env`:**
    Crea un archivo llamado `.env` en la raíz del proyecto y escribe la siguiente línea:
    ```env
    CENDOJ_HEADLESS=true
    ```

---

## Guía de Ejecución

El script `run.py` es el punto de entrada unificado:

### 1. Ejecutar como API REST y Servidor MCP Remoto (FastAPI)
Para levantar el servidor web:
```powershell
.venv\Scripts\python.exe run.py api
```
El servidor se iniciará en **http://localhost:8000** (o en el puerto definido por la variable `PORT`).
*   **Documentación Interactiva (Swagger/OpenAPI):** Visita [http://localhost:8000/docs](http://localhost:8000/docs) para interactuar directamente con la API REST.
*   **Endpoint MCP Streamable HTTP (recomendado):** Accesible en [http://localhost:8000/mcp](http://localhost:8000/mcp).
*   **Endpoint MCP SSE (legacy):** Accesible en [http://localhost:8000/mcp/sse](http://localhost:8000/mcp/sse).
*   **Health Check:** Accesible en [http://localhost:8000/healthz](http://localhost:8000/healthz).

---

## Despliegue en Producción en Render

El repositorio incluye un [`Dockerfile`](Dockerfile), [`.dockerignore`](.dockerignore) y un Blueprint [`render.yaml`](render.yaml) listos para desplegar tu propia instancia del servidor MCP + API REST en **Render** con Playwright y Chromium preinstalados.

[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/ComputingVictor/MCP-CENDOJ)

### Despliegue rápido con Blueprint (`render.yaml`)

1. Pulsa el botón **Deploy to Render** anterior (o en [dashboard.render.com](https://dashboard.render.com/) selecciona **New + > Blueprint** y conecta `ComputingVictor/MCP-CENDOJ`).
2. Render detectará automáticamente [`render.yaml`](render.yaml) y creará el servicio web Docker `mcp-cendoj` en la región `frankfurt` (UE) con health check en `/healthz`.
3. *(Recomendado si despliegas una instancia privada)* Añade la variable de entorno **`CENDOJ_API_KEY`** en el panel de Render para proteger `/api/*` y `/mcp*` mediante `Authorization: Bearer <tu-clave>` o `X-API-Key: <tu-clave>`.
4. Una vez desplegado, verifica el servicio abriendo `https://mcp-cendoj.onrender.com/api/status` (o la URL que te asigne Render).

### Variables de entorno en producción

| Variable | Por defecto | Descripción |
|---|---|---|
| `PORT` | `8000` (`10000` en Docker/Render) | Puerto HTTP donde escucha Uvicorn (inyectado automáticamente por Render). |
| `CENDOJ_HEADLESS` | `true` | Ejecuta Chromium en modo headless. |
| `CENDOJ_MAX_CONCURRENCY` | `2` (`1` en Docker/Render) | Límite de navegadores Chromium simultáneos. Usa `1` en Render **Starter** (512 MB RAM) y `2–3` en **Standard** (2 GB+ RAM). |
| `CENDOJ_QUEUE_TIMEOUT_SECONDS` | `60` | Segundos máximos esperando un slot libre antes de responder HTTP `503`. |
| `CENDOJ_DATA_DIR` | raíz del proyecto (`/tmp/cendoj` en Docker) | Carpeta para la caché SQLite, descargas y exportaciones. Si montas un Render Persistent Disk (p. ej. `/var/data/cendoj`), apunta esta variable allí para conservar la caché entre despliegues. |
| `CENDOJ_API_KEY` | *(vacía)* | Si se define, exige autenticación Bearer / `X-API-Key` en `/api/*` y `/mcp*` (manteniendo públicos `/healthz` y `/api/status`). |
| `CENDOJ_USER_AGENT` | *(automático)* | Permite sobreescribir el User-Agent dinámico de Chromium si fuera necesario. |
| `CENDOJ_ALLOWED_HOSTS` | *(libre)* | Lista separada por comas de hosts permitidos para el servidor MCP. |
| `CENDOJ_ALLOWED_ORIGINS` | `*` | Lista separada por comas de orígenes CORS permitidos. |

### Conectar clientes MCP al servidor desplegado en Render

*   **Streamable HTTP (recomendado — Claude, Cursor, VS Code, MCP Inspector):**
    *   URL: `https://mcp-cendoj.onrender.com/mcp`
    *   Cabecera opcional (si configuraste `CENDOJ_API_KEY`): `Authorization: Bearer <tu-clave>`
*   **SSE (clientes legacy):**
    *   URL: `https://mcp-cendoj.onrender.com/mcp/sse`

Ejemplo de configuración para Cursor / clientes compatibles con Streamable HTTP (con `CENDOJ_API_KEY` activada):
```json
{
  "mcpServers": {
    "cendoj-jurisprudencia": {
      "url": "https://mcp-cendoj.onrender.com/mcp",
      "headers": {
        "Authorization": "Bearer TU_CENDOJ_API_KEY"
      }
    }
  }
}
```

### 2. Ejecutar como Servidor MCP Stdio (Consola/Entrada Estándar)
Para iniciar el servidor MCP utilizando la entrada y salida estándar (ideal para integrar en herramientas de escritorio locales):
```powershell
.venv\Scripts\python.exe run.py mcp
```

---

## Integración Manual con Clientes MCP (Opcional)

Si prefieres realizar el registro de manera manual en lugar de usar `install_mcp.py`:

### Claude Desktop
Para conectar este servidor MCP con Claude Desktop, edita tu archivo de configuración `claude_desktop_config.json` (usualmente en `%APPDATA%\Claude\claude_desktop_config.json` en Windows) y añade la configuración del servidor:

```json
{
  "mcpServers": {
    "cendoj-jurisprudencia": {
      "command": "c:/workspace-github/MCP-CENDOJ/.venv/Scripts/python.exe",
      "args": ["c:/workspace-github/MCP-CENDOJ/run.py", "mcp"],
      "env": {
        "CENDOJ_HEADLESS": "true"
      }
    }
  }
}
```

### Cursor
Para utilizar el servidor en Cursor:
1.  Ve a **Settings > Features > MCP**.
2.  Haz clic en **+ Add New MCP Server**.
3.  Configura los siguientes valores:
    *   **Name:** `CENDOJ`
    *   **Type:** `command`
    *   **Command:** `c:/workspace-github/MCP-CENDOJ/.venv/Scripts/python.exe c:/workspace-github/MCP-CENDOJ/run.py mcp`

## Guía de Prompts en Lenguaje Natural (CENDOJ MCP)

Esta guía muestra cómo puedes hablarle al asistente en lenguaje natural y conversacional (como si hablaras con un colega o un abogado), y cómo la IA se encarga de traducir tu petición en consultas técnicas para el buscador del CENDOJ.

### 💬 Ejemplos Prácticos de Interacción Conversacional

1. **Consultar dudas sobre accidentes en situaciones modernas**
   * **Tu prompt en lenguaje natural:** *"Oye, búscame casos de teletrabajadores que se hayan tropezado en su propia cocina durante el horario de trabajo y si los tribunales lo han aceptado como accidente laboral."*
   * **Cómo lo procesa la IA tras bambalinas:** Busca términos como `"accidente de trabajo"`, `"teletrabajo"`, `"cocina"` u `"domicilio"` en la jurisdicción social, descarga los textos de las sentencias y analiza los hechos probados.
   * **Respuesta que recibes:** Un resumen de si los tribunales consideran la cocina como "lugar de trabajo" durante la jornada y qué requisitos exigen.

2. **Investigar fallos en una zona geográfica específica**
   * **Tu prompt en lenguaje natural:** *"Necesito ver sentencias recientes de aquí de Castilla y León sobre despidos disciplinarios a empleados que se quedaron dormidos durante su turno de vigilancia."*
   * **Cómo lo procesa la IA tras bambalinas:** Filtra por la Comunidad Autónoma (`localizacion: ["Castilla y León"]`), busca los términos `"despido disciplinario"` y `"vigilante"` en la jurisdicción `Social`, ordenando por fecha reciente.
   * **Respuesta que recibes:** La lista de las últimas sentencias dictadas por los tribunales de Castilla y León sobre ese tema y si los despidos se declararon procedentes o improcedentes.

3. **Analizar la doctrina del Tribunal Supremo sobre temas familiares**
   * **Tu prompt en lenguaje natural:** *"Dime qué dice el Tribunal Supremo sobre si los padres separados están obligados a seguir pagando la carrera universitaria a hijos mayores de 25 años que no muestran mucho interés en estudiar."*
   * **Cómo lo procesa la IA tras bambalinas:** Filtra por jurisdicción civil y localización Madrid (donde está el TS), buscando `"pensión de alimentos"`, `"hijos mayores de edad"`, `"estudios"`, `"aprovechamiento"`.
   * **Respuesta que recibes:** Una explicación del criterio de "falta de aprovechamiento académico" y la edad límite según la jurisprudencia del Tribunal Supremo.

4. **Reclamaciones contra administraciones locales**
   * **Tu prompt en lenguaje natural:** *"Quiero reclamar al ayuntamiento porque metí el pie en un socavón de la calzada mientras corría. ¿Hay sentencias en Castilla y León donde hayan condenado al ayuntamiento por esto o suelen echarle la culpa al peatón?"*
   * **Cómo lo procesa la IA tras bambalinas:** Busca en el orden Contencioso-Administrativo de la región por `"responsabilidad patrimonial"`, `"caída peatón"`, `"socavón"` o `"bache"`, analizando la concurrencia de culpas.
   * **Respuesta que recibes:** Un análisis de la probabilidad de éxito basándote en si los jueces locales consideran que el peatón debió ser más diligente o si la falta de mantenimiento del ayuntamiento es la causa exclusiva.

5. **Resumir y explicar sentencias de gran repercusión**
   * **Tu prompt en lenguaje natural:** *"Tengo entendido que hay una sentencia famosa del Supremo sobre los intereses abusivos de las tarjetas revolving de Wizink. Búscala, léela entera y explícame en dos párrafos sencillos qué decidió el tribunal sobre el porcentaje de interés."*
   * **Cómo lo procesa la IA tras bambalinas:** Localiza la sentencia clave (ej. usando palabras clave como `"Wizink"`, `"revolving"`, `"usura"`), descarga su PDF completo usando `obtener_texto_resolucion`, lee los fundamentos de derecho y redacta el resumen ejecutivo.
   * **Respuesta que recibes:** Una explicación sencilla libre de tecnicismos complejos sobre el umbral a partir del cual el interés se considera usurario y nulo.

---

## Pruebas y Verificación

El proyecto cuenta con suites automatizadas en `tests/` ejecutables con `pytest`:
*   **Tests unitarios y de seguridad/API (offline, rápidos):**
    ```bash
    .venv/bin/pytest -v tests/test_scraper_unit.py tests/test_api_mcp.py
    ```
*   **Tests de integración real contra CENDOJ (end-to-end como usuario final):**
    ```bash
    .venv/bin/pytest -v tests/test_scraper.py tests/test_e2e_user_flows.py
    ```

---

## Descargo de Responsabilidad y Términos de Uso

> [!WARNING]
> **LEER ATENTAMENTE ANTES DE UTILIZAR LA HERRAMIENTA**
>
> Este software es una utilidad de automatización de código abierto provista únicamente con fines **educativos, de investigación académica y para consultas individuales de carácter privado**. 

### 1. Cumplimiento de las Normativas del CENDOJ y CGPJ
El sitio web del portal del **CENDOJ** (Centro de Documentación Judicial del Consejo General del Poder Judicial de España) establece términos de acceso específicos. Al utilizar este software, el usuario asume toda la responsabilidad de cumplir con dichas políticas:
*   **Uso Particular:** El acceso al buscador del CENDOJ está restringido únicamente a consultas individuales y particulares de carácter no mercantil.
*   **Prohibición de Descarga Masiva y Fines Comerciales:** De acuerdo con las directrices del CGPJ, está terminantemente prohibido el uso de herramientas automáticas para la extracción masiva de jurisprudencia (*web scraping* masivo) y la explotación comercial de su base de datos. Si requieres reutilizar los datos con fines comerciales o masivos, debes solicitar una licencia de reutilización formal directamente ante el CENDOJ.
*   **Frecuencia de Consultas:** Se recomienda encarecidamente utilizar esta herramienta con moderación y pausas razonables para no saturar los servidores públicos del CENDOJ ni infringir sus límites razonables de servicio.

### 2. Protección de Datos Personales (RGPD / LOPDGDD)
Las sentencias publicadas por el CENDOJ han sido previamente sometidas a un proceso de anonimización/seudonimización. El Reglamento General de Protección de Datos (RGPD) y la Ley Orgánica 3/2018 (LOPDGDD) prohíben estrictamente el uso de estas informaciones para la reidentificación de personas físicas implicadas en los procedimientos judiciales. El usuario final es el único responsable legal del tratamiento que dé a los textos extraídos por este software.

### 3. Exención de Responsabilidad Legal
Los desarrolladores y contribuidores de este proyecto:
*   **No se hacen responsables** del uso indebido, fraudulento o ilegal que el usuario final pueda hacer de esta API o servidor MCP.
*   **No asumen ninguna responsabilidad** ante posibles bloqueos de direcciones IP, acciones legales, apercibimientos judiciales o cualquier medida que el CGPJ pudiera adoptar contra el usuario final como consecuencia del uso de este software.
*   Proporcionan la herramienta **"tal cual"** (*as is*), sin garantías de ningún tipo respecto a su continuidad, disponibilidad técnica o exactitud de los resultados devueltos si la web del CENDOJ modifica su estructura o diseño.

---

## Licencia

Este proyecto se distribuye bajo la **Licencia MIT**. Consulta el archivo [LICENSE](LICENSE) para más detalles.

