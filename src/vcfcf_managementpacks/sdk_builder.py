"""sdk_builder.py — Tier 2 SDK adapter build pipeline.

Implements steps 1-13 of the design plan (knowledge/designs/tier2-mp-architecture-plan.md):
  1. Load adapter.yaml metadata
  2. Detect JDK on PATH
  3. Build classpath from adapter_runtime/ + project lib/*.jar
  4. Compile src/**/*.java into a temp build dir
  5. Generate adapter.properties (ENTRYCLASS + KINDKEY)
  6. Package adapter JAR via jar cf
  7. Copy describe.xml, resources, icons into adapter conf directory
  8. Collect runtime deps for lib/ (framework JAR only; SDK JARs stay off-pak)
  9. Assemble adapters.zip (SDK pak structure)
 10. Generate manifest.txt (SDK format; no adapters: field)
 11. Write outer .pak ZIP under dist/
 12. Run pak-compare against SDK reference paks (or log warning if none found)

Pak structure produced (SDK format — differs from MPB Tier 1):
  dist/vcfcf_<adapter_kind>.<version>.<build>.pak   [outer ZIP]
    manifest.txt                                      [JSON metadata]
    eula.txt                                          [MIT license text, or adapter.yaml eula_file]
    adapters.zip                                      [inner ZIP]
      manifest.txt                                    [JSON — same format as outer]
      eula.txt
      resources/resources.properties
      <adapter_kind>.jar                              [entry JAR at root]
        adapter.properties                            [ENTRYCLASS + KINDKEY]
        com/vcfcf/adapters/<name>/...                 [compiled classes]
      <adapter_kind>/
        conf/
          describe.xml
          logging.properties                          [<package>=INFO, #313]
          resources/resources.properties
        lib/
          vcfcf-adapter-base.jar                      [framework]
          vcfcf-adapter-base-LICENSE.txt              [factory MIT LICENSE; only with eula_file, #336]
          aria-ops-core-<ver>.jar                     [v1 adapters only — see below]
          [project lib/*.jar if any]

Key design decisions:
  - vrops-adapters-sdk-*.jar resolves from the appliance classpath at runtime
    (proven by C2 install test, build 42, devel + prod, 2026-06-09 — see
    knowledge/context/investigations/c2_no_sdk_jar_install_test.md).  It is kept on the
    javac compile classpath but is NEVER bundled in pak lib/.
  - aria-ops-core is NOT on the appliance shared classpath.  It must be bundled
    for any adapter whose compiled classes reference com.vmware.tvs.* (v1 adapters
    that have not yet been migrated to framework v2).  v2 adapters that extend
    VcfCfAdapter directly have no TVS dependency and do NOT bundle aria-ops-core.
    This is auto-detected by scanning the compiled class bytecode.  See
    _needs_aria_ops_core() for the detection logic.
  - vcfcf-adapter-base.jar ships in the pak's lib/ (our framework).
  - alive_common.jar / alive_platform.jar are on the shared classpath — NOT bundled.
  - No design.json, no template.json, no adapters: field in manifest (Tier 1 only).
  - Outer pak manifest uses adapter_kinds: [...] (no adapters: key).
"""
from __future__ import annotations

import contextlib
import glob
import hashlib
import html
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Dict, List, NamedTuple, Optional, Tuple

try:
    import yaml as _yaml
    _YAML_AVAILABLE = True
except ImportError:
    _YAML_AVAILABLE = False

# From vcfcf_core, not vcfcf_supermetrics: this module is imported by
# build-buildkit (_factory_source_commit), which runs with only PyYAML
# installed, and the wrapper package's import chain reaches requests.
from vcfcf_core.supermetrics import crossref as _crossref
from vcfcf_core.naming import (
    FACTORY_PREFIX,
    FACTORY_PREFIX_LABEL,
    LEGACY_FACTORY_PREFIX_LABEL,
    MIGRATE_COMMAND,
    has_factory_prefix,
    has_legacy_prefix,
    id_basis_name,
    is_factory_name,
)
# Stock content id guard (#345): baseline, allowlist and check. In the
# sdk-buildkit this is the flat stock_ids.py beside its baseline file.
from vcfcf_core.stock_ids import guard as _stock_ids
# Built-pak content gate (2026-11-14): empty or dangling localization
# entries, and content ids defined twice. In the sdk-buildkit this is the
# flat pak_content.py.
from vcfcf_core.packaging import pak_content as _pak_content
# The java.util.Properties reader the localization bundles are checked with.
from vcfcf_core import java_properties as _jprops

from .sdk_project import (
    CONTENT_NAMING_DEFAULT,
    DEFAULT_VENDOR,
    CONTENT_NAMING_UNPREFIXED,
    LOG4J_LEVELS,
    SdkProjectDef,
    SdkProjectError,
    adapter_class_name,
    load_sdk_project,
)

# ---------------------------------------------------------------------------
# Paths relative to this module
# ---------------------------------------------------------------------------

_HERE = Path(__file__).parent
# _REPO_ROOT: the actual factory repo root (two levels above this file after
# the src/ reorg: src/vcfcf_managementpacks/sdk_builder.py -> repo root).
_REPO_ROOT = _HERE.parent.parent
_ADAPTER_RUNTIME_DIR = _HERE / "adapter_runtime"
_ADAPTER_FRAMEWORK_SRC_DIR = _HERE / "adapter_framework" / "src"

# Deterministic, all-zero factory "system" UUID used for fields the platform
# parses as a UUID but that don't correspond to any real user account (e.g.
# a bundled SuperMetric's modifiedBy at pak-import time — the platform has
# no per-import "who ran this install" identity to attribute it to). Same
# convention already used for _OWNER_UUID (the dashboard-bundle owner) below.
# Using a valid-but-empty UUID here (rather than "") avoids 37
# SuperMetricImportParam.readUUID "Invalid UUID string:" ERROR log lines per
# install — cosmetic, but silences real log noise investigators would
# otherwise have to re-triage each time. See the build-9 addendum in
# knowledge/context/investigations/sdk_pak_content_import_gap.md.
_FACTORY_SYSTEM_UUID = "00000000-0000-0000-0000-000000000000"
_LICENSE_PATH = _REPO_ROOT / "LICENSE"


def _find_stale_framework_sources(output_jar: Path, sources: List[Path]) -> List[Path]:
    """Return the subset of ``sources`` newer (by mtime) than ``output_jar``.

    Empty list means the jar is up to date with every source file.
    """
    jar_mtime = output_jar.stat().st_mtime
    return [s for s in sources if s.stat().st_mtime > jar_mtime]


# Manifest attributes stamped into vcfcf-adapter-base.jar (issue #214), read
# back by VcfCfAdapter at configure and printed by build-sdk.
_FRAMEWORK_TITLE = "vcfcf-adapter-base"
_FRAMEWORK_COMMIT_ATTR = "X-Vcfcf-Source-Commit"
# sha256 of the SDK jar the framework was compiled against (#343 review W2):
# _ensure_framework_jar rebuilds a jar whose value is not the current primary
# jar's, so a jar compiled against a jar a release build refuses is never
# reused. "unknown" when the jar could not be hashed (build-framework.sh with
# no hash tool), which never matches.
_FRAMEWORK_SDK_SHA_ATTR = "X-Vcfcf-Sdk-Sha256"


def _framework_version() -> str:
    """The framework version to stamp: the buildkit version.

    In the sdk-buildkit the kit's VERSION file (written by assemble_buildkit);
    in the factory the BUILDKIT_VERSION constant, read as text from
    buildkit.py beside this module (not imported: the kit ships no
    buildkit.py). "unknown" when neither is readable.
    """
    kit_version = _HERE / "VERSION"
    if kit_version.is_file():
        v = kit_version.read_text(encoding="utf-8").strip()
        return v or "unknown"
    bk = _HERE / "buildkit.py"
    if bk.is_file():
        m = re.search(r'^BUILDKIT_VERSION\s*=\s*"([^"]+)"',
                      bk.read_text(encoding="utf-8"), re.MULTILINE)
        if m:
            return m.group(1)
    return "unknown"


def _framework_source_commit() -> str:
    """The factory commit the framework source came from.

    In the sdk-buildkit the kit's SOURCE_COMMIT file (written by
    assemble_buildkit from the factory checkout it was cut from); never git
    here, because the kit runs inside a pak repo whose HEAD is the pak's
    commit, not the framework's. In the factory, ``git rev-parse HEAD`` with
    ``-dirty`` appended when the framework source has uncommitted changes.
    "unknown" when neither is available.
    """
    if (_HERE / "VERSION").is_file():
        sc = _HERE / "SOURCE_COMMIT"
        if sc.is_file():
            v = sc.read_text(encoding="utf-8").strip()
            return v or "unknown"
        return "unknown"
    return _git_source_commit(_REPO_ROOT, _ADAPTER_FRAMEWORK_SRC_DIR)


