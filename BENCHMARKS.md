# Here Be Dragons — Benchmarks

`x86_64` · `12` CPUs · `4` threads · `5` rounds · scale `1.0` · `2026-12-31` (UTC)

Relative speed vs `latest` (`3.15.3`, `1.00x`; higher is better). ✅ faster (≥ 1.05x) · ❌ slower (≤ 0.95x)

## Overall Ranking

| Variant | Python | Rank | Overall | Single-Thread | Multi-Thread (`4t`) | GIL-Sensitive (`4t`) |
| :--- | :--- | :---: | ---: | ---: | ---: | ---: |
| `latest` *(base)* | `3.15.3` | 4 | 1.00x | 1.00x | 1.00x | 1.00x |
| `latest-nogil` | `3.15.3t` | 2 | ✅ **1.13x** | 0.97x | ✅ **1.59x** | ✅ **3.06x** |
| `next` | `3.16.0a3` | 3 | 1.01x | 1.00x | 1.02x | 1.03x |
| **`next-nogil`** | `3.16.0a3t` | **1** | ✅ **1.15x** | 0.98x | ✅ **1.64x** | ✅ **3.33x** |

> **Stack:** GEOS `3.15.1` · PROJ `9.9.1` · GeoPandas `1.2.1` · `latest`/`latest-nogil`: GDAL `3.13.4`, PyArrow `27.0.0` · `next`/`next-nogil`: GDAL `3.14.0beta2`, PyArrow `28.0.0.dev0`

## Multi-Thread Scaling (`1t` → `4t`)

| Workload | `latest` (`3.15.3`) | `latest-nogil` (`3.15.3t`) | `next` (`3.16.0a3`) | `next-nogil` (`3.16.0a3t`) |
| :--- | ---: | ---: | ---: | ---: |
| `python_haversine` | ❌ 0.94x | ✅ **3.79x** | ❌ 0.93x | ✅ **3.75x** |
| `shapely_objects` | 1.34x | ✅ **3.73x** | 1.35x | ✅ **3.77x** |
| `shapely_geos` | 2.90x | 2.87x | 2.88x | 2.87x |
| `pyproj_transform` | 2.16x | 2.27x | 2.13x | 2.24x |

## Benchmark Breakdown

| Benchmark | Description | `latest` (`3.15.3`, base) | `latest-nogil` (`3.15.3t`) | `next` (`3.16.0a3`) | `next-nogil` (`3.16.0a3t`) |
| :--- | :--- | ---: | ---: | ---: | ---: |
| `python_haversine_1t` | Pure-Python haversine math | 53.2 ms | ❌ 0.84x | ✅ 1.08x | 1.00x |
| `python_haversine_4t` | Pure-Python haversine math | 56.8 ms | ✅ **3.40x** | ✅ 1.06x | ✅ **4.01x** |
| `shapely_objects_1t` | Row-wise Shapely buffer/clip loop | 692.6 ms | 0.99x | 0.99x | 0.98x |
| `shapely_objects_4t` | Row-wise Shapely buffer/clip loop | 517.3 ms | ✅ **2.75x** | 0.99x | ✅ **2.76x** |
| `shapely_geos_1t` | Vectorized GEOS buffer/clip/area | 515.6 ms | 0.99x | 1.00x | 1.00x |
| `shapely_geos_4t` | Vectorized GEOS buffer/clip/area | 177.5 ms | 0.98x | 0.99x | 0.99x |
| `geopandas_sjoin` | STRtree point-in-polygon spatial join | 23.8 ms | 0.96x | 0.97x | 0.97x |
| `pyproj_transform_1t` | PROJ batch CRS reprojection | 98.6 ms | 1.02x | 1.00x | 1.02x |
| `pyproj_transform_4t` | PROJ batch CRS reprojection | 45.7 ms | ✅ 1.07x | 0.99x | ✅ 1.06x |
| `gdal_raster_warp_zstd` | GeoTIFF ZSTD write + Warp | 113.0 ms | 0.99x | ❌ 0.95x | 1.00x |
| `gdal_tiles_warp_4t` | Concurrent GeoTIFF tile Warp | 101.7 ms | ✅ 1.05x | 1.04x | 1.03x |
| `geopandas_gpkg_write` | GeoPackage write (pyogrio) | 340.9 ms | 0.99x | 1.04x | 0.99x |
| `geopandas_gpkg_read` | GeoPackage read (pyogrio) | 94.2 ms | ❌ 0.95x | 1.03x | ❌ 0.90x |
| `geopandas_parquet_write` | GeoParquet write (PyArrow) | 53.1 ms | 0.97x | 0.98x | 0.97x |
| `geopandas_parquet_read` | GeoParquet read (PyArrow) | 47.5 ms | 0.99x | 1.01x | 0.98x |
| `geoarrow_wkb_parquet` | WKT→WKB + Arrow filter/Parquet | 22.5 ms | 0.98x | 1.00x | 0.96x |

Reproduce locally: `pixi run bench-doc`
