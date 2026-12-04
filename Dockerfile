FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim

# Instalar dependencias del sistema requeridas:
# 1. libgfortran5 / libc6 para los binarios compilados de HYSPLIT (hyts_std, trajplot, etc.)
# 2. GDAL, GEOS y PROJ para GeoPandas y procesamiento geoespacial
# 3. Herramientas basicas de red, certificados y openssl
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    openssl \
    curl \
    libgfortran5 \
    libc6 \
    gdal-bin \
    libgdal-dev \
    libgeos-dev \
    libproj-dev \
    && update-ca-certificates \
    && rm -rf /var/lib/apt/lists/*

ENV UV_COMPILE_BYTECODE=1
ENV UV_LINK_MODE=copy

WORKDIR /app

# Instalar dependencias de Python usando uv
COPY pyproject.toml uv.lock* ./

RUN uv sync --no-install-project --no-dev && uv cache clean

# Copiar el codigo fuente
COPY . .

# Sincronizar el proyecto
RUN uv sync --no-dev && uv cache clean

ENV PATH="/app/.venv/bin:$PATH"
ENV PYTHONPATH="/app"

EXPOSE 8080 8000

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8080"]
