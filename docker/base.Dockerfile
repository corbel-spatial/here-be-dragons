# syntax=docker/dockerfile:1
ARG UBUNTU_TAG=rolling

# ============================================================================
# STAGE 1a: build-geos (independent C++ build; runs in parallel with PROJ)
# ============================================================================

FROM ubuntu:${UBUNTU_TAG} AS build-geos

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
        cmake \
        git \
        ninja-build

ARG PARALLEL=4
ARG GEOS_VER
RUN git clone --depth 1 --branch "${GEOS_VER}" --single-branch https://github.com/libgeos/geos && \
    cmake -S geos -B geos/build -G Ninja \
        -DCMAKE_BUILD_TYPE=Release \
        -DCMAKE_INTERPROCEDURAL_OPTIMIZATION=ON \
        -DBUILD_TESTING=OFF \
        -DCMAKE_C_FLAGS_RELEASE="-g0" \
        -DCMAKE_CXX_FLAGS_RELEASE="-g0" \
        -DCMAKE_INSTALL_PREFIX=/usr/local && \
    DESTDIR=/out ninja -C geos/build -j "${PARALLEL}" install && \
    rm -rf "${HOME}/geos" && \
    find /out/usr/local/lib -name '*.so*' -type f -exec strip --strip-unneeded {} + && \
    find /out/usr/local/bin -type f -executable -exec sh -c 'for f; do strip --strip-all "$f" 2>/dev/null || true; done' _ {} + && \
    find /out/usr/local/lib -name '*.a' -delete

# ============================================================================
# STAGE 1b: build-proj (independent C++ build; runs in parallel with GEOS)
# ============================================================================

FROM ubuntu:${UBUNTU_TAG} AS build-proj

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
        cmake \
        git \
        libcurl4-openssl-dev \
        libsqlite3-dev \
        libtiff-dev \
        ninja-build \
        pkg-config \
        sqlite3

ARG PARALLEL=4
ARG PROJ_VER
RUN git clone --depth 1 --branch "${PROJ_VER}" --single-branch https://github.com/OSGeo/PROJ && \
    cmake -S PROJ -B PROJ/build -G Ninja \
        -DCMAKE_BUILD_TYPE=Release \
        -DCMAKE_INTERPROCEDURAL_OPTIMIZATION=ON \
        -DBUILD_TESTING=OFF \
        -DENABLE_CURL=ON \
        -DENABLE_TIFF=ON \
        -DCMAKE_C_FLAGS_RELEASE="-g0" \
        -DCMAKE_CXX_FLAGS_RELEASE="-g0" \
        -DCMAKE_INSTALL_PREFIX=/usr/local && \
    ninja -C PROJ/build -j "${PARALLEL}" install && \
    rm -rf "${HOME}/PROJ" && \
    find /usr/local/lib -name '*.so*' -type f -exec strip --strip-unneeded {} + && \
    find /usr/local/bin -type f -executable -exec sh -c 'for f; do strip --strip-all "$f" 2>/dev/null || true; done' _ {} + && \
    find /usr/local/lib -name '*.a' -delete && \
    ldconfig

# Auto-derive the exact Ubuntu runtime packages PROJ linked against (usrmerge-safe)
# so ubuntu:rolling SONAME bumps never require manual package-name updates.
RUN { \
        find /usr/local/lib -name '*.so*' -type f; \
        find /usr/local/bin -type f -executable; \
    } | while IFS= read -r bin; do \
        ldd "$bin" 2>/dev/null || true; \
    done | awk '/=> \// && $3 !~ /^\/usr\/local\// {print $3}' | sort -u | while IFS= read -r lib; do \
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
    done | sort -u > /tmp/proj-runtime-deps.txt && \
    echo "Resolved PROJ runtime packages:" && \
    cat /tmp/proj-runtime-deps.txt

# ============================================================================
# STAGE 1c: fetch-proj-grids (runs in parallel; cached independently of PROJ_VER)
# ============================================================================

FROM ubuntu:${UBUNTU_TAG} AS fetch-proj-grids

SHELL ["/bin/bash", "-euo", "pipefail", "-c"]

ENV DEBIAN_FRONTEND=noninteractive

RUN rm -f /etc/apt/apt.conf.d/docker-clean && \
    echo 'Binary::apt::APT::Keep-Downloaded-Packages "true";' > /etc/apt/apt.conf.d/keep-cache

RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt,sharing=locked \
    apt-get update && \
    apt-get install -y --no-install-recommends \
        ca-certificates \
        proj-bin

RUN mkdir -p /proj-grids && \
    projsync --target-dir /proj-grids --all --no-version-filtering

# ============================================================================
# STAGE 2: base-runtime (internal foundation layer: GEOS + PROJ + grids + tools)
# ============================================================================

FROM ubuntu:${UBUNTU_TAG} AS base-runtime

SHELL ["/bin/bash", "-euo", "pipefail", "-c"]

ENV HOME=/root \
    DEBIAN_FRONTEND=noninteractive
WORKDIR $HOME

# Place ~1 GB PROJ datum grids lowest in the layer stack so GEOS/PROJ rebuilds
# do not invalidate or re-transfer the grid layer.
COPY --from=fetch-proj-grids /proj-grids /usr/local/share/proj

COPY --from=build-proj /tmp/proj-runtime-deps.txt /tmp/proj-runtime-deps.txt

# Install base tools, editors (headless emacs-nox), and auto-derived PROJ runtime deps
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
        emacs-nox \
        git \
        nano \
        sqlite3 \
        vim \
        wget \
        $(cat /tmp/proj-runtime-deps.txt) && \
    rm -rf /var/lib/apt/lists/* /tmp/proj-runtime-deps.txt

COPY --from=build-geos /out/usr/local/lib /usr/local/lib
COPY --from=build-geos /out/usr/local/bin /usr/local/bin
COPY --from=build-geos /out/usr/local/include /usr/local/include

COPY --from=build-proj /usr/local/lib /usr/local/lib
COPY --from=build-proj /usr/local/bin /usr/local/bin
COPY --from=build-proj /usr/local/include /usr/local/include
COPY --from=build-proj /usr/local/share/proj /usr/local/share/proj

RUN ldconfig && \
    geos-config --version && \
    proj_banner="$(proj 2>&1)" && \
    printf '%s\n' "${proj_banner%%$'\n'*}" && \
    test -f /usr/local/share/proj/proj.db && \
    test -n "$(find /usr/local/share/proj -maxdepth 1 -name '*.tif' -print -quit)" && \
    missing="$({ \
        find /usr/local/lib -name '*.so*' -type f; \
        find /usr/local/bin -type f -executable; \
    } | while IFS= read -r bin; do \
        ldd "$bin" 2>/dev/null || true; \
    done | grep 'not found' || true)" && \
    if [ -n "$missing" ]; then \
        echo "ERROR: GEOS/PROJ artifacts need a system lib not present in base-runtime:" >&2; \
        echo "$missing" >&2; \
        exit 1; \
    fi

CMD ["bash"]
