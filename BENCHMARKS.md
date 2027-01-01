# Here Be Dragons — Benchmarks

`x86_64` · `12` CPUs · `4` threads · `6` samples (`3` interleaved passes) · scale `1.0` · `2027-01-01` (UTC)

Category-weighted geomean vs `latest` (`3.15.3`, `1.00x`); higher is better. Multi-thread scores compare `4t` against `latest`'s fastest single-process time `min(1t, Nt)`. ✅ faster (≥ 1.05x) · ❌ slower (≤ 0.95x)

## Summary

| Variant | Python | 1-Thread Parity | Multi-Thread (`4t` vs best base) | GIL-Sensitive (`4t` vs best base) |
| :--- | :--- | ---: | ---: | ---: |
| `latest` *(base)* | `3.15.3` | 1.00x | 1.00x | 1.00x |
| `latest-nogil (default)` | `3.15.3t` | 0.98x | ✅ **1.66x** | ✅ **2.97x** |
| `latest-nogil (GIL=0)` | `3.15.3t` (`PYTHON_GIL=0`) | 0.98x | ✅ **1.72x** | ✅ **2.98x** |
| `next` | `3.16.0a3` | 1.01x | 1.00x | 0.99x |
| `next-nogil (default)` | `3.16.0a3t` | 0.99x | ✅ **1.70x** | ✅ **3.12x** |
| `next-nogil (GIL=0)` | `3.16.0a3t` (`PYTHON_GIL=0`) | 0.99x | ✅ **1.67x** | ✅ **2.91x** |

> **Stack:** GEOS `3.15.1` · PROJ `9.9.1` · GeoPandas `1.2.1` · Shapely `2.2.0` · PyProj `3.8.0` · Pyogrio `0.13.0` · Pandas `3.1.2` · NumPy `2.6.0` · GeoArrow `0.4.1` · `latest`/`latest-nogil (default)`/`latest-nogil (GIL=0)`: GDAL `3.13.4`, PyArrow `27.0.0` · `next`/`next-nogil (default)`/`next-nogil (GIL=0)`: GDAL `3.14.0beta2`, PyArrow `28.0.0.dev0`

## Multi-Thread Scaling (`1t` → `4t`)

| Workload | `latest` (`3.15.3`) | `latest-nogil (default)` (`3.15.3t`) | `latest-nogil (GIL=0)` (`3.15.3t`) | `next` (`3.16.0a3`) | `next-nogil (default)` (`3.16.0a3t`) | `next-nogil (GIL=0)` (`3.16.0a3t`) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| `python_haversine` | ❌ 0.95x | ✅ **3.70x** | ✅ **3.84x** | ❌ 0.91x | ✅ **3.54x** | ✅ **3.10x** |
| `shapely_objects` | 1.40x | ✅ **3.84x** | ✅ **3.78x** | 1.36x | ✅ **3.87x** | ✅ **3.80x** |
| `shapely_objects (4p proc)` | ✅ **3.39x** | ✅ **3.28x** | ✅ **3.29x** | ✅ **3.32x** | ✅ **3.33x** | ✅ **3.21x** |
| `shapely_geos` | ✅ **3.76x** | ✅ **3.79x** | ✅ **3.86x** | ✅ **3.79x** | ✅ **3.86x** | ✅ **3.85x** |
| `pyproj_transform` | ✅ **3.29x** | ✅ **3.13x** | ✅ **3.37x** | ✅ **3.27x** | ✅ **3.20x** | 2.99x |
| `pyproj_datum_grid` | 1.55x | 1.78x | 2.44x | 1.91x | 1.89x | 1.98x |
| `gdal_tiles_warp` | ✅ **3.48x** | ✅ **3.45x** | ✅ **3.50x** | ✅ **3.45x** | ✅ **3.46x** | ✅ **3.55x** |
| `geopandas_gpkg_read` | 1.02x | ✅ **3.54x** | ✅ **3.44x** | 1.02x | ✅ **3.67x** | ✅ **3.52x** |
| `geoarrow_wkb_encode` | 2.27x | 2.95x | ✅ **3.18x** | 2.25x | ✅ **3.21x** | ✅ **3.16x** |
| `geoarrow_parquet` | 2.29x | 2.37x | 2.42x | 2.40x | 2.43x | 2.65x |

## Benchmark Breakdown

