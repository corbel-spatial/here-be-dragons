# 📊 Here Be Dragons — Benchmarks

Performance comparison across the four user-facing Docker image variants, covering CPython free-threading (PEP 703), GEOS, PROJ, GDAL, GeoPandas/pyogrio, PyArrow, and GeoArrow.

> **Environment:** `x86_64` · `12` host CPUs · `4` worker threads · `5` timed rounds (+ 1 warmup) · scale `1.0` · generated `2026-12-30` (UTC)

## 🏆 Overall Relative Speed (vs `latest`)

**Higher is better** (geometric mean of `baseline_ms / variant_ms` across benchmarks; `1.00x` = same speed as `latest`, `>1.00x` = faster).

| Workload Group | `latest` | `latest-nogil` | `next` | `next-nogil` |
| :--- | ---: | ---: | ---: | ---: |
| **Overall (all 16 benchmarks)** | **1.00x** *(baseline)* | **1.13x** (+13.2%) | 1.00x (-0.5%) | **1.14x** (+13.9%) |
| Single-threaded & I/O (11 benchmarks) | **1.00x** *(baseline)* | 0.97x (-3.3%) | 0.98x (-1.7%) | 0.97x (-3.2%) |
| Multi-threaded `4t` (5 benchmarks) | **1.00x** *(baseline)* | **1.60x** (+60.1%) | 1.02x (+2.2%) | **1.63x** (+63.2%) |
| GIL-sensitive Python/Shapely `4t` (2 benchmarks) | **1.00x** *(baseline)* | **3.14x** (+214.3%) | 1.03x (+3.1%) | **3.18x** (+218.4%) |

- **Fastest overall:** `next-nogil` at **1.14x** (+13.9% geometric mean across all 16 benchmarks vs `latest`).
- **Fastest multi-threaded (`4t`):** `next-nogil` at **1.63x** (+63.2% geometric mean across 5 parallel workloads vs `latest`).

## 🧪 Tested Variants

| Variant | Python | GIL Mode | GEOS | PROJ | GDAL | PyArrow | GeoPandas |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `latest` | `3.15.3` | GIL | `3.15.1` | `9.9.1` | `3.13.4` | `27.0.0` | `1.2.1` |
| `latest-nogil` | `3.15.3` | no-GIL (`PYTHON_GIL=0`) | `3.15.1` | `9.9.1` | `3.13.4` | `27.0.0` | `1.2.1` |
| `next` | `3.16.0a3` | GIL | `3.15.1` | `9.9.1` | `3.14.0beta2` | `28.0.0.dev0` | `1.2.1` |
| `next-nogil` | `3.16.0a3` | no-GIL (`PYTHON_GIL=0`) | `3.15.1` | `9.9.1` | `3.14.0beta2` | `28.0.0.dev0` | `1.2.1` |

## ⚡ Latency Comparison (Baseline: `latest`)

Lower is better. Values show **median latency (ms)**; parenthetical values show **coefficient of variation (±CV%)** on `latest` and **speedup / delta vs `latest`** on all other variants (speedups ≥ 1.15× are highlighted in bold).

| Category | Benchmark | `latest` (ms) | `latest-nogil` (ms / vs `latest`) | `next` (ms / vs `latest`) | `next-nogil` (ms / vs `latest`) |
| :--- | :--- | ---: | ---: | ---: | ---: |
| Python CPU | `python_haversine_1t` | 53.77 *(±0%)* | 62.04 (+15.4%) | 49.27 (-8.4%) | 59.06 (+9.8%) |
| Python CPU | `python_haversine_4t` | 57.65 *(±2%)* | 16.56 (**3.48x**) | 54.58 (-5.3%) | 16.16 (**3.57x**) |
| Shapely (Python + GEOS) | `shapely_objects_1t` | 686.35 *(±1%)* | 694.97 (+1.3%) | 687.19 (+0.1%) | 692.23 (+0.9%) |
| Shapely (Python + GEOS) | `shapely_objects_4t` | 521.10 *(±2%)* | 183.71 (**2.84x**) | 517.40 (-0.7%) | 183.34 (**2.84x**) |
| GEOS / GeoPandas | `shapely_geos_1t` | 511.76 *(±0%)* | 509.99 (-0.3%) | 507.23 (-0.9%) | 511.94 (+0.0%) |
| GEOS / GeoPandas | `shapely_geos_4t` | 177.33 *(±0%)* | 178.89 (+0.9%) | 176.29 (-0.6%) | 177.97 (+0.4%) |
| GEOS / GeoPandas | `geopandas_sjoin` | 23.29 *(±1%)* | 24.07 (+3.3%) | 24.11 (+3.6%) | 24.04 (+3.2%) |
| PROJ | `pyproj_transform_1t` | 96.90 *(±0%)* | 95.04 (-1.9%) | 98.10 (+1.2%) | 95.37 (-1.6%) |
| PROJ | `pyproj_transform_4t` | 46.40 *(±3%)* | 44.67 (-3.7%) | 46.80 (+0.9%) | 42.65 (-8.1%) |
| GDAL Raster | `gdal_raster_warp_zstd` | 112.00 *(±9%)* | 111.62 (-0.3%) | 112.33 (+0.3%) | 111.84 (-0.1%) |
| GDAL Raster | `gdal_tiles_warp_4t` | 103.19 *(±4%)* | 99.73 (-3.4%) | 97.99 (-5.0%) | 97.90 (-5.1%) |
| GeoPandas I/O | `geopandas_gpkg_write` | 329.74 *(±0%)* | 345.92 (+4.9%) | 341.68 (+3.6%) | 345.05 (+4.6%) |
| GeoPandas I/O | `geopandas_gpkg_read` | 92.92 *(±0%)* | 102.51 (+10.3%) | 104.70 (+12.7%) | 103.41 (+11.3%) |
| GeoPandas I/O | `geopandas_parquet_write` | 52.60 *(±0%)* | 53.82 (+2.3%) | 54.25 (+3.1%) | 54.47 (+3.5%) |
| GeoPandas I/O | `geopandas_parquet_read` | 47.60 *(±1%)* | 47.65 (+0.1%) | 47.58 (-0.0%) | 48.23 (+1.3%) |
| GeoArrow / PyArrow | `geoarrow_wkb_parquet` | 22.22 *(±2%)* | 23.06 (+3.8%) | 23.20 (+4.4%) | 23.22 (+4.5%) |

