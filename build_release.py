"""Build the two GitHub Release assets for the Polyflow Skill runtime."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import zipfile

from macos.build_launcher import KIT_FILES, PROJECT

SKILL_FILES = ("skills/polyflow/SKILL.md", "skills/polyflow/scripts/polyflow.py")
RELEASE_FILES = (*KIT_FILES, *SKILL_FILES)


def build(version, output):
    if not re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}", version):
        raise ValueError("版本需要采用 major.minor.patch。")
    output.mkdir(parents=True, exist_ok=True)
    archive = output / f"polyflow-{version}.zip"
    with zipfile.ZipFile(archive, "x", compression=zipfile.ZIP_DEFLATED) as package:
        package.writestr("VERSION", version + "\n")
        for relative in RELEASE_FILES:
            source = PROJECT / relative
            if source.resolve(strict=True) != source or not source.is_file():
                raise ValueError(f"发行包需要普通的源码文件：{relative}")
            package.write(source, relative)
    manifest = output / "polyflow-release.json"
    manifest.write_text(json.dumps({
        "version": version,
        "sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
    }, indent=2) + "\n", encoding="utf-8")
    return manifest, archive


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("version")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    for asset in build(args.version, args.output):
        print(asset)
