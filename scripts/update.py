import json
import os
import re
import sys
import tempfile
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from collections.abc import Iterable
from dataclasses import dataclass
from functools import total_ordering
from pathlib import Path
from typing import Any

import dotenv
import semver

UPDATE_CONFIG_JSON = Path(__file__).parent / "update_config.json"
VERSIONS_ENV = Path(__file__).parent.parent / "versions.env"

_CORE_SPLIT_RE = re.compile(r"^(?P<core>\d+\.\d+\.\d+)(?P<rest>.*)$")
_SUFFIX_PARTS_RE = re.compile(r"^(?P<label>[a-zA-Z]*)(?P<num>\d*)$")

_PRERELEASE_STAGE_RANK: dict[str, int] = {
    "dev": 0,
    "a": 1,
    "alpha": 1,
    "b": 2,
    "beta": 2,
    "c": 3,
    "rc": 3,
}


def _compile_suffix_regex(
    pattern: str | None,
    suffixes: Iterable[str] | None,
) -> re.Pattern[str] | None:
    if pattern:
        return re.compile(pattern)
    if suffixes:
        escaped = "|".join(re.escape(item) for item in suffixes)
        if escaped:
            return re.compile(f"^(?:{escaped})$")
    return None


def _suffix_sort_key(suffix: str | None) -> tuple[int, str, int]:
    """Return a stage- and integer-aware sort key (``beta2 < RC1``, ``rc2 < rc10``)."""
    if not suffix:
        return (0, "", 0)
    match = _SUFFIX_PARTS_RE.match(suffix)
    if not match:
        return (4, suffix.lower(), 0)
    raw_label = match.group("label")
    lower_label = raw_label.lower()
    num = int(match.group("num")) if match.group("num") else 0
    stage = _PRERELEASE_STAGE_RANK.get(lower_label, 4)
    canonical_label = lower_label if stage < 4 else raw_label
    return (stage, canonical_label, num)


@dataclass
@total_ordering
class Version:
    major: int = 0
    minor: int = 0
    patch: int = 0
    prefix: str | None = None
    suffix: str | None = None
    suffix_sep: str | None = None
    prerelease: bool | None = None
    postrelease: bool | None = None

    def __init__(
        self,
        s: str | None = None,
        prefix: str | None = None,
        build_suffixes: Iterable[str] | None = None,
        prerelease_suffixes: Iterable[str] | None = None,
        *,
        build_pattern: str | None = None,
        prerelease_pattern: str | None = None,
    ) -> None:
        if not s:
            return

        s_init = s

        if prefix:
            if not s.startswith(prefix):
                return
            s = s[len(prefix) :]
            self.prefix = prefix

        prerelease_re = _compile_suffix_regex(prerelease_pattern, prerelease_suffixes)
        build_re = _compile_suffix_regex(build_pattern, build_suffixes)

        core_match = _CORE_SPLIT_RE.match(s)
        if core_match:
            core_str = core_match.group("core")
            rest = core_match.group("rest")
        else:
            core_str = s
            rest = ""

        self.prerelease = False
        self.postrelease = False
        raw_suffix: str | None = None

        if rest:
            if prerelease_re and prerelease_re.match(rest):
                raw_suffix = rest
                self.prerelease = True
            elif build_re and build_re.match(rest):
                raw_suffix = rest
                self.postrelease = True
            else:
                raise ValueError(f"Unrecognized version suffix {rest!r} in '{s_init}'")

        if raw_suffix:
            if not raw_suffix[0].isalpha():
                self.suffix_sep = raw_suffix[0]
                self.suffix = raw_suffix[1:]
            else:
                self.suffix_sep = ""
                self.suffix = raw_suffix

        sver: dict[str, Any] = semver.Version.parse(core_str).to_dict()
        self.major = sver["major"]
        self.minor = sver["minor"]
        self.patch = sver["patch"]
        if str(self) != s_init:
            raise ValueError(
                f"Version parts ({self!r}) should compose input string '{s_init}'"
            )

    @property
    def is_empty(self) -> bool:
        return (
            self.major == 0
            and self.minor == 0
            and self.patch == 0
            and self.prerelease is None
            and self.postrelease is None
        )

    def __str__(self) -> str:
        return (
            f"{self.prefix}{self.major}.{self.minor}.{self.patch}"
            f"{self.suffix_sep}{self.suffix}"
        ).replace("None", "")

    def _comparison_key(self) -> tuple[Any, ...]:
        if self.prerelease:
            release_tier = 0
        elif self.postrelease:
            release_tier = 2
        else:
            release_tier = 1

        return (
            self.major,
            self.minor,
            self.patch,
            release_tier,
            _suffix_sort_key(self.suffix),
            self.prefix or "",
        )

    def __lt__(self, other: "Version") -> bool:
        return self._comparison_key() < other._comparison_key()

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, self.__class__):
            return False
        return self._comparison_key() == other._comparison_key()


