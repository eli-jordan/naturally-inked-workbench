"""Which restic the app runs, and installing the pinned release
(workspace-backup spec, *Scope and decisions*, restic binary; plan, PR 2).

Downloads are faked: ``fetch`` writes the bytes a URL would serve. Every test
passes ``home`` under ``tmp_path``, and the real home is checked to be
untouched after each (plan, P2).
"""

from __future__ import annotations

import bz2
import hashlib
import io
import sys
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Literal

import pytest

from etsy_listings.core.backup.binary import (
    RESTIC_BINARY_ENV_VAR,
    RESTIC_VERSION,
    ReleaseAsset,
    ResticBinaries,
    ResticInstallError,
)
from etsy_listings.core.user_directory import user_directory

from tests.support.environment import clear_env

BINARY = b"#!restic 0.19.1 stand-in\n"
MEMBER = f"restic_{RESTIC_VERSION}_test.exe"


@pytest.fixture(autouse=True)
def real_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """What ``Path.home()`` answers; every test must leave it uncreated."""
    home = tmp_path / "real-home"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    clear_env(monkeypatch, RESTIC_BINARY_ENV_VAR)
    yield home
    assert not home.exists()


def _zip(member: str = MEMBER, data: bytes = BINARY) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("README.md", b"not the binary")
        archive.writestr(member, data)
    return buffer.getvalue()


class _Served:
    """A fake download: every URL serves ``archive``, and each fetch is counted."""

    def __init__(self, archive: bytes, error: str | None = None) -> None:
        self.archive = archive
        self.error = error
        self.urls: list[str] = []

    def __call__(self, url: str, target: Path) -> None:
        self.urls.append(url)
        target.write_bytes(self.archive)
        if self.error is not None:
            raise OSError(self.error)


def _asset(archive: bytes, unpack: Literal["zip", "bz2"] = "zip") -> ReleaseAsset:
    digest = hashlib.sha256(archive).hexdigest()
    return ReleaseAsset(f"restic_{RESTIC_VERSION}_test.{unpack}", digest, MEMBER, unpack)


def test_the_user_directory_defaults_to_the_real_home(real_home: Path) -> None:
    assert user_directory() == real_home / ".etsy-listings"


def test_installing_unpacks_the_pinned_binary_once_under_the_user_directory(tmp_path: Path) -> None:
    served = _Served(_zip())
    binaries = ResticBinaries(home=tmp_path, fetch=served, asset=_asset(served.archive))
    assert binaries.locate(None) is None
    assert not (tmp_path / ".etsy-listings").exists()

    installed = binaries.ensure(None)

    assert installed.parent == tmp_path / ".etsy-listings" / "restic" / RESTIC_VERSION
    assert {path.name: path.read_bytes() for path in installed.parent.iterdir()} == {
        installed.name: BINARY
    }
    assert binaries.locate(None) == binaries.ensure(None) == binaries.install() == installed
    assert served.urls == [
        f"https://github.com/restic/restic/releases/download/v{RESTIC_VERSION}"
        f"/restic_{RESTIC_VERSION}_test.zip"
    ]


def test_a_bz2_release_unpacks_to_an_executable(tmp_path: Path) -> None:
    archive = bz2.compress(BINARY)

    installed = ResticBinaries(
        home=tmp_path, fetch=_Served(archive), asset=_asset(archive, "bz2")
    ).install()

    assert installed.read_bytes() == BINARY
    if sys.platform != "win32":
        assert installed.stat().st_mode & 0o111


@pytest.mark.parametrize(
    ("published", "served", "reason"),
    [
        (_zip(), _Served(_zip(data=b"something else")), "SHA-256"),
        (_zip("restic_other.exe"), _Served(_zip("restic_other.exe")), "does not contain"),
        (_zip(), _Served(b"partial", error="connection reset"), "connection reset"),
    ],
    ids=["tampered", "another-member", "offline"],
)
def test_a_failed_install_says_why_and_leaves_nothing(
    tmp_path: Path, published: bytes, served: _Served, reason: str
) -> None:
    binaries = ResticBinaries(home=tmp_path, fetch=served, asset=_asset(published))

    with pytest.raises(ResticInstallError, match=reason):
        binaries.install()

    assert binaries.installed() is None
    assert list(binaries.root.iterdir()) == []


def test_an_install_that_loses_the_race_answers_with_the_winners_binary(tmp_path: Path) -> None:
    served = _Served(_zip())

    def another_install_finishes_first(url: str, target: Path) -> None:
        binaries.pinned.parent.mkdir(parents=True)
        binaries.pinned.write_bytes(b"the winner's restic")
        served(url, target)

    binaries = ResticBinaries(
        home=tmp_path, fetch=another_install_finishes_first, asset=_asset(served.archive)
    )

    assert binaries.install().read_bytes() == b"the winner's restic"
    assert [path.name for path in binaries.root.iterdir()] == [RESTIC_VERSION]


def test_the_environment_variable_wins_over_the_setting_and_the_setting_over_a_download(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The process environment overrides the workspace's files, as it does for
    credentials, which is how CI points tests at its download (plan, P3)."""
    own, ci = tmp_path / "bin" / "restic", tmp_path / "ci" / "restic"
    binaries = ResticBinaries(home=tmp_path, fetch=_Served(b""), asset=_asset(b""))

    assert binaries.locate(own) == binaries.ensure(own) == own
    monkeypatch.setenv(RESTIC_BINARY_ENV_VAR, str(ci))
    assert binaries.locate(own) == ci


@pytest.mark.parametrize(
    ("system", "machine", "suffix"),
    [
        ("Windows", "AMD64", "windows_amd64.zip"),
        ("Linux", "x86_64", "linux_amd64.bz2"),
        ("Darwin", "arm64", "darwin_arm64.bz2"),
        ("Linux", "aarch64", None),
    ],
)
def test_each_supported_platform_downloads_its_own_release(
    tmp_path: Path, system: str, machine: str, suffix: str | None
) -> None:
    served = _Served(b"not the pinned archive")
    binaries = ResticBinaries(home=tmp_path, fetch=served, system=system, machine=machine)
    refusal = "SHA-256" if suffix else f"No pinned restic for {system} {machine}"

    with pytest.raises(ResticInstallError, match=refusal):
        binaries.install()

    assert [url.rsplit("/", 1)[1] for url in served.urls] == (
        [f"restic_{RESTIC_VERSION}_{suffix}"] if suffix else []
    )
