#!/usr/bin/env python3
"""Standalone geospatial, Arrow, and free-threading benchmark suite.

Runs directly inside a built here-be-dragons container or from the host against
one or more Docker images, producing plain-text or GitHub-Flavored Markdown
reports and regression checks across GIL/no-GIL variants and releases.

Uses only the Python standard library at module level so it can run on the host
or be unit-tested without extra dependencies.

Usage:
    # Single image
    python3 scripts/benchmark_image.py --image localhost/here-be-dragons:latest

    # Full 4-variant matrix (latest, latest-nogil, next, next-nogil) in Markdown
    python3 scripts/benchmark_image.py --matrix --markdown

    # Compare arbitrary images or saved JSON reports
    python3 scripts/benchmark_image.py --images imgA imgB imgC --markdown
    python3 scripts/benchmark_image.py --compare old.json new.json --regression-threshold 0.25

    # Directly inside a container
    docker run --rm -i localhost/here-be-dragons:latest python - --json < scripts/benchmark_image.py
"""

from __future__ import annotations

import argparse
import concurrent.futures
import gc
import importlib
import json
import math
import os
import platform
import re
import statistics
import subprocess
import sys
import sysconfig
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCRIPT_PATH = Path(__file__).resolve()
DEFAULT_MATRIX_VARIANTS: tuple[str, ...] = (
    "latest",
    "latest-nogil",
    "next",
    "next-nogil",
)
_NOGIL_TAG_RE = re.compile(
    r"(?:^|[-:])nogil(?:$|-)|py\d+\.\d+(?:\.\d+[a-z0-9]*)?t(?:-|$)"
)


@dataclass
class BenchResult:
    name: str
    category: str
    unit: str
    work_units: int
    threads: int
    rounds: int
    median_ms: float
    min_ms: float
    max_ms: float
    stdev_ms: float
    cv_pct: float
    ops_per_sec: float
    speedup: float | None = None
    detail: str = ""


def is_nogil_image(image: str) -> bool:
    """Return True if ``image`` tag looks like a free-threaded (no-GIL) variant."""
    tag = image.rsplit(":", 1)[-1] if ":" in image.rsplit("/", 1)[-1] else ""
    return bool(_NOGIL_TAG_RE.search(tag))


def short_image_label(image: str) -> str:
    """Extract a concise display label (usually the image tag) from an image ref."""
    tail = image.rsplit("/", 1)[-1]
    return tail.rsplit(":", 1)[-1] if ":" in tail else tail


def _measure(
    fn: Callable[[], int],
    *,
    rounds: int,
    warmup: int = 1,
) -> tuple[int, list[float]]:
    """Run ``warmup`` unmeasured calls then ``rounds`` timed calls, returning ms."""
    work_units = 0
    for _ in range(warmup):
        work_units = fn()

    gc.collect()
    samples_ms: list[float] = []
    for _ in range(rounds):
        t0 = time.perf_counter()
        work_units = fn()
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        samples_ms.append(elapsed_ms)
    return work_units, samples_ms


def _summarize(
    *,
    name: str,
    category: str,
    unit: str,
    work_units: int,
    threads: int,
    samples_ms: Sequence[float],
    speedup: float | None = None,
    detail: str = "",
) -> BenchResult:
    med = statistics.median(samples_ms)
    mean = statistics.fmean(samples_ms)
    stdev = statistics.stdev(samples_ms) if len(samples_ms) > 1 else 0.0
    cv_pct = (stdev / mean * 100.0) if mean > 0 else 0.0
    ops = (work_units / (med / 1000.0)) if med > 0 else 0.0
    return BenchResult(
        name=name,
        category=category,
        unit=unit,
        work_units=work_units,
        threads=threads,
        rounds=len(samples_ms),
        median_ms=round(med, 3),
        min_ms=round(min(samples_ms), 3),
        max_ms=round(max(samples_ms), 3),
        stdev_ms=round(stdev, 3),
        cv_pct=round(cv_pct, 1),
        ops_per_sec=round(ops, 2),
        speedup=round(speedup, 3) if speedup is not None else None,
        detail=detail,
    )


def _haversine_batch(count: int, seed: int) -> int:
    """Pure-Python trig loop exercising CPython bytecode + float math (GIL-sensitive)."""
    r = 6371.0
    total = 0.0
    lat1 = math.radians(37.7749)
    lon1 = math.radians(-122.4194)
    for i in range(count):
        lat2 = math.radians(30.0 + ((i + seed) % 2000) * 0.01)
        lon2 = math.radians(-125.0 + ((i * 3 + seed) % 2000) * 0.01)
        dlat = lat2 - lat1
        dlon = lon2 - lon1
        a = (
            math.sin(dlat * 0.5) ** 2
            + math.cos(lat1) * math.cos(lat2) * math.sin(dlon * 0.5) ** 2
        )
        total += 2.0 * r * math.asin(math.sqrt(a))
    if total <= 0.0:
        raise AssertionError("Unexpected non-positive distance sum")
    return count


