"""BUILDKIT_VERSION and the tier2_architecture.md changelog agree.

Review W2 (sync-and-loader-fixes, 2026-12-14): the kit's behaviour changed
after the published 1.0.29 with no version bump and no changelog row, so a
pak repo could not tell which kit refuses a ``lib/`` SDK jar. The newest
"Buildkit X.Y.Z" named in the changelog is the version the constant carries.
"""
from __future__ import annotations

import re
from pathlib import Path

from vcfcf_managementpacks.buildkit import BUILDKIT_VERSION

_DOC = Path(__file__).resolve().parents[2] / "knowledge" / "context" / "tier2_architecture.md"


def _version(v: str) -> tuple:
    return tuple(int(x) for x in v.split("."))


def test_buildkit_version_is_the_newest_in_the_changelog():
    text = _DOC.read_text(encoding="utf-8")
    changelog = text[text.index("## Changelog"):]
    named = re.findall(r"\*\*Buildkit (\d+\.\d+\.\d+)", changelog)
    assert named, "no 'Buildkit X.Y.Z' row in the changelog"
    assert BUILDKIT_VERSION == max(named, key=_version)


def test_the_lib_jar_refusal_is_in_1_0_30():
    assert _version(BUILDKIT_VERSION) >= (1, 0, 30)
    assert "**Buildkit 1.0.30:" in _DOC.read_text(encoding="utf-8")
