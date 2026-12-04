from pathlib import Path
from datetime import datetime, timezone
import pytest
import geopandas as gpd

from models.schemas import TrajectoryRequest
from services.tdump_parser import parse_tdump_file
from services.shapefile_export import export_trajectory_shapefiles_zip


def test_generate_id_corrida_deterministic():
    req1 = TrajectoryRequest(
        lat=4.60,
        lon=-74.08,
        alt_agl=500.0,
        start_time=datetime(2026, 10, 12, 0, 0, tzinfo=timezone.utc),
        duration_hours=-48,
        meteo_filename="gdas1.oct26.w2",
    )
    req2 = TrajectoryRequest(
        lat=4.60,
        lon=-74.08,
        alt_agl=500.0,
        start_time=datetime(2026, 10, 12, 0, 0, tzinfo=timezone.utc),
        duration_hours=-48,
        meteo_filename="gdas1.oct26.w2",
    )
    # Debe ser 100% idéntico y determinista
    assert req1.generate_id_corrida() == req2.generate_id_corrida()
    assert req1.generate_id_corrida() == "CORR_2026101200_4.60N_74.08W_500M_48B_gdas1_oct26_w2"


def test_parse_sample_tdump(tmp_path: Path):
    sample_tdump = (
        Path(__file__).parent.parent 
        / "hysplit.v5.4.2_UbuntuOS20.04.6LTS_public" 
        / "python" 
        / "hysplitdata" 
        / "tests" 
        / "data" 
        / "tdump"
    )
    assert sample_tdump.exists(), f"Sample tdump not found at {sample_tdump}"

    id_corrida = "TEST_CORR_001"
    gdf_points, gdf_lines, pyd_points, pyd_line = parse_tdump_file(
        tdump_path=sample_tdump,
        id_corrida=id_corrida,
        origen_lat=40.0,
        origen_lon=-90.0,
        altura_inicio_m=500.0,
        direccion="Adelante",
        duracion_h=12,
        meteorologia="NGM",
    )

    # 1. Validar Puntos
    assert len(gdf_points) > 0
    assert gdf_points.crs == "EPSG:4326"
    expected_point_cols = {
        "id_corrida", "id_trayectoria", "fecha_hora", "latitud", 
        "longitud", "altura_agl_m", "presion_hpa", "edad_h", "geometry"
    }
    assert expected_point_cols.issubset(set(gdf_points.columns))

    # 2. Validar Líneas (soporte multi-nivel hasta 3 alturas)
    assert len(gdf_lines) == 3
    assert gdf_lines.crs == "EPSG:4326"
    assert list(gdf_lines["id_trayectoria"]) == [1, 2, 3]
    assert list(gdf_lines["num_trayc"]) == ["T1", "T2", "T3"]
    expected_line_cols = {
        "id_corrida", "id_trayectoria", "origen_lat", "origen_lon", 
        "altura_inicio_m", "direccion", "duracion_h", "meteorologia", 
        "inicio_utc", "creado_en", "geometry"
    }
    assert expected_line_cols.issubset(set(gdf_lines.columns))

    # 3. Validar Shapefile export
    zip_path = tmp_path / "test_shp.zip"
    exported = export_trajectory_shapefiles_zip(gdf_points, gdf_lines, zip_path)
    assert exported.exists()
    assert exported.stat().st_size > 0
