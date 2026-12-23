param(
    [string]$GhidraHome = $env:GHIDRA_HOME,
    [string]$ProjectDir = "",
    [string]$ProjectName = "Burnout-X360-Test",
    [string]$ProgramName = "Burnout_X360_text_FIXED",
    [string]$OutputDir = "",
    [string]$SymbolsTsv = "",
    [string]$RawImage = "",
    [string]$MappingBase = "0x821F0000",
    [string]$AddressFile = "",
    [string]$BackupDir = "",
    [switch]$NoDecompilerValidation
)

$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "../..")).Path
if (-not $GhidraHome) { throw "Set GHIDRA_HOME or pass -GhidraHome with the Ghidra installation directory." }
if (-not $ProjectDir) { $ProjectDir = Join-Path $Root "Ghidra" }
if (-not $OutputDir) { $OutputDir = Join-Path $Root ".ghidra-exports\BURNOUT_X360_ARTIST.XEX" }
if (-not $SymbolsTsv) { $SymbolsTsv = Join-Path $Root "Burnout_X360_ida_symbols.tsv" }
if (-not $RawImage) { $RawImage = Join-Path $Root "Burnout_X360_text.bin" }
$Headless = Join-Path $GhidraHome "support\analyzeHeadless.bat"
$ProjectFile = Join-Path $ProjectDir "$ProjectName.gpr"
$ProjectRep = Join-Path $ProjectDir "$ProjectName.rep"
foreach ($required in @($Headless, $ProjectFile, $ProjectRep, $SymbolsTsv, $RawImage, $OutputDir)) {
    if (-not (Test-Path -LiteralPath $required)) { throw "Required shared-save repair input is missing: $required" }
}

if (-not $AddressFile) {
    $AddressFile = Join-Path $env:TEMP "x360-shared-save-candidates.txt"
    $candidates = foreach ($file in Get-ChildItem -LiteralPath $OutputDir -Filter "0x*.json" -File) {
        try {
            $record = Get-Content -LiteralPath $file.FullName -Raw | ConvertFrom-Json
            $badTerminal = $record.ghidra_decompiler.output -match 'WARNING: Subroutine does not return\s*\*/\s*_+(?:savegprlr|savefpr|savevmx)'
            $hasSharedCall = @($record.references | Where-Object {
                $_.type -match 'CALL' -and $_.target_function -match '^_+save(?:gprlr|fpr|vmx)'
            }).Count -gt 0
            if ($badTerminal -and $hasSharedCall) { $record.address }
        }
        catch { Write-Warning "Could not inspect candidate export $($file.FullName): $_" }
    }
    $candidates = @($candidates | Sort-Object { [convert]::ToUInt32($_.Substring(2), 16) } -Unique)
    if ($candidates.Count -eq 0) { throw "No direct callers with a terminal shared-save warning found in $OutputDir" }
    [IO.File]::WriteAllLines($AddressFile, [string[]]$candidates, [Text.UTF8Encoding]::new($false))
}
elseif (-not (Test-Path -LiteralPath $AddressFile)) { throw "Address list does not exist: $AddressFile" }

$candidateCount = @(Get-Content -LiteralPath $AddressFile | ForEach-Object { $_.Trim() } |
    Where-Object { $_ -and -not $_.StartsWith('#') } | Sort-Object -Unique).Count
if ($candidateCount -eq 0) { throw "Address list is empty: $AddressFile" }
if (-not $BackupDir) {
    $stamp = Get-Date -Format "yyyyMMdd-HHmmss"
    $BackupDir = Join-Path (Split-Path $Root -Parent) "Ghidra-$ProjectName-shared-saves-$stamp"
}
if (Test-Path -LiteralPath $BackupDir) { throw "Backup destination already exists: $BackupDir" }
New-Item -ItemType Directory -Path $BackupDir | Out-Null
Copy-Item -LiteralPath $ProjectFile -Destination $BackupDir
Copy-Item -LiteralPath $ProjectRep -Destination $BackupDir -Recurse

function Get-ProjectHashes([string]$RepPath) {
    $hashes = @{}
    foreach ($file in Get-ChildItem -LiteralPath $RepPath -Recurse -File) {
        $relative = $file.FullName.Substring($RepPath.Length).TrimStart('\')
        $hashes[$relative] = (Get-FileHash -LiteralPath $file.FullName -Algorithm SHA256).Hash
    }
    return $hashes
}
$sourceHashes = Get-ProjectHashes $ProjectRep
$backupHashes = Get-ProjectHashes (Join-Path $BackupDir "$ProjectName.rep")
if ($sourceHashes.Count -ne $backupHashes.Count) { throw "Backup verification failed: .rep file count differs" }
foreach ($relative in $sourceHashes.Keys) {
    if (-not $backupHashes.ContainsKey($relative) -or $sourceHashes[$relative] -ne $backupHashes[$relative]) {
        throw "Backup verification failed for .rep file: $relative"
    }
}
if ((Get-FileHash -LiteralPath $ProjectFile -Algorithm SHA256).Hash -ne
    (Get-FileHash -LiteralPath (Join-Path $BackupDir "$ProjectName.gpr") -Algorithm SHA256).Hash) {
    throw "Backup verification failed for .gpr project file"
}

$LogPath = Join-Path $BackupDir "shared-save-repair-headless.log"
$ReportPath = Join-Path $BackupDir "shared-save-repair-report.txt"
$PostArgs = @($AddressFile, $SymbolsTsv, $RawImage, $MappingBase)
if ($NoDecompilerValidation) { $PostArgs += "nodecomp" }
$Arguments = @($ProjectDir, $ProjectName, "-process", $ProgramName, "-noanalysis",
    "-scriptPath", $PSScriptRoot, "-postScript", "RepairX360SharedSaveBoundaries.java") + $PostArgs
& $Headless @Arguments *> $LogPath
if ($LASTEXITCODE -ne 0) { throw "Ghidra shared-save repair failed with exit code $LASTEXITCODE; see $LogPath" }
$log = Get-Content -LiteralPath $LogPath -Raw
if ($log -notmatch "VALIDATED repaired callers=(\d+) shared_save_calls=(\d+)") {
    throw "Repair script did not report successful validation; see $LogPath"
}
$repaired = [int]$Matches[1]
if ($repaired -ne $candidateCount) { throw "Validated $repaired of $candidateCount candidates; inspect $LogPath" }

& (Join-Path $PSScriptRoot "export_x360.ps1") -GhidraHome $GhidraHome -ProjectDir $ProjectDir `
    -ProjectName $ProjectName -ProgramName $ProgramName -OutputDir $OutputDir -SymbolsTsv $SymbolsTsv `
    -RawImage $RawImage -AddressFile $AddressFile -MappingBase $MappingBase -Force
if ($LASTEXITCODE -ne 0) { throw "Affected-function re-export failed" }
$manifest = Get-Content -LiteralPath (Join-Path $OutputDir "manifest.json") -Raw | ConvertFrom-Json
if ($manifest.failed_this_run -ne 0) { throw "Exporter reported $($manifest.failed_this_run) failed records" }
if ($manifest.exported_this_run -ne $repaired) { throw "Re-exported $($manifest.exported_this_run) of $repaired repaired records" }
$summary = "backup=$BackupDir`r`nrepair_candidates=$candidateCount`r`nrepaired=$repaired`r`nreexported=$($manifest.exported_this_run)`r`nfailed_exports=$($manifest.failed_this_run)"
[IO.File]::WriteAllText($ReportPath, $summary, [Text.UTF8Encoding]::new($false))
Write-Output $summary
