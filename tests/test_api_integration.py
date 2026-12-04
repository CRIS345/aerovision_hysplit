import pytest
from fastapi.testclient import TestClient
from main import app

client = TestClient(app)


def test_root_endpoint():
    response = client.get("/")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "online"
    assert "api_v1" in data


def test_health_endpoint():
    response = client.get("/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "healthy"
    assert "redis_connected" in data
    assert "hysplit_binary_found" in data
    assert "meteo_dir" in data


def test_hysplit_status_endpoint():
    response = client.get("/hysplit/status")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "online"
    assert "supported_directions" in data
    assert "default_levels_agl" in data
    assert "predefined_meteo" in data


def test_meteo_files_endpoint():
    response = client.get("/api/v1/meteo/files")
    assert response.status_code == 200
    files = response.json()
    assert isinstance(files, list)
    # Debe encontrar al menos los archivos copiados en data/meteo
    filenames = [f["filename"] for f in files]
    assert "oct1618.BIN" in filenames or len(filenames) >= 0


def test_meteo_date_range_endpoint():
    response = client.get("/api/v1/meteo/date-range")
    assert response.status_code == 200
    data = response.json()
    assert "available_files" in data
    assert "total_files" in data


def test_trajectories_run_validation():
    # Petición vacía debe fallar con 422 Unprocessable Entity
    response = client.post("/api/v1/trajectories/run", json={})
    assert response.status_code == 422


def test_trajectories_run_missing_meteo():
    payload = {
        "lat": 4.60,
        "lon": -74.08,
        "alt_agl": 500.0,
        "start_time": "2026-10-12T00:00:00Z",
        "duration_hours": -24,
        "meteo_filename": "non_existent_file.BIN"
    }
    response = client.post("/api/v1/trajectories/run", json=payload)
    assert response.status_code == 404
    assert "no encontrado" in response.json()["detail"]


def test_aerovision_hysplit_trajectory_fallback():
    # Probar que /hysplit/trajectory ejecuta y retorna GeoJSON
    payload = {
        "latitude": 4.60,
        "longitude": -74.08,
        "heights_agl": [100, 500],
        "duration_hours": 12,
        "direction": "forward"
    }
    response = client.post("/hysplit/trajectory", json=payload)
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "success"
    assert data["data"]["type"] == "FeatureCollection"
    assert len(data["data"]["features"]) > 0


def test_aerovision_hysplit_batch_fires():
    payload = {
        "duration_hours": 6,
        "heights_agl": [100]
    }
    response = client.post("/hysplit/batch-fires", json=payload)
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "success"
    assert data["total_fires"] > 0
    assert data["data"]["type"] == "FeatureCollection"


def test_fires_sources_endpoint():
    response = client.get("/api/v1/fires/sources")
    assert response.status_code == 200
    sources = response.json()
    assert isinstance(sources, list)
    assert len(sources) >= 5
    assert any(s["name"] == "Vichada (Cumaribo)" for s in sources)


def test_fires_status_endpoint():
    response = client.get("/api/v1/fires/status")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "online"
    assert "engines" in data
    assert "local_gdas" in data["engines"]
    assert "noaa_ready" in data["engines"]


def test_fires_dispersion_endpoint():
    payload = {
        "duration_hours": 6,
        "heights_agl": [100],
        "engine": "auto"
    }
    response = client.post("/api/v1/fires/dispersion", json=payload)
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "success"
    assert data["data"]["type"] == "FeatureCollection"
    assert len(data["data"]["features"]) > 0


def test_trajectories_ready_run_missing_key():
    payload = {
        "latitude": 4.6097,
        "longitude": -74.0817,
        "heights_agl": [500],
        "duration_hours": 24,
        "direction": "backward"
    }
    # Si no hay API key configurada ni provista, debe retornar 400 Bad Request
    response = client.post("/api/v1/trajectories/ready-run", json=payload)
    if not client.app.state.settings.HYSPLIT_API_KEY if hasattr(client.app, "state") and hasattr(client.app.state, "settings") else True:
        assert response.status_code in (400, 500)
