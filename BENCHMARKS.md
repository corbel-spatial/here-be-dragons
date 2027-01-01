# Here Be Dragons — Benchmarks

`x86_64` · `8` CPUs · `4` threads · `6` samples (`3` interleaved passes) · scale `1.0` · `2027-01-01` (UTC)

Category-weighted geomean vs `latest` (`3.15.3`, `1.00x`); higher is better. Multi-thread scores compare `4t` against `latest`'s fastest single-process time `min(1t, Nt)`. ✅ faster (≥ 1.05x) · ❌ slower (≤ 0.95x)

## Summary

| Variant | Python | 1-Thread Parity | Multi-Thread (`4t` vs best base) | GIL-Sensitive (`4t` vs best base) |
| :--- | :--- | ---: | ---: | ---: |
| `latest` *(base)* | `3.15.3` | 1.00x | 1.00x | 1.00x |
| `latest-nogil (default)` | `3.15.3t` | 0.99x | ✅ **1.79x** | ✅ **3.39x** |
| `latest-nogil (GIL=0)` | `3.15.3t` (`PYTHON_GIL=0`) | 0.99x | ✅ **1.80x** | ✅ **3.37x** |
| `next` | `3.16.0a3` | 1.03x | 1.04x | ✅ **1.09x** |
| `next-nogil (default)` | `3.16.0a3t` | 1.01x | ✅ **1.83x** | ✅ **3.66x** |
| `next-nogil (GIL=0)` | `3.16.0a3t` (`PYTHON_GIL=0`) | 1.01x | ✅ **1.83x** | ✅ **3.66x** |

> **Stack:** GEOS `3.15.1` · PROJ `9.9.1` · GeoPandas `1.2.1` · Shapely `2.2.0` · PyProj `3.8.0` · Pyogrio `0.13.0` · Pandas `3.1.2` · NumPy `2.6.0` · GeoArrow `0.4.1` · `latest`/`latest-nogil (default)`/`latest-nogil (GIL=0)`: GDAL `3.13.4`, PyArrow `27.0.0` · `next`/`next-nogil (default)`/`next-nogil (GIL=0)`: GDAL `3.14.0beta2`, PyArrow `28.0.0.dev0`

## Multi-Thread Scaling (`1t` → `4t`)

| Workload | `latest` (`3.15.3`) | `latest-nogil (default)` (`3.15.3t`) | `latest-nogil (GIL=0)` (`3.15.3t`) | `next` (`3.16.0a3`) | `next-nogil (default)` (`3.16.0a3t`) | `next-nogil (GIL=0)` (`3.16.0a3t`) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| `python_haversine` | ❌ 0.99x | ✅ **3.84x** | ✅ **3.79x** | ❌ 0.98x | ✅ **3.91x** | ✅ **3.98x** |
| `shapely_objects` | 1.28x | ✅ **3.94x** | ✅ **3.96x** | 1.30x | ✅ **3.95x** | ✅ **3.94x** |
| `shapely_objects (4p proc)` | ✅ **3.50x** | ✅ **3.48x** | ✅ **3.54x** | ✅ **3.46x** | ✅ **3.46x** | ✅ **3.36x** |
| `shapely_geos` | ✅ **3.91x** | ✅ **3.99x** | ✅ **3.97x** | ✅ **3.89x** | ✅ **3.98x** | ✅ **3.97x** |
| `pyproj_transform` | ✅ **3.49x** | ✅ **3.30x** | ✅ **3.39x** | ✅ **3.40x** | ✅ **3.36x** | ✅ **3.38x** |
| `pyproj_datum_grid` | 1.96x | 2.48x | 2.38x | 2.28x | 2.32x | 2.26x |
| `gdal_tiles_warp` | ✅ **3.39x** | ✅ **3.47x** | ✅ **3.42x** | ✅ **3.40x** | ✅ **3.39x** | ✅ **3.39x** |
| `geopandas_gpkg_read` | 1.01x | ✅ **3.52x** | ✅ **3.52x** | 1.00x | ✅ **3.48x** | ✅ **3.51x** |
| `geoarrow_wkb_encode` | 1.65x | ✅ **3.10x** | ✅ **3.23x** | 1.75x | ✅ **3.09x** | ✅ **3.01x** |
| `geoarrow_parquet` | 2.32x | 2.41x | 2.34x | 2.32x | 2.44x | 2.38x |

## Benchmark Breakdown