def _git_source_commit(repo_root: Path, source_dir: Path) -> str:
    """``git rev-parse HEAD`` of ``repo_root``, ``-dirty`` appended when
    ``source_dir`` has uncommitted changes, ``unknown`` without git or on any
    git failure. Shared by the jar stamp and buildkit's SOURCE_COMMIT."""
    git = shutil.which("git")
    if git is None:
        return "unknown"
    try:
        head = subprocess.run(
            [git, "-C", str(repo_root), "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=30,
        )
        if head.returncode != 0 or not head.stdout.strip():
            return "unknown"
        commit = head.stdout.strip()
        dirty = subprocess.run(
            [git, "-C", str(repo_root), "status", "--porcelain", "--",
             str(source_dir)],
            capture_output=True, text=True, timeout=30,
        )
        if dirty.returncode == 0 and dirty.stdout.strip():
            commit += "-dirty"
        return commit
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def _framework_manifest_text(sdk_sha: str) -> str:
    """Manifest lines for ``jar cfm`` (the tool adds Manifest-Version).
    ``sdk_sha`` is the sha256 of the SDK jar the classes were compiled
    against."""
    return (
        f"Implementation-Title: {_FRAMEWORK_TITLE}\n"
        f"Implementation-Version: {_framework_version()}\n"
        "Implementation-Vendor: VCF Content Factory\n"
        f"{_FRAMEWORK_COMMIT_ATTR}: {_framework_source_commit()}\n"
        f"{_FRAMEWORK_SDK_SHA_ATTR}: {sdk_sha}\n"
    )


def _framework_manifest_attrs(jar: Path) -> Optional[Dict[str, str]]:
    """The main attributes of a built framework jar's manifest, or None when
    it has no readable manifest."""
    try:
        with zipfile.ZipFile(jar) as zf:
            raw = zf.read("META-INF/MANIFEST.MF").decode("utf-8", "replace")
    except (OSError, KeyError, zipfile.BadZipFile):
        return None
    attrs = {}
    for line in raw.replace("\r\n", "\n").replace("\n ", "").splitlines():
        if ": " in line:
            k, v = line.split(": ", 1)
            attrs[k.strip()] = v.strip()
    return attrs


def _framework_jar_label(jar: Path) -> str:
    """``vcfcf-adapter-base <version> (source <commit>)`` from a built jar.

    Reads the jar's manifest; a jar built before issue #214 carries none of
    the attributes and is reported as such.
    """
    attrs = _framework_manifest_attrs(jar)
    if attrs is None:
        return f"{jar.name} (no readable manifest)"
    version = attrs.get("Implementation-Version")
    if version is None:
        return f"{jar.name} (unversioned: built before the framework manifest stamp)"
    title = attrs.get("Implementation-Title", _FRAMEWORK_TITLE)
    commit = attrs.get(_FRAMEWORK_COMMIT_ATTR, "unknown")
    return f"{title} {version} (source {commit})"


def _framework_jar_sdk_mismatch(output_jar: Path) -> Optional[str]:
    """Why an existing framework jar was not compiled against the current
    primary SDK jar (#343 review W2), or None when it was, or when there is no
    primary jar to compare with (the build then fails on the missing jar).

    A jar with no X-Vcfcf-Sdk-Sha256 (built before 1.0.28) does not match:
    which jar compiled it is unknown.
    """
    compile_jar = _primary_compile_jar()
    if compile_jar is None:
        return None
    try:
        current = _sha256_of(compile_jar)
    except OSError:
        current = None
    attrs = _framework_manifest_attrs(output_jar) or {}
    built_for = attrs.get(_FRAMEWORK_SDK_SHA_ATTR, "").strip().lower()
    if current is not None and built_for == current:
        return None
    was = (f"sha256 {built_for[:12]}" if built_for and built_for != "unknown"
           else "an unrecorded SDK jar")
    now = f"sha256 {current[:12]}" if current else "an unreadable file"
    return (f"it was compiled against {was}, and the primary SDK jar "
            f"{compile_jar.name} is {now}")


def _ensure_framework_jar() -> None:
    """Compile the framework source into vcfcf-adapter-base.jar if needed.

    In the factory the jar is pre-built and committed to adapter_runtime/.
    In the sdk-buildkit tarball the jar is NOT shipped (to avoid stale-binary
    drift) — instead adapter_framework/src/ is bundled and compiled here on
    first use against the consumer-supplied SDK jar (VCFCF_SDK_JAR / --sdk-jar).

    This is a no-op ONLY when adapter_runtime/vcfcf-adapter-base.jar already
    exists AND no file under adapter_framework/src/ is newer than it AND its
    manifest's X-Vcfcf-Sdk-Sha256 is the sha256 of the primary SDK jar this
    run compiles against (fresh jar — factory mode with a jar built from the
    current source, or a previous build in the same consumer session). The
    sha check (#343 review W2) stops a release build reusing a framework jar
    a hand build compiled against another (perhaps refused) SDK jar; it
    applies in every mode.

    If the jar exists but is STALE (any .java file under
    adapter_framework/src/ has a newer mtime), it is rebuilt from the
    current source tree — a silent no-op on stale input would ship a pak
    that carries an old framework binary despite reviewed source changes
    (the silent-downgrade failure mode; see synology build 23 containment
    proof). If the source tree is not present in this context (e.g. a
    runtime-only distribution that ships the jar but not adapter_framework/
    src/), the jar cannot be rebuilt and is used as-is; a jar compiled
    against another SDK jar is then a warning, or an error in a release
    build.

    Raises SdkBuildError if the source tree is present but compilation fails,
    or if neither the jar nor the source tree can be found, or if the jar is
    stale and cannot be rebuilt (e.g. no SDK jar / no javac available).
    """
    output_jar = _ADAPTER_RUNTIME_DIR / "vcfcf-adapter-base.jar"
    src_dir = _ADAPTER_FRAMEWORK_SRC_DIR

    if output_jar.is_file():
        sources = sorted(src_dir.rglob("*.java")) if src_dir.is_dir() else []
        mismatch = _framework_jar_sdk_mismatch(output_jar)
        if not sources:
            # No source tree to rebuild from (e.g. a runtime-only
            # distribution). Use the jar as shipped.
            if mismatch is not None:
                msg = (f"{output_jar.name} cannot be rebuilt (no framework "
                       f"source at {src_dir}), and {mismatch}.")
                if _sdk_jar_release_mode():
                    raise SdkBuildError(
                        f"{msg} A release build ships only a framework jar "
                        "compiled against a known SDK jar (#343).")
                print(f"  WARNING: framework: {msg}", file=sys.stderr)
            return
        stale = _find_stale_framework_sources(output_jar, sources)
        if not stale and mismatch is None:
            return  # jar is fresh — nothing to do
        if stale:
            print(
                f"  framework: {output_jar.name} is STALE — "
                f"{len(stale)} source file(s) newer than the jar "
                f"(e.g. {stale[0].relative_to(src_dir)}); rebuilding...",
                file=sys.stderr,
            )
        else:
            print(
                f"  framework: {output_jar.name} is STALE — {mismatch}; "
                "rebuilding...",
                file=sys.stderr,
            )
    else:
        if not src_dir.is_dir():
            raise SdkBuildError(
                f"vcfcf-adapter-base.jar not found at {output_jar} and framework "
                f"source tree not found at {src_dir}.\n"
                "This indicates a corrupt or incomplete sdk-buildkit installation.\n"
                "Re-download the kit: "
                "gh release download sdk-buildkit-v1 --repo sentania-labs/vcf-content-factory "
                "--pattern 'sdk-buildkit-*.tgz'"
            )

        # Locate all .java sources under adapter_framework/src/
        sources = sorted(src_dir.rglob("*.java"))
        if not sources:
            raise SdkBuildError(
                f"Framework source tree at {src_dir} contains no .java files.\n"
                "Re-download the sdk-buildkit tarball."
            )

    # Determine the compile classpath — SDK jar only (matches build-framework.sh)
    sdk_jar_env = os.environ.get("VCFCF_SDK_JAR", "").strip()
    if sdk_jar_env:
        sdk_jar_path = Path(sdk_jar_env)
        if not sdk_jar_path.is_file():
            raise SdkBuildError(
                f"VCFCF_SDK_JAR={sdk_jar_env!r} — file not found.\n"
                "Cannot compile framework source without the SDK jar."
            )
        fw_classpath = str(sdk_jar_path)
    else:
        # Check adapter_runtime/ for the SDK jar (factory/local-dev mode)
        sdk_jar = _primary_sdk_jar()
        if sdk_jar is None:
            raise SdkBuildError(
                "Cannot compile framework source: vrops-adapters-sdk-*.jar not found "
                "in adapter_runtime/ and VCFCF_SDK_JAR is not set.\n"
                "Supply the SDK jar via --sdk-jar or VCFCF_SDK_JAR before building.\n"
                + _SDK_JAR_HOWTO
            )
        fw_classpath = str(sdk_jar)

    javac = shutil.which("javac")
    if javac is None:
        raise SdkBuildError(
            "javac not found on PATH — cannot compile framework source.\n"
            + _JDK_HOWTO
        )
    _require_javac_reads_jar(javac, Path(fw_classpath))

    jar_tool = shutil.which("jar")
    if jar_tool is None:
        raise SdkBuildError(
            "jar tool not found on PATH — cannot package framework jar.\n"
            "Ensure the JDK bin directory (which contains 'jar') is on PATH."
        )

    print(
        f"  framework: compiling {len(sources)} source file(s) from {src_dir} ...",
        file=sys.stderr,
    )

    with tempfile.TemporaryDirectory(prefix="vcfcf-framework-build-") as tmpdir:
        build_dir = Path(tmpdir) / "classes"
        build_dir.mkdir()

        cmd = [
            javac,
            "--release", str(_JAVA_RELEASE),  # Java 11 API only (issue #252)
            "-proc:none",  # no classpath annotation processors (sdk-runtime#1)
            "-cp", fw_classpath,
            "-d", str(build_dir),
        ] + [str(s) for s in sources]
        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.returncode != 0:
            raise SdkBuildError(
                f"Framework compilation failed:\n{result.stderr}\n{result.stdout}\n"
                "If errors mention com.vmware.tvs.* or alive* symbols this is a "
                "clean-room wall violation — report as a TOOLSET GAP."
            )

        # Package the compiled classes into vcfcf-adapter-base.jar, with the
        # framework version and source commit in the manifest (issue #214).
        _ADAPTER_RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
        manifest = Path(tmpdir) / "MANIFEST.txt"
        manifest.write_text(_framework_manifest_text(_sha256_of(Path(fw_classpath))),
                            encoding="utf-8")
        cmd_jar = [jar_tool, "cfm", str(output_jar), str(manifest),
                   "-C", str(build_dir), "."]
        result_jar = subprocess.run(cmd_jar, capture_output=True, text=True)
        if result_jar.returncode != 0:
            raise SdkBuildError(
                f"Framework jar packaging failed:\n{result_jar.stderr}\n{result_jar.stdout}"
            )

    sz = output_jar.stat().st_size
    print(
        f"  framework: built {output_jar.name} ({sz // 1024} KB), "
        f"{_framework_jar_label(output_jar)}",
        file=sys.stderr,
    )


def _read_license() -> str:
    """Return the contents of the repo LICENSE file.

    Falls back to an empty string (with a printed warning) if the file
    does not exist so the build does not crash over a missing license file.
    """
    if _LICENSE_PATH.is_file():
        return _LICENSE_PATH.read_text(encoding="utf-8")
    print(
        f"  WARNING: LICENSE file not found at {_LICENSE_PATH}; "
        "writing empty eula.txt.",
        file=sys.stderr,
    )
    return ""

# JARs that ship in every pak's lib/ — framework only by default.
# vrops-adapters-sdk is on the appliance shared classpath and is NEVER bundled
# (proven by C2 test — see knowledge/context/investigations/c2_no_sdk_jar_install_test.md).
# aria-ops-core is conditionally bundled for v1 adapters that reference
# com.vmware.tvs.* — detected automatically at build time via _needs_aria_ops_core().
_FRAMEWORK_JAR_PATTERN = "vcfcf-adapter-base.jar"
_ARIA_OPS_CORE_PATTERN = "aria-ops-core-*.jar"
# Second compile target (issue #211). The shipped compile target stays the
# 9.0.2 jar (vrops-adapters-sdk-9.0.2.0.25137845.jar, or the 9.0.2.0200
# rebuild of it; formerly vrops-adapters-sdk-2.2.jar). Every build-sdk, validate-sdk and
# build-framework.sh run also compiles the source against this jar and fails
# on anything that does not resolve there (a class 9.1.1 dropped, a changed
# signature). It sits beside the primary jar in adapter_runtime/ but must
# never join the primary classpath: a merged classpath resolves a class that
# exists in only one jar, which is exactly the drift this check exists to
# catch. The primary classpath therefore takes exactly one SDK jar
# (_primary_sdk_jar): any second vrops-adapters-sdk*.jar in adapter_runtime/
# or adapter_runtime/lib/, whatever its name (the appliance calls it plain
# vrops-adapters-sdk.jar), is an error, not a silent classpath entry.
# Its class files are Java 25 (major 69), so the pass needs JDK 25+; a JDK 17
# javac rejects them with "class file has wrong version 69.0".
# Several compatibility legs (issue #252, RULE-019): one per supported line.
# The legs are the primary SDK jar (the 9.0 line, compiled again at
# --release 17, nothing kept) plus every jar named in _SDK_COMPAT_JAR_NAMES
# that sits in adapter_runtime/, or, when any jar is given explicitly
# (--sdk-compat-jar, repeatable, VCFCF_SDK_COMPAT_JARS or the one-jar
# VCFCF_SDK_COMPAT_JAR; they add up), the primary jar plus exactly those.
# A jar is matched to its line by sha256 (_SDK_COMPAT_LINES, the
# PROVENANCE.md values). Each leg compiles with --release <its line's
# collector Java>, read from the jar's class-file version (8.18.7: 55 -> 11,
# 9.0.2: 61 -> 17, 9.1.1.0100: 69 -> 25), on a JDK at least that new, so each
# line's own class library is checked. Every known line is expected: a line
# no supplied jar covers prints the SKIPPED box, and fails a required run,
# unless VCFCF_SDK_COMPAT_LEGS narrows the expected set (factory CI's
# one-jar matrix rows).
#
# File names (2026-11-11): vrops-adapters-sdk-<version>.<build>.jar, the
# platform version and build the bytes come from. The former names
# (vrops-adapters-sdk-2.2.jar, -8.18.7.jar, -9.1.1.0100.jar) are still
# recognised wherever a jar is looked up by name, with one INFO line; a jar
# given by path (--sdk-jar, VCFCF_SDK_JAR, --sdk-compat-jar) may have any name
# and is identified by its sha256.
# Provenance: adapter_runtime/PROVENANCE.md and
# knowledge/context/tier2_architecture.md "SDK jar by platform version".
_SDK_COMPAT_JAR_ENV = "VCFCF_SDK_COMPAT_JAR"        # one explicit jar (pre-#252 form)
_SDK_COMPAT_JARS_ENV = "VCFCF_SDK_COMPAT_JARS"      # explicit jars, os.pathsep-separated
_SDK_COMPAT_JAVAC_ENV = "VCFCF_SDK_COMPAT_JAVAC"    # explicit javac for every leg
_SDK_COMPAT_LEGS_ENV = "VCFCF_SDK_COMPAT_LEGS"      # comma list of line keys expected


class _KnownSdkJar(NamedTuple):
    """One SDK jar whose bytes we have identified, as in PROVENANCE.md."""
    file_name: str            # its name in the kit: vrops-adapters-sdk-<version>.<build>.jar
    version_build: str        # <version>.<build>, stamped as Adapter-Version-Ref
    platform: str             # the platform release the bytes come from
    sha256: str               # identifies a supplied jar
    former_names: Tuple[str, ...] = ()   # older kit names, still recognised


class _CompatLine(NamedTuple):
    """One supported platform line and the SDK jars known for it."""
    key: str                        # what VCFCF_SDK_COMPAT_LEGS and report lines call it
    jars: Tuple[_KnownSdkJar, ...]  # first is the line's reference jar
    java: int                       # Java of the jar's class files (and of the line's collector)

    @property
    def jar_name(self) -> str:
        """The reference jar's file name in adapter_runtime/."""
        return self.jars[0].file_name

    @property
    def names(self) -> Tuple[str, ...]:
        """Every file name the kit knows for this line's jars, current first."""
        return (tuple(j.file_name for j in self.jars)
                + tuple(n for j in self.jars for n in j.former_names))


# Keep the hashes equal to the adapter_runtime/PROVENANCE.md table (a test
# checks). 9.0 is the primary line; its leg is the non-shipping --release 17
# pass. The 9.0 line knows two jars: 9.0.2.0 GA and the 9.0.2.0200 patch's
# rebuild (all 480 classes identical, only Maven metadata differs), so a jar
# copied from a patched appliance covers the leg.
_SDK_JAR_9_0_2_0 = _KnownSdkJar(
    "vrops-adapters-sdk-9.0.2.0.25137845.jar", "9.0.2.0.25137845",
    "VCF Operations 9.0.2.0 build 25137845",
    "2d53a91fc2b9a99d9b685ed10c1e37a471c2f71f04e7ae0fb2c53fdaa14b4f54",
    ("vrops-adapters-sdk-2.2.jar",))
_SDK_JAR_9_0_2_0200 = _KnownSdkJar(
    "vrops-adapters-sdk-9.0.2.0200.25431135.jar", "9.0.2.0200.25431135",
    "VCF Operations 9.0.2.0200 build 25431135",
    "a8e9ebbdc8c622fb89551d51870220e784f0097ed0800a6f490dfdc74a11119b")
_SDK_JAR_8_18_7 = _KnownSdkJar(
    "vrops-adapters-sdk-8.18.7.25423534.jar", "8.18.7.25423534",
    "Aria Operations 8.18.7 build 25423534",
    "45d54c6403acf535c982a85d658b422f534c36c90ceab78a224dde67b2a640ea",
    ("vrops-adapters-sdk-8.18.7.jar",))
_SDK_JAR_9_1_1_0100 = _KnownSdkJar(
    "vrops-adapters-sdk-9.1.1.0100.25795063.jar", "9.1.1.0100.25795063",
    "VCF Operations 9.1.1.0100 build 25795063",
    "79f7b12340906359e04f3619dd87c7e67a9493b3fa5d86bdffe9242da67f46f7",
    ("vrops-adapters-sdk-9.1.1.0100.jar",))
_SDK_COMPAT_LINES: Tuple[_CompatLine, ...] = (
    _CompatLine("8.18.7", (_SDK_JAR_8_18_7,), 11),
    _CompatLine("9.0", (_SDK_JAR_9_0_2_0, _SDK_JAR_9_0_2_0200), 17),
    _CompatLine("9.1.1.0100", (_SDK_JAR_9_1_1_0100,), 25),
)
_PRIMARY_LINE_KEY = "9.0"


def _oldest_supported_line() -> str:
    """The oldest platform line a Tier 2 pak supports (RULE-019): the
    lowest key of _SDK_COMPAT_LINES, as a dotted version ("8.18.7")."""
    return min(
        (line.key for line in _SDK_COMPAT_LINES),
        key=lambda k: tuple(int(p) for p in k.split(".")),
    )
# The primary (shipped compile target) jar's name in adapter_runtime/.
_SDK_PRIMARY_JAR_NAME = _SDK_JAR_9_0_2_0.file_name
# 9.1.1.0100: Java 25 class files, JDK 25+ to read.
_SDK_COMPAT_JAR_NAME = _SDK_JAR_9_1_1_0100.file_name
# 8.18.7 (Aria Operations 8.18.7 build 25423534): Java 11 class files (major
# 55), so any JDK 11+ reads it; it lacks members the 9.0.2 jar has, which is
# what its leg catches (issue #252).
_SDK_COMPAT_JAR_NAME_8_18 = _SDK_JAR_8_18_7.file_name
# Compat jar names recognised in adapter_runtime/: never primary candidates.
# Keep in step with COMPAT_JAR_NAMES and COMPAT_JAR_FORMER_NAMES in
# adapter_framework/build-framework.sh.
_SDK_COMPAT_JAR_NAMES = (_SDK_COMPAT_JAR_NAME_8_18, _SDK_COMPAT_JAR_NAME)
_SDK_COMPAT_JAR_FORMER_NAMES = (
    _SDK_JAR_8_18_7.former_names + _SDK_JAR_9_1_1_0100.former_names)
# Adapter-Version-Ref when the compile jar's bytes and name both say nothing.
_ADAPTER_VERSION_REF_UNKNOWN = "unknown"
# Where the jar hashes are recorded, for messages: the kit ships no
# PROVENANCE.md, so name it in the factory repo.
_PROVENANCE_REF = (
    "PROVENANCE.md (VCF Content Factory repo, src/vcfcf_managementpacks/adapter_runtime/)")

# How to get the primary SDK jar, for every "not found" message. The path is
# the one every line's collector loads (wrapper-classpath.conf); read on all
# three lab lines 2026-11-11 (knowledge/context/tier2_architecture.md).
_SDK_JAR_HOWTO = (
    "The SDK jar differs per platform version. The shipped compile target is "
    "the VCF Operations 9.0.2 jar (9.0.2.0 build 25137845 or 9.0.2.0200 build "
    "25431135, under any file name). Its sha256 decides which line's "
    "compatibility leg it satisfies and what conf/version.txt "
    "Adapter-Version-Ref records. A hand build compiles against any jar and "
    "warns about one that is not a known 9.0 jar; a release build "
    "(--release, --require-sdk-compat) accepts only the known jars. Copy it "
    "from a 9.0.2 appliance over SSH (the file is mode 644):\n"
    "  scp root@<appliance>:/usr/lib/vmware-vcops/common/lib/vrops-adapters-sdk.jar .\n"
    "Its class files are Java 17, so it needs JDK 17 or newer. The 8.18.7 "
    "(Java 11, JDK 11+) and 9.1.1.0100 (Java 25, JDK 25+) jars, from the same "
    "path on an appliance of that line, are optional compatibility checks "
    "(--sdk-compat-jar). Hashes: " + _PROVENANCE_REF + ".\n"
)
_JDK_HOWTO = (
    "Install JDK 17 or newer (the 9.0.2 SDK jar's class files are Java 17; "
    "the optional 9.1.1.0100 compatibility check needs JDK 25+):\n"
    "  Ubuntu/Debian: sudo apt-get install -y openjdk-17-jdk\n"
    "  RHEL/CentOS:   sudo dnf install -y java-17-openjdk-devel\n"
    "  macOS (brew):  brew install openjdk@17\n"
    "Then ensure javac is on PATH."
)
_SDK_COMPAT_REQUIRED_ENV = "VCFCF_SDK_COMPAT_REQUIRED"  # 1: a skipped pass fails
# Where to look for a new-enough JDK when javac on PATH is too old. Globs,
# checked after PATH, JAVA_HOME and the JAVA_HOME_<N>_<ARCH> variables that
# actions/setup-java exports for every JDK it installs.
_COMPAT_JDK_GLOBS = [
    "/usr/lib/jvm/*/bin/javac",
    "/usr/lib64/jvm/*/bin/javac",
    "/Library/Java/JavaVirtualMachines/*/Contents/Home/bin/javac",
    str(Path.home() / ".sdkman" / "candidates" / "java" / "*" / "bin" / "javac"),
]


def _is_compat_sdk_jar(jar: Path) -> bool:
    """True for a compatibility-leg SDK jar name (current or former), which
    never joins the primary classpath."""
    return jar.name in _SDK_COMPAT_JAR_NAMES or jar.name in _SDK_COMPAT_JAR_FORMER_NAMES


def _known_jar_for_sha(sha: str) -> Optional[Tuple[_CompatLine, _KnownSdkJar]]:
    for line in _SDK_COMPAT_LINES:
        for known in line.jars:
            if known.sha256 == sha:
                return line, known
    return None


def _known_jar_for_former_name(name: str) -> Optional[_KnownSdkJar]:
    for line in _SDK_COMPAT_LINES:
        for known in line.jars:
            if name in known.former_names:
                return known
    return None


# Former names already reported this process: one INFO line per name.
_FORMER_NAMES_NOTED: set = set()


def _note_former_name(jar: Path) -> None:
    """One INFO line the first time a jar under a former kit name is used.

    The name alone proves nothing: the line says "former name of X" only
    when the bytes are X's, and otherwise that the contents are not X.
    """
    known = _known_jar_for_former_name(jar.name)
    if known is None or jar.name in _FORMER_NAMES_NOTED:
        return
    _FORMER_NAMES_NOTED.add(jar.name)
    try:
        sha = _sha256_of(jar)
    except OSError:
        sha = ""
    if sha == known.sha256:
        print(
            f"  INFO: {jar.name} is the former name of {known.file_name} "
            f"({known.platform}); it still works. Jars are now named "
            f"vrops-adapters-sdk-<version>.<build>.jar (hashes: {_PROVENANCE_REF}).",
            file=sys.stderr,
        )
        return
    print(
        f"  INFO: {jar.name} is the former name of {known.file_name} "
        f"({known.platform}), but this file is not that jar (sha256 "
        f"{sha[:12] or 'unreadable'}: {_jar_identity(jar)}); it is used as "
        f"what its bytes are (hashes: {_PROVENANCE_REF}).",
        file=sys.stderr,
    )


def _jar_identity(jar: Path) -> str:
    """'<platform> (<line> line)' for a known jar, else what we can say."""
    try:
        found = _known_jar_for_sha(_sha256_of(jar))
    except OSError:
        found = None
    if found is None:
        return "an SDK jar whose sha256 matches no known platform"
    line, known = found
    return f"{known.platform} ({line.key} line)"


_SDK_JAR_VERSION_RE = re.compile(r"^vrops-adapters-sdk-(\d+(?:\.\d+)*)\.jar$")
# vrops-adapters-sdk-<version>.<build>.jar: at least three version parts and
# a build number of five or more digits (9.0.2.0.25137845). Names such as
# -2.2, -1.0 or -9.1.1.0 carry no build and do not count.
_SDK_JAR_VERSION_BUILD_RE = re.compile(
    r"^vrops-adapters-sdk-(\d+\.\d+\.\d+(?:\.\d+)*\.\d{5,})\.jar$")


def _sdk_jar_label(jar: Path) -> str:
    """The SDK version from the jar's file name (vrops-adapters-sdk-8.18.7.25423534.jar
    -> 8.18.7.25423534), or the file name when it carries none."""
    match = _SDK_JAR_VERSION_RE.match(jar.name)
    return match.group(1) if match else f"{jar.name} (no version in the file name)"


def _primary_compile_jar() -> Optional[Path]:
    """The one SDK jar the shipped compile uses: the VCFCF_SDK_JAR file when
    set and present, else the one in adapter_runtime/ (reporting only, never
    raises). None when there is none."""
    env = os.environ.get("VCFCF_SDK_JAR", "").strip()
    if env:
        return Path(env) if Path(env).is_file() else None
    return _primary_sdk_jar(strict=False)


def _adapter_version_ref() -> str:
    """conf/version.txt Adapter-Version-Ref: the SDK jar the pak was compiled
    against, as <version>.<build>.

    A jar whose sha256 is in _SDK_COMPAT_LINES stamps that jar's
    version_build whatever the file is called (an appliance's plain
    vrops-adapters-sdk.jar included). An unknown jar stamps the version
    from a vrops-adapters-sdk-<version>.<build>.jar name, else "unknown".
    "N/A" when no SDK jar is present at all.
    """
    jar = _primary_compile_jar()
    if jar is None:
        return "N/A"
    _note_former_name(jar)
    try:
        found = _known_jar_for_sha(_sha256_of(jar))
    except OSError:
        found = None
    if found is not None:
        return found[1].version_build
    match = _SDK_JAR_VERSION_BUILD_RE.match(jar.name)
    value = match.group(1) if match else _ADAPTER_VERSION_REF_UNKNOWN
    print(
        f"  INFO: {jar.name}'s sha256 matches no known SDK jar "
        f"({_PROVENANCE_REF}); conf/version.txt "
        f"Adapter-Version-Ref={value} "
        f"({'from the file name' if match else 'the file name carries no <version>.<build>'}).",
        file=sys.stderr,
    )
    return value


def _require_javac_reads_jar(javac: str, jar: Optional[Path]) -> None:
    """Fail plainly when javac is older than jar's class files.

    A javac cannot read class files newer than itself; left alone it fails
    with "class file has wrong version" deep in a compile error. No-op when
    either version cannot be read (javac reports its own error then).
    """
    if jar is None or not jar.is_file():
        return
    try:
        need = _jar_required_java_major(jar)
    except SdkBuildError:
        return
    have = _javac_major(javac)
    if not need or have is None or have >= need:
        return
    try:
        found = _known_jar_for_sha(_sha256_of(jar))
    except OSError:
        found = None
    if found is not None and found[0].key != _PRIMARY_LINE_KEY:
        # Another line's jar as the shipped compile target: a newer JDK would
        # "fix" this by compiling the pak against the wrong line's API.
        line, known = found
        primary = next(l for l in _SDK_COMPAT_LINES if l.key == _PRIMARY_LINE_KEY)
        names = " or ".join(f"{k.file_name} ({k.platform})" for k in primary.jars)
        raise SdkBuildError(
            f"The SDK jar {jar} is the {line.key} line's jar ({known.platform}), "
            f"not a 9.0.2 jar. The shipped compile (framework and adapter) must "
            f"use a 9.0.2 jar: {names}. Pass it with --sdk-jar / VCFCF_SDK_JAR "
            f"(or put it in adapter_runtime/ as {_SDK_PRIMARY_JAR_NAME}); a 9.0.2 "
            f"jar's class files are Java 17, so it needs JDK 17 or newer. Pass "
            f"this jar with --sdk-compat-jar instead. (javac {have} cannot read "
            f"this jar either: its class files are Java {need}, class-file "
            f"major {need + 44}.)"
        )
    raise SdkBuildError(
        f"javac {have} cannot read the SDK jar {jar} ({_jar_identity(jar)}): "
        f"its class files are Java {need} (class-file major {need + 44}), so "
        f"the compile needs JDK {need} or newer; found JDK {have} ({javac}).\n"
        f"Install JDK {need} or newer and put its javac first on PATH (the "
        f"primary compile uses the javac on PATH). The 9.0.2 jar needs JDK "
        f"17+, the 8.18.7 jar JDK 11+, the 9.1.1.0100 jar JDK 25+."
    )


# Any SDK jar name: the appliance ships it as plain vrops-adapters-sdk.jar
# (and an identical vrops-adapters-sdk-1.0.jar), so no dash is required.
_SDK_JAR_ANY_PATTERN = "vrops-adapters-sdk*.jar"


def _is_sdk_jar(jar: Path) -> bool:
    return jar.name.startswith("vrops-adapters-sdk") and jar.suffix == ".jar"


def _runtime_sdk_jar_candidates() -> List[Path]:
    """Primary-SDK candidates: every SDK jar in adapter_runtime/ and its lib/,
    except adapter_runtime/<a compat jar name>."""
    found = [
        j for j in sorted(_ADAPTER_RUNTIME_DIR.glob(_SDK_JAR_ANY_PATTERN))
        if not _is_compat_sdk_jar(j)
    ]
    lib_dir = _ADAPTER_RUNTIME_DIR / "lib"
    if lib_dir.is_dir():
        found += sorted(lib_dir.glob(_SDK_JAR_ANY_PATTERN))
    return found


def _primary_sdk_jar(strict: bool = True) -> Optional[Path]:
    """The one SDK jar in adapter_runtime/ that the primary compile uses.

    None when there is none. strict: more than one candidate, or one under
    adapter_runtime/lib/, raises naming them, because a second SDK jar on the
    primary classpath would resolve classes the shipped target lacks (issue
    #211). strict=False returns the first candidate for reporting only.
    """
    found = _runtime_sdk_jar_candidates()
    if strict:
        misplaced = [j for j in found if j.parent != _ADAPTER_RUNTIME_DIR]
        if len(found) > 1 or misplaced:
            names = ", ".join(str(j.relative_to(_ADAPTER_RUNTIME_DIR)) for j in found)
            raise SdkBuildError(
                f"adapter_runtime/ must hold exactly one primary SDK jar "
                f"(the 9.0.2 jar, {_SDK_PRIMARY_JAR_NAME}) directly in it; "
                f"found: {names}. A second SDK jar there would join the "
                f"primary classpath. A compatibility jar must be named one of "
                f"{', '.join(_SDK_COMPAT_JAR_NAMES)} (former names "
                f"{', '.join(_SDK_COMPAT_JAR_FORMER_NAMES)} still work; the "
                f"appliance calls every one vrops-adapters-sdk.jar) or passed with "
                f"--sdk-compat-jar / {_SDK_COMPAT_JARS_ENV}; remove or rename the others."
            )
    if found:
        _note_former_name(found[0])
    return found[0] if found else None

# JARs that are on the appliance shared classpath — compile against, NEVER bundle.
# vrops-adapters-sdk is included here: it is kept on the javac classpath (Layer 1
# of the three-layer stack) but resolves from the appliance at runtime.
# TODO: aria-ops-core can be removed from the compile classpath once all v1
#       adapters (synology, unifi, compliance) have been migrated to framework v2.
_SHARED_CLASSPATH_PATTERNS = [
    "alive_common.jar",
    "alive_platform.jar",
]

# Reference pak directories to check for pak-compare
_REFERENCES_DIR = _REPO_ROOT / "tmp" / "reference_paks"


class SdkBuildError(RuntimeError):
    """Raised when the SDK build fails for a recoverable reason."""


class SdkCompatUnavailable(SdkBuildError):
    """A compat leg could not run (required but jar or JDK missing, or
    misconfigured), as opposed to running and failing."""


# ---------------------------------------------------------------------------
# Version-line guardrail (RULE: hand-built paks are always 0.x)
# ---------------------------------------------------------------------------
#
# Every version surface in a built pak (filename, outer/inner manifest.txt
# "version", conf/version.txt Major/Minor/Implementation-Version, and the
# overview.packed "Version x.y.z.n" HTML blurbs) is derived from
# SdkProjectDef.version + SdkProjectDef.build_number.  To guarantee a
# hand-built / local dev preview pak is never version-indistinguishable
# from a CI release build, the default build overwrites project.version
# with "0.0.0" (build_number is left untouched, so the stamp is always
# "0.0.0.<build_number>") — regardless of what adapter.yaml declares.
# The real adapter.yaml version is used ONLY when the caller explicitly
# opts in to a release build, via the VCFCF_RELEASE_BUILD env var (set by
# the --release CLI flag, mirroring the existing VCFCF_SDK_JAR convention
# in cli.py's _apply_sdk_jar_flag) — never by default.
_RELEASE_BUILD_ENV = "VCFCF_RELEASE_BUILD"
_RELEASE_BUILD_TRUE_VALUES = {"1", "true", "yes"}


def _is_release_build() -> bool:
    """Return True only when the release opt-in env var is explicitly set."""
    return os.environ.get(_RELEASE_BUILD_ENV, "").strip().lower() in _RELEASE_BUILD_TRUE_VALUES


def _stamp_build_version(project: SdkProjectDef, release_build: bool) -> str:
    """Stamp project.version in place per the dev-preview/release convention.

    Mutates ``project.version`` (SdkProjectDef is not frozen) so every
    downstream consumer — pak_filename, _generate_outer_manifest,
    _generate_version_txt, _build_overview_packed — picks up the correct
    line automatically without threading a new parameter through each of
    them individually. Returns the declared (adapter.yaml) version for
    logging/reporting purposes.

    Logs exactly one INFO line stating which line was stamped and why.
    """
    declared_version = project.version
    if release_build:
        print(
            f"  INFO: version stamp -> release build -> "
            f"{project.version}.{project.build_number} "
            f"(VCFCF_RELEASE_BUILD opt-in active; using adapter.yaml version)",
            file=sys.stderr,
        )
        return declared_version

    project.version = "0.0.0"
    print(
        f"  INFO: version stamp -> dev preview -> "
        f"0.0.0.{project.build_number} "
        f"(adapter.yaml declares {declared_version}; hand-built paks are "
        f"always version line 0.x — pass --release / set "
        f"{_RELEASE_BUILD_ENV}=1 for a CI release build)",
        file=sys.stderr,
    )
    return declared_version


# The shipped compile (framework, adapter) uses javac --release 11, not
# -source 11 -target 11 (issue #252): --release also limits the JDK library
# API to Java 11, so a call to a Java 12+ method fails the build instead of
# failing with NoSuchMethodError on the 8.18 collector and Cloud Proxy, which
# run OpenJDK 11. It stays 11 while 8.18 is supported (RULE-019). Each compat
# leg uses its own line's release instead (_compat_leg_release), so an API
# that Java 17 or 25 removed fails the 9.0 or 9.1 leg. --release does not
# change which class-file versions javac can read on the classpath (that is
# the javac's own limit), so a JDK 17 javac reads the 9.0.2 jar (Java 17).
_JAVA_RELEASE = 11


def _find_jars(directory: Path, pattern: str) -> List[Path]:
    """Return all JARs in directory matching the glob pattern."""
    return sorted(directory.glob(pattern))


def _detect_jdk() -> str:
    """Locate javac on PATH. Returns the javac path string.

    Raises SdkBuildError with install instructions if not found.
    """
    javac = shutil.which("javac")
    if javac is None:
        raise SdkBuildError("javac not found on PATH.\n" + _JDK_HOWTO)
    # Quick version check
    try:
        result = subprocess.run([javac, "-version"], capture_output=True, text=True, timeout=10)
        version_str = result.stderr.strip() or result.stdout.strip()
    except Exception as exc:
        raise SdkBuildError(f"javac found at {javac} but version check failed: {exc}") from exc
    return javac


def _detect_jar_tool() -> str:
    """Locate the jar tool on PATH. Returns path string."""
    jar = shutil.which("jar")
    if jar is None:
        raise SdkBuildError(
            "jar tool not found on PATH. It ships with the JDK. "
            "Ensure the JDK bin directory is on PATH."
        )
    return jar


def _build_classpath_jars(project_dir: Path) -> List[Path]:
    """Build the javac classpath: runtime JARs (all) + project lib/*.jar.

    Compile against all runtime JARs (including SDK JARs that won't be bundled).
    The shared-classpath distinction only matters at packaging time.

    SDK JAR injection (kit / CI mode):
      When running outside the factory (e.g. from the sdk-buildkit tarball in CI)
      the adapter_runtime/ directory only contains vcfcf-adapter-base.jar — no
      Broadcom JARs (they cannot ship in a public toolchain tarball; see the
      redistribution survey at knowledge/context/cleanroom-spec/analysis/sdk-survey/).
      In that case the SDK JAR must be supplied via the VCFCF_SDK_JAR environment
      variable or the --sdk-jar CLI flag (which sets the same env var before calling
      this function).  A clear error is raised when the SDK JAR is absent from both
      adapter_runtime/ and the env var.

      Factory / local-dev mode: VCFCF_SDK_JAR is optional — the jar is already in
      adapter_runtime/ and will be found by the glob below.
    """
    jars: List[Path] = []

    # All adapter_runtime JARs for compilation (framework, aria-ops-core, etc.)
    # except SDK jars: exactly one SDK jar joins, added below (issue #211).
    for jar in sorted(_ADAPTER_RUNTIME_DIR.glob("*.jar")):
        if _is_sdk_jar(jar):
            continue
        jars.append(jar)
    # Also adapter_runtime/lib/*.jar (Tier 1 libs — compile harmless, not bundled)
    for jar in sorted((_ADAPTER_RUNTIME_DIR / "lib").glob("*.jar") if (_ADAPTER_RUNTIME_DIR / "lib").is_dir() else []):
        if _is_sdk_jar(jar):
            continue
        jars.append(jar)

    # VCFCF_SDK_JAR: allow consumers (CI / sdk-buildkit) to inject the Broadcom
    # SDK jar via env var when it is not present in adapter_runtime/.
    sdk_jar_env = os.environ.get("VCFCF_SDK_JAR", "").strip()
    if sdk_jar_env:
        sdk_jar_path = Path(sdk_jar_env)
        if not sdk_jar_path.is_file():
            raise SdkBuildError(
                f"VCFCF_SDK_JAR is set to {sdk_jar_env!r} but the file does not exist.\n"
                + _SDK_JAR_HOWTO
                + "Then set VCFCF_SDK_JAR to the local path."
            )
        # The env jar is the one SDK jar; adapter_runtime/ SDK jars stay off.
        jars.insert(0, sdk_jar_path)
    else:
        runtime_sdk = _primary_sdk_jar()
        if runtime_sdk is not None:
            jars.insert(0, runtime_sdk)
        else:
            raise SdkBuildError(
                "vrops-adapters-sdk-*.jar not found in adapter_runtime/ and "
                "VCFCF_SDK_JAR is not set.\n"
                "This JAR is a Broadcom internal build artifact that cannot ship "
                "in a public toolchain tarball.\n"
                + _SDK_JAR_HOWTO
                + "  export VCFCF_SDK_JAR=$(pwd)/vrops-adapters-sdk.jar"
            )

    # Project-local lib/ (optional vendor JARs)
    project_lib = project_dir / "lib"
    if project_lib.is_dir():
        for jar in sorted(project_lib.glob("*.jar")):
            jars.append(jar)

    if not jars:
        raise SdkBuildError(
            f"No JARs found in {_ADAPTER_RUNTIME_DIR}. "
            "Run the Tier 2 bootstrap to populate adapter_runtime/ "
            "(see vcfcf_managementpacks/README.md)."
        )

    return jars


def _build_classpath(project_dir: Path) -> str:
    """The primary javac classpath string (see _build_classpath_jars)."""
    return os.pathsep.join(str(j) for j in _build_classpath_jars(project_dir))


def _find_sources(project_dir: Path) -> List[Path]:
    """Find all .java source files under project_dir/src/."""
    src_dir = project_dir / "src"
    if not src_dir.is_dir():
        raise SdkBuildError(
            f"No src/ directory found in {project_dir}. "
            "Adapter source code must be under src/."
        )
    sources = sorted(src_dir.rglob("*.java"))
    if not sources:
        raise SdkBuildError(f"No .java files found under {src_dir}")
    return sources


def _compile(javac: str, classpath: str, sources: List[Path],
             build_dir: Path) -> None:
    """Compile Java sources into build_dir. Raises SdkBuildError on failure."""
    build_dir.mkdir(parents=True, exist_ok=True)
    cmd = [
        javac,
        # Java 11 bytecode AND Java 11 library API (issue #252); see
        # _JAVA_RELEASE.
        "--release", str(_JAVA_RELEASE),
        # -proc:none: never auto-run annotation processors discovered in
        # classpath jars (sdk-runtime#1). Adapters use none; a processor in
        # a third-party jar would otherwise execute code at compile time.
        "-proc:none",
        "-cp", classpath,
        "-d", str(build_dir),
    ] + [str(s) for s in sources]

    print(
        f"  javac: compiling {len(sources)} source file(s) "
        f"(--release {_JAVA_RELEASE})...",
        file=sys.stderr,
    )
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise SdkBuildError(
            f"javac compilation failed:\n{result.stderr}\n{result.stdout}"
        )
    if result.stderr.strip():
        print(f"  javac warnings:\n{result.stderr}", file=sys.stderr)


# ---------------------------------------------------------------------------
# Compatibility compile legs: other platforms' SDK jars (issues #211, #252)
# ---------------------------------------------------------------------------


def _resolve_compat_sdk_jars() -> List[Path]:
    """The compat-leg SDK jars other than the primary one.

    Explicit jars (VCFCF_SDK_COMPAT_JARS, os.pathsep-separated, plus the
    one-jar VCFCF_SDK_COMPAT_JAR; --sdk-compat-jar feeds the first) add up,
    and when there is any, they are the legs. Otherwise each compat jar
    present in adapter_runtime/ under its name in _SDK_COMPAT_JAR_NAMES, or,
    when that is absent, under its former name (one INFO line). Empty when
    there is none. An explicitly set path that does not exist is a user
    error and raises.
    """
    explicit: List[Tuple[str, str]] = []
    for part in os.environ.get(_SDK_COMPAT_JARS_ENV, "").split(os.pathsep):
        if part.strip():
            explicit.append((_SDK_COMPAT_JARS_ENV, part.strip()))
    single = os.environ.get(_SDK_COMPAT_JAR_ENV, "").strip()
    if single:
        explicit.append((_SDK_COMPAT_JAR_ENV, single))
    if explicit:
        jars: List[Path] = []
        seen = set()
        for env_name, value in explicit:
            jar = Path(value)
            if not jar.is_file():
                raise SdkCompatUnavailable(
                    f"{env_name} names {value!r}: file not found. Point it at "
                    f"a compatibility SDK jar (for example "
                    f"{_SDK_COMPAT_JAR_NAME}) or unset it."
                )
            key = os.path.realpath(jar)
            if key not in seen:
                seen.add(key)
                jars.append(jar)
        return jars
    found: List[Path] = []
    for line in _SDK_COMPAT_LINES:
        if line.key == _PRIMARY_LINE_KEY:
            continue  # the primary jar is its own leg (_primary_leg_jar)
        for known in line.jars:
            for name in (known.file_name,) + known.former_names:
                candidate = _ADAPTER_RUNTIME_DIR / name
                if candidate.is_file():
                    _note_former_name(candidate)
                    found.append(candidate)
                    break
    return found


def _primary_leg_jar() -> Optional[Path]:
    """The primary SDK jar, for its non-shipping leg (the 9.0 line): the
    VCFCF_SDK_JAR file, else the one in adapter_runtime/. None when absent."""
    env = os.environ.get("VCFCF_SDK_JAR", "").strip()
    if env:
        return Path(env) if Path(env).is_file() else None
    return _primary_sdk_jar()


def _compat_leg_jars() -> List[Path]:
    """Every leg's jar: the primary jar first, then the compat jars, deduped."""
    jars: List[Path] = []
    seen = set()
    primary = _primary_leg_jar()
    for jar in ([primary] if primary is not None else []) + _resolve_compat_sdk_jars():
        key = os.path.realpath(jar)
        if key not in seen:
            seen.add(key)
            jars.append(jar)
    return jars


def _sha256_of(jar: Path) -> str:
    return hashlib.sha256(jar.read_bytes()).hexdigest()


def _line_for_sha(sha: str) -> Optional[_CompatLine]:
    """The line one of whose known jars has this sha256, or None."""
    found = _known_jar_for_sha(sha)
    return found[0] if found is not None else None


def _expected_compat_lines() -> List[_CompatLine]:
    """The lines a run must cover: all of them, or VCFCF_SDK_COMPAT_LEGS."""
    raw = os.environ.get(_SDK_COMPAT_LEGS_ENV, "").strip()
    if not raw:
        return list(_SDK_COMPAT_LINES)
    by_key = {line.key: line for line in _SDK_COMPAT_LINES}
    wanted = [k.strip() for k in raw.split(",") if k.strip()]
    unknown = [k for k in wanted if k not in by_key]
    if unknown:
        raise SdkCompatUnavailable(
            f"{_SDK_COMPAT_LEGS_ENV}={raw!r} names unknown line(s) "
            f"{', '.join(unknown)}; known: {', '.join(by_key)}."
        )
    return [by_key[k] for k in wanted]


def _compat_leg_release(jar_java: int) -> int:
    """The --release for a leg: its line's collector Java, read from the jar's
    class files (55 -> 11, 61 -> 17, 69 -> 25), never below the shipped 11."""
    return max(jar_java, _JAVA_RELEASE)


def _jar_required_java_major(jar: Path) -> int:
    """The Java release needed to read jar's class files (69 -> 25, 61 -> 17).

    Reads the class-file major version of every .class entry and returns the
    highest, minus 44. 0 when the jar holds no class files.
    """
    highest = 0
    try:
        with zipfile.ZipFile(jar) as zf:
            for info in zf.infolist():
                if not info.filename.endswith(".class"):
                    continue
                with zf.open(info) as fh:
                    head = fh.read(8)
                if len(head) == 8 and head[:4] == b"\xca\xfe\xba\xbe":
                    highest = max(highest, int.from_bytes(head[6:8], "big"))
    except (OSError, zipfile.BadZipFile) as exc:
        raise SdkCompatUnavailable(f"cannot read {jar}: {exc}") from exc
    return highest - 44 if highest else 0


def _javac_major(javac: str) -> Optional[int]:
    """Major release of a javac binary (javac 25.0.5 -> 25, javac 1.8.0 -> 8)."""
    try:
        result = subprocess.run(
            [javac, "-version"], capture_output=True, text=True, timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    match = re.search(r"javac (\d+)(?:\.(\d+))?", result.stdout + result.stderr)
    if not match:
        return None
    major = int(match.group(1))
    if major == 1 and match.group(2):
        major = int(match.group(2))
    return major


def _compat_javac_candidates() -> List[str]:
    """javac binaries to try, in order: PATH, JAVA_HOME, JAVA_HOME_<N>_<ARCH>, globs."""
    found: List[str] = []
    on_path = shutil.which("javac")
    if on_path:
        found.append(on_path)
    java_home = os.environ.get("JAVA_HOME", "").strip()
    if java_home:
        found.append(str(Path(java_home) / "bin" / "javac"))
    versioned = []
    for name, value in os.environ.items():
        match = re.fullmatch(r"JAVA_HOME_(\d+)_[A-Z0-9]+", name)
        if match and value.strip():
            versioned.append((int(match.group(1)), value.strip()))
    for _, home in sorted(versioned, reverse=True):
        found.append(str(Path(home) / "bin" / "javac"))
    for pattern in _COMPAT_JDK_GLOBS:
        found.extend(sorted(glob.glob(pattern)))
    unique: List[str] = []
    seen = set()
    for cand in found:
        if not Path(cand).is_file():
            continue
        key = os.path.realpath(cand)
        if key not in seen:
            seen.add(key)
            unique.append(cand)
    return unique


def _find_compat_javac(need: int, label: str = "compatibility"):
    """Return (javac, major, tried) for the first javac of release need or newer.

    javac is None when none qualifies; tried lists "path (major)" for the
    report. VCFCF_SDK_COMPAT_JAVAC, when set, is the only candidate and must
    qualify (a too-old explicit javac is a configuration error, not a skip).
    label names the leg's SDK jar in that error.
    """
    explicit = os.environ.get(_SDK_COMPAT_JAVAC_ENV, "").strip()
    if explicit:
        major = _javac_major(explicit)
        if major is None or major < need:
            raise SdkCompatUnavailable(
                f"{_SDK_COMPAT_JAVAC_ENV}={explicit!r} is "
                f"{'not a working javac' if major is None else f'JDK {major}'}; "
                f"the {label} SDK jar needs JDK {need} or newer "
                f"(Java {need} class files or --release)."
            )
        return explicit, major, [f"{explicit} ({major})"]
    tried = []
    for cand in _compat_javac_candidates():
        major = _javac_major(cand)
        tried.append(f"{cand} ({major if major is not None else '?'})")
        if major is not None and major >= need:
            return cand, major, tried
    return None, None, tried


def _compat_required() -> bool:
    return os.environ.get(_SDK_COMPAT_REQUIRED_ENV, "").strip().lower() in _RELEASE_BUILD_TRUE_VALUES


_ANY_COMPAT_TARGET = "any compatibility SDK jar"


def _compat_skip(what: str, reason: str, target: str = _ANY_COMPAT_TARGET) -> bool:
    """Report a skipped compat leg loudly; raise instead when it is required.

    target names what was not checked: "the VCF Ops 8.18.7 SDK jar", or
    (default) any compat jar, when no leg could even be identified.
    """
    if _compat_required():
        raise SdkCompatUnavailable(
            f"SDK compat check for {what} against {target} could not run "
            f"({_SDK_COMPAT_REQUIRED_ENV} is set): {reason}"
        )
    if _is_release_build() and os.environ.get("GITHUB_ACTIONS", "").strip().lower() == "true":
        # A tagged pak release that skips the pass should say so on the run
        # page, not only in the log (workflow commands are read from stdout).
        print(
            f"::warning title=sdk-compat skipped::{what} was NOT compiled "
            f"against {target} in this release build: {reason}. Supply the "
            f"jar (--sdk-compat-jar, once per jar) and a JDK new enough to "
            f"read it, and pass --require-sdk-compat."
        )
    bar = "  " + "=" * 72
    print(
        f"{bar}\n"
        f"  WARNING: SDK COMPAT CHECK SKIPPED: {what} vs {target}\n"
        f"    reason: {reason}\n"
        f"    This run did NOT check for classes or members missing from "
        f"{target}.\n"
        f"    To run it: put the jar in adapter_runtime/ under its name in "
        f"{_PROVENANCE_REF} (compat jars: "
        f"{', '.join(_SDK_COMPAT_JAR_NAMES)}) (or pass --sdk-compat-jar / set "
        f"{_SDK_COMPAT_JARS_ENV}) and a new enough JDK on PATH (or set "
        f"{_SDK_COMPAT_JAVAC_ENV}).\n"
        f"    Set {_SDK_COMPAT_REQUIRED_ENV}=1 to make a skipped check fail.\n"
        f"{bar}",
        file=sys.stderr,
    )
    return False


# ---------------------------------------------------------------------------
# Known SDK jars only, in a release build (#343)
# ---------------------------------------------------------------------------
# A release build compiles only against SDK jars the kit knows: the primary
# jar (the shipped compile target) must be a known jar of the 9.0 line, and
# every compat jar a known jar, with no override. "Release build" is
# build-sdk --release (VCFCF_RELEASE_BUILD=1, which only the pak repos' tag
# workflow passes) and any run with --require-sdk-compat /
# VCFCF_SDK_COMPAT_REQUIRED=1. A hand build makes the same check, prints a
# boxed warning and goes on; validate-sdk warns and still passes.
# build-framework.sh and run_stitch_tests.sh apply the same rule.
#
# "Known" means a sha256 in _SDK_COMPAT_LINES, a module constant kept equal
# to PROVENANCE.md by a test. No flag, environment variable or file changes
# it. Tests that need stub bytes to count as a known jar replace the table
# inside their own test process (monkeypatch), which a real build, a
# separate process started from the CLI, cannot do. Adding a jar is a
# buildkit release (tier2_architecture.md, "Adding an SDK jar").


class SdkJarRejected(SdkBuildError):
    """A release build refused an SDK jar the kit does not know (#343)."""


def _sdk_jar_release_mode() -> bool:
    """True when unknown SDK jars are refused rather than warned about."""
    return _is_release_build() or _compat_required()


def _known_jar_list() -> str:
    return "; ".join(
        f"{k.file_name} ({k.platform}, {line.key} line)"
        for line in _SDK_COMPAT_LINES for k in line.jars)


def _sdk_jar_problem(jar: Path, primary: bool) -> Optional[str]:
    """Why jar is not acceptable to a release build, or None when it is.

    primary: jar is the shipped compile target, which must be a known jar of
    the 9.0 line; otherwise it is a compat jar, which must be a known jar.
    """
    role = "primary SDK jar" if primary else "compatibility SDK jar"
    try:
        sha = _sha256_of(jar)
    except OSError as exc:
        return f"the {role} {jar} cannot be read to check its sha256 ({exc})"
    found = _known_jar_for_sha(sha)
    if found is None:
        what = (f"the {role} {jar} has sha256 {sha}, which matches no known "
                f"SDK jar ({_PROVENANCE_REF})")
        if primary:
            return (what + ". A pak compiled against it may use something a "
                    "supported platform line lacks and fail on that line's "
                    "collectors.")
        return what + ", so its leg checks no supported line."
    line, known = found
    if primary and line.key != _PRIMARY_LINE_KEY:
        nine = next(l for l in _SDK_COMPAT_LINES if l.key == _PRIMARY_LINE_KEY)
        names = " or ".join(f"{k.file_name} ({k.platform})" for k in nine.jars)
        return (f"the {role} {jar} is {known.platform}, the {line.key} line's "
                f"jar, not a 9.0 line jar. A pak compiled against it can use "
                f"something only the {line.key} line has and fail on the other "
                f"lines' collectors. Pass it with --sdk-compat-jar instead, and "
                f"compile against {names} (--sdk-jar / VCFCF_SDK_JAR).")
    return None


def _check_sdk_jars(what: str, primary: Optional[Path], compat: List[Path],
                    check_primary: bool = True) -> List[str]:
    """Apply the known-jar rule (#343) to the jars of one run.

    primary is the shipped compile target (None when absent or when the
    caller checked it already: check_primary=False), compat the
    compatibility jars; a compat jar that is the primary file is not checked
    twice. Returns the problems found. In a release build any problem raises
    SdkJarRejected, with no override; otherwise each is printed in one boxed
    warning and the run goes on.
    """
    problems: List[str] = []
    seen = set()
    if check_primary and primary is not None and primary.is_file():
        seen.add(os.path.realpath(primary))
        problem = _sdk_jar_problem(primary, primary=True)
        if problem:
            problems.append(problem)
    for jar in compat:
        key = os.path.realpath(jar)
        if key in seen or not jar.is_file():
            continue
        seen.add(key)
        problem = _sdk_jar_problem(jar, primary=False)
        if problem:
            problems.append(problem)
    if not problems:
        return problems
    if _sdk_jar_release_mode():
        raise SdkJarRejected(
            f"{what}: a release build (--release, --require-sdk-compat or "
            f"VCFCF_SDK_COMPAT_REQUIRED=1) compiles only against SDK jars the "
            f"kit knows, and there is no override (#343):\n"
            + "".join(f"  - {p}\n" for p in problems)
            + f"Known jars: {_known_jar_list()}. Adding a jar is a buildkit "
            f"release (VCF Content Factory repo, "
            f"knowledge/context/tier2_architecture.md, \"Adding an SDK jar\")."
        )
    bar = "  " + "=" * 72
    print(
        f"{bar}\n"
        f"  WARNING: SDK JAR A RELEASE BUILD WOULD REFUSE: {what}\n"
        + "".join(f"    - {p}\n" for p in problems)
        + f"    This run continues, but a pak built this way may not run on "
        f"every supported platform line.\n"
        f"    A release build (--release, --require-sdk-compat or "
        f"{_SDK_COMPAT_REQUIRED_ENV}=1) refuses it (#343).\n"
        f"    Known jars: {_known_jar_list()}.\n"
        f"{bar}",
        file=sys.stderr,
    )
    return problems


# SDK classes in a project's lib/ jar (#350). Every project lib/*.jar joins
# the primary compile classpath, every compat leg's classpath and the pak, so
# an SDK jar there (renamed or not) bypasses the known-jar rule above. The
# rule's split applies: a release build refuses, a hand build warns and goes
# on. "SDK jar" is read from the contents, not the name.
_SDK_CLASS_PREFIX = "com/integrien/alive/common/adapter3/"


# A multi-release jar can carry the SDK classes only under
# META-INF/versions/<N>/, which javac --release N reads (review W1).
_MR_VERSIONS_PREFIX = re.compile(r"^META-INF/versions/\d+/")


def _sdk_class_hits(names: List[str]) -> List[str]:
    """Entry names that are SDK classes, a multi-release versioned copy included."""
    return [n for n in names
            if _MR_VERSIONS_PREFIX.sub("", n).startswith(_SDK_CLASS_PREFIX)
            and n.endswith(".class")]


def _manifest_class_path(zf: "zipfile.ZipFile", jar: Path) -> List[Path]:
    """The files a jar's manifest Class-Path names, resolved against the
    jar's directory as javac resolves them (review N3). Continuation lines
    are joined; entries with a non-file URL scheme are ignored (javac reads
    only local files)."""
    import urllib.parse
    try:
        raw = zf.read("META-INF/MANIFEST.MF").decode("utf-8", "replace")
    except KeyError:
        return []
    lines: List[str] = []
    for line in raw.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if line.startswith(" ") and lines:
            lines[-1] += line[1:]
        else:
            lines.append(line)
    out: List[Path] = []
    for line in lines:
        key, sep, value = line.partition(":")
        if not sep or key.strip().lower() != "class-path":
            continue
        for entry in value.split():
            url = urllib.parse.urlparse(entry)
            if url.scheme and url.scheme != "file":
                continue
            out.append(jar.parent / urllib.parse.unquote(url.path))
    return out


def _project_lib_sdk_problems(project_dir: Path) -> List[str]:
    """One problem per project lib/*.jar that carries SDK classes
    (_SDK_CLASS_PREFIX, a multi-release versioned copy included) or cannot
    be read to check, and per file outside lib/ that a lib jar's manifest
    Class-Path reaches (javac follows it, transitively) and that carries
    them or cannot be read. A Class-Path entry that does not exist is
    skipped, as javac skips it."""
    lib = project_dir / "lib"
    if not lib.is_dir():
        return []
    problems: List[str] = []
    lib_jars = sorted(lib.glob("*.jar"))
    seen = {os.path.realpath(j) for j in lib_jars}
    # (path, the lib jar whose Class-Path reached it, or None for a lib jar)
    queue: List[Tuple[Path, Optional[Path]]] = [(j, None) for j in lib_jars]
    while queue:
        jar, via = queue.pop(0)
        where = (f"the project lib/ jar {jar}" if via is None else
                 f"{jar}, reached through the manifest Class-Path of {via}")
        if jar.is_dir() and via is not None:
            hits = sorted(str(c.relative_to(jar)) for c in
                          (jar / _SDK_CLASS_PREFIX).rglob("*.class")) \
                if (jar / _SDK_CLASS_PREFIX).is_dir() else []
            more: List[Path] = []
        else:
            try:
                with zipfile.ZipFile(jar) as zf:
                    hits = _sdk_class_hits(zf.namelist())
                    more = _manifest_class_path(zf, jar)
            except (OSError, zipfile.BadZipFile) as exc:
                problems.append(f"{where} cannot be read to check it for SDK "
                                f"classes ({exc})")
                continue
        for ref in more:
            key = os.path.realpath(ref)
            if key in seen or not ref.exists():
                continue
            seen.add(key)
            queue.append((ref, via or jar))
        if hits:
            problems.append(
                f"{where} contains {len(hits)} SDK class(es) under "
                f"{_SDK_CLASS_PREFIX} (e.g. {hits[0]}). Every lib/ jar, and "
                f"every file its manifest Class-Path names, is compiled "
                f"against (and a lib/ jar bundled into the pak and put on every "
                f"compatibility leg), so it would stand in for the checked SDK "
                f"jars. Remove it; the SDK jar comes only from --sdk-jar / "
                f"VCFCF_SDK_JAR and --sdk-compat-jar.")
    return problems


def _check_project_lib_jars(what: str, project_dir: Path) -> List[str]:
    """Apply the #350 rule to project_dir/lib/*.jar: in a release build any
    problem raises SdkJarRejected, with no override; otherwise each is
    printed in one boxed warning and the run goes on. Returns the problems."""
    problems = _project_lib_sdk_problems(project_dir)
    if not problems:
        return problems
    if _sdk_jar_release_mode():
        raise SdkJarRejected(
            f"{what}: a release build (--release, --require-sdk-compat or "
            f"{_SDK_COMPAT_REQUIRED_ENV}=1) refuses a project lib/ jar that "
            f"carries SDK classes, and there is no override (#350):\n"
            + "".join(f"  - {p}\n" for p in problems))
    bar = "  " + "=" * 72
    print(
        f"{bar}\n"
        f"  WARNING: PROJECT lib/ JAR A RELEASE BUILD WOULD REFUSE: {what}\n"
        + "".join(f"    - {p}\n" for p in problems)
        + f"    This run continues, compiling against and bundling it.\n"
        f"    A release build (--release, --require-sdk-compat or "
        f"{_SDK_COMPAT_REQUIRED_ENV}=1) refuses it (#350).\n"
        f"{bar}",
        file=sys.stderr,
    )
    return problems


def _check_run_sdk_jars(what: str, check_primary: bool = True) -> List[str]:
    """_check_sdk_jars on this run's primary compile jar and compat jars.

    A compat jar path that does not exist is left to the compat pass, which
    reports it as it always has.
    """
    try:
        compat = _resolve_compat_sdk_jars()
    except SdkCompatUnavailable:
        compat = []
    return _check_sdk_jars(what, _primary_compile_jar(), compat,
                           check_primary=check_primary)


def _primary_line_missing_hint(supplied: Dict[str, Path]) -> str:
    """What is actually missing when no supplied jar covers the 9.0 line.

    The 9.0 line's jar is the primary SDK jar, so the hint depends on what
    the primary jar is: absent, or present but another line's or unknown.
    """
    fix = (f"point VCFCF_SDK_JAR (--sdk-jar) at a 9.0.2 jar, or pass one with "
           f"--sdk-compat-jar; reading it needs JDK 17+")
    env = os.environ.get("VCFCF_SDK_JAR", "").strip()
    if env:
        where = f"VCFCF_SDK_JAR is {env}"
        jar: Optional[Path] = Path(env)
        if not jar.is_file():
            return f"VCFCF_SDK_JAR names {env}, which does not exist; {fix}"
    else:
        jar = _primary_sdk_jar(strict=False)
        if jar is None:
            return ("it is the primary SDK jar: put it in adapter_runtime/ as "
                    f"{_SDK_PRIMARY_JAR_NAME} or set VCFCF_SDK_JAR (--sdk-jar); "
                    "reading it needs JDK 17+")
        where = f"the primary SDK jar is adapter_runtime/{jar.name}"
        fix = (f"replace it with a 9.0.2 jar ({_SDK_PRIMARY_JAR_NAME}), or pass "
               f"one with --sdk-compat-jar; reading it needs JDK 17+")
    other = next((key for key, j in supplied.items()
                  if os.path.realpath(j) == os.path.realpath(jar)), None)
    if other is not None:
        what = f"the {other} line's jar ({_jar_identity(jar)})"
    else:
        what = "a jar whose sha256 matches no known jar"
    return (f"{where}, {what}, so the shipped compile and this leg used it "
            f"instead of a 9.0.2 jar; {fix}")


def _sdk_compat_check(
    sources: List[Path], other_jars: List[Path], what: str,
    fail_on_removal: bool = False,
) -> bool:
    """Compile sources once per supported line's SDK jar; nothing is kept.

    other_jars is the rest of the classpath (no SDK jar). The legs are the
    primary SDK jar (9.0, at --release 17) and the compat jars
    (_compat_leg_jars). Every leg runs even when an earlier one fails, so one
    report names every line the source breaks on; then every expected line
    (_expected_compat_lines) no supplied jar matched by sha256 is reported
    as skipped. Returns True when every expected line ran and passed, False
    when anything was skipped (loud notice printed per line). Raises
    SdkBuildError when the source does not compile on a leg, or
    SdkCompatUnavailable when a skip is not allowed
    (VCFCF_SDK_COMPAT_REQUIRED=1). With ``fail_on_removal`` a javac
    ``[removal]`` warning (an API deprecated for removal on the newer JDK)
    fails a leg too: the framework pass sets it, so the framework stays
    warning-free on the Java 25 collectors (issue #242).
    """
    expected = _expected_compat_lines()
    all_ran = True
    failures: List[str] = []
    unavailable: List[str] = []
    supplied: Dict[str, Path] = {}
    unmatched: List[Tuple[Path, str]] = []
    for jar in _compat_leg_jars():
        sha = _sha256_of(jar)
        line = _line_for_sha(sha)
        if line is not None:
            supplied[line.key] = jar
        else:
            unmatched.append((jar, sha))
        try:
            all_ran = _sdk_compat_leg(
                jar, line, sources, other_jars, what, fail_on_removal) and all_ran
        except SdkCompatUnavailable as exc:
            unavailable.append(str(exc))
        except SdkBuildError as exc:
            failures.append(str(exc))
    for line in expected:
        if line.key in supplied:
            continue
        near = [f"{j.name} was supplied but its sha256 {sha[:12]} is not this "
                f"line's" for j, sha in unmatched if j.name in line.names]
        known = " or ".join(
            f"{k.file_name} ({k.platform}, sha256 {k.sha256[:12]})" for k in line.jars)
        if line.key == _PRIMARY_LINE_KEY:
            how = _primary_line_missing_hint(supplied)
        else:
            how = (f"put it in adapter_runtime/ as {line.jar_name} or pass "
                   f"--sdk-compat-jar; reading it needs JDK {line.java}+")
        reason = (
            f"no supplied jar is a known {line.key} jar ({known}; "
            f"{_PROVENANCE_REF}); "
            f"{how}" + "".join(f"; {n}" for n in near)
        )
        try:
            _compat_skip(what, reason, f"the VCF Ops {line.key} SDK jar")
        except SdkCompatUnavailable as exc:
            unavailable.append(str(exc))
        all_ran = False
    if failures:
        raise SdkBuildError("\n\n".join(failures + unavailable))
    if unavailable:
        raise SdkCompatUnavailable("\n\n".join(unavailable))
    return all_ran


_JDK_PACKAGE_RE = re.compile(r"^(java|javax|jdk)\.")


def _classify_compile_misses(raw_stderr: str) -> Tuple[List[str], List[str]]:
    """Split javac -XDrawDiagnostics errors into (JDK library, everything else).

    Raw diagnostics name the qualified type or package each unresolved
    symbol was looked up in; java.*, javax.* and jdk.* mean the leg's Java
    class library lacks it, anything else the SDK jar (or the code).
    """
    jdk: List[str] = []
    other: List[str] = []
    for line in raw_stderr.splitlines():
        m = re.search(r"compiler\.err\.doesnt\.exist: (\S+)", line)
        if m:
            desc = f"package {m.group(1)}"
            (jdk if _JDK_PACKAGE_RE.match(m.group(1)) else other).append(desc)
            continue
        m = re.search(
            r"compiler\.err\.cant\.resolve\.location(?:\.args)?: kindname\.(\w+), "
            r"([^,]*), [^,]*, ([^(]*?), \(compiler\.misc\.location(\.1)?: (.*)\)\s*$",
            line,
        )
        if m:
            kind, name, args, one, loc = m.groups()
            parts = [p.strip() for p in loc.split(",")]
            where = parts[2] if one and len(parts) > 2 else (parts[1] if len(parts) > 1 else "")
            where = re.sub(r"<.*>", "", where)
            sig = f"{name}({args.strip()})" if kind == "method" else name
            desc = f"{kind} {sig} in {where}"
            (jdk if _JDK_PACKAGE_RE.match(where) else other).append(desc)
            continue
        if "compiler.err." in line:
            other.append(line.split("compiler.err.", 1)[1].strip())
    return jdk, other


def _sdk_compat_leg(jar: Path, line: Optional[_CompatLine], sources: List[Path],
                    other_jars: List[Path], what: str,
                    fail_on_removal: bool = False) -> bool:
    """One leg: compile sources against jar at its line's --release.

    line is the supported line the jar's sha256 matched, or None. Returns
    True when it ran and passed, False when skipped.
    """
    if line is not None:
        label = line.key
        target = f"the VCF Ops {label} SDK jar"
    else:
        label = _sdk_jar_label(jar)
        target = f"the VCF Ops {label} SDK jar (sha256 matches no known line)"
    jar_java = _jar_required_java_major(jar)
    release = _compat_leg_release(jar_java)
    # A javac must read the jar's class files and know --release <release>.
    javac, major, tried = _find_compat_javac(release, label)
    if javac is None:
        return _compat_skip(
            what,
            f"no javac can read {jar.name} ({_jar_identity(jar)}): its class "
            f"files are Java {jar_java} (class-file major {jar_java + 44}) and "
            f"the leg compiles at --release {release}, so it needs JDK "
            f"{release} or newer; found {', '.join(tried) or 'no javac'}",
            target,
        )

    sha12 = _sha256_of(jar)[:12]
    classpath = os.pathsep.join(str(j) for j in [jar] + list(other_jars))
    with tempfile.TemporaryDirectory(prefix="vcfcf-sdk-compat-") as tmpdir:
        base = [
            javac,
            # The line's own collector Java: the leg checks that Java's class
            # library (removals and [removal] deprecations included), not the
            # shipped release 11 (issue #252 review B1).
            "--release", str(release),
            "-proc:none",
            # A newer javac may call an older --release obsolete; that note
            # is not a finding of this pass.
            "-Xlint:-options",
            "-cp", classpath,
        ]
        files = [str(s) for s in sources]
        out_dir = Path(tmpdir) / "classes"
        out_dir.mkdir()
        result = subprocess.run(base + ["-d", str(out_dir)] + files,
                                capture_output=True, text=True)
        raw = None
        if result.returncode != 0:
            # Again with raw diagnostics: they name the qualified owner of
            # each unresolved symbol, so a JDK-library miss is not blamed on
            # the SDK jar.
            raw_dir = Path(tmpdir) / "raw"
            raw_dir.mkdir()
            raw = subprocess.run(base + ["-XDrawDiagnostics", "-d", str(raw_dir)] + files,
                                 capture_output=True, text=True)
    if result.returncode != 0:
        output = (result.stderr + result.stdout).strip()
        jdk_misses, other_misses = _classify_compile_misses(
            (raw.stderr + raw.stdout) if raw is not None else "")
        if not jdk_misses and not other_misses:
            # Raw diagnostics unparsed: fall back to the plain output.
            symbols = sorted(set(re.findall(r"symbol:\s+(.+)", output)))
            packages = sorted(set(re.findall(r"package (\S+) does not exist", output)))
            other_misses = [s.strip() for s in symbols] + [f"package {p}" for p in packages]
        parts = []
        if other_misses:
            parts.append(
                f"It references something {target} lacks or has changed, so a "
                f"pak built from it can fail to load on {label}:"
                + "".join(f"\n    missing {m}" for m in sorted(set(other_misses)))
            )
        if jdk_misses:
            parts.append(
                f"It uses Java API that is not in the Java {release} class "
                f"library, the Java the {label} collector runs, so it fails "
                f"there with NoSuchMethodError or NoClassDefFoundError:"
                + "".join(f"\n    missing {m}" for m in sorted(set(jdk_misses)))
            )
        raise SdkBuildError(
            f"SDK compat check failed: {what} does not compile against "
            f"{target} ({jar}, sha256 {sha12}, javac {major}, --release "
            f"{release}).\n" + "\n".join(parts) + f"\n{output}"
        )
    removal = removal_warnings(result.stderr)
    if fail_on_removal and removal:
        raise SdkBuildError(
            f"SDK compat check failed: {what} uses an API deprecated for "
            f"removal on javac {major} (the {label} leg; the 9.1 collectors "
            f"run Java 25), so a future collector JDK can stop loading it:"
            + "".join(f"\n    {w}" for w in removal)
            + f"\n{result.stderr.strip()}"
        )
    print(
        f"  sdk-compat: {what} compiles against {target} "
        f"({jar.name}, sha256 {sha12}, javac {major}, --release {release})",
        file=sys.stderr,
    )
    if result.stderr.strip():
        # Leg warnings matter: [removal] here is against the line's own Java
        # (the 9.1.1 collector runs Java 25).
        print(f"  sdk-compat javac warnings ({label}):\n{result.stderr}", file=sys.stderr)
    return True


def removal_warnings(javac_output: str) -> List[str]:
    """The ``<file>:<line>: warning: [removal] ...`` lines of javac output."""
    return [
        line.strip() for line in (javac_output or "").splitlines()
        if "warning: [removal]" in line
    ]


def _adapter_compat_inputs(project_dir: Path, sources: List[Path]):
    """Sources and classpath for the adapter compat pass.

    The framework source is compiled alongside the adapter when it is
    present (factory and kit both carry it), so the pass covers every class
    the pak ships, and vcfcf-adapter-base.jar (built against the primary jar)
    leaves the classpath. Without the source tree the jar stays on it.
    """
    primary_env = os.environ.get("VCFCF_SDK_JAR", "").strip()
    fw_sources: List[Path] = []
    if _ADAPTER_FRAMEWORK_SRC_DIR.is_dir():
        fw_sources = sorted(_ADAPTER_FRAMEWORK_SRC_DIR.rglob("*.java"))
    other: List[Path] = []
    for jar in _build_classpath_jars(project_dir):
        if "vrops-adapters-sdk" in jar.name:
            continue
        if primary_env and jar == Path(primary_env):
            continue
        if fw_sources and jar.name == _FRAMEWORK_JAR_PATTERN:
            continue
        other.append(jar)
    return fw_sources + list(sources), other


def check_framework_sdk_compat(check_primary: bool = True) -> int:
    """build-framework.sh second pass: framework source vs every compat SDK jar.

    The framework's compile classpath is the SDK jar only, so nothing else
    joins it. Exit codes for build-framework.sh: 0 passed or skipped (notice
    printed), 1 the source does not compile against the jar,
    COMPAT_COULD_NOT_RUN when the pass could not run although required, is
    misconfigured, or a release run refused an SDK jar the kit does not know
    (#343). check_primary=False: the shell already applied the known-jar
    rule to the primary jar (a full build), so only the compat jars are
    checked here; --compat-only passes True.
    """
    sources = sorted(_ADAPTER_FRAMEWORK_SRC_DIR.rglob("*.java"))
    if not sources:
        print(
            f"ERROR: no framework source under {_ADAPTER_FRAMEWORK_SRC_DIR}",
            file=sys.stderr,
        )
        return COMPAT_COULD_NOT_RUN
    try:
        _check_run_sdk_jars("build-framework.sh", check_primary=check_primary)
    except SdkJarRejected as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return COMPAT_COULD_NOT_RUN
    try:
        _sdk_compat_check(sources, [], "framework source", fail_on_removal=True)
    except SdkCompatUnavailable as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return COMPAT_COULD_NOT_RUN
    except SdkBuildError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


# build-framework.sh exit code for "the compat pass could not run" (distinct
# from 1, "ran and found a class or member the jar lacks"). The shell wrapper
# uses the same code when python3 cannot import this module.
COMPAT_COULD_NOT_RUN = 3


def _write_adapter_properties(build_dir: Path, project: SdkProjectDef) -> None:
    """Write adapter.properties into the build dir (root of the entry JAR)."""
    props_content = (
        f"ENTRYCLASS={project.entry_class}\n"
        f"KINDKEY={project.adapter_kind}\n"
    )
    (build_dir / "adapter.properties").write_text(props_content, encoding="utf-8")


def _package_adapter_jar(jar_tool: str, build_dir: Path, jar_path: Path) -> None:
    """Package compiled classes + adapter.properties into the entry JAR."""
    jar_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [jar_tool, "cf", str(jar_path), "-C", str(build_dir), "."]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise SdkBuildError(f"jar packaging failed:\n{result.stderr}\n{result.stdout}")


def _needs_aria_ops_core(build_dir: Path) -> bool:
    """Return True if the compiled classes reference com/vmware/tvs (v1 adapters).

    Scans every .class file in build_dir for the UTF-8 byte sequence
    b'com/vmware/tvs' — this is the constant-pool string prefix for all
    aria-ops-core types (com.vmware.tvs.vrealize.adapter.core.*).
    v2 adapters that extend VcfCfAdapter directly have no such reference
    and return False; v1 adapters that still use UnlicensedAdapter or any
    other TVS type return True.

    This is the gating condition for bundling aria-ops-core in lib/:
      - True  → bundle aria-ops-core (v1 adapter; TVS types needed at runtime)
      - False → do NOT bundle (v2 adapter; no TVS dependency)

    Uses a raw byte scan rather than full class-file parsing — the UTF-8
    string constants in a .class constant pool are stored as raw bytes
    preceded by a CONSTANT_Utf8 tag (0x01), so a substring search is
    sufficient and avoids any additional dependency.
    """
    tvs_marker = b"com/vmware/tvs"
    for class_file in build_dir.rglob("*.class"):
        try:
            data = class_file.read_bytes()
            if tvs_marker in data:
                return True
        except OSError:
            pass
    return False


def _collect_lib_jars(project_dir: Path, build_dir: Optional[Path] = None) -> List[Path]:
    """Collect JARs to bundle in the pak's <adapter>/lib/ directory.

    Always bundle:
      - vcfcf-adapter-base.jar (our framework; never on appliance classpath)
      - project lib/*.jar (optional vendor JARs)

    Conditionally bundle:
      - aria-ops-core-*.jar — ONLY if compiled classes reference com.vmware.tvs.*
        (v1 adapters not yet migrated to framework v2).  Detected automatically
        via _needs_aria_ops_core(build_dir).  When build_dir is not supplied
        (e.g. dry-run callers), aria-ops-core is bundled conservatively to avoid
        producing a broken pak for v1 adapters.
        Once all adapters are migrated to v2, this conditional can be removed.

    Never bundle:
      - vrops-adapters-sdk-*.jar — resolves from the appliance shared classpath
        at runtime (proven by C2 test, build 42, 2026-06-09).  Still on the
        javac compile classpath for Layer 1 SPI access.
      - alive_common.jar / alive_platform.jar — on the appliance shared classpath.
    """
    lib_jars: List[Path] = []

    # Framework JAR — always bundled
    fw_jars = _find_jars(_ADAPTER_RUNTIME_DIR, _FRAMEWORK_JAR_PATTERN)
    if not fw_jars:
        raise SdkBuildError(
            f"vcfcf-adapter-base.jar not found in {_ADAPTER_RUNTIME_DIR}.\n"
            "Build it first: cd vcfcf_managementpacks && "
            "./adapter_framework/build-framework.sh"
        )
    lib_jars.extend(fw_jars)

    # aria-ops-core — bundle only for v1 adapters (com.vmware.tvs.* reference detected)
    # Conservative fallback: if build_dir is unknown, bundle to avoid breaking v1 paks.
    if build_dir is not None:
        bundle_aria = _needs_aria_ops_core(build_dir)
        if bundle_aria:
            print(
                "  lib/: aria-ops-core detected as required (v1 adapter — "
                "com.vmware.tvs.* reference found in compiled classes); bundling.",
                file=sys.stderr,
            )
        else:
            print(
                "  lib/: aria-ops-core NOT required (v2 adapter — no com.vmware.tvs.* "
                "reference in compiled classes); omitting from lib/.",
                file=sys.stderr,
            )
    else:
        bundle_aria = True  # conservative fallback

    if bundle_aria:
        core_jars = _find_jars(_ADAPTER_RUNTIME_DIR, _ARIA_OPS_CORE_PATTERN)
        if not core_jars:
            print(
                "  WARNING: aria-ops-core-*.jar not found in adapter_runtime/ "
                "but the adapter requires it (v1 — TVS reference detected). "
                "The pak may fail to load on the appliance.",
                file=sys.stderr,
            )
        lib_jars.extend(core_jars)

    # vrops-adapters-sdk is NEVER bundled — resolves from appliance classpath.
    # (C2 test confirmed: install + collection succeed without it in lib/.)

    # Project-local vendor JARs
    project_lib = project_dir / "lib"
    if project_lib.is_dir():
        lib_jars.extend(sorted(project_lib.glob("*.jar")))

    return lib_jars


def _load_icon_map(project_dir: Path) -> Dict[str, str]:
    """Load the icon mapping from project_dir/icons/icons.yaml.

    Returns a dict mapping ResourceKind key -> icon filename.
    Also exposes 'adapter_kind_icon' under the special key '_adapter_kind'.
    Returns an empty dict when the file is missing or yaml is unavailable.
    """
    icons_yaml = project_dir / "icons" / "icons.yaml"
    if not icons_yaml.is_file() or not _YAML_AVAILABLE:
        return {}
    with icons_yaml.open(encoding="utf-8") as fh:
        data = _yaml.safe_load(fh) or {}
    mapping: Dict[str, str] = {}
    if "adapter_kind_icon" in data:
        mapping["_adapter_kind"] = data["adapter_kind_icon"]
    for rk, icon in (data.get("resource_kinds") or {}).items():
        mapping[str(rk)] = str(icon)
    return mapping


def _resolve_icon(name: str, project_dir: Path) -> bytes:
    """Resolve an icon file name to its bytes.

    Search order:
      1. project_dir/icons/<name>
      2. templates/icons/<name>
      3. templates/icons/default.svg
    Returns empty bytes only if none of the above exist.
    """
    candidates = [
        project_dir / "icons" / name,
        _HERE / "templates" / "icons" / name,
        _HERE / "templates" / "icons" / "default.svg",
    ]
    for path in candidates:
        if path.is_file():
            return path.read_bytes()
    return b""


def _parse_resource_kind_keys(describe_xml: Path) -> List[str]:
    """Return all ResourceKind key attribute values from describe.xml."""
    try:
        tree = ET.parse(describe_xml)
    except ET.ParseError as exc:
        print(f"  icons: could not parse describe.xml: {exc}", file=sys.stderr)
        return []
    root = tree.getroot()
    # Strip namespace prefix if present
    ns = ""
    if root.tag.startswith("{"):
        ns = root.tag.split("}")[0] + "}"
    keys: List[str] = []
    for rk in root.iter(f"{ns}ResourceKind"):
        key = rk.get("key")
        if key:
            keys.append(key)
    return keys


def _find_world_resource_kind(describe_xml: Path) -> Optional[str]:
    """Return the key of the first ResourceKind with type="1" in describe.xml.

    By convention, the type=1 ResourceKind is the adapter's "World" kind —
    the top-level container used as the owning-adapter SubjectType anchor in
    view XML (spec A2).  Returns None if none is found or the file cannot be
    parsed; callers should log a warning and skip the second SubjectType.
    """
    try:
        tree = ET.parse(describe_xml)
    except ET.ParseError as exc:
        print(
            f"  world-kind: could not parse describe.xml: {exc}",
            file=sys.stderr,
        )
        return None
    root = tree.getroot()
    ns = ""
    if root.tag.startswith("{"):
        ns = root.tag.split("}")[0] + "}"
    for rk in root.iter(f"{ns}ResourceKind"):
        if rk.get("type", "") == "1":
            key = rk.get("key", "")
            if key:
                return key
    return None


def _pack_icons(
    zf: zipfile.ZipFile,
    project: SdkProjectDef,
    project_dir: Path,
    describe_xml: Path,
) -> None:
    """Write conf/images/* icon entries into the open adapters.zip ZipFile.

    Writes:
      <adapter_dir>/conf/images/AdapterKind/<adapter_kind>.svg
      <adapter_dir>/conf/images/ResourceKind/<resource_kind_key>.svg  (one per RK)
      <adapter_dir>/conf/images/TraversalSpec/default.svg

    Directory entries are added before each file group (required by the
    platform's SyncAdapters.extractFiles() — it uses Files.copy() and
    needs parent dirs to pre-exist from explicit zip directory entries).
    """
    adapter_dir = project.adapter_dir_name
    icon_map = _load_icon_map(project_dir)

    def _add_dir(dirname: str) -> None:
        if not dirname.endswith("/"):
            dirname += "/"
        zf.writestr(dirname, "")

    # --- AdapterKind icon ---
    _add_dir(f"{adapter_dir}/conf/images")
    _add_dir(f"{adapter_dir}/conf/images/AdapterKind")
    ak_icon_name = icon_map.get("_adapter_kind", "default.svg")
    ak_icon_bytes = _resolve_icon(ak_icon_name, project_dir)
    zf.writestr(
        f"{adapter_dir}/conf/images/AdapterKind/{project.adapter_kind}.svg",
        ak_icon_bytes,
    )
    print(
        f"  icons: AdapterKind/{project.adapter_kind}.svg <- {ak_icon_name}",
        file=sys.stderr,
    )

    # --- ResourceKind icons ---
    rk_keys = _parse_resource_kind_keys(describe_xml)
    if rk_keys:
        _add_dir(f"{adapter_dir}/conf/images/ResourceKind")
        for rk_key in rk_keys:
            icon_name = icon_map.get(rk_key, "default.svg")
            icon_bytes = _resolve_icon(icon_name, project_dir)
            dest = f"{adapter_dir}/conf/images/ResourceKind/{rk_key}.svg"
            zf.writestr(dest, icon_bytes)
            print(
                f"  icons: ResourceKind/{rk_key}.svg <- {icon_name}",
                file=sys.stderr,
            )

    # --- TraversalSpec icon ---
    _add_dir(f"{adapter_dir}/conf/images/TraversalSpec")
    ts_icon_bytes = _resolve_icon("default.svg", project_dir)
    zf.writestr(
        f"{adapter_dir}/conf/images/TraversalSpec/default.svg",
        ts_icon_bytes,
    )
    print(f"  icons: TraversalSpec/default.svg <- default.svg", file=sys.stderr)


def _generate_version_txt(project: SdkProjectDef) -> str:
    """Generate the content of conf/version.txt from adapter.yaml version fields.

    Format mirrors MPB-generated paks (confirmed against phpIPAM-1.0.0.11.pak and
    Ubiquiti_UniFi-1.0.0.7.pak in tmp/reference_paks/).  The VCF Ops collector reads
    these properties via VersionDotTxt and logs the adapter version on startup; without
    this file every property returns null and the log shows
    '<adapter_kind> adapter version: null.null.null.null.null'.

    Mapping from SdkProjectDef (version = "MAJOR.MINOR.PATCH", build_number = N):
      Major-Version          <- MAJOR
      Minor-Version          <- MINOR
      Implementation-Version <- PATCH.N   (patch + build_number joined by ".")
      Build-Tools-Version-Ref <- N/A      (MPB build toolchain ref; not applicable)
      Adapter-Version-Ref    <- <version>.<build> of the SDK jar the pak is compiled
                                against (_adapter_version_ref: by sha256, else the
                                file name, else "unknown")
      Core-Version-Ref       <- aria-ops-core version from its jar's file name in
                                adapter_runtime/ (default 8.0.0)

    Appliance side only aria-ops-core's UnlicensedAdapter.logAdapterInformation
    reads the two *-Version-Ref values, as plain strings in a log line;
    AdapterLoader reads Major-Version, Minor-Version and Implementation-Version.
    """
    parts = project.version.split(".")
    major = parts[0] if len(parts) > 0 else "1"
    minor = parts[1] if len(parts) > 1 else "0"
    patch = parts[2] if len(parts) > 2 else "0"
    impl = f"{patch}.{project.build_number}"

    # Detect Core-Version-Ref from the aria-ops-core jar present in adapter_runtime/
    core_ver = "8.0.0"
    core_jars = _find_jars(_ADAPTER_RUNTIME_DIR, _ARIA_OPS_CORE_PATTERN)
    if core_jars:
        # aria-ops-core-8.0.0.jar -> "8.0.0"
        stem = core_jars[0].stem  # e.g. "aria-ops-core-8.0.0"
        if "-" in stem:
            core_ver = stem.rsplit("-", 1)[-1]

    # Adapter-Version-Ref: the SDK jar the pak was compiled against
    # (VCFCF_SDK_JAR, else adapter_runtime/), by its bytes, not its name.
    adapter_ver_ref = _adapter_version_ref()

    lines = [
        f"Major-Version={major}",
        f"Minor-Version={minor}",
        f"Implementation-Version={impl}",
        f"Build-Tools-Version-Ref=N/A",
        f"Adapter-Version-Ref={adapter_ver_ref}",
        f"Core-Version-Ref={core_ver}",
    ]
    return "\n".join(lines) + "\n"


def _generate_logging_properties(project: SdkProjectDef) -> Optional[str]:
    """Content of the generated ``<adapter>/conf/logging.properties`` (#313).

    The SDK's ``AdapterLoggerFactoryImpl`` loads
    ``<ADAPTER_HOME>/<adapter jar base name>/conf/logging.properties`` with
    ``java.util.Properties`` and turns each key other than ``MaxFileSize`` /
    ``MaxBackupIndex`` into an ``AdapterLoggerConfig`` whose
    ``levelForAdapterLog`` is the value (``Level.toLevel``).  A logger's
    per-instance file appender takes that level when the entry covers the
    bare logger name; without one the collector root (WARN) governs and INFO
    never reaches ``<Adapter>_<id>.log``.  Vendor paks ship the same shape,
    ``com.vmware.adapter3.nsxt=INFO``.  Evidence:
    knowledge/context/investigations/2026-11-07-componentlogger-routing.md.

    Layout follows the vendor files (NSXTAdapter3, LogAssistAdapter,
    DiagnosticsAdapter3): no header, the appender keys first, then
    ``<package>=<level>``, one ``key=value`` per line.

    Returns None when adapter.yaml sets ``logging.generate: false``.
    """
    cfg = project.logging
    if not cfg.generate:
        return None
    appender = [(k, v) for k, v in cfg.loggers if k in ("MaxFileSize", "MaxBackupIndex")]
    extra = [(k, v) for k, v in cfg.loggers if k not in ("MaxFileSize", "MaxBackupIndex")]
    lines = [f"{k}={v}" for k, v in appender]
    lines.append(f"{project.entry_package}={cfg.level}")
    lines.extend(f"{k}={v}" for k, v in extra)
    return "\n".join(lines) + "\n"


def _logging_properties_bytes(project: SdkProjectDef,
                              project_dir: Path) -> Optional[bytes]:
    """Bytes for ``<adapter>/conf/logging.properties``, or None to ship none.

    An explicit ``conf/logging.properties`` in the adapter source ships
    verbatim and wins over the generated file (and over the ``logging:``
    stanza, which is then ignored with a warning).
    """
    explicit = project_dir / "conf" / "logging.properties"
    if explicit.is_file():
        if project.logging.declared:
            print(
                "  build-sdk: warning: conf/logging.properties in the adapter "
                "source ships as is; the adapter.yaml logging: stanza is ignored",
                file=sys.stderr,
            )
        return explicit.read_bytes()
    text = _generate_logging_properties(project)
    if text is None:
        return None
    # Properties.load(InputStream) reads ISO-8859-1: escape anything beyond
    # ASCII as \uXXXX UTF-16 code units (a non-ASCII Java package name).
    if text.isascii():
        return text.encode("ascii")
    out = []
    for ch in text:
        if ord(ch) < 128:
            out.append(ch)
        else:
            units = ch.encode("utf-16-be")
            out.extend(f"\\u{int.from_bytes(units[i:i + 2], 'big'):04x}"
                       for i in range(0, len(units), 2))
    return "".join(out).encode("ascii")


def check_source_logging_properties(project_dir: Path) -> List[str]:
    """Warnings for an adapter-source ``conf/logging.properties`` (#313).

    That file ships verbatim, and the SDK reads it with
    ``Properties.load(InputStream)`` (ISO-8859-1) and ``Level.toLevel(v,
    null)``, which skips an unknown level without a word.  So flag non-ASCII
    bytes and level values log4j does not know.  ``MaxFileSize`` /
    ``MaxBackupIndex`` are appender settings, not levels.  Returns [] when
    there is no source file.
    """
    path = Path(project_dir) / "conf" / "logging.properties"
    if not path.is_file():
        return []
    where = "conf/logging.properties"
    data = path.read_bytes()
    warnings: List[str] = []
    if any(b >= 0x80 for b in data):
        warnings.append(
            f"{where}: has non-ASCII bytes; the SDK reads it as ISO-8859-1, "
            "so write anything beyond ASCII as \\uXXXX"
        )
    # java.util.Properties line syntax: '#'/'!' comments, a trailing
    # backslash continues the line, the key ends at the first unescaped
    # '=', ':' or whitespace.
    logical: List[str] = []
    pending = ""
    for raw in data.decode("latin-1").splitlines():
        stripped = raw.lstrip()
        if not pending and (not stripped or stripped[0] in "#!"):
            continue
        line = pending + stripped
        pending = ""
        trailing = len(line) - len(line.rstrip("\\"))
        if trailing % 2 == 1:
            pending = line[:-1]
            continue
        logical.append(line)
    if pending:
        logical.append(pending)
    for line in logical:
        m = re.match(r"((?:\\.|[^=:\s\\])*)\s*[=:]?\s*(.*)$", line)
        if not m:
            continue
        key, value = m.group(1), m.group(2).strip()
        if key in ("MaxFileSize", "MaxBackupIndex"):
            continue
        if value.upper() not in LOG4J_LEVELS:
            warnings.append(
                f"{where}: {key!r} has level {value!r}, which log4j does not "
                f"know; the SDK skips the line (levels: {', '.join(LOG4J_LEVELS)})"
            )
    return warnings


def _load_bundled_content(
    raw: dict,
    project_dir: Path,
    repo_root: Path,
):
    """Parse the optional ``bundled_content`` key from a raw adapter.yaml dict.

    Returns a tuple ``(views, dashboards, supermetrics, symptoms, alerts, reports, recommendations)``
    where each is a list of loaded objects.  Returns ``([], [], [], [], [], [], [])``
    when the key is absent or empty.

    Paths in all ``bundled_content.*`` sub-keys are relative to the adapter
    project directory (where adapter.yaml lives), NOT the factory repo root.
    The ``repo_root`` parameter is accepted for backward-compatibility but is
    unused; callers should pass ``project_dir`` for both arguments.

    Accepted sub-keys:
      views:           list of paths → ViewDef objects (vcfcf_dashboards)
      dashboards:      list of paths → Dashboard objects (vcfcf_dashboards)
      supermetrics:    list of paths → SuperMetricDef objects (vcfcf_supermetrics)
      symptoms:        list of paths → SymptomDef objects (vcfcf_symptoms)
      alerts:          list of paths → AlertDef objects (vcfcf_alerts)
      reports:         list of paths → ReportDef objects (vcfcf_reports)
      recommendations: list of paths → Recommendation objects (vcfcf_alerts)

    Raises:
        SdkBuildError: if a listed path does not exist or fails to load.
    """
    bundled = raw.get("bundled_content") or {}
    if not bundled:
        return [], [], [], [], [], [], []

    try:
        from vcfcf_dashboards.loader import load_view, load_dashboard, check_unique_summary_for, check_dashboard_navigations
    except ImportError as exc:
        raise SdkBuildError(
            f"bundled_content requires vcfcf_dashboards to be installed: {exc}"
        ) from exc

    views = []
    for rel in (bundled.get("views") or []):
        path = (project_dir / rel).resolve()
        if not path.is_file():
            raise SdkBuildError(
                f"bundled_content.views: path not found: {path} "
                f"(resolved from '{rel}' relative to {project_dir})"
            )
        try:
            v = load_view(path, enforce_framework_prefix=False)
        except Exception as exc:
            raise SdkBuildError(
                f"bundled_content.views: failed to load {path}: {exc}"
            ) from exc
        views.append(v)

    dashboards = []
    for rel in (bundled.get("dashboards") or []):
        path = (project_dir / rel).resolve()
        if not path.is_file():
            raise SdkBuildError(
                f"bundled_content.dashboards: path not found: {path} "
                f"(resolved from '{rel}' relative to {project_dir})"
            )
        try:
            d = load_dashboard(path, enforce_framework_prefix=False)
        except Exception as exc:
            raise SdkBuildError(
                f"bundled_content.dashboards: failed to load {path}: {exc}"
            ) from exc
        # Cross-validate View widgets against the bundled views now, so a
        # dashboard listed without its views fails here with the view name
        # instead of at render time (or, before the render guard, shipping a
        # view NAME in viewDefinitionId).
        try:
            d.validate({v.name: v for v in views}, enforce_framework_prefix=False)
        except Exception as exc:
            raise SdkBuildError(
                f"bundled_content.dashboards: {path}: {exc} "
                f"(list the referenced views under bundled_content.views)"
            ) from exc
        # Widget-type and omit: version floors (issue #199, W3) are checked
        # after the load by check_bundled_version_floors, so validate-sdk
        # reports them beside the other bundled-content checks (W8).
        dashboards.append(d)

    # Validate every bundled dashboard against the bundled views, mirroring
    # vcfcf_dashboards.loader.load_all().  load_dashboard() alone only parses;
    # the cross-object invariants (widget/view resolution, and the Summary-page
    # rule that a summary_for dashboard may not carry a pinned or self-provider
    # widget) live in Dashboard.validate().  Without this the pak path could
    # ship a Summary dashboard that stays pinned instead of inheriting the page
    # object.
    _views_by_name = {v.name: v for v in views}
    for d in dashboards:
        try:
            # A pak may reference a view shipped by a sibling pak installed
            # alongside it; that is authored as the sibling view's UUID, which
            # the loader's raw-UUID passthrough accepts.  An unmatched bare
            # name is a typo here exactly as it is in the repo-wide corpus.
            # Each dashboard was already validated once in the load loop
            # above, which emitted its advisory warnings (name length #198,
            # widget minimum version #199); silence them here so they print
            # once per dashboard.  Errors still raise.
            import warnings as _warnings
            with _warnings.catch_warnings():
                _warnings.simplefilter("ignore")
                d.validate(_views_by_name, enforce_framework_prefix=False)
        except Exception as exc:
            src = getattr(d, "source_path", None) or d.name
            raise SdkBuildError(
                f"bundled_content.dashboards: {src} failed validation: {exc}"
            ) from exc
    try:
        check_unique_summary_for(dashboards)
    except Exception as exc:
        raise SdkBuildError(f"bundled_content.dashboards: {exc}") from exc
    # Dashboard Navigation: a named target must be one of this pak's own
    # dashboards (the pak is the import unit), resolved unambiguously.
    nav_errors = check_dashboard_navigations(dashboards)
    if nav_errors:
        raise SdkBuildError(
            "bundled_content.dashboards: Dashboard Navigation target(s) must be "
            "dashboards bundled in this pak:\n" + "\n".join(f"  - {e}" for e in nav_errors)
        )

    # --- Super Metrics ---
    supermetrics = []
    for rel in (bundled.get("supermetrics") or []):
        path = (project_dir / rel).resolve()
        if not path.is_file():
            raise SdkBuildError(
                f"bundled_content.supermetrics: path not found: {path} "
                f"(resolved from '{rel}' relative to {project_dir})"
            )
        try:
            from vcfcf_supermetrics.loader import load_file as _load_sm
            sm = _load_sm(path, enforce_framework_prefix=False)
        except Exception as exc:
            raise SdkBuildError(
                f"bundled_content.supermetrics: failed to load {path}: {exc}"
            ) from exc
        supermetrics.append(sm)

    # --- Symptoms ---
    symptoms = []
    for rel in (bundled.get("symptoms") or []):
        path = (project_dir / rel).resolve()
        if not path.is_file():
            raise SdkBuildError(
                f"bundled_content.symptoms: path not found: {path} "
                f"(resolved from '{rel}' relative to {project_dir})"
            )
        try:
            from vcfcf_symptoms.loader import load_file as _load_sym
            sym = _load_sym(path, enforce_framework_prefix=False)
        except Exception as exc:
            raise SdkBuildError(
                f"bundled_content.symptoms: failed to load {path}: {exc}"
            ) from exc
        symptoms.append(sym)

    # --- Alerts ---
    alerts = []
    for rel in (bundled.get("alerts") or []):
        path = (project_dir / rel).resolve()
        if not path.is_file():
            raise SdkBuildError(
                f"bundled_content.alerts: path not found: {path} "
                f"(resolved from '{rel}' relative to {project_dir})"
            )
        try:
            from vcfcf_alerts.loader import load_file as _load_alert
            alert = _load_alert(path, enforce_framework_prefix=False)
        except Exception as exc:
            raise SdkBuildError(
                f"bundled_content.alerts: failed to load {path}: {exc}"
            ) from exc
        alerts.append(alert)

    # --- Reports ---
    reports = []
    for rel in (bundled.get("reports") or []):
        path = (project_dir / rel).resolve()
        if not path.is_file():
            raise SdkBuildError(
                f"bundled_content.reports: path not found: {path} "
                f"(resolved from '{rel}' relative to {project_dir})"
            )
        try:
            from vcfcf_reports.loader import load_file as _load_report
            # Resolve view/dashboard name cross-references against the
            # adapter project's own views/ and dashboards/ directories, not
            # the factory-default content/views and content/dashboards
            # (vcfcf_reports.loader.load_file's fallback). Without this, a
            # report referencing a view that lives only under the adapter
            # repo (e.g. content/sdk-adapters/<name>/views/) resolves to an
            # empty view index and fails with "could not be resolved".
            report = _load_report(
                path,
                views_dir=project_dir / "views",
                dashboards_dir=project_dir / "dashboards",
                enforce_framework_prefix=False,
            )
        except Exception as exc:
            raise SdkBuildError(
                f"bundled_content.reports: failed to load {path}: {exc}"
            ) from exc
        reports.append(report)

    # --- Recommendations ---
    recommendations = []
    for rel in (bundled.get("recommendations") or []):
        path = (project_dir / rel).resolve()
        if not path.is_file():
            raise SdkBuildError(
                f"bundled_content.recommendations: path not found: {path} "
                f"(resolved from '{rel}' relative to {project_dir})"
            )
        try:
            from vcfcf_alerts.loader import load_recommendation_file as _load_rec
            rec = _load_rec(path, enforce_framework_prefix=False)
        except Exception as exc:
            raise SdkBuildError(
                f"bundled_content.recommendations: failed to load {path}: {exc}"
            ) from exc
        recommendations.append(rec)

    return views, dashboards, supermetrics, symptoms, alerts, reports, recommendations


def _build_views_zip_bytes(views: list, sm_scope: Optional[List[Path]] = None) -> bytes:
    """Render ``views`` (list of ViewDef) to a zip containing content.xml.

    Returns the zip bytes.  The zip structure mirrors what the VCF Ops
    content importer expects inside a views import payload.

    ``sm_scope``: the bundled SM YAML files SM name resolution is restricted
    to (same scoped-resolution contract used at pak build time). None is an
    empty scope (issue #270): a name-form column must name a bundled SM.
    """
    from vcfcf_dashboards.render import render_views_xml
    from vcfcf_supermetrics.loader import sm_id_map as _sm_id_map
    xml_text = render_views_xml(
        views, sm_map=_sm_id_map(list(sm_scope or [])), sm_scope_active=True
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("content.xml", xml_text)
    return buf.getvalue()


def _assemble_adapters_zip(
    project: SdkProjectDef,
    project_dir: Path,
    adapter_jar: Path,
    lib_jars: List[Path],
    views_zip_bytes: Optional[bytes] = None,
) -> bytes:
    """Build adapters.zip in memory and return as bytes.

    Structure:
      manifest.txt                     [JSON — identical to outer pak manifest.txt]
      eula.txt
      resources/resources.properties
      <adapter_kind>.jar               [entry JAR]
      <adapter_kind>/
        conf/
          describe.xml
          version.txt
          logging.properties       [unless logging.generate: false and no source copy]
          resources/resources.properties
          views/
            views.zip                  [optional; present when views_zip_bytes given]
        lib/
          vcfcf-adapter-base.jar
          aria-ops-core-*.jar   [v1 adapters only — conditionally included by _collect_lib_jars]
          [project lib/*.jar]

    Note: declarative content (dashboards, views) is NOT written inside
    adapters.zip.  The platform only auto-imports the outer pak's content/
    directory (spec A4).  Content lives exclusively in the outer pak.
    """
    buf = io.BytesIO()
    adapter_dir = project.adapter_dir_name

    def _add_dir(zf: zipfile.ZipFile, dirname: str) -> None:
        """Add an explicit zero-byte directory entry to the zip.

        The platform's SyncAdapters.extractFiles() uses Files.copy()
        which requires parent directories to exist.  It creates them
        from explicit directory entries in the zip — without these,
        extraction fails with NoSuchFileException.
        """
        if not dirname.endswith("/"):
            dirname += "/"
        zf.writestr(dirname, "")

    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        # Inner manifest.txt — JSON format, identical to outer pak manifest.txt.
        zf.writestr("manifest.txt", _generate_outer_manifest(project))

        # eula.txt — duplicated from outer pak per wire format: the factory
        # MIT LICENSE, or adapter.yaml eula_file (#336)
        zf.writestr("eula.txt", _pak_eula(project))

        # default.svg — pak icon duplicated inside adapters.zip (validate phase
        # checks for it).  Use the AdapterKind icon so Repository/Accounts
        # shows the real icon instead of a black-square placeholder.
        icon_map = _load_icon_map(project_dir)
        ak_icon_name = icon_map.get("_adapter_kind", "default.svg")
        pak_icon_bytes = _resolve_icon(ak_icon_name, project_dir)
        zf.writestr("default.svg", pak_icon_bytes)

        # resources/ directory + resources.properties at adapters.zip root
        _add_dir(zf, "resources")
        res_file = project_dir / "resources" / "resources.properties"
        if res_file.is_file():
            zf.writestr("resources/resources.properties",
                        res_file.read_bytes())
        else:
            zf.writestr("resources/resources.properties", "")

        # Entry JAR at the root of adapters.zip
        zf.write(adapter_jar, adapter_jar.name)

        # Adapter subdirectory tree — explicit dir entries first
        _add_dir(zf, adapter_dir)
        _add_dir(zf, f"{adapter_dir}/conf")
        _add_dir(zf, f"{adapter_dir}/conf/resources")
        _add_dir(zf, f"{adapter_dir}/lib")
        _add_dir(zf, f"{adapter_dir}/work")
        _add_dir(zf, f"{adapter_dir}/doc")

        # describe.xml
        describe_src = project_dir / "describe.xml"
        if not describe_src.is_file():
            raise SdkBuildError(
                f"describe.xml not found in {project_dir}. "
                "Every Tier 2 adapter must have a describe.xml."
            )
        zf.write(describe_src, f"{adapter_dir}/conf/describe.xml")

        # conf/version.txt — required by UnlicensedAdapter.logAdapterInformation().
        # Without it every property returns null and the collector logs
        # '<adapter_kind> adapter version: null.null.null.null.null'.
        zf.writestr(
            f"{adapter_dir}/conf/version.txt",
            _generate_version_txt(project),
        )

        # conf/logging.properties (factory #313): the vendor mechanism that
        # gives the pak's loggers their per-instance adapter log level.
        logging_bytes = _logging_properties_bytes(project, project_dir)
        if logging_bytes is not None:
            zf.writestr(f"{adapter_dir}/conf/logging.properties", logging_bytes)

        # conf/resources/resources.properties
        if res_file.is_file():
            zf.write(res_file, f"{adapter_dir}/conf/resources/resources.properties")
        else:
            zf.writestr(f"{adapter_dir}/conf/resources/resources.properties", "")

        # conf/profiles/ — optional bundled data files (benchmark CSVs, etc.)
        # Walk recursively so adapter authors can group files by purpose
        # (e.g. profiles/canonical/*.csv for normalized data versus
        # profiles/*.csv for raw source data). Relative paths are preserved.
        #
        # IMPORTANT: for every file at path <prefix>/a/b/c/file the platform's
        # .upload staging extractor requires explicit zero-byte directory entries
        # for every ancestor path: <prefix>/a/, <prefix>/a/b/, <prefix>/a/b/c/.
        # Without these, Files.copy() fails with NoSuchFileException.
        # We use a seen-set to write each directory entry exactly once.
        profiles_dir = project_dir / "profiles"
        if profiles_dir.is_dir():
            _add_dir(zf, f"{adapter_dir}/conf/profiles")
            _dirs_written: set[str] = {f"{adapter_dir}/conf/profiles/"}
            for pf in sorted(profiles_dir.rglob("*")):
                if pf.is_file():
                    rel = pf.relative_to(profiles_dir).as_posix()
                    # Emit a dir entry for every ancestor between profiles/ and file.
                    parts = rel.split("/")
                    for depth in range(1, len(parts)):
                        ancestor = f"{adapter_dir}/conf/profiles/" + "/".join(parts[:depth]) + "/"
                        if ancestor not in _dirs_written:
                            _add_dir(zf, ancestor.rstrip("/"))
                            _dirs_written.add(ancestor)
                    zf.write(pf, f"{adapter_dir}/conf/profiles/{rel}")

        # conf/views/views.zip — belt-and-suspenders copy of rendered views
        if views_zip_bytes is not None:
            _add_dir(zf, f"{adapter_dir}/conf/views")
            zf.writestr(f"{adapter_dir}/conf/views/views.zip", views_zip_bytes)

        # NOTE: content/ is NOT written inside adapters.zip.
        # The platform only auto-imports the outer pak's content/ directory
        # (spec A4 — inner <adapter>/content/ is dead weight, never processed).
        # Declarative content lives exclusively in the outer pak's content/ tree.

        # lib/ directory — bundled JARs
        for jar in lib_jars:
            zf.write(jar, f"{adapter_dir}/lib/{jar.name}")

        # #336: a pak with its own EULA still carries the MIT notice of the
        # bundled vcfcf-adapter-base.jar, beside the jar.  Written only when
        # eula_file is set, so a default pak's member list is unchanged.
        if project.eula_bytes is not None:
            zf.writestr(f"{adapter_dir}/lib/{FRAMEWORK_NOTICE_NAME}",
                        _framework_notice())

        # conf/images/ — icons per ResourceKind and AdapterKind
        _pack_icons(zf, project, project_dir, describe_src)

    return buf.getvalue()


# Notice for the bundled MIT framework jar when the pak sets its own EULA (#336).
FRAMEWORK_NOTICE_NAME = "vcfcf-adapter-base-LICENSE.txt"


def _pak_eula(project: SdkProjectDef):
    """eula.txt content: adapter.yaml eula_file bytes, else the factory LICENSE.

    The override is the bytes load_sdk_project validated, never a re-read of
    the file, so both eula.txt copies are what validation checked.  The
    default path returns ``_read_license()`` unchanged, so a pak with no
    eula_file is byte-identical to before #336.
    """
    if project.eula_bytes is not None:
        return project.eula_bytes
    return _read_license()


def _framework_notice() -> str:
    """The factory LICENSE, shipped as the base jar's MIT notice (#336).

    Unlike eula.txt, an empty notice is never acceptable: fail the build
    rather than ship one when LICENSE is missing.
    """
    if not _LICENSE_PATH.is_file():
        raise SdkBuildError(
            f"LICENSE not found at {_LICENSE_PATH}: adapter.yaml eula_file is "
            f"set, so the pak must carry the factory MIT LICENSE as "
            f"lib/{FRAMEWORK_NOTICE_NAME}, the notice for the bundled "
            f"vcfcf-adapter-base.jar."
        )
    return _read_license()


def _attribution_report(project: SdkProjectDef) -> List[str]:
    """build-sdk's informational vendor and EULA lines (#336).  Not warnings."""
    # Both values are validated one-line strings, so they print as-is.
    if project.vendor_declared:
        vendor = f"  vendor: {project.vendor} (adapter.yaml vendor)"
    else:
        vendor = (f"  vendor: {DEFAULT_VENDOR} (default; set adapter.yaml "
                  f"vendor: and vendor_contact: to name the pak's author)")
    lines = [vendor]
    if project.vendor_contact:
        lines.append(f"  vendor contact: {project.vendor_contact}")
    if project.eula_bytes is not None:
        lines.append(f"  eula: {project.eula_file} (adapter.yaml eula_file); "
                     f"factory MIT LICENSE ships as lib/{FRAMEWORK_NOTICE_NAME}")
    else:
        lines.append("  eula: factory MIT LICENSE (default)")
    return lines


def _html_text(s: str) -> str:
    """Escape text for an HTML element body or attribute value.

    Non-ASCII becomes a numeric character reference.
    """
    escaped = html.escape(s, quote=True)
    return escaped.encode("ascii", "xmlcharrefreplace").decode("ascii")


def _build_overview_packed(project: SdkProjectDef) -> bytes:
    """Build overview.packed — a ZIP archive with the required directory structure.

    The overview.packed file is a ZIP archive that the VCF Ops Overview tab in
    the Solutions UI uses to render the adapter's overview page.  Per the vendor
    8.13 specification (Solution install/uninstall §9), the structure must be:

        overview/
          light/
            overview.html      # light-theme variant
          dark/
            overview.html      # dark-theme variant (mandatory — both themes required)

    Both light/ and dark/ subdirectories are mandatory.  The platform renders the
    appropriate variant based on the UI theme setting.  The HTML content can be
    identical between variants (or vary by CSS class); the platform only checks
    structure, not HTML semantics.

    Note: despite spec/18 §A0 (Pass 29), this file does NOT gate DEPLOY_NEW_UPGRADE_CONTENT
    or content/ import for solution paks.  Step 5 is skipped for all solution paks;
    content delivery for SDK adapter paks flows through step 15 (APPLY_ADAPTER).
    The overview.packed file is present for cosmetic UI completeness (certification
    checklist requirement), not install-pipeline gating.  See spec/18 §Pass 30.

    Reference size from VCFAutomation-902025137921.pak: 5,772 B.

    Every adapter.yaml string on the page (name, description, vendor and,
    when set, vendor_contact) goes through ``_html_text``: HTML-escaped with
    non-ASCII as character references, so it reads back as the original
    text whatever charset the UI decodes with (#336, #338).  The Version
    line needs none: the loader holds version to digits and dots and
    build_number to an int.
    """
    name = _html_text(project.name)
    description = _html_text(project.description.strip())
    attribution = f"  <p>Vendor: {_html_text(project.vendor)}</p>\n"
    if project.vendor_contact:
        attribution += f"  <p>Contact: {_html_text(project.vendor_contact)}</p>\n"
    light_html = (
        "<!DOCTYPE html>\n"
        "<html lang=\"en\" class=\"light\">\n"
        "<head>\n"
        "  <meta charset=\"UTF-8\">\n"
        f"  <title>{name}</title>\n"
        "  <style>\n"
        "    body { font-family: sans-serif; margin: 2em; color: #222; background: #fff; }\n"
        "    h1 { font-size: 1.4em; }\n"
        "    p  { font-size: 0.95em; color: #555; }\n"
        "  </style>\n"
        "</head>\n"
        "<body>\n"
        f"  <h1>{name}</h1>\n"
        f"  <p>Version {project.version}.{project.build_number}</p>\n"
        f"  <p>{description}</p>\n"
        f"{attribution}"
        "</body>\n"
        "</html>\n"
    )
    dark_html = (
        "<!DOCTYPE html>\n"
        "<html lang=\"en\" class=\"dark\">\n"
        "<head>\n"
        "  <meta charset=\"UTF-8\">\n"
        f"  <title>{name}</title>\n"
        "  <style>\n"
        "    body { font-family: sans-serif; margin: 2em; color: #eee; background: #1a1a1a; }\n"
        "    h1 { font-size: 1.4em; }\n"
        "    p  { font-size: 0.95em; color: #aaa; }\n"
        "  </style>\n"
        "</head>\n"
        "<body>\n"
        f"  <h1>{name}</h1>\n"
        f"  <p>Version {project.version}.{project.build_number}</p>\n"
        f"  <p>{description}</p>\n"
        f"{attribution}"
        "</body>\n"
        "</html>\n"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        # Explicit directory entries required for correct extraction on the appliance
        z.writestr("overview/", "")
        z.writestr("overview/light/", "")
        z.writestr("overview/dark/", "")
        z.writestr("overview/light/overview.html", light_html)
        z.writestr("overview/dark/overview.html", dark_html)
    return buf.getvalue()


def _pak_minimum_ops_version() -> str:
    """``manifest.txt`` ``vcops_minimum_version``: the oldest supported
    line's major.minor, as ``<major>.<minor>.0`` ("8.18.0" while 8.18.7 is
    the oldest line in ``_SDK_COMPAT_LINES``).

    Owner decision 2026-11-14: a Tier 2 pak supports the whole 8.18.x line
    (tested on 8.18.7), so the floor follows ``_SDK_COMPAT_LINES`` instead of
    a second constant. The content and Section gates keep keying on the
    tested line itself (``_oldest_supported_line``); only this declared floor
    is widened to the line. Was a hardcoded "8.0.0".
    """
    major, minor = _oldest_supported_line().split(".")[:2]
    return f"{major}.{minor}.0"


def _generate_outer_manifest(project: SdkProjectDef) -> str:
    """Generate the outer pak manifest.txt JSON.

    The STAGE phase of the VCF Ops install pipeline requires the
    "adapters" key to locate adapters.zip.  Both "adapters" and
    "adapter_kinds" are present in working paks (confirmed against
    MPB-built paks and the pak wire format doc).
    """
    manifest = {
        "display_name": project.name,
        "name": project.name,
        "description": project.description,
        "version": f"{project.version}.{project.build_number}",
        "vcops_minimum_version": _pak_minimum_ops_version(),
        "disk_space_required": 500,
        "eula_file": "eula.txt",
        "platform": ["Linux VA"],
        "vendor": project.vendor,
        "pak_icon": "default.svg",
        "license_type": "",
        "run_scripts_on_all_nodes": "false",
        "pak_validation_script": {"script": ""},
        "adapter_pre_script": {"script": ""},
        "adapter_post_script": {"script": ""},
        "adapters": ["adapters.zip"],
        "adapter_kinds": [project.adapter_kind],
    }
    return json.dumps(manifest, indent=4)


def _view_slug(view_name: str, view_id: str) -> str:
    """Derive a filesystem-safe directory name from a view name.

    Used to produce ``content/reports/<slug>/content.xml`` entries that match
    the VMware first-party pak convention (subdirectory per view).

    The slug is taken from :func:`id_basis_name`, the legacy spelling of a
    factory name, so the in-pak path does not move with the prefix rename
    (knowledge/context/authoring/prefix_migration.md). Every content path
    below (dashboards, super metrics, symptoms, alerts) does the same.
    """
    slug = id_basis_name(view_name).replace("/", "_").replace(" ", "_").replace("[", "").replace("]", "")
    slug = "".join(c for c in slug if c.isalnum() or c in "_-")
    slug = slug.strip("_")
    return slug or view_id


def _generate_outer_resources_properties(project: SdkProjectDef) -> str:
    """Generate resources/resources.properties for the outer pak root.

    Format matches VCFAutomation-902025137921.pak and other Broadcom-shipped paks:
        version=1
        DISPLAY_NAME=<human name>
        DESCRIPTION=<description>
        VENDOR=<vendor>

    This is the localization bundle for the solution itself (shown in the
    Solutions UI and pak installer dialogs).

    Its reader is not Java: the platform's pak manager
    (``vcopsPakManager.py`` with ``vc_ops_resource_bundle.py``, byte-identical
    on the 8.18, 9.0.2 and 9.1.1 lab appliances) decodes the file as UTF-8 and parses
    it with Python's ``configparser``, which knows no ``\\uXXXX`` escapes. So
    every value is written as raw UTF-8 (the pak is a zip and ``writestr``
    encodes str as UTF-8), the three keys alike; only backslash and line
    breaks are escaped, as before (#336 had ``VENDOR`` written as ``\\uXXXX``,
    which this reader would show literally). Evidence:
    knowledge/context/tier2_architecture.md, "Who reads the pak-root
    resources.properties".
    """
    # Backslash and line breaks escaped, everything else as is (UTF-8).
    def _prop_escape(s: str) -> str:
        return s.replace("\\", "\\\\").replace("\n", "\\n").replace("\r", "\\r")

    lines = [
        "# Solution localization",
        "version=1",
        f"DISPLAY_NAME={_prop_escape(project.name)}",
        f"DESCRIPTION={_prop_escape(project.description.strip())}",
        f"VENDOR={_prop_escape(project.vendor)}",
        "",
    ]
    return "\n".join(lines)


def _generate_content_resources_properties(project_dir: Path) -> str:
    """Generate content/resources/resources.properties from resources.properties.

    Reads the project's resources/resources.properties which maps all nameKey
    integers to display strings (and optional .description entries).  Emits
    only the entries whose keys are numeric — these are the nameKey values
    used in describe.xml SymptomDefinition/AlertDefinition/Recommendation
    nameKey attributes.

    Format (matches /tmp/app_osucp/content/resources/resources.properties):
        <nameKey>=<display name>
        <nameKey>.description=<long description>

    The adapter-wide resources.properties already carries all numeric keys
    (1–27 for resource kind labels, 100–105 for alert/symptom/rec labels).
    We re-emit them as-is in the content/resources/ bundle so the platform's
    content-import path has access to the same strings.
    """
    res_path = project_dir / "resources" / "resources.properties"
    if not res_path.is_file():
        return "# content resource localization\n"

    raw = res_path.read_text(encoding="utf-8")
    lines_out = ["# Content resource localization"]
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if "=" not in stripped:
            continue
        key, _, val = stripped.partition("=")
        key = key.strip()
        val = val.strip()
        # Only emit numeric keys (nameKey integers).
        # The base key may be "<N>" or "<N>.description" (for two-part entries).
        # Split on "." and check whether the first segment is a pure integer.
        base_key = key.split(".")[0]
        try:
            int(base_key)
            lines_out.append(f"{key}={val}")
        except ValueError:
            pass  # skip non-numeric keys (e.g. VENDOR, DISPLAY_NAME, VENDOR)
    lines_out.append("")
    return "\n".join(lines_out)


def _dashboard_short_name(dashboard_name: str, name_path: str) -> str:
    """Strip the namePath/ prefix from a dashboard name to get the short display name.

    The dashboard JSON carries `name: "<namePath>/<display name>"` when the
    dashboard is placed in a folder.  The localization key in resources.properties
    uses only the short display name (portion after the last slash).

    If name_path is given and the dashboard name starts with it, strip it.
    Otherwise strip any leading path segment.

    Example:
        dashboard_name = "[VCF CF] Compliance Fleet Overview"
        name_path      = "VCF Content Factory"
        → "[VCF CF] Compliance Fleet Overview"   (name_path not a prefix)

    The namePath itself gets its own localization entry (folder label).
    """
    # The dashboard name in YAML does NOT include the namePath prefix.
    # The rendered JSON prepends namePath/ but the YAML name is the plain name.
    # We use the YAML name directly as the localization key.
    return dashboard_name


_PROPS_CONTROL_ESCAPES = {"\t": "\\t", "\n": "\\n", "\r": "\\r", "\f": "\\f"}


def _java_properties_escape(text: str, *, key: bool) -> str:
    """Escape one key or value of a content ``.properties`` file so
    ``java.util.Properties.load`` reads it back exactly, under either reader.

    Backslash and the four control escapes always; in a key also space,
    ``=``, ``:``, ``#`` and ``!`` (a key starting with ``#`` or ``!`` made the
    line a comment); in a value a leading space. Every other character
    outside printable ASCII is written as ``\\uXXXX`` (UTF-16 code units), so
    the file is ASCII and reads the same through a UTF-8 ``Reader`` and the
    ISO-8859-1 ``Properties.load(InputStream)``: which one the importer uses
    for ``content/reports/*/resources/`` and the dashboard bundles is not
    recorded. Only for these content bundles: the pak-root
    ``resources/resources.properties`` is read by Python ``configparser``,
    which knows no ``\\u`` escapes (``_generate_outer_resources_properties``).
    """
    out = []
    for i, ch in enumerate(text):
        if ch == "\\":
            out.append("\\\\")
        elif ch in _PROPS_CONTROL_ESCAPES:
            out.append(_PROPS_CONTROL_ESCAPES[ch])
        elif key and ch in " =:#!":
            out.append("\\" + ch)
        elif not key and ch == " " and i == 0:
            out.append("\\ ")
        elif " " <= ch <= "~":
            out.append(ch)
        else:
            units = ch.encode("utf-16-be", "surrogatepass")
            out.extend(f"\\u{int.from_bytes(units[j:j + 2], 'big'):04x}"
                       for j in range(0, len(units), 2))
    return "".join(out)


def _java_properties_escape_key(key: str) -> str:
    """Escape a Java properties key (``_java_properties_escape``)."""
    return _java_properties_escape(key, key=True)


def _java_properties_escape_value(value: str) -> str:
    """Escape a Java properties value so ``Properties.load`` reads it back whole.

    An unescaped line break ended the value and turned the next line into a
    key of its own: 0.0.0.15 of the vCommunity Java pak carried 34 such stray
    entries, each a localized description cut to its first line (2026-11-14,
    knowledge/context/investigations/2026-11-14-pak-content-silent-drops.md).
    """
    return _java_properties_escape(value, key=False)


def _has_text(value) -> bool:
    """Whether a localization text is worth an entry.

    The content schema gives a localization value ``minLength 1``: one
    ``key=`` line fails the import of its whole ``content/reports/<dir>/``
    (``cvc-minLength-valid``, 9.0.2 and 9.1.1, 2026-11-14). An empty or blank
    text has nothing to localize, so no entry is written (the ViewDef XML
    carries no ``localizationKey`` for it either, so nothing dangles).
    """
    return value is not None and bool(str(value).strip())


def _render_properties(entries: List[Tuple[str, str]], header: str = "",
                       where: str = "", blank_after: Optional[int] = None) -> str:
    """The ``.properties`` text for ``(key, value)`` entries (unescaped).

    Read back with the factory's ``java.util.Properties`` reader before it
    is returned: an entry that does not come back exactly (a key read as a
    comment, a value cut at a line break) is a build error naming the
    entry, never a silently different bundle.
    """
    lines = [header] if header else []
    for i, (k, v) in enumerate(entries):
        lines.append(f"{_java_properties_escape_key(k)}={_java_properties_escape_value(v)}")
        if blank_after is not None and i + 1 == blank_after:
            lines.append("")
    lines.append("")
    text = "\n".join(lines)
    read = [(k, v) for _line, k, v in _jprops.load_entries(text)]
    if read != [(k, str(v)) for k, v in entries]:
        bad = next((e for e, r in zip(entries, read + [None] * len(entries)) if e != r), None)
        raise SdkBuildError(
            f"{where or 'localization bundle'}: the entry {bad!r} does not read back "
            f"as written from the generated properties file (a builder bug)."
        )
    return text


def _generate_dashboard_resources_properties(dashboard, name_path: str) -> str:
    """Generate content/dashboards/<slug>/resources/resources.properties.

    Format (matches /tmp/app_osucp/content/dashboards/sdwan/resources/resources.properties):
        <dashboard_name>=<dashboard display name>
        <dashboard_name>.<widget_title>=<widget display name>
        ...
        <name_path>=<folder label>

    Keys with spaces are backslash-escaped (Java .properties convention).

    Args:
        dashboard: Dashboard dataclass instance.
        name_path: The dashboard's namePath (folder label, e.g. "VCF Content Factory").
    """
    entries: List[Tuple[str, str]] = []
    blank_after = None
    # Folder label — the namePath itself gets a top-level entry (and a blank
    # line after it, as before)
    if _has_text(name_path):
        entries.append((name_path, name_path))
        blank_after = 1
    # Dashboard entry — key is the dashboard name, value is the display name
    if _has_text(dashboard.name):
        entries.append((dashboard.name, dashboard.name))
    # Per-widget entries — key is "<dashboard_name>.<widget_title>"
    # (an empty or blank title has no entry: values are never empty).
    for w in dashboard.widgets:
        if _has_text(w.title):
            entries.append((f"{dashboard.name}.{w.title}", w.title))
    return _render_properties(entries, "#Dashboard Localization",
                              where=f"dashboard '{dashboard.name}' resources.properties",
                              blank_after=blank_after)


def _generate_view_content_properties(view) -> str:
    """Generate content/reports/<slug>/resources/content.properties.

    Format (matches /tmp/app_osucp/content/reports/sdwan/resources/content.properties):
        view.<viewdef_uuid>.title=<view title>
        view.<viewdef_uuid>.desc=<view description>
        view.<viewdef_uuid>.<attribute_key>=<column display name>
        ...

    The attribute_key used as the localizationKey in the rendered XML
    displayName Property is the sanitized column attribute key (with
    pipeline chars and slashes replaced for use as a property key,
    matching the localizationKey emitted in content.xml).

    The <viewdef_uuid> is the view's ``id`` field (stable uuid4).

    A text that is empty or blank gets no entry at all (a column with
    ``omit: [display_name]``, as converted from a source view whose column
    carries no ``displayName``; a blank description). The content schema
    rejects an empty value and with it the whole directory, the view and any
    report in it (``cvc-minLength-valid``, 2026-11-14). The rendered XML
    carries no ``localizationKey`` for these (DEF-018 and the column note in
    render.py), so leaving the entry out dangles nothing. The source pak
    this layout was compared with ships no per-view bundle at all.

    Values are escaped (``_java_properties_escape_value``) so a multi-line
    description stays one entry.
    """
    uuid = view.id
    entries: List[Tuple[str, str]] = []
    if _has_text(view.name):
        entries.append((f"view.{uuid}.title", view.name))
    if _has_text(view.description):
        entries.append((f"view.{uuid}.desc", view.description.strip()))
    for col in view.columns:
        # Derive the localizationKey from the attribute key.
        # We use the same sanitization as the XML renderer will use:
        # replace '|' with '_', replace spaces with '_', keep alphanumerics and hyphens.
        # Two columns whose attribute keys sanitize alike give the same key
        # twice; harmless, the XML references no key (view_column_wire_format.md).
        if _has_text(col.display_name):
            loc_key = _attribute_to_localization_key(col.attribute)
            entries.append((f"view.{uuid}.{loc_key}", col.display_name))
    return _render_properties(entries, where=f"view '{view.name}' content.properties")


# The platform's ViewDef Localization Property `key` attribute is XSD-capped
# at maxLength=64 (`#AnonType_keyPropertyLocaleLocalizationViewDefViewsContent`).
# A key over this length fails JAXB unmarshal for that ViewDef *and* — because
# our builder colocates reports and views under the same content/reports/
# tree — aborts the whole colocated ReportDef batch too. See the 2026-07-10
# addendum in knowledge/context/investigations/sdk_pak_content_import_gap.md.
LOCALIZATION_KEY_MAX_LEN = 64


def _cap_localization_key(key: str, max_len: int = LOCALIZATION_KEY_MAX_LEN) -> str:
    """Deterministically shorten *key* to at most *max_len* chars.

    A blind truncate risks two long attribute keys colliding on the same
    truncated prefix — Java properties would then silently keep only the
    last-written line, dropping a column's localized label. To preserve
    uniqueness, an over-length key is shortened to a prefix of the original
    plus an underscore and an 8-hex-char SHA-1 digest of the *full* original
    key, so two keys sharing a long common prefix still diverge in their
    hash suffix.
    """
    if len(key) <= max_len:
        return key
    digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:8]
    prefix_len = max_len - len(digest) - 1  # -1 for the separating "_"
    return f"{key[:prefix_len]}_{digest}"


def _attribute_to_localization_key(attribute: str) -> str:
    """Convert an attribute key to a Java properties-compatible localizationKey.

    Removes the 'Super Metric|' prefix, replaces '|' separators with '_',
    replaces spaces with '_', and keeps alphanumerics, hyphens, and
    underscores. The result is capped at ``LOCALIZATION_KEY_MAX_LEN`` chars
    (platform XSD maxLength=64) — see ``_cap_localization_key``.

    Examples:
        "VCF-CF Compliance|score"          → "VCF-CF_Compliance_score"
        "Summary|total_hosts"              → "Summary_total_hosts"
        "Super Metric|sm_abc123"           → "sm_abc123"
        "VCF-CF Compliance|profile_name"   → "VCF-CF_Compliance_profile_name"
    """
    key = attribute
    # Strip Super Metric| prefix
    if key.startswith("Super Metric|"):
        key = key[len("Super Metric|"):]
    # Replace pipe separators and spaces
    key = key.replace("|", "_").replace(" ", "_")
    # Strip any remaining non-safe characters (keep alphanumerics, hyphen, underscore)
    key = "".join(c for c in key if c.isalnum() or c in "-_")
    return _cap_localization_key(key)


# Standard content/ subdirectories that VCF Ops auto-imports during pak install.
# Only populated subdirs are written — empty directories are not emitted so the
# platform's SolutionManager content walker does not encounter unexpected entries.
# This list is the FULL set of known subdirs; filtering happens at emit time.
#
# Emit status (as of this version):
#   content/             — written when any bundled content or content/files is present
#   content/reports/     — written when bundled views OR reports are present
#                          (both views and reports use the subdirectory
#                          pattern — content/reports/<slug>/content.xml — the
#                          platform content walker does not import flat files
#                          directly under content/reports/)
#   content/dashboards/  — written when bundled dashboards are present
#   content/files/       — written when project_dir/content/files/ is non-empty
#                          (SolutionConfig XMLs, custom XML; see _write_outer_pak)
#   content/resources/   — written alongside bundled views/dashboards (adapter i18n)
#   All others           — currently DEAD (not emitted by _write_outer_pak);
#                          listed here as documentation of the full known set.
_ALL_CONTENT_DIRS = [
    "content/",
    "content/reports/",
    "content/dashboards/",
    "content/alertdefs/",
    "content/symptomdefs/",
    "content/recommendations/",
    "content/supermetrics/",
    "content/customgroups/",
    "content/policies/",
    "content/traversalspecs/",
    "content/files/",
    "content/resources/",
]

# SM-to-SM formula cross-reference resolution.
#
# The resolver itself lives in vcfcf_supermetrics.crossref, because every path
# that emits or pushes a formula needs it (native bundle builder, discrete and
# release builders, live sync) — not just this pak path, which is where it was
# originally (and only) implemented.  This wrapper keeps the SDK-specific error
# type and remediation hint.
_SM_CROSSREF_RE = _crossref.SM_CROSSREF_RE

# Remediation sentence for a pak build: the fix is an adapter.yaml edit.
_SM_CROSSREF_HINT_SDK = (
    "That SM is not in the bundled supermetrics list.  Add a path for it to "
    "bundled_content.supermetrics in adapter.yaml, or remove the "
    "cross-reference from the formula."
)


def _resolve_sm_formula(
    formula: str,
    sm_name: str,
    sm_name_to_uuid: Dict[str, str],
) -> str:
    """Resolve ``@supermetric:"<name>"`` cross-reference tokens in a formula string.

    Thin pak-path wrapper around
    :func:`vcfcf_supermetrics.crossref.resolve_sm_formula` that raises
    :class:`SdkBuildError` (an unresolved token is a hard build error — VCF Ops
    cannot parse ``@supermetric:`` and the pak would be corrupt) and points the
    author at ``bundled_content.supermetrics`` in ``adapter.yaml``.

    See the shared module for the full semantics, including idempotency on
    already-resolved ``Super Metric|sm_<uuid>`` tokens.
    """
    return _crossref.resolve_sm_formula(
        formula,
        sm_name,
        sm_name_to_uuid,
        error_cls=SdkBuildError,
        hint=_SM_CROSSREF_HINT_SDK,
    )


def _alert_symptom_names(alert) -> List[str]:
    """Symptom names an alert's sets reference, first occurrence order."""
    out: List[str] = []
    for s in (alert.symptom_sets or {}).get("sets") or []:
        for ref in (s.get("symptoms") or []):
            name = ref.get("name", "")
            if name and name not in out:
                out.append(name)
    return out


def _alert_recommendation_names(alert) -> List[str]:
    out: List[str] = []
    for ref in (getattr(alert, "recommendations", None) or []):
        name = ref.name if hasattr(ref, "name") else str(ref)
        if name not in out:
            out.append(name)
    return out


def plan_alert_content_files(symptoms: list, alerts: list, recommendations: list):
    """Which pak file defines each bundled symptom, alert and recommendation.

    Returns ``(groups, standalone)``. ``groups`` is a list of
    ``(alerts, symptoms, recommendations)``, one per
    ``content/alertdefs/`` file: the alerts connected by a shared bundled
    SYMPTOM, with every bundled symptom and recommendation they reference.
    ``standalone`` is the bundled symptoms no bundled alert references, one
    ``content/symptomdefs/`` file each.

    Each bundled symptom lands in exactly one file, so no alert file depends
    on another being imported first (``installContent`` imports alertdefs
    before symptomdefs, and in ``File.listFiles`` order within a directory;
    an alert whose symptoms do not exist yet is not created). This is the
    vendor shape and factory policy; it is not what failed on 9.0.2: a
    duplicated symptom updates in place there (probe T2,
    ``knowledge/context/investigations/2026-11-14-symptom-duplicate-key-on-902.md``).

    Alerts that share only a recommendation keep separate files, each
    carrying its own identical copy of the recommendation (allowed by the
    content gate). One file is one symptom import batch, all-or-nothing:
    one bad or purged symptom id fails every symptom in its file, and the
    file's alerts install with empty sets. Merging on a recommendation would
    widen that for no symptom-level reason.

    Order is the bundled order: groups by their first alert, symptoms and
    recommendations by first reference. A referenced name the pak does not
    bundle (a built-in) is left to the renderer, as before.
    """
    symptoms = list(symptoms or [])
    alerts = list(alerts or [])
    sym_by_name = {s.name: s for s in symptoms}
    rec_by_name = {r.name: r for r in (recommendations or [])}

    parent = list(range(len(alerts)))

    def _find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    owner: Dict[Tuple[str, str], int] = {}
    for i, alert in enumerate(alerts):
        keys = [("s", n) for n in _alert_symptom_names(alert) if n in sym_by_name]
        for key in keys:
            if key in owner:
                a, b = _find(owner[key]), _find(i)
                if a != b:
                    parent[max(a, b)] = min(a, b)
            else:
                owner[key] = i

    members: Dict[int, List[int]] = {}
    for i in range(len(alerts)):
        members.setdefault(_find(i), []).append(i)
    groups = []
    referenced: set = set()
    for root in sorted(members):
        group_alerts = [alerts[i] for i in members[root]]
        g_syms: list = []
        g_recs: list = []
        for alert in group_alerts:
            for n in _alert_symptom_names(alert):
                s = sym_by_name.get(n)
                if s is not None and all(s is not x for x in g_syms):
                    g_syms.append(s)
                    referenced.add(n)
            for n in _alert_recommendation_names(alert):
                r = rec_by_name.get(n)
                if r is not None and all(r is not x for x in g_recs):
                    g_recs.append(r)
        groups.append((group_alerts, g_syms, g_recs))
    standalone = [s for s in symptoms if s.name not in referenced]
    return groups, standalone


class PakContentGateError(SdkBuildError):
    """The built pak's content/ tree would import incompletely (2026-11-14).

    An empty or dangling localization entry, or a content id defined more
    than once: :func:`vcfcf_core.packaging.pak_content.check_pak_content`.
    ``problems`` holds one line per problem.
    """

    def __init__(self, message: str, problems: Optional[List[str]] = None):
        super().__init__(message)
        self.problems = list(problems or [])


def check_built_pak_content(pak_path: Path) -> None:
    """Refuse a pak whose content/ the installer would drop silently.

    Raises :class:`PakContentGateError` naming every problem (the object,
    the field or the two locations). The pak is left on disk; the caller
    decides whether to delete it.
    """
    problems = _pak_content.check_pak_content(pak_path)
    if problems:
        raise PakContentGateError(
            f"pak content gate: {pak_path.name} carries {len(problems)} problem(s) "
            f"the pak installer would not report (it imports the rest and says "
            f"the install succeeded):\n"
            + "\n".join(f"  - {p}" for p in problems),
            problems,
        )


def _write_outer_pak(
    project: SdkProjectDef,
    adapters_zip_bytes: bytes,
    output_dir: Path,
    project_dir: Optional[Path] = None,
    views: Optional[list] = None,
    dashboards: Optional[list] = None,
    views_zip_bytes: Optional[bytes] = None,
    owning_adapter_kind: Optional[str] = None,
    owning_resource_kind: Optional[str] = None,
    supermetrics: Optional[list] = None,
    symptoms: Optional[list] = None,
    alerts: Optional[list] = None,
    reports: Optional[list] = None,
    recommendations: Optional[list] = None,
) -> Path:
    """Write the outer .pak ZIP to output_dir and return the path.

    pak_icon is written as default.svg using the AdapterKind icon so that
    Repository/Accounts renders the real icon instead of a black placeholder.
    Falls back to templates/icons/default.svg when no project icon mapping
    exists.

    When ``views``, ``dashboards``, ``supermetrics``, ``symptoms``, and/or
    ``alerts`` are supplied (from ``bundled_content`` in adapter.yaml), their
    rendered payloads are written into the pak's ``content/`` tree so the
    platform installs them automatically.

    Views layout (VMware first-party pattern — content.xml inside subdirectory):
      content/reports/<slug>/content.xml   [standalone <Content><Views>...</Views></Content>]

    Dashboard layout (VMware first-party pattern — dashboard.json inside subdirectory):
      content/dashboards/<slug>/dashboard.json   [{"uuid":..., "entries":..., "dashboards":[...]}]

    Super metric layout (one JSON file per SM):
      content/supermetrics/<display_name>.json   [{<uuid>: {name, formula, ...}}]

    Symptom and alert layout (``plan_alert_content_files``; each id once):
      content/alertdefs/<safe_name>.xml   [<alertContent><AlertDefinitions><SymptomDefinitions>...]
        one file per group of alerts that share a bundled symptom (usually
        one alert), carrying every bundled symptom and recommendation they
        reference (a recommendation shared across groups is copied, identical)
      content/symptomdefs/<safe_name>.xml   [<alertContent><SymptomDefinitions>...]
        one file per bundled symptom NO bundled alert references

    The written content/ tree is then read back by the pak content gate
    (``check_built_pak_content``); a problem raises ``PakContentGateError``
    with the pak left on disk.

    Standard empty directories are also written whenever bundled_content is
    present so the platform recognises the full content/ tree structure.

    A ``resources/`` subdirectory is written next to each content.xml and
    dashboard.json (spec A3).  An empty ``resources.properties`` /
    ``content.properties`` placeholder is sufficient; it prevents the importer
    from silently dropping content whose display name uses bracket-prefix notation.

    Note: ``views_zip_bytes`` is accepted but NOT written to content/views/ in
    the outer pak.  The views.zip lives only inside adapters.zip at
    ``<adapter>/conf/views/views.zip`` as a belt-and-suspenders copy.

    Alert→symptom cross-reference validation:
    When both ``alerts`` and ``symptoms`` are supplied, every symptom referenced
    by an alert's SymptomSet must appear in the ``symptoms`` list.  If a
    reference is missing, SdkBuildError is raised with an actionable message
    naming the missing symptom and the alert that requires it.  This catches
    YAML authoring errors before the pak is built.

    Args:
        owning_adapter_kind: Passed to the dashboard renderer to populate
            ``entries.adapterKind`` and ``dashboards[].adapterName`` (spec A1).
        owning_resource_kind: Passed to the view renderer to emit the
            owning-adapter ``<SubjectType>`` on each ViewDef (spec A2).
        supermetrics: List of SuperMetricDef objects to emit as JSON in
            ``content/supermetrics/``.
        symptoms: List of SymptomDef objects: in their alert's
            ``content/alertdefs/`` file when a bundled alert references them,
            else in ``content/symptomdefs/``.
        alerts: List of AlertDef objects to emit as XML in
            ``content/alertdefs/``.  Each alert file includes its referenced
            symptoms inline (and is the only place they are defined).
        reports: List of ReportDef objects to emit as XML in
            ``content/reports/<slug>/content.xml`` (subdirectory layout — the
            platform content walker only descends into *subdirectories* of
            ``content/reports/``; a flat ``content/reports/<name>.xml`` file is
            never imported.  Proven against a shipping vendor pak, TVS
            SolarWindsNPM, whose 18 report subdirs are 100% subdir-form and
            0% flat.  See the build-9 addendum in
            ``knowledge/context/investigations/sdk_pak_content_import_gap.md``).
            Each subdirectory's ``content.xml`` co-bundles the report's
            referenced ``View`` sections as embedded ``<ViewDef>`` elements in
            the same ``<Content>`` document as the ``<ReportDef>`` — matching
            the TVS vendor shape exactly (every sampled TVS ReportDef embeds
            the ViewDefs its ``<Sections><Section><ContentKey>`` entries
            reference, in the same file, rather than pointing at a sibling
            subdirectory).  Only views that are also part of this pak's
            bundled ``views`` list can be embedded; a report section
            referencing a view UUID outside the bundle is emitted verbatim
            (cross-instance reference — not resolved against bundled
            content).
        recommendations: List of Recommendation objects whose definitions are
            referenced by one or more bundled alerts.  When an alert's
            ``recommendations:`` list names a recommendation that is in this
            list, the Recommendation element is included inline in the alert's
            XML.  If an alert references a recommendation name that is NOT in
            this list, SdkBuildError is raised (fail-loud; no silent drop).
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    pak_path = output_dir / project.pak_filename

    # Resolve the AdapterKind icon — reuse the same logic as _pack_icons so
    # the pak-level icon matches what appears inside adapters.zip/conf/images/.
    if project_dir is not None:
        icon_map = _load_icon_map(project_dir)
        ak_icon_name = icon_map.get("_adapter_kind", "default.svg")
        icon_bytes = _resolve_icon(ak_icon_name, project_dir)
    else:
        # No project_dir supplied — use the shared default SVG directly.
        default_svg = _HERE / "templates" / "icons" / "default.svg"
        icon_bytes = default_svg.read_bytes() if default_svg.is_file() else b""

    # Normalise optional lists to empty lists for boolean checks below.
    supermetrics = supermetrics or []
    symptoms = symptoms or []
    alerts = alerts or []
    reports = reports or []
    recommendations = recommendations or []

    # --- Alert→symptom / alert→recommendation cross-reference validation ---
    # Shared with validate-sdk and the build-sdk pre-compile pass
    # (check_bundled_content_references); repeated here so a direct caller
    # of _write_outer_pak cannot emit a dangling reference.
    _ref_errors = check_bundled_content_references(symptoms, alerts, recommendations)
    if _ref_errors:
        raise SdkBuildError("\n".join(_ref_errors))

    has_bundled_content = bool(views or dashboards or supermetrics or symptoms or alerts or reports or recommendations)

    # Build sm_scope (list of SM source paths) for the view renderer's scoped
    # mode when supermetrics are bundled.  The view renderer will load these
    # YAML files and build its own name→uuid map so that supermetric:"<name>"
    # column references resolve to the correct "Super Metric|sm_<uuid>"
    # attributeKey.  Both sides derive the UUID from the same YAML id: field —
    # consistent by construction.  The scope is always the pak's own bundled
    # SMs, an empty list when it bundles none (issue #270): a name-form column
    # that names an SM the pak does not ship fails the build, here and in the
    # sdk buildkit alike, instead of binding to a same-named factory SM from
    # content/supermetrics that the pak never carries.
    _sm_scope: List[Path] = [
        sm.source_path for sm in (supermetrics or []) if sm.source_path is not None
    ]

    with zipfile.ZipFile(pak_path, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.txt", _generate_outer_manifest(project))
        zf.writestr("eula.txt", _pak_eula(project))
        zf.writestr("default.svg", icon_bytes)

        # Outer-pak resources/resources.properties — solution localization bundle.
        # Format: version=1 + DISPLAY_NAME + DESCRIPTION + VENDOR.
        # Reference: /tmp/vcf_auto/resources/resources.properties.
        outer_res_props = _generate_outer_resources_properties(project)
        zf.writestr("resources/", "")
        zf.writestr("resources/resources.properties", outer_res_props)

        # overview.packed — the Overview-tab UI ZIP for the Solutions page.
        # Must have overview/{light,dark}/overview.html per vendor 8.13 spec §9.
        # Both themes are mandatory.  This is NOT an install-pipeline gate for
        # solution paks — its purpose is purely cosmetic (certification checklist).
        # See spec/18 §Pass 30 for the corrected analysis.
        zf.writestr("overview.packed", _build_overview_packed(project))
        zf.writestr("adapters.zip", adapters_zip_bytes)

        # --- Bundled content (views, dashboards, supermetrics, symptoms, alerts) ---
        # Only emit populated content/ subdirs — SolutionManager may abort the
        # content walk on encountering empty or unexpected directories.
        # Reference: SAN MP, VCFAutomation, AppOSUCP all emit ONLY populated subdirs.
        if has_bundled_content:
            # Always emit content/ root and content/resources/ (adapter-wide i18n)
            zf.writestr("content/", "")
            zf.writestr("content/resources/", "")
            # content/resources/resources.properties — nameKey-to-display-string map
            # sourced from the project's own resources/resources.properties.
            # Reference: /tmp/app_osucp/content/resources/resources.properties.
            if project_dir is not None:
                content_res_props = _generate_content_resources_properties(project_dir)
            else:
                content_res_props = "# content resource localization\n"
            zf.writestr("content/resources/resources.properties", content_res_props)

        # --- Super Metrics ---
        # Emit one JSON file per SM at content/supermetrics/<display_name>.json.
        # File format matches the reference pack JSONs (vmbro_vcf_operations_vcommunity):
        #   {<uuid>: {resourceKinds, modificationTime, name, formula,
        #             description, unitId, modifiedBy}}
        # The UUID is the top-level key and matches the "sm_<uuid>" reference used
        # in view attributeKey fields (e.g. "Super Metric|sm_<uuid>").
        #
        # modificationTime is required by the importer's CREATE path: the deserializer
        # calls readLong() on this field and fails with "For input string: ''" when it is
        # absent.  Existing SMs update by name and survive the missing field; NEW SMs
        # fail to create.  Use 0 — a valid long, parseable, and treated as "epoch zero"
        # by the platform (confirmed by live install 1.0.0.6 on devel, 2026-06-12).
        # modifiedBy: emit _FACTORY_SYSTEM_UUID (a valid, deterministic
        # all-zero UUID), NOT an empty string. The platform's
        # SuperMetricImportParam.readUUID parses modifiedBy as a UUID; an
        # empty string throws "Invalid UUID string:" — non-fatal (the SM
        # still imports; the platform defaults the field) but logs one ERROR
        # per bundled SM (37/37 SMs -> 37 ERROR lines per install, confirmed
        # on devel). Vendor vmbro_vcf_operations_vcommunity SM JSONs all set
        # modifiedBy to a real user UUID; we have no real user identity to
        # attribute a pak-time import to, so we use the same all-zero
        # convention as _OWNER_UUID below rather than inventing a fake user.
        #
        # SM-to-SM cross-reference resolution:
        # Factory SM YAML uses @supermetric:"<name>" tokens inside formulas when
        # one SM references another.  VCF Ops cannot parse this token — the native
        # wire format for an attribute= SM reference is "Super Metric|sm_<uuid>".
        # We resolve every @supermetric: token before writing the JSON payload.
        # An unresolved token is a hard build error (see _resolve_sm_formula).
        if supermetrics:
            zf.writestr("content/supermetrics/", "")
            # Build name→uuid lookup from the full bundled SM list so that every
            # @supermetric:"<name>" token in any formula can be resolved.
            # Two bundled SMs sharing a display name (different ids) are a
            # build error naming both files, not last-wins (#158 review W3).
            _sm_name_to_uuid = _crossref.sm_name_to_uuid_map(
                supermetrics, error_cls=SdkBuildError
            )
            _sm_seen_names: set[str] = set()
            for sm in supermetrics:
                resolved_formula = _resolve_sm_formula(
                    sm.formula, sm.name, _sm_name_to_uuid
                )
                sm_payload = {
                    sm.id: {
                        "resourceKinds": sm.resource_kinds,
                        "modificationTime": 0,
                        "name": sm.name,
                        "formula": resolved_formula,
                        "description": sm.description,
                        "unitId": sm.unit_id,
                        "modifiedBy": _FACTORY_SYSTEM_UUID,
                    }
                }
                # Derive a filesystem-safe filename from the SM display name.
                safe_name = id_basis_name(sm.name).replace("/", "_").replace("\\", "_")
                safe_name = "".join(
                    c for c in safe_name if c.isalnum() or c in " _-."
                ).strip()
                safe_name = safe_name or sm.id
                # Deduplicate: if two display names sanitize to the same string,
                # append a counter suffix so the second file is not silently lost.
                if safe_name in _sm_seen_names:
                    suffix = 2
                    while f"{safe_name}-{suffix}" in _sm_seen_names:
                        suffix += 1
                    safe_name = f"{safe_name}-{suffix}"
                _sm_seen_names.add(safe_name)
                zf.writestr(
                    f"content/supermetrics/{safe_name}.json",
                    json.dumps(sm_payload, indent=2, ensure_ascii=False),
                )
                print(
                    f"  bundled content: content/supermetrics/{safe_name}.json <- {sm.name}",
                    file=sys.stderr,
                )

        # Slugs already used under content/reports/ (views and, later, reports
        # share this tree — see the report-emission block below).  Tracked so
        # a report display name that happens to sanitize to the same slug as
        # a view never silently overwrites that view's subdirectory.
        _content_reports_used_slugs: set[str] = set()

        if views:
            from vcfcf_dashboards.render import render_views_xml
            from vcfcf_supermetrics.loader import sm_id_map as _sm_id_map
            # Emit content/reports/ only when views are present.
            zf.writestr("content/reports/", "")
            # Write one XML file per view under content/reports/ — this is the
            # vCommunity-compatible layout that VCF Ops auto-imports on pak install.
            # Each file is a standalone <Content><Views><ViewDef>...</ViewDef></Content>
            # document, which is exactly what render_views_xml([single_view]) produces.
            # A populated resources/ subdirectory with content.properties is required
            # (spec A3): bracket-prefix display names resolve through the i18n bundle;
            # a missing or empty bundle correlates with silent import failure.
            # The SM name to uuid map is built from _sm_scope so view columns using
            # supermetric:"<name>" syntax resolve to the correct
            # "Super Metric|sm_<uuid>" attributeKey from the bundled SM YAML files.
            # _sm_scope is always a list (empty when no SMs are bundled), so an
            # unbundled SM reference fails the build (issue #270).
            _sm_map = _sm_id_map(_sm_scope)
            _sm_scope_active = True
            for v in views:
                xml_text = render_views_xml(
                    [v],
                    sm_map=_sm_map,
                    sm_scope_active=_sm_scope_active,
                    owning_adapter_kind=owning_adapter_kind,
                    owning_resource_kind=owning_resource_kind,
                )
                slug = _view_slug(v.name, v.id)
                _content_reports_used_slugs.add(slug)
                zf.writestr(f"content/reports/{slug}/", "")
                zf.writestr(f"content/reports/{slug}/content.xml", xml_text)
                # A3: resources/ subdirectory with populated content.properties.
                # Keys: view.<uuid>.title, view.<uuid>.description, view.<uuid>.<col_key>
                zf.writestr(f"content/reports/{slug}/resources/", "")
                view_props = _generate_view_content_properties(v)
                zf.writestr(
                    f"content/reports/{slug}/resources/content.properties",
                    view_props,
                )
                print(
                    f"  bundled content: content/reports/{slug}/content.xml <- {v.name}",
                    file=sys.stderr,
                )

        if dashboards:
            from vcfcf_dashboards.render import render_dashboards_bundle_json
            # Emit content/dashboards/ only when dashboards are present.
            zf.writestr("content/dashboards/", "")
            # Build views_by_name from all views (bundled + any loaded for dashboards)
            views_by_name = {v.name: v for v in (views or [])}
            # Per-dashboard JSON: one file per dashboard, slug derived from dashboard name.
            # Each file contains a single-dashboard bundle envelope.
            # A populated resources/ subdirectory with resources.properties is required
            # (spec A3).
            _OWNER_UUID = "00000000-0000-0000-0000-000000000000"
            # Summary-tab bindings for the server-side pak installer:
            # content/dashboards/dashboards.properties, one line per bound
            # directory, `<dir>=<AdapterKind>:<ResourceKind>`. See
            # knowledge/context/api-surface/summary_dashboard_pak_binding.md.
            _summary_bindings: list[str] = []
            for d in dashboards:
                # One file per dashboard, so Dashboard Navigation targets
                # resolve against every dashboard this pak ships; a target
                # outside the pak raises UnresolvedDashboardNavigationError.
                dashboard_json = render_dashboards_bundle_json(
                    [d], views_by_name, _OWNER_UUID,
                    owning_adapter_kind=owning_adapter_kind,
                    known_dashboards=dashboards,
                )
                # Derive a filesystem-safe slug from the dashboard name (its
                # id basis, so the directory, and the dashboards.properties
                # key below, do not move with the prefix rename).
                slug = id_basis_name(d.name).replace("/", "_").replace(" ", "_").replace("[", "").replace("]", "")
                slug = "".join(c for c in slug if c.isalnum() or c in "_-")
                slug = slug.strip("_") or d.id
                zf.writestr(f"content/dashboards/{slug}/", "")
                zf.writestr(f"content/dashboards/{slug}/dashboard.json", dashboard_json)
                # A3: resources/ subdirectory with populated resources.properties.
                # Keys: <folder>=<folder>, <dashname>=<dashname>, <dashname>.<widget>=<widget>
                zf.writestr(f"content/dashboards/{slug}/resources/", "")
                dash_props = _generate_dashboard_resources_properties(d, d.name_path)
                zf.writestr(
                    f"content/dashboards/{slug}/resources/resources.properties",
                    dash_props,
                )
                print(
                    f"  bundled content: content/dashboards/{slug}/dashboard.json <- {d.name}",
                    file=sys.stderr,
                )
                if getattr(d, "summary_for", None):
                    # The installer splits the value on "," then each part on
                    # ":" (summary_dashboard_pak_binding.md); one directory may
                    # bind to several kinds.
                    _summary_bindings.append(f"{slug}={','.join(d.summary_for)}")
            if _summary_bindings:
                props = "\n".join(
                    ["# Summary-tab bindings: <dashboard dir>=<AdapterKind>:<ResourceKind>[,<AdapterKind>:<ResourceKind>...]"]
                    + _summary_bindings
                ) + "\n"
                zf.writestr("content/dashboards/dashboards.properties", props)
                print(
                    "  bundled content: content/dashboards/dashboards.properties "
                    f"({len(_summary_bindings)} binding(s))",
                    file=sys.stderr,
                )

        # --- Symptoms and alerts: each symptom id written exactly once ---
        # Layout (plan_alert_content_files): an alert's file carries the
        # alert, every bundled symptom and recommendation it references, so
        # its import never depends on another file. installContent imports
        # content/alertdefs/ BEFORE content/symptomdefs/
        # (summary_dashboard_pak_binding.md, the 9.0.2 bytecode order) and an
        # alert whose symptoms do not exist yet is not created (synology
        # 0.0.0.35, symptomdef_dt_condition_import.md). Alerts that share a
        # symptom go in one file for the same reason; alerts that share only
        # a recommendation each carry an identical copy of it. content/
        # symptomdefs/ then holds only the symptoms no bundled alert
        # references. This is the vendor shape and factory policy. The old
        # layout (every symptom also in symptomdefs/) imports fine on 9.0.2
        # (probe T2); the 0.0.0.15 duplicate-key losses were ids purged on
        # that instance: knowledge/context/investigations/
        # 2026-11-14-symptom-duplicate-key-on-902.md.
        _alert_groups, _standalone_syms = plan_alert_content_files(
            symptoms, alerts, recommendations
        )
        for _sym in _standalone_syms:
            if getattr(_sym, "symptom_def_type", None):
                print(
                    f"  bundled content: warning: symptom '{_sym.name}' is an "
                    f"alert's inline condition (symptom_def_type: "
                    f"{_sym.symptom_def_type}) but no bundled alert references "
                    f"it; it is written to content/symptomdefs/ on its own",
                    file=sys.stderr,
                )

        # Emit one XML file per standalone symptom at content/symptomdefs/<safe_name>.xml.
        # Format: <alertContent><SymptomDefinitions>...</SymptomDefinitions></alertContent>
        # Exactly the format render_alert_content_xml() produces when called with
        # symptoms only (alerts=[], recommendations=[]).
        if _standalone_syms:
            from vcfcf_alerts.render import render_alert_content_xml
            zf.writestr("content/symptomdefs/", "")
            _sym_seen_names: set[str] = set()
            for sym in _standalone_syms:
                xml_text = render_alert_content_xml(
                    symptoms=[sym],
                    alerts=[],
                    recommendations=[],
                )
                # Derive a filesystem-safe name: keep alphanumerics, spaces, hyphens.
                # From the id basis, so the path survives the prefix rename.
                _sym_basis = id_basis_name(sym.name)
                safe_name = "".join(
                    c for c in _sym_basis if c.isalnum() or c in " -."
                ).strip()
                safe_name = safe_name or _sym_basis.replace("/", "_")
                # Deduplicate: if two symptom names sanitize to the same string,
                # append a counter suffix so the second file is not silently lost.
                if safe_name in _sym_seen_names:
                    suffix = 2
                    while f"{safe_name}-{suffix}" in _sym_seen_names:
                        suffix += 1
                    safe_name = f"{safe_name}-{suffix}"
                _sym_seen_names.add(safe_name)
                zf.writestr(
                    f"content/symptomdefs/{safe_name}.xml",
                    xml_text,
                )
                print(
                    f"  bundled content: content/symptomdefs/{safe_name}.xml <- {sym.name}",
                    file=sys.stderr,
                )

        # Emit one XML file per alert group at content/alertdefs/<safe_name>.xml
        # (named after the group's first alert; a group is one alert unless
        # alerts share a symptom or a recommendation).
        # Format: <alertContent><AlertDefinitions>...</AlertDefinitions>
        #                       <SymptomDefinitions>...</SymptomDefinitions>
        #                       <Recommendations>...</Recommendations></alertContent>
        # Cross-reference consistency (SymptomDefinition IDs) is guaranteed
        # because both sides derive the ID from _symptom_id(adapter_kind, name)
        # or the symptom YAML id: field, the same formula.
        if _alert_groups:
            from vcfcf_alerts.render import render_alert_content_xml
            zf.writestr("content/alertdefs/", "")
            _alert_seen_names: set[str] = set()
            for group_alerts, group_syms, group_recs in _alert_groups:
                xml_text = render_alert_content_xml(
                    symptoms=group_syms,
                    alerts=group_alerts,
                    recommendations=group_recs,
                )
                # From the id basis, so the path survives the prefix rename.
                _alert_basis = id_basis_name(group_alerts[0].name)
                safe_name = "".join(
                    c for c in _alert_basis if c.isalnum() or c in " -."
                ).strip()
                safe_name = safe_name or _alert_basis.replace("/", "_")
                # Deduplicate: if two alert names sanitize to the same string,
                # append a counter suffix so the second file is not silently lost.
                if safe_name in _alert_seen_names:
                    suffix = 2
                    while f"{safe_name}-{suffix}" in _alert_seen_names:
                        suffix += 1
                    safe_name = f"{safe_name}-{suffix}"
                _alert_seen_names.add(safe_name)
                zf.writestr(
                    f"content/alertdefs/{safe_name}.xml",
                    xml_text,
                )
                print(
                    f"  bundled content: content/alertdefs/{safe_name}.xml <- "
                    + ", ".join(a.name for a in group_alerts)
                    + (f" (+ {len(group_syms)} symptom(s))" if group_syms else ""),
                    file=sys.stderr,
                )

        # --- Reports ---
        # Emit one XML file per report at content/reports/<slug>/content.xml
        # (subdirectory layout).
        #
        # A flat content/reports/<name>.xml file is NEVER imported: the
        # platform content walker (SolutionManagerDistributedTask.installContent)
        # only descends into *subdirectories* of content/reports/. Proven
        # twice: (1) build-9 of vcfcf_sdk_vcommunity_vsphere shipped 109 view
        # subdirs + 11 flat report files — the analytics log shows exactly 109
        # ContentImport.importFile lock cycles (one per view subdir) and ZERO
        # for the 11 flat files, and GET /api/reportdefinitions/<uuid> 404s for
        # all 11; (2) the shipping vendor pak
        # reference/references/tvs/SolarWindsNPM-7.0_3.0.0_*.pak has ZERO flat
        # files under content/reports/ — all 18 of its reports are
        # subdirectories. See the build-9 addendum in
        # knowledge/context/investigations/sdk_pak_content_import_gap.md.
        #
        # Shape inside each subdirectory (co-bundled, not sibling-referenced):
        # every sampled TVS report subdirectory embeds the full <ViewDef>
        # elements for the views its <Sections><Section><ContentKey> entries
        # reference, in the SAME <Content> document as the <ReportDef> — e.g.
        # "SolarWinds NPM Interfaces/SolarWinds NPM Interfaces.xml" contains
        # both <Views><ViewDef id="11cb51b6-...">...</ViewDef></Views> and
        # <Reports><ReportDef>...<ContentKey>11cb51b6-...</ContentKey>...
        # </ReportDef></Reports> in one file — never a bare reference to a
        # sibling content/reports/<other-slug>/ directory. We match that shape:
        # for every View section whose view_id is also present in this pak's
        # bundled `views` list, the corresponding ViewDef is rendered via the
        # same render_view_def_fragments() helper used for standalone view
        # subdirs (no second XML emitter to drift) and embedded ahead of
        # <Reports>. A view_id NOT in the bundled views list (a cross-instance
        # reference) is left as a bare ContentKey, unchanged from prior
        # behaviour — we have no ViewDef payload to embed for it.
        #
        # Vendor TVS never ships a per-report resources/ localization bundle
        # (no content.properties anywhere under its content/reports/ tree; its
        # ViewDef/ReportDef Title/Description carry no localizationKey
        # attribute at all). Our own ViewDef fragments match that shape too as
        # of DEF-018 — render.py no longer emits localizationKey="title"/"desc"
        # (a VCF Ops 8.18 hard-reject: the server-side view importer rejects a
        # localizationKey with no backing content.properties bundle in the
        # same import unit, and our content-import zips never shipped one).
        # We still emit a matching resources/content.properties whenever a
        # view is embedded — spec A3 wants the resources/ subdirectory
        # populated regardless. Nothing in the XML references its keys, but
        # the importer still turns every line into a ViewDef Localization
        # property and validates it: an empty value fails this whole
        # directory, report included (2026-11-14), so empty texts get no line.
        if reports:
            from vcfcf_dashboards.render import render_view_def_fragments
            from vcfcf_reports.render import render_report_xml
            from vcfcf_supermetrics.loader import sm_id_map as _sm_id_map

            _views_by_id = {v.id: v for v in (views or [])}
            _rpt_sm_map = _sm_id_map(_sm_scope)
            _rpt_sm_scope_active = True

            # Emit content/reports/ dir entry — only once; views may have
            # already written it.  ZipFile silently de-dupes same-path entries
            # in successive writes but we guard anyway for clarity.
            if not views:
                zf.writestr("content/reports/", "")

            for rpt in reports:
                # Referenced views that are part of THIS pak's bundled content
                # (order-preserving, de-duplicated) — these get embedded.
                _seen_view_ids: set[str] = set()
                embedded_views = []
                for sec in rpt.sections:
                    if sec.type == "View" and sec.view_id and sec.view_id not in _seen_view_ids:
                        _seen_view_ids.add(sec.view_id)
                        v = _views_by_id.get(sec.view_id)
                        if v is not None:
                            embedded_views.append(v)

                # <Reports>...</Reports> body, unchanged renderer — extract the
                # inner fragment so it can be composed into a shared <Content>.
                reports_only_xml = render_report_xml([rpt])
                reports_inner = reports_only_xml.split("<Reports>", 1)[1].rsplit(
                    "</Reports>", 1
                )[0]

                views_block = ""
                if embedded_views:
                    view_fragments = render_view_def_fragments(
                        embedded_views,
                        sm_map=_rpt_sm_map,
                        sm_scope_active=_rpt_sm_scope_active,
                        owning_adapter_kind=owning_adapter_kind,
                        owning_resource_kind=owning_resource_kind,
                    )
                    views_block = f"<Views>{view_fragments}</Views>"

                xml_text = (
                    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                    f"<Content>{views_block}<Reports>{reports_inner}</Reports></Content>"
                )

                slug = _view_slug(rpt.name, rpt.id)
                # Guard against a report slug colliding with a view's own
                # subdirectory (or another report's) — never silently
                # overwrite an existing content/reports/<slug>/ entry.
                if slug in _content_reports_used_slugs:
                    suffix = 2
                    while f"{slug}-{suffix}" in _content_reports_used_slugs:
                        suffix += 1
                    slug = f"{slug}-{suffix}"
                _content_reports_used_slugs.add(slug)

                zf.writestr(f"content/reports/{slug}/", "")
                zf.writestr(f"content/reports/{slug}/content.xml", xml_text)
                if embedded_views:
                    zf.writestr(f"content/reports/{slug}/resources/", "")
                    props_text = "".join(
                        _generate_view_content_properties(v) for v in embedded_views
                    )
                    zf.writestr(
                        f"content/reports/{slug}/resources/content.properties",
                        props_text,
                    )
                print(
                    f"  bundled content: content/reports/{slug}/content.xml <- {rpt.name}",
                    file=sys.stderr,
                )

        # --- content/files/ — SolutionConfig XMLs and other config files ---
        # VCF Ops SolutionManager imports every file under content/files/ into
        # the central configuration-file store at pak install time.  These files
        # are NOT content objects (views/dashboards) so they exist independently
        # of bundled_content and are written unconditionally when present.
        #
        # Copy pattern mirrors conf/profiles/ (lines 915-929): walk recursively,
        # preserve relative directory structure, emit explicit dir entries for
        # every ancestor so the platform's Files.copy() does not fail with
        # NoSuchFileException on subdirectory creation.
        #
        # The content/ root dir entry must be written exactly once; guard with a
        # flag so we don't emit a duplicate when has_bundled_content is also True.
        _content_root_written = has_bundled_content  # already written above if True
        _files_written_count = 0
        if project_dir is not None:
            content_files_dir = project_dir / "content" / "files"
            if content_files_dir.is_dir():
                _cf_dirs_written: set[str] = set()
                for cf in sorted(content_files_dir.rglob("*")):
                    if cf.is_file():
                        rel = cf.relative_to(content_files_dir).as_posix()
                        # Ensure content/ root is present exactly once.
                        if not _content_root_written:
                            zf.writestr("content/", "")
                            _content_root_written = True
                        # Emit content/files/ dir entry once.
                        if "content/files/" not in _cf_dirs_written:
                            zf.writestr("content/files/", "")
                            _cf_dirs_written.add("content/files/")
                        # Emit a dir entry for every ancestor between files/ and file.
                        parts = rel.split("/")
                        for depth in range(1, len(parts)):
                            ancestor = "content/files/" + "/".join(parts[:depth]) + "/"
                            if ancestor not in _cf_dirs_written:
                                zf.writestr(ancestor, "")
                                _cf_dirs_written.add(ancestor)
                        zf.write(cf, f"content/files/{rel}")
                        _files_written_count += 1
                        print(
                            f"  content/files/{rel}",
                            file=sys.stderr,
                        )

        # Safety assertion: if the project has a non-empty content/files/ tree
        # in-tree but the pak ended up with zero content/files entries, the build
        # must fail loudly rather than ship a silent-drop pak.
        if project_dir is not None:
            _cf_src = project_dir / "content" / "files"
            if _cf_src.is_dir() and any(_cf_src.rglob("*")):
                if _files_written_count == 0:
                    raise SdkBuildError(
                        f"content/files/ directory exists in {project_dir} and is "
                        "non-empty, but zero files were written to the pak. This "
                        "indicates a builder bug — aborting to prevent a silent-drop "
                        "pak from reaching the install pipeline."
                    )

    # Content gate (2026-11-14): read the written content/ tree the way the
    # pak installer does; an empty localization value or an id defined twice
    # is a silent drop on install, so it fails the build here.
    if has_bundled_content:
        check_built_pak_content(pak_path)
    return pak_path


class PakCompareGateError(SdkBuildError):
    """Raised when the post-build pak-compare gate fails (#181).

    Either the comparison found BLOCKING divergences, or it could not run
    at all (reference pak missing on a release build, compare crashed).
    Subclasses SdkBuildError so every existing caller that maps
    SdkBuildError to a non-zero exit fails the build without new wiring.
    """


def _run_pak_compare(pak_path: Path, *, release_build: bool = False,
                     warn_only: bool = False) -> None:
    """Run pak-compare against the SDK reference paks and gate on the result.

    Every ``*.pak`` under the reference directory is compared and the gate
    is judged against the closest one (fewest BLOCKING, then WARNING, then
    INFO), the same rule as the pak-compare CLIs.

    Fail-closed by default (#181): any BLOCKING finding, or a compare that
    raised, raises PakCompareGateError.  ``warn_only`` (dev builds only;
    build_sdk_pak rejects it together with a release build) downgrades
    both to a printed warning.

    A missing reference pak is a hard failure on a release build (the gate
    cannot run, and the buildkit always ships one).  On a dev build it is
    logged and skipped, because a factory checkout has no reference pak
    until one is placed under tmp/reference_paks/.
    """
    sdk_paks = sorted(_REFERENCES_DIR.glob("*.pak")) if _REFERENCES_DIR.is_dir() else []
    if not sdk_paks:
        msg = (
            f"pak-compare: no reference .pak found in {_REFERENCES_DIR}"
        )
        if release_build:
            raise PakCompareGateError(
                f"{msg}; a release build cannot skip the pak-compare gate."
            )
        print(f"  {msg}; skipping comparison (dev build).", file=sys.stderr)
        return

    print(
        f"  pak-compare: comparing against {len(sdk_paks)} reference pak(s) "
        f"in {_REFERENCES_DIR}...",
        file=sys.stderr,
    )
    try:
        from .pak_compare import compare_pak_directory

        # Gate on the CLOSEST reference (compare_pak_directory sorts
        # closest-first), the same rule the pak-compare CLIs use.
        best_ref, result = compare_pak_directory(pak_path, _REFERENCES_DIR)[0]
        print(f"  pak-compare: closest reference {best_ref.name}", file=sys.stderr)
    except Exception as exc:
        msg = f"pak-compare: failed to run comparison: {exc}"
        if warn_only:
            print(f"  WARNING (warn-only): {msg}", file=sys.stderr)
            return
        raise PakCompareGateError(msg) from exc

    blockings = result.blocking()
    warning_list = result.warnings()
    if blockings:
        print(
            f"  pak-compare: {len(blockings)} BLOCKING(s) found!", file=sys.stderr
        )
        for item in blockings:
            print(f"    BLOCKING: {item.message}", file=sys.stderr)
        if warn_only:
            print(
                "  pak-compare: warn-only mode, build NOT failed. This pak "
                "failed the install gate and must not be installed or shipped.",
                file=sys.stderr,
            )
            return
        raise PakCompareGateError(
            f"pak-compare gate failed: {len(blockings)} BLOCKING finding(s) "
            f"against {best_ref.name}: "
            + "; ".join(item.message for item in blockings)
        )
    if warning_list:
        print(
            f"  pak-compare: {len(warning_list)} WARNING(s) (no BLOCKINGs); "
            "install gate passed.",
            file=sys.stderr,
        )
    else:
        print("  pak-compare: OK (no BLOCKINGs or WARNINGs).", file=sys.stderr)


def _load_properties(path: Path) -> Dict[str, str]:
    """Parse a Java-style key=value properties file.

    Returns a dict of str → str.  Lines beginning with '#' or '!' are
    skipped.  Blank lines are skipped.  Keys and values are stripped of
    leading/trailing whitespace.  The first '=' on a line is the delimiter.
    """
    props: Dict[str, str] = {}
    if not path.is_file():
        return props
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or line.startswith("!"):
            continue
        if "=" in line:
            key, _, value = line.partition("=")
            props[key.strip()] = value.strip()
    return props


def _parse_describe_xml(describe_xml: Path):
    """Parse describe.xml and return a rich structure for doc generation.

    Returns a dict:
      {
        "adapter_kind": str,
        "adapter_name_key": str,
        "monitoring_interval": str,
        "license_enabled": bool,
        "credential_kinds": [
            {"key": str, "name_key": str,
             "fields": [{"key": str, "name_key": str, "type": str, "password": bool}]}
        ],
        "adapter_instance": {
            "key": str, "name_key": str, "monitoring_interval": str,
            "identifiers": [{"key": str, "name_key": str, "default": str, "required": bool}]
        },
        "resource_kinds": [
            {
                "key": str, "name_key": str, "type": str,
                "identifiers": [{"key": str, "name_key": str}],
                "groups": [
                    {"key": str, "name_key": str,
                     "attributes": [{"key": str, "name_key": str, "is_property": bool,
                                     "unit": str, "default_monitored": bool}]}
                ]
            }
        ],
        "traversal_specs": [
            {"name": str, "name_key": str,
             "paths": [str]}
        ],
      }
    """
    tree = ET.parse(describe_xml)
    root = tree.getroot()

    # Detect namespace
    ns = ""
    if root.tag.startswith("{"):
        ns = root.tag.split("}")[0] + "}"

    def tag(local: str) -> str:
        return f"{ns}{local}"

    result: dict = {
        "adapter_kind": root.get("key", ""),
        "adapter_name_key": root.get("nameKey", ""),
        "monitoring_interval": "",
        "license_enabled": False,
        "credential_kinds": [],
        "adapter_instance": None,
        "resource_kinds": [],
        "traversal_specs": [],
    }

    # LicenseConfig
    lc = root.find(tag("LicenseConfig"))
    if lc is not None:
        result["license_enabled"] = lc.get("enabled", "false").lower() == "true"

    # CredentialKinds
    for ck in root.iter(tag("CredentialKind")):
        fields = []
        for cf in ck.iter(tag("CredentialField")):
            fields.append({
                "key": cf.get("key", ""),
                "name_key": cf.get("nameKey", ""),
                "type": cf.get("type", "string"),
                "password": cf.get("password", "false").lower() == "true",
            })
        result["credential_kinds"].append({
            "key": ck.get("key", ""),
            "name_key": ck.get("nameKey", ""),
            "fields": fields,
        })

    # ResourceKinds
    for rk in root.iter(tag("ResourceKind")):
        rk_type = rk.get("type", "1")
        rk_data: dict = {
            "key": rk.get("key", ""),
            "name_key": rk.get("nameKey", ""),
            "type": rk_type,
            "monitoring_interval": rk.get("monitoringInterval", ""),
            "identifiers": [],
            "groups": [],
        }

        for ri in rk.findall(tag("ResourceIdentifier")):
            rk_data["identifiers"].append({
                "key": ri.get("key", ""),
                "name_key": ri.get("nameKey", ""),
                "default": ri.get("default", ""),
                "required": ri.get("required", "true").lower() == "true",
            })

        for rg in rk.findall(tag("ResourceGroup")):
            group_data: dict = {
                "key": rg.get("key", ""),
                "name_key": rg.get("nameKey", ""),
                "attributes": [],
            }
            for ra in rg.findall(tag("ResourceAttribute")):
                is_prop = ra.get("isProperty", "false").lower() == "true"
                monitored_str = ra.get("defaultMonitored", "false")
                group_data["attributes"].append({
                    "key": ra.get("key", ""),
                    "name_key": ra.get("nameKey", ""),
                    "is_property": is_prop,
                    "unit": ra.get("unit", ""),
                    "default_monitored": monitored_str.lower() == "true",
                })
            rk_data["groups"].append(group_data)

        # Adapter instance (type=7) stored separately
        if rk_type == "7":
            result["adapter_instance"] = rk_data
            result["monitoring_interval"] = rk_data["monitoring_interval"]
        else:
            result["resource_kinds"].append(rk_data)

    # TraversalSpecKinds
    for tsk in root.iter(tag("TraversalSpecKind")):
        paths = [rp.get("path", "") for rp in tsk.findall(tag("ResourcePath"))]
        result["traversal_specs"].append({
            "name": tsk.get("name", ""),
            "name_key": tsk.get("nameKey", ""),
            "paths": paths,
        })

    return result


def _build_traversal_tree(paths: List[str], props: Dict[str, str],
                          resource_kinds_by_key: Dict[str, dict]) -> str:
    """Build an ASCII tree from ResourcePath entries.

    Each path element has the form:
      <adapter_kind>::<resource_kind>::<relation>
    The first element in every path is the adapter instance root.

    Returns a multi-line string showing the hierarchy.
    """
    # Parse each path into a list of (rk_key, relation) tuples.
    # We reconstruct parent→children relationships then render as a tree.
    # child_map: parent_key → set of child_keys (ordered by first appearance)
    child_map: Dict[str, List[str]] = {}
    all_nodes: List[str] = []

    def _label(rk_key: str) -> str:
        """Get display label for a resource kind key."""
        rk = resource_kinds_by_key.get(rk_key)
        if rk:
            nk = rk.get("name_key", "")
            label = props.get(nk, rk_key)
            if label:
                return label
        return rk_key

    def _register_child(parent: str, child: str) -> None:
        if parent not in child_map:
            child_map[parent] = []
            all_nodes.append(parent)
        if child not in child_map[parent]:
            child_map[parent].append(child)
        if child not in all_nodes:
            all_nodes.append(child)

    root_node: Optional[str] = None

    for path_str in paths:
        # Each path is pipe-delimited segments of the form "ak::rk::rel"
        segments = path_str.split("||")
        prev_rk: Optional[str] = None
        for seg in segments:
            parts = seg.split("::")
            if len(parts) < 2:
                continue
            rk_key = parts[1]
            if root_node is None:
                root_node = rk_key
                all_nodes.append(rk_key)
            if prev_rk is not None:
                _register_child(prev_rk, rk_key)
            prev_rk = rk_key

    if root_node is None:
        return ""

    # Recursively render tree
    lines: List[str] = []

    def _render(node: str, prefix: str, is_last: bool) -> None:
        connector = "└── " if is_last else "├── "
        if not lines:
            # Root node — no connector
            lines.append(_label(node))
        else:
            lines.append(f"{prefix}{connector}{_label(node)}")

        children = child_map.get(node, [])
        extension = "    " if is_last else "│   "
        child_prefix = prefix + extension if lines else prefix
        for i, child in enumerate(children):
            _render(child, child_prefix if lines else prefix,
                    i == len(children) - 1)

    _render(root_node, "", True)
    return "\n".join(lines)


def _generate_reference_md(
    project_dir: Path,
    project_name: str,
    version_string: Optional[str],
) -> str:
    """Generate REFERENCE.md content from describe.xml and resources.properties.

    ``version_string`` None omits the "for build ..." suffix; used for the
    write-once first-run REFERENCE.md, which must not carry a version.
    """
    describe_xml = project_dir / "describe.xml"
    res_props = project_dir / "resources" / "resources.properties"

    parsed = _parse_describe_xml(describe_xml)
    props = _load_properties(res_props)

    def p(name_key: str, fallback: str = "") -> str:
        """Look up a nameKey in resources.properties."""
        return props.get(str(name_key), fallback)

    lines: List[str] = []

    # Title and subtitle
    lines.append(f"# {project_name} Reference")
    lines.append("")
    if version_string:
        lines.append(
            f"Generated from `describe.xml` and `resources.properties` "
            f"for build {version_string}."
        )
    else:
        lines.append(
            "Generated from `describe.xml` and `resources.properties`."
        )
    lines.append("")

    # Adapter section
    lines.append("## Adapter")
    lines.append("")
    lines.append("| Field | Value |")
    lines.append("|---|---|")
    lines.append(f"| Adapter Kind | `{parsed['adapter_kind']}` |")
    lines.append("| Tier | 2 (Java SDK) |")
    interval = parsed.get("monitoring_interval", "5")
    lines.append(f"| Monitoring Interval | {interval} minutes |")
    license_val = "Yes" if parsed["license_enabled"] else "No"
    lines.append(f"| License Required | {license_val} |")
    lines.append("")

    # Credentials section
    if parsed["credential_kinds"]:
        lines.append("### Credentials")
        lines.append("")
        lines.append("| Field | Key | Type |")
        lines.append("|---|---|---|")
        for ck in parsed["credential_kinds"]:
            for cf in ck["fields"]:
                label = p(cf["name_key"], cf["key"])
                type_label = "string (masked)" if cf["password"] else cf["type"]
                lines.append(f"| {label} | `{cf['key']}` | {type_label} |")
        lines.append("")

    # Connection Settings section
    ai = parsed.get("adapter_instance")
    if ai and ai.get("identifiers"):
        lines.append("### Connection Settings")
        lines.append("")
        lines.append("| Field | Key | Default | Required |")
        lines.append("|---|---|---|---|")
        for ri in ai["identifiers"]:
            label = p(ri["name_key"], ri["key"])
            default = ri["default"] if ri["default"] else "-"
            required = "Yes" if ri["required"] else "No"
            lines.append(f"| {label} | `{ri['key']}` | {default} | {required} |")
        lines.append("")

    lines.append("---")
    lines.append("")

    # Object Types section
    lines.append("## Object Types")
    lines.append("")

    # Build lookup dicts
    resource_kinds_by_key: Dict[str, dict] = {
        rk["key"]: rk for rk in parsed["resource_kinds"]
    }

    for rk in parsed["resource_kinds"]:
        rk_label = p(rk["name_key"], rk["key"])
        lines.append(f"### {rk_label}")
        lines.append("")

        # Identifier
        if rk["identifiers"]:
            id_field = rk["identifiers"][0]
            id_label = p(id_field["name_key"], id_field["key"])
            lines.append(f"**Identifier**: `{id_field['key']}` ({id_label})")
            lines.append("")

        # Groups
        for grp in rk["groups"]:
            grp_label = p(grp["name_key"], grp["key"])
            lines.append(f"#### {grp_label}")
            lines.append("")
            lines.append("| Key | Label | Type | Unit | Monitored |")
            lines.append("|---|---|---|---|---|")
            for attr in grp["attributes"]:
                attr_label = p(attr["name_key"], attr["key"])
                attr_type = "property" if attr["is_property"] else "metric"
                unit = attr["unit"] if attr["unit"] else "-"
                monitored = "yes" if attr["default_monitored"] else (
                    "no" if not attr["is_property"] else "-"
                )
                lines.append(
                    f"| `{attr['key']}` | {attr_label} | {attr_type} "
                    f"| {unit} | {monitored} |"
                )
            lines.append("")

        lines.append("---")
        lines.append("")

    # Traversal Spec section
    if parsed["traversal_specs"]:
        lines.append("## Traversal Spec")
        lines.append("")
        for ts in parsed["traversal_specs"]:
            ts_name = p(ts["name_key"], ts["name"]) if ts["name_key"] else ts["name"]
            lines.append(f"**Name**: {ts_name}")
            lines.append("")
            tree_str = _build_traversal_tree(
                ts["paths"], props, resource_kinds_by_key
            )
            if tree_str:
                lines.append("```")
                lines.append(tree_str)
                lines.append("```")
            lines.append("")

    return "\n".join(lines)


def _changelog_first_entry(current_version: str, current_build: int,
                           release_build: bool) -> str:
    """CHANGELOG body used when there is no git history to group.

    Only a release build may head it with the 1.x release line. A dev build
    (RULE-014: hand-built paks are the 0.x line) heads it ``Unreleased`` and
    makes no release claim, since this file is written once and kept (#189).
    """
    if release_build:
        return (
            "# Changelog\n\n"
            f"## {current_version}.{current_build}\n\n"
            "- Initial release.\n"
        )
    return (
        "# Changelog\n\n"
        "## Unreleased\n\n"
        "- Initial development build; not yet released.\n"
    )


def _git_toplevel(project_dir: Path) -> Optional[Path]:
    """Root of the git work tree containing ``project_dir``, or None.

    None when git is missing, the directory is not inside a repository, or
    the call fails. Resolved, so it compares cleanly with a resolved
    ``project_dir``.
    """
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            capture_output=True, text=True, timeout=10,
            cwd=str(project_dir),
        )
    except Exception:
        return None
    top = result.stdout.strip()
    if result.returncode != 0 or not top:
        return None
    return Path(top).resolve()


def _generate_changelog_md(project_dir: Path, current_version: str,
                            current_build: int, *,
                            release_build: bool = False) -> str:
    """Generate CHANGELOG.md from git history of the adapter project directory.

    The history comes from the git repository that contains ``project_dir``
    (normally the pak's own repo), never from the factory checkout around
    it (#233).

    Groups commits by build number by reading the adapter.yaml at each commit
    that touched the project directory.  Falls back to date-grouped listing
    when git is not available or the history is shallow.

    Headings depend on the build line (RULE-014). On a dev build
    (``release_build`` False, the default) no declared 1.x version appears
    anywhere: the entry for the build being made is headed ``Unreleased`` and
    every earlier entry ``Build <build_number>``. A release build heads every
    entry ``<declared version>.<build_number>`` (``current_version`` being
    adapter.yaml's declared version), and its no-history fallback is the
    ``Initial release`` entry.
    """
    import datetime

    # The history source is the git repository that contains the pak
    # directory. A pak is normally its own repo (cloned gitignored into the
    # factory's content/sdk-adapters/<name>/), so this reads the pak's
    # history, not the factory checkout's (#233).
    repo_root = _git_toplevel(project_dir)
    if repo_root is None:
        return _changelog_first_entry(current_version, current_build, release_build)
    try:
        project_rel = project_dir.resolve().relative_to(repo_root).as_posix()
    except ValueError:
        return _changelog_first_entry(current_version, current_build, release_build)
    if project_rel in ("", "."):
        project_rel = "."
        adapter_yaml_rel = "adapter.yaml"
    else:
        adapter_yaml_rel = f"{project_rel}/adapter.yaml"

    # Collect git log for the project directory
    try:
        result = subprocess.run(
            [
                "git", "log",
                "--format=%H\t%ai\t%s",
                "--",
                project_rel,
            ],
            capture_output=True,
            text=True,
            timeout=30,
            cwd=str(repo_root),
        )
        if result.returncode != 0 or not result.stdout.strip():
            # No git history for this directory
            return _changelog_first_entry(
                current_version, current_build, release_build
            )
    except Exception:
        return _changelog_first_entry(current_version, current_build, release_build)

    commits = []
    for line in result.stdout.strip().splitlines():
        parts = line.split("\t", 2)
        if len(parts) < 3:
            continue
        sha, date_str, subject = parts
        # Parse date: "2026-05-19 19:36:46 -0500"
        try:
            dt = datetime.datetime.strptime(date_str[:10], "%Y-%m-%d")
            date_label = dt.strftime("%Y-%m-%d")
        except ValueError:
            date_label = date_str[:10]
        commits.append({"sha": sha, "date": date_label, "subject": subject})

    if not commits:
        return _changelog_first_entry(current_version, current_build, release_build)

    # Read adapter.yaml build_number at each commit to detect build transitions.
    # We read it only when the adapter.yaml changed (to keep git calls minimal).
    # Build a list: for each commit, determine which build it belongs to.
    build_at_commit: Dict[str, Optional[int]] = {}
    version_at_commit: Dict[str, Optional[str]] = {}

    for commit in commits:
        sha = commit["sha"]
        try:
            show = subprocess.run(
                ["git", "show", f"{sha}:{adapter_yaml_rel}"],
                capture_output=True, text=True, timeout=10,
                cwd=str(repo_root),
            )
            if show.returncode == 0:
                # Simple key=value parse (YAML may not be available without safe_load)
                bn: Optional[int] = None
                ver: Optional[str] = None
                for raw_line in show.stdout.splitlines():
                    if raw_line.startswith("build_number:"):
                        try:
                            bn = int(raw_line.split(":", 1)[1].strip())
                        except ValueError:
                            pass
                    if raw_line.startswith("version:"):
                        ver = raw_line.split(":", 1)[1].strip().strip('"').strip("'")
                build_at_commit[sha] = bn
                version_at_commit[sha] = ver
            else:
                build_at_commit[sha] = None
                version_at_commit[sha] = None
        except Exception:
            build_at_commit[sha] = None
            version_at_commit[sha] = None

    # Group commits by (version, build_number).
    # Use the build at each commit; if unknown, inherit from the next-earlier one.
    # Commits are in reverse chronological order (newest first).
    groups: Dict[str, dict] = {}  # key: "version.build" -> {date, subjects}
    # We also want the current build as a group even if some commits have it.
    last_known_build: int = current_build
    last_known_version: str = current_version

    for commit in commits:
        sha = commit["sha"]
        bn = build_at_commit.get(sha)
        ver = version_at_commit.get(sha)
        if bn is None:
            bn = last_known_build
        if ver is None:
            ver = last_known_version
        last_known_build = bn
        last_known_version = ver

        group_key = f"{ver}.{bn}"
        if group_key not in groups:
            groups[group_key] = {"version": ver, "build": bn,
                                  "date": commit["date"], "subjects": []}
        # Append subject (skip merge commits and pure CHANGELOG/doc-only commits
        # that just update the CHANGELOG itself — they add no information)
        groups[group_key]["subjects"].append(commit["subject"])

    # Render — newest build first
    def _sort_key(k: str) -> tuple:
        parts = k.split(".")
        try:
            return tuple(int(x) for x in parts)
        except ValueError:
            return (0,)

    sorted_keys = sorted(groups.keys(), key=_sort_key, reverse=True)

    lines_out: List[str] = ["# Changelog", ""]
    for gk in sorted_keys:
        g = groups[gk]
        heading = gk
        if not release_build:
            # A dev build carries no declared 1.x version (RULE-014): the
            # build being made now is not a release, and earlier builds are
            # named by build number alone.
            if g["version"] == current_version and g["build"] == current_build:
                heading = "Unreleased"
            else:
                heading = f"Build {g['build']}"
        lines_out.append(f"## {heading} ({g['date']})")
        lines_out.append("")
        for subj in g["subjects"]:
            lines_out.append(f"- {subj}")
        lines_out.append("")

    return "\n".join(lines_out)


def _generate_readme_md(
    project_dir: Path,
    project_name: str,
    description: str,
    parsed_xml: dict,
    props: Dict[str, str],
) -> str:
    """Generate a quick-start README.md from adapter.yaml + describe.xml."""

    def p(name_key: str, fallback: str = "") -> str:
        return props.get(str(name_key), fallback)

    lines: List[str] = []
    lines.append(f"# {project_name}")
    lines.append("")
    if description:
        lines.append(description)
        lines.append("")

    lines.append("## Installation")
    lines.append("")
    lines.append(
        "Upload the `.pak` file via **Administration → Solutions** "
        "in VCF Operations."
    )
    lines.append("")

    # Configuration — adapter instance identifiers
    ai = parsed_xml.get("adapter_instance")
    if ai and ai.get("identifiers"):
        lines.append("## Configuration")
        lines.append("")
        lines.append(
            "Create an adapter instance under **Integrations → Repository** "
            "and provide:"
        )
        lines.append("")
        lines.append("| Field | Description | Default |")
        lines.append("|---|---|---|")
        for ri in ai["identifiers"]:
            label = p(ri["name_key"], ri["key"])
            default = ri["default"] if ri["default"] else "-"
            lines.append(f"| {label} | | {default} |")
        lines.append("")

    # Credentials
    if parsed_xml.get("credential_kinds"):
        lines.append("### Credentials")
        lines.append("")
        lines.append("| Field | Description |")
        lines.append("|---|---|")
        for ck in parsed_xml["credential_kinds"]:
            for cf in ck["fields"]:
                label = p(cf["name_key"], cf["key"])
                lines.append(f"| {label} | |")
        lines.append("")

    # Object Types
    if parsed_xml.get("resource_kinds"):
        lines.append("## Object Types")
        lines.append("")
        for rk in parsed_xml["resource_kinds"]:
            rk_label = p(rk["name_key"], rk["key"])
            lines.append(f"- {rk_label}")
        lines.append("")

    return "\n".join(lines)


def _generate_docs(project_dir: Path, version_string: str, *,
                   release_build: bool = False) -> None:
    """Generate REFERENCE.md, CHANGELOG.md, and (if absent) README.md.

    Only writes if absent (non-destructive — preserves hand-authored content):
      - REFERENCE.md  — metric/property reference from describe.xml + resources.properties
      - CHANGELOG.md  — git commit history grouped by build number
      - README.md     — quick-start template

    Neither REFERENCE.md nor CHANGELOG.md is bundled into the .pak; they are
    documentation that lives in the adapter repo. Authors hand-edit them (e.g.
    curating entries, adding context), so overwriting on every build would
    discard that work. The generated content is written to
    REFERENCE.generated.md / CHANGELOG.generated.md alongside the hand-authored
    files so the author can diff and merge when the describe.xml or git history
    changes. When no hand-authored file exists the generated file is written
    directly as REFERENCE.md / CHANGELOG.md (first-run bootstrap).

    Args:
        project_dir:     adapter project directory (contains adapter.yaml, describe.xml)
        version_string:  full version+build string for the subtitle (e.g. "1.0.0.13")
        release_build:   True only on the CI release opt-in. False (the
                         default) keeps CHANGELOG.md free of a 1.x release
                         heading for the build being made (RULE-014).
    """
    project_dir = Path(project_dir)
    describe_xml = project_dir / "describe.xml"

    # Load adapter.yaml basics
    adapter_yaml = project_dir / "adapter.yaml"
    project_name = "VCF Content Factory Adapter"
    description = ""
    current_version = "1.0.0"
    current_build = 1

    if _YAML_AVAILABLE and adapter_yaml.is_file():
        try:
            import yaml as _yaml_mod
            raw = _yaml_mod.safe_load(adapter_yaml.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                project_name = raw.get("name", project_name)
                description = raw.get("description", "")
                if isinstance(description, str):
                    description = description.strip()
                current_version = raw.get("version", current_version)
                current_build = int(raw.get("build_number", current_build))
        except Exception as exc:
            print(f"  docs: warning — could not read adapter.yaml: {exc}",
                  file=sys.stderr)
    elif not _YAML_AVAILABLE:
        # Fallback: simple line parser
        if adapter_yaml.is_file():
            for line in adapter_yaml.read_text(encoding="utf-8").splitlines():
                if line.startswith("name:"):
                    project_name = line.split(":", 1)[1].strip().strip('"').strip("'")
                elif line.startswith("description:"):
                    description = line.split(":", 1)[1].strip().strip('"').strip("'")
                elif line.startswith("version:"):
                    current_version = (
                        line.split(":", 1)[1].strip().strip('"').strip("'")
                    )
                elif line.startswith("build_number:"):
                    try:
                        current_build = int(
                            line.split(":", 1)[1].strip()
                        )
                    except ValueError:
                        pass

    if not describe_xml.is_file():
        print(
            f"  docs: describe.xml not found in {project_dir}; skipping doc generation.",
            file=sys.stderr,
        )
        return

    # 1. Generate REFERENCE.md — non-destructive.
    # If a hand-authored REFERENCE.md already exists, write generated content
    # to REFERENCE.generated.md so the author can diff/merge. On first run
    # (file absent) write directly as REFERENCE.md.
    try:
        ref_path = project_dir / "REFERENCE.md"
        if ref_path.is_file():
            ref_content = _generate_reference_md(
                project_dir, project_name, version_string
            )
            gen_path = project_dir / "REFERENCE.generated.md"
            gen_path.write_text(ref_content, encoding="utf-8")
            print(
                f"  docs: REFERENCE.md exists (hand-authored) — generated content"
                f" written to {gen_path.name} for review",
                file=sys.stderr,
            )
        else:
            # First-run bootstrap: REFERENCE.md is never rewritten after
            # this, so it carries no build version (a 0.x stamp would go
            # stale; a 1.x one from a local build breaks RULE-014). Same
            # rule as the docs/ scaffolds.
            ref_content = _generate_reference_md(
                project_dir, project_name, None
            )
            ref_path.write_text(ref_content, encoding="utf-8")
            print(f"  docs: wrote {ref_path}", file=sys.stderr)
    except Exception as exc:
        print(f"  docs: warning — REFERENCE.md generation failed: {exc}",
              file=sys.stderr)

    # 2. Generate CHANGELOG.md — non-destructive.
    # Same policy: preserve hand-authored CHANGELOG.md; write generated content
    # to CHANGELOG.generated.md when the primary file already exists.
    try:
        cl_content = _generate_changelog_md(
            project_dir, current_version, current_build,
            release_build=release_build,
        )
        cl_path = project_dir / "CHANGELOG.md"
        if cl_path.is_file():
            gen_path = project_dir / "CHANGELOG.generated.md"
            gen_path.write_text(cl_content, encoding="utf-8")
            print(
                f"  docs: CHANGELOG.md exists (hand-authored) — generated content"
                f" written to {gen_path.name} for review",
                file=sys.stderr,
            )
        else:
            cl_path.write_text(cl_content, encoding="utf-8")
            print(f"  docs: wrote {cl_path}", file=sys.stderr)
    except Exception as exc:
        print(f"  docs: warning — CHANGELOG.md generation failed: {exc}",
              file=sys.stderr)

    # 3. Generate README.md (only if absent)
    readme_path = project_dir / "README.md"
    if readme_path.is_file():
        print(f"  docs: README.md exists — skipping (hand-written).", file=sys.stderr)
    else:
        try:
            parsed_xml = _parse_describe_xml(describe_xml)
            res_props = _load_properties(
                project_dir / "resources" / "resources.properties"
            )
            readme_content = _generate_readme_md(
                project_dir, project_name, description, parsed_xml, res_props
            )
            readme_path.write_text(readme_content, encoding="utf-8")
            print(f"  docs: wrote {readme_path}", file=sys.stderr)
        except Exception as exc:
            print(f"  docs: warning — README.md generation failed: {exc}",
                  file=sys.stderr)

    # 4. Generate docs/ docset (inventory-tree diagram, per-kind tables, README).
    # Policy mirrors the docset design: regenerate/scaffold as appropriate.
    # version_string is the version stamped on the pak (0.0.0.<build> on a
    # dev build, RULE-014), not adapter.yaml's declared version, so the
    # docset and the pak never disagree.
    try:
        from .docs_gen import generate_docset, DocsGenError
        results = generate_docset(
            project_dir, verbose=False, adapter_version=version_string
        )
        for rel_path, status in results.items():
            if status.startswith("skipped"):
                print(f"  docs: {rel_path} — {status}", file=sys.stderr)
            else:
                print(f"  docs: wrote {rel_path} ({status})", file=sys.stderr)
    except DocsGenError as exc:
        print(f"  docs: warning — docs/ generation failed: {exc}", file=sys.stderr)
    except Exception as exc:
        print(f"  docs: warning — docs/ generation error: {exc}", file=sys.stderr)


def build_sdk_pak(project_dir: Path, output_dir: Optional[Path] = None,
                  *, pak_compare_warn_only: bool = False,
                  sections: str = "auto") -> Path:
    """End-to-end Tier 2 SDK adapter build pipeline.

    Args:
        project_dir:  path to the adapter project directory (contains adapter.yaml)
        output_dir:   destination for the .pak file (default: dist/ relative to repo root)
        pak_compare_warn_only: dev builds only.  Report pak-compare BLOCKING
                      findings as warnings instead of failing the build.
                      Rejected on a release build.
        sections:     ``--sections``: ``auto`` (default) lets the oldest
                      supported line decide whether a dashboard that sets
                      ``section_fallback: omit`` ships its Section widgets;
                      ``ship`` / ``omit`` force the variant (dev builds
                      only; rejected on a release build).  See
                      ``apply_bundled_section_fallback``.

    Returns:
        Path to the produced .pak file.

    Raises:
        SdkBuildError: on any build failure
        SdkProjectError: on adapter.yaml validation failure
    """
    if output_dir is None:
        output_dir = _REPO_ROOT / "dist"

    project_dir = Path(project_dir).resolve()
    adapter_yaml = project_dir / "adapter.yaml"
    if not adapter_yaml.is_file():
        raise SdkBuildError(
            f"adapter.yaml not found in {project_dir}. "
            "Pass the path to a Tier 2 adapter project directory."
        )

    print(f"Building SDK adapter from {project_dir} ...", file=sys.stderr)

    # Step 1: load adapter.yaml
    project = load_sdk_project(adapter_yaml)
    print(f"  name={project.name}  declared_version={project.version}.{project.build_number}  "
          f"kind={project.adapter_kind}", file=sys.stderr)

    # Step 1a: stamp the effective build version (dev preview 0.0.0.N by
    # default; adapter.yaml's real version only on explicit release opt-in).
    release_build = _is_release_build()
    if release_build and pak_compare_warn_only:
        raise SdkBuildError(
            "pak-compare warn-only mode is not allowed on a release build: "
            "a release must pass the pak-compare gate."
        )
    if release_build and sections != "auto":
        raise SdkBuildError(
            f"--sections {sections} is not allowed on a release build: a release "
            f"ships the variant its oldest supported line "
            f"({_oldest_supported_line()}) decides."
        )
    _stamp_build_version(project, release_build)

    # Step 1a': describe.xml composite SymptomSets check (issue #203).  The
    # release CI runs build-sdk only, never validate-sdk, so the check must
    # live here too; Ops rejects the whole describe at install otherwise.
    _describe_for_check = project_dir / "describe.xml"
    if _describe_for_check.is_file():
        _ss_errors = _validate_describe_symptom_sets(_describe_for_check)
        if _ss_errors:
            raise SdkBuildError("\n".join(_ss_errors))

    # Step 1b: parse bundled_content (optional) — must happen before compile so
    # content load errors fail fast, before the expensive Java build steps.
    import yaml as _yaml_mod
    _raw_adapter_yaml = _yaml_mod.safe_load(adapter_yaml.read_text(encoding="utf-8"))
    bundled_views, bundled_dashboards, bundled_supermetrics, bundled_symptoms, bundled_alerts, bundled_reports, bundled_recommendations = _load_bundled_content(
        _raw_adapter_yaml, project_dir, project_dir
    )
    # section_fallback (before the floor gate, which then sees what ships):
    # every dashboard that leaves its Sections out is named, with the count
    # and the version reason.
    bundled_dashboards, _section_notes = apply_bundled_section_fallback(
        bundled_dashboards, sections)
    for _n in _section_notes:
        print(f"  build-sdk: {_n}", file=sys.stderr)
    # feature_fallback: each report that leaves a floored element out is
    # named, with the element and the version reason.
    bundled_reports, _feature_notes = apply_bundled_report_fallback(bundled_reports)
    for _n in _feature_notes:
        print(f"  build-sdk: {_n}", file=sys.stderr)
    _floor_errors = check_bundled_version_floors((
        bundled_views, bundled_dashboards, bundled_supermetrics, bundled_symptoms,
        bundled_alerts, bundled_reports, bundled_recommendations,
    ), sections=sections)
    if _floor_errors:
        raise SdkBuildError("\n".join(_floor_errors))
    for _w in bundled_reference_warnings((
        bundled_views, bundled_dashboards, bundled_supermetrics, bundled_symptoms,
        bundled_alerts, bundled_reports, bundled_recommendations,
    )):
        print(f"  build-sdk: warning: {_w}", file=sys.stderr)
    if bundled_views or bundled_dashboards or bundled_supermetrics or bundled_symptoms or bundled_alerts or bundled_reports or bundled_recommendations:
        print(
            f"  bundled content: {len(bundled_views)} view(s), "
            f"{len(bundled_dashboards)} dashboard(s), "
            f"{len(bundled_supermetrics)} supermetric(s), "
            f"{len(bundled_symptoms)} symptom(s), "
            f"{len(bundled_alerts)} alert(s), "
            f"{len(bundled_reports)} report(s), "
            f"{len(bundled_recommendations)} recommendation(s)",
            file=sys.stderr,
        )
    # Naming contract (#229). Same reason as the SymptomSets check above:
    # release CI runs build-sdk only, so a declared contract is enforced here.
    _naming_errors, _naming_warnings = check_content_naming(project, (
        bundled_views, bundled_dashboards, bundled_supermetrics, bundled_symptoms,
        bundled_alerts, bundled_reports, bundled_recommendations,
    ))
    if _naming_errors:
        raise SdkBuildError("\n".join(_naming_errors))
    for _w in _naming_warnings:
        print(f"  build-sdk: warning: {_w}", file=sys.stderr)
    # Bundled symptom/alert/recommendation references and describe.xml
    # conformance: the same check validate-sdk runs, before the compile.
    _content_errors = check_bundled_content(project, (
        bundled_views, bundled_dashboards, bundled_supermetrics, bundled_symptoms,
        bundled_alerts, bundled_reports, bundled_recommendations,
    ), project_dir / "describe.xml")
    if _content_errors:
        raise SdkBuildError("\n".join(_content_errors))
    # Stock content ids (#345). Same reason as above: release CI runs
    # build-sdk only. A bundled definition under a stock id fails the build.
    _stock_errors, _stock_warnings = check_stock_ids(project, (
        bundled_views, bundled_dashboards, bundled_supermetrics, bundled_symptoms,
        bundled_alerts, bundled_reports, bundled_recommendations,
    ))
    if _stock_errors:
        raise SdkBuildError("\n".join(_stock_errors))
    for _w in _stock_warnings:
        print(f"  build-sdk: warning: {_w}", file=sys.stderr)

    # Resolve owning-adapter binding info for content renderers.
    # owning_adapter_kind — the pak's adapter_kind key (e.g. "vcfcf_compliance").
    # owning_resource_kind — the type=1 "World" ResourceKind from describe.xml.
    # Both are required for spec A1 (dashboard JSON) and A2 (view SubjectType).
    _describe_xml_path = project_dir / "describe.xml"
    _owning_adapter_kind: Optional[str] = project.adapter_kind if (bundled_views or bundled_dashboards or bundled_supermetrics or bundled_symptoms or bundled_alerts or bundled_reports or bundled_recommendations) else None
    _owning_resource_kind: Optional[str] = None
    if _owning_adapter_kind and _describe_xml_path.is_file():
        _owning_resource_kind = _find_world_resource_kind(_describe_xml_path)
        if _owning_resource_kind:
            print(
                f"  owning adapter: kind={_owning_adapter_kind}  "
                f"world_kind={_owning_resource_kind}",
                file=sys.stderr,
            )
        else:
            print(
                f"  WARNING: no type=1 ResourceKind found in describe.xml — "
                "view SubjectType owning binding will be skipped (spec A2).",
                file=sys.stderr,
            )

    # Step 2: detect JDK
    javac = _detect_jdk()
    jar_tool = _detect_jar_tool()

    # Step 2a: known SDK jars only on a release build; a hand build warns
    # (#343). Before the framework compile, which uses the primary jar too.
    _check_run_sdk_jars("build-sdk")
    # Same split for SDK classes in a project lib/ jar (#350).
    _check_project_lib_jars("build-sdk", project_dir)

    # Step 2b: ensure vcfcf-adapter-base.jar exists (compile from source if
    # running from the sdk-buildkit tarball where no pre-built jar ships)
    _ensure_framework_jar()
    print(
        "  framework: "
        + _framework_jar_label(_ADAPTER_RUNTIME_DIR / "vcfcf-adapter-base.jar"),
        file=sys.stderr,
    )

    # Step 3: build classpath
    classpath = _build_classpath(project_dir)
    _require_javac_reads_jar(javac, _primary_compile_jar())

    # Step 4: find sources
    sources = _find_sources(project_dir)
    print(f"  sources: {len(sources)} .java file(s)", file=sys.stderr)

    with tempfile.TemporaryDirectory(prefix="vcfcf-sdk-build-") as tmpdir:
        tmp = Path(tmpdir)
        build_dir = tmp / "classes"
        jar_dir = tmp / "jars"

        # Step 4: compile
        _compile(javac, classpath, sources, build_dir)

        # Step 4b: compatibility legs (issues #211, #252). Framework + adapter
        # main source against each other platform's SDK jar; fails the build
        # on anything unresolved there, skips loudly per leg when its jar or
        # a JDK new enough to read it is absent.
        compat_sources, compat_jars = _adapter_compat_inputs(project_dir, sources)
        _sdk_compat_check(compat_sources, compat_jars, "framework + adapter source")

        # Step 5: write adapter.properties into build dir
        _write_adapter_properties(build_dir, project)

        # Step 6: package adapter JAR
        adapter_jar = jar_dir / project.adapter_jar_name
        _package_adapter_jar(jar_tool, build_dir, adapter_jar)
        print(f"  adapter JAR: {adapter_jar.name} "
              f"({adapter_jar.stat().st_size:,} bytes)", file=sys.stderr)

        # Step 7+8: collect lib JARs (framework + conditional aria-ops-core + project deps)
        # Pass build_dir so _needs_aria_ops_core() can scan compiled classes and gate
        # aria-ops-core bundling on whether the adapter uses com.vmware.tvs.* (v1 only).
        lib_jars = _collect_lib_jars(project_dir, build_dir=build_dir)
        print(
            f"  lib/ deps: {len(lib_jars)} JAR(s): "
            f"{[j.name for j in lib_jars]}",
            file=sys.stderr,
        )

        # Step 8b: generate documentation files into the project directory.
        # Runs after successful compilation so only a clean build produces docs.
        version_string = f"{project.version}.{project.build_number}"
        _generate_docs(project_dir, version_string, release_build=release_build)

        # Step 9: assemble adapters.zip
        print("  assembling adapters.zip ...", file=sys.stderr)
        # Vendor and EULA this pak is stamped with (#336), informational.
        for _line in _attribution_report(project):
            print(_line, file=sys.stderr)
        # Render views.zip for the conf/views/ slot inside adapters.zip.
        # NOTE: content/ is no longer written inside adapters.zip (spec A4).
        # Build sm_scope from bundled SM source paths so that view columns
        # using supermetric:"<name>" resolve against adapter-local SMs, not
        # the factory-level content/supermetrics/ tree.  Always a list, empty
        # when no SMs are bundled (issue #270).
        _sdk_sm_scope: List[Path] = [
            sm.source_path for sm in (bundled_supermetrics or []) if sm.source_path is not None
        ]
        _views_zip_bytes: Optional[bytes] = None
        if bundled_views:
            _views_zip_bytes = _build_views_zip_bytes(bundled_views, sm_scope=_sdk_sm_scope)
        adapters_zip_bytes = _assemble_adapters_zip(
            project, project_dir, adapter_jar, lib_jars,
            views_zip_bytes=_views_zip_bytes,
        )
        print(
            f"  adapters.zip: {len(adapters_zip_bytes):,} bytes", file=sys.stderr
        )

        # Step 10+11: generate manifest and write outer .pak
        # Pass owning binding info so content renderers emit the required
        # adapter-namespace fields (spec A1, A2, A3).
        try:
            pak_path = _write_outer_pak(
                project, adapters_zip_bytes, Path(output_dir), project_dir,
                views=bundled_views,
                dashboards=bundled_dashboards,
                views_zip_bytes=_views_zip_bytes,
                owning_adapter_kind=_owning_adapter_kind,
                owning_resource_kind=_owning_resource_kind,
                supermetrics=bundled_supermetrics,
                symptoms=bundled_symptoms,
                alerts=bundled_alerts,
                reports=bundled_reports,
                recommendations=bundled_recommendations,
            )
        except PakContentGateError as exc:
            # Same disposal as the other built-pak gates: a release build's
            # pak is deleted, a dev build's is left for inspection.
            failed = Path(output_dir) / project.pak_filename
            if release_build:
                failed.unlink(missing_ok=True)
                raise PakContentGateError(
                    f"{exc}\n  removed {failed.name} (release build failed the "
                    f"pak content gate).", exc.problems,
                ) from exc
            raise PakContentGateError(
                f"{exc}\n  {failed} left for inspection; it failed the pak "
                f"content gate and must not be installed.", exc.problems,
            ) from exc

    print(f"Built: {pak_path}", file=sys.stderr)

    # Step 11b: stock content ids in the built pak (#345). Belt and braces
    # behind the bundled-content check above: scans every definition the
    # pak actually carries, whatever path put it there.
    _gate_built_pak_stock_ids(pak_path, project, release_build=release_build)

    # Step 12: pak-compare gate (fail-closed, #181).
    _gate_built_pak(
        pak_path,
        release_build=release_build,
        warn_only=pak_compare_warn_only,
    )

    return pak_path


def _gate_built_pak(pak_path: Path, *, release_build: bool,
                    warn_only: bool) -> None:
    """Run the pak-compare gate on a freshly built pak.

    On failure a release build's pak is deleted, so no later CI step (an
    upload glob, a retry) can publish a pak that failed the gate; a dev
    build's pak is left in place for inspection.  Re-raises either way.
    """
    try:
        _run_pak_compare(
            pak_path,
            release_build=release_build,
            warn_only=warn_only,
        )
    except PakCompareGateError:
        if release_build:
            pak_path.unlink(missing_ok=True)
            print(
                f"  pak-compare: removed {pak_path.name} (release build failed the gate).",
                file=sys.stderr,
            )
        else:
            print(
                f"  pak-compare: {pak_path} left for inspection; it failed the "
                "gate and must not be installed.",
                file=sys.stderr,
            )
        raise


def _stock_id_allowlist(project: SdkProjectDef) -> List["_stock_ids.AllowlistEntry"]:
    return _stock_ids.parse_allowlist(
        getattr(project, "stock_id_allowlist", None),
        f"{getattr(project, 'source_path', 'adapter.yaml')}",
    )


def check_stock_ids(
    project: SdkProjectDef, bundled: Tuple[list, ...]
) -> Tuple[List[str], List[str]]:
    """Bundled content must not ship under VCF Operations stock ids (#345).

    ``bundled`` is the tuple ``_load_bundled_content`` returns. Returns
    ``(errors, warnings)``: one error block naming every offending file,
    id, type, stock name and version; a warning per allowlisted hit
    (``stock_id_allowlist`` in adapter.yaml) and per unused allowlist entry.
    Fail closed: an unloadable baseline or a malformed allowlist is an
    error, never a skipped check.
    """
    views, dashboards, sms, symptoms, alerts, reports, recs = bundled
    try:
        baseline = _stock_ids.load_baseline()
    except _stock_ids.StockIdBaselineError as exc:
        return [f"stock-id guard: {exc}"], []
    try:
        allow = _stock_id_allowlist(project)
    except _stock_ids.StockIdAllowlistError as exc:
        return [f"stock-id guard: {exc}"], []
    alert_xml = None
    if symptoms or alerts or recs:
        from vcfcf_alerts.render import render_alert_content_xml
        try:
            alert_xml = render_alert_content_xml(
                symptoms=list(symptoms or []),
                alerts=list(alerts or []),
                recommendations=list(recs or []),
            )
        except ValueError as exc:
            # Duplicate ids or an unrenderable threshold, which
            # check_bundled_content reports; fail closed here too.
            return [f"stock-id guard: alert content did not render, so its ids "
                    f"were not checked: {exc}"], []
    defs = _stock_ids.bundled_definitions(
        views=views or [], dashboards=dashboards or [], supermetrics=sms or [],
        reports=reports or [], symptoms=symptoms or [], alerts=alerts or [],
        recommendations=recs or [], alert_content_xml=alert_xml,
    )
    pak = f"pak {getattr(project, 'name', '')!r}"
    result = _stock_ids.check_definitions(
        defs, baseline=baseline, allowlist=allow, subject=pak,
    )
    errors = [_stock_ids.guard_failure_text(result, pak)] if result.errors else []
    return errors, result.warnings


def _gate_built_pak_stock_ids(pak_path: Path, project: SdkProjectDef, *,
                              release_build: bool) -> None:
    """Scan the built pak for stock-id definitions; raise on any hit (#345).

    Same disposal as the pak-compare gate: a release build's pak is
    deleted, a dev build's is left for inspection and must not be
    installed.
    """
    defs: list = []
    try:
        baseline = _stock_ids.load_baseline()
        allow = _stock_id_allowlist(project)
        unreadable: list = []
        defs = _stock_ids.scan_path(pak_path, unreadable=unreadable)
        if unreadable:
            # Unread is not checked: fail closed, as for no baseline.
            failure = _stock_ids.unreadable_failure_text(unreadable, f"built pak {pak_path.name}")
        else:
            result = _stock_ids.check_definitions(defs, baseline=baseline, allowlist=allow)
            failure = (
                _stock_ids.guard_failure_text(result, f"built pak {pak_path.name}")
                if result.errors else None
            )
    except (_stock_ids.StockIdBaselineError, _stock_ids.StockIdAllowlistError) as exc:
        failure = f"stock-id guard: {exc}"
    if failure is None:
        if defs:
            print(f"  stock-id guard: built pak: {_stock_ids.coverage_text(defs, baseline)}",
                  file=sys.stderr)
        else:
            print("  stock-id guard: built pak carries no content definitions; nothing to check",
                  file=sys.stderr)
        return
    if release_build:
        pak_path.unlink(missing_ok=True)
        failure += f"\n  removed {pak_path.name} (release build failed the stock-id guard)."
    else:
        failure += (
            f"\n  {pak_path} left for inspection; it failed the stock-id guard "
            "and must not be installed."
        )
    raise SdkBuildError(failure)


def _validate_localization_key_contract(views: list, sm_scope: Optional[List[Path]] = None) -> List[str]:
    """Validate that every localizationKey in each view's XML has a matching
    properties-file entry.

    For each view in ``views``:
    1. Generates the content.properties text via _generate_view_content_properties().
    2. Parses the ``view.<uuid>.*`` suffixes from the properties text.
    3. Renders the view XML and extracts every ``localizationKey`` attribute value.
    4. Asserts every XML suffix has a matching properties entry.

    ``sm_scope``: when provided, passed to ``render_views_xml`` so that view
    columns using the ``supermetric:"<name>"`` cross-reference form can be
    resolved to ``Super Metric|sm_<uuid>`` using only the bundled SM YAMLs.
    This is the same scoped-resolution path used at build time (step 10 of
    _build_sdk_pak_inner).  None is an empty scope (issue #270), never the
    factory-level ``content/supermetrics/`` tree: a pak ships only its own
    SMs, so a column naming any other one is an error here too.

    Returns a list of error strings (empty = all OK).

    This guard catches the desc/description class of mismatch (spec/18 Pass 31)
    at validate time, before the pak is built.  The error message names the
    missing key so the operator knows exactly which side to fix.

    Dormant on the Title/Description path since DEF-018: the XML no longer
    emits localizationKey on <Title>/<Description> (render.py's
    _render_view_def_fragment drops it unconditionally), so step 3's XML
    scan finds zero keys there and this guard trips nothing for that class.
    Kept as a trip-wire in case Title/Description localizationKeys are ever
    re-enabled — same rationale as the column-case dormant note at
    render.py:216-224.
    """
    import re as _re

    errors: List[str] = []

    # Lazy import — vcfcf_dashboards may not be installed in all environments.
    try:
        from vcfcf_dashboards.render import render_views_xml
        from vcfcf_supermetrics.loader import sm_id_map as _sm_id_map
    except ImportError:
        # Cannot check without the renderer — skip silently (consistent with
        # how the build path handles missing vcfcf_dashboards).
        return errors
    _sm_map = _sm_id_map(list(sm_scope or []))
    _sm_scope_active = True

    for view in views:
        uuid = view.id

        # --- Step 1 & 2: properties-file suffixes ---
        props_text = _generate_view_content_properties(view)
        prefix = f"view.{uuid}."
        props_suffixes: set = set()
        for line in props_text.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" not in line:
                continue
            key, _, _ = line.partition("=")
            key = key.strip()
            if key.startswith(prefix):
                props_suffixes.add(key[len(prefix):])

        # --- Step 3: localizationKey values from rendered XML ---
        # Pass sm_scope so that view columns using supermetric:"<name>" resolve
        # against bundled SM YAMLs, not the factory-level content/supermetrics/.
        xml_text = render_views_xml([view], sm_map=_sm_map, sm_scope_active=_sm_scope_active)
        xml_suffixes: list = _re.findall(r'localizationKey="([^"]+)"', xml_text)

        # --- Step 4: cross-check ---
        for suffix in xml_suffixes:
            if suffix not in props_suffixes:
                errors.append(
                    f"[localization-key-mismatch] view '{view.name}' (uuid={uuid}): "
                    f"view XML has localizationKey=\"{suffix}\" but "
                    f"content.properties has no entry 'view.{uuid}.{suffix}'. "
                    f"Present suffixes: {sorted(props_suffixes)}. "
                    f"Fix: align the suffix in _generate_view_content_properties() "
                    f"or the localizationKey attribute in render.py."
                )

        # --- Step 5: length guard ---
        # The platform's ViewDef Localization Property `key` attribute has an
        # XSD maxLength=64 (`#AnonType_keyPropertyLocaleLocalizationViewDefViewsContent`).
        # `_attribute_to_localization_key` already caps every key it derives,
        # so this should never trip in practice — it exists as a build-time
        # trip-wire so this defect class (a single over-64 view key aborting
        # the ENTIRE colocated content/reports/ batch — views AND reports —
        # see the 2026-07-10 addendum in
        # knowledge/context/investigations/sdk_pak_content_import_gap.md)
        # can never ship silently again, even if a future code path bypasses
        # the capping helper.
        for suffix in props_suffixes:
            if len(suffix) > LOCALIZATION_KEY_MAX_LEN:
                errors.append(
                    f"[localization-key-too-long] view '{view.name}' (uuid={uuid}): "
                    f"localization key '{suffix}' is {len(suffix)} chars, exceeds "
                    f"the platform's XSD maxLength={LOCALIZATION_KEY_MAX_LEN}. "
                    f"An over-length key aborts this view's unmarshal AND the "
                    f"entire colocated content/reports/ batch (views + reports) "
                    f"on pak install. Fix: _attribute_to_localization_key() must "
                    f"cap every derived key via _cap_localization_key()."
                )

    return errors


def _xml_local_name(tag) -> str:
    """Return *tag* without its ``{namespace}`` prefix (describe.xml is namespaced)."""
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1]


def check_content_naming(
    project: SdkProjectDef, bundled: Tuple[list, ...]
) -> Tuple[List[str], List[str]]:
    """Check bundled content names against adapter.yaml ``content_naming`` (#229).

    ``bundled`` is the tuple ``_load_bundled_content`` returns (views,
    dashboards, supermetrics, symptoms, alerts, reports, recommendations).

    ``factory_prefixed``: every name must start with ``FACTORY_PREFIX``
    (``[VCF CF] ``).
    ``unprefixed``: no name may start with the factory label in either
    spelling (``[VCF CF]`` or the retired ``[VCF Content Factory]``, with or
    without the trailing space, so a near-miss is caught too).

    Returns ``(errors, warnings)``. When adapter.yaml declares the key, each
    mismatch is an error. When the key is absent, the default
    (``factory_prefixed``) is applied but mismatches come back as one
    warning, so a pak that predates the key keeps validating until it
    declares its contract.

    The retired spelling, in a ``factory_prefixed`` pak (transition, see
    knowledge/context/authoring/prefix_migration.md §Pak repos): a pak repo
    migrates at its own pace once a kit with the new prefix is released, so

    - a pak whose prefixed names are all in the retired spelling is accepted,
      with one warning per pak naming the migration command; a later kit
      makes it an error;
    - a pak that mixes the two spellings is an error per retired name, since
      its by-name references would split across them;
    - a pak in the new spelling passes silently.

    Factory content (``content/``) keeps the hard cut: its loaders reject the
    retired spelling outright.
    """
    labels = ("view", "dashboard", "supermetric", "symptom", "alert",
              "report", "recommendation")
    # getattr: test doubles for SdkProjectDef may predate these fields.
    content_naming = getattr(project, "content_naming", CONTENT_NAMING_DEFAULT)
    declared = bool(getattr(project, "content_naming_declared", False))
    unprefixed = content_naming == CONTENT_NAMING_UNPREFIXED
    mismatches: List[str] = []
    legacy: List[str] = []
    current = 0
    for label, objs in zip(labels, bundled):
        for obj in objs or []:
            name = str(getattr(obj, "name", "") or "")
            if unprefixed:
                bad = (name.startswith(FACTORY_PREFIX_LABEL)
                       or has_legacy_prefix(name))
            elif has_legacy_prefix(name):
                legacy.append(f"{label} {name!r}")
                continue
            else:
                bad = not has_factory_prefix(name)
                if not bad:
                    current += 1
            if bad:
                mismatches.append(f"{label} {name!r}")

    errors: List[str] = []
    warnings: List[str] = []
    # A pak entirely in the retired spelling is mid-transition, not broken.
    legacy_pak = bool(legacy) and current == 0
    if legacy and current:
        errors.extend(
            f"content_naming: {content_naming}: bundled {m} carries the retired "
            f"'{LEGACY_FACTORY_PREFIX_LABEL}' prefix while {current} other "
            f"bundled name(s) use '{FACTORY_PREFIX_LABEL}'; a pak uses one "
            f"spelling, or its by-name references split. Run "
            f"`{MIGRATE_COMMAND} <pak dir>` to finish the rename."
            for m in legacy
        )
    elif legacy_pak:
        # Name the pak: validate over many pak clones prints these in a row.
        _kind = getattr(project, "adapter_kind", "") or ""
        _src = getattr(project, "source_path", None)
        _dir = str(Path(_src).parent) if _src else "<pak dir>"
        warnings.append(
            f"content_naming: {content_naming}: pak {_kind or _dir!r}: "
            f"all {len(legacy)} prefixed "
            f"bundled name(s) carry the retired '{LEGACY_FACTORY_PREFIX_LABEL}' "
            f"prefix; factory content now starts with '{FACTORY_PREFIX}'. "
            f"Accepted for now, as a pak mid-transition; a later sdk-buildkit "
            f"makes the retired spelling an error. Run "
            f"`{MIGRATE_COMMAND} {_dir}` to rename the pak's content and "
            f"its references (knowledge/context/authoring/prefix_migration.md)."
        )

    if not mismatches:
        return errors, warnings

    if unprefixed:
        rule = (f"must not carry the '{FACTORY_PREFIX_LABEL}' or "
                f"'{LEGACY_FACTORY_PREFIX_LABEL}' prefix")
    elif legacy_pak:
        rule = (f"must start with '{FACTORY_PREFIX}' (or, until the pak "
                f"migrates, '{LEGACY_FACTORY_PREFIX_LABEL} ')")
    else:
        rule = f"must start with '{FACTORY_PREFIX}'"

    if declared:
        return errors + [
            f"content_naming: {content_naming}: bundled {m} {rule}"
            for m in mismatches
        ], warnings

    sample = ", ".join(mismatches[:3])
    more = f" and {len(mismatches) - 3} more" if len(mismatches) > 3 else ""
    return errors, warnings + [
        f"content_naming not declared in adapter.yaml, so the default "
        f"factory_prefixed applies, and {len(mismatches)} bundled name(s) "
        f"lack the '{FACTORY_PREFIX}' prefix ({sample}{more}). "
        f"Declare 'content_naming: unprefixed' if this pak keeps its upstream "
        f"names, or rename the content. This becomes an error once declared."
    ]


def _validate_describe_symptom_sets(describe_xml: Path) -> List[str]:
    """Reject any composite ``<SymptomSets>`` with fewer than two children.

    VCF Operations rejects the whole describe at pak install with
    ``IllegalArgumentException: A composite symptom set should contain at
    least two Symptom Sets/Composite Symptom Sets``; the pak manager reports
    "Failed to install solution" and the controller rolls back to the prior
    build.  Compliance build 90 shipped ``<SymptomSets operator="or">``
    wrapping one ``<SymptomSet>`` and was rejected for exactly this (factory
    issue #203, lesson ``knowledge/lessons/pak-content-bundling.md``).  A
    single set must sit bare under ``<State>``, which is what the Tier 1
    alert renderer already emits.

    Children counted are ``<SymptomSet>`` and nested ``<SymptomSets>``;
    every ``<SymptomSets>`` at any depth is checked.  Each error names the
    owning AlertDefinition id (or ``<outside AlertDefinition>``).
    """
    errors: List[str] = []
    try:
        root = ET.parse(describe_xml).getroot()
    except (ET.ParseError, OSError) as exc:
        return [f"describe.xml could not be parsed for the SymptomSets check: {exc}"]

    def _walk(elem, alert_id: Optional[str]) -> None:
        name = _xml_local_name(elem.tag)
        if name == "AlertDefinition":
            alert_id = elem.get("id") or elem.get("key") or "<AlertDefinition without id>"
        if name == "SymptomSets":
            children = [
                c for c in elem
                if _xml_local_name(c.tag) in ("SymptomSet", "SymptomSets")
            ]
            if len(children) < 2:
                owner = alert_id or "<outside AlertDefinition>"
                op = elem.get("operator", "")
                errors.append(
                    f"describe.xml: AlertDefinition '{owner}' has a composite "
                    f"<SymptomSets operator=\"{op}\"> with {len(children)} "
                    f"child symptom set(s); VCF Operations requires at least "
                    f"two and rejects the whole describe at install. Put a "
                    f"single <SymptomSet> bare under <State> instead (issue #203)."
                )
        for child in elem:
            _walk(child, alert_id)

    _walk(root, None)
    return errors


# ---------------------------------------------------------------------------
# Bundled symptom / alert checks (shared by validate-sdk and build-sdk)
# ---------------------------------------------------------------------------

def _bundled_src(obj) -> str:
    """Return the YAML path a bundled object came from, or its name."""
    src = getattr(obj, "source_path", None) or getattr(obj, "source_file", None)
    return str(src) if src else f"'{getattr(obj, 'name', '?')}'"


def check_bundled_content_references(symptoms: list, alerts: list,
                                     recommendations: list) -> List[str]:
    """Return an error per alert reference the pak does not bundle.

    Every symptom an alert's symptom sets name must be in
    ``bundled_content.symptoms``; every factory-prefixed (either spelling)
    recommendation it names must be in ``bundled_content.recommendations``
    (other names are built-ins, the same policy as
    ``resolve_alert_recommendations`` in the alerts loader).  validate-sdk,
    build-sdk's pre-compile pass and ``_write_outer_pak`` all call this one
    function, so the two commands cannot drift apart.
    """
    errors: List[str] = []
    # Two bundled definitions under one rendered id (case-insensitive): the
    # pak writes one file per symptom and per alert, so no single render
    # sees them together; the content importer keeps only one (B2).
    from vcfcf_alerts.render import rendered_id_collisions
    errors.extend(rendered_id_collisions(symptoms or [], alerts or [], recommendations or []))
    if not alerts:
        return errors
    # Symptom-set thresholds the pak's alert XML cannot carry (W7).
    for alert in alerts:
        errors.extend(alert.xml_symptom_set_problems())
    from vcfcf_alerts.render import _symptom_id as _compute_symptom_id
    symptom_names = {s.name for s in (symptoms or [])}
    recommendation_names = {r.name for r in (recommendations or [])}
    for alert in alerts:
        sets = (alert.symptom_sets or {}).get("sets") or []
        for s in sets:
            for sym_ref in (s.get("symptoms") or []):
                sym_name = sym_ref.get("name", "")
                if sym_name and sym_name not in symptom_names:
                    # The renderer's slug-form fallback ID, as a hint (the
                    # real ID is SymptomDefinition-<uuid> when the symptom
                    # YAML carries an id: field).
                    expected_id = _compute_symptom_id(alert.adapter_kind, sym_name)
                    errors.append(
                        f"Alert '{alert.name}' ({_bundled_src(alert)}) references "
                        f"symptom '{sym_name}' (SymptomDefinition-<uuid> or "
                        f"fallback '{expected_id}') but that symptom is not "
                        f"listed in bundled_content.symptoms.  Add the symptom "
                        f"YAML path to bundled_content.symptoms in adapter.yaml, "
                        f"or remove the reference from the alert."
                    )
        for rec_ref in (getattr(alert, "recommendations", None) or []):
            rec_name = rec_ref.name if hasattr(rec_ref, "name") else str(rec_ref)
            if (is_factory_name(rec_name)
                    and rec_name not in recommendation_names):
                errors.append(
                    f"Alert '{alert.name}' ({_bundled_src(alert)}) references "
                    f"recommendation '{rec_name}' but that recommendation is "
                    f"not listed in bundled_content.recommendations in "
                    f"adapter.yaml.  Add the recommendation YAML path to "
                    f"bundled_content.recommendations, or remove the reference "
                    f"from the alert."
                )
    return errors


# Key groups the platform adds to resources of every adapter kind, so a
# symptom may name them although no describe.xml declares them.  Evidence:
# the reference corpus and knowledge/context/adapter_describe_cache, where
# the MSSQL management pack's statkeys carry badge|, System Attributes| and
# OnlineCapacityAnalytics| (a non-VMware kind, so platform-generated).
# "Capacity Analytics Generated" is the UI display name of
# OnlineCapacityAnalytics, not a key; it gets its own hint below.
_PLATFORM_METRIC_GROUPS = (
    "badge", "System Attributes", "Super Metric", "OnlineCapacityAnalytics",
)
_PLATFORM_PROPERTY_GROUPS = ("System Properties",)
_PLATFORM_DISPLAY_GROUPS = {"Capacity Analytics Generated": "OnlineCapacityAnalytics"}

_EXPR_ADAPTER_KIND_RE = re.compile(r"adapterkind\s*=\s*([^,}\s]+)", re.IGNORECASE)


def _describe_attribute_index(describe_xml: Path) -> dict:
    """Index describe.xml for the bundled symptom checks.

    Returns ``{"adapter_kind": str, "kinds": {resource_kind: {key: "metric" |
    "property"}}, "foreign_adapter_kinds": set}``.  A key is the
    ``|``-joined ResourceGroup path plus the ResourceAttribute key, the same
    form a symptom condition names; ComputedMetric keys count as metrics.
    ``foreign_adapter_kinds`` holds every other adapter kind describe.xml
    names (an ``adapterKind`` attribute, e.g. a stitched SymptomDefinition on
    VMWARE HostSystem, or ``adapterkind=`` in a ComputedMetric expression).

    Raises ET.ParseError / OSError when the file cannot be read.
    """
    root = ET.parse(describe_xml).getroot()
    own = root.get("key", "")
    kinds: Dict[str, Dict[str, str]] = {}
    foreign: set = set()

    def _walk_attrs(elem, prefix: str, out: Dict[str, str]) -> None:
        for child in elem:
            name = _xml_local_name(child.tag)
            if name == "ResourceGroup":
                gkey = child.get("key", "")
                _walk_attrs(child, f"{prefix}{gkey}|" if gkey else prefix, out)
            elif name == "ResourceAttribute":
                akey = child.get("key", "")
                if akey:
                    is_prop = child.get("isProperty", "false").lower() == "true"
                    out[prefix + akey] = "property" if is_prop else "metric"
            elif name == "ComputedMetrics":
                for cm in child:
                    if _xml_local_name(cm.tag) == "ComputedMetric" and cm.get("key"):
                        out.setdefault(prefix + cm.get("key"), "metric")

    for elem in root.iter():
        name = _xml_local_name(elem.tag)
        if name == "ResourceKind" and elem.get("key"):
            attrs: Dict[str, str] = {}
            _walk_attrs(elem, "", attrs)
            kinds[elem.get("key")] = attrs
        ak = elem.get("adapterKind")
        if ak and ak != own:
            foreign.add(ak)
        expr = elem.get("expression")
        if expr:
            for m in _EXPR_ADAPTER_KIND_RE.finditer(expr):
                if m.group(1) != own:
                    foreign.add(m.group(1))
    return {"adapter_kind": own, "kinds": kinds, "foreign_adapter_kinds": foreign}


def _strip_instance_names(key: str) -> str:
    """``Group:inst|attr`` -> ``Group|attr`` (instanced metric keys)."""
    parts = key.split("|")
    return "|".join([p.split(":", 1)[0] for p in parts[:-1]] + parts[-1:])


def check_bundled_content_against_describe(
    project: SdkProjectDef,
    symptoms: list,
    alerts: list,
    describe_xml: Path,
) -> List[str]:
    """Check bundled symptoms and alerts against the pak's describe.xml.

    Each bundled symptom on this pak's adapter kind must name a resource kind
    describe.xml declares, a condition key declared on that resource kind,
    and a condition type that matches the declaration (``metric_static`` /
    ``metric_dynamic`` on a metric, ``property`` on an ``isProperty="true"``
    attribute).  Each bundled alert on this pak's adapter kind must name a
    declared resource kind, and every symptom in a ``defined_on: SELF`` set
    must sit on the alert's own adapter and resource kind.  PARENT, CHILD,
    DESCENDANT and ANCESTOR sets evaluate a related object, whose kind is a
    runtime relationship describe.xml does not declare, so those symptoms are
    checked only on their own.

    Foreign-kind content: a symptom or alert on another adapter kind (e.g.
    VMWARE HostSystem, where the pak pushes metrics onto vSphere objects, or
    a built-in VMWARE metric the pak's alert watches) is accepted when this
    pak names that kind: in adapter.yaml ``content_foreign_adapter_kinds``
    (the explicit opt-in), in describe.xml, or as a ``cross_mp_edges``
    ``foreign_adapter_kind``.  Its keys live in the other adapter's
    describe, which this pak does not carry, so they are not checked.  Any
    other adapter kind is an error (almost always a typo).

    Returns a list of error strings (empty = clean).
    """
    errors: List[str] = []
    if not symptoms and not alerts:
        return errors
    try:
        index = _describe_attribute_index(describe_xml)
    except (ET.ParseError, OSError) as exc:
        return [f"describe.xml could not be parsed for the bundled symptom check: {exc}"]

    own = project.adapter_kind
    kinds = index["kinds"]
    foreign = set(index["foreign_adapter_kinds"])
    for edge in (getattr(project, "cross_mp_edges", None) or []):
        if edge.foreign_adapter_kind:
            foreign.add(edge.foreign_adapter_kind)
    foreign.update(getattr(project, "content_foreign_adapter_kinds", None) or [])
    foreign.discard(own)

    def _adapter_kind_error(what: str, obj) -> Optional[str]:
        ak = obj.adapter_kind
        if ak == own or ak in foreign:
            return None
        known = f"; foreign kinds it names: {', '.join(sorted(foreign))}" if foreign else ""
        return (
            f"{what} '{obj.name}' ({_bundled_src(obj)}): adapter_kind '{ak}' is "
            f"not this pak's adapter kind '{own}'{known}.  If the content "
            f"really targets {ak} objects, list it in adapter.yaml: "
            f"content_foreign_adapter_kinds: [{ak}].  Otherwise fix the "
            f"adapter_kind."
        )

    def _resource_kind_error(what: str, obj) -> Optional[str]:
        if obj.resource_kind in kinds:
            return None
        return (
            f"{what} '{obj.name}' ({_bundled_src(obj)}): resource_kind "
            f"'{obj.resource_kind}' is not a ResourceKind in describe.xml "
            f"(adapter kind '{own}'; declared: {', '.join(sorted(kinds)) or 'none'})."
        )

    for sym in (symptoms or []):
        err = _adapter_kind_error("Symptom", sym)
        if err:
            errors.append(err)
            continue
        if sym.adapter_kind != own:
            continue  # stitched onto a foreign kind; keys not declared here
        err = _resource_kind_error("Symptom", sym)
        if err:
            errors.append(err)
            continue
        cond = sym.condition or {}
        ctype = cond.get("type", "")
        key = str(cond.get("key", "") or "")
        want = "property" if ctype == "property" else "metric"
        lookup = _strip_instance_names(key)
        declared = kinds[sym.resource_kind]
        have = declared.get(lookup)
        platform = False
        if have is None:
            group = lookup.split("|", 1)[0] if "|" in lookup else ""
            if group in _PLATFORM_METRIC_GROUPS:
                have, platform = "metric", True
            elif group in _PLATFORM_PROPERTY_GROUPS:
                have, platform = "property", True
        if have is None:
            elsewhere = sorted(rk for rk, attrs in kinds.items() if lookup in attrs)
            if elsewhere:
                hint = (
                    f" It is declared on {', '.join(elsewhere)}; set resource_kind "
                    f"to the kind that carries it."
                )
            elif group in _PLATFORM_DISPLAY_GROUPS:
                hint = (
                    f" '{group}' is the display name; the key group is "
                    f"'{_PLATFORM_DISPLAY_GROUPS[group]}'."
                )
            else:
                hint = (
                    f" Platform key groups accepted without a declaration: "
                    f"{', '.join(_PLATFORM_METRIC_GROUPS)} (metrics), "
                    f"{', '.join(_PLATFORM_PROPERTY_GROUPS)} (properties)."
                )
            errors.append(
                f"Symptom '{sym.name}' ({_bundled_src(sym)}): condition key "
                f"'{key}' is not declared on resource kind '{sym.resource_kind}' "
                f"in describe.xml.{hint}"
            )
            continue
        if have != want:
            errors.append(
                f"Symptom '{sym.name}' ({_bundled_src(sym)}): condition type "
                f"'{ctype}' needs a {want}, but key '{key}' on resource kind "
                + (f"'{sym.resource_kind}' is a platform {have} ('{group}' group)"
                   if platform else
                   f"'{sym.resource_kind}' is declared in describe.xml as a {have}"
                   + (" (isProperty=\"true\")" if have == "property"
                      else " (no isProperty=\"true\")"))
                + ("; use type: property." if have == "property"
                   else "; use type: metric_static or metric_dynamic.")
            )

    symptom_by_name = {s.name: s for s in (symptoms or [])}
    for alert in (alerts or []):
        err = _adapter_kind_error("Alert", alert)
        if err:
            errors.append(err)
        elif alert.adapter_kind == own:
            err = _resource_kind_error("Alert", alert)
            if err:
                errors.append(err)
        sets = (alert.symptom_sets or {}).get("sets") or []
        for i, s in enumerate(sets):
            if (s.get("defined_on") or "SELF").upper() != "SELF":
                continue
            for sym_ref in (s.get("symptoms") or []):
                sym = symptom_by_name.get(sym_ref.get("name", ""))
                if sym is None:
                    continue  # unbundled: check_bundled_content_references reports it
                if (sym.adapter_kind, sym.resource_kind) != (alert.adapter_kind, alert.resource_kind):
                    errors.append(
                        f"Alert '{alert.name}' ({_bundled_src(alert)}): "
                        f"symptom_sets.sets[{i}] is defined_on SELF, so symptom "
                        f"'{sym.name}' must be on the alert's kind "
                        f"{alert.adapter_kind}/{alert.resource_kind}, but it is on "
                        f"{sym.adapter_kind}/{sym.resource_kind}.  Move the "
                        f"symptom to the alert's resource kind, or use "
                        f"defined_on PARENT/CHILD/DESCENDANT/ANCESTOR if it "
                        f"evaluates a related object."
                    )
    return errors


def apply_bundled_section_fallback(dashboards, sections: str = "auto"):
    """``(dashboards, notes)``: the bundled dashboards as this pak ships them.

    The pak's floor is the oldest supported line (``_oldest_supported_line``,
    RULE-019), the same target ``check_bundled_version_floors`` gates. A
    dashboard that sets ``section_fallback: omit`` ships without its Section
    widgets while that line is below the Section floor
    (``widget_versions.section_ship_floor``, 9.1.1) and with them once the
    line rises to it; ``sections`` (``--sections``) forces either variant.
    A dashboard without the key is never changed: below the floor the
    version gate fails it. One note per omission (and per ``--sections
    ship`` dashboard kept below the floor); the caller prints them.
    """
    from vcfcf_dashboards.loader import apply_section_fallback
    return apply_section_fallback(dashboards or [], _oldest_supported_line(), sections)


def apply_bundled_report_fallback(reports):
    """``(reports, notes)``: the bundled reports as this pak ships them.

    The same target as ``apply_bundled_section_fallback``: the oldest
    supported line (RULE-019). A report that lists a feature in
    ``feature_fallback`` (``feature_fallback: {font_color: omit}``) ships
    without it while that line is below the feature's floor
    (``reports.loader.REPORT_FEATURE_MIN_OPS_VERSION``; font_color 9.0.2)
    and with it once the line rises to it. A report without the key is never
    changed: below the floor ``check_bundled_version_floors`` fails it. One
    note per omission (report, element, reason); the caller prints them.
    Methods only, no import: the kit's report loader is a renamed copy.
    """
    out, notes = [], []
    oldest = _oldest_supported_line()
    for r in reports or []:
        variant, n = r.feature_fallback_variant(oldest)
        out.append(variant)
        notes.extend(n)
    return out, notes


def check_bundled_version_floors(bundled: tuple, sections: str = "auto") -> List[str]:
    """Bundled content the oldest supported platform line may not import.

    A Tier 2 pak targets every line in _SDK_COMPAT_LINES (RULE-019), so a
    dashboard widget type above the oldest line's floor (issue #199), or an
    ``omit:`` entry whose key no export at or below that line shows absent
    (dashboards, reports, symptoms; alerts have no ``omit:``; W3 of the
    2026-11-12 fidelity review), or a report feature above its floor
    (CoverPage ``font_color``, 9.0.2; ``REPORT_FEATURE_MIN_OPS_VERSION``) on
    a report that does not list it in ``feature_fallback``, is an error. ``build-sdk`` fails on it;
    ``validate-sdk`` reports it under its own label. ``bundled`` is the
    tuple ``_load_bundled_content`` returns, after
    ``apply_bundled_section_fallback`` and ``apply_bundled_report_fallback``. ``sections="ship"`` (``build-sdk
    --sections ship``, a dev build) leaves Section out of the widget-type
    check; ``apply_bundled_section_fallback`` names each such dashboard.
    """
    _views, dashboards, _sms, symptoms, _alerts, reports, _recs = bundled
    oldest = _oldest_supported_line()
    tail = (f" Tier 2 paks support VCF Operations {oldest} and later (RULE-019); "
            f"remove it or move it to content that targets newer builds only.")
    ignore = ("Section",) if sections == "ship" else ()
    errors: List[str] = []
    for d in dashboards or []:
        src = getattr(d, "source_path", None) or d.name
        widget_problems = d.widget_version_problems(oldest, ignore_types=ignore)
        if widget_problems:
            hint = ""
            if any(w.type == "Section" for w in d.widgets) and "Section" not in ignore:
                hint = (" To ship this dashboard without its Section rows where the "
                        "oldest line cannot import them (and with them once it can), "
                        "set section_fallback: omit on the dashboard.")
            errors.append(
                f"bundled_content.dashboards: {src}: dashboard {d.name!r}: "
                + " ".join(widget_problems) + tail + hint
            )
        for problem in d.omit_version_problems(oldest):
            errors.append(f"bundled_content.dashboards: {problem}" + tail)
    for r in reports or []:
        for problem in r.omit_version_problems(oldest):
            errors.append(f"bundled_content.reports: {problem}." + tail)
        for feature, problem in r.feature_version_entries(oldest):
            errors.append(
                f"bundled_content.reports: {problem}." + tail
                + " To ship this report without the element where the oldest line refuses it "
                f"(and with it once that line is retired), set feature_fallback: "
                f"{{{feature}: omit}} on the report."
            )
    for sym in symptoms or []:
        for problem in sym.omit_version_problems(oldest):
            errors.append(f"bundled_content.symptoms: {problem}." + tail)
    return errors


def bundled_reference_warnings(bundled: tuple) -> List[str]:
    """Warnings for bundled reports and dashboards that reference a view or
    dashboard by raw id: not a known stock id, or a stock id absent on a
    supported line (``guard.reference_warnings``; W5 of the 2026-11-12
    fidelity review). Never an error: the id may be another pak's object."""
    views, dashboards, _sms, _syms, _alerts, reports, _recs = bundled
    refs: list = []
    own_view_ids = [getattr(v, "id", "") for v in views or []]
    for d in dashboards or []:
        refs.extend(d.external_view_references(own_view_ids))
    for r in reports or []:
        refs.extend(r.external_references())
    if not refs:
        return []
    try:
        baseline = _stock_ids.load_baseline()
    except _stock_ids.StockIdBaselineError as exc:
        return [f"raw-id references not checked: {exc}"]
    return _stock_ids.reference_warnings(
        refs, baseline, [line.key for line in _SDK_COMPAT_LINES]
    )


def check_bundled_content(project: SdkProjectDef, bundled: tuple,
                          describe_xml: Path) -> List[str]:
    """Run every bundled symptom/alert/recommendation check; return errors.

    ``bundled`` is the tuple ``_load_bundled_content`` returns.  The one
    entry point validate-sdk and build-sdk share.
    """
    _views, _dash, _sms, symptoms, alerts, _reports, recommendations = bundled
    errors = check_bundled_content_references(symptoms, alerts, recommendations)
    if describe_xml.is_file():
        errors.extend(check_bundled_content_against_describe(
            project, symptoms, alerts, describe_xml,
        ))
    return errors


def _dry_render_content_problems(project: SdkProjectDef, project_dir: Path,
                                 bundled: tuple) -> List[str]:
    """The pak content gate's problems for ``bundled``, without a build.

    Writes the pak's content/ tree to a temporary pak (no adapters.zip, no
    compile) with the same ``_write_outer_pak`` build-sdk uses, so
    validate-sdk sees what build-sdk would ship. Its per-file progress lines
    (``  bundled content: content/...``, ``  content/files/...``) are not
    printed; every other line it writes (warnings) is, after the render.
    Other render errors propagate (validate-sdk reports them).
    """
    views, dashboards, sms, symptoms, alerts, reports, recs = bundled
    if not any((views, dashboards, sms, symptoms, alerts, reports, recs)):
        return []
    owning_rk = None
    describe_xml = project_dir / "describe.xml"
    captured = io.StringIO()
    problems: List[str] = []
    try:
        with tempfile.TemporaryDirectory(prefix="vcfcf-content-gate-") as tmp, \
                contextlib.redirect_stderr(captured):
            if describe_xml.is_file():
                owning_rk = _find_world_resource_kind(describe_xml)
            try:
                _write_outer_pak(
                    project, b"", Path(tmp), project_dir,
                    views=views, dashboards=dashboards,
                    owning_adapter_kind=project.adapter_kind,
                    owning_resource_kind=owning_rk,
                    supermetrics=sms, symptoms=symptoms, alerts=alerts,
                    reports=reports, recommendations=recs,
                )
            except PakContentGateError as exc:
                problems = [f"pak content: {p}" for p in exc.problems]
    finally:
        for line in captured.getvalue().splitlines():
            if line.startswith(("  bundled content: content/", "  content/files/")):
                continue
            print(line, file=sys.stderr)
    return problems


def validate_sdk_project(project_dir: Path) -> List[str]:
    """Validate a Tier 2 adapter project without building.

    Returns a list of error strings (empty = valid).
    """
    errors: List[str] = []
    project_dir = Path(project_dir).resolve()

    adapter_yaml = project_dir / "adapter.yaml"
    if not adapter_yaml.is_file():
        errors.append(f"adapter.yaml not found in {project_dir}")
        return errors

    try:
        project = load_sdk_project(adapter_yaml)
    except (SdkProjectError, Exception) as exc:
        errors.append(f"adapter.yaml validation error: {exc}")
        return errors

    # Check required files
    describe_xml = project_dir / "describe.xml"
    if not describe_xml.is_file():
        errors.append(f"describe.xml not found in {project_dir}")
    else:
        errors.extend(_validate_describe_symptom_sets(describe_xml))

    for _w in check_source_logging_properties(project_dir):
        print(f"  validate-sdk: warning: {_w}", file=sys.stderr)

    src_dir = project_dir / "src"
    if not src_dir.is_dir():
        errors.append(f"src/ directory not found in {project_dir}")
    else:
        sources = list(src_dir.rglob("*.java"))
        if not sources:
            errors.append(f"No .java files found under {src_dir}")

    # --- localizationKey / properties-key contract check (spec/18 Pass 31) ---
    # For every bundled view, assert that every localizationKey in the rendered
    # XML has a matching entry in content.properties.  Mismatches cause
    # "ERROR: Localization for key <suffix> is absent" at pak install time and
    # abort the entire content tree (killing dashboard import too).
    try:
        _raw_adapter_yaml = {}
        if _YAML_AVAILABLE:
            _raw_adapter_yaml = _yaml.safe_load(adapter_yaml.read_text(encoding="utf-8")) or {}
        _bundled = _load_bundled_content(_raw_adapter_yaml, project_dir, project_dir)
        bundled_views, _bdc_dash, _bdc_sms, _bdc_syms, _bdc_alerts, _bdc_reports, _bdc_recs = _bundled
        # section_fallback: the dashboards as build-sdk (auto) would ship them.
        _bdc_dash, _section_notes = apply_bundled_section_fallback(_bdc_dash)
        for _n in _section_notes:
            print(f"  validate-sdk: {_n}", file=sys.stderr)
        # feature_fallback: the reports as build-sdk would ship them.
        _bdc_reports, _feature_notes = apply_bundled_report_fallback(_bdc_reports)
        for _n in _feature_notes:
            print(f"  validate-sdk: {_n}", file=sys.stderr)
        _bundled = (bundled_views, _bdc_dash, _bdc_sms, _bdc_syms, _bdc_alerts,
                    _bdc_reports, _bdc_recs)
        # Naming contract (#229): adapter.yaml content_naming.
        _naming_errors, _naming_warnings = check_content_naming(project, _bundled)
        errors.extend(_naming_errors)
        for _w in _naming_warnings:
            print(f"  validate-sdk: warning: {_w}", file=sys.stderr)
        # Bundled symptom/alert/recommendation references and describe.xml
        # conformance: the same check build-sdk runs.
        errors.extend(check_bundled_content(project, _bundled, describe_xml))
        # Stock content ids (#345): an error, the same check build-sdk runs.
        _stock_errors, _stock_warnings = check_stock_ids(project, _bundled)
        errors.extend(_stock_errors)
        for _w in _stock_warnings:
            print(f"  validate-sdk: warning: {_w}", file=sys.stderr)
        # Version floors (issue #199 widget types, W3 omit: entries): their
        # own label, beside the checks above, never masking them (W8).
        errors.extend(f"version floor: {e}" for e in check_bundled_version_floors(_bundled))
        for _w in bundled_reference_warnings(_bundled):
            print(f"  validate-sdk: warning: {_w}", file=sys.stderr)
        if bundled_views:
            # Build sm_scope from bundled SM source paths so that view columns
            # using supermetric:"<name>" resolve against adapter-local SMs, not
            # the factory-level content/supermetrics/ tree.  Always a list,
            # empty when no SMs are bundled (issue #270).
            _val_sm_scope: List[Path] = [
                sm.source_path for sm in (_bdc_sms or []) if sm.source_path is not None
            ]
            loc_errors = _validate_localization_key_contract(bundled_views, sm_scope=_val_sm_scope)
            errors.extend(loc_errors)
        # Pak content gate without a build (2026-11-14): render the content/
        # tree exactly as build-sdk writes it (no adapter, no compile) and
        # read it back the way the pak installer does.
        errors.extend(_dry_render_content_problems(project, project_dir, _bundled))
    except SdkBuildError as exc:
        # bundled_content path errors (missing files, bad YAML) surface here —
        # report them but don't abort the rest of validation.
        errors.append(f"bundled_content load error during localization check: {exc}")
    except Exception as exc:
        # Catch-all so a renderer bug doesn't mask real project errors.
        errors.append(f"localization-key check failed unexpectedly: {exc}")

    # Attempt compilation check if JDK is available
    javac = shutil.which("javac")
    # The Broadcom SDK jar cannot be redistributed (adapter_runtime/ jars are
    # gitignored), so public CI checkouts have javac but no jar — the compile
    # check is structurally impossible there, same as a missing JDK. Skip it;
    # build-sdk still hard-fails without the jar. An explicitly set (but bogus)
    # VCFCF_SDK_JAR is a user error and still surfaces as a compile-check error.
    _sdk_jar_present = bool(os.environ.get("VCFCF_SDK_JAR", "").strip()) or bool(
        _runtime_sdk_jar_candidates()
    )
    if _sdk_jar_present:
        # Known SDK jars (#343): a warning here, an error only when the run
        # is a release one (--require-sdk-compat / VCFCF_SDK_COMPAT_REQUIRED=1).
        try:
            _check_run_sdk_jars("validate-sdk")
        except SdkJarRejected as exc:
            errors.append(str(exc))
    # SDK classes in a project lib/ jar (#350): the same split, and it needs
    # no SDK jar or JDK to check.
    try:
        _check_project_lib_jars("validate-sdk", project_dir)
    except SdkJarRejected as exc:
        errors.append(str(exc))
    if javac and _sdk_jar_present and not errors:
        try:
            _ensure_framework_jar()
            classpath = _build_classpath(project_dir)
            _require_javac_reads_jar(javac, _primary_compile_jar())
            sources = _find_sources(project_dir)
            with tempfile.TemporaryDirectory(prefix="vcfcf-validate-") as tmpdir:
                _compile(javac, classpath, sources, Path(tmpdir) / "classes")
        except SdkBuildError as exc:
            errors.append(f"compile check failed: {exc}")
        else:
            # Compatibility legs (issues #211, #252), same rules as build-sdk.
            try:
                compat_sources, compat_jars = _adapter_compat_inputs(project_dir, sources)
                _sdk_compat_check(compat_sources, compat_jars, "framework + adapter source")
            except SdkBuildError as exc:
                errors.append(str(exc))
    elif not javac:
        print(
            "  validate-sdk: javac not on PATH — skipping compile check",
            file=sys.stderr,
        )
    elif not _sdk_jar_present:
        print(
            "  validate-sdk: vrops-adapters-sdk-*.jar not in adapter_runtime/ "
            "and VCFCF_SDK_JAR not set — skipping compile check",
            file=sys.stderr,
        )
    if not javac or not _sdk_jar_present:
        # The compat pass rides on the primary check. Required: that is an
        # error. Otherwise, with javac missing, print the skip box; with no
        # SDK jar (the public CI runner's normal state) keep main's single
        # "skipping compile check" notice above and add nothing.
        if _compat_required() or not javac:
            try:
                _compat_skip(
                    "framework + adapter source",
                    "the primary compile check was skipped (javac or the "
                    "primary SDK jar is missing)",
                )
            except SdkBuildError as exc:
                errors.append(str(exc))

    return errors


def scaffold_sdk_project(name: str, output_base: Path) -> Path:
    """Generate an empty Tier 2 adapter project skeleton.

    Args:
        name:         human-friendly adapter name (e.g. "My Custom Monitor")
        output_base:  base directory; project created at output_base/<slug>/

    Returns:
        Path to the created project directory.
    """
    # Derive adapter_kind slug from name
    slug = name.lower().replace(" ", "_").replace("-", "_")
    slug = "".join(c for c in slug if c.isalnum() or c == "_")
    if not slug or not slug[0].isalpha():
        slug = "vcfcf_" + slug

    project_dir = output_base / slug
    if project_dir.exists():
        raise SdkBuildError(f"Project directory already exists: {project_dir}")

    # Same derivation load_sdk_project uses for the default entry_class, so
    # the scaffolded file matches the class the loader expects. It removes
    # the vcfcf_ prefix exactly once (not lstrip, which ate "cert_demo" into
    # "ErtDemo") and keeps it when the rest starts with a digit (#186).
    class_name = adapter_class_name(slug)
    package = f"com.vcfcf.adapters.{slug}"
    package_path = package.replace(".", "/")

    src_dir = project_dir / "src" / package_path
    src_dir.mkdir(parents=True)
    (project_dir / "resources").mkdir()
    (project_dir / "lib").mkdir()

    # adapter.yaml
    (project_dir / "adapter.yaml").write_text(
        f'name: "{name}"\n'
        f'version: "1.0.0"\n'
        f'build_number: 1\n'
        f'adapter_kind: "{slug}"\n'
        f'tier: 2\n'
        f'description: "TODO: describe this adapter"\n',
        encoding="utf-8",
    )

    # Skeleton adapter class (framework v2: VcfCfAdapter + com.vcfcf.adapter.spi).
    # Ships the TLS conventions every framework adapter follows: the
    # allowInsecure pulldown read with isAllowInsecure(rc), platformSsl(this)
    # otherwise, and a certificateCheckUrls override so Validate Connection
    # offers VCF Operations' "Review and accept certificate" dialog.
    (src_dir / f"{class_name}.java").write_text(
        f"package {package};\n\n"
        f"import com.vcfcf.adapter.VcfCfAdapter;\n"
        f"import com.vcfcf.adapter.spi.VcfCfCollector;\n"
        f"import com.vcfcf.adapter.spi.VcfCfTester;\n"
        f"import com.integrien.alive.common.adapter3.ResourceStatus;\n"
        f"import com.integrien.alive.common.adapter3.config.ResourceConfig;\n\n"
        f"import java.util.List;\n\n"
        f"// TODO: replace Object with your typed config POJO\n"
        f"public final class {class_name} extends VcfCfAdapter<Object> {{\n\n"
        f"\t/** Must equal the AdapterKind key in describe.xml. */\n"
        f"\tprivate static final String ADAPTER_KIND = \"{slug}\";\n\n"
        f"\t/** No-arg constructor: controller-side describe (bare instantiation). */\n"
        f"\tpublic {class_name}() {{\n"
        f"\t\tsuper(ADAPTER_KIND);\n"
        f"\t}}\n\n"
        f"\t/** Two-arg constructor: used by the collector at instance startup. */\n"
        f"\tpublic {class_name}(String adapterDir, Integer adapterInstanceId) {{\n"
        f"\t\tsuper(ADAPTER_KIND, adapterDir, adapterInstanceId);\n"
        f"\t}}\n\n"
        f"\t@Override\n"
        f"\tprotected void configureAdapter(ResourceStatus status, ResourceConfig rc) {{\n"
        f"\t\t// TODO: read identifiers (getIdentifier) and credentials\n"
        f"\t\t// (getCredentialField) from rc, build this.config and this.httpClient.\n"
        f"\t\t// TLS: isAllowInsecure(rc) ? builder.allowInsecure(true)\n"
        f"\t\t//                            : builder.platformSsl(this)\n"
        f"\t}}\n\n"
        f"\t/**\n"
        f"\t * Endpoint(s) VCF Operations reviews on Validate Connection. Called on an\n"
        f"\t * UNSAVED config: read everything from rc, never from instance fields.\n"
        f"\t * Must match the host and port the client dials with platformSsl(this).\n"
        f"\t */\n"
        f"\t@Override\n"
        f"\tprotected List<String> certificateCheckUrls(ResourceConfig rc) {{\n"
        f"\t\tString host = getIdentifier(rc, \"host\");\n"
        f"\t\tif (host == null || host.isBlank() || isAllowInsecure(rc)) {{\n"
        f"\t\t\treturn List.of();\n"
        f"\t\t}}\n"
        f"\t\tString port = getIdentifier(rc, \"port\");\n"
        f"\t\treturn List.of(\"https://\" + host.trim() + \":\"\n"
        f"\t\t\t\t+ (port == null || port.isBlank() ? \"443\" : port.trim()));\n"
        f"\t}}\n\n"
        f"\t@Override\n"
        f"\t@SuppressWarnings(\"rawtypes\")\n"
        f"\tprotected VcfCfTester getTester() {{\n"
        f"\t\t// TODO: validate connectivity; throw to fail Test Connection. Build the\n"
        f"\t\t// client from param.getAdapterConfig() (the unsaved config), not this.config.\n"
        f"\t\treturn (cfg, http, param) -> {{ }};\n"
        f"\t}}\n\n"
        f"\t@Override\n"
        f"\t@SuppressWarnings(\"rawtypes\")\n"
        f"\tprotected VcfCfCollector getCollector() {{\n"
        f"\t\t// TODO: return the collector; null marks every resource NO_DATA_RECEIVING.\n"
        f"\t\treturn null;\n"
        f"\t}}\n"
        f"}}\n",
        encoding="utf-8",
    )

    # Skeleton describe.xml. allowInsecure is a pulldown (enum="true"); the
    # framework parses stored values with parseAllowInsecure ("true" only).
    (project_dir / "describe.xml").write_text(
        f'<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<AdapterKind xmlns="http://schemas.vmware.com/vcops/schema"\n'
        f'             xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"\n'
        f'             key="{slug}"\n'
        f'             nameKey="1"\n'
        f'             version="1"\n'
        f'             xsi:schemaLocation="http://schemas.vmware.com/vcops/schema describeSchema.xsd">\n\n'
        f'\t<ResourceKinds>\n'
        f'\t\t<!-- TODO: add credentialKind and data resource kinds -->\n'
        f'\t\t<ResourceKind key="{slug}" nameKey="2" type="7" monitoringInterval="5">\n'
        f'\t\t\t<ResourceIdentifier key="host" nameKey="3" type="string"\n'
        f'\t\t\t                    required="true" dispOrder="1"/>\n'
        f'\t\t\t<ResourceIdentifier key="port" nameKey="4" type="string"\n'
        f'\t\t\t                    required="false" dispOrder="2" default="443"/>\n'
        f'\t\t\t<ResourceIdentifier key="allowInsecure" nameKey="5" type="string"\n'
        f'\t\t\t                    required="false" dispOrder="3" default="false"\n'
        f'\t\t\t                    enum="true">\n'
        f'\t\t\t\t<enum value="false" displayOrder="1"/>\n'
        f'\t\t\t\t<enum value="true" displayOrder="2"/>\n'
        f'\t\t\t</ResourceIdentifier>\n'
        f'\t\t</ResourceKind>\n'
        f'\t</ResourceKinds>\n\n'
        f'\t<LicenseConfig enabled="false"/>\n'
        f'</AdapterKind>\n',
        encoding="utf-8",
    )

    # resources.properties
    (project_dir / "resources" / "resources.properties").write_text(
        f"# resources.properties: i18n strings for {name}\n"
        f"1={name}\n"
        f"2={name} Adapter Instance\n"
        f"3=Host\n"
        f"4=Port\n"
        f"5=Allow Insecure SSL\n",
        encoding="utf-8",
    )

    print(f"Scaffolded: {project_dir}", file=sys.stderr)
    print(f"  Adapter class: {src_dir / (class_name + '.java')}", file=sys.stderr)
    print(f"  Next steps:", file=sys.stderr)
    print(f"    1. Edit src/{package_path}/{class_name}.java", file=sys.stderr)
    print(f"    2. Edit describe.xml", file=sys.stderr)
    print(f"    3. python3 -m vcfcf_managementpacks build-sdk {project_dir}", file=sys.stderr)

    return project_dir
