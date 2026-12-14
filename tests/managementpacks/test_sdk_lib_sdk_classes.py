"""SDK classes in a pak project's lib/ jar (issue #350).

Every project lib/*.jar joins the primary compile classpath, every compat
leg and the pak, so a jar carrying ``com/integrien/alive/common/adapter3/``
classes (an SDK jar, renamed or not) bypassed the #343 known-jar rule. A
release build now refuses it; a hand build and validate-sdk warn and go on.
Stub jars only.
"""
from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from vcfcf_managementpacks import sdk_builder
from vcfcf_managementpacks.sdk_builder import SdkBuildError, SdkJarRejected

_ENV = (
    "VCFCF_SDK_COMPAT_JAR", "VCFCF_SDK_COMPAT_JARS", "VCFCF_SDK_COMPAT_JAVAC",
    "VCFCF_SDK_COMPAT_REQUIRED", "VCFCF_SDK_COMPAT_LEGS", "VCFCF_SDK_JAR",
    "VCFCF_RELEASE_BUILD", "GITHUB_ACTIONS",
)
_RELEASE_SWITCHES = [("VCFCF_RELEASE_BUILD", "1"), ("VCFCF_SDK_COMPAT_REQUIRED", "1")]
_ZIP_EPOCH = (1980, 1, 1, 0, 0, 0)
_SDK_CLASS = "com/integrien/alive/common/adapter3/AdapterBase.class"


