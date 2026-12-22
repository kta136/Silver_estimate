from __future__ import annotations

import configparser
import json
import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "build_windows_local.ps1"
LAUNCHER = Path(__file__).resolve().parents[2] / "scripts" / "build_windows_local.cmd"
DEPLOY_SPEC = Path(__file__).resolve().parents[2] / "pysidedeploy.spec"


def _run_powershell(script: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    """Run a script for this one process as the build launcher does."""
    return subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(script),
            *arguments,
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )


def _script_functions(first: str, last: str) -> str:
    """Real build functions, from ``first`` up to but not including ``last``."""
    source = SCRIPT.read_text(encoding="utf-8")
    return source[source.index(f"function {first}") : source.index(last)]


@pytest.mark.skipif(os.name != "nt", reason="Windows build dependencies")
def test_the_build_installs_only_the_locked_packages(tmp_path):
    fake_uv = tmp_path / "uv.cmd"
    fake_uv.write_text(f'@echo %*> "{tmp_path / "uv arguments.txt"}"\n')
    script = tmp_path / "sync.ps1"
    script.write_text(
        "$ErrorActionPreference = 'Stop'\n"
        f"$env:PATH = '{tmp_path};' + $env:PATH\n"
        f"$repoRoot = '{tmp_path}'\n$pythonPin = '3.14.7'\n"
        + _script_functions("Get-PythonVersion", "function Get-PySideDeploy")
        + "\nSync-ProjectDependencies\n",
        encoding="utf-8",
    )

    result = _run_powershell(script)

    arguments = (tmp_path / "uv arguments.txt").read_text().split()
    assert arguments == ["sync", "--extra", "dev", "--python", "3.14.7", "--locked"]
    # The fake made no environment, and the build must not go on without one.
    assert result.returncode != 0
    assert "did not produce the pinned Python" in result.stderr


@pytest.mark.skipif(os.name != "nt", reason="Windows loader check")
@pytest.mark.parametrize(
    ("libraries", "refusal"),
    [
        (["KERNEL32.dll", "SHELL32.dll"], ""),
        (
            ["KERNEL32.dll", "SHELL32.dll", "VCRUNTIME140.dll"],
            "non-system startup dependencies",
        ),
        (["KERNEL32.dll"], "missing expected dependency"),
    ],
    ids=["system-only", "needs-another", "incomplete"],
)
def test_the_loader_may_only_need_windows_itself(tmp_path, libraries, refusal):
    fake_dumpbin = tmp_path / "dumpbin.cmd"
    fake_dumpbin.write_text(
        "@echo off\n" + "".join(f"echo     {name}\n" for name in libraries)
    )
    script = tmp_path / "loader.ps1"
    script.write_text(
        "$ErrorActionPreference = 'Stop'\n"
        + _script_functions("Invoke-NativeOnefileValidation", "if ($env:OS")
        + f"\nInvoke-NativeOnefileValidation -dumpbinExe '{fake_dumpbin}' "
        "-artifact 'app.exe'\n",
        encoding="utf-8",
    )

    result = _run_powershell(script)

    if refusal:
        assert result.returncode != 0
        assert refusal in " ".join(result.stderr.split())
    else:
        assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.skipif(os.name != "nt", reason="Windows command launcher")
def test_local_build_launcher_supports_workspace_paths_with_spaces(tmp_path):
    scripts_dir = tmp_path / "workspace with spaces" / "scripts"
    scripts_dir.mkdir(parents=True)
    launcher = scripts_dir / LAUNCHER.name
    script = scripts_dir / SCRIPT.name
    marker = scripts_dir.parent / "launcher result.txt"
    shutil.copy2(LAUNCHER, launcher)
    script.write_text(
        "param([string]$OutputPath)\n"
        'Set-Content -LiteralPath $OutputPath -Value "ok" -Encoding ascii\n',
        encoding="utf-8",
    )

    subprocess.run(
        [str(launcher), str(marker)],
        check=True,
        cwd=scripts_dir.parent,
    )

    assert marker.read_text(encoding="ascii").strip() == "ok"


def test_compiler_pin_matches_manifest_deploy_and_build_entrypoints():
    root = SCRIPT.parents[1]
    manifest = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    pin = next(
        dependency.split("==", 1)[1]
        for dependency in manifest["project"]["optional-dependencies"]["dev"]
        if dependency.startswith("Nuitka==")
    )
    deploy = configparser.ConfigParser()
    deploy.read(DEPLOY_SPEC, encoding="utf-8")
    assert f"Nuitka=={pin}" in deploy["python"]["packages"].split(",")
    assert f'$nuitkaVersion = "{pin}"' in SCRIPT.read_text(encoding="utf-8")


