"""The release script starts the notes at the right version."""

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
    tmp_path: Path, version: str, published: list[str], tag: str, start: str | None
) -> None:
    """The notes list only what changed since the last full release."""
    (tmp_path / "scripts").mkdir()
    shutil.copy(SCRIPT, tmp_path / "scripts")
    manifest = tmp_path / MANIFEST
    manifest.parent.mkdir(parents=True)
    manifest.write_text('{\n  "version": "0.0.0"\n}\n')
    (tmp_path / "releases.json").write_text(
        json.dumps([{"tag_name": name, "draft": False} for name in published])
    )
    commands = tmp_path / "bin"
    commands.mkdir()
    for name, content in (("gh", GH), ("git", "#!/usr/bin/env bash\n")):
        (commands / name).write_text(content)
        (commands / name).chmod(0o755)

    subprocess.run(
        [tmp_path / "scripts" / "release", version],
        check=True,
        env={**os.environ, "PATH": f"{commands}:{os.environ['PATH']}"},
    )

    created = (tmp_path / "created").read_text().splitlines()
    assert created[0] == tag
    if start is None:
        assert "--notes-start-tag" not in created
    else:
        assert created[created.index("--notes-start-tag") + 1] == start