def _jar(path: Path, *entries: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(zipfile.ZipInfo("META-INF/MANIFEST.MF", _ZIP_EPOCH), "Manifest-Version: 1.0\n")
        for e in entries:
            zf.writestr(zipfile.ZipInfo(e, _ZIP_EPOCH), b"\xca\xfe\xba\xbe")
    return path


@pytest.fixture()
def project(tmp_path, monkeypatch, capsys):
    runtime_dir = tmp_path / "adapter_runtime"
    runtime_dir.mkdir()
    monkeypatch.setattr(sdk_builder, "_ADAPTER_RUNTIME_DIR", runtime_dir)
    monkeypatch.setattr(sdk_builder, "_ADAPTER_FRAMEWORK_SRC_DIR", tmp_path / "fwsrc")
    monkeypatch.setattr(sdk_builder, "_FORMER_NAMES_NOTED", set())
    for name in _ENV:
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    proj = sdk_builder.scaffold_sdk_project("Lib Sdk Classes", tmp_path)
    capsys.readouterr()
    calls = []
    # The #343 primary-jar rule is not under test: treat every SDK jar as known.
    monkeypatch.setattr(sdk_builder, "_check_run_sdk_jars", lambda *a, **k: [])
    monkeypatch.setattr(sdk_builder, "_detect_jdk", lambda: "javac")
    monkeypatch.setattr(sdk_builder, "_detect_jar_tool", lambda: "jar")
    monkeypatch.setattr(sdk_builder, "_ensure_framework_jar", lambda: calls.append("framework"))
    monkeypatch.setattr(sdk_builder, "_build_classpath_jars", lambda _pd: [])
    monkeypatch.setattr(sdk_builder, "_require_javac_reads_jar", lambda *a: None)
    monkeypatch.setattr(sdk_builder, "_compile", lambda *a, **k: calls.append("compile"))

    def stop(*a, **k):
        calls.append("compat")
        raise SdkBuildError("stopped after the compat pass")

    monkeypatch.setattr(sdk_builder, "_sdk_compat_check", stop)
    monkeypatch.setenv("VCFCF_SDK_JAR", str(_jar(tmp_path / "sdk.jar", _SDK_CLASS)))
    return proj, calls


@pytest.mark.parametrize("name", ["vrops-adapters-sdk.jar", "commons-helper.jar"])
@pytest.mark.parametrize("env", _RELEASE_SWITCHES)
def test_build_sdk_release_refuses_a_lib_jar_with_sdk_classes(project, monkeypatch, name, env):
    proj, calls = project
    _jar(proj / "lib" / name, "org/example/Util.class", _SDK_CLASS)
    monkeypatch.setenv(*env)
    with pytest.raises(SdkJarRejected, match="#350") as exc:
        sdk_builder.build_sdk_pak(proj, proj.parent / "out")
    assert name in str(exc.value)
    assert calls == []


def test_build_sdk_hand_build_warns_and_builds(project, capsys):
    proj, calls = project
    _jar(proj / "lib" / "renamed.jar", _SDK_CLASS)
    with pytest.raises(SdkBuildError, match="stopped after the compat pass"):
        sdk_builder.build_sdk_pak(proj, proj.parent / "out")
    assert calls == ["framework", "compile", "compat"]
    err = capsys.readouterr().err
    assert "WARNING: PROJECT lib/ JAR A RELEASE BUILD WOULD REFUSE: build-sdk" in err
    assert "renamed.jar" in err


def test_a_vendor_lib_jar_without_sdk_classes_passes_a_release_build(project, monkeypatch, capsys):
    proj, calls = project
    _jar(proj / "lib" / "gson.jar", "com/google/gson/Gson.class",
         "com/integrien/alive/common/other/NotTheSdk.class")
    monkeypatch.setenv("VCFCF_RELEASE_BUILD", "1")
    assert sdk_builder._project_lib_sdk_problems(proj) == []
    assert sdk_builder._check_project_lib_jars("build-sdk", proj) == []
    assert "WOULD REFUSE" not in capsys.readouterr().err


def test_an_unreadable_lib_jar_is_refused_in_a_release_build(project, monkeypatch):
    proj, _calls = project
    (proj / "lib").mkdir(exist_ok=True)
    (proj / "lib" / "broken.jar").write_bytes(b"not a zip")
    monkeypatch.setenv("VCFCF_RELEASE_BUILD", "1")
    with pytest.raises(SdkJarRejected, match="cannot be read"):
        sdk_builder._check_project_lib_jars("build-sdk", proj)


def _validate(proj, monkeypatch):
    monkeypatch.setattr(sdk_builder.shutil, "which", lambda _n: "/usr/bin/javac")
    monkeypatch.setattr(sdk_builder, "_sdk_compat_check", lambda *a, **k: True)
    return sdk_builder.validate_sdk_project(proj)


def test_validate_sdk_hand_run_warns_and_passes(project, monkeypatch, capsys):
    proj, calls = project
    _jar(proj / "lib" / "renamed.jar", _SDK_CLASS)
    assert _validate(proj, monkeypatch) == []
    assert "compile" in calls
    assert "PROJECT lib/ JAR A RELEASE BUILD WOULD REFUSE: validate-sdk" in capsys.readouterr().err


def test_validate_sdk_release_run_reports_the_refusal(project, monkeypatch):
    proj, calls = project
    _jar(proj / "lib" / "renamed.jar", _SDK_CLASS)
    monkeypatch.setenv("VCFCF_SDK_COMPAT_REQUIRED", "1")
    errors = _validate(proj, monkeypatch)
    assert len(errors) == 1 and "#350" in errors[0] and "renamed.jar" in errors[0]
    assert "compile" not in calls


# --- review W1: multi-release jars ------------------------------------------

def test_sdk_classes_only_in_a_multi_release_directory_are_refused(project, monkeypatch):
    proj, calls = project
    jar = proj / "lib" / "mr.jar"
    jar.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(jar, "w") as zf:
        zf.writestr(zipfile.ZipInfo("META-INF/MANIFEST.MF", _ZIP_EPOCH),
                    "Manifest-Version: 1.0\nMulti-Release: true\n")
        zf.writestr(zipfile.ZipInfo("META-INF/versions/11/" + _SDK_CLASS, _ZIP_EPOCH), b"\xca\xfe")
    monkeypatch.setenv("VCFCF_RELEASE_BUILD", "1")
    with pytest.raises(SdkJarRejected, match="mr.jar"):
        sdk_builder.build_sdk_pak(proj, proj.parent / "out")
    assert calls == []


# --- review N3: manifest Class-Path -----------------------------------------

def _cp_jar(path: Path, class_path: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        # 72-byte line limit: a long Class-Path continues on a line that
        # starts with one space.
        zf.writestr(zipfile.ZipInfo("META-INF/MANIFEST.MF", _ZIP_EPOCH),
                    f"Manifest-Version: 1.0\nClass-Path: {class_path[:20]}\n {class_path[20:]}\n")
        zf.writestr(zipfile.ZipInfo("org/example/Util.class", _ZIP_EPOCH), b"\xca\xfe")
    return path


def test_a_class_path_file_outside_lib_is_scanned(project, monkeypatch):
    proj, calls = project
    _jar(proj.parent / "ext" / "notlib.zip", _SDK_CLASS)
    _cp_jar(proj / "lib" / "cp.jar", "missing-is-ignored.jar ../../ext/notlib.zip")
    problems = sdk_builder._project_lib_sdk_problems(proj)
    assert len(problems) == 1 and "notlib.zip" in problems[0] and "cp.jar" in problems[0]
    monkeypatch.setenv("VCFCF_RELEASE_BUILD", "1")
    with pytest.raises(SdkJarRejected, match="Class-Path"):
        sdk_builder.build_sdk_pak(proj, proj.parent / "out")
    assert calls == []


def test_class_path_is_followed_transitively_and_lib_jars_once(project):
    proj, _calls = project
    _jar(proj.parent / "ext" / "deep.jar", _SDK_CLASS)
    _cp_jar(proj.parent / "ext" / "middle.jar", "deep.jar")
    _cp_jar(proj / "lib" / "cp.jar", "other.jar ../../ext/middle.jar")
    _jar(proj / "lib" / "other.jar", "org/example/Other.class")
    problems = sdk_builder._project_lib_sdk_problems(proj)
    assert len(problems) == 1 and "deep.jar" in problems[0]


def test_a_clean_class_path_passes(project):
    proj, _calls = project
    _jar(proj.parent / "ext" / "gson.jar", "com/google/gson/Gson.class")
    _cp_jar(proj / "lib" / "cp.jar", "../../ext/gson.jar")
    assert sdk_builder._project_lib_sdk_problems(proj) == []