| Benchmark | Description | `latest` (`3.15.3`, base) | `latest-nogil (default)` (`3.15.3t`) | `latest-nogil (GIL=0)` (`3.15.3t`) | `next` (`3.16.0a3`) | `next-nogil (default)` (`3.16.0a3t`) | `next-nogil (GIL=0)` (`3.16.0a3t`) |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| `python_haversine_1t` | Pure-Python haversine math | 48.3 ms (±4%) | 0.98x (±1%) | 0.98x (±1%) | ✅ **1.20x** (±2%) | ✅ 1.13x (±2%) | ✅ 1.10x (±4%) |
| `python_haversine_4t` | Pure-Python haversine math | 48.9 ms (±1%) | ✅ **3.80x** (±1%) | ✅ **3.76x** (±1%) | ✅ **1.19x** (±1%) | ✅ **4.46x** (±2%) | ✅ **4.44x** (±1%) |
| `shapely_objects_1t` | Row-wise Shapely buffer/clip loop | 620.4 ms (±0%) | 1.00x (±0%) | 0.99x (±0%) | 1.00x (±0%) | 0.99x (±1%) | 0.99x (±0%) |
| `shapely_objects_4t` | Row-wise Shapely buffer/clip loop | 484.4 ms (±1%) | ✅ **3.06x** (±0%) | ✅ **3.06x** (±2%) | 1.01x (±1%) | ✅ **3.05x** (±3%) | ✅ **3.06x** (±2%) |
| `shapely_objects_4p` | Row-wise Shapely buffer/clip loop (ProcessPool) | 177.4 ms (±2%) | 0.99x (±2%) | 1.00x (±3%) | 0.99x (±3%) | 0.98x (±2%) | 0.95x (±2%) |
| `shapely_geos_1t` | Vectorized GEOS buffer/clip/area | 456.2 ms (±1%) | 0.99x (±0%) | 1.00x (±0%) | 1.00x (±1%) | 1.00x (±0%) | 1.00x (±0%) |
| `shapely_geos_4t` | Vectorized GEOS buffer/clip/area | 116.8 ms (±3%) | 1.01x (±0%) | 1.01x (±1%) | 1.00x (±5%) | 1.01x (±0%) | 1.02x (±1%) |
| `geopandas_sjoin` | STRtree point-in-polygon spatial join | 65.8 ms (±1%) | 1.00x (±5%) | 1.00x (±3%) | 1.03x (±1%) | 1.03x (±2%) | ✅ 1.06x (±2%) |
| `pyproj_transform_1t` | PROJ batch CRS reprojection | 101.2 ms (±0%) | 1.02x (±0%) | 1.02x (±1%) | 1.00x (±0%) | 1.02x (±1%) | 1.02x (±1%) |
| `pyproj_transform_4t` | PROJ batch CRS reprojection | 29.0 ms (±3%) | 0.97x (±3%) | 0.99x (±8%) | 0.98x (±4%) | 0.98x (±5%) | 0.98x (±9%) |
| `pyproj_datum_grid_1t` | PROJ NAD27→NAD83 datum grid shift | 134.4 ms (±1%) | 0.99x (±1%) | 0.97x (±2%) | 1.00x (±0%) | 0.99x (±2%) | 0.99x (±3%) |
| `pyproj_datum_grid_4t` | PROJ NAD27→NAD83 datum grid shift | 68.6 ms (±16%) | 1.25x (±14%) | 1.18x (±24%) | 1.16x (±28%) | 1.17x (±24%) | 1.14x (±22%) |
| `gdal_raster_warp_zstd` | GeoTIFF ZSTD write + Warp | 103.5 ms (±2%) | 0.98x (±1%) | 0.99x (±2%) | 1.00x (±1%) | 0.98x (±1%) | 0.99x (±1%) |
| `gdal_tiles_warp_1t` | GeoTIFF tile Warp | 179.2 ms (±1%) | 0.98x (±3%) | 1.00x (±0%) | 0.99x (±1%) | 0.99x (±1%) | 0.99x (±1%) |
| `gdal_tiles_warp_4t` | GeoTIFF tile Warp | 52.8 ms (±1%) | 1.00x (±2%) | 1.01x (±1%) | 0.99x (±6%) | 0.99x (±2%) | 0.99x (±2%) |
| `geopandas_gpkg_write` | Polygon GeoPackage write (pyogrio) | 126.4 ms (±7%) | 0.98x (±2%) | 0.99x (±1%) | 1.01x (±2%) | 0.95x (±2%) | 0.97x (±2%) |
| `geopandas_gpkg_read_1t` | Polygon GeoPackage read (pyogrio) | 114.6 ms (±4%) | 0.96x (±2%) | 0.99x (±1%) | 1.00x (±1%) | 0.97x (±2%) | 0.99x (±2%) |
| `geopandas_gpkg_read_4t` | Polygon GeoPackage read (pyogrio) | 113.8 ms (±1%) | ✅ **3.37x** (±14%) | ✅ **3.48x** (±1%) | 0.99x (±1%) | ✅ **3.36x** (±2%) | ✅ **3.46x** (±15%) |
| `geopandas_parquet_write` | Polygon GeoParquet write (PyArrow) | 56.9 ms (±2%) | 1.01x (±3%) | 1.02x (±1%) | 1.01x (±1%) | ❌ 0.95x (±2%) | 0.98x (±2%) |
| `geopandas_parquet_read` | Polygon GeoParquet read (PyArrow) | 85.5 ms (±1%) | 0.97x (±2%) | 0.99x (±1%) | 0.99x (±2%) | 0.96x (±1%) | 0.97x (±1%) |
| `geoarrow_wkb_encode_1t` | Polygon GeoArrow WKT→WKB encode | 4.8 ms (±2%) | 0.97x (±5%) | 0.98x (±3%) | 1.04x (±2%) | ✅ 1.06x (±1%) | 1.03x (±3%) |
| `geoarrow_wkb_encode_4t` | Polygon GeoArrow WKT→WKB encode | 2.9 ms (±5%) | ✅ **1.82x** (±4%) | ✅ **1.92x** (±4%) | 1.11x (±10%) | ✅ **1.99x** (±4%) | ✅ **1.88x** (±7%) |
| `geoarrow_parquet_1t` | Arrow compute filter + GeoParquet I/O | 31.9 ms (±2%) | 1.00x (±6%) | 0.99x (±1%) | 0.98x (±4%) | 0.96x (±3%) | ❌ 0.95x (±6%) |
| `geoarrow_parquet_4t` | Arrow compute filter + GeoParquet I/O | 13.8 ms (±2%) | 1.03x (±3%) | 1.00x (±2%) | 0.98x (±4%) | 1.01x (±2%) | 0.98x (±2%) |

Reproduce locally: `pixi run bench-doc`
