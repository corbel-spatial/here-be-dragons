import json
from pathlib import Path
from unittest.mock import patch

import dotenv
import pytest
import update

PKG_NAMES = ["ARROW", "GDAL", "GEOS", "MARIMO", "PROJ", "PYTHON"]


@pytest.fixture
def tag_samples() -> dict:
    return json.loads((Path(__file__).parent / "data" / "tag_samples.json").read_text())


@pytest.fixture
def configs() -> dict:
    return json.loads(update.UPDATE_CONFIG_JSON.read_text())


@pytest.fixture
def vers() -> dict:
    return dotenv.dotenv_values(update.VERSIONS_ENV)


@pytest.mark.parametrize("name", PKG_NAMES)
def test_version(name, tag_samples: dict[str, list], configs) -> None:
    config = configs[name]
    for version in tag_samples[name]:
        parsed = update.Version(
            s=version,
            prefix=config.get("prefix"),
            build_pattern=config.get("build_pattern"),
            prerelease_pattern=config.get("prerelease_pattern"),
        )
        assert str(parsed) == version


def test_regex_patterns_accept_unbounded_prerelease_numbers(configs) -> None:
    gdal_cfg = configs["GDAL"]
    arrow_cfg = configs["ARROW"]
    py_cfg = configs["PYTHON"]

    gdal_b9 = update.Version(
        "v3.14.0beta9",
        prefix=gdal_cfg["prefix"],
        prerelease_pattern=gdal_cfg["prerelease_pattern"],
    )
    arrow_rc12 = update.Version(
        "apache-arrow-28.0.0-rc12",
        prefix=arrow_cfg["prefix"],
        prerelease_pattern=arrow_cfg["prerelease_pattern"],
    )
    py_a10 = update.Version(
        "v3.16.0a10",
        prefix=py_cfg["prefix"],
        prerelease_pattern=py_cfg["prerelease_pattern"],
    )
    assert gdal_b9.prerelease is True
    assert arrow_rc12.prerelease is True
    assert py_a10.prerelease is True


def test_parse_configs_vers(configs, vers) -> None:
    packages = update._parse_configs_versions_env(configs, vers)
    assert isinstance(packages, list)
    for pkg in packages:
        assert isinstance(pkg, update.Package)


@pytest.mark.parametrize("name", PKG_NAMES)
@pytest.mark.parametrize(
    "out_path",
    (
        Path("./tests/data/atoms"),
        pytest.param("tmp_path", marks=pytest.mark.network),
    ),
)
def test_fetch_tags(name, configs, out_path, request) -> None:
    if out_path == "tmp_path":
        out_path = request.getfixturevalue("tmp_path")

    config = configs[name]
    repo_url = config["repo_url"]
    owner = repo_url.split("/")[3]
    repo = repo_url.split("/")[4]

    latest_tag, next_tag = update.Package._fetch_tags(
        owner=owner,
        repo=repo,
        prefix=config.get("prefix"),
        build_pattern=config.get("build_pattern"),
        prerelease_pattern=config.get("prerelease_pattern"),
        out_path=out_path,
    )
    if next_tag:
        assert latest_tag < next_tag


def test_fetch_tags_skips_unrecognized_entries(tmp_path: Path, configs) -> None:
    atom_xml = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry><link href="https://github.com/OSGeo/gdal/releases/tag/v3.14.0-experimental-branch"/></entry>
  <entry><link href="https://github.com/OSGeo/gdal/releases/tag/non-prefixed-tag"/></entry>
  <entry><link href="https://github.com/OSGeo/gdal/releases/tag/v3.14.0RC1"/></entry>
  <entry><link href="https://github.com/OSGeo/gdal/releases/tag/v3.14.0beta2"/></entry>
  <entry><link href="https://github.com/OSGeo/gdal/releases/tag/v3.13.4"/></entry>
