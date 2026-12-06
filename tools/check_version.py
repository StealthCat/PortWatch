"""Validate the release and compare it with the integration base when provided."""
import argparse
import re
import subprocess
from pathlib import Path


def read_version(value):
    if not re.fullmatch(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\n?", value):
        raise SystemExit("VERSION must contain a plain semantic version")
    return tuple(map(int, value.strip().split(".")))


def previous(base, path):
    return subprocess.check_output(["git", "show", f"{base}:{path}"]).decode().replace("\r\n", "\n")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base")
    parser.add_argument("--pr", type=int)
    args = parser.parse_args()
    version = Path("VERSION").read_text()
    current = read_version(version)
    notes = Path("CHANGELOG.md").read_text(encoding="utf-8")
    prefix = f"# Changelog\n\n## {version.strip()}\n\n1. "
    if not notes.startswith(prefix):
        raise SystemExit("Expected a numbered changelog entry for VERSION")
    newest = notes[len(prefix):].split("\n## ", 1)[0]
    if not re.search(r"\[PR #(\d+)\]\(https://github\.com/StealthCat/PortWatch/pull/\1\)", newest):
        raise SystemExit("Add the canonical PR link to the newest changelog entry")
    if args.base:
        major, minor, patch = read_version(previous(args.base, "VERSION"))
        if current not in {(major, minor, patch + 1), (major, minor + 1, 0)}:
            raise SystemExit("Expected one patch or minor bump from base")
        history = previous(args.base, "CHANGELOG.md").removeprefix("# Changelog\n\n")
        if not notes.endswith("\n\n" + history):
            raise SystemExit("Preserve the entire prior changelog")
        entry = notes[:-len(history)]
        if args.pr and f"[PR #{args.pr}](https://github.com/StealthCat/PortWatch/pull/{args.pr})" not in entry:
            raise SystemExit("Add the canonical PR link to the new entry")
    print(f"PortWatch {version.strip()} verified")


if __name__ == "__main__":
    main()
