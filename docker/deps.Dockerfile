# syntax=docker/dockerfile:1
ARG UBUNTU_TAG=rolling
ARG BASE_IMAGE_TAG=base
ARG NAMESPACE=localhost/

# ============================================================================
# STAGE 1a: build-gdal-cpp (GDAL C++ only; runs in parallel with Arrow C++)
# ============================================================================

FROM ${NAMESPACE}here-be-dragons:${BASE_IMAGE_TAG} AS build-gdal-cpp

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
        cmake \
        libcurl4-openssl-dev \
        libdeflate-dev \
        libexpat1-dev \
        libgeotiff-dev \
        libgif-dev \
        libjpeg-dev \
        liblzma-dev \
        libpng-dev \
        libpq-dev \
        libsqlite3-dev \
        libssl-dev \
        libtiff-dev \
        libwebp-dev \
        libxml2-dev \
        libzstd-dev \
        ninja-build \
        pkg-config \
        zlib1g-dev

ARG PARALLEL=4
ARG GDAL_VER
RUN git clone --depth 1 --branch "${GDAL_VER}" --single-branch https://github.com/OSGeo/gdal && \
    cmake -S gdal -B gdal/build -G Ninja \
        -DCMAKE_BUILD_TYPE=Release \
        -DCMAKE_INTERPROCEDURAL_OPTIMIZATION=OFF \
        -DBUILD_PYTHON_BINDINGS=OFF \
        -DBUILD_TESTING=OFF \
        -DGDAL_USE_CURL=ON \
        -DGDAL_USE_DEFLATE=ON \
        -DGDAL_USE_EXPAT=ON \
        -DGDAL_USE_GEOS=ON \
        -DGDAL_USE_GEOTIFF=ON \
        -DGDAL_USE_GIF=ON \
        -DGDAL_USE_JPEG=ON \
        -DGDAL_USE_LIBLZMA=ON \
        -DGDAL_USE_LIBXML2=ON \
        -DGDAL_USE_OPENSSL=ON \
        -DGDAL_USE_PNG=ON \
        -DGDAL_USE_POSTGRESQL=ON \
        -DGDAL_USE_SQLITE3=ON \
        -DGDAL_USE_TIFF=ON \
        -DGDAL_USE_WEBP=ON \
        -DGDAL_USE_ZSTD=ON \
        -DCMAKE_C_FLAGS_RELEASE="-g0" \
        -DCMAKE_CXX_FLAGS_RELEASE="-g0" \
        -DCMAKE_INSTALL_PREFIX=/usr/local && \
    DESTDIR=/out ninja -C gdal/build -j "${PARALLEL}" install && \
    rm -rf "${HOME}/gdal" && \
    find /out/usr/local/lib -name '*.so*' -type f -exec strip --strip-unneeded {} + && \
    find /out/usr/local/bin -type f -executable -exec sh -c 'for f; do strip --strip-all "$f" 2>/dev/null || true; done' _ {} + && \
    find /out/usr/local/lib -name '*.a' -delete

# Auto-derive GDAL's exact Ubuntu runtime packages (usrmerge-safe).
RUN { \
        find /out/usr/local/lib -name '*.so*' -type f; \
        find /out/usr/local/bin -type f -executable; \
    } | while IFS= read -r bin; do \
        LD_LIBRARY_PATH=/out/usr/local/lib:/usr/local/lib ldd "$bin" 2>/dev/null || true; \
    done | awk '/=> \// && $3 !~ /^(\/usr\/local|\/out)\// {print $3}' | sort -u | while IFS= read -r lib; do \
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
    done | sort -u > /tmp/gdal-runtime-deps.txt && \
    echo "Resolved GDAL runtime packages:" && \
    cat /tmp/gdal-runtime-deps.txt

# ============================================================================
# STAGE 1b: build-arrow-cpp (Arrow C++ only; runs in parallel with GDAL C++)
# ============================================================================

FROM ubuntu:${UBUNTU_TAG} AS build-arrow-cpp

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
        autoconf \
        automake \
        build-essential \
        ca-certificates \
        cmake \
        curl \
        git \
        libbrotli-dev \
        libbz2-dev \
        liblz4-dev \
        liblzma-dev \
        libsnappy-dev \
        libssl-dev \
        libtool \
        libzstd-dev \
        ninja-build \
        pkg-config \
        zlib1g-dev

