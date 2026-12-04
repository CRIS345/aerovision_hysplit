# AeroVision — Documentación Técnica

Plataforma para **monitoreo de calidad del aire, cálculo de trayectorias y dispersión atmosférica (HYSPLIT), focos de calor (NASA FIRMS) y visualización geoespacial en ArcGIS Experience Builder**, con API REST en FastAPI y frontend Flutter Web.

> Ecosistema: este repositorio (backend) + **frontend Flutter** ([CRIS345/aerovision_app](https://github.com/CRIS345/aerovision_app)) + `hysplit_linux` (motor HYSPLIT local).

**Contenido**

1. [Visión general y arquitectura](#1-visión-general-y-arquitectura)
2. [Stack tecnológico](#2-stack-tecnológico)
3. [Módulo 1 — Ciudades y departamentos](#3-módulo-1--listado-de-ciudades-y-departamentos)
4. [Módulo 2 — HYSPLIT](#4-módulo-2--hysplit-motor-local--noaa-ready-api)
5. [Módulo 3 — ArcGIS Experience Builder](#5-módulo-3--arcgis-experience-builder-y-widget-aerovision-bridge)
6. [Módulo 4 — Focos de calor (NASA FIRMS)](#6-módulo-4--focos-de-calor-nasa-firms)
7. [Configuración y variables de entorno](#7-configuración-y-variables-de-entorno)
8. [Despliegue](#8-despliegue)

---

## 1. Visión general y arquitectura

Componentes principales:

| Componente | Tecnología | Rol |
|---|---|---|
| `main.py` + `routers/` | FastAPI (Python 3.12) | API REST unificada |
| `core/celery_app.py`, `tasks/` | Celery + Celery Beat | Tareas asíncronas (HYSPLIT local, descarga GDAS1) |
| `services/cache_service.py` | Redis | Caché de resultados (TTL 3 h) |
| `services/history_service.py` | MongoDB | Historial de simulaciones |
| `services/hysplit_service.py` | HYSPLIT (local `hyts_std` + NOAA READY API) | Motor de dispersión/trayectorias |
| `experience-builder/…/aerovision-bridge` | ArcGIS Experience Builder widget (React/TS) | Puente con el frontend vía `postMessage` |
| `frontend/` (web) + [frontend Flutter](https://github.com/CRIS345/aerovision_app) | Flutter Web | Interfaz de usuario |

### Diagrama de alto nivel

```
┌────────────────────┐   postMessage   ┌──────────────────────────────┐
│  Flutter Web (front)│ ◄─────────────► │ ArcGIS Experience Builder    │
│  aerovision_app     │  (iframe)       │  widget: aerovision-bridge   │
└─────────┬──────────┘                 └──────────────┬───────────────┘
          │ HTTP/REST                                  │ (FeatureServer /
          ▼                                            │  Geocoder públicos)
┌──────────────────────────────┐                       │
│  FastAPI (main.py)           │                       │
│  /colombia  /hysplit  /api/v1│                       │
└──┬───────┬───────┬───────┬───┘                       │
   │       │       │       │                           │
   ▼       ▼       ▼       ▼                           │
 Redis  MongoDB  Celery  Motor HYSPLIT                 │
 (caché) (hist)  (worker)  ├─ local hyts_std           │
                           └─ NOAA READY API           │
                                    ▲                  │
                                    │                  │
                          NASA FIRMS API (focos) ──────┘
                          api-colombia.com (dptos/ciudades)
```

---

## 2. Stack tecnológico

- **Backend:** Python 3.12, FastAPI, Pydantic v2 (`pydantic-settings`), uvicorn.
- **Tareas:** Celery (`core/celery_app.py`), broker/backend Redis, Celery Beat (sync semanal GDAS1).
- **Datos:** MongoDB (historial), Redis (caché).
- **Geo:** GeoPandas, GDAL/GEOS/PROJ.
- **Motor HYSPLIT:** binario `hyts_std` (Linux) + NOAA READY Web API v0.8.0.
- **Frontend:** Flutter Web + `dio`.
- **Visor:** ArcGIS Experience Builder 1.21 (`exbVersion`), widget React/TypeScript (`jimu-core`, `jimu-arcgis`, `@arcgis/core`).
- **Infra:** Docker Compose, nginx-proxy-manager (reverse proxy), uv (gestor de paquetes Python).

---

## 3. Módulo 1 — Listado de ciudades y departamentos

**Propósito:** proveer al frontend la relación de departamentos y ciudades de Colombia para los selectores de ubicación.

**Archivos:**
- Router: [routers/api_colombia/api_colombia.py](routers/api_colombia/api_colombia.py)
- Modelos: [models/department_model.py](models/department_model.py), [models/city_model.py](models/city_model.py)
- Cliente HTTP reutilizable: [services/http_client/http_client.py](services/http_client/http_client.py)

**Funciones clave:**

| Función | Ubicación | Descripción |
|---|---|---|
| `get_departments()` | `api_colombia.py` | Endpoint `GET /colombia/departments`; consulta `api-colombia.com`, valida cada ítem con `Department` y normaliza la respuesta |
| `get_cities(id)` | `api_colombia.py` | Endpoint `GET /colombia/cities?id={id}`; consulta las ciudades de un departamento y las valida con `City` |
| `HttpClient.get(url)` | `http_client.py` | Cliente `httpx.AsyncClient` reutilizable para las llamadas salientes |
| `Department.model_validate()` / `City.model_validate()` | modelos | Validación/normalización Pydantic de la respuesta externa |

**Endpoints (prefijo `/colombia`):**

| Método | Ruta | Descripción | Fuente externa |
|---|---|---|---|
| `GET` | `/colombia/departments` | Lista todos los departamentos | `api-colombia.com/api/v1/Department` |
| `GET` | `/colombia/cities?id={id}` | Lista ciudades de un departamento (`id` obligatorio) | `api-colombia.com/api/v1/Department/{id}/cities` |

**Comportamiento:**
1. El backend actúa como **proxy** de la API pública `api-colombia.com` (URL configurable en `API_COLOMBIA_URL`).
2. Valida las respuestas con modelos Pydantic (`Department`, `City`, `CityCapital`) y normaliza a `{status, status_code, response}`.
3. Errores de conexión → `HTTP 500`; errores de la API externa → reenvío del código de estado.

---

## 4. Módulo 2 — HYSPLIT (motor local + NOAA READY API)

**Propósito:** calcular trayectorias (backward/forward) y dispersión de contaminantes, y generar salidas GIS (GeoJSON, KMZ, Shapefile, tdump, GIF).

**Archivos principales:**

| Archivo | Responsabilidad |
|---|---|
| [routers/hysplit/hysplit_router.py](routers/hysplit/hysplit_router.py) | Router legacy `/hysplit` (status, fires, trajectory, batch-fires) |
| [routers/api_v1/router.py](routers/api_v1/router.py) | Agrega `trajectories`, `meteo`, `fires`, `history` |
| [routers/api_v1/trajectories.py](routers/api_v1/trajectories.py) | Endpoints v1 de trayectorias + descargas + visualizador |
| [routers/api_v1/meteo.py](routers/api_v1/meteo.py) | Descarga y listado de archivos meteorológicos GDAS1 |
| [services/hysplit_service.py](services/hysplit_service.py) | Orquestador: cascada de motores, llamadas NOAA READY, exportación |
| [services/hysplit_runner.py](services/hysplit_runner.py) | Ejecución del binario local `hyts_std` |
| [services/hysplit_concentration_runner.py](services/hysplit_concentration_runner.py) | Concentración (`hycs_std`) |
| [services/tdump_parser.py](services/tdump_parser.py) | Parser de `tdump` → GeoDataFrames/Pydantic |
| [services/meteo_downloader.py](services/meteo_downloader.py) | Descarga streaming de GDAS1 desde NOAA ARL |
| [services/kmz_export.py](services/kmz_export.py) | Export KMZ (Google Earth) |
| [services/shapefile_export.py](services/shapefile_export.py) | Export Shapefile (.zip) |
| [tasks/celery_tasks.py](tasks/celery_tasks.py) | Tareas Celery (`run_trajectory_task`, sync GDAS1) |

### 4.1 Funciones clave

| Función | Ubicación | Descripción |
|---|---|---|
| `HysplitService.run_trajectory(req)` | `hysplit_service.py` | Punto de entrada: resuelve motor, caché, persistencia en historial y devuelve GeoJSON |
| `_call_local_engine(req)` | `hysplit_service.py` | Ejecuta `hyts_std` local (Celery o hilo directo) con GDAS1 |
| `_call_remote_engine(req)` | `hysplit_service.py` | Llama a un motor remoto (`HYSPLIT_ENGINE_URL`) con polling |
| `_call_ready_api(req)` | `hysplit_service.py` | Llama a NOAA READY `/api/v1/traj`, descarga ZIP y parsea `tdump` |
| `_call_ready_dispersion(req)` | `hysplit_service.py` | Llama a NOAA READY `/api/v1/disp`, extrae isolíneas de concentración |
| `_extract_dispersion_features(...)` | `hysplit_service.py` | Convierte `gis.zip`/shapefiles de NOAA en features GeoJSON (`smoke_contour`) |
| `_generate_atmospheric_trajectory(...)` | `hysplit_service.py` | **Fallback físico sintético** cuando no hay motor disponible |
| `normalize_noaa_model(name)` | `hysplit_service.py` | Normaliza el nombre del modelo meteorológico a opciones NOAA |
| `sanitize_ready_base_url(url)` | `hysplit_service.py` | Corrige hostname/ruta de la URL base de NOAA READY |
| `get_standard_noaa_concentration_color(conc)` | `hysplit_service.py` | Color oficial NOAA según concentración (escala 1:1 con la web) |
| `run_hysplit_simulation(req, id)` | `hysplit_runner.py` | Escribe `CONTROL`, `ASCDATA.CFG`, `SETUP.CFG` y ejecuta `hyts_std` |
| `resolve_valid_simulation_time(req, dir)` | `hysplit_runner.py` | Ajusta la fecha dentro de la cobertura del archivo GDAS1 |
| `parse_tdump_file(...)` | `tdump_parser.py` | Parser central de `tdump` → puntos/líneas |
| `run_trajectory_task` | `celery_tasks.py` | Tarea Celery que envuelve el cálculo (local o NOAA) |
| `sync_weekly_gdas1_task` / `download_specific_gdas1_task` | `celery_tasks.py` | Descarga GDAS1 (semanal programada / bajo demanda) |
| `download_gdas1_file(filename)` | `meteo_downloader.py` | Descarga streaming desde NOAA ARL / S3 |

### 4.2 Motores de cálculo

El servicio define tres motores (`engine`) en [models/hysplit_model.py](models/hysplit_model.py):

| Motor | Descripción |
|---|---|
| `local_gdas` | Ejecuta `hyts_std` local (Celery o hilo directo) con archivos GDAS1 locales |
| `noaa_ready` | Llama a la API oficial NOAA READY (`/api/v1/traj`, `/api/v1/disp`) |
| `auto` | **Cascada:** local → motor remoto (`HYSPLIT_ENGINE_URL`) → NOAA READY → fallback físico |

**Flujo de `auto`** (ver `run_trajectory`):
1. Intenta motor local integrado (Celery + `hyts_std`).
2. Si falla y existe `HYSPLIT_ENGINE_URL`, intenta el motor remoto (polling).
3. Si falla y hay `HYSPLIT_API_KEY`, llama NOAA READY API.
4. Si todo falla, genera trayectoria con **fallback físico atmosférico** (`_generate_atmospheric_trajectory`).

### 4.3 NOAA READY API

- Cliente: `_call_ready_api` (trayectorias) y `_call_ready_dispersion` (dispersión).
- Autenticación: header `Ready-API-Key`.
- La API es asíncrona: se envía la solicitud, se recibe un `uuid` y luego se consulta su estado (`/api/v1/traj/status/{uuid}` o `/api/v1/disp/status/{uuid}`) hasta que esté `COMPLETED`. Para no agotar la cuota de 250 llamadas/día, el ciclo de polling se configura con:

| Variable | Default | Descripción |
|---|---|---|
| `HYSPLIT_API_INITIAL_DELAY_SECONDS` | `8` | Espera inicial antes de la primera consulta de estado (da tiempo a NOAA a encolar el trabajo). |
| `HYSPLIT_API_POLL_INTERVAL_SECONDS` | `10` | Intervalo entre una consulta de estado y la siguiente. |
| `HYSPLIT_API_MAX_POLL_ATTEMPTS` | `6` | Número máximo de consultas de estado antes de declarar `TimeoutError`. |

Tiempo máximo de espera aproximado = `INITIAL_DELAY + POLL_INTERVAL × MAX_POLL_ATTEMPTS` (con los defaults: `8 + 10 × 6 = 68 s`).

- Descarga el paquete `.zip` (JOBxxxx.zip), extrae `tdump.txt`, `hysplit.kmz`, `gis.zip`, `hysplit.gif`.
- Normalización de colores de concentración: `get_standard_noaa_concentration_color` (escala oficial NOAA).

### 4.4 Meteorología (GDAS1)

- Endpoints en [routers/api_v1/meteo.py](routers/api_v1/meteo.py): `GET /files`, `GET /check-file`, `POST /start-download`, `GET /download-progress/{filename}`, `GET /date-range`, `POST /sync-now`, `POST /download-week`.
- Celery Beat programa `sync_weekly_gdas1_task` cada lunes 06:00 UTC.
- Retención: `METEO_RETENTION_WEEKS`.

### 4.5 Descargas y salidas

Endpoints de descarga (prefijo `/api/v1/trajectories`):

| Ruta | Salida |
|---|---|
| `/{id}/download/zip` | Paquete ZIP completo |
| `/{id}/download/shapefile` | Shapefile (.zip) |
| `/{id}/download/kmz` | KMZ Google Earth |
| `/{id}/download/geojson` | GeoJSON |
| `/{id}/download/tdump` | tdump crudo |
| `/{id}/view` | Visor HTML (Leaflet + Chart.js) |
| `export/kmz`, `export/shp` | Export de GeoJSON arbitrario |

**Nombrado estandarizado** (ver [core/naming.py](core/naming.py)): `ddmmaa_nombreCliente` (ej. `291126_incendio_boyaca`).

### 4.6 Historial

- [services/history_service.py](services/history_service.py) guarda en MongoDB (`simulation_history`).
- Endpoints en [routers/api_v1/history.py](routers/api_v1/history.py): listar, detalle, renombrar, eliminar, descargas.

---

## 5. Módulo 3 — ArcGIS Experience Builder y widget `aerovision-bridge`

**Propósito:** puente "headless" (sin UI visible, `display: none`) entre el frontend Flutter y el mapa de ArcGIS Experience Builder. Renderiza trayectorias, plumas, focos de calor, mediciones y navegación, y consulta servicios de geocodificación.

**Archivos del widget** (en [experience-builder/client/your-extensions/widgets/aerovision-bridge/](experience-builder/client/your-extensions/widgets/aerovision-bridge/)):

| Archivo | Rol |
|---|---|
| `manifest.json` | Metadatos del widget (`aerovision-bridge`, exbVersion `1.21.0`) |
| `config.json` / `src/config.ts` | Configuración (`autoZoomOnMarker`) |
| `src/setting/setting.tsx` | Página de configuración en el builder (selector de mapa + switch) |
| `src/runtime/widget.tsx` | **Lógica principal** (≈2356 líneas) |

### 5.1 Cómo recibe eventos desde el frontend

El widget se embebe en un **iframe** dentro de Flutter Web. La comunicación es por `window.postMessage` (en el widget) y `IFrameElement.contentWindow.postMessage` (en Flutter).

- Lado Flutter ([CRIS345/aerovision_app](https://github.com/CRIS345/aerovision_app)): `lib/core/services/bridge/arcgis_bridge_web.dart` — inyecta un listener JS que filtra mensajes con `source === 'ARCGIS_EXB'` y los reenvía a un `StreamController`.
- Lado widget: `window.addEventListener('message', handleMessage)` en [widget.tsx](experience-builder/client/your-extensions/widgets/aerovision-bridge/src/runtime/widget.tsx).

### 5.2 Funciones clave del widget

| Función | Ubicación | Descripción |
|---|---|---|
| `activeViewChangeHandler(jmv)` | `widget.tsx` | Conecta con `JimuMapView` (mapa activo) |
| `computeBearing` / `getDistanceKm` / `computeDestination` | `widget.tsx` | Cálculos geodésicos (acimut, Haversine, traslación esférica) |
| `createPlumeGeometry(...)` | `widget.tsx` | Construye polígonos cónicos de dispersión de humo |
| `firmsSeverityForFrp(frp)` | `widget.tsx` | Clasifica severidad/color del foco según FRP (MW) |
| `renderFirmsHotspots(layer, points)` | `widget.tsx` | Renderiza puntos FIRMS con `Graphic` + popup |
| `showOrUpdateFirmsLegend` / `hideFirmsLegend` | `widget.tsx` | Leyenda de convenciones FRP en el mapa |
| `fetchFirmsHotspots(apiUrl, source, hours, date)` | `widget.tsx` | Consulta el proxy FIRMS del backend |
| `fetchIntersectedMunicipalities(coords)` | `widget.tsx` | Consulta espacial de municipios sobrevolados por la trayectoria |
| `runFlowAnimation(currentTime)` | `widget.tsx` | Animación continua de flechas de flujo a lo largo de la trayectoria |
| `handleMessage(event)` | `widget.tsx` | **Dispatcher central** de acciones entrantes (switch) |

### 5.3 Contrato de eventos entrantes (frontend → widget)

Manejados en el `switch (data.action)` de `handleMessage`:

| Action | Función/efecto |
|---|---|
| `START_MEASURE_MODE` | Activa modo medición interactiva (cursor crosshair, desactiva popup) |
| `CANCEL_MEASURE_MODE` | Cancela modo medición |
| `ADD_MARKER` | Agrega marcador (con color/tamaño/zoom opcionales) |
| `MEASURE_DISTANCE` | Traza distancia A→B con marcadores + polilínea |
| `TOGGLE_FIRE_DISPERSION` | Activa/desactiva capa VIIRS + genera plumas cónicas de dispersión (`createPlumeGeometry`) |
| `TOGGLE_FIRMS_HOTSPOTS` | Activa/desactiva capa FIRMS en tiempo real + polling cada 5 min |
| `LOAD_SIMULATION` / `LOAD_HYSPLIT_TRAJECTORY` | Renderiza GeoJSON de trayectoria/dispersión + animación de flujo |
| `CLEAR_HYSPLIT` | Limpia capas HYSPLIT y detiene animación |
| `UPDATE_SLIDER_FILTER` | Filtra capa por `definitionExpression` |
| `HIGHLIGHT_DEPARTMENT` | Resalta silueta departamental (polígono) |
| `CLEAR_DEPARTMENT_HIGHLIGHT` | Limpia resaltado de departamento/municipios |
| `CLEAR_GRAPHICS` | Limpia gráficos y restablece mediciones |
| `QUERY_FEATURE_COORDINATES` | Consulta coordenadas/polígono de departamento o municipio (centroides, capas locales, FeatureServer, geocoder) |
| `GO_TO` | Centra y hace zoom a coordenadas |

### 5.4 Eventos salientes (widget → frontend)

Enviados con `window.parent.postMessage(..., '*')`, siempre con `source: 'ARCGIS_EXB'`:

| Action | Cuándo se emite |
|---|---|
| `MAP_READY` | El visor quedó listo |
| `POINT_A_SELECTED` | Primer clic del modo medición |
| `MEASURE_COMPLETED` | Segundo clic, con distancia calculada |
| `MEASURE_MODE_STARTED` / `MEASURE_MODE_CANCELLED` | Confirmación de estado del modo medición |
| `MAP_CLICKED` | Clic normal (incluye depto/municipio si lo detecta por `hitTest`) |
| `MARKER_ADDED` | Confirmación de marcador agregado |
| `DISTANCE_MEASURED` | Resultado de `MEASURE_DISTANCE` |
| `FIRE_DISPERSION_STATUS` | Estado del módulo de dispersión |
| `FIRMS_HOTSPOTS_STATUS` | Estado/cuenta de focos FIRMS |
| `HYSPLIT_TRAJECTORY_LOADED` | GeoJSON renderizado |
| `TRAJECTORY_MUNICIPALITIES_DETECTED` | Municipios atravesados por la trayectoria |
| `TRAJECTORY_POINTS_ENRICHED` | Puntos enriquecidos con depto/municipio |
| `FEATURE_COORDINATES_RESULT` | Resultado de `QUERY_FEATURE_COORDINATES` |

---

## 6. Módulo 4 — Focos de calor (NASA FIRMS)

**Propósito:** consultar focos de calor activos (near real-time) vía NASA FIRMS y mostrarlos en el mapa.

**Archivos:**
- Router: [routers/api_v1/fires.py](routers/api_v1/fires.py)
- Modelos: `FireSource`, `FireBatchTrajectoryRequest` en [models/hysplit_model.py](models/hysplit_model.py)
- Widget: secciones `TOGGLE_FIRMS_HOTSPOTS` y funciones `renderFirmsHotspots` / `fetchFirmsHotspots`.

**Funciones clave:**

| Función | Ubicación | Descripción |
|---|---|---|
| `get_fire_sources()` | `fires.py` | `GET /sources` — lista focos críticos predefinidos |
| `get_firms_hotspots(...)` | `fires.py` | `GET /firms` — proxy a NASA FIRMS (valida key/source, calcula días, CSV→JSON) |
| `_parse_firms_csv(text)` | `fires.py` | Convierte la respuesta CSV de FIRMS a lista de dicts |
| `_to_float_or_none(value)` | `fires.py` | Coerción segura de valores numéricos del CSV |
| `calculate_fire_dispersion(req)` | `fires.py` | `POST /dispersion` — dispersión exclusiva NOAA READY |
| `download_ready_fire_zip` / `get_ready_fire_image` / `get_ready_fire_kmz` | `fires.py` | Descarga ZIP/GIF/KMZ de una dispersión |
| `get_fires_status()` | `fires.py` | `GET /status` — disponibilidad del módulo |

**Endpoints (prefijo `/api/v1/fires`):**

| Método | Ruta | Descripción |
|---|---|---|
| `GET` | `/sources` | Lista focos críticos predefinidos (`DEFAULT_FIRE_SOURCES`) |
| `GET` | `/firms` | Proxy a NASA FIRMS (CSV → JSON) con `source`, `hours`, `date` |
| `POST` | `/dispersion` | Dispersión de humo (solo NOAA READY `/api/v1/disp`) |
| `GET` | `/ready/{uuid}/download` | ZIP oficial de dispersión |
| `GET` | `/ready/{uuid}/image` | GIF de dispersión |
| `GET` | `/ready/{uuid}/kmz` | KMZ de dispersión |
| `GET` | `/status` | Estado del módulo (exclusivo NOAA READY) |

**Flujo FIRMS:**
1. El widget recibe `TOGGLE_FIRMS_HOTSPOTS` con `apiUrl` = `{FIRES_URL}/firms`.
2. Llama a `fetchFirmsHotspots`, que consulta el proxy del backend.
3. El backend (`get_firms_hotspots`) valida `FIRMS_MAP_KEY` y `source`, calcula la ventana de días (máx. 5 para NRT) y construye la URL `FIRMS_BASE_URL/area/csv/{key}/{source}/{bbox}/{days}` (bbox desde `FIRMS_BBOX`).
4. Convierte CSV → lista de puntos JSON (`_parse_firms_csv`).
5. El widget clasifica por FRP (`firmsSeverityForFrp`) y renderiza marcadores + leyenda.

**Constantes del módulo:**
- `FIRMS_SOURCES` (set de fuentes NRT/SP: MODIS, VIIRS…).
- `FIRMS_BBOX` (bounding box continental + San Andrés), cargado desde `.env`.

---

## 7. Configuración y variables de entorno

### 7.1 Mecanismo de configuración

La configuración central es [core/config.py](core/config.py) (`Settings`, Pydantic `pydantic-settings`), cargada desde el `.env` de la raíz del proyecto (ruta absoluta, independiente del directorio de trabajo). La plantilla completa está en [.env.example](.env.example).

### 7.2 Variables de entorno

| Variable | Grupo | Uso |
|---|---|---|
| `DB_USER` / `DB_PASS` | MongoDB | Usados por docker-compose (init de mongo + construcción de `MONGO_URI`) |
| `MONGO_URI` | MongoDB | Conexión para ejecución local (sin Docker) |
| `REDIS_URL` | Redis | Caché |
| `CELERY_BROKER_URL` / `CELERY_RESULT_BACKEND` | Celery | Broker/backend |
| `API_COLOMBIA_URL` | API Colombia | URL base del proxy de departamentos/ciudades |
| `FIRMS_MAP_KEY` | FIRMS | API key de NASA FIRMS |
| `FIRMS_BASE_URL` | FIRMS | URL base de FIRMS |
| `FIRMS_BBOX` | FIRMS | Bounding box continental de Colombia + San Andrés |
| `HYSPLIT_API_KEY` | HYSPLIT | API key NOAA READY |
| `HYSPLIT_BASE_URL` | HYSPLIT | URL base NOAA READY (`apps.arl.noaa.gov/ready2`) |
| `HYSPLIT_VERIFY_SSL` | HYSPLIT | Verificar TLS en NOAA |
| `HYSPLIT_DEFAULT_MET_MODEL` | HYSPLIT | Modelo por defecto (`gfs0p25`) |
| `HYSPLIT_ENGINE_URL` | HYSPLIT | Motor remoto (cascada `auto`) |
| `HYSPLIT_PREDEFINED_METEO` / `HYSPLIT_PREDEFINED_DATE` | HYSPLIT | Archivo/fecha predefinidos para motor local |
| `HYSPLIT_API_INITIAL_DELAY_SECONDS` / `HYSPLIT_API_POLL_INTERVAL_SECONDS` / `HYSPLIT_API_MAX_POLL_ATTEMPTS` | HYSPLIT | Polling de la API NOAA READY (ver §4.3) |
| `HYSPLIT_DIR` / `HYSPLIT_EXEC_PATH` | HYSPLIT | Ruta del motor local |
| `METEO_DIR` / `OUTPUT_DIR` / `RUNS_TMP_DIR` | Almacenamiento | Directorios de datos |
| `METEO_RETENTION_WEEKS` | Almacenamiento | Retención GDAS1 |
| `BACKEND_CORS_ORIGINS` | API | Orígenes CORS permitidos (JSON) |

### 7.3 Valores en el cliente (widget TSX)

Estos valores viven en el widget de Experience Builder, que corre en el navegador y no puede leer el `.env` del backend:

| Valor | Ubicación |
|---|---|
| `FIRE_SOURCES` (7 focos) | `widget.tsx` |
| `COLOMBIA_DEPT_CENTROIDS` (32 centroides) | `widget.tsx` |
| URL FeatureLayer VIIRS (`services9.arcgis.com/…`) | `widget.tsx` |
| URL FeatureServer Municipios (`services7.arcgis.com/…`) | `widget.tsx` |
| URL FeatureServer Departamentos + Geocoder | `widget.tsx` |

### 7.4 Seguridad

- `.env` está excluido en `.gitignore`; no versionar credenciales.
- Completar `.env` con: `FIRMS_MAP_KEY`, `HYSPLIT_API_KEY`, `DB_PASS`.
- `BACKEND_CORS_ORIGINS` usa `["*"]` por defecto; restringir en producción.

---

## 8. Despliegue

### 8.1 Requisitos previos

- **Docker** + **Docker Compose v2** (para levantar todos los servicios).
- **Git** (para clonar el repositorio).
- **Variables de entorno:** copiar [.env.example](.env.example) a `.env` y completar `FIRMS_MAP_KEY`, `HYSPLIT_API_KEY` y `DB_PASS`.
- **Puertos libres:** `8080` (API), `27017` (Mongo), `6379` (Redis), `3000`/`3001` (Experience Builder), `8082` (frontend Flutter), `80`/`81`/`443` (nginx-proxy-manager).
- *(Solo si se trabaja con el SDK fuera de Docker):* **Node.js 22** + **pnpm 11.9.0** (el script `preinstall` de ExB fuerza el uso de pnpm).

### 8.2 Levantar los servicios (Docker Compose)

```bash
# 1) Crear el archivo .env desde la plantilla y completar credenciales
cp .env.example .env

# 2) (Primera vez) crear los volúmenes externos de MongoDB,
#    referenciados en docker-compose.yml como "external: true"
docker volume create mongo_data_ideam
docker volume create mongo_config_ideam

# 3) Construir y levantar todos los servicios
docker compose up -d --build

# 4) Ver estado y logs
docker compose ps
docker compose logs -f app

# 5) Chequeo de salud (Redis, HYSPLIT, almacenamiento)
curl http://localhost:8080/health
```

> Si cambias valores del `.env` (por ejemplo una API key), usa `docker compose up -d` (recrea el contenedor y relee `env_file`); `docker compose restart` **no** actualiza las variables de entorno.

Servicios definidos en [docker-compose.yml](docker-compose.yml):

| Servicio | Imagen | Puerto | Notas |
|---|---|---|---|
| `mongo` | mongo | 127.0.0.1:27017 | Volúmenes externos `mongo_data_ideam` / `mongo_config_ideam` |
| `redis` | redis:7-alpine | 127.0.0.1:6379 | Healthcheck |
| `app` | Dockerfile | 8080 | uvicorn (API) |
| `worker` | Dockerfile | — | Celery worker (concurrency 2) |
| `beat` | Dockerfile | — | Celery Beat (sync GDAS1) |
| `experience-builder` | `Dockerfile.exb` | 3000/3001 | SDK de Experience Builder (dev) |
| `frontend` | nginx:alpine | 8082 | Flutter Web compilado |
| `nginx-proxy-manager` | jc21/nginx-proxy-manager | 80/81/443 | Reverse proxy con SSL |

### 8.3 SDK de Experience Builder (uso en desarrollo)

> **El directorio `experience-builder/` ES el SDK oficial de ArcGIS Experience Builder (Developer Edition), versión `1.21.0` (build `1382`), equivalente a ArcGIS Enterprise 11.5.** Guía de instalación oficial: <https://developers.arcgis.com/experience-builder/guide/install-guide/>.

Dentro del contenedor `experience-builder`, el script `entrypoint.sh` ejecuta `pnpm ci` en `server/` y `client/` y arranca ambos con `concurrently`:

| Proceso | Puerto | Comando | Descripción |
|---|---|---|---|
| **Server** | `3001` | `cd server && pnpm start` | Sirve las experiencias, descargas y el servidor de ExB |
| **Client / Builder** | `3000` | `cd client && pnpm start` | Builder + webpack en modo watch (desarrollo) |

Scripts principales del SDK (en `client/`):

| Comando | Descripción |
|---|---|
| `pnpm start` | Dev server con webpack `--watch` (puerto 3000) |
| `pnpm build:prod` | Compilación de producción |
| `pnpm build:for-download` | Genera el paquete descargable del widget en `client/dist-download` |
| `pnpm test` / `pnpm lint` / `pnpm tscheck` | Pruebas, lint y chequeo de tipos |

El widget personalizado vive en [client/your-extensions/widgets/aerovision-bridge/](experience-builder/client/your-extensions/widgets/aerovision-bridge/) y su `manifest.json` declara `exbVersion: 1.21.0`, que **debe coincidir con la versión de ExB del portal (11.5)** al publicarlo.

### 8.3.1 El enlace del Experience Builder (SDK vs ArcGIS oficial)

El frontend carga el mapa embebiendo la experiencia de Experience Builder en un iframe. La URL del enlace se define en `ARCGIS_EXB_URL` (`app_constants.dart`) y depende del modo de uso:

| Modo | Dónde se sirve | URL del enlace | Requisitos |
|---|---|---|---|
| **SDK en contenedor** (desarrollo) | contenedor `experience-builder` (puerto `3001`) | `https://localhost:3001/experience/<id>/` | credenciales de ArcGIS + App ID (primer arranque) |
| **ArcGIS oficial** (producción) | portal ArcGIS Enterprise/Online | URL pública de la experiencia compartida | widget `aerovision-bridge` publicado en el portal |

### 8.3.2 Primer arranque del SDK (credenciales de ArcGIS + App ID)

Para usar el SDK en el contenedor es necesario:

1. Disponer de una cuenta de **ArcGIS** (ArcGIS Online o ArcGIS Enterprise).
2. **Registrar una aplicación** en ArcGIS para obtener un **App ID (Client ID de la aplicación OAuth)**; el SDK lo solicita en el primer arranque.
3. Abrir `https://localhost:3001` e **iniciar sesión** con las credenciales de ArcGIS e ingresar el App ID.

Guía oficial (incluye el registro de la aplicación): <https://developers.arcgis.com/experience-builder/guide/install-guide/>.

> La configuración de sign-in se guarda localmente en `experience-builder/server/public/signin-info.json`, que está **excluida de git** (`.gitignore`). Cada persona la genera al iniciar sesión con su propio portal y App ID, por lo que **no se comparten credenciales ni portales en el repositorio**.

### 8.3.3 Crear la experiencia (mapa de Colombia + widget) y hacerla pública

1. Iniciar sesión en el SDK y crear una **nueva experiencia**.
2. Añadir el mapa base **centrado en Colombia**.
3. Agregar el widget **`aerovision-bridge`** (compilado desde el SDK en desarrollo, o importado desde el portal en el modo oficial).
4. Guardar y **compartir/hacer pública** la experiencia para que el iframe del frontend la cargue sin autenticación.
5. El `id` de la experiencia resultante se usa en `ARCGIS_EXB_URL` (p. ej. `https://localhost:3001/experience/<id>/` en el SDK, o la URL pública del portal en producción). El frontend ya apunta a `/experience/1/`, por lo que conviene **guardar la experiencia con el id `1`** para no tener que recompilar; si se usa otro id, actualizar `ARCGIS_EXB_URL` y recompilar Flutter Web.

> Las experiencias se guardan en `experience-builder/server/public/apps/`, que está **excluido de git** (`.gitignore`). Cada persona crea las suyas localmente; no se versionan experiencias ni sus metadatos (owner/portal).

### 8.4 Pasar a producción sin el contenedor local de Experience Builder

Cuando no se quiera depender del contenedor `experience-builder` (puertos 3000/3001), se **publica el widget directamente en el portal de ArcGIS Enterprise** y el mapa se carga desde ahí:

1. **Compilar el widget para descarga**:
   ```bash
   cd experience-builder/client
   pnpm ci
   pnpm build:for-download   # produce client/dist-download
   ```

2. **Agregar el widget personalizado al portal**, siguiendo la documentación oficial de ArcGIS:
   - <https://gis.ideam.gov.co/portal/portalhelp/en/experience-builder/11.5/configure-widgets/add-custom-widgets.htm>
   - (La misma guía está en el SDK: <https://developers.arcgis.com/experience-builder/guide/install-guide/>)

   En esencia: registrar/importar el paquete de `aerovision-bridge` en el portal (Content → Experience Builder → agregar widget personalizado), verificando que `exbVersion` coincida con 11.5.

3. **Agregar el widget `aerovision-bridge`** a la experiencia publicada en el portal y compartirla para obtener su URL pública.

4. **Dejar de levantar el servicio local**: `docker compose stop experience-builder` (o quitar el servicio y sus reglas de proxy `/experience/`, `/apps/`, `/widgets/`).

### 8.5 Cambios en el frontend para cargar el mapa desde ArcGIS (sin contenedor local)

El mapa se embebe por URL en un iframe desde `AppConstants.ARCGIS_EXB_URL` (en `lib/constants/app_constants.dart` del [frontend](https://github.com/CRIS345/aerovision_app)). Hoy apunta al EXB local:

```dart
// Desarrollo local (contenedor experience-builder):
ARCGIS_EXB_URL_WEB     => "https://localhost:3001/experience/1/"   // web
ARCGIS_EXB_URL_ANDROID => "https://10.0.2.2:3001/experience/1/"    // emulador Android
```

Para producción sin contenedor local, apuntar a la **URL pública de la experiencia publicada en el portal** (obtenida al compartir la app desde ArcGIS Enterprise):

```dart
ARCGIS_EXB_URL_WEB     => "<URL de la experiencia publicada en el portal>"
ARCGIS_EXB_URL_ANDROID => "<URL de la experiencia publicada en el portal>"
```

Notas:
- El widget `ArcGisExperienceMap` (`lib/widgets/arcgis_experience_map.dart` del [frontend](https://github.com/CRIS345/aerovision_app)) ya acepta `experienceUrl` opcional, por lo que también se puede pasar la URL por instancia sin tocar las constantes.
- El puente `postMessage` no requiere cambios: tanto el widget como Flutter usan `postMessage(..., '*')`, así que funciona aunque la experiencia se sirva desde otro origen (el portal).
- Tras cambiar la URL, recompilar Flutter Web (`flutter build web` → `frontend/web`) y redesplegar el contenedor `frontend`.

### 8.6 Reverse proxy con nginx-proxy-manager (despliegue actual)

En el despliegue actual, el tráfico público lo recibe el servicio `nginx-proxy-manager` (NPM) y lo enruta a los contenedores internos por nombre de servicio de la red `aerovision`. El archivo `gateway/nginx.conf` del repositorio es una configuración **legada** que ningún servicio del `docker-compose.yml` monta; el reverse proxy vigente es NPM.

Servicio en [docker-compose.yml](docker-compose.yml):

- **`nginx-proxy-manager`** (`jc21/nginx-proxy-manager`): puertos `80` (HTTP), `81` (panel de administración) y `443` (HTTPS).
- Volúmenes: `npm_data` (configuración) y `npm_letsencrypt` (certificados Let's Encrypt).

**Subdominios y destinos internos** (según los dominios configurados en `app_constants.dart`):

| Dominio | Destino interno | Servicio |
|---|---|---|
| `aerovision.lat` | `http://frontend:8082` | Flutter Web (nginx:alpine) |
| `api.aerovision.lat` | `http://app:8080` | FastAPI |
| `exb.aerovision.lat` | `https://experience-builder:3001` | Experience Builder (server) |

**Pasos de configuración en NPM:**

1. Acceder al panel en `http://<IP-del-VPS>:81` (cambiar las credenciales por defecto en el primer acceso).
2. En **DNS**, apuntar los registros A de `aerovision.lat`, `api.aerovision.lat` y `exb.aerovision.lat` a la IP pública del VPS.
3. Crear un **Proxy Host** por cada subdominio, usando el destino interno de la tabla (los nombres de servicio resuelven dentro de la red de Docker).
4. Activar **SSL con Let's Encrypt** en cada proxy host (NPM gestiona los certificados y los guarda en `npm_letsencrypt`).

Notas:
- El contenedor `frontend` sirve el Flutter Web internamente en `:8082`; NPM lo expone públicamente con SSL. Su `frontend/nginx.conf` maneja el SPA (`try_files → index.html`) y el caché de assets.
- En desarrollo, el Experience Builder en `:3001` usa HTTPS con certificado autofirmado; en producción, NPM termina el TLS público.
- Los puertos `80`/`443` los ocupa NPM; `8080`, `8082`, `3000`/`3001` son internos (no deben exponerse públicamente).

### 8.7 Frontend compilado (Flutter Web) — estado actual y actualización

En producción se sirve la **versión ya compilada** de Flutter Web, no el código fuente. Este repositorio contiene el artefacto en `frontend/web/`; el código fuente vive en el repositorio separado [CRIS345/aerovision_app](https://github.com/CRIS345/aerovision_app).

| Elemento | Detalle |
|---|---|
| Código fuente | [CRIS345/aerovision_app](https://github.com/CRIS345/aerovision_app) (proyecto Flutter) |
| Build servido | `frontend/web/` (artefacto compilado de Flutter Web) |
| Servidor | contenedor `frontend` (nginx:alpine), puerto interno `8082` |
| Exposición pública | nginx-proxy-manager: `aerovision.lat` → `frontend:8082` |
| Configuración nginx | `frontend/nginx.conf` (SPA `try_files`, gzip, caché de assets) |

`frontend/web` está montado como volumen (`./frontend/web:/usr/share/nginx/html:ro`), por lo que nginx sirve los archivos directamente del disco: al reemplazar el contenido, la nueva versión queda disponible **sin reiniciar el contenedor**.

**Para modificarlo:**

1. Editar el código en el [repositorio del frontend](https://github.com/CRIS345/aerovision_app).
2. Compilar:
   ```bash
   git clone https://github.com/CRIS345/aerovision_app.git aerovision_app
   cd aerovision_app
   flutter pub get
   flutter build web --release
   ```
3. Copiar el build a este repositorio:
   ```bash
   cp -r build/web/* ../../aerovision_IDEAM/frontend/web/
   ```
4. La nueva versión queda servida al instante (bind mount). Para redesplegar el resto de servicios, ver §8.2.

**Ejecutar el frontend en desarrollo local** (sin compilar el build de producción):

```bash
git clone https://github.com/CRIS345/aerovision_app.git aerovision_app
cd aerovision_app
flutter pub get
flutter run -d chrome
```

En modo desarrollo, el frontend usa las URLs de desarrollo definidas en `app_constants.dart`:

- API: `http://127.0.0.1:8080` (o `http://10.0.2.2:8080` en emulador Android).
- Experience Builder: `https://localhost:3001/experience/1/`.

Requisitos: tener el backend levantado (§8.2) y el contenedor `experience-builder` en marcha (§8.3).

> Si cambias el dominio (`PROD_HOST`) o la URL del Experience Builder, compila con `--dart-define` (ver el [README del frontend](https://github.com/CRIS345/aerovision_app)).
