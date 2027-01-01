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
import multiprocessing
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
from dataclasses import asdict, dataclass, field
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


@dataclass(frozen=True)
class RunSpec:
    label: str
    image: str
    gil_env: str | None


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
    iqr_ms: float = 0.0
    samples_ms: list[float] = field(default_factory=list)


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
    warmup: int = 2,
) -> tuple[int, list[float]]:
    """Run ``warmup`` unmeasured calls then ``rounds`` timed calls, returning ms."""
    work_units = 0
    for _ in range(warmup):
        work_units = fn()

    samples_ms: list[float] = []
    for _ in range(rounds):
        gc.collect()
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
    if len(samples_ms) >= 4:
        q = statistics.quantiles(samples_ms, n=4)
        iqr = q[2] - q[0]
    elif len(samples_ms) >= 2:
        iqr = max(samples_ms) - min(samples_ms)
    else:
        iqr = 0.0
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
        iqr_ms=round(iqr, 3),
        samples_ms=[round(float(s), 3) for s in samples_ms],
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

    with concurrent.futures.ThreadPoolExecutor(max_workers=threads) as pool:

        def run_mt() -> int:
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


_SHAPELY_MP_WORKER_SRC = """
from shapely import geometry as _geom


def process_chunk(args):
    chunk, clip_geom = args
    score = 0.0
    for pt in chunk:
        poly = pt.buffer(0.15, quad_segs=4)
        if poly.intersects(clip_geom):
            inter = poly.intersection(clip_geom)
            score += inter.area / (inter.length + 1e-9)
    if score <= 0.0:
        raise AssertionError("Unexpected non-positive feature score")
    return len(chunk)
"""


def _run_shapely_process_pool(
    chunks: list[list[Any]],
    clip_geom: Any,
    *,
    threads: int,
    rounds: int,
) -> tuple[int, list[float]]:
    """Run ``process_chunk`` in a persistent ``spawn`` ProcessPoolExecutor.

    Writes the worker to a temp module and temporarily sets ``__main__.__file__``
    when invoked via ``python -`` so ``spawn`` works identically inside Docker
    containers and pytest.
    """
    mod_name = f"_hbd_mp_worker_{os.getpid()}"
    work_items = [(chunk, clip_geom) for chunk in chunks]
    with tempfile.TemporaryDirectory() as tmpdir:
        worker_path = Path(tmpdir) / f"{mod_name}.py"
        worker_path.write_text(_SHAPELY_MP_WORKER_SRC, encoding="utf-8")
        sys.path.insert(0, tmpdir)
        main_mod = sys.modules.get("__main__")
        old_file = getattr(main_mod, "__file__", None) if main_mod is not None else None
        patched_main_file = main_mod is not None and (
            old_file is None or str(old_file).endswith("<stdin>")
        )
        if patched_main_file and main_mod is not None:
            main_mod.__file__ = str(worker_path)
        try:
            worker_mod = importlib.import_module(mod_name)
            ctx = multiprocessing.get_context("spawn")
            with concurrent.futures.ProcessPoolExecutor(
                max_workers=threads, mp_context=ctx
            ) as pool:

                def run_mp() -> int:
                    return sum(pool.map(worker_mod.process_chunk, work_items))

                return _measure(run_mp, rounds=rounds)
        finally:
            sys.modules.pop(mod_name, None)
            if tmpdir in sys.path:
                sys.path.remove(tmpdir)
            if patched_main_file and main_mod is not None:
                if old_file is None:
                    delattr(main_mod, "__file__")
                else:
                    main_mod.__file__ = old_file