@pytest.mark.skipif(os.name != "nt", reason="Windows build interpreter guard")
def test_local_build_rejects_a_different_python_patch(tmp_path):
    # Run the real interpreter guard without invoking the build or syncing packages.
    functions = _script_functions(
        "Get-PythonVersion", "function Sync-ProjectDependencies"
    )
    script = tmp_path / "check exact interpreter.ps1"
    actual_version = ".".join(map(str, sys.version_info[:3]))
    different_version = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro + 1}"
    quoted_python = sys.executable.replace("'", "''")
    script.write_text(
        "$ErrorActionPreference = 'Stop'\n"
        + functions
        + f"\n$requiredPython = [version]'{actual_version}'\n"
        + f"if (-not (Test-PythonForBuild '{quoted_python}')) {{ throw 'Matching interpreter rejected' }}\n"
        + f"$requiredPython = [version]'{different_version}'\n"
        + f"if (Test-PythonForBuild '{quoted_python}') {{ throw 'Wrong patch accepted' }}\n",
        encoding="utf-8",
    )
    result = _run_powershell(script)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(os.name != "nt", reason="Windows build orchestration")
@pytest.mark.parametrize(
    ("arguments", "profile", "suffix", "fail_validation"),
    [
        ([], "release", "", False),
        (["-Fast"], "fast", "-fast", False),
        (["-Fast", "-ArtifactSuffix", "test"], "fast", "-test", False),
        (["-Fast"], "fast", "-fast", True),
    ],
)
def test_build_profiles_and_failure_reporting(
    tmp_path, arguments, profile, suffix, fail_validation
):
    # Execute the real orchestration with only the expensive external tools
    # substituted. Configuration, publishing, hashing, cleanup and timers run.
    root = tmp_path / "workspace with spaces"
    scripts = root / "scripts"
    constants = root / "silverestimate" / "infrastructure"
    scripts.mkdir(parents=True)
    constants.mkdir(parents=True)
    (constants / "app_constants.py").write_text('APP_VERSION = "4.0"\n')
    (root / ".python-version").write_text("3.14.7\n")
    shutil.copy2(DEPLOY_SPEC, root / DEPLOY_SPEC.name)
    dist = root / "dist"
    dist.mkdir()
    release = dist / "SilverEstimate-v4.0.exe"
    release.write_bytes(b"existing release")
    target = dist / f"SilverEstimate-v4.0{suffix}.exe"
    target.write_bytes(b"existing release")
    mocks = """
function Sync-ProjectDependencies { return 'python.exe' }
function Get-PySideDeploy { return 'pyside6-deploy.exe' }
function Find-Dumpbin { return 'dumpbin.exe' }
function Invoke-PySideDeployBuild {
    param($deployExe, $configFile, $mode, $dumpbinExe)
    Copy-Item -LiteralPath $configFile -Destination (Join-Path $repoRoot 'used.spec')
    [IO.File]::WriteAllText($baseExe, 'new executable')
}
function Invoke-NativeOnefileValidation {
    param($dumpbinExe, $artifact)
    Add-Content -LiteralPath (Join-Path $repoRoot 'checks.txt') -Value 'native'
    VALIDATION_RESULT
}
""".replace("VALIDATION_RESULT", "throw 'validation failed'" if fail_validation else "")
    source = SCRIPT.read_text(encoding="utf-8")
    marker = 'if ($env:OS -ne "Windows_NT"'
    source = source.replace(marker, mocks + "\n" + marker, 1)
    script = scripts / SCRIPT.name
    script.write_text(source, encoding="utf-8")
    result = _run_powershell(script, *arguments)
    assert (result.returncode != 0) == fail_validation, result.stdout + result.stderr
    config = configparser.ConfigParser(interpolation=None)
    config.read(root / "used.spec", encoding="utf-8")
    flags = config["nuitka"]["extra_args"].split()
    assert ("--lto=no" in flags) == (profile == "fast")
    assert "--file-version=4.0" in flags
    assert "--msvc=latest" in flags
    assert (root / DEPLOY_SPEC.name).read_bytes() == DEPLOY_SPEC.read_bytes()
    assert not (root / ".pysidedeploy-local-onefile.spec").exists()
    checks = (root / "checks.txt").read_text().splitlines()
    assert checks == ["native"]
    assert target.read_bytes() == (
        b"existing release" if fail_validation else b"new executable"
    )
    if profile == "fast":
        assert release.read_bytes() == b"existing release"
    report = json.loads(
        (root / "artifacts" / "local-build" / f"build-timings{suffix}.json").read_text(
            encoding="utf-8-sig"
        )
    )
    assert report["profile"] == profile
    assert report["status"] == ("failed" if fail_validation else "success")
    assert report["total_seconds"] >= 0
    assert set(report["stages_seconds"]) == {
        "dependencies",
        "compile_and_package",
        "validation",
    }
    assert all(value >= 0 for value in report["stages_seconds"].values())