def bench_python_cpu(rounds: int, threads: int, scale: float) -> list[BenchResult]:
    """Pure-Python haversine math: 1-thread vs N-thread (measures no-GIL scaling)."""
    total_pts = max(1_000, int(100_000 * scale))
    per_thread = max(250, total_pts // threads)
    actual_total = per_thread * threads

    units_1t, samples_1t = _measure(
        lambda: _haversine_batch(actual_total, 0),
        rounds=rounds,
    )
    res_1t = _summarize(
        name="python_haversine_1t",
        category="python_cpu",
        unit="pts",
        work_units=units_1t,
        threads=1,
        samples_ms=samples_1t,
    )

    def run_mt() -> int:
        with concurrent.futures.ThreadPoolExecutor(max_workers=threads) as pool:
            futs = [
                pool.submit(_haversine_batch, per_thread, tid) for tid in range(threads)
            ]
            return sum(f.result() for f in futs)

    units_mt, samples_mt = _measure(run_mt, rounds=rounds)
    med_mt = statistics.median(samples_mt)
    speedup = (res_1t.median_ms / med_mt) if med_mt > 0 else 0.0
    res_mt = _summarize(
        name=f"python_haversine_{threads}t",
        category="python_cpu",
        unit="pts",
        work_units=units_mt,
        threads=threads,
        samples_ms=samples_mt,
        speedup=speedup,
        detail=f"{speedup:.2f}x vs 1t",
    )
    return [res_1t, res_mt]


def bench_shapely_objects(rounds: int, threads: int, scale: float) -> list[BenchResult]:
    """Row-wise Python + Shapely object loop across threads (mixed GIL + GEOS)."""
    geom = importlib.import_module("shapely.geometry")

    total_feats = max(200, int(4_000 * scale))
    per_thread = max(50, total_feats // threads)
    actual_total = per_thread * threads
    clip = geom.box(-115.0, 30.0, -75.0, 48.0)

    def process_features(count: int, offset: int) -> int:
        score = 0.0
        for i in range(count):
            idx = offset + i
            x = -124.0 + (idx % 500) * 0.1
            y = 26.0 + ((idx * 7) % 240) * 0.1
            poly = geom.Point(x, y).buffer(0.15, quad_segs=4)
            if poly.intersects(clip):
                inter = poly.intersection(clip)
                score += inter.area / (inter.length + 1e-9)
        if score <= 0.0:
            raise AssertionError("Unexpected non-positive feature score")
        return count

    units_1t, samples_1t = _measure(
        lambda: process_features(actual_total, 0),
        rounds=rounds,
    )
    res_1t = _summarize(
        name="shapely_objects_1t",
        category="geos_python",
        unit="feats",
        work_units=units_1t,
        threads=1,
        samples_ms=samples_1t,
    )

    def run_mt() -> int:
        with concurrent.futures.ThreadPoolExecutor(max_workers=threads) as pool:
            futs = [
                pool.submit(process_features, per_thread, tid * per_thread)
                for tid in range(threads)
            ]
            return sum(f.result() for f in futs)

    units_mt, samples_mt = _measure(run_mt, rounds=rounds)
    med_mt = statistics.median(samples_mt)
    speedup = (res_1t.median_ms / med_mt) if med_mt > 0 else 0.0
    res_mt = _summarize(
        name=f"shapely_objects_{threads}t",
        category="geos_python",
        unit="feats",
        work_units=units_mt,
        threads=threads,
        samples_ms=samples_mt,
        speedup=speedup,
        detail=f"{speedup:.2f}x vs 1t",
    )
    return [res_1t, res_mt]


def bench_shapely_geos(rounds: int, threads: int, scale: float) -> list[BenchResult]:
    """Vectorized GEOS geometry buffer + intersection + area (1-thread vs N-thread)."""
    shapely = importlib.import_module("shapely")
    np = importlib.import_module("numpy")

    n_geoms = max(100, int(4_000 * scale))
    xs = np.linspace(-120.0, -70.0, n_geoms)
    ys = np.linspace(25.0, 50.0, n_geoms)
    pts = shapely.points(xs, ys)
    clip = shapely.box(-110.0, 30.0, -80.0, 45.0)

    def work_slice(arr: Any) -> int:
        bufs = shapely.buffer(arr, 0.25, quad_segs=8)
        clipped = shapely.intersection(bufs, clip)
        _ = float(shapely.area(clipped).sum())
        return len(arr)

    units_1t, samples_1t = _measure(lambda: work_slice(pts), rounds=rounds)
    res_1t = _summarize(
        name="shapely_geos_1t",
        category="geos",
        unit="geoms",
        work_units=units_1t,
        threads=1,
        samples_ms=samples_1t,
    )

    chunks = np.array_split(pts, threads)

    def run_mt() -> int:
        with concurrent.futures.ThreadPoolExecutor(max_workers=threads) as pool:
            return sum(pool.map(work_slice, chunks))

    units_mt, samples_mt = _measure(run_mt, rounds=rounds)
    med_mt = statistics.median(samples_mt)
    speedup = (res_1t.median_ms / med_mt) if med_mt > 0 else 0.0
    res_mt = _summarize(
        name=f"shapely_geos_{threads}t",
        category="geos",
        unit="geoms",
        work_units=units_mt,
        threads=threads,
        samples_ms=samples_mt,
        speedup=speedup,
        detail=f"{speedup:.2f}x vs 1t",
    )
    return [res_1t, res_mt]


def bench_geopandas_sjoin(
    rounds: int, _threads: int, scale: float
) -> list[BenchResult]:
    """Spatial index (STRtree) + GeoPandas point-in-polygon spatial join."""
    gpd = importlib.import_module("geopandas")
    shapely = importlib.import_module("shapely")
    np = importlib.import_module("numpy")

    n_pts = max(500, int(40_000 * scale))
    grid_side = max(10, int(30 * math.sqrt(scale)))
    rng = np.random.default_rng(42)

    pts_gdf = gpd.GeoDataFrame(
        {"pt_id": np.arange(n_pts, dtype=np.int64)},
        geometry=shapely.points(
            rng.uniform(-124.0, -70.0, n_pts),
            rng.uniform(25.0, 49.0, n_pts),
        ),
        crs="EPSG:4326",
    )

    gx = np.linspace(-124.0, -70.0, grid_side + 1)
    gy = np.linspace(25.0, 49.0, grid_side + 1)
    boxes = [
        shapely.box(gx[ix], gy[iy], gx[ix + 1], gy[iy + 1])
        for ix in range(grid_side)
        for iy in range(grid_side)
    ]
    polys_gdf = gpd.GeoDataFrame(
        {"zone_id": np.arange(len(boxes), dtype=np.int64)},
        geometry=boxes,
        crs="EPSG:4326",
    )

    def run_once() -> int:
        # Clear cached spatial index so STRtree build + query are both measured
        pts_gdf.geometry._sindex = None
        polys_gdf.geometry._sindex = None
        joined = gpd.sjoin(pts_gdf, polys_gdf, how="inner", predicate="within")
        if len(joined) == 0:
            raise AssertionError("Spatial join returned 0 rows")
        return n_pts

    units, samples = _measure(run_once, rounds=rounds)
    return [
        _summarize(
            name="geopandas_sjoin",
            category="geos",
            unit="pts",
            work_units=units,
            threads=1,
            samples_ms=samples,
            detail=f"{n_pts} pts x {len(boxes)} grid polygons",
        )
    ]


def bench_pyproj_transform(
    rounds: int, threads: int, scale: float
) -> list[BenchResult]:
    """PROJ batch reprojection EPSG:4326 -> 3857 -> 32610 (pre-built Transformers)."""
    pyproj = importlib.import_module("pyproj")
    np = importlib.import_module("numpy")

    n_pts = max(1_000, int(200_000 * scale))
    lons = np.linspace(-124.0, -120.0, n_pts)
    lats = np.linspace(34.0, 42.0, n_pts)

    # Construct per-thread Transformers outside the timed loop so proj.db
    # SQLite lookups do not distort raw coordinate transformation throughput.
    t1_single = pyproj.Transformer.from_crs("EPSG:4326", "EPSG:3857", always_xy=True)
    t2_single = pyproj.Transformer.from_crs("EPSG:3857", "EPSG:32610", always_xy=True)

    def run_1t() -> int:
        x1, y1 = t1_single.transform(lons, lats)
        _x2, _y2 = t2_single.transform(x1, y1)
        return len(lons)

    units_1t, samples_1t = _measure(run_1t, rounds=rounds)
    res_1t = _summarize(
        name="pyproj_transform_1t",
        category="proj",
        unit="pts",
        work_units=units_1t,
        threads=1,
        samples_ms=samples_1t,
    )

    lon_chunks = np.array_split(lons, threads)
    lat_chunks = np.array_split(lats, threads)
    worker_items = [
        (
            pyproj.Transformer.from_crs("EPSG:4326", "EPSG:3857", always_xy=True),
            pyproj.Transformer.from_crs("EPSG:3857", "EPSG:32610", always_xy=True),
            lon_chunks[i],
            lat_chunks[i],
        )
        for i in range(threads)
    ]

    def transform_item(item: tuple[Any, Any, Any, Any]) -> int:
        t1, t2, c_lons, c_lats = item
        x1, y1 = t1.transform(c_lons, c_lats)
        _x2, _y2 = t2.transform(x1, y1)
        return len(c_lons)

    def run_mt() -> int:
        with concurrent.futures.ThreadPoolExecutor(max_workers=threads) as pool:
            return sum(pool.map(transform_item, worker_items))

    units_mt, samples_mt = _measure(run_mt, rounds=rounds)
    med_mt = statistics.median(samples_mt)
    speedup = (res_1t.median_ms / med_mt) if med_mt > 0 else 0.0
    res_mt = _summarize(
        name=f"pyproj_transform_{threads}t",
        category="proj",
        unit="pts",
        work_units=units_mt,
        threads=threads,
        samples_ms=samples_mt,
        speedup=speedup,
        detail=f"{speedup:.2f}x vs 1t",
    )
    return [res_1t, res_mt]


def bench_gdal_raster(rounds: int, threads: int, scale: float) -> list[BenchResult]:
    """GDAL GeoTIFF ZSTD write + Warp (1t) and multi-threaded tile warp (Nt)."""
    gdal = importlib.import_module("osgeo.gdal")
    np = importlib.import_module("numpy")
    gdal.UseExceptions()

    side = max(128, int(1024 * math.sqrt(scale)))
    pixels = side * side
    data = (
        np.arange(pixels, dtype=np.float32).reshape((side, side)) / max(1, pixels)
    ) * 1000.0

    tile_side = max(64, side // 2)
    tile_pixels = tile_side * tile_side
    tile_data = data[:tile_side, :tile_side].copy()

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        src_path = str(tmp / "src.tif")
        dst_path = str(tmp / "warped.tif")
        drv = gdal.GetDriverByName("GTiff")

        def run_1t() -> int:
            ds = drv.Create(
                src_path,
                side,
                side,
                1,
                gdal.GDT_Float32,
                options=["TILED=YES", "COMPRESS=ZSTD"],
            )
            ds.SetGeoTransform((-123.0, 0.001, 0.0, 38.0, 0.0, -0.001))
            ds.SetProjection("EPSG:4326")
            ds.GetRasterBand(1).WriteArray(data)
            ds.FlushCache()
            ds = None

            warped = gdal.Warp(
                dst_path,
                src_path,
                dstSRS="EPSG:3857",
                creationOptions=["TILED=YES", "COMPRESS=DEFLATE"],
            )
            stats = warped.GetRasterBand(1).ComputeStatistics(False)
            warped = None
            if stats[1] <= 0:
                raise AssertionError(f"Unexpected raster stats: {stats}")
            return pixels

        units_1t, samples_1t = _measure(run_1t, rounds=rounds)
        res_1t = _summarize(
            name="gdal_raster_warp_zstd",
            category="gdal",
            unit="px",
            work_units=units_1t,
            threads=1,
            samples_ms=samples_1t,
            detail=f"{side}x{side} Float32 ZSTD->DEFLATE Warp",
        )

        # Pre-write per-thread source tiles outside the timed loop
        tile_srcs: list[tuple[str, str]] = []
        for tid in range(threads):
            t_src = str(tmp / f"tile_src_{tid}.tif")
            t_dst = str(tmp / f"tile_dst_{tid}.tif")
            ds = drv.Create(
                t_src,
                tile_side,
                tile_side,
                1,
                gdal.GDT_Float32,
                options=["TILED=YES", "COMPRESS=ZSTD"],
            )
            ds.SetGeoTransform((-123.0 + tid * 0.5, 0.001, 0.0, 38.0, 0.0, -0.001))
            ds.SetProjection("EPSG:4326")
            ds.GetRasterBand(1).WriteArray(tile_data)
            ds.FlushCache()
            ds = None
            tile_srcs.append((t_src, t_dst))

        def warp_tile(pair: tuple[str, str]) -> int:
            t_src, t_dst = pair
            warped = gdal.Warp(
                t_dst,
                t_src,
                dstSRS="EPSG:3857",
                creationOptions=["TILED=YES", "COMPRESS=DEFLATE"],
                multithread=False,
            )
            stats = warped.GetRasterBand(1).ComputeStatistics(False)
            warped = None
            if stats[1] <= 0:
                raise AssertionError(f"Unexpected tile stats: {stats}")
            return tile_pixels

        def run_tiles_mt() -> int:
            with concurrent.futures.ThreadPoolExecutor(max_workers=threads) as pool:
                return sum(pool.map(warp_tile, tile_srcs))

        units_mt, samples_mt = _measure(run_tiles_mt, rounds=rounds)
        res_mt = _summarize(
            name=f"gdal_tiles_warp_{threads}t",
            category="gdal",
            unit="px",
            work_units=units_mt,
            threads=threads,
            samples_ms=samples_mt,
            detail=f"{threads}x({tile_side}x{tile_side}) concurrent Warp",
        )

    return [res_1t, res_mt]


def bench_geopandas_io(rounds: int, _threads: int, scale: float) -> list[BenchResult]:
    """GeoPandas GeoPackage (pyogrio) and GeoParquet (PyArrow) split write/read."""
    gpd = importlib.import_module("geopandas")
    shapely = importlib.import_module("shapely")
    np = importlib.import_module("numpy")

    n_rows = max(200, int(20_000 * scale))
    xs = np.linspace(-124.0, -70.0, n_rows)
    ys = np.linspace(25.0, 49.0, n_rows)
    gdf = gpd.GeoDataFrame(
        {
            "id": np.arange(n_rows, dtype=np.int64),
            "val": np.sin(xs) * 100.0,
            "label": [f"feat_{i % 100}" for i in range(n_rows)],
        },
        geometry=shapely.points(xs, ys),
        crs="EPSG:4326",
    )

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        gpkg_path = tmp / "bench.gpkg"
        parquet_path = tmp / "bench.parquet"

        def gpkg_write() -> int:
            gdf.to_file(gpkg_path, driver="GPKG", engine="pyogrio")
            return n_rows

        def gpkg_read() -> int:
            out = gpd.read_file(gpkg_path, engine="pyogrio")
            if len(out) != n_rows:
                raise AssertionError(f"Expected {n_rows} rows, got {len(out)}")
            return n_rows

        def parquet_write() -> int:
            gdf.to_parquet(parquet_path)
            return n_rows

        def parquet_read() -> int:
            out = gpd.read_parquet(parquet_path)
            if len(out) != n_rows:
                raise AssertionError(f"Expected {n_rows} rows, got {len(out)}")
            return n_rows

        gw_u, gw_s = _measure(gpkg_write, rounds=rounds)
        gr_u, gr_s = _measure(gpkg_read, rounds=rounds)
        pw_u, pw_s = _measure(parquet_write, rounds=rounds)
        pr_u, pr_s = _measure(parquet_read, rounds=rounds)

    return [
        _summarize(
            name="geopandas_gpkg_write",
            category="io",
            unit="rows",
            work_units=gw_u,
            threads=1,
            samples_ms=gw_s,
            detail="pyogrio GPKG write",
        ),
        _summarize(
            name="geopandas_gpkg_read",
            category="io",
            unit="rows",
            work_units=gr_u,
            threads=1,
            samples_ms=gr_s,
            detail="pyogrio GPKG read",
        ),
        _summarize(
            name="geopandas_parquet_write",
            category="io",
            unit="rows",
            work_units=pw_u,
            threads=1,
            samples_ms=pw_s,
            detail="pyarrow GeoParquet write",
        ),
        _summarize(
            name="geopandas_parquet_read",
            category="io",
            unit="rows",
            work_units=pr_u,
            threads=1,
            samples_ms=pr_s,
            detail="pyarrow GeoParquet read",
        ),
    ]


def bench_geoarrow_wkb(rounds: int, _threads: int, scale: float) -> list[BenchResult]:
    """GeoArrow WKT->WKB encoding + PyArrow compute/Parquet pipeline."""
    ga = importlib.import_module("geoarrow.pyarrow")
    pa = importlib.import_module("pyarrow")
    pc = importlib.import_module("pyarrow.compute")
    pq = importlib.import_module("pyarrow.parquet")

    n_rows = max(200, int(25_000 * scale))
    wkts = [
        f"POINT ({-122.0 + (i % 1000) * 0.001:.4f} {37.0 + (i % 1000) * 0.001:.4f})"
        for i in range(n_rows)
    ]
    vals = pa.array([float(i % 500) for i in range(n_rows)], type=pa.float64())

    with tempfile.TemporaryDirectory() as tmpdir:
        path = Path(tmpdir) / "geoarrow.parquet"

        def run_once() -> int:
            wkb = ga.as_wkb(wkts)
            tbl = pa.table({"val": vals, "geom": wkb})
            filtered = tbl.filter(pc.greater(tbl["val"], 250.0))
            pq.write_table(filtered, path)
            back = pq.read_table(path)
            if back.num_rows != filtered.num_rows:
                raise AssertionError("Row mismatch after Parquet roundtrip")
            return n_rows

        units, samples = _measure(run_once, rounds=rounds)

    return [
        _summarize(
            name="geoarrow_wkb_parquet",
            category="arrow",
            unit="geoms",
            work_units=units,
            threads=1,
            samples_ms=samples,
            detail="WKT->WKB + pyarrow.compute filter + Parquet I/O",
        )
    ]


BENCHMARKS: dict[str, Callable[[int, int, float], list[BenchResult]]] = {
    "python_cpu": bench_python_cpu,
    "shapely_objects": bench_shapely_objects,
    "shapely_geos": bench_shapely_geos,
    "geopandas_sjoin": bench_geopandas_sjoin,
    "pyproj_transform": bench_pyproj_transform,
    "gdal_raster": bench_gdal_raster,
    "geopandas_io": bench_geopandas_io,
    "geoarrow_wkb": bench_geoarrow_wkb,
}


def _collect_metadata(rounds: int, threads: int, scale: float) -> dict[str, Any]:
    versions: dict[str, str] = {}
    for mod_name, attr in (
        ("shapely", "geos_version_string"),
        ("pyproj", "proj_version_str"),
        ("osgeo.gdal", "__version__"),
        ("pyarrow", "__version__"),
        ("geopandas", "__version__"),
        ("numpy", "__version__"),
    ):
        try:
            mod = importlib.import_module(mod_name)
            versions[mod_name] = str(getattr(mod, attr, "unknown"))
        except Exception:  # noqa: BLE001
            versions[mod_name] = "unavailable"

    return {
        "python_version": platform.python_version(),
        "py_gil_disabled_build": bool(sysconfig.get_config_var("Py_GIL_DISABLED")),
        "gil_enabled_runtime": bool(getattr(sys, "_is_gil_enabled", lambda: True)()),
        "machine": platform.machine(),
        "cpu_count": os.cpu_count() or 1,
        "rounds": rounds,
        "threads": threads,
        "scale": scale,
        "versions": versions,
    }


def run_benchmarks(
    *,
    rounds: int = 5,
    threads: int | None = None,
    scale: float = 1.0,
    selected: Sequence[str] | None = None,
) -> dict[str, Any]:
    n_threads = threads or min(4, os.cpu_count() or 1)
    names = list(selected) if selected else list(BENCHMARKS)
    unknown = [n for n in names if n not in BENCHMARKS]
    if unknown:
        raise ValueError(
            f"Unknown benchmark(s) {unknown!r}; expected subset of {list(BENCHMARKS)}"
        )

    results: list[BenchResult] = []
    for name in names:
        results.extend(BENCHMARKS[name](rounds, n_threads, scale))

    return {
        "metadata": _collect_metadata(rounds, n_threads, scale),
        "benchmarks": [asdict(r) for r in results],
    }


def format_report_table(report: dict[str, Any], *, markdown: bool = False) -> str:
    meta = report["metadata"]
    header = (
        f"Python {meta['python_version']} "
        f"(gil_disabled_build={meta['py_gil_disabled_build']}, "
        f"gil_enabled={meta['gil_enabled_runtime']}, "
        f"cpus={meta['cpu_count']}, threads={meta['threads']}, "
        f"rounds={meta['rounds']}, scale={meta['scale']})"
    )
    if markdown:
        lines = [
            f"### {meta.get('image', 'Benchmark Report')}",
            f"_{header}_",
            "",
            "| Benchmark | Median (ms) | CV (%) | Min (ms) | Throughput | Speedup |",
            "| :--- | ---: | ---: | ---: | ---: | ---: |",
        ]
        for item in report["benchmarks"]:
            throughput = f"{item['ops_per_sec']:,.1f} {item['unit']}/s"
            speedup = (
                f"{item['speedup']:.2f}x" if item.get("speedup") is not None else "-"
            )
            cv = item.get("cv_pct", 0.0)
            lines.append(
                f"| `{item['name']}` | {item['median_ms']:.2f} | {cv:.1f}% | "
                f"{item['min_ms']:.2f} | {throughput} | {speedup} |"
            )
        return "\n".join(lines)

    lines = [
        header,
        "",
        (
            f"{'Benchmark':<26} {'Median (ms)':>12} {'CV%':>6} {'Min (ms)':>10} "
            f"{'Throughput':>18} {'Speedup':>8}"
        ),
        "-" * 86,
    ]
    for item in report["benchmarks"]:
        throughput = f"{item['ops_per_sec']:,.1f} {item['unit']}/s"
        speedup = f"{item['speedup']:.2f}x" if item.get("speedup") is not None else "-"
        cv = item.get("cv_pct", 0.0)
        lines.append(
            f"{item['name']:<26} {item['median_ms']:>12.2f} {cv:>5.1f}% "
            f"{item['min_ms']:>10.2f} {throughput:>18} {speedup:>8}"
        )
    return "\n".join(lines)


def compare_reports(
    baseline: dict[str, Any],
    candidate: dict[str, Any],
    *,
    regression_threshold: float | None = None,
    markdown: bool = False,
) -> tuple[str, list[str]]:
    """Compare two JSON benchmark reports and flag regressions above threshold."""
    base_map = {b["name"]: b for b in baseline["benchmarks"]}
    cand_map = {b["name"]: b for b in candidate["benchmarks"]}
    shared = [name for name in base_map if name in cand_map]

    regressions: list[str] = []
    rows: list[tuple[str, float, float, float, float, str]] = []
    for name in shared:
        b_ms = float(base_map[name]["median_ms"])
        c_ms = float(cand_map[name]["median_ms"])
        if b_ms <= 0:
            delta_pct = 0.0
            factor = 1.0
        else:
            delta_pct = (c_ms - b_ms) / b_ms
            factor = b_ms / c_ms if c_ms > 0 else float("inf")

        status = "ok"
        if regression_threshold is not None and delta_pct > regression_threshold:
            status = "REGRESSION"
            regressions.append(
                f"{name}: {b_ms:.2f}ms -> {c_ms:.2f}ms (+{delta_pct * 100:.1f}%)"
            )
        elif delta_pct < -0.10:
            status = "faster"

        rows.append((name, b_ms, c_ms, delta_pct, factor, status))

    if markdown:
        base_lbl = short_image_label(baseline.get("metadata", {}).get("image", "base"))
        cand_lbl = short_image_label(candidate.get("metadata", {}).get("image", "cand"))
        lines = [
            f"| Benchmark | `{base_lbl}` (ms) | `{cand_lbl}` (ms) | Delta | Factor | Status |",
            "| :--- | ---: | ---: | ---: | ---: | :---: |",
        ]
        for name, b_ms, c_ms, delta_pct, factor, status in rows:
            lines.append(
                f"| `{name}` | {b_ms:.2f} | {c_ms:.2f} | {delta_pct * 100:+.1f}% | "
                f"{factor:.2f}x | {status} |"
            )
        return "\n".join(lines), regressions

    lines = [
        (
            f"{'Benchmark':<26} {'Base (ms)':>11} {'Cand (ms)':>11} {'Delta':>10} "
            f"{'Factor':>9}  Status"
        ),
        "-" * 82,
    ]
    for name, b_ms, c_ms, delta_pct, factor, status in rows:
        lines.append(
            f"{name:<26} {b_ms:>11.2f} {c_ms:>11.2f} {delta_pct * 100:>+9.1f}% "
            f"{factor:>8.2f}x  {status}"
        )
    return "\n".join(lines), regressions


def compare_matrix(
    reports: Sequence[tuple[str, dict[str, Any]]],
    *,
    regression_threshold: float | None = None,
    markdown: bool = False,
) -> tuple[str, list[str]]:
    """Format a side-by-side comparison table across 2+ variants (first = baseline)."""
    if len(reports) < 2:
        raise ValueError("compare_matrix requires at least 2 reports")

    base_label, base_report = reports[0]
    maps = [
        (label, {b["name"]: b for b in rep["benchmarks"]}) for label, rep in reports
    ]
    bench_names = [b["name"] for b in base_report["benchmarks"]]

    regressions: list[str] = []
    if markdown:
        header_cols = [f"`{base_label}` (ms)"] + [
            f"`{label}` (ms / vs `{base_label}`)" for label, _ in reports[1:]
        ]
        lines = [
            "| Benchmark | " + " | ".join(header_cols) + " |",
            "| :--- | " + " | ".join(["---:"] * len(header_cols)) + " |",
        ]
        for name in bench_names:
            b_item = maps[0][1].get(name)
            if b_item is None:
                continue
            b_ms = float(b_item["median_ms"])
            b_cv = float(b_item.get("cv_pct", 0.0))
            cells = [f"{b_ms:.2f} *(±{b_cv:.0f}%)*"]
            for label, rmap in maps[1:]:
                c_item = rmap.get(name)
                if c_item is None:
                    cells.append("-")
                    continue
                c_ms = float(c_item["median_ms"])
                delta_pct = ((c_ms - b_ms) / b_ms) if b_ms > 0 else 0.0
                factor = (b_ms / c_ms) if (b_ms > 0 and c_ms > 0) else 1.0
                marker = ""
                if (
                    regression_threshold is not None
                    and delta_pct > regression_threshold
                ):
                    marker = " **REGR**"
                    regressions.append(
                        f"{label}/{name}: {b_ms:.2f}ms -> {c_ms:.2f}ms (+{delta_pct * 100:.1f}%)"
                    )
                elif factor >= 1.15:
                    marker = f" (**{factor:.2f}x**)"
                else:
                    marker = f" ({delta_pct * 100:+.1f}%)"
                cells.append(f"{c_ms:.2f}{marker}")
            lines.append(f"| `{name}` | " + " | ".join(cells) + " |")
        return "\n".join(lines), regressions

    col_w = 21
    hdr = f"{'Benchmark':<26} {base_label + ' (ms)':>14}" + "".join(
        f" {label:>21}" for label, _ in reports[1:]
    )
    lines = [hdr, "-" * len(hdr)]
    for name in bench_names:
        b_item = maps[0][1].get(name)
        if b_item is None:
            continue
        b_ms = float(b_item["median_ms"])
        row = f"{name:<26} {b_ms:>14.2f}"
        for label, rmap in maps[1:]:
            c_item = rmap.get(name)
            if c_item is None:
                row += f" {'-':>{col_w}}"
                continue
            c_ms = float(c_item["median_ms"])
            delta_pct = ((c_ms - b_ms) / b_ms) if b_ms > 0 else 0.0
            factor = (b_ms / c_ms) if (b_ms > 0 and c_ms > 0) else 1.0
            if regression_threshold is not None and delta_pct > regression_threshold:
                regressions.append(
                    f"{label}/{name}: {b_ms:.2f}ms -> {c_ms:.2f}ms (+{delta_pct * 100:.1f}%)"
                )
                cell = f"{c_ms:.2f} ({delta_pct * 100:+.0f}%!)"
            elif factor >= 1.15:
                cell = f"{c_ms:.2f} ({factor:.2f}x)"
            else:
                cell = f"{c_ms:.2f} ({delta_pct * 100:+.1f}%)"
            row += f" {cell:>{col_w}}"
        lines.append(row)
    return "\n".join(lines), regressions


_CATEGORY_LABELS: dict[str, str] = {
    "python_cpu": "Python CPU",
    "geos_python": "Shapely (Python + GEOS)",
    "geos": "GEOS / GeoPandas",
    "proj": "PROJ",
    "gdal": "GDAL Raster",
    "io": "GeoPandas I/O",
    "arrow": "GeoArrow / PyArrow",
}


def _format_throughput(ops: float, unit: str) -> str:
    if ops >= 1_000_000:
        return f"{ops / 1_000_000:.2f}M {unit}/s"
    if ops >= 1_000:
        return f"{ops / 1_000:.1f}k {unit}/s"
    return f"{ops:.1f} {unit}/s"


def _geomean_speedup(
    base_map: dict[str, dict[str, Any]],
    cand_map: dict[str, dict[str, Any]],
    names: Sequence[str],
) -> float | None:
    """Return geometric mean of (base_ms / cand_ms) across ``names`` (>1 = faster)."""
    ratios: list[float] = []
    for name in names:
        b = base_map.get(name)
        c = cand_map.get(name)
        if b is None or c is None:
            continue
        b_ms = float(b["median_ms"])
        c_ms = float(c["median_ms"])
        if b_ms > 0 and c_ms > 0:
            ratios.append(b_ms / c_ms)
    if not ratios:
        return None
    return math.exp(sum(math.log(r) for r in ratios) / len(ratios))


def _format_rel_cell(factor: float | None, *, is_baseline: bool = False) -> str:
    if is_baseline:
        return "**1.00x** *(baseline)*"
    if factor is None:
        return "-"
    pct = (factor - 1.0) * 100.0
    if factor >= 1.05:
        return f"**{factor:.2f}x** ({pct:+.1f}%)"
    return f"{factor:.2f}x ({pct:+.1f}%)"


def format_benchmarks_doc(
    reports: Sequence[tuple[str, dict[str, Any]]],
    *,
    regression_threshold: float | None = None,
) -> str:
    """Render a full, standalone Markdown document (e.g. ``BENCHMARKS.md``)."""
    if len(reports) < 2:
        raise ValueError("format_benchmarks_doc requires at least 2 reports")

    first_meta = reports[0][1].get("metadata", {})
    now_utc = datetime.now(tz=UTC).strftime("%Y-%m-%d")
    machine = first_meta.get("machine", "unknown")
    cpus = first_meta.get("cpu_count", "?")
    threads = first_meta.get("threads", "?")
    rounds = first_meta.get("rounds", "?")
    scale = first_meta.get("scale", 1.0)

    base_label = reports[0][0]
    maps = [
        (label, {b["name"]: b for b in rep["benchmarks"]}) for label, rep in reports
    ]
    base_map = maps[0][1]
    bench_items = reports[0][1]["benchmarks"]
    all_names = [b["name"] for b in bench_items]
    st_names = [b["name"] for b in bench_items if int(b.get("threads", 1)) == 1]
    mt_names = [b["name"] for b in bench_items if int(b.get("threads", 1)) > 1]
    gil_mt_names = [
        b["name"]
        for b in bench_items
        if int(b.get("threads", 1)) > 1
        and b.get("category") in {"python_cpu", "geos_python"}
    ]

    overall_scores: list[tuple[str, float]] = []
    for label, rmap in maps:
        gm = _geomean_speedup(base_map, rmap, all_names)
        if gm is not None:
            overall_scores.append((label, gm))
    best_overall = max(overall_scores, key=lambda x: x[1]) if overall_scores else None

    mt_scores: list[tuple[str, float]] = []
    for label, rmap in maps:
        gm = _geomean_speedup(base_map, rmap, mt_names)
        if gm is not None:
            mt_scores.append((label, gm))
    best_mt = max(mt_scores, key=lambda x: x[1]) if mt_scores else None

    lines: list[str] = [
        "# 📊 Here Be Dragons — Benchmarks",
        "",
        (
            "Performance comparison across the four user-facing Docker image variants, "
            "covering CPython free-threading (PEP 703), GEOS, PROJ, GDAL, GeoPandas/pyogrio, "
            "PyArrow, and GeoArrow."
        ),
        "",
        (
            f"> **Environment:** `{machine}` · `{cpus}` host CPUs · `{threads}` worker threads · "
            f"`{rounds}` timed rounds (+ 1 warmup) · scale `{scale}` · generated `{now_utc}` (UTC)"
        ),
        "",
        f"## 🏆 Overall Relative Speed (vs `{base_label}`)",
        "",
        (
            "**Higher is better** (geometric mean of `baseline_ms / variant_ms` across benchmarks; "
            f"`1.00x` = same speed as `{base_label}`, `>1.00x` = faster)."
        ),
        "",
        "| Workload Group | " + " | ".join(f"`{lbl}`" for lbl, _ in reports) + " |",
        "| :--- | " + " | ".join(["---:"] * len(reports)) + " |",
    ]

    summary_groups: list[tuple[str, list[str]]] = [
        (f"**Overall (all {len(all_names)} benchmarks)**", all_names),
        (f"Single-threaded & I/O ({len(st_names)} benchmarks)", st_names),
        (f"Multi-threaded `{threads}t` ({len(mt_names)} benchmarks)", mt_names),
    ]
    if gil_mt_names:
        summary_groups.append(
            (
                f"GIL-sensitive Python/Shapely `{threads}t` ({len(gil_mt_names)} benchmarks)",
                gil_mt_names,
            )
        )

    for group_label, group_names in summary_groups:
        if not group_names:
            continue
        row_cells = [
            _format_rel_cell(
                _geomean_speedup(base_map, rmap, group_names),
                is_baseline=(idx == 0),
            )
            for idx, (_lbl, rmap) in enumerate(maps)
        ]
        lines.append(f"| {group_label} | " + " | ".join(row_cells) + " |")

    if best_overall is not None or best_mt is not None:
        lines.append("")
        if best_overall is not None:
            pct = (best_overall[1] - 1.0) * 100.0
            lines.append(
                f"- **Fastest overall:** `{best_overall[0]}` at **{best_overall[1]:.2f}x** "
                f"({pct:+.1f}% geometric mean across all {len(all_names)} benchmarks vs `{base_label}`)."
            )
        if best_mt is not None:
            pct = (best_mt[1] - 1.0) * 100.0
            lines.append(
                f"- **Fastest multi-threaded (`{threads}t`):** `{best_mt[0]}` at **{best_mt[1]:.2f}x** "
                f"({pct:+.1f}% geometric mean across {len(mt_names)} parallel workloads vs `{base_label}`)."
            )

    lines.extend(
        [
            "",
            "## 🧪 Tested Variants",
            "",
            "| Variant | Python | GIL Mode | GEOS | PROJ | GDAL | PyArrow | GeoPandas |",
            "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
        ]
    )

    for label, rep in reports:
        meta = rep.get("metadata", {})
        vers = meta.get("versions", {})
        py_ver = meta.get("python_version", "-")
        if meta.get("py_gil_disabled_build"):
            gil_mode = (
                "no-GIL (`PYTHON_GIL=0`)"
                if not meta.get("gil_enabled_runtime", True)
                else "free-threaded (GIL enabled)"
            )
        else:
            gil_mode = "GIL"
        geos = str(vers.get("shapely", "-")).split("-")[0]
        proj = str(vers.get("pyproj", "-"))
        gdal = str(vers.get("osgeo.gdal", "-"))
        arrow = str(vers.get("pyarrow", "-"))
        gpd = str(vers.get("geopandas", "-"))
        lines.append(
            f"| `{label}` | `{py_ver}` | {gil_mode} | `{geos}` | `{proj}` | "
            f"`{gdal}` | `{arrow}` | `{gpd}` |"
        )

    lines.extend(
        [
            "",
            f"## ⚡ Latency Comparison (Baseline: `{base_label}`)",
            "",
            (
                "Lower is better. Values show **median latency (ms)**; parenthetical values show "
                f"**coefficient of variation (±CV%)** on `{base_label}` and **speedup / delta vs `{base_label}`** "
                "on all other variants (speedups ≥ 1.15× are highlighted in bold)."
            ),
            "",
        ]
    )

    header_cols = [f"`{base_label}` (ms)"] + [
        f"`{label}` (ms / vs `{base_label}`)" for label, _ in reports[1:]
    ]
    lines.append("| Category | Benchmark | " + " | ".join(header_cols) + " |")
    lines.append("| :--- | :--- | " + " | ".join(["---:"] * len(header_cols)) + " |")

    for b_item in bench_items:
        name = b_item["name"]
        cat = _CATEGORY_LABELS.get(
            b_item.get("category", ""), b_item.get("category", "-")
        )
        b_ms = float(b_item["median_ms"])
        b_cv = float(b_item.get("cv_pct", 0.0))
        cells = [f"{b_ms:.2f} *(±{b_cv:.0f}%)*"]
        for _label, rmap in maps[1:]:
            c_item = rmap.get(name)
            if c_item is None:
                cells.append("-")
                continue
            c_ms = float(c_item["median_ms"])
            delta_pct = ((c_ms - b_ms) / b_ms) if b_ms > 0 else 0.0
            factor = (b_ms / c_ms) if (b_ms > 0 and c_ms > 0) else 1.0
            if regression_threshold is not None and delta_pct > regression_threshold:
                suffix = f" (**+{delta_pct * 100:.1f}% REGR**)"
            elif factor >= 1.15:
                suffix = f" (**{factor:.2f}x**)"
            else:
                suffix = f" ({delta_pct * 100:+.1f}%)"
            cells.append(f"{c_ms:.2f}{suffix}")
        lines.append(f"| {cat} | `{name}` | " + " | ".join(cells) + " |")

    # Multi-thread scaling table (1t -> Nt within each variant)
    mt_items = [b for b in bench_items if b.get("speedup") is not None]
    if mt_items:
        lines.extend(
            [
                "",
                f"## 🧵 Multi-Thread Scaling (`1t` → `{threads}t` Within Each Variant)",
                "",
                (
                    "Higher is better. Measures how well each workload scales across "
                    f"`{threads}` threads inside the same image (`median_1t / median_{threads}t`)."
                ),
                "",
                "| Workload | " + " | ".join(f"`{lbl}`" for lbl, _ in reports) + " |",
                "| :--- | " + " | ".join(["---:"] * len(reports)) + " |",
            ]
        )
        for item in mt_items:
            name = item["name"]
            workload = name.rsplit("_", 1)[0]
            cells = []
            for _lbl, rmap in maps:
                entry = rmap.get(name)
                sp = entry.get("speedup") if entry else None
                if sp is None:
                    cells.append("-")
                elif sp >= 2.0:
                    cells.append(f"**{sp:.2f}x**")
                else:
                    cells.append(f"{sp:.2f}x")
            lines.append(f"| `{workload}` | " + " | ".join(cells) + " |")

    # Throughput summary table
    lines.extend(
        [
            "",
            "## 🚀 Throughput Summary",
            "",
            "| Benchmark | " + " | ".join(f"`{lbl}`" for lbl, _ in reports) + " |",
            "| :--- | " + " | ".join(["---:"] * len(reports)) + " |",
        ]
    )
    for b_item in bench_items:
        name = b_item["name"]
        cells = []
        for _lbl, rmap in maps:
            entry = rmap.get(name)
            if entry is None:
                cells.append("-")
            else:
                cells.append(
                    _format_throughput(float(entry["ops_per_sec"]), str(entry["unit"]))
                )
        lines.append(f"| `{name}` | " + " | ".join(cells) + " |")

    lines.extend(
        [
            "",
            "## 🔬 Methodology & Reproduction",
            "",
            (
                "- Each benchmark runs **1 unmeasured warmup** followed by `gc.collect()` and "
                f"**{rounds} timed rounds**, reporting the median latency and coefficient of variation (`CV%`)."
            ),
            (
                "- Free-threaded (`*-nogil`) variants are run with `PYTHON_GIL=0` so C/SWIG extensions "
                "cannot silently re-enable the GIL."
            ),
            (
                "- `pyproj_transform` pre-constructs per-thread `Transformer` instances outside the timed loop "
                "to isolate coordinate transformation throughput from SQLite `proj.db` lookups."
            ),
            "- `geopandas_*` separates write and read phases with temp-directory setup outside the timed region.",
            "",
            "Reproduce locally with Pixi:",
            "",
            "```shell",
            "pixi run bench-doc",
            "```",
            "",
            "Or compare two saved JSON reports with a regression gate:",
            "",
            "```shell",
            "python3 scripts/benchmark_image.py --compare old.json new.json --regression-threshold 0.25",
            "```",
            "",
        ]
    )
    return "\n".join(lines)


def docker_benchmark_command(
    image: str,
    *,
    rounds: int = 5,
    threads: int | None = None,
    scale: float = 1.0,
    only: Sequence[str] | None = None,
    force_nogil: bool = False,
) -> list[str]:
    cmd = ["docker", "run", "--rm", "-i", "-e", "MPLCONFIGDIR=/tmp/mpl"]
    if force_nogil:
        cmd.extend(["-e", "PYTHON_GIL=0"])
    cmd.extend(
        [
            image,
            "python",
            "-",
            "--json",
            "--rounds",
            str(rounds),
            "--scale",
            str(scale),
        ]
    )
    if threads is not None:
        cmd.extend(["--threads", str(threads)])
    if only:
        cmd.extend(["--only", ",".join(only)])
    return cmd


def run_in_docker(
    image: str,
    *,
    rounds: int = 5,
    threads: int | None = None,
    scale: float = 1.0,
    only: Sequence[str] | None = None,
    force_nogil: bool = False,
) -> dict[str, Any]:
    cmd = docker_benchmark_command(
        image,
        rounds=rounds,
        threads=threads,
        scale=scale,
        only=only,
        force_nogil=force_nogil,
    )
    proc = subprocess.run(
        cmd,
        input=SCRIPT_PATH.read_text(encoding="utf-8"),
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        raise RuntimeError(
            f"Benchmark container {image!r} failed (exit={proc.returncode}):\n"
            f"{proc.stderr}"
        )
    report: dict[str, Any] = json.loads(proc.stdout)
    report["metadata"]["image"] = image
    report["metadata"]["forced_nogil"] = force_nogil
    return report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run or compare geospatial/Arrow/no-GIL benchmarks for here-be-dragons."
    )
    parser.add_argument(
        "--image",
        help="Run the suite inside this Docker image from the host.",
    )
    parser.add_argument(
        "--compare-image",
        help="Also run inside a second Docker image and compare against --image.",
    )
    parser.add_argument(
        "--images",
        nargs="+",
        metavar="IMAGE",
        help="Run across 2+ Docker images sequentially and print a matrix comparison.",
    )
    parser.add_argument(
        "--matrix",
        action="store_true",
        help="Run all 4 user-facing variants (latest, latest-nogil, next, next-nogil).",
    )
    parser.add_argument(
        "--namespace",
        default="localhost/",
        help="Image namespace prefix for --matrix (default: localhost/).",
    )
    parser.add_argument(
        "--compare",
        nargs="+",
        metavar="REPORT_JSON",
        help="Compare 2 or more saved benchmark JSON reports (first is baseline).",
    )
    parser.add_argument(
        "--regression-threshold",
        type=float,
        default=None,
        help="Fail with exit 1 if any benchmark slows down more than this fraction (e.g. 0.25 = 25%%).",
    )
    parser.add_argument(
        "--force-nogil",
        action="store_true",
        help="Pass PYTHON_GIL=0 explicitly (also auto-enabled for *-nogil tags).",
    )
    parser.add_argument(
        "--no-auto-nogil",
        action="store_true",
        help="Disable automatic PYTHON_GIL=0 detection for *-nogil image tags.",
    )
    parser.add_argument(
        "--rounds", type=int, default=5, help="Timed rounds per benchmark (default: 5)."
    )
    parser.add_argument(
        "--threads",
        type=int,
        default=None,
        help="Worker threads for parallel benchmarks (default: min(4, cpu_count)).",
    )
    parser.add_argument(
        "--scale",
        type=float,
        default=1.0,
        help="Workload scale multiplier (e.g. 0.2 for quick runs, 1.0 default).",
    )
    parser.add_argument(
        "--only",
        help=f"Comma-separated subset of benchmarks ({','.join(BENCHMARKS)}).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="Write JSON report to this path.",
    )
    parser.add_argument(
        "--markdown",
        action="store_true",
        help="Format output tables as GitHub-Flavored Markdown.",
    )
    parser.add_argument(
        "--summary-file",
        type=Path,
        help="Append formatted Markdown output to this file (e.g. $GITHUB_STEP_SUMMARY).",
    )
    parser.add_argument(
        "--markdown-report",
        type=Path,
        help="Write a full formatted Markdown benchmark document (e.g. BENCHMARKS.md).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print raw JSON report to stdout.",
    )
    return parser


def _should_force_nogil(image: str, args: argparse.Namespace) -> bool:
    if args.force_nogil and not args.compare_image:
        return True
    return not args.no_auto_nogil and is_nogil_image(image)


def _write_summary(path: Path | None, content: str) -> None:
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(content + "\n")


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    selected = (
        [s.strip() for s in args.only.split(",") if s.strip()] if args.only else None
    )

    if args.compare:
        if len(args.compare) < 2:
            print("ERROR: --compare requires at least 2 JSON files", file=sys.stderr)
            return 2
        loaded: list[tuple[str, dict[str, Any]]] = []
        for raw_path in args.compare:
            p = Path(raw_path)
            rep = json.loads(p.read_text(encoding="utf-8"))
            label = short_image_label(rep.get("metadata", {}).get("image", p.stem))
            loaded.append((label, rep))
        if len(loaded) == 2:
            table, regressions = compare_reports(
                loaded[0][1],
                loaded[1][1],
                regression_threshold=args.regression_threshold,
                markdown=args.markdown,
            )
        else:
            table, regressions = compare_matrix(
                loaded,
                regression_threshold=args.regression_threshold,
                markdown=args.markdown,
            )
        print(table)
        _write_summary(args.summary_file, table)
        if args.markdown_report is not None:
            args.markdown_report.parent.mkdir(parents=True, exist_ok=True)
            args.markdown_report.write_text(
                format_benchmarks_doc(
                    loaded, regression_threshold=args.regression_threshold
                ),
                encoding="utf-8",
            )
        if regressions:
            print("\nRegressions detected:", file=sys.stderr)
            for item in regressions:
                print(f"  - {item}", file=sys.stderr)
            return 1
        return 0

    matrix_images: list[str] = []
    if args.matrix:
        ns = args.namespace
        matrix_images = [f"{ns}here-be-dragons:{v}" for v in DEFAULT_MATRIX_VARIANTS]
    elif args.images:
        matrix_images = list(args.images)

    if matrix_images:
        collected: list[tuple[str, dict[str, Any]]] = []
        for image in matrix_images:
            nogil = (
                not args.no_auto_nogil and is_nogil_image(image)
            ) or args.force_nogil
            print(
                f"Running benchmark on {image} (PYTHON_GIL={'0' if nogil else 'default'})...",
                file=sys.stderr,
            )
            rep = run_in_docker(
                image,
                rounds=args.rounds,
                threads=args.threads,
                scale=args.scale,
                only=selected,
                force_nogil=nogil,
            )
            collected.append((short_image_label(image), rep))

        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(
                json.dumps(dict(collected), indent=2) + "\n", encoding="utf-8"
            )

        if len(collected) == 1:
            rendered = format_report_table(collected[0][1], markdown=args.markdown)
            print(json.dumps(collected[0][1], indent=2) if args.json else rendered)
            _write_summary(args.summary_file, rendered)
            return 0

        table, regressions = compare_matrix(
            collected,
            regression_threshold=args.regression_threshold,
            markdown=args.markdown,
        )
        print(json.dumps(dict(collected), indent=2) if args.json else table)
        doc_summary = format_benchmarks_doc(
            collected, regression_threshold=args.regression_threshold
        )
        _write_summary(args.summary_file, doc_summary)
        if args.markdown_report is not None:
            args.markdown_report.parent.mkdir(parents=True, exist_ok=True)
            args.markdown_report.write_text(doc_summary, encoding="utf-8")
        if regressions:
            print("\nRegressions detected:", file=sys.stderr)
            for item in regressions:
                print(f"  - {item}", file=sys.stderr)
            return 1
        return 0

    if args.image:
        report = run_in_docker(
            args.image,
            rounds=args.rounds,
            threads=args.threads,
            scale=args.scale,
            only=selected,
            force_nogil=_should_force_nogil(args.image, args),
        )
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(
                json.dumps(report, indent=2) + "\n", encoding="utf-8"
            )

        if args.compare_image:
            cand_nogil = args.force_nogil or (
                not args.no_auto_nogil and is_nogil_image(args.compare_image)
            )
            cand = run_in_docker(
                args.compare_image,
                rounds=args.rounds,
                threads=args.threads,
                scale=args.scale,
                only=selected,
                force_nogil=cand_nogil,
            )
            table, regressions = compare_reports(
                report,
                cand,
                regression_threshold=args.regression_threshold,
                markdown=args.markdown,
            )
            print(table)
            _write_summary(args.summary_file, table)
            return 1 if regressions else 0

        rendered = format_report_table(report, markdown=args.markdown)
        print(json.dumps(report, indent=2) if args.json else rendered)
        _write_summary(args.summary_file, rendered)
        return 0

    report = run_benchmarks(
        rounds=args.rounds,
        threads=args.threads,
        scale=args.scale,
        selected=selected,
    )
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    rendered = format_report_table(report, markdown=args.markdown)
    print(json.dumps(report, indent=2) if args.json else rendered)
    _write_summary(args.summary_file, rendered)
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