</feed>
"""
    (tmp_path / "GDAL_tags.atom").write_text(atom_xml, encoding="utf-8")
    gdal_cfg = configs["GDAL"]
    latest, nxt = update.Package._fetch_tags(
        owner="OSGeo",
        repo="gdal",
        prefix=gdal_cfg["prefix"],
        build_pattern=gdal_cfg["build_pattern"],
        prerelease_pattern=gdal_cfg["prerelease_pattern"],
        out_path=tmp_path,
    )
    assert str(latest) == "v3.13.4"
    assert str(nxt) == "v3.14.0RC1"


def test_version_init() -> None:
    empty_ver = update.Version()
    assert empty_ver.major == 0
    assert empty_ver.is_empty is True

    basic_ver = update.Version("1.0.0")
    assert basic_ver.is_empty is False
    assert empty_ver < basic_ver
    assert basic_ver != "1.0.0"

    with pytest.raises(ValueError, match="Unrecognized version suffix"):
        update.Version("1.0.0-unrecognized")


def test_version_comparison_and_stage_numeric_ordering(configs) -> None:
    build_suffixes = ["-1", "-r2"]
    prerelease_suffixes = ["-rc1", ".dev"]

    release = update.Version(
        "1.0.0",
        build_suffixes=build_suffixes,
        prerelease_suffixes=prerelease_suffixes,
    )
    pre1 = update.Version(
        "1.0.0.dev",
        build_suffixes=build_suffixes,
        prerelease_suffixes=prerelease_suffixes,
    )
    pre2 = update.Version(
        "1.0.0-rc1",
        build_suffixes=build_suffixes,
        prerelease_suffixes=prerelease_suffixes,
    )
    post1 = update.Version(
        "1.0.0-1",
        build_suffixes=build_suffixes,
        prerelease_suffixes=prerelease_suffixes,
    )
    post2 = update.Version(
        "1.0.0-r2",
        build_suffixes=build_suffixes,
        prerelease_suffixes=prerelease_suffixes,
    )

    assert pre1 < pre2 < release < post1 < post2

    versions = [release, pre1, pre2, post1, post2]
    assert str(min(versions)) == "1.0.0.dev"
    assert str(max(versions)) == "1.0.0-r2"

    # Case-insensitive stage rank (beta2 < RC1 < RC2) and numeric order (a2 < a10, rc2 < rc10)
    gdal_cfg = configs["GDAL"]
    g_b2 = update.Version(
        "v3.13.0beta2",
        prefix="v",
        prerelease_pattern=gdal_cfg["prerelease_pattern"],
    )
    g_rc1 = update.Version(
        "v3.13.0RC1",
        prefix="v",
        prerelease_pattern=gdal_cfg["prerelease_pattern"],
    )
    g_rc2 = update.Version(
        "v3.13.0RC2",
        prefix="v",
        prerelease_pattern=gdal_cfg["prerelease_pattern"],
    )
    g_rel = update.Version("v3.13.0", prefix="v")
    assert g_b2 < g_rc1 < g_rc2 < g_rel

    py_cfg = configs["PYTHON"]
    p_a2 = update.Version(
        "v3.16.0a2", prefix="v", prerelease_pattern=py_cfg["prerelease_pattern"]
    )
    p_a10 = update.Version(
        "v3.16.0a10", prefix="v", prerelease_pattern=py_cfg["prerelease_pattern"]
    )
    p_b1 = update.Version(
        "v3.16.0b1", prefix="v", prerelease_pattern=py_cfg["prerelease_pattern"]
    )
    p_rc2 = update.Version(
        "v3.16.0rc2", prefix="v", prerelease_pattern=py_cfg["prerelease_pattern"]
    )
    p_rc10 = update.Version(
        "v3.16.0rc10", prefix="v", prerelease_pattern=py_cfg["prerelease_pattern"]
    )
    assert p_a2 < p_a10 < p_b1 < p_rc2 < p_rc10


def test_package_refresh_updates(configs, vers, tmp_path) -> None:
    pkg = update.Package(config=configs["PYTHON"], vers=vers)

    new_latest = update.Version("3.15.0", prefix="v")
    new_next = update.Version(
        "3.15.0a1",
        prefix="v",
        prerelease_pattern=configs["PYTHON"]["prerelease_pattern"],
    )

    with patch("update.Package._fetch_tags", return_value=(new_latest, new_next)):
        pkg.refresh()

    assert pkg.modified is True
    assert pkg.latest_version == new_latest
    assert pkg.next_version == new_next

    pkg = update.Package(config=configs["PYTHON"], vers=vers)
    pkg.next_version = update.Version("3.16.0", prefix="v")

    with patch("update.Package._fetch_tags", return_value=(new_latest, None)):
        pkg.refresh()

    assert pkg.modified is True
    assert pkg.next_version == new_latest

    pkg2 = update.Package(config=configs["MARIMO"], vers=vers)
    pkg2.refresh(out_path=Path("./tests/data/atoms"))
    pkg2.write_env(tmp_path / "test.env")

    pkg3 = update.Package(config=configs["GDAL"], vers=vers)
    gdal_env = tmp_path / "gdal.env"
    pkg3.write_env(gdal_env)
    written_gdal = dotenv.dotenv_values(gdal_env)
    assert written_gdal["GDAL_VER_LATEST"] == str(pkg3.latest_version)
    assert written_gdal["GDAL_VER_NEXT"] == str(pkg3.next_version)


@pytest.mark.network
def test_package_refresh_live(configs, vers) -> None:
    pkg = update.Package(config=configs["MARIMO"], vers=vers)
    pkg.refresh()


def test_python_write_env_prerelease_and_main_fallback(configs, vers, tmp_path) -> None:
    pkg = update.Package(config=configs["PYTHON"], vers=vers)
    env_file = tmp_path / "python_test.env"
    pkg.write_env(env_file)

    written_values = dotenv.dotenv_values(env_file)
    assert written_values["PYTHON_VER_LATEST"] == str(pkg.latest_version)
    assert written_values["PYTHON_VER_NEXT"] == str(pkg.next_version)
    assert (
        written_values["LATEST_TAG"]
        == f"{pkg.latest_version.major}.{pkg.latest_version.minor}.{pkg.latest_version.patch}"
    )
    assert (
        written_values["LATEST_TAG_SHORT"]
        == f"{pkg.latest_version.major}.{pkg.latest_version.minor}"
    )
    assert isinstance(pkg.next_version, update.Version)
    assert (
        written_values["NEXT_TAG"]
        == f"{pkg.next_version.major}.{pkg.next_version.minor}.{pkg.next_version.patch}{pkg.next_version.suffix}"
    )
    assert (
        written_values["NEXT_TAG_SHORT"]
        == f"{pkg.next_version.major}.{pkg.next_version.minor}"
    )

    # When no prerelease exists, next_version falls back to latest_version (suffix=None) -> main
    pkg.next_version = pkg.latest_version
    main_env = tmp_path / "python_main.env"
    pkg.write_env(main_env)
    written_main = dotenv.dotenv_values(main_env)
    assert written_main["PYTHON_VER_NEXT"] == "main"
    assert (
        written_main["NEXT_TAG"]
        == f"{pkg.latest_version.major}.{pkg.latest_version.minor + 1}.0-dev"
    )
    assert (
        written_main["NEXT_TAG_SHORT"]
        == f"{pkg.latest_version.major}.{pkg.latest_version.minor + 1}"
    )


def test_refresh_packages(configs, vers, tmp_path) -> None:
    pkg = update.Package(config=configs["GEOS"], vers=vers)
    fake_env = tmp_path / "versions.env"
    fake_env.write_text("GEOS_VER=3.13.0\n")

    new_latest = update.Version("3.14.1")

    def mock_refresh(self) -> None:
        self.latest_version = new_latest
        self.modified = True

    with (
        patch("update.Package.refresh", mock_refresh),
        patch("update.VERSIONS_ENV", fake_env),
    ):
        update._refresh_packages([pkg])

    assert pkg.modified is True
    assert pkg.latest_version == new_latest

    written = dotenv.dotenv_values(fake_env)
    assert written["GEOS_VER"] == "3.14.1"


def test_refresh_packages_not_modified(configs, vers, tmp_path) -> None:
    pkg = update.Package(config=configs["GEOS"], vers=vers)
    fake_env = tmp_path / "versions.env"
    fake_env.write_text("GEOS_VER=3.14.1\n")

    def mock_refresh_no_change(self) -> None:
        self.modified = False

    with (
        patch("update.Package.refresh", mock_refresh_no_change),
        patch("update.VERSIONS_ENV", fake_env),
    ):
        update._refresh_packages([pkg])

    assert pkg.modified is False
    written = dotenv.dotenv_values(fake_env)
    assert written["GEOS_VER"] == "3.14.1"


def test_fetch_tags_uses_github_api_before_atom(configs) -> None:
    arrow_cfg = configs["ARROW"]
    api_tags = [
        "go/v28.0.0",
        "js/v28.0.0",
        "r/v28.0.0",
        "apache-arrow-28.0.0.dev",
        "apache-arrow-27.0.0",
    ]
    with patch("update.Package._fetch_tag_names_api", return_value=api_tags):
        latest, nxt = update.Package._fetch_tags(
            owner="apache",
            repo="arrow",
            prefix=arrow_cfg["prefix"],
            build_pattern=arrow_cfg["build_pattern"],
            prerelease_pattern=arrow_cfg["prerelease_pattern"],
            out_path=None,
        )
    assert str(latest) == "apache-arrow-27.0.0"
    assert str(nxt) == "apache-arrow-28.0.0.dev"


def test_python_already_main_is_not_spuriously_modified(configs, vers) -> None:
    vers_main = dict(vers)
    vers_main["PYTHON_VER_NEXT"] = "main"
    pkg = update.Package(config=configs["PYTHON"], vers=vers_main)
    assert pkg.next_version is not None
    assert pkg.next_version.is_empty is True

    with patch(
        "update.Package._fetch_tags",
        return_value=(pkg.latest_version, None),
    ):
        pkg.refresh()

    assert pkg.modified is False
