# syntax=docker/dockerfile:1
ARG UBUNTU_TAG=rolling
ARG DEPS_IMAGE_TAG=deps-latest
ARG NAMESPACE=localhost/

# ============================================================================
# STAGE 1: build-python (independent of GDAL/Arrow C++; installs to /opt/python)
# ============================================================================

FROM ubuntu:${UBUNTU_TAG} AS build-python

SHELL ["/bin/bash", "-euo", "pipefail", "-c"]

ENV HOME=/root \
    DEBIAN_FRONTEND=noninteractive
WORKDIR $HOME

RUN rm -f /etc/apt/apt.conf.d/docker-clean && \
    echo 'Binary::apt::APT::Keep-Downloaded-Packages "true";' > /etc/apt/apt.conf.d/keep-cache

RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt,sharing=locked \
    apt-get update && \
    apt-get install -y --no-install-recommends \
        build-essential \
        ca-certificates \
        git \
        libbz2-dev \
        libexpat1-dev \
        libffi-dev \
        libgdbm-compat-dev \
        libgdbm-dev \
        liblzma-dev \
        libncurses-dev \
        libreadline-dev \
        libsqlite3-dev \
        libssl-dev \
        libzstd-dev \
        pkg-config \
        uuid-dev \
        zlib1g-dev

ARG PARALLEL=4
ARG PYTHON_VER
ARG GIL=1

# Flags: --enable-optimizations (PGO), --with-lto (Link-Time Optimization),
# plus --disable-gil --with-mimalloc for free-threaded variants (GIL=0).
# Installed under /opt/python so final runtime layers never duplicate /usr/local
# C++ libraries from :base or :deps-*.
RUN git clone --depth 1 --branch "${PYTHON_VER}" --single-branch https://github.com/python/cpython && \
    cd "${HOME}/cpython" && \
    ./configure \
        --prefix=/opt/python \
        --enable-optimizations \
        --with-lto \
        $([ "${GIL}" = "0" ] && echo "--disable-gil --with-mimalloc") \
        --enable-loadable-sqlite-modules && \
    make -j "${PARALLEL}" && \
    make install && \
    if [ ! -e /opt/python/bin/python3 ]; then \
        for f in /opt/python/bin/python3.*t; do \
            [ -e "$f" ] && ln -sf "$f" /opt/python/bin/python3 && break; \
        done; \
    fi && \
    if [ ! -e /opt/python/bin/python3-config ]; then \
        for f in /opt/python/bin/python3.*t-config; do \
            [ -e "$f" ] && ln -sf "$f" /opt/python/bin/python3-config && break; \
        done; \
    fi && \
    ln -sf /opt/python/bin/python3 /opt/python/bin/python && \
    if [ ! -e /opt/python/bin/pip3 ]; then \
        for f in /opt/python/bin/pip3.*; do \
            [ -e "$f" ] && ln -sf "$f" /opt/python/bin/pip3 && break; \
        done; \
    fi && \
    ln -sf /opt/python/bin/pip3 /opt/python/bin/pip && \
    find /opt/python/bin -maxdepth 1 -name 'python3.*[0-9t]' -type f -exec strip --strip-all {} + && \
    find /opt/python/lib -name '*.so*' -type f -exec strip --strip-unneeded {} + && \
    cd / && \
    rm -rf "${HOME}/cpython" "${HOME}/.cache"

ENV PATH="/opt/python/bin:${PATH}"

RUN --mount=type=cache,target=/root/.cache/pip \
    pip3 install --root-user-action ignore uv && \
    strip --strip-all /opt/python/bin/uv 2>/dev/null || true

# Auto-derive CPython's exact Ubuntu runtime packages (usrmerge-safe) so both
# build-bindings and runtime have every stdlib .so dependency (e.g. libffi,
# libreadline, libgdbm, libncursesw, libbz2, liblzma, libzstd, libuuid).
RUN { \
        find /opt/python/lib -name '*.so*' -type f; \
        find /opt/python/bin -type f -executable; \
    } | while IFS= read -r bin; do \
        ldd "$bin" 2>/dev/null || true; \
    done | awk '/=> \// && $3 !~ /^(\/usr\/local|\/opt\/python)\// {print $3}' | sort -u | while IFS= read -r lib; do \
        real="$(realpath "$lib")"; \
        pkg=""; \
        for candidate in "$lib" "$real" "/usr${lib}" "${lib#/usr}" "/usr${real}" "${real#/usr}"; do \
            if out="$(dpkg-query -S "$candidate" 2>/dev/null)"; then \
                pkg="$(awk '!/^diversion / {sub(/:.*/, ""); print; exit}' <<<"$out")"; \
                if [ -n "$pkg" ]; then break; fi; \
            fi; \
        done; \
        if [ -z "$pkg" ]; then \
            echo "ERROR: Could not resolve Debian package for shared library: $lib ($real)" >&2; \
            exit 1; \
        fi; \
        echo "$pkg"; \
    done | sort -u > /tmp/cpython-runtime-deps.txt && \
    echo "Resolved CPython runtime packages:" && \
    cat /tmp/cpython-runtime-deps.txt

