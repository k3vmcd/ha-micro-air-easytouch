"""The release script tags the right code and writes the right notes."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent.parent / "scripts" / "release"
MANIFEST = "custom_components/micro_air_easytouch/manifest.json"

# Stands in for GitHub: lists the releases, has none under the new tag yet,
# and records how the draft is created.
GH = """#!/usr/bin/env bash
case "$1 $2" in
  api*) cat releases.json ;;
  "release view") exit 1 ;;
  "release create") printf '%s\\n' "${@:3}" > created ;;
esac
"""


def git(folder: Path, *arguments: str) -> str:
    """Run Git and return what it prints."""
    identity = ("-c", "user.name=Test", "-c", "user.email=test@example.com")
    return subprocess.run(
        ["git", *identity, *arguments],
        cwd=folder,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


@pytest.fixture
def repository(tmp_path: Path) -> Path:
    """A clone with the release script and an unreleased manifest."""
    folder = tmp_path / "clone"
    (folder / "scripts").mkdir(parents=True)
    shutil.copy(SCRIPT, folder / "scripts")
    manifest = folder / MANIFEST
    manifest.parent.mkdir(parents=True)
    manifest.write_text('{\n  "version": "0.0.0"\n}\n')
    git(tmp_path, "init", "--quiet", "--bare", "origin")
    git(folder, "init", "--quiet", "--initial-branch", "main")
    git(folder, "remote", "add", "origin", (tmp_path / "origin").as_uri())
    git(folder, "add", "scripts", "custom_components")
    git(folder, "commit", "--quiet", "--message", "Start")
    commands = tmp_path / "bin"
    commands.mkdir()
    (commands / "gh").write_text(GH)
    (commands / "gh").chmod(0o755)
    return folder


def release(
    repository: Path, version: str, published: list[str], branch: str = "main"
) -> subprocess.CompletedProcess[str]:
    """Run the script as the workflow does on a branch."""
    (repository / "releases.json").write_text(
        json.dumps([{"tag_name": name, "draft": False} for name in published])
    )
    return subprocess.run(
        [repository / "scripts" / "release", version],
        check=False,
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "PATH": f"{repository.parent / 'bin'}:{os.environ['PATH']}",
            "GITHUB_REF_NAME": branch,
            "GITHUB_REPOSITORY": "owner/repository",
        },
    )


@pytest.mark.parametrize(
    ("version", "published", "tag", "start"),
    [
        ("beta", ["v0.4.0", "v0.4.0b2", "v0.3.0"], "v0.5.0b1", "v0.4.0"),
        ("beta", ["v0.5.0b1", "v0.4.0", "v0.3.0"], "v0.5.0b2", "v0.4.0"),
        ("next", ["v0.5.0b1", "v0.4.0", "v0.3.0"], "v0.5.0", "v0.4.0"),
        ("next", ["v0.9.0", "v0.10.0"], "v0.11.0", "v0.10.0"),
        ("0.4.1", ["v0.5.0", "v0.4.0", "v0.3.0"], "v0.4.1", "v0.4.0"),
        ("0.1.0", ["experimental"], "v0.1.0", None),
    ],
)
def test_notes_start_at_last_full_release(
    repository: Path, version: str, published: list[str], tag: str, start: str | None
) -> None:
    """The notes list only what changed since the last full release."""
    result = release(repository, version, published)
    assert result.returncode == 0, result.stderr

    created = (repository / "created").read_text().splitlines()
    assert created[0] == tag
    assert "--notes" not in created
    if start is None:
        assert "--notes-start-tag" not in created
    else:
        assert created[created.index("--notes-start-tag") + 1] == start


def test_pre_release_from_a_branch(repository: Path) -> None:
    """A branch gets the next pre-release, with its own code and name."""
    git(repository, "switch", "--quiet", "--create", "feat/example")
    git(repository, "commit", "--quiet", "--allow-empty", "--message", "Change")
    head = git(repository, "rev-parse", "HEAD")

    published = ["v0.5.0b2", "v0.4.0"]
    result = release(repository, "beta", published, "feat/example")
    assert result.returncode == 0, result.stderr

    created = (repository / "created").read_text().splitlines()
    assert created[0] == "v0.5.0b3"
    assert "--prerelease" in created
    assert created[created.index("--notes-start-tag") + 1] == "v0.4.0"
    notes = created[created.index("--notes") + 1]
    assert "`feat/example`" in notes
    assert "owner/repository/compare/main...v0.5.0b3" in notes
    origin = repository.parent / "origin"
    assert git(origin, "rev-parse", "v0.5.0b3^") == head
    assert '"version": "0.5.0b3"' in git(origin, "show", f"v0.5.0b3:{MANIFEST}")


@pytest.mark.parametrize("version", ["next", "0.4.1"])
def test_full_release_only_from_main(repository: Path, version: str) -> None:
    """A branch can't become a full release, even with a typed version."""
    result = release(repository, version, ["v0.4.0"], "feat/example")

    assert result.returncode == 1
    assert "must come from main" in result.stderr
    assert not (repository / "created").exists()
    assert not git(repository.parent / "origin", "tag")


def test_leftover_tag(repository: Path) -> None:
    """A tag without a release is used again only for the same code."""
    head = git(repository, "rev-parse", "HEAD")
    assert release(repository, "beta", ["v0.4.0"]).returncode == 0
    git(repository, "tag", "--delete", "v0.5.0b1")
    git(repository, "reset", "--quiet", "--hard", head)
    (repository / "created").unlink()

    assert release(repository, "beta", ["v0.4.0"]).returncode == 0
    assert (repository / "created").exists()
    (repository / "created").unlink()

    git(repository, "commit", "--quiet", "--allow-empty", "--message", "Change")
    result = release(repository, "beta", ["v0.4.0"], "feat/example")
    assert result.returncode == 1
    assert "already exists with other code" in result.stderr
    assert not (repository / "created").exists()
