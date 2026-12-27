<#
.SYNOPSIS
  Build freefall-widget.exe (WPF on .NET Framework 4.8) and run its self-test.

.DESCRIPTION
  Needs the .NET SDK (dotnet) with the .NET Framework 4.8 targeting pack
  (Visual Studio's .NET desktop workload or the Windows SDK on a Windows
  machine; the GitHub windows-latest runner has both). The widget targets
  .NET Framework 4.8, which ships with Windows 10 and 11, so the MSI carries
  no runtime for it.

  With -OutDir, freefall-widget.exe and its .config file are copied there:
  build-msi.ps1 stages them in bin\ next to the client. --selftest checks the
  CLI output parsing and argument quoting without opening a window.

.EXAMPLE
  pwsh clients/windows/widget/build-widget.ps1
  pwsh clients/windows/widget/build-widget.ps1 -Version 0.3.1 -OutDir clients/windows/packaging/out/stage/bin
#>
param(
  [ValidateSet("Release", "Debug")] [string] $Configuration = "Release",
  # Passed to the assembly version; empty keeps the one in Widget.csproj.
  [string] $Version = "",
  # Copy freefall-widget.exe and freefall-widget.exe.config here.
  [string] $OutDir = ""
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

if (-not (Get-Command dotnet -ErrorAction SilentlyContinue)) {
  throw "the .NET SDK (dotnet) is needed to build the Windows widget"
}
$Here = $PSScriptRoot
$Project = Join-Path $Here "Widget.csproj"
$BuildArgs = @("build", $Project, "-c", $Configuration, "--nologo")
if ($Version) { $BuildArgs += "-p:Version=$Version" }
& dotnet @BuildArgs
if ($LASTEXITCODE -ne 0) { throw "dotnet build of the widget failed" }

$Out = Join-Path $Here "bin\$Configuration"
$Exe = Join-Path $Out "freefall-widget.exe"
$Config = Join-Path $Out "freefall-widget.exe.config"
foreach ($f in @($Exe, $Config)) {
  if (-not (Test-Path -LiteralPath $f)) { throw "the widget build produced no $f" }
}
# Piped through Out-String, PowerShell waits for the GUI program and sets
# $LASTEXITCODE; the exe attaches to this console for its output.
$SelfTest = (& $Exe --selftest 2>&1 | Out-String).Trim()
if ($LASTEXITCODE -ne 0 -or $SelfTest -notmatch "selftest ok") {
  throw "the widget self-test failed (exit $LASTEXITCODE): $SelfTest"
}
if ($OutDir) {
  New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
  Copy-Item -LiteralPath $Exe -Destination (Join-Path $OutDir "freefall-widget.exe") -Force
  Copy-Item -LiteralPath $Config -Destination (Join-Path $OutDir "freefall-widget.exe.config") -Force
}
Write-Host "built $Exe"