# ============================================================================
# STAGE 2: build-bindings (compile Python extensions against :deps-*)
# ============================================================================

FROM ${NAMESPACE}here-be-dragons:${DEPS_IMAGE_TAG} AS build-bindings

SHELL ["/bin/bash", "-euo", "pipefail", "-c"]

ENV HOME=/root \
    DEBIAN_FRONTEND=noninteractive \
    PATH="/opt/python/bin:${PATH}" \
    UV_PYTHON=/opt/python/bin/python3 \
    GDAL_DATA=/usr/local/share/gdal \
    ARROW_HOME=/usr/local \
    CMAKE_PREFIX_PATH=/usr/local
WORKDIR $HOME

COPY --from=build-python /opt/python /opt/python
COPY --from=build-python /tmp/cpython-runtime-deps.txt /tmp/cpython-runtime-deps.txt

RUN rm -f /etc/apt/apt.conf.d/docker-clean && \
    echo 'Binary::apt::APT::Keep-Downloaded-Packages "true";' > /etc/apt/apt.conf.d/keep-cache

RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt,sharing=locked \
    apt-get update && \
    apt-get install -y --no-install-recommends \
        build-essential \
        cmake \
        gfortran \
        libblas-dev \
        liblapack-dev \
        libopenblas-dev \
        libpq-dev \
        libsqlite3-dev \
        ninja-build \
        pkg-config \
        rustup \
        swig \
        $(cat /tmp/cpython-runtime-deps.txt) && \
    rm -f /tmp/cpython-runtime-deps.txt

RUN ldconfig && rustup default stable

# Core Python tooling, NumPy (with OpenBLAS present), pyproj, and shapely
RUN --mount=type=cache,target=/root/.cache/uv \
    uv pip install --system --upgrade pip && \
    uv pip install --system certifi cython numpy setuptools wheel && \
    uv pip install --system pyproj shapely --no-binary pyproj,shapely && \
    python3 -c "import numpy, pyproj, shapely"

# Standalone GDAL SWIG Python bindings against pre-installed /usr/local/lib/libgdal.so
ARG GDAL_VER
ARG PARALLEL=4
RUN --mount=type=cache,target=/root/.cache/uv \
    git clone --depth 1 --branch "${GDAL_VER}" --single-branch https://github.com/OSGeo/gdal && \
    cmake -S gdal -B gdal/build -G Ninja \
        -DCMAKE_BUILD_TYPE=Release \
        -DBUILD_PYTHON_BINDINGS=ON \
        -DPython_EXECUTABLE=/opt/python/bin/python3 \
        -DBUILD_TESTING=OFF && \
    cmake --build gdal/build --target python_generated_files -j "${PARALLEL}" && \
    printf '[build_ext]\ngdal_config = /usr/local/bin/gdal-config\n' > gdal/build/swig/python/setup.cfg && \
    GDAL_CONFIG=/usr/local/bin/gdal-config \
        uv pip install --system --no-build-isolation ./gdal/build/swig/python && \
    rm -rf "${HOME}/gdal" && \
    python3 -c "from osgeo import gdal, gdal_array, ogr, osr; print('GDAL Python:', gdal.__version__)"

# Standalone PyArrow against pre-installed /usr/local Arrow C++ + Parquet + Dataset
ARG ARROW_VER
RUN --mount=type=cache,target=/root/.cache/uv \
    git clone --depth 1 --branch "${ARROW_VER}" --single-branch https://github.com/apache/arrow && \
    uv pip install --system -r arrow/python/requirements-build.txt && \
    PYARROW_BUNDLE_ARROW_CPP=0 \
    PYARROW_WITH_PARQUET=1 \
    PYARROW_WITH_DATASET=1 \
    PYARROW_WITH_COMPUTE=1 \
    PYARROW_PARALLEL="${PARALLEL}" \
        uv pip install --system --no-build-isolation ./arrow/python && \
    rm -rf "${HOME}/arrow" && \
    python3 -c "import pyarrow, pyarrow.parquet, pyarrow.dataset; print('PyArrow:', pyarrow.__version__, 'C++:', pyarrow.cpp_version)"