| Benchmark | Description | `latest` (`3.15.3`, base) | `latest-nogil (default)` (`3.15.3t`) | `latest-nogil (GIL=0)` (`3.15.3t`) | `next` (`3.16.0a3`) | `next-nogil (default)` (`3.16.0a3t`) | `next-nogil (GIL=0)` (`3.16.0a3t`) |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| `python_haversine_1t` | Pure-Python haversine math | 54.2 ms (±2%) | ❌ 0.87x (±1%) | ❌ 0.85x (±2%) | ✅ 1.12x (±0%) | 1.01x (±1%) | 1.00x (±2%) |
| `python_haversine_4t` | Pure-Python haversine math | 57.1 ms (±3%) | ✅ **3.38x** (±11%) | ✅ **3.46x** (±10%) | ✅ 1.07x (±5%) | ✅ **3.77x** (±10%) | ✅ **3.28x** (±20%) |
| `shapely_objects_1t` | Row-wise Shapely buffer/clip loop | 653.8 ms (±1%) | 1.00x (±2%) | 1.00x (±1%) | 0.99x (±18%) | 0.98x (±5%) | 1.00x (±1%) |
| `shapely_objects_4t` | Row-wise Shapely buffer/clip loop | 468.4 ms (±2%) | ✅ **2.76x** (±1%) | ✅ **2.70x** (±4%) | 0.96x (±3%) | ✅ **2.71x** (±1%) | ✅ **2.73x** (±2%) |
| `shapely_objects_4p` | Row-wise Shapely buffer/clip loop (ProcessPool) | 192.9 ms (±2%) | 0.97x (±2%) | 0.97x (±1%) | 0.97x (±1%) | 0.96x (±1%) | ❌ 0.95x (±3%) |
| `shapely_geos_1t` | Vectorized GEOS buffer/clip/area | 514.3 ms (±1%) | 0.99x (±1%) | 1.00x (±2%) | 0.97x (±1%) | 0.99x (±2%) | 1.00x (±1%) |
| `shapely_geos_4t` | Vectorized GEOS buffer/clip/area | 136.7 ms (±4%) | 1.00x (±3%) | 1.02x (±1%) | 0.98x (±2%) | 1.02x (±2%) | 1.02x (±1%) |
| `geopandas_sjoin` | STRtree point-in-polygon spatial join | 63.0 ms (±12%) | 1.12x (±5%) | 1.12x (±3%) | 1.09x (±3%) | 1.15x (±4%) | 1.16x (±4%) |
| `pyproj_transform_1t` | PROJ batch CRS reprojection | 98.8 ms (±1%) | 1.02x (±1%) | 1.03x (±1%) | 1.01x (±1%) | 1.01x (±1%) | 1.01x (±1%) |
| `pyproj_transform_4t` | PROJ batch CRS reprojection | 30.0 ms (±8%) | 0.97x (±12%) | 1.05x (±11%) | 1.00x (±16%) | 0.98x (±11%) | 0.92x (±5%) |
| `pyproj_datum_grid_1t` | PROJ NAD27→NAD83 datum grid shift | 135.6 ms (±2%) | 0.99x (±2%) | 1.00x (±2%) | 0.99x (±1%) | 1.00x (±2%) | 0.99x (±1%) |
| `pyproj_datum_grid_4t` | PROJ NAD27→NAD83 datum grid shift | 87.4 ms (±26%) | 1.13x (±28%) | 1.57x (±28%) | 1.22x (±27%) | 1.21x (±26%) | 1.27x (±16%) |
| `gdal_raster_warp_zstd` | GeoTIFF ZSTD write + Warp | 112.8 ms (±1%) | 0.97x (±4%) | 1.00x (±2%) | 0.98x (±1%) | 0.99x (±6%) | 1.00x (±1%) |
| `gdal_tiles_warp_1t` | GeoTIFF tile Warp | 203.5 ms (±0%) | 1.00x (±4%) | 0.99x (±3%) | 0.98x (±2%) | 0.98x (±2%) | 0.96x (±2%) |
| `gdal_tiles_warp_4t` | GeoTIFF tile Warp | 58.4 ms (±2%) | 0.99x (±4%) | 1.00x (±6%) | 0.97x (±10%) | 0.98x (±4%) | 0.98x (±2%) |
| `geopandas_gpkg_write` | Polygon GeoPackage write (pyogrio) | 158.2 ms (±5%) | 1.02x (±2%) | 1.00x (±5%) | 1.00x (±2%) | 1.00x (±2%) | 1.01x (±1%) |
| `geopandas_gpkg_read_1t` | Polygon GeoPackage read (pyogrio) | 135.4 ms (±3%) | 0.99x (±4%) | 0.97x (±5%) | 0.97x (±0%) | 0.96x (±3%) | 0.96x (±1%) |
| `geopandas_gpkg_read_4t` | Polygon GeoPackage read (pyogrio) | 132.1 ms (±4%) | ✅ **3.42x** (±14%) | ✅ **3.26x** (±5%) | 0.97x (±1%) | ✅ **3.44x** (±12%) | ✅ **3.31x** (±2%) |
| `geopandas_parquet_write` | Polygon GeoParquet write (PyArrow) | 56.5 ms (±1%) | 0.96x (±2%) | 0.97x (±3%) | 0.97x (±4%) | ❌ 0.95x (±2%) | ❌ 0.93x (±1%) |
| `geopandas_parquet_read` | Polygon GeoParquet read (PyArrow) | 91.9 ms (±1%) | 0.96x (±2%) | 0.97x (±1%) | 0.98x (±2%) | ❌ 0.94x (±2%) | ❌ 0.94x (±1%) |
| `geoarrow_wkb_encode_1t` | Polygon GeoArrow WKT→WKB encode | 6.3 ms (±4%) | 0.96x (±2%) | 0.96x (±2%) | 1.01x (±4%) | 0.99x (±2%) | 1.00x (±1%) |
| `geoarrow_wkb_encode_4t` | Polygon GeoArrow WKT→WKB encode | 2.8 ms (±8%) | ✅ **1.25x** (±14%) | ✅ **1.34x** (±10%) | 1.00x (±15%) | ✅ **1.40x** (±3%) | ✅ **1.39x** (±10%) |
| `geoarrow_parquet_1t` | Arrow compute filter + GeoParquet I/O | 32.3 ms (±2%) | ❌ 0.94x (±5%) | ❌ 0.94x (±6%) | ❌ 0.91x (±4%) | ❌ 0.89x (±3%) | ❌ 0.87x (±3%) |
| `geoarrow_parquet_4t` | Arrow compute filter + GeoParquet I/O | 14.1 ms (±12%) | 0.98x (±86%) | 1.00x (±6%) | 0.95x (±9%) | 0.94x (±7%) | 1.00x (±6%) |

Reproduce locally: `pixi run bench-doc`
