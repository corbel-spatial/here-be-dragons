# syntax=docker/dockerfile:1

# ============================================================================
# STAGE 1: build-python
# ============================================================================

ARG BASE_IMAGE_TAG=base
ARG NAMESPACE=localhost/

FROM ${NAMESPACE}here-be-dragons:${BASE_IMAGE_TAG} AS build-python

ARG PARALLEL
ARG PYTHON_VER
ARG GIL=1

ENV HOME=/root \
    DEBIAN_FRONTEND=noninteractive
WORKDIR $HOME

RUN apt update && \
    apt install -y --no-install-recommends \
        autoconf \
        automake \
        build-essential \
        cmake \
        libbz2-dev \
        libexpat1-dev \
        libffi-dev \
        libjpeg-dev \
        liblzma-dev \
        libncurses-dev \
        libpq-dev \
        libreadline-dev \
        libsqlite3-dev \
        libssl-dev \
        libtool \
        libzstd-dev \
        ninja-build \
        pkg-config \
        sqlite3 \
        tk-dev \
        uuid-dev \
        zlib1g-dev && \
    rm -rf /var/lib/apt/lists/*

# Flags: --enable-optimizations (PGO), --with-lto (Link-Time Optimization),
# plus --disable-gil --with-mimalloc for free-threaded variants (GIL=0).
RUN git clone --depth 1 --branch $PYTHON_VER --single-branch https://github.com/python/cpython && \
    cd $HOME/cpython && \
    ./configure \
        --enable-optimizations \
        --with-lto \
        $([ "${GIL}" = "0" ] && echo "--disable-gil --with-mimalloc") \
        --enable-loadable-sqlite-modules && \
    make -j $PARALLEL && \
    make install && \
    if [ ! -e /usr/local/bin/python3 ]; then \
        ln -sf "$(ls /usr/local/bin/python3.*t | head -n 1)" /usr/local/bin/python3; \
    fi && \
    if [ ! -e /usr/local/bin/python3-config ] && ls /usr/local/bin/python3.*t-config >/dev/null 2>&1; then \
        ln -sf "$(ls /usr/local/bin/python3.*t-config | head -n 1)" /usr/local/bin/python3-config; \
    fi && \
    ln -sf /usr/local/bin/python3 /usr/local/bin/python && \
    if [ ! -e /usr/local/bin/pip3 ] && ls /usr/local/bin/pip3* >/dev/null 2>&1; then \
        ln -sf "$(ls /usr/local/bin/pip3* | head -n 1)" /usr/local/bin/pip3; \
    fi && \
    strip --strip-all /usr/local/bin/python3.*[0-9t] 2>/dev/null || true && \
    strip --strip-unneeded /usr/local/lib/libpython*.so* 2>/dev/null || true && \
    cd / && \
    rm -rf $HOME/cpython $HOME/.cache

RUN pip3 install --no-cache-dir uv --root-user-action ignore && \
    strip --strip-all /usr/local/bin/uv 2>/dev/null || true

RUN ldconfig && \
    uv pip install --system --upgrade pip && \
    uv pip install --system --no-cache-dir certifi numpy setuptools && \
    uv pip install --system --no-cache-dir pyproj shapely --no-binary :all: && \
    python3 -c "import pyproj" && \
    python3 -c "import shapely"

# ============================================================================
# STAGE 2: build-gdal
# ============================================================================

FROM build-python AS build-gdal

ARG GDAL_VER
ARG PARALLEL

ENV HOME=/root \
    DEBIAN_FRONTEND=noninteractive
WORKDIR $HOME

RUN apt update && \
    apt install -y --no-install-recommends \
        cmake \
        curl \
        git \
        ninja-build \
        swig && \
    rm -rf /var/lib/apt/lists/*

RUN git clone --depth 1 --branch $GDAL_VER --single-branch https://github.com/OSGeo/gdal && \
    mkdir $HOME/gdal/build && \
    cd $HOME/gdal/build && \
    cmake -G Ninja \
        .. \
        -DCMAKE_BUILD_TYPE=Release \
        -DBUILD_PYTHON_BINDINGS=ON \
        -DPython_EXECUTABLE=/usr/local/bin/python3 \
        -DCMAKE_INTERPROCEDURAL_OPTIMIZATION=OFF \
        -DCMAKE_C_FLAGS_RELEASE="-g0" \
        -DCMAKE_CXX_FLAGS_RELEASE="-g0" && \
    ninja -j $PARALLEL install && \
    ldconfig && \
    find /usr/local/lib -name "libgdal*" -exec strip --strip-unneeded {} \; 2>/dev/null || true && \
    find /usr/local/bin -name "gdal*" -exec strip --strip-all {} \; 2>/dev/null || true && \
    cd / && \
    rm -rf $HOME/gdal $HOME/.cache

RUN python3 -c "from osgeo import gdal"

# ============================================================================
# STAGE 3: build-arrow
# ============================================================================

FROM build-gdal AS build-arrow

ARG ARROW_VER
ARG PARALLEL
ARG GIL=1

ENV HOME=/root \
    DEBIAN_FRONTEND=noninteractive \
    ARROW_DIR=$HOME/arrow \
    ARROW_HOME=/usr/local \
    CMAKE_PREFIX_PATH=/usr/local \
    PYARROW_PARALLEL=$PARALLEL

WORKDIR $HOME

RUN apt update && \
    apt install -y --no-install-recommends \
        cmake \
        curl \
        git \
        ninja-build \
        rustup && \
    rm -rf /var/lib/apt/lists/*

RUN ldconfig && rustup default stable

RUN echo "/usr/local/lib" >> /etc/ld.so.conf.d/99-local.conf && \
    echo "/usr/local/lib64" >> /etc/ld.so.conf.d/99-local.conf

RUN git clone --depth 1 --branch $ARROW_VER --single-branch https://github.com/apache/arrow && \
    mkdir -p $ARROW_DIR/cpp/build && \
    cd $ARROW_DIR/cpp/build && \
    uv pip install --system --no-cache-dir -r $ARROW_DIR/python/requirements-build.txt && \
    cmake -G Ninja -S $ARROW_DIR/cpp -B $ARROW_DIR/cpp/build \
        -DCMAKE_INSTALL_PREFIX=$ARROW_HOME \
        -DCMAKE_INSTALL_LIBDIR=lib \
        -DCMAKE_INTERPROCEDURAL_OPTIMIZATION=OFF \
        -DARROW_PARQUET=ON \
        -DARROW_COMPUTE=ON \
        -DARROW_DATASET=ON \
        -DARROW_IPC=ON \
        -DCMAKE_C_FLAGS_RELEASE="-g0" \
        -DCMAKE_CXX_FLAGS_RELEASE="-g0" \
        --preset ninja-release-python && \
    ninja -j $PARALLEL install && \
    ldconfig && \
    strip --strip-unneeded /usr/local/lib/libarrow* /usr/local/lib/libparquet* 2>/dev/null || true && \
    cd $ARROW_DIR/python && \
    uv pip install --system --no-cache-dir . && \
    cd / && \
    rm -rf $HOME/arrow $HOME/.cache

# Free-threaded Python (cp3*t) builds native ABI extensions instead of abi3.
RUN if [ "${GIL}" = "0" ]; then \
        uv pip install --system --no-cache-dir geoarrow-pyarrow --no-binary :all:; \
    else \
        PYO3_USE_ABI3_FORWARD_COMPATIBILITY=1 uv pip install --system --no-cache-dir geoarrow-pyarrow --no-binary :all:; \
    fi && \
    python3 -c "import pyarrow" && \
    python3 -c "import geoarrow.pyarrow"

# ============================================================================
# STAGE 4: install-gis
# ============================================================================

FROM build-arrow AS install-gis

# Install extra packages, warn if not possible (next / nogil may lack wheels or sdists)
ENV GDAL_DATA=/usr/local/share/gdal
RUN apt update && \
    apt install -y --no-install-recommends \
        gfortran \
        libblas-dev \
        liblapack-dev \
        libopenblas-dev && \
    rm -rf /var/lib/apt/lists/*
RUN uv pip install --system geopandas packaging pandas pyogrio --no-binary :all:
RUN uv pip install --system geojson --no-binary geojson || echo "WARNING: geojson did not build"
RUN uv pip install --system fiona --no-binary fiona || echo "WARNING: fiona did not build"
RUN uv pip install --system geoalchemy2 --no-binary geoalchemy2 || echo "WARNING: geoalchemy2 did not build"
RUN uv pip install --system geopy --no-binary geopy || echo "WARNING: geopy did not build"
RUN uv pip install --system mapclassify --no-binary mapclassify || echo "WARNING: mapclassify did not build"
RUN uv pip install --system matplotlib --no-binary matplotlib || echo "WARNING: matplotlib did not build"
RUN uv pip install --system psycopg --no-binary psycopg || echo "WARNING: psycopg did not build"
RUN uv pip install --system psycopg2 --no-binary psycopg2 || echo "WARNING: psycopg2 did not build"
ARG MARIMO_VER
RUN uv pip install --system "marimo[recommended]==${MARIMO_VER}" lonboard || uv pip install --system "marimo==${MARIMO_VER}" lonboard
RUN uv cache clean

# Pre-compile bytecode and strip build/test artifacts before copying /usr/local into runtime
RUN python3 -m py_compile $(find /usr/local/lib/python*/site-packages -name "*.py" -type f 2>/dev/null) 2>/dev/null || true && \
    find /usr/local/lib/python*/site-packages -type d -name "tests" -exec rm -rf {} + 2>/dev/null || true && \
    find /usr/local/lib/python*/site-packages -name "*.so*" -type f -exec strip --strip-unneeded {} \; 2>/dev/null || true && \
    find /usr/local/lib/python*/site-packages -name "*.so.debug" -delete 2>/dev/null || true && \
    find /usr/local/lib/python*/site-packages \( -name "conftest.py" -o -name "pytest.ini" -o -name "setup.cfg" \) -type f -delete 2>/dev/null || true && \
    find /usr/local/lib/python*/site-packages \( -name "*.c" -o -name "*.cpp" \) -type f -delete 2>/dev/null || true && \
    find /usr/local/lib -name "*.a" -type f -delete 2>/dev/null || true && \
    find /usr/local/lib -type d -name "cmake" -exec rm -rf {} + 2>/dev/null || true

