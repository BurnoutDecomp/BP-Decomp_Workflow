param(
    [string]$GhidraHome = $env:GHIDRA_HOME,
    [string]$ProjectDir = "",
    [string]$ProjectName = "Burnout-X360-Test",
    [string]$ProgramName = "Burnout_X360_text_FIXED",
    [string]$OutputDir = "",
    [string]$SymbolsTsv = "",
    [string]$RawImage = "",
    [string]$AddressFile = "",
    [string]$MappingBase = "0x821F0000",
    [switch]$Force,
    [switch]$Resume
)

$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "../..")).Path
if (-not $GhidraHome) { throw "Set GHIDRA_HOME or pass -GhidraHome with the Ghidra installation directory." }
if ($Force -and $Resume) { throw "Choose either -Force or -Resume." }
if (-not $ProjectDir) { $ProjectDir = Join-Path $Root "Ghidra" }
if (-not $OutputDir) { $OutputDir = Join-Path $Root ".ghidra-exports\BURNOUT_X360_ARTIST.XEX" }
if (-not $SymbolsTsv) { $SymbolsTsv = Join-Path $Root "Burnout_X360_ida_symbols.tsv" }
if (-not $RawImage) { $RawImage = Join-Path $Root "Burnout_X360_text.bin" }

$Headless = Join-Path $GhidraHome "support\analyzeHeadless.bat"
$Script = Join-Path $PSScriptRoot "ExportX360Functions.java"
foreach ($Required in @($Headless, $Script, $ProjectDir, (Join-Path $ProjectDir "$ProjectName.gpr"), $SymbolsTsv, $RawImage)) {
    if (-not (Test-Path -LiteralPath $Required)) { throw "Required Ghidra export input is missing: $Required" }
}
if ($AddressFile -and -not (Test-Path -LiteralPath $AddressFile -PathType Leaf)) {
    throw "Address list does not exist: $AddressFile"
}
if (-not $Force -and -not $Resume -and (Test-Path -LiteralPath (Join-Path $OutputDir "manifest.json"))) {
    throw "Export manifest exists; choose another OutputDir or pass -Force: $OutputDir"
}
$ManifestPath = Join-Path $OutputDir "manifest.json"
$PreviousManifestTime = if (Test-Path -LiteralPath $ManifestPath) {
    (Get-Item -LiteralPath $ManifestPath).LastWriteTimeUtc
} else { $null }
$RunStartedUtc = [DateTime]::UtcNow

$AddressArg = if ($AddressFile) { $AddressFile } else { "-" }
$PostArgs = @($OutputDir, $SymbolsTsv, $RawImage, $MappingBase, $AddressArg, [string]([bool]$Force), $ProgramName)
$Arguments = @($ProjectDir, $ProjectName, "-process", $ProgramName, "-readOnly", "-noanalysis",
    "-scriptPath", $PSScriptRoot, "-postScript", "ExportX360Functions.java") + $PostArgs
& $Headless @Arguments
if ($LASTEXITCODE -ne 0) { throw "Ghidra headless export failed with exit code $LASTEXITCODE" }
if (-not (Test-Path -LiteralPath $ManifestPath)) { throw "Ghidra did not write an export manifest: $ManifestPath" }
$ManifestItem = Get-Item -LiteralPath $ManifestPath
if ($PreviousManifestTime -and $ManifestItem.LastWriteTimeUtc -le $PreviousManifestTime) {
    throw "Ghidra did not refresh the manifest; inspect its log before using this output: $ManifestPath"
}
if ($ManifestItem.LastWriteTimeUtc -lt $RunStartedUtc.AddSeconds(-2)) {
    throw "Ghidra manifest is stale; inspect its log before using this output: $ManifestPath"
}
$Manifest = Get-Content -LiteralPath $ManifestPath -Raw | ConvertFrom-Json
if ($Manifest.failed_this_run -gt 0) {
    throw "Ghidra reported $($Manifest.failed_this_run) failed function export(s); see the manifest and headless log."
}