@dataclass
class Package:
    name: str
    nice_name: str
    repo_url: str
    latest_version: Version
    next_version: Version | None
    modified: bool = False

    def __init__(self, config: dict[str, Any], vers: dict[str, Any]) -> None:
        self.name = config["name"]
        self.nice_name = config["nice_name"]
        self.repo_url = config["repo_url"]
        self.requires_next = config["next"]

        self.prefix = config.get("prefix")
        self.build_pattern = config.get("build_pattern")
        self.prerelease_pattern = config.get("prerelease_pattern")
        self.build_suffixes = config.get("build_suffixes")
        self.prerelease_suffixes = config.get("prerelease_suffixes")

        if config["next"]:
            self.latest_version = Version(
                vers[f"{self.name}_VER_LATEST"],
                self.prefix,
                build_suffixes=self.build_suffixes,
                build_pattern=self.build_pattern,
            )
            self.next_version = Version(
                vers[f"{self.name}_VER_NEXT"],
                self.prefix,
                prerelease_suffixes=self.prerelease_suffixes,
                prerelease_pattern=self.prerelease_pattern,
            )
        else:
            self.latest_version = Version(
                vers[f"{self.name}_VER"],
                self.prefix,
                build_suffixes=self.build_suffixes,
                build_pattern=self.build_pattern,
            )
            self.next_version = None

    def refresh(self, out_path: Path | None = None) -> None:
        """Fetch upstream tags and update stable and prerelease versions as needed."""
        owner = self.repo_url.split("/")[3]
        repo = self.repo_url.split("/")[4]
        latest_version, next_version = self._fetch_tags(
            owner=owner,
            repo=repo,
            prefix=self.prefix,
            build_suffixes=self.build_suffixes,
            prerelease_suffixes=self.prerelease_suffixes,
            build_pattern=self.build_pattern,
            prerelease_pattern=self.prerelease_pattern,
            out_path=out_path,
        )

        self.modified = False
        if latest_version != self.latest_version:
            self.latest_version = latest_version
            self.modified = True

        if not next_version and self.next_version and self.requires_next:
            # When PYTHON_VER_NEXT is already 'main', self.next_version parses as
            # an empty Version(); avoid flagging a spurious modification on re-runs.
            already_main = self.name == "PYTHON" and self.next_version.is_empty
            self.next_version = latest_version
            if not already_main:
                self.modified = True

        if next_version and next_version != self.next_version:
            self.next_version = next_version
            self.modified = True

    @staticmethod
    def _fetch_tag_names_api(owner: str, repo: str) -> list[str] | None:
        """Fetch up to 100 tags via the GitHub REST API (avoids 10-entry Atom truncation)."""
        api_url = f"https://api.github.com/repos/{owner}/{repo}/tags?per_page=100"
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "here-be-dragons-updater",
        }
        if token := os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN"):
            headers["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(api_url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            print(
                f"GitHub API tag fetch failed for {owner}/{repo} ({exc}); "
                "falling back to tags.atom",
                file=sys.stderr,
            )
            return None
        if not isinstance(payload, list):
            return None
        return [
            str(entry["name"])
            for entry in payload
            if isinstance(entry, dict) and entry.get("name")
        ]

    @staticmethod
    def _fetch_tags(
        owner: str,
        repo: str,
        prefix: str | None = None,
        build_suffixes: Iterable[str] | None = None,
        prerelease_suffixes: Iterable[str] | None = None,
        out_path: Path | None = None,
        *,
        build_pattern: str | None = None,
        prerelease_pattern: str | None = None,
    ) -> tuple[Version, Version | None]:
        raw_tags: list[str] = []

        # Offline / fixture mode: read cached *_tags.atom when already present on disk.
        cached_atom = (
            out_path / f"{repo.upper()}_tags.atom" if out_path is not None else None
        )
        if cached_atom is not None and cached_atom.exists():
            root = ET.parse(cached_atom).getroot()
            namespaces = {"atom": "http://www.w3.org/2005/Atom"}
            for entry in root.findall("atom:entry", namespaces):
                link = entry.find("atom:link", namespaces)
                if link is None or (href := link.get("href")) is None:
                    continue
                raw_tags.append(href.split("/")[-1])
        else:
            api_tags = Package._fetch_tag_names_api(owner, repo)
            if api_tags:
                raw_tags = api_tags
            else:
                url = f"https://github.com/{owner}/{repo}/tags.atom"
                if cached_atom is None:
                    with tempfile.TemporaryDirectory() as tmpdir:
                        file = Path(tmpdir) / f"{repo.upper()}_tags.atom"
                        urllib.request.urlretrieve(url, file)
                        root = ET.parse(file).getroot()
                else:
                    urllib.request.urlretrieve(url, cached_atom)
                    root = ET.parse(cached_atom).getroot()
                namespaces = {"atom": "http://www.w3.org/2005/Atom"}
                for entry in root.findall("atom:entry", namespaces):
                    link = entry.find("atom:link", namespaces)
                    if link is None or (href := link.get("href")) is None:
                        continue
                    raw_tags.append(href.split("/")[-1])

        versions: list[Version] = []
        for tag in raw_tags:
            try:
                parsed = Version(
                    s=tag,
                    prefix=prefix,
                    build_suffixes=build_suffixes,
                    prerelease_suffixes=prerelease_suffixes,
                    build_pattern=build_pattern,
                    prerelease_pattern=prerelease_pattern,
                )
            except ValueError as exc:
                print(
                    f"Skipping unrecognized tag {tag!r} for {owner}/{repo}: {exc}",
                    file=sys.stderr,
                )
                continue
            if not parsed.is_empty:
                versions.append(parsed)

        if not versions:
            raise ValueError(f"No valid release tags found for {owner}/{repo}")

        versions = sorted(versions, reverse=True)
        max_ver = versions[0]

        if not max_ver.prerelease:
            latest_tag = max_ver
            next_tag = None
        else:
            next_tag = max_ver
            stable_versions = [ver for ver in versions if not ver.prerelease]
            if not stable_versions:
                raise ValueError(f"No stable release tags found for {owner}/{repo}")
            latest_tag = max(stable_versions)

        return latest_tag, next_tag

    def write_env(self, fp: Path | str) -> None:
        """Write the object's versions to the supplied env file path."""
        if self.name == "PYTHON":
            dotenv.set_key(
                fp,
                f"{self.name}_VER_LATEST",
                str(self.latest_version),
                quote_mode="never",
            )
            dotenv.set_key(
                fp,
                "LATEST_TAG",
                f"{self.latest_version.major}.{self.latest_version.minor}.{self.latest_version.patch}",
                quote_mode="never",
            )
            dotenv.set_key(
                fp,
                "LATEST_TAG_SHORT",
                f"{self.latest_version.major}.{self.latest_version.minor}",
                quote_mode="never",
            )

            if self.next_version is None:
                raise ValueError("PYTHON package requires a next_version")

            if self.next_version.suffix is None:
                dotenv.set_key(
                    fp,
                    f"{self.name}_VER_NEXT",
                    "main",
                    quote_mode="never",
                )
                dotenv.set_key(
                    fp,
                    "NEXT_TAG",
                    f"{self.next_version.major}.{self.next_version.minor + 1}.0-dev",
                    quote_mode="never",
                )
                dotenv.set_key(
                    fp,
                    "NEXT_TAG_SHORT",
                    f"{self.next_version.major}.{self.next_version.minor + 1}",
                    quote_mode="never",
                )
            else:
                sep = self.next_version.suffix_sep or ""
                dotenv.set_key(
                    fp,
                    f"{self.name}_VER_NEXT",
                    str(self.next_version),
                    quote_mode="never",
                )
                dotenv.set_key(
                    fp,
                    "NEXT_TAG",
                    f"{self.next_version.major}.{self.next_version.minor}.{self.next_version.patch}{sep}{self.next_version.suffix}",
                    quote_mode="never",
                )
                dotenv.set_key(
                    fp,
                    "NEXT_TAG_SHORT",
                    f"{self.next_version.major}.{self.next_version.minor}",
                    quote_mode="never",
                )

        elif self.requires_next:
            dotenv.set_key(
                fp,
                f"{self.name}_VER_LATEST",
                str(self.latest_version),
                quote_mode="never",
            )
            dotenv.set_key(
                fp,
                f"{self.name}_VER_NEXT",
                str(self.next_version),
                quote_mode="never",
            )
        else:
            dotenv.set_key(
                fp, f"{self.name}_VER", str(self.latest_version), quote_mode="never"
            )


def _parse_configs_versions_env(
    configs: dict[str, Any],
    vers: dict[str, Any],
) -> list[Package]:
    packages: list[Package] = []
    for config in configs.values():
        pkg = Package(config, vers)
        packages.append(pkg)
        print()
        print(pkg.nice_name)
        if pkg.next_version:
            print(f" - latest: {pkg.latest_version} {pkg.latest_version!r}")
            print(f" - next:   {pkg.next_version} {pkg.next_version!r}")
        else:
            print(f" - {pkg.latest_version} {pkg.latest_version!r}")
    return packages


def _refresh_packages(packages: list[Package]) -> None:
    for pkg in packages:
        pkg.refresh()
        if pkg.modified:
            pkg.write_env(VERSIONS_ENV)


def main() -> None:  # pragma: no cover
    configs = json.loads(UPDATE_CONFIG_JSON.read_text(encoding="utf-8"))
    vers = dotenv.dotenv_values(VERSIONS_ENV)

    packages = _parse_configs_versions_env(configs, vers)

    _refresh_packages(packages)


if __name__ == "__main__":  # pragma: no cover
    main()