# ============================================================================
# STAGE 5: runtime (clean copy onto base image without intermediate build layers)
# ============================================================================

FROM ${NAMESPACE}here-be-dragons:${BASE_IMAGE_TAG} AS runtime

ARG GIL=1

ENV DEBIAN_FRONTEND=noninteractive \
    GDAL_DATA=/usr/local/share/gdal

RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        libbz2-1.0 \
        libexpat1 \
        liblapack3 \
        liblzma5 && \
    apt-get clean && \
    rm -rf /var/lib/apt/lists/*

COPY --from=install-gis /usr/local /usr/local

RUN echo "/usr/local/lib" > /etc/ld.so.conf.d/99-local.conf && \
    echo "/usr/local/lib64" >> /etc/ld.so.conf.d/99-local.conf && \
    ln -sf /usr/local/bin/python3 /usr/local/bin/python && \
    ln -sf /usr/local/bin/python3 /usr/bin/python && \
    ln -sf /usr/local/bin/python3 /usr/bin/python3 && \
    ln -sf /usr/local/bin/pip3 /usr/local/bin/pip && \
    ln -sf /usr/local/bin/pip3 /usr/bin/pip && \
    ldconfig && \
    python --version && \
    pip --version

# Verify shared library linkage, core Python imports, and expected GIL build flag
RUN missing=$(find /usr/local/lib -name "*.so*" -type f -exec ldd {} + 2>/dev/null | grep "not found" || true) && \
    if [ -n "$missing" ]; then echo "ERROR: Missing shared libraries:" && echo "$missing" && exit 1; fi && \
    python -c "import pyproj" && \
    python -c "import shapely" && \
    python -c "from osgeo import gdal" && \
    python -c "import pyarrow" && \
    python -c "import geoarrow.pyarrow" && \
    python -c "import marimo" && \
    python -c "import sys, sysconfig; gil_disabled = bool(sysconfig.get_config_var('Py_GIL_DISABLED')); expected = ('${GIL}' == '0'); sys.exit(0 if gil_disabled == expected else 1)"

# Set up userspace
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/home/ubuntu
WORKDIR /home/ubuntu
RUN mkdir -p /home/ubuntu && chown -R 1000:1000 /home/ubuntu
COPY --chown=1000:1000 here-be-dragons.py .
EXPOSE 8080
USER 1000

# Install Pixi package manager
RUN curl -fsSL https://pixi.sh/install.sh | sh
ENV PATH=/home/ubuntu/.pixi/bin:$PATH
RUN pixi self-update

# Set up uv venv
RUN uv venv --system-site-packages
ENV PATH="/home/ubuntu/.venv/bin:$PATH"

CMD ["python", "-m", "marimo", "edit", "--no-sandbox", "here-be-dragons.py", "--host", "0.0.0.0", "--port", "8080"]