## 🧵 Multi-Thread Scaling (`1t` → `4t` Within Each Variant)

Higher is better. Measures how well each workload scales across `4` threads inside the same image (`median_1t / median_4t`).

| Workload | `latest` | `latest-nogil` | `next` | `next-nogil` |
| :--- | ---: | ---: | ---: | ---: |
| `python_haversine` | 0.93x | **3.75x** | 0.90x | **3.65x** |
| `shapely_objects` | 1.32x | **3.78x** | 1.33x | **3.78x** |
| `shapely_geos` | **2.89x** | **2.85x** | **2.88x** | **2.88x** |
| `pyproj_transform` | **2.09x** | **2.13x** | **2.10x** | **2.24x** |

## 🚀 Throughput Summary

| Benchmark | `latest` | `latest-nogil` | `next` | `next-nogil` |
| :--- | ---: | ---: | ---: | ---: |
| `python_haversine_1t` | 1.86M pts/s | 1.61M pts/s | 2.03M pts/s | 1.69M pts/s |
| `python_haversine_4t` | 1.73M pts/s | 6.04M pts/s | 1.83M pts/s | 6.19M pts/s |
| `shapely_objects_1t` | 5.8k feats/s | 5.8k feats/s | 5.8k feats/s | 5.8k feats/s |
| `shapely_objects_4t` | 7.7k feats/s | 21.8k feats/s | 7.7k feats/s | 21.8k feats/s |
| `shapely_geos_1t` | 7.8k geoms/s | 7.8k geoms/s | 7.9k geoms/s | 7.8k geoms/s |
| `shapely_geos_4t` | 22.6k geoms/s | 22.4k geoms/s | 22.7k geoms/s | 22.5k geoms/s |
| `geopandas_sjoin` | 1.72M pts/s | 1.66M pts/s | 1.66M pts/s | 1.66M pts/s |
| `pyproj_transform_1t` | 2.06M pts/s | 2.10M pts/s | 2.04M pts/s | 2.10M pts/s |
| `pyproj_transform_4t` | 4.31M pts/s | 4.48M pts/s | 4.27M pts/s | 4.69M pts/s |
| `gdal_raster_warp_zstd` | 9.36M px/s | 9.39M px/s | 9.34M px/s | 9.38M px/s |
| `gdal_tiles_warp_4t` | 10.16M px/s | 10.51M px/s | 10.70M px/s | 10.71M px/s |
| `geopandas_gpkg_write` | 60.7k rows/s | 57.8k rows/s | 58.5k rows/s | 58.0k rows/s |
| `geopandas_gpkg_read` | 215.2k rows/s | 195.1k rows/s | 191.0k rows/s | 193.4k rows/s |
| `geopandas_parquet_write` | 380.2k rows/s | 371.6k rows/s | 368.6k rows/s | 367.2k rows/s |
| `geopandas_parquet_read` | 420.2k rows/s | 419.7k rows/s | 420.4k rows/s | 414.7k rows/s |
| `geoarrow_wkb_parquet` | 1.13M geoms/s | 1.08M geoms/s | 1.08M geoms/s | 1.08M geoms/s |

## 🔬 Methodology & Reproduction

- Each benchmark runs **1 unmeasured warmup** followed by `gc.collect()` and **5 timed rounds**, reporting the median latency and coefficient of variation (`CV%`).
- Free-threaded (`*-nogil`) variants are run with `PYTHON_GIL=0` so C/SWIG extensions cannot silently re-enable the GIL.
- `pyproj_transform` pre-constructs per-thread `Transformer` instances outside the timed loop to isolate coordinate transformation throughput from SQLite `proj.db` lookups.
- `geopandas_*` separates write and read phases with temp-directory setup outside the timed region.

Reproduce locally with Pixi:

```shell
pixi run bench-doc
```

Or compare two saved JSON reports with a regression gate:

```shell
python3 scripts/benchmark_image.py --compare old.json new.json --regression-threshold 0.25
```
