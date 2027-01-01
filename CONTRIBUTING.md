# Contributing

For testing and development work you can build and verify the Docker images locally.

The easiest way is to [install Pixi](https://pixi.prefix.dev/latest/installation/) and use the tasks defined in [pixi.toml](pixi.toml).
Pass `--parallel` to control the number of CPU compilation processes:

```shell
pixi run build-latest --parallel 4
pixi run verify-latest
pixi run latest
```

Free-threaded (`--disable-gil`) and pre-release (`next`) variants can be built and verified the same way:

```shell
pixi run build-latest-nogil --parallel 4
pixi run verify-latest-nogil

pixi run build-next-nogil --parallel 4
pixi run verify-next-nogil
```

You can also run the standalone benchmark suite and compare images or saved JSON reports:

```shell
pixi run bench-latest
pixi run bench-latest-nogil
python scripts/benchmark_image.py \
    --image localhost/here-be-dragons:latest \
    --compare-image localhost/here-be-dragons:latest-nogil
```

To run a controlled `PYTHON_GIL=1` vs `PYTHON_GIL=0` ablation on the same free-threaded image, use `--gil-mode 1` or `--gil-mode 0` (the default `--gil-mode auto` passes `PYTHON_GIL=0` only to `*-nogil` tags).