# Free-threaded Python (cp3*t) builds native ABI extensions instead of abi3.
ARG GIL=1
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=cache,target=/root/.cargo/registry \
    --mount=type=cache,target=/root/.cargo/git \
    if [ "${GIL}" = "0" ]; then \
        uv pip install --system geoarrow-pyarrow --no-binary geoarrow-pyarrow; \
    else \
        PYO3_USE_ABI3_FORWARD_COMPATIBILITY=1 \
            uv pip install --system geoarrow-pyarrow --no-binary geoarrow-pyarrow; \
    fi && \
    python3 -c "import geoarrow.pyarrow"

# ============================================================================
# STAGE 3: install-gis (GIS Python ecosystem, marimo, lonboard, cleanup)
# ============================================================================

FROM build-bindings AS install-gis

ARG GIL=1

# Core GIS stack (compile native-extension packages pandas/pyogrio against our
# GDAL/Arrow/NumPy; allow wheels for pure-Python geopandas/packaging)
RUN --mount=type=cache,target=/root/.cache/uv \
    uv pip install --system geopandas packaging pandas pyogrio --no-binary pandas,pyogrio

# Optional extras: warn if not possible (next / nogil may lack wheels or sdists).
# Only force --no-binary on packages with native C/C++/Cython extensions.
RUN --mount=type=cache,target=/root/.cache/uv \
    uv pip install --system geojson || echo "WARNING: geojson did not install"
RUN --mount=type=cache,target=/root/.cache/uv \
    uv pip install --system fiona --no-binary fiona || echo "WARNING: fiona did not build"
RUN --mount=type=cache,target=/root/.cache/uv \
    uv pip install --system geoalchemy2 || echo "WARNING: geoalchemy2 did not install"
RUN --mount=type=cache,target=/root/.cache/uv \
    uv pip install --system geopy || echo "WARNING: geopy did not install"
RUN --mount=type=cache,target=/root/.cache/uv \
    uv pip install --system --only-binary scipy,scikit-learn mapclassify || echo "WARNING: mapclassify did not install"
RUN --mount=type=cache,target=/root/.cache/uv \
    uv pip install --system matplotlib --no-binary matplotlib || echo "WARNING: matplotlib did not build"
RUN --mount=type=cache,target=/root/.cache/uv \
    uv pip install --system psycopg || echo "WARNING: psycopg did not install"
RUN --mount=type=cache,target=/root/.cache/uv \
    uv pip install --system psycopg2 --no-binary psycopg2 || echo "WARNING: psycopg2 did not build"

ARG MARIMO_VER
# Require prebuilt wheels for heavy optional data engines (duckdb/polars/vegafusion)
# so nogil/next variants fall back cleanly to marimo + lonboard instead of compiling
# multi-GB Rust/C++ engines from source.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=cache,target=/root/.cargo/registry \
    --mount=type=cache,target=/root/.cargo/git \
    HEAVY_WHEELS="--only-binary duckdb,polars-runtime-32,polars-runtime-64,vegafusion"; \
    if [ "${GIL}" = "0" ]; then \
        uv pip install --system ${HEAVY_WHEELS} "marimo[recommended]==${MARIMO_VER}" lonboard || \
        uv pip install --system "marimo==${MARIMO_VER}" lonboard; \
    else \
        PYO3_USE_ABI3_FORWARD_COMPATIBILITY=1 \
            uv pip install --system ${HEAVY_WHEELS} "marimo[recommended]==${MARIMO_VER}" lonboard || \
        PYO3_USE_ABI3_FORWARD_COMPATIBILITY=1 \
            uv pip install --system "marimo==${MARIMO_VER}" lonboard; \
    fi

# Pre-compile bytecode safely (compileall avoids ARG_MAX) and strip build/test artifacts
RUN python3 -m compileall -q /opt/python/lib/python*/site-packages || true && \
    find /opt/python/lib/python*/site-packages -type d -name "tests" -exec rm -rf {} + 2>/dev/null || true && \
    find /opt/python/lib/python*/site-packages -name "*.so*" -type f -exec strip --strip-unneeded {} + 2>/dev/null || true && \
    find /opt/python/lib/python*/site-packages -name "*.so.debug" -delete && \
    find /opt/python/lib/python*/site-packages \( -name "conftest.py" -o -name "pytest.ini" -o -name "setup.cfg" \) -type f -delete && \
    find /opt/python/lib/python*/site-packages \( -name "*.c" -o -name "*.cpp" \) -type f -delete && \
    find /opt/python/lib -name "*.a" -type f -delete

