"""Bump the platform-api staging image tag.

The workflow in .github/workflows/update-staging-image.yml calls this
with the new tag from a repository dispatch event or a manual run. It
rewrites only the image tag line in charts/platform-api/values-staging.yaml
and leaves the production values file alone, so promotion stays a
separate reviewed change.

Usage: python3 scripts/bump-staging-tag.py <values-file> <new-tag>
"""

import re
import sys
from pathlib import Path

TAG_PATTERN = re.compile(r"^\d+\.\d+\.\d+$")
TAG_LINE = re.compile(r'^(  tag: )"[^"]*"(\s*)$', re.M)


def bump(values_file, new_tag):
    """Set the image tag in a values file. Returns True when it changed."""
    if not TAG_PATTERN.match(new_tag):
        raise ValueError(f"tag {new_tag!r} is not a plain version like 0.2.0")
    path = Path(values_file)
    text = path.read_text()
    match = TAG_LINE.search(text)
    if match is None:
        raise ValueError(f"no image tag line found in {values_file}")
    current_tag = re.search(r'"([^"]*)"', match.group(0)).group(1)
    if current_tag == new_tag:
        return False
    path.write_text(
        TAG_LINE.sub(lambda m: f'{m.group(1)}"{new_tag}"{m.group(2)}', text, count=1)
    )
    return True


def main(argv):
    if len(argv) != 3:
        print("usage: bump-staging-tag.py <values-file> <new-tag>", file=sys.stderr)
        return 2
    try:
        changed = bump(argv[1], argv[2])
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(f"changed={str(changed).lower()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