def bench_shapely_objects(rounds: int, threads: int, scale: float) -> list[BenchResult]:
    """Row-wise Python + Shapely object loop: 1t, ThreadPool Nt, ProcessPool Np."""
    geom = importlib.import_module("shapely.geometry")

    total_feats = max(200, int(4_000 * scale))
    per_thread = max(50, total_feats // threads)
    actual_total = per_thread * threads
    clip = geom.box(-115.0, 30.0, -75.0, 48.0)
    pts = [
        geom.Point(-124.0 + (idx % 500) * 0.1, 26.0 + ((idx * 7) % 240) * 0.1)
        for idx in range(actual_total)
    ]
    chunks = [pts[tid * per_thread : (tid + 1) * per_thread] for tid in range(threads)]

    def process_chunk(chunk: list[Any], clip_geom: Any) -> int:
        score = 0.0
        for pt in chunk:
            poly = pt.buffer(0.15, quad_segs=4)
            if poly.intersects(clip_geom):
                inter = poly.intersection(clip_geom)
                score += inter.area / (inter.length + 1e-9)
        if score <= 0.0:
            raise AssertionError("Unexpected non-positive feature score")
        return len(chunk)

    units_1t, samples_1t = _measure(
        lambda: process_chunk(pts, clip),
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

    with concurrent.futures.ThreadPoolExecutor(max_workers=threads) as pool:

        def run_mt() -> int:
            futs = [pool.submit(process_chunk, chunk, clip) for chunk in chunks]
            return sum(f.result() for f in futs)

        units_mt, samples_mt = _measure(run_mt, rounds=rounds)
    med_mt = statistics.median(samples_mt)
    speedup_mt = (res_1t.median_ms / med_mt) if med_mt > 0 else 0.0
    res_mt = _summarize(
        name=f"shapely_objects_{threads}t",
        category="geos_python",
        unit="feats",
        work_units=units_mt,
        threads=threads,
        samples_ms=samples_mt,
        speedup=speedup_mt,
        detail=f"{speedup_mt:.2f}x vs 1t",
    )

    units_mp, samples_mp = _run_shapely_process_pool(
        chunks, clip, threads=threads, rounds=rounds
    )
    med_mp = statistics.median(samples_mp)
    speedup_mp = (res_1t.median_ms / med_mp) if med_mp > 0 else 0.0
    res_mp = _summarize(
        name=f"shapely_objects_{threads}p",
        category="multiprocess",
        unit="feats",
        work_units=units_mp,
        threads=threads,
        samples_ms=samples_mp,
        speedup=speedup_mp,
        detail=f"{speedup_mp:.2f}x vs 1t (ProcessPool)",
    )
    return [res_1t, res_mt, res_mp]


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
        area_sum = float(shapely.area(clipped).sum())
        if area_sum <= 0.0:
            raise AssertionError("Unexpected non-positive clipped area sum")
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

    chunks = [pts[i::threads] for i in range(threads)]

    with concurrent.futures.ThreadPoolExecutor(max_workers=threads) as pool:

        def run_mt() -> int:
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


def _clear_sindex(gdf: Any) -> None:
    """Clear GeoPandas cached STRtree on both GeometryArray and GeoSeries."""
    geom_col = gdf.geometry
    arr = getattr(geom_col, "array", None)
    if arr is not None and hasattr(arr, "_sindex"):
        arr._sindex = None
    if hasattr(geom_col, "_sindex"):
        geom_col._sindex = None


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
        _clear_sindex(pts_gdf)
        _clear_sindex(polys_gdf)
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

    with concurrent.futures.ThreadPoolExecutor(max_workers=threads) as pool:

        def run_mt() -> int:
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

    # Datum-grid transformation (NAD27 -> NAD83 CONUS)
    grid_lons = np.linspace(-122.0, -75.0, n_pts)
    grid_lats = np.linspace(32.0, 42.0, n_pts)
    grid_mode = "fallback"
    try:
        tg = pyproj.transformer.TransformerGroup("EPSG:4267", "EPSG:4269")
        if tg.best_available and any(
            "grid" in tr.to_proj4().lower() for tr in tg.transformers
        ):
            grid_mode = "grid"
    except Exception:  # noqa: BLE001, S110
        pass

    tg_single = pyproj.Transformer.from_crs("EPSG:4267", "EPSG:4269", always_xy=True)

    def run_grid_1t() -> int:
        _gx, _gy = tg_single.transform(grid_lons, grid_lats)
        return len(grid_lons)

    units_g1, samples_g1 = _measure(run_grid_1t, rounds=rounds)
    res_grid_1t = _summarize(
        name="pyproj_datum_grid_1t",
        category="proj",
        unit="pts",
        work_units=units_g1,
        threads=1,
        samples_ms=samples_g1,
        detail=f"NAD27->NAD83 ({grid_mode})",
    )

    g_lon_chunks = np.array_split(grid_lons, threads)
    g_lat_chunks = np.array_split(grid_lats, threads)
    grid_items = [
        (
            pyproj.Transformer.from_crs("EPSG:4267", "EPSG:4269", always_xy=True),
            g_lon_chunks[i],
            g_lat_chunks[i],
        )
        for i in range(threads)
    ]

    def transform_grid_item(item: tuple[Any, Any, Any]) -> int:
        tr, c_lons, c_lats = item
        _gx, _gy = tr.transform(c_lons, c_lats)
        return len(c_lons)

    with concurrent.futures.ThreadPoolExecutor(max_workers=threads) as pool:

        def run_grid_mt() -> int:
            return sum(pool.map(transform_grid_item, grid_items))

        units_gm, samples_gm = _measure(run_grid_mt, rounds=rounds)
    med_gm = statistics.median(samples_gm)
    speedup_gm = (res_grid_1t.median_ms / med_gm) if med_gm > 0 else 0.0
    res_grid_mt = _summarize(
        name=f"pyproj_datum_grid_{threads}t",
        category="proj",
        unit="pts",
        work_units=units_gm,
        threads=threads,
        samples_ms=samples_gm,
        speedup=speedup_gm,
        detail=f"{speedup_gm:.2f}x vs 1t ({grid_mode})",
    )
    return [res_1t, res_mt, res_grid_1t, res_grid_mt]


def _gdal_tile_plan(side: int, threads: int) -> tuple[int, int]:
    """Return ``(n_tiles, tile_side)`` keeping total pixel budget roughly constant."""
    n_tiles = max(8, threads)
    tile_side = max(64, round(side / math.sqrt(n_tiles)))
    return n_tiles, tile_side


def bench_gdal_raster(rounds: int, threads: int, scale: float) -> list[BenchResult]:
    """GDAL GeoTIFF ZSTD write + Warp (1t) and symmetric tile warp (1t vs Nt)."""
    gdal = importlib.import_module("osgeo.gdal")
    np = importlib.import_module("numpy")
    gdal.UseExceptions()

    side = max(128, int(1024 * math.sqrt(scale)))
    pixels = side * side
    data = (
        np.arange(pixels, dtype=np.float32).reshape((side, side)) / max(1, pixels)
    ) * 1000.0

    n_tiles, tile_side = _gdal_tile_plan(side, threads)
    tile_pixels = tile_side * tile_side
    tile_data = (
        np.arange(tile_pixels, dtype=np.float32).reshape((tile_side, tile_side))
        / max(1, tile_pixels)
    ) * 1000.0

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
                multithread=False,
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

        # Pre-write source tiles outside the timed loop
        tile_srcs: list[tuple[str, str]] = []
        for tid in range(n_tiles):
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

        def run_tiles_1t() -> int:
            return sum(warp_tile(pair) for pair in tile_srcs)

        units_tiles_1t, samples_tiles_1t = _measure(run_tiles_1t, rounds=rounds)
        res_tiles_1t = _summarize(
            name="gdal_tiles_warp_1t",
            category="gdal",
            unit="px",
            work_units=units_tiles_1t,
            threads=1,
            samples_ms=samples_tiles_1t,
            detail=f"{n_tiles}x({tile_side}x{tile_side}) serial Warp",
        )

        with concurrent.futures.ThreadPoolExecutor(max_workers=threads) as pool:

            def run_tiles_mt() -> int:
                return sum(pool.map(warp_tile, tile_srcs))

            units_mt, samples_mt = _measure(run_tiles_mt, rounds=rounds)
        med_mt = statistics.median(samples_mt)
        speedup = (res_tiles_1t.median_ms / med_mt) if med_mt > 0 else 0.0
        res_tiles_mt = _summarize(
            name=f"gdal_tiles_warp_{threads}t",
            category="gdal",
            unit="px",
            work_units=units_mt,
            threads=threads,
            samples_ms=samples_mt,
            speedup=speedup,
            detail=f"{speedup:.2f}x vs 1t ({n_tiles}x{tile_side}x{tile_side})",
        )

    return [res_1t, res_tiles_1t, res_tiles_mt]


def bench_geopandas_io(rounds: int, threads: int, scale: float) -> list[BenchResult]:
    """Polygon/MultiPolygon GeoPackage (pyogrio 1t/Nt read) and GeoParquet I/O."""
    gpd = importlib.import_module("geopandas")
    shapely = importlib.import_module("shapely")
    np = importlib.import_module("numpy")

    total_rows = max(200, int(10_000 * scale))
    per_shard = max(50, total_rows // threads)
    n_rows = per_shard * threads
    xs = np.linspace(-124.0, -70.0, n_rows)
    ys = np.linspace(25.0, 49.0, n_rows)
    base_polys = shapely.buffer(shapely.points(xs, ys), 0.05, quad_segs=4)
    extra_polys = shapely.buffer(
        shapely.points(xs + 0.12, ys + 0.06), 0.03, quad_segs=3
    )
    geoms = [
        base_polys[i]
        if i % 2 == 0
        else shapely.MultiPolygon([base_polys[i], extra_polys[i]])
        for i in range(n_rows)
    ]
    gdf = gpd.GeoDataFrame(
        {
            "id": np.arange(n_rows, dtype=np.int64),
            "val": np.sin(xs) * 100.0,
            "label": [f"feat_{i % 100}" for i in range(n_rows)],
        },
        geometry=geoms,
        crs="EPSG:4326",
    )

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        gpkg_path = tmp / "bench.gpkg"
        parquet_path = tmp / "bench.parquet"

        def gpkg_write() -> int:
            gdf.to_file(gpkg_path, driver="GPKG", engine="pyogrio")
            return n_rows

        # Pre-write per-thread shards outside the timed loop so SQLite locks
        # do not serialize concurrent pyogrio reads.
        shard_paths: list[Path] = []
        for tid in range(threads):
            shard_path = tmp / f"shard_{tid}.gpkg"
            start = tid * per_shard
            gdf.iloc[start : start + per_shard].to_file(
                shard_path, driver="GPKG", engine="pyogrio"
            )
            shard_paths.append(shard_path)

        def read_shard(path: Path) -> int:
            out = gpd.read_file(path, engine="pyogrio")
            return len(out)

        def gpkg_read_1t() -> int:
            total = sum(read_shard(p) for p in shard_paths)
            if total != n_rows:
                raise AssertionError(f"Expected {n_rows} rows, got {total}")
            return total

        def parquet_write() -> int:
            gdf.to_parquet(parquet_path)
            return n_rows

        def parquet_read() -> int:
            out = gpd.read_parquet(parquet_path)
            if len(out) != n_rows:
                raise AssertionError(f"Expected {n_rows} rows, got {len(out)}")
            return n_rows

        gw_u, gw_s = _measure(gpkg_write, rounds=rounds)
        gr1_u, gr1_s = _measure(gpkg_read_1t, rounds=rounds)
        res_gr_1t = _summarize(
            name="geopandas_gpkg_read_1t",
            category="io",
            unit="rows",
            work_units=gr1_u,
            threads=1,
            samples_ms=gr1_s,
            detail=f"pyogrio GPKG read ({threads} shards)",
        )

        with concurrent.futures.ThreadPoolExecutor(max_workers=threads) as pool:

            def gpkg_read_mt() -> int:
                total = sum(pool.map(read_shard, shard_paths))
                if total != n_rows:
                    raise AssertionError(f"Expected {n_rows} rows, got {total}")
                return total

            grm_u, grm_s = _measure(gpkg_read_mt, rounds=rounds)
        med_grm = statistics.median(grm_s)
        speedup_gr = (res_gr_1t.median_ms / med_grm) if med_grm > 0 else 0.0
        res_gr_mt = _summarize(
            name=f"geopandas_gpkg_read_{threads}t",
            category="io",
            unit="rows",
            work_units=grm_u,
            threads=threads,
            samples_ms=grm_s,
            speedup=speedup_gr,
            detail=f"{speedup_gr:.2f}x vs 1t",
        )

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
            detail="pyogrio Polygon/MultiPolygon GPKG write",
        ),
        res_gr_1t,
        res_gr_mt,
        _summarize(
            name="geopandas_parquet_write",
            category="io",
            unit="rows",
            work_units=pw_u,
            threads=1,
            samples_ms=pw_s,
            detail="pyarrow Polygon/MultiPolygon GeoParquet write",
        ),
        _summarize(
            name="geopandas_parquet_read",
            category="io",
            unit="rows",
            work_units=pr_u,
            threads=1,
            samples_ms=pr_s,
            detail="pyarrow Polygon/MultiPolygon GeoParquet read",
        ),
    ]


def bench_geoarrow_wkb(rounds: int, threads: int, scale: float) -> list[BenchResult]:
    """Polygon/MultiPolygon GeoArrow WKT->WKB encode + Parquet I/O (split 1t/Nt)."""
    ga = importlib.import_module("geoarrow.pyarrow")
    pa = importlib.import_module("pyarrow")
    pc = importlib.import_module("pyarrow.compute")
    pq = importlib.import_module("pyarrow.parquet")

    total_rows = max(200, int(12_000 * scale))
    per_thread = max(50, total_rows // threads)
    n_rows = per_thread * threads

    wkts: list[str] = []
    for i in range(n_rows):
        x0 = -122.0 + (i % 1000) * 0.001
        y0 = 37.0 + (i % 1000) * 0.001
        if i % 2 == 0:
            wkts.append(
                f"POLYGON (({x0:.4f} {y0:.4f}, {x0 + 0.01:.4f} {y0:.4f}, "
                f"{x0 + 0.01:.4f} {y0 + 0.01:.4f}, {x0:.4f} {y0 + 0.01:.4f}, "
                f"{x0:.4f} {y0:.4f}))"
            )
        else:
            x1 = x0 + 0.02
            wkts.append(
                f"MULTIPOLYGON ((({x0:.4f} {y0:.4f}, {x0 + 0.01:.4f} {y0:.4f}, "
                f"{x0 + 0.01:.4f} {y0 + 0.01:.4f}, {x0:.4f} {y0 + 0.01:.4f}, "
                f"{x0:.4f} {y0:.4f})), (({x1:.4f} {y0:.4f}, {x1 + 0.01:.4f} {y0:.4f}, "
                f"{x1 + 0.01:.4f} {y0 + 0.01:.4f}, {x1:.4f} {y0 + 0.01:.4f}, "
                f"{x1:.4f} {y0:.4f})))"
            )
    vals = [float(i % 500) for i in range(n_rows)]

    # Pre-convert Python strings into Arrow arrays outside timed loops
    wkt_arrays = [
        pa.array(wkts[tid * per_thread : (tid + 1) * per_thread], type=pa.string())
        for tid in range(threads)
    ]
    val_arrays = [
        pa.array(vals[tid * per_thread : (tid + 1) * per_thread], type=pa.float64())
        for tid in range(threads)
    ]

    # Stage A: WKT -> WKB encoding
    def encode_chunk(wkt_arr: Any) -> int:
        wkb = ga.as_wkb(wkt_arr)
        if len(wkb) != len(wkt_arr):
            raise AssertionError("Row mismatch after GeoArrow WKT->WKB encoding")
        return len(wkb)

    def run_enc_1t() -> int:
        return sum(encode_chunk(arr) for arr in wkt_arrays)

    u_enc_1t, s_enc_1t = _measure(run_enc_1t, rounds=rounds)
    res_enc_1t = _summarize(
        name="geoarrow_wkb_encode_1t",
        category="arrow",
        unit="geoms",
        work_units=u_enc_1t,
        threads=1,
        samples_ms=s_enc_1t,
        detail="Polygon/MultiPolygon WKT->WKB encode",
    )

    with concurrent.futures.ThreadPoolExecutor(max_workers=threads) as pool:

        def run_enc_mt() -> int:
            return sum(pool.map(encode_chunk, wkt_arrays))

        u_enc_mt, s_enc_mt = _measure(run_enc_mt, rounds=rounds)
    med_enc_mt = statistics.median(s_enc_mt)
    sp_enc = (res_enc_1t.median_ms / med_enc_mt) if med_enc_mt > 0 else 0.0
    res_enc_mt = _summarize(
        name=f"geoarrow_wkb_encode_{threads}t",
        category="arrow",
        unit="geoms",
        work_units=u_enc_mt,
        threads=threads,
        samples_ms=s_enc_mt,
        speedup=sp_enc,
        detail=f"{sp_enc:.2f}x vs 1t",
    )

    # Stage B: Arrow compute filter + Parquet write/read
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        tables_and_paths = [
            (
                pa.table({"val": val_arrays[tid], "geom": ga.as_wkb(wkt_arrays[tid])}),
                tmp / f"geoarrow_{tid}.parquet",
            )
            for tid in range(threads)
        ]

        def parquet_chunk(item: tuple[Any, Path]) -> int:
            tbl, path = item
            filtered = tbl.filter(pc.greater(tbl["val"], 250.0))
            pq.write_table(filtered, path)
            back = pq.read_table(path, use_threads=False)
            if back.num_rows != filtered.num_rows:
                raise AssertionError("Row mismatch after Parquet roundtrip")
            return tbl.num_rows

        def run_pq_1t() -> int:
            return sum(parquet_chunk(item) for item in tables_and_paths)

        u_pq_1t, s_pq_1t = _measure(run_pq_1t, rounds=rounds)
        res_pq_1t = _summarize(
            name="geoarrow_parquet_1t",
            category="arrow",
            unit="geoms",
            work_units=u_pq_1t,
            threads=1,
            samples_ms=s_pq_1t,
            detail="pyarrow.compute filter + Parquet I/O",
        )

        with concurrent.futures.ThreadPoolExecutor(max_workers=threads) as pool:

            def run_pq_mt() -> int:
                return sum(pool.map(parquet_chunk, tables_and_paths))

            u_pq_mt, s_pq_mt = _measure(run_pq_mt, rounds=rounds)
        med_pq_mt = statistics.median(s_pq_mt)
        sp_pq = (res_pq_1t.median_ms / med_pq_mt) if med_pq_mt > 0 else 0.0
        res_pq_mt = _summarize(
            name=f"geoarrow_parquet_{threads}t",
            category="arrow",
            unit="geoms",
            work_units=u_pq_mt,
            threads=threads,
            samples_ms=s_pq_mt,
            speedup=sp_pq,
            detail=f"{sp_pq:.2f}x vs 1t",
        )

    return [res_enc_1t, res_enc_mt, res_pq_1t, res_pq_mt]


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


_BENCHMARK_MODULES: dict[str, tuple[str, ...]] = {
    "python_cpu": (),
    "shapely_objects": ("shapely.geometry",),
    "shapely_geos": ("shapely", "numpy"),
    "geopandas_sjoin": ("geopandas", "shapely", "numpy"),
    "pyproj_transform": ("pyproj", "numpy"),
    "gdal_raster": ("osgeo.gdal", "numpy"),
    "geopandas_io": ("geopandas", "pyogrio", "pyarrow", "shapely", "numpy"),
    "geoarrow_wkb": (
        "geoarrow.pyarrow",
        "pyarrow",
        "pyarrow.compute",
        "pyarrow.parquet",
    ),
}


def _preload_modules_and_probe_gil(
    selected: Sequence[str],
) -> tuple[bool, list[str]]:
    """Import benchmark modules upfront, track GIL re-enablement, and cap Arrow pools."""
    gil_initial = bool(getattr(sys, "_is_gil_enabled", lambda: True)())
    gil_now = gil_initial
    reenabled_by: list[str] = []
    seen: set[str] = set()

    for bench_name in selected:
        for mod_name in _BENCHMARK_MODULES.get(bench_name, ()):
            if mod_name in seen:
                continue
            seen.add(mod_name)
            try:
                importlib.import_module(mod_name)
            except Exception:  # noqa: BLE001, S112
                continue
            after = bool(getattr(sys, "_is_gil_enabled", lambda: True)())
            if not gil_now and after:
                reenabled_by.append(mod_name)
            gil_now = after

    pa = sys.modules.get("pyarrow")
    if pa is not None:
        try:
            pa.set_cpu_count(1)
            pa.set_io_thread_count(1)
        except Exception:  # noqa: BLE001, S110
            pass

    return gil_initial, reenabled_by


def _collect_metadata(
    rounds: int,
    threads: int,
    scale: float,
    *,
    gil_enabled_initial: bool | None = None,
    gil_reenabled_by: list[str] | None = None,
) -> dict[str, Any]:
    versions: dict[str, str] = {}
    for key, mod_name, attr in (
        ("geos", "shapely", "geos_version_string"),
        ("proj", "pyproj", "proj_version_str"),
        ("gdal", "osgeo.gdal", "__version__"),
        ("pyarrow", "pyarrow", "__version__"),
        ("geopandas", "geopandas", "__version__"),
        ("shapely", "shapely", "__version__"),
        ("pyproj", "pyproj", "__version__"),
        ("pyogrio", "pyogrio", "__version__"),
        ("pandas", "pandas", "__version__"),
        ("numpy", "numpy", "__version__"),
        ("geoarrow.pyarrow", "geoarrow.pyarrow", "__version__"),
    ):
        try:
            mod = importlib.import_module(mod_name)
            raw_val = str(getattr(mod, attr, "unknown"))
            if key == "geos":
                raw_val = raw_val.split("-")[0]
            versions[key] = raw_val
        except Exception:  # noqa: BLE001
            versions[key] = "unavailable"

    gil_runtime = bool(getattr(sys, "_is_gil_enabled", lambda: True)())
    return {
        "python_version": platform.python_version(),
        "py_gil_disabled_build": bool(sysconfig.get_config_var("Py_GIL_DISABLED")),
        "python_gil_env": os.environ.get("PYTHON_GIL"),
        "gil_enabled_initial": (
            gil_runtime if gil_enabled_initial is None else gil_enabled_initial
        ),
        "gil_enabled_runtime": gil_runtime,
        "gil_reenabled_by": list(gil_reenabled_by or []),
        "machine": platform.machine(),
        "cpu_count": os.cpu_count() or 1,
        "rounds": rounds,
        "passes": 1,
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

    gil_initial, gil_reenabled_by = _preload_modules_and_probe_gil(names)

    results: list[BenchResult] = []
    for name in names:
        results.extend(BENCHMARKS[name](rounds, n_threads, scale))

    return {
        "metadata": _collect_metadata(
            rounds,
            n_threads,
            scale,
            gil_enabled_initial=gil_initial,
            gil_reenabled_by=gil_reenabled_by,
        ),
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


_FAST_THRESHOLD = 1.05
_SLOW_THRESHOLD = 0.95
_BOLD_FAST_THRESHOLD = 1.15
_THREAD_SUFFIX_RE = re.compile(r"_\d+t$")
_PROC_SUFFIX_RE = re.compile(r"_\d+p$")
_BENCHMARK_DESCRIPTIONS: dict[str, str] = {
    "python_haversine": "Pure-Python haversine math",
    "shapely_objects": "Row-wise Shapely buffer/clip loop",
    "shapely_geos": "Vectorized GEOS buffer/clip/area",
    "geopandas_sjoin": "STRtree point-in-polygon spatial join",
    "pyproj_transform": "PROJ batch CRS reprojection",
    "pyproj_datum_grid": "PROJ NAD27→NAD83 datum grid shift",
    "gdal_raster_warp_zstd": "GeoTIFF ZSTD write + Warp",
    "gdal_tiles_warp": "GeoTIFF tile Warp",
    "geopandas_gpkg_write": "Polygon GeoPackage write (pyogrio)",
    "geopandas_gpkg_read": "Polygon GeoPackage read (pyogrio)",
    "geopandas_parquet_write": "Polygon GeoParquet write (PyArrow)",
    "geopandas_parquet_read": "Polygon GeoParquet read (PyArrow)",
    "geoarrow_wkb_encode": "Polygon GeoArrow WKT→WKB encode",
    "geoarrow_parquet": "Arrow compute filter + GeoParquet I/O",
    "geoarrow_wkb": "WKT→WKB + Arrow filter/Parquet",
    "geoarrow_wkb_parquet": "WKT→WKB + Arrow filter/Parquet",
}


def _benchmark_description(item: dict[str, Any]) -> str:
    name = str(item.get("name", ""))
    if name in _BENCHMARK_DESCRIPTIONS:
        return _BENCHMARK_DESCRIPTIONS[name]
    if _PROC_SUFFIX_RE.search(name):
        base_name = _PROC_SUFFIX_RE.sub("", name)
        if base_name in _BENCHMARK_DESCRIPTIONS:
            return f"{_BENCHMARK_DESCRIPTIONS[base_name]} (ProcessPool)"
    base_name = _THREAD_SUFFIX_RE.sub("", name)
    if base_name in _BENCHMARK_DESCRIPTIONS:
        return _BENCHMARK_DESCRIPTIONS[base_name]
    return str(item.get("detail") or "-")


def _best_base_item(
    base_map: dict[str, dict[str, Any]],
    name: str,
) -> dict[str, Any] | None:
    """Return baseline's fastest single-process item (``1t`` or ``Nt``)."""
    b_item = base_map.get(name)
    if b_item is None:
        return None
    b_ms = float(b_item["median_ms"])
    if _THREAD_SUFFIX_RE.search(name):
        st_name = _THREAD_SUFFIX_RE.sub("_1t", name)
        st_item = base_map.get(st_name)
        if st_item is not None:
            st_ms = float(st_item["median_ms"])
            if st_ms > 0 and (b_ms <= 0 or st_ms < b_ms):
                return st_item
    return b_item


def _best_base_ms(
    base_map: dict[str, dict[str, Any]],
    name: str,
) -> float:
    """Return baseline's fastest single-process time ``min(1t, Nt)`` for ``Nt`` rows."""
    item = _best_base_item(base_map, name)
    return float(item["median_ms"]) if item is not None else 0.0


def _category_geomean_speedup(
    base_map: dict[str, dict[str, Any]],
    cand_map: dict[str, dict[str, Any]],
    items: Sequence[dict[str, Any]],
    *,
    use_best_base: bool = False,
) -> float | None:
    """Return category-weighted geometric mean of (ref_ms / cand_ms) across ``items``."""
    by_category: dict[str, list[float]] = {}
    for item in items:
        name = str(item["name"])
        if name not in base_map or name not in cand_map:
            continue
        ref_ms = (
            _best_base_ms(base_map, name)
            if use_best_base
            else float(base_map[name]["median_ms"])
        )
        c_ms = float(cand_map[name]["median_ms"])
        if ref_ms > 0 and c_ms > 0:
            cat = str(item.get("category") or name)
            by_category.setdefault(cat, []).append(ref_ms / c_ms)

    cat_means = [
        math.exp(sum(math.log(r) for r in ratios) / len(ratios))
        for ratios in by_category.values()
        if ratios
    ]
    if not cat_means:
        return None
    return math.exp(sum(math.log(m) for m in cat_means) / len(cat_means))


def _is_statistically_separated(
    base_item: dict[str, Any],
    cand_item: dict[str, Any],
) -> bool:
    """Return True if two benchmark results are separated beyond measurement noise."""
    b_samples = base_item.get("samples_ms")
    c_samples = cand_item.get("samples_ms")
    if (
        isinstance(b_samples, list)
        and isinstance(c_samples, list)
        and len(b_samples) >= 4
        and len(c_samples) >= 4
    ):
        b_q = statistics.quantiles([float(x) for x in b_samples], n=4)
        c_q = statistics.quantiles([float(x) for x in c_samples], n=4)
        return c_q[2] < b_q[0] or c_q[0] > b_q[2]

    b_stdev = float(base_item.get("stdev_ms", 0.0) or 0.0)
    c_stdev = float(cand_item.get("stdev_ms", 0.0) or 0.0)
    combined = math.hypot(b_stdev, c_stdev)
    if combined > 0:
        b_ms = float(base_item["median_ms"])
        c_ms = float(cand_item["median_ms"])
        return abs(c_ms - b_ms) >= 1.5 * combined
    return True


def _item_has_variance(item: dict[str, Any]) -> bool:
    """Return True if ``item`` carries sample or stdev spread metadata."""
    samples = item.get("samples_ms")
    if isinstance(samples, list) and len(samples) >= 4:
        return True
    return float(item.get("stdev_ms", 0.0) or 0.0) > 0.0


def _item_rel_spread(item: dict[str, Any]) -> float:
    """Return relative half-spread (IQR / 2*median or stdev / median)."""
    med = float(item.get("median_ms", 0.0) or 0.0)
    if med <= 0.0:
        return 0.0
    samples = item.get("samples_ms")
    if isinstance(samples, list) and len(samples) >= 4:
        q = statistics.quantiles([float(x) for x in samples], n=4)
        return (q[2] - q[0]) / (2.0 * med)
    iqr = float(item.get("iqr_ms", 0.0) or 0.0)
    if iqr > 0.0:
        return iqr / (2.0 * med)
    stdev = float(item.get("stdev_ms", 0.0) or 0.0)
    return stdev / med if stdev > 0.0 else 0.0


def _group_is_statistically_separated(
    base_map: dict[str, dict[str, Any]],
    cand_map: dict[str, dict[str, Any]],
    items: Sequence[dict[str, Any]],
    *,
    use_best_base: bool = False,
) -> bool:
    """Return True if a Summary geomean group rises above combined sample noise."""
    any_variance = False
    any_separated = False
    log_ratios: list[float] = []
    rel_sq_sum = 0.0

    for item in items:
        name = str(item["name"])
        if name not in base_map or name not in cand_map:
            continue
        ref_item = _best_base_item(base_map, name) if use_best_base else base_map[name]
        if ref_item is None:
            continue
        cand_item = cand_map[name]
        ref_ms = float(ref_item["median_ms"])
        cand_ms = float(cand_item["median_ms"])
        if ref_ms <= 0.0 or cand_ms <= 0.0:
            continue
        log_ratios.append(math.log(ref_ms / cand_ms))
        if _item_has_variance(ref_item) or _item_has_variance(cand_item):
            any_variance = True
            if _is_statistically_separated(ref_item, cand_item):
                any_separated = True
            b_rel = _item_rel_spread(ref_item)
            c_rel = _item_rel_spread(cand_item)
            rel_sq_sum += b_rel * b_rel + c_rel * c_rel

    if not log_ratios or not any_variance:
        return True
    if not any_separated:
        return False
    mean_log_ratio = sum(log_ratios) / len(log_ratios)
    combined_rel = math.sqrt(rel_sq_sum) / len(log_ratios)
    return abs(mean_log_ratio) >= combined_rel


def _format_speed_cell(
    factor: float | None,
    *,
    is_baseline: bool = False,
    bold_fast: bool = False,
    is_regression: bool = False,
    significant: bool = True,
    cv_pct: float | None = None,
) -> str:
    if is_baseline:
        return "1.00x"
    if factor is None:
        return "-"
    cv_suffix = f" (±{cv_pct:.0f}%)" if cv_pct is not None and cv_pct > 0 else ""
    if is_regression:
        return f"❌ **{factor:.2f}x** (REGR){cv_suffix}"
    if not significant:
        return f"{factor:.2f}x{cv_suffix}"
    rounded = round(factor, 2)
    if rounded >= _FAST_THRESHOLD:
        if bold_fast or rounded >= _BOLD_FAST_THRESHOLD:
            return f"✅ **{factor:.2f}x**{cv_suffix}"
        return f"✅ {factor:.2f}x{cv_suffix}"
    if rounded <= _SLOW_THRESHOLD:
        return f"❌ {factor:.2f}x{cv_suffix}"
    return f"{factor:.2f}x{cv_suffix}"


def _format_scaling_cell(speedup: float | None, threads: int) -> str:
    if speedup is None:
        return "-"
    good_threshold = max(1.5, 0.75 * threads)
    rounded = round(speedup, 2)
    if rounded >= good_threshold:
        return f"✅ **{speedup:.2f}x**"
    if rounded < 1.0:
        return f"❌ {speedup:.2f}x"
    return f"{speedup:.2f}x"


def _python_version_tag(meta: dict[str, Any]) -> str | None:
    py_ver = meta.get("python_version")
    if not py_ver or str(py_ver) == "-":
        return None
    ver = str(py_ver)
    if meta.get("py_gil_disabled_build") and not ver.endswith("t"):
        ver += "t"
    return ver


def _format_python_label(meta: dict[str, Any]) -> str:
    tag = _python_version_tag(meta)
    if tag is None:
        return "-"
    if meta.get("py_gil_disabled_build"):
        if meta.get("gil_enabled_runtime", True):
            return f"`{tag}` (GIL on)"
        if meta.get("python_gil_env") == "0" or meta.get("forced_nogil"):
            return f"`{tag}` (`PYTHON_GIL=0`)"
    return f"`{tag}`"


def _format_variant_header(
    label: str, meta: dict[str, Any], *, is_baseline: bool = False
) -> str:
    tag = _python_version_tag(meta)
    if tag and is_baseline:
        return f"`{label}` (`{tag}`, base)"
    if tag:
        return f"`{label}` (`{tag}`)"
    if is_baseline:
        return f"`{label}` (base)"
    return f"`{label}`"


def _extract_stack_version(versions: dict[str, Any], display_name: str) -> str | None:
    """Resolve a stack library version from either new or legacy metadata keys."""
    if display_name == "GEOS":
        raw = versions.get("geos") or versions.get("shapely")
        if raw and ("geos" in versions or "CAPI" in str(raw)):
            return str(raw).split("-")[0]
        return None
    if display_name == "PROJ":
        raw = versions.get("proj") or versions.get("pyproj")
        return str(raw) if raw else None
    if display_name == "GDAL":
        raw = versions.get("gdal") or versions.get("osgeo.gdal")
        return str(raw) if raw else None
    if display_name == "Shapely":
        raw = versions.get("shapely")
        if raw and "CAPI" not in str(raw):
            return str(raw)
        return None
    if display_name == "PyProj":
        if "proj" in versions:
            raw = versions.get("pyproj")
            return str(raw) if raw else None
        return None
    key_map = {
        "PyArrow": "pyarrow",
        "GeoPandas": "geopandas",
        "Pyogrio": "pyogrio",
        "Pandas": "pandas",
        "NumPy": "numpy",
        "GeoArrow": "geoarrow.pyarrow",
    }
    raw = versions.get(key_map[display_name])
    return str(raw) if raw else None


def _format_stack_line(
    reports: Sequence[tuple[str, dict[str, Any]]],
) -> str | None:
    display_names = (
        "GEOS",
        "PROJ",
        "GDAL",
        "PyArrow",
        "GeoPandas",
        "Shapely",
        "PyProj",
        "Pyogrio",
        "Pandas",
        "NumPy",
        "GeoArrow",
    )
    per_lib: list[tuple[str, dict[str, str]]] = []
    for display_name in display_names:
        vals: dict[str, str] = {}
        for label, rep in reports:
            versions = rep.get("metadata", {}).get("versions", {})
            val = _extract_stack_version(versions, display_name)
            if val and val not in {"-", "unavailable"}:
                vals[label] = val
        if vals:
            per_lib.append((display_name, vals))

    if not per_lib:
        return None

    shared_parts: list[str] = []
    varying_libs: list[tuple[str, dict[str, str]]] = []
    for display_name, vals in per_lib:
        unique = set(vals.values())
        if len(unique) == 1:
            shared_parts.append(f"{display_name} `{next(iter(unique))}`")
        else:
            varying_libs.append((display_name, vals))

    parts = list(shared_parts)
    if varying_libs:
        groups: dict[tuple[tuple[str, str], ...], list[str]] = {}
        for label, _ in reports:
            sig = tuple(
                (name, vals[label]) for name, vals in varying_libs if label in vals
            )
            if sig:
                groups.setdefault(sig, []).append(label)
        for sig, group_labels in groups.items():
            lbl_str = "/".join(f"`{lbl}`" for lbl in group_labels)
            ver_str = ", ".join(f"{name} `{val}`" for name, val in sig)
            parts.append(f"{lbl_str}: {ver_str}")

    return "> **Stack:** " + " · ".join(parts)


def format_benchmarks_doc(
    reports: Sequence[tuple[str, dict[str, Any]]],
    *,
    regression_threshold: float | None = None,
    generated_date: str | None = None,
) -> str:
    """Render a fair, concise Markdown benchmark report (e.g. ``BENCHMARKS.md``)."""
    if len(reports) < 2:
        raise ValueError("format_benchmarks_doc requires at least 2 reports")

    first_meta = reports[0][1].get("metadata", {})
    now_utc = generated_date or datetime.now(tz=UTC).strftime("%Y-%m-%d")
    machine = first_meta.get("machine", "unknown")
    cpus = first_meta.get("cpu_count", "?")
    threads = first_meta.get("threads", "?")
    rounds = first_meta.get("rounds", "?")
    passes = int(first_meta.get("passes", 1) or 1)
    scale = first_meta.get("scale", 1.0)
    threads_int = int(threads) if isinstance(threads, int) else 4

    base_label = reports[0][0]
    maps = [
        (label, {b["name"]: b for b in rep["benchmarks"]}) for label, rep in reports
    ]
    base_map = maps[0][1]
    bench_items = reports[0][1]["benchmarks"]
    st_items = [b for b in bench_items if int(b.get("threads", 1)) == 1]
    mt_items = [
        b
        for b in bench_items
        if int(b.get("threads", 1)) > 1 and not _PROC_SUFFIX_RE.search(str(b["name"]))
    ]
    gil_mt_items = [
        b for b in mt_items if b.get("category") in {"python_cpu", "geos_python"}
    ]

    metric_groups: list[tuple[str, list[dict[str, Any]], bool]] = []
    if st_items:
        metric_groups.append(("1-Thread Parity", st_items, False))
    if mt_items:
        metric_groups.append(
            (f"Multi-Thread (`{threads}t` vs best base)", mt_items, True)
        )
    if gil_mt_items:
        metric_groups.append(
            (f"GIL-Sensitive (`{threads}t` vs best base)", gil_mt_items, True)
        )
    if not metric_groups:
        metric_groups.append(("Summary", bench_items, False))

    base_py = _python_version_tag(first_meta)
    vs_label = (
        f"`{base_label}` (`{base_py}`, `1.00x`)"
        if base_py
        else f"`{base_label}` (`1.00x`)"
    )
    sample_desc = (
        f"`{rounds}` samples (`{passes}` interleaved passes)"
        if passes > 1
        else f"`{rounds}` rounds"
    )
    group_headers = [g_label for g_label, _, _ in metric_groups]
    lines: list[str] = [
        "# Here Be Dragons — Benchmarks",
        "",
        (
            f"`{machine}` · `{cpus}` CPUs · `{threads}` threads · "
            f"{sample_desc} · scale `{scale}` · `{now_utc}` (UTC)"
        ),
        "",
        (
            f"Category-weighted geomean vs {vs_label}; higher is better. "
            f"Multi-thread scores compare `{threads}t` against `{base_label}`'s fastest "
            "single-process time `min(1t, Nt)`. "
            "✅ faster (≥ 1.05x) · ❌ slower (≤ 0.95x)"
        ),
        "",
        "## Summary",
        "",
        "| Variant | Python | " + " | ".join(group_headers) + " |",
        "| :--- | :--- | " + " | ".join(["---:"] * len(group_headers)) + " |",
    ]

    for orig_idx, (label, rep) in enumerate(reports):
        py_lbl = _format_python_label(rep.get("metadata", {}))
        variant_cell = f"`{label}` *(base)*" if orig_idx == 0 else f"`{label}`"
        rmap = maps[orig_idx][1]
        speed_cells = [
            _format_speed_cell(
                _category_geomean_speedup(
                    base_map, rmap, g_items, use_best_base=use_best
                ),
                is_baseline=(orig_idx == 0),
                bold_fast=True,
                significant=(
                    True
                    if orig_idx == 0
                    else _group_is_statistically_separated(
                        base_map, rmap, g_items, use_best_base=use_best
                    )
                ),
            )
            for _g_label, g_items, use_best in metric_groups
        ]
        lines.append(f"| {variant_cell} | {py_lbl} | " + " | ".join(speed_cells) + " |")

    gil_warnings: list[str] = []
    for label, rep in reports:
        mods = rep.get("metadata", {}).get("gil_reenabled_by") or []
        if mods:
            gil_warnings.append(f"`{label}`: {', '.join(f'`{m}`' for m in mods)}")
    if gil_warnings:
        lines.extend(
            [
                "",
                "> [!WARNING] GIL re-enabled on import without `PYTHON_GIL=0`: "
                + "; ".join(gil_warnings),
            ]
        )

    stack_line = _format_stack_line(reports)
    if stack_line is not None:
        lines.extend(["", stack_line])

    scaling_items = [b for b in bench_items if b.get("speedup") is not None]
    if scaling_items:
        scaling_headers = [
            _format_variant_header(lbl, rep.get("metadata", {})) for lbl, rep in reports
        ]
        lines.extend(
            [
                "",
                f"## Multi-Thread Scaling (`1t` → `{threads}t`)",
                "",
                "| Workload | " + " | ".join(scaling_headers) + " |",
                "| :--- | " + " | ".join(["---:"] * len(reports)) + " |",
            ]
        )
        for item in scaling_items:
            name = str(item["name"])
            if _PROC_SUFFIX_RE.search(name):
                base = _PROC_SUFFIX_RE.sub("", name)
                workload = f"{base} ({item['threads']}p proc)"
            else:
                workload = name.rsplit("_", 1)[0]
            cells = [
                _format_scaling_cell(
                    rmap[name].get("speedup") if name in rmap else None,
                    threads_int,
                )
                for _lbl, rmap in maps
            ]
            lines.append(f"| `{workload}` | " + " | ".join(cells) + " |")

    breakdown_headers = [
        _format_variant_header(
            base_label, reports[0][1].get("metadata", {}), is_baseline=True
        )
    ] + [
        _format_variant_header(lbl, rep.get("metadata", {})) for lbl, rep in reports[1:]
    ]
    lines.extend(
        [
            "",
            "## Benchmark Breakdown",
            "",
            "| Benchmark | Description | " + " | ".join(breakdown_headers) + " |",
            "| :--- | :--- | " + " | ".join(["---:"] * len(reports)) + " |",
        ]
    )

    for b_item in bench_items:
        name = b_item["name"]
        b_ms = float(b_item["median_ms"])
        b_cv = float(b_item.get("cv_pct", 0.0) or 0.0)
        b_cell = f"{b_ms:.1f} ms (±{b_cv:.0f}%)" if b_cv > 0 else f"{b_ms:.1f} ms"
        cells = [b_cell]
        for _label, rmap in maps[1:]:
            c_item = rmap.get(name)
            if c_item is None:
                cells.append("-")
                continue
            c_ms = float(c_item["median_ms"])
            delta_pct = ((c_ms - b_ms) / b_ms) if b_ms > 0 else 0.0
            factor = (b_ms / c_ms) if (b_ms > 0 and c_ms > 0) else 1.0
            is_regr = (
                regression_threshold is not None and delta_pct > regression_threshold
            )
            significant = _is_statistically_separated(b_item, c_item)
            c_cv = float(c_item.get("cv_pct", 0.0) or 0.0)
            cells.append(
                _format_speed_cell(
                    factor,
                    is_regression=is_regr,
                    significant=significant,
                    cv_pct=c_cv if c_cv > 0 else None,
                )
            )
        lines.append(
            f"| `{name}` | {_benchmark_description(b_item)} | "
            + " | ".join(cells)
            + " |"
        )

    lines.extend(["", "Reproduce locally: `pixi run bench-doc`", ""])
    return "\n".join(lines)


def docker_benchmark_command(
    image: str,
    *,
    rounds: int = 5,
    threads: int | None = None,
    scale: float = 1.0,
    only: Sequence[str] | None = None,
    force_nogil: bool = False,
    gil_env: str | None = None,
    cpus: float | None = None,
) -> list[str]:
    if cpus is not None and cpus <= 0:
        raise ValueError(f"cpus must be > 0, got {cpus}")
    effective_gil = gil_env if gil_env is not None else ("0" if force_nogil else None)
    cmd = ["docker", "run", "--rm", "-i"]
    if cpus is not None:
        cmd.extend(["--cpus", str(cpus)])
    cmd.extend(
        [
            "--tmpfs",
            "/tmp:rw,size=512m",
            "-e",
            "MPLCONFIGDIR=/tmp/mpl",
            "-e",
            "OMP_NUM_THREADS=1",
            "-e",
            "OPENBLAS_NUM_THREADS=1",
            "-e",
            "MKL_NUM_THREADS=1",
            "-e",
            "GDAL_NUM_THREADS=1",
            "-e",
            "RAYON_NUM_THREADS=1",
        ]
    )
    if effective_gil is not None:
        cmd.extend(["-e", f"PYTHON_GIL={effective_gil}"])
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
    gil_env: str | None = None,
    cpus: float | None = None,
) -> dict[str, Any]:
    effective_gil = gil_env if gil_env is not None else ("0" if force_nogil else None)
    cmd = docker_benchmark_command(
        image,
        rounds=rounds,
        threads=threads,
        scale=scale,
        only=only,
        gil_env=effective_gil,
        cpus=cpus,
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
    report["metadata"]["forced_nogil"] = effective_gil == "0"
    report["metadata"]["gil_env"] = effective_gil
    if cpus is not None:
        report["metadata"]["docker_cpus"] = cpus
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
        help=(
            "Run the 6-column dual-mode matrix (latest, latest-nogil (default), "
            "latest-nogil (GIL=0), next, next-nogil (default), next-nogil (GIL=0))."
        ),
    )
    parser.add_argument(
        "--no-dual-nogil",
        action="store_true",
        help=(
            "In --matrix mode, run only 4 variants instead of comparing both default "
            "(PYTHON_GIL unset) and PYTHON_GIL=0 for *-nogil images."
        ),
    )
    parser.add_argument(
        "--gil-ablation",
        metavar="IMAGE",
        help=(
            "Run an interleaved PYTHON_GIL=1 vs PYTHON_GIL=0 ablation on IMAGE "
            "and print a comparison table."
        ),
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
        help="Compare saved single-image or matrix JSON benchmark reports (first is baseline).",
    )
    parser.add_argument(
        "--regression-threshold",
        type=float,
        default=None,
        help="Fail with exit 1 if any benchmark slows down more than this fraction (e.g. 0.25 = 25%%).",
    )
    parser.add_argument(
        "--gil-mode",
        choices=("auto", "0", "1", "default"),
        default="auto",
        help=(
            "Control PYTHON_GIL inside containers: 'auto' sets PYTHON_GIL=0 for *-nogil "
            "tags (default), '0'/'1' forces that value for all targets, 'default' leaves "
            "PYTHON_GIL unset."
        ),
    )
    parser.add_argument(
        "--force-nogil",
        action="store_true",
        help="Pass PYTHON_GIL=0 explicitly to all target images (alias for --gil-mode 0).",
    )
    parser.add_argument(
        "--no-auto-nogil",
        action="store_true",
        help="Disable automatic PYTHON_GIL=0 detection (alias for --gil-mode default).",
    )
    parser.add_argument(
        "--rounds",
        type=int,
        default=5,
        help="Total timed rounds per benchmark (default: 5).",
    )
    parser.add_argument(
        "--passes",
        type=int,
        default=None,
        help=(
            "Interleaved container passes for multi-image runs (default: 3 for "
            "--matrix/--images/--compare-image, 1 for single --image)."
        ),
    )
    parser.add_argument(
        "--threads",
        type=int,
        default=None,
        help="Worker threads for parallel benchmarks (default: min(4, cpu_count)).",
    )
    parser.add_argument(
        "--cpus",
        type=float,
        default=None,
        help="Optional Docker --cpus quota (e.g. 4) to hard-cap container CPU cores.",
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


def _resolve_gil_env(image: str, args: argparse.Namespace) -> str | None:
    """Resolve the ``PYTHON_GIL`` env value to pass into ``image`` symmetrically."""
    if getattr(args, "force_nogil", False):
        return "0"
    if getattr(args, "no_auto_nogil", False):
        return None
    mode = getattr(args, "gil_mode", "auto")
    if mode == "0":
        return "0"
    if mode == "1":
        return "1"
    if mode == "default":
        return None
    return "0" if is_nogil_image(image) else None


def _is_matrix_report(data: Any) -> bool:
    """Return True if ``data`` looks like a variant-keyed matrix JSON report."""
    return (
        isinstance(data, dict)
        and "benchmarks" not in data
        and len(data) >= 2
        and all(isinstance(v, dict) and "benchmarks" in v for v in data.values())
    )


def _merge_pass_reports(pass_reports: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Merge multiple interleaved pass reports for the same image."""
    if len(pass_reports) == 1:
        return pass_reports[0]

    first = pass_reports[0]
    first_meta = dict(first.get("metadata", {}))
    samples_by_name: dict[str, list[float]] = {}
    template_by_name: dict[str, dict[str, Any]] = {}
    order: list[str] = []

    for rep in pass_reports:
        for item in rep["benchmarks"]:
            name = str(item["name"])
            if name not in template_by_name:
                template_by_name[name] = item
                samples_by_name[name] = []
                order.append(name)
            raw_samples = item.get("samples_ms")
            if isinstance(raw_samples, list) and raw_samples:
                samples_by_name[name].extend(float(s) for s in raw_samples)
            else:
                samples_by_name[name].append(float(item["median_ms"]))

    merged_results: list[BenchResult] = []
    median_by_name: dict[str, float] = {}
    for name in order:
        tmpl = template_by_name[name]
        samples = samples_by_name[name]
        res = _summarize(
            name=name,
            category=str(tmpl.get("category", "")),
            unit=str(tmpl.get("unit", "")),
            work_units=int(tmpl.get("work_units", 0)),
            threads=int(tmpl.get("threads", 1)),
            samples_ms=samples,
            speedup=tmpl.get("speedup"),
            detail=str(tmpl.get("detail", "")),
        )
        merged_results.append(res)
        median_by_name[name] = res.median_ms

    for res in merged_results:
        is_proc = bool(_PROC_SUFFIX_RE.search(res.name))
        if res.threads > 1 and (_THREAD_SUFFIX_RE.search(res.name) or is_proc):
            st_name = _PROC_SUFFIX_RE.sub("_1t", _THREAD_SUFFIX_RE.sub("_1t", res.name))
            st_ms = median_by_name.get(st_name)
            if st_ms is not None and st_ms > 0 and res.median_ms > 0:
                sp = st_ms / res.median_ms
                res.speedup = round(sp, 3)
                if is_proc:
                    res.detail = f"{sp:.2f}x vs 1t (ProcessPool)"
                elif res.detail.endswith("vs 1t"):
                    res.detail = f"{sp:.2f}x vs 1t"

    if merged_results:
        first_meta["rounds"] = merged_results[0].rounds
    first_meta["passes"] = len(pass_reports)
    return {
        "metadata": first_meta,
        "benchmarks": [asdict(r) for r in merged_results],
    }


def _build_matrix_specs(namespace: str, args: argparse.Namespace) -> list[RunSpec]:
    """Build RunSpec entries for ``--matrix`` (6-column dual-mode by default)."""
    use_dual = (
        not getattr(args, "no_dual_nogil", False)
        and not getattr(args, "force_nogil", False)
        and not getattr(args, "no_auto_nogil", False)
        and getattr(args, "gil_mode", "auto") == "auto"
    )
    if use_dual:
        latest_img = f"{namespace}here-be-dragons:latest"
        latest_ng_img = f"{namespace}here-be-dragons:latest-nogil"
        next_img = f"{namespace}here-be-dragons:next"
        next_ng_img = f"{namespace}here-be-dragons:next-nogil"
        return [
            RunSpec("latest", latest_img, None),
            RunSpec("latest-nogil (default)", latest_ng_img, None),
            RunSpec("latest-nogil (GIL=0)", latest_ng_img, "0"),
            RunSpec("next", next_img, None),
            RunSpec("next-nogil (default)", next_ng_img, None),
            RunSpec("next-nogil (GIL=0)", next_ng_img, "0"),
        ]

    specs: list[RunSpec] = []
    for variant in DEFAULT_MATRIX_VARIANTS:
        image = f"{namespace}here-be-dragons:{variant}"
        specs.append(RunSpec(variant, image, _resolve_gil_env(image, args)))
    return specs


def _run_interleaved_specs(
    specs: Sequence[RunSpec],
    *,
    args: argparse.Namespace,
    selected: Sequence[str] | None,
) -> list[tuple[str, dict[str, Any]]]:
    """Run ``specs`` across rotated interleaved passes to minimize thermal/host drift."""
    passes = args.passes if args.passes is not None else (3 if len(specs) > 1 else 1)
    if passes < 1:
        raise ValueError(f"--passes must be >= 1, got {passes}")

    rounds_per_pass = max(1, math.ceil(args.rounds / passes))
    per_spec: dict[int, list[dict[str, Any]]] = {i: [] for i in range(len(specs))}
    n_specs = len(specs)

    for pass_idx in range(passes):
        order = [(i + pass_idx) % n_specs for i in range(n_specs)]
        for spec_idx in order:
            spec = specs[spec_idx]
            pass_label = f" (pass {pass_idx + 1}/{passes})" if passes > 1 else ""
            print(
                f"Running benchmark on {spec.label} [{spec.image}] "
                f"(PYTHON_GIL={spec.gil_env if spec.gil_env is not None else 'default'})"
                f"{pass_label}...",
                file=sys.stderr,
            )
            rep = run_in_docker(
                spec.image,
                rounds=rounds_per_pass,
                threads=args.threads,
                scale=args.scale,
                only=selected,
                gil_env=spec.gil_env,
                cpus=args.cpus,
            )
            per_spec[spec_idx].append(rep)

    return [(specs[i].label, _merge_pass_reports(per_spec[i])) for i in range(n_specs)]


def _run_interleaved_images(
    images: Sequence[str],
    *,
    args: argparse.Namespace,
    selected: Sequence[str] | None,
) -> list[tuple[str, dict[str, Any]]]:
    """Run ``images`` across rotated interleaved passes to minimize thermal/host drift."""
    specs = [
        RunSpec(short_image_label(img), img, _resolve_gil_env(img, args))
        for img in images
    ]
    return _run_interleaved_specs(specs, args=args, selected=selected)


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
        raw_loaded = [
            (Path(p).stem, json.loads(Path(p).read_text(encoding="utf-8")))
            for p in args.compare
        ]
        matrix_flags = [_is_matrix_report(data) for _, data in raw_loaded]

        if len(raw_loaded) == 1 and matrix_flags[0]:
            items = list(raw_loaded[0][1].items())
            table, regressions = compare_matrix(
                items,
                regression_threshold=args.regression_threshold,
                markdown=args.markdown,
            )
            print(table)
            _write_summary(args.summary_file, table)
            if args.markdown_report is not None:
                args.markdown_report.parent.mkdir(parents=True, exist_ok=True)
                args.markdown_report.write_text(
                    format_benchmarks_doc(
                        items, regression_threshold=args.regression_threshold
                    ),
                    encoding="utf-8",
                )
            if regressions:
                print("\nRegressions detected:", file=sys.stderr)
                for item in regressions:
                    print(f"  - {item}", file=sys.stderr)
                return 1
            return 0

        if len(raw_loaded) == 2 and all(matrix_flags):
            base_matrix = raw_loaded[0][1]
            cand_matrix = raw_loaded[1][1]
            shared_variants = [v for v in base_matrix if v in cand_matrix]
            sections: list[str] = []
            all_regressions: list[str] = []
            for variant in shared_variants:
                sec_table, sec_regs = compare_reports(
                    base_matrix[variant],
                    cand_matrix[variant],
                    regression_threshold=args.regression_threshold,
                    markdown=args.markdown,
                )
                header = f"### `{variant}`" if args.markdown else f"=== {variant} ==="
                sections.append(f"{header}\n{sec_table}")
                all_regressions.extend(f"{variant}/{r}" for r in sec_regs)
            output_text = "\n\n".join(sections)
            print(output_text)
            _write_summary(args.summary_file, output_text)
            if all_regressions:
                print("\nRegressions detected:", file=sys.stderr)
                for item in all_regressions:
                    print(f"  - {item}", file=sys.stderr)
                return 1
            return 0

        if any(matrix_flags):
            print(
                "ERROR: --compare expects either 1 matrix JSON, 2 matrix JSONs, "
                "or 2+ single-image JSON reports (cannot mix formats)",
                file=sys.stderr,
            )
            return 2

        if len(raw_loaded) < 2:
            print("ERROR: --compare requires at least 2 JSON files", file=sys.stderr)
            return 2

        loaded: list[tuple[str, dict[str, Any]]] = []
        for stem, rep in raw_loaded:
            label = short_image_label(rep.get("metadata", {}).get("image", stem))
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

    if args.gil_ablation:
        img = args.gil_ablation
        img_lbl = short_image_label(img)
        ablation_specs = [
            RunSpec(f"{img_lbl} (GIL=1)", img, "1"),
            RunSpec(f"{img_lbl} (GIL=0)", img, "0"),
        ]
        collected = _run_interleaved_specs(ablation_specs, args=args, selected=selected)
        collected[0][1]["metadata"]["image"] = ablation_specs[0].label
        collected[1][1]["metadata"]["image"] = ablation_specs[1].label
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(
                json.dumps(dict(collected), indent=2) + "\n", encoding="utf-8"
            )
        table, regressions = compare_reports(
            collected[0][1],
            collected[1][1],
            regression_threshold=args.regression_threshold,
            markdown=args.markdown,
        )
        print(json.dumps(dict(collected), indent=2) if args.json else table)
        _write_summary(
            args.summary_file,
            f"\n## PYTHON_GIL=1 vs PYTHON_GIL=0 Ablation (`{img_lbl}`)\n\n{table}",
        )
        return 1 if regressions else 0

    matrix_specs: list[RunSpec] = []
    if args.matrix:
        matrix_specs = _build_matrix_specs(args.namespace, args)
    elif args.images:
        matrix_specs = [
            RunSpec(short_image_label(img), img, _resolve_gil_env(img, args))
            for img in args.images
        ]

    if matrix_specs:
        collected = _run_interleaved_specs(matrix_specs, args=args, selected=selected)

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
        if args.compare_image:
            collected = _run_interleaved_images(
                [args.image, args.compare_image], args=args, selected=selected
            )
            table, regressions = compare_reports(
                collected[0][1],
                collected[1][1],
                regression_threshold=args.regression_threshold,
                markdown=args.markdown,
            )
            print(table)
            _write_summary(args.summary_file, table)
            return 1 if regressions else 0

        report = run_in_docker(
            args.image,
            rounds=args.rounds,
            threads=args.threads,
            scale=args.scale,
            only=selected,
            gil_env=_resolve_gil_env(args.image, args),
            cpus=args.cpus,
        )
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(
                json.dumps(report, indent=2) + "\n", encoding="utf-8"
            )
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
