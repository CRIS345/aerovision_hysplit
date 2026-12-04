from datetime import datetime, timezone
from pathlib import Path
from services.hysplit_concentration_runner import (
    smooth_2d,
    run_hysplit_concentration_simulation,
    extract_concentration_polygons
)
import numpy as np


def test_smooth_2d_basic():
    arr = np.zeros((10, 10), dtype=float)
    arr[5, 5] = 10.0
    smoothed = smooth_2d(arr, passes=1)
    assert smoothed[5, 5] < 10.0
    assert smoothed[5, 4] > 0.0
    assert smoothed.shape == (10, 10)


def test_concentration_simulation_run():
    sources = [
        {"name": "TestFire1", "lat": 4.45, "lon": -69.80, "intensity": "Alta"},
        {"name": "TestFire2", "lat": 2.18, "lon": -73.78, "intensity": "Media"}
    ]
    # Usar archivo gdas1 local disponible
    res = run_hysplit_concentration_simulation(
        sources=sources,
        duration_hours=6,
        id_corrida="test_conc_unit"
    )

    assert res["type"] == "FeatureCollection"
    assert "features" in res
    assert res["properties"]["model"] == "NOAA HYSPLIT hycs_std (Concentración Física)"
    assert res["properties"]["origins_count"] == 2
    assert res["properties"]["polygons_count"] >= 0

    polys = [f for f in res["features"] if f["geometry"]["type"] == "Polygon"]
    points = [f for f in res["features"] if f["geometry"]["type"] == "Point"]
    assert len(points) == 2


if __name__ == "__main__":
    print("Running test_smooth_2d_basic...")
    test_smooth_2d_basic()
    print("PASSED: test_smooth_2d_basic")
    print("Running test_concentration_simulation_run...")
    test_concentration_simulation_run()
    print("PASSED: test_concentration_simulation_run")
    print("ALL TESTS PASSED!")