# Auto-derive the exact Ubuntu runtime packages needed by /opt/python (usrmerge-safe)
RUN { \
        find /opt/python/lib -name '*.so*' -type f; \
        find /opt/python/bin -type f -executable; \
    } | while IFS= read -r bin; do \
        ldd "$bin" 2>/dev/null || true; \
    done | awk '/=> \// && $3 !~ /^(\/usr\/local|\/opt\/python)\// {print $3}' | sort -u | while IFS= read -r lib; do \
        real="$(realpath "$lib")"; \
        pkg=""; \
        for candidate in "$lib" "$real" "/usr${lib}" "${lib#/usr}" "/usr${real}" "${real#/usr}"; do \
            if out="$(dpkg-query -S "$candidate" 2>/dev/null)"; then \
                pkg="$(awk '!/^diversion / {sub(/:.*/, ""); print; exit}' <<<"$out")"; \
                if [ -n "$pkg" ]; then break; fi; \
            fi; \
        done; \
        if [ -z "$pkg" ]; then \
            echo "ERROR: Could not resolve Debian package for shared library: $lib ($real)" >&2; \
            exit 1; \
        fi; \
        echo "$pkg"; \
    done | sort -u > /tmp/python-runtime-deps.txt && \
    echo "Resolved Python/GIS runtime packages:" && \
    cat /tmp/python-runtime-deps.txt

# ============================================================================
# STAGE 4: runtime (clean user-facing image on top of :deps-*, zero /usr/local duplication)
# ============================================================================

FROM ${NAMESPACE}here-be-dragons:${DEPS_IMAGE_TAG} AS runtime

SHELL ["/bin/bash", "-euo", "pipefail", "-c"]

ARG GIL=1

ENV DEBIAN_FRONTEND=noninteractive \
    GDAL_DATA=/usr/local/share/gdal \
    PATH="/opt/python/bin:${PATH}"

COPY --from=install-gis /tmp/python-runtime-deps.txt /tmp/python-runtime-deps.txt

RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        $(cat /tmp/python-runtime-deps.txt) && \
    rm -rf /var/lib/apt/lists/* /tmp/python-runtime-deps.txt

COPY --from=install-gis /opt/python /opt/python

RUN ln -sf /opt/python/bin/python3 /usr/local/bin/python && \
    ln -sf /opt/python/bin/python3 /usr/local/bin/python3 && \
    ln -sf /opt/python/bin/pip3 /usr/local/bin/pip && \
    ln -sf /opt/python/bin/pip3 /usr/local/bin/pip3 && \
    ldconfig && \
    python --version && \
    pip --version

# Verify shared library linkage across /usr/local and /opt/python, core imports, and GIL flag
RUN missing="$({ \
        find /usr/local/lib /opt/python/lib -name '*.so*' -type f; \
        find /usr/local/bin /opt/python/bin -type f -executable; \
    } | while IFS= read -r bin; do \
        ldd "$bin" 2>/dev/null || true; \
    done | grep 'not found' || true)" && \
    if [ -n "$missing" ]; then \
        echo "ERROR: Missing shared libraries:" >&2; \
        echo "$missing" >&2; \
        exit 1; \
    fi && \
    python -c "import pyproj, shapely, pyarrow, pyarrow.parquet, pyarrow.dataset, geoarrow.pyarrow, geopandas, pyogrio, marimo, lonboard" && \
    python -c "from osgeo import gdal, ogr, osr" && \
    python -c "import sysconfig; gil_disabled = bool(sysconfig.get_config_var('Py_GIL_DISABLED')); expected = ('${GIL}' == '0'); raise SystemExit(0 if gil_disabled == expected else 1)"

# Set up userspace
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/home/ubuntu
WORKDIR /home/ubuntu
RUN mkdir -p /home/ubuntu && chown -R 1000:1000 /home/ubuntu
COPY --chown=1000:1000 here-be-dragons.py .
EXPOSE 8080
USER 1000

# Install Pixi package manager (install.sh already installs the latest release)
RUN curl -fsSL https://pixi.sh/install.sh | sh
ENV PATH="/home/ubuntu/.pixi/bin:${PATH}"

# Set up uv venv with access to /opt/python site-packages
RUN uv venv --python /opt/python/bin/python3 --system-site-packages
ENV PATH="/home/ubuntu/.venv/bin:${PATH}"

CMD ["python", "-m", "marimo", "edit", "--no-sandbox", "here-be-dragons.py", "--host", "0.0.0.0", "--port", "8080"]
