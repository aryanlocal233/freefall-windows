"""The Windows floating widget (clients/windows/widget): a WPF card on the
built-in .NET Framework 4.8 that runs the Freefall CLI as a hidden child
process. It starts live tasks on its own and stops to ask only when the CLI's
safety gate sends a risky-step confirmation. These tests read the sources and
the build script; build-msi.ps1 builds it, stages it in bin\\ and the MSI
gives it a Start menu entry ("Freefall Widget"). --selftest runs on Windows."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WIDGET = ROOT / "clients/windows/widget"


def read(name: str) -> str:
    return (WIDGET / name).read_text(encoding="utf-8")


def test_the_widget_targets_the_framework_windows_already_has():
    csproj = read("Widget.csproj")
    assert "<TargetFramework>net48</TargetFramework>" in csproj
    assert "<UseWPF>true</UseWPF>" in csproj
    assert "<OutputType>WinExe</OutputType>" in csproj
    assert "<AssemblyName>freefall-widget</AssemblyName>" in csproj
    assert "<ApplicationIcon>app.ico</ApplicationIcon>" in csproj
    assert "<ApplicationManifest>app.manifest</ApplicationManifest>" in csproj
    assert "PackageReference" not in csproj, "the widget restores nothing and ships no dependencies"
    assert (WIDGET / "app.ico").stat().st_size > 1000
    manifest = read("app.manifest")
    assert 'level="asInvoker"' in manifest and "PerMonitorV2" in manifest


def test_the_build_script_builds_self_tests_and_stages():
    script = read("build-widget.ps1")
    assert script.isascii()
    assert "Get-Command dotnet" in script
    assert '@("build", $Project, "-c", $Configuration, "--nologo")' in script
    assert "--selftest" in script and '"selftest ok"' in script
    for name in ("freefall-widget.exe", "freefall-widget.exe.config"):
        assert f'Join-Path $OutDir "{name}"' in script
    assert "$LASTEXITCODE -ne 0" in script


def test_live_runs_start_on_their_own_and_only_risky_steps_ask():
    xaml = read("MainWindow.xaml")
    code = read("MainWindow.xaml.cs")
    # Live is the starting mode and Run starts the task; there is no separate
    # "are you sure you want live mode" gate.
    assert "SetMode(true);" in code
    assert "StartTask(_liveMode);" in code
    assert "Runs on its own; asks only before risky steps." in xaml
    assert "Start a live run?" not in xaml
    assert "LiveWarning" not in xaml and "LiveWarning" not in code
    # Live tasks tuck into the slim pill while they work; the CLI's own
    # [confirm] prompt is what pops the card back out (and it goes back after).
    assert "ConfirmRequested" in code and "AnswerConfirm" in code
    assert "SetCollapsed(true)" in code and "_confirmExpanded" in code


def test_it_drives_the_existing_cli_and_never_touches_keys():
    runner = read("CliRunner.cs")
    assert '"-I -B -m freefall.cli run "' in runner
    assert '" --live --yes-live"' in runner
    assert "RequestStop" in runner and "SendEscapeTwice" in runner
    sources = "\n".join(read(p.name) for p in WIDGET.glob("*.cs")) + read("MainWindow.xaml")
    for forbidden in ("OPENAI_API_KEY", "Credential", "key_store", "api_key"):
        assert forbidden not in sources, forbidden


@pytest.mark.skipif(sys.platform != "win32", reason="runs the Windows widget")
def test_the_built_widget_passes_its_selftest():
    exe = WIDGET / "bin/Release/freefall-widget.exe"
    if not exe.exists():
        pytest.skip("the widget is not built here; build-widget.ps1 builds it")
    done = subprocess.run([str(exe), "--selftest"], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    assert "selftest ok" in done.stdout
