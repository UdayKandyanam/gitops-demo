"""Tests for scripts/bump-staging-tag.py, the staging image tag bump."""

import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/bump-staging-tag.py"

STAGING_VALUES = """replicaCount: 1

image:
  tag: "0.1.0"

resources:
  requests:
    cpu: 50m
    memory: 64Mi
"""


def write_staging(tmp_path):
    path = tmp_path / "values-staging.yaml"
    path.write_text(STAGING_VALUES)
    return path


def run_script(values_file, tag):
    return subprocess.run(
        [sys.executable, str(SCRIPT), str(values_file), tag],
        capture_output=True,
        text=True,
    )


def test_bump_changes_only_the_tag_line(tmp_path):
    path = write_staging(tmp_path)
    result = run_script(path, "0.2.0")
    assert result.returncode == 0
    assert result.stdout.strip() == "changed=true"
    values = yaml.safe_load(path.read_text())
    assert values["image"]["tag"] == "0.2.0"
    assert values["replicaCount"] == 1
    assert values["resources"]["requests"]["cpu"] == "50m"
    lines = path.read_text().splitlines()
    assert lines[3] == '  tag: "0.2.0"'


def test_bump_to_the_current_tag_changes_nothing(tmp_path):
    path = write_staging(tmp_path)
    result = run_script(path, "0.1.0")
    assert result.returncode == 0
    assert result.stdout.strip() == "changed=false"
    assert path.read_text() == STAGING_VALUES


def test_bump_rejects_a_non_version_tag(tmp_path):
    path = write_staging(tmp_path)
    result = run_script(path, "latest")
    assert result.returncode == 2
    assert "not a plain version" in result.stderr
    assert path.read_text() == STAGING_VALUES


def test_bump_rejects_a_file_with_no_tag_line(tmp_path):
    path = tmp_path / "values-staging.yaml"
    path.write_text("replicaCount: 1\n")
    result = run_script(path, "0.2.0")
    assert result.returncode == 2
    assert "no image tag line" in result.stderr


def test_bump_rejects_missing_arguments():
    result = subprocess.run(
        [sys.executable, str(SCRIPT)], capture_output=True, text=True
    )
    assert result.returncode == 2
    assert "usage" in result.stderr