ARG PARALLEL=4
ARG ARROW_VER
RUN git clone --depth 1 --branch "${ARROW_VER}" --single-branch https://github.com/apache/arrow && \
    cmake -S arrow/cpp -B arrow/cpp/build \
        --preset ninja-release-python \
        -DCMAKE_INSTALL_PREFIX=/usr/local \
        -DCMAKE_INSTALL_LIBDIR=lib \
        -DCMAKE_INTERPROCEDURAL_OPTIMIZATION=OFF \
        -DARROW_BUILD_TESTS=OFF \
        -DARROW_BUILD_BENCHMARKS=OFF \
        -DARROW_PARQUET=ON \
        -DARROW_COMPUTE=ON \
        -DARROW_DATASET=ON \
        -DARROW_IPC=ON \
        -DCMAKE_C_FLAGS_RELEASE="-g0" \
        -DCMAKE_CXX_FLAGS_RELEASE="-g0" && \
    ninja -C arrow/cpp/build -j "${PARALLEL}" && \
    DESTDIR=/out ninja -C arrow/cpp/build install && \
    rm -rf "${HOME}/arrow" && \
    find /out/usr/local/lib -name '*.so*' -type f -exec strip --strip-unneeded {} + && \
    find /out/usr/local/lib -name '*.a' -delete

# Auto-derive Arrow's exact Ubuntu runtime packages (usrmerge-safe).
RUN find /out/usr/local/lib -name '*.so*' -type f | while IFS= read -r bin; do \
        LD_LIBRARY_PATH=/out/usr/local/lib ldd "$bin" 2>/dev/null || true; \
    done | awk '/=> \// && $3 !~ /^(\/usr\/local|\/out)\// {print $3}' | sort -u | while IFS= read -r lib; do \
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
    done | sort -u > /tmp/arrow-runtime-deps.txt && \
    echo "Resolved Arrow runtime packages:" && \
    cat /tmp/arrow-runtime-deps.txt

# ============================================================================
# STAGE 2: deps-runtime (internal C++ track layer shared by GIL & no-GIL)
# ============================================================================

FROM ${NAMESPACE}here-be-dragons:${BASE_IMAGE_TAG} AS deps-runtime

SHELL ["/bin/bash", "-euo", "pipefail", "-c"]

ENV HOME=/root \
    DEBIAN_FRONTEND=noninteractive \
    GDAL_DATA=/usr/local/share/gdal
WORKDIR $HOME

COPY --from=build-gdal-cpp /tmp/gdal-runtime-deps.txt /tmp/gdal-runtime-deps.txt
COPY --from=build-arrow-cpp /tmp/arrow-runtime-deps.txt /tmp/arrow-runtime-deps.txt

RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        $(sort -u /tmp/gdal-runtime-deps.txt /tmp/arrow-runtime-deps.txt) && \
    rm -rf /var/lib/apt/lists/* /tmp/gdal-runtime-deps.txt /tmp/arrow-runtime-deps.txt

COPY --from=build-gdal-cpp /out/usr/local /usr/local
COPY --from=build-arrow-cpp /out/usr/local /usr/local

RUN printf '/usr/local/lib\n/usr/local/lib64\n' > /etc/ld.so.conf.d/99-local.conf && \
    ldconfig && \
    gdal-config --version && \
    raster_formats="$(gdalinfo --formats)" && \
    vector_formats="$(ogrinfo --formats)" && \
    grep -q 'GTiff' <<<"$raster_formats" && \
    grep -q 'GPKG' <<<"$raster_formats" && \
    grep -q 'HTTP' <<<"$raster_formats" && \
    grep -q 'PostgreSQL' <<<"$vector_formats" && \
    test -n "$(find /usr/local/lib -maxdepth 1 -name 'libarrow.so*' -print -quit)" && \
    test -n "$(find /usr/local/lib -maxdepth 1 -name 'libparquet.so*' -print -quit)" && \
    missing="$({ \
        find /usr/local/lib -name '*.so*' -type f; \
        find /usr/local/bin -type f -executable; \
    } | while IFS= read -r bin; do \
        ldd "$bin" 2>/dev/null || true; \
    done | grep 'not found' || true)" && \
    if [ -n "$missing" ]; then \
        echo "ERROR: GDAL/Arrow artifacts need a system lib not present in deps-runtime:" >&2; \
        echo "$missing" >&2; \
        exit 1; \
    fi

CMD ["bash"]
