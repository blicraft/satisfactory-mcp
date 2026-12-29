<#
.SYNOPSIS
  One command for the mod's repackage-and-test loop (Steve's wish, Dec 28, 2026).

  1. Tests in the pretend game (stops if any fail).
  2. If the game is running: saves it (mod tool save_game, to "<Save>_devcycle") and closes it.
  3. Repackages SatisfactoryMCP exactly as Alpakit does (Windows, Shipping) into the Steam game's Mods.
  4. Starts the game through Steam and has the mod load the newest "<Save>" save (or the one just saved).
  5. Read-only checks, then the no-model iron ingot line job (skip with -SkipJob).
  6. With -Playtest: plays the player's side with Rusty (orders in chat, a line built and rebuilt), checks
     replies, lines, refunds and the To Do list, takes screenshots, then reloads the save so nothing stays.
     Report: devcycle\playtest\playtest_report.txt.
  7. Pushes the branch only with -Push, and only when everything passed.
  Writes devcycle\last_report.txt and prints a summary block.

  Steve's answers: saving and closing the game, loading the "MCP test" save and the test job may run
  without asking; pushing needs -Push.

.EXAMPLE
  .\scripts\dev_cycle.ps1
  .\scripts\dev_cycle.ps1 -SkipPackage -SkipJob
  .\scripts\dev_cycle.ps1 -Push
  .\scripts\dev_cycle.ps1 -SkipPackage -SkipJob -Playtest
#>
param(
    [string]$Save = "MCP test",
    [switch]$SkipTests,
    [switch]$SkipPackage,
    [switch]$SkipJob,
    [switch]$Push,
    [switch]$Playtest,
    [int]$LoadTimeoutSec = 600
)
$ErrorActionPreference = "Continue"  # native tools write progress to stderr

$Repo      = Split-Path -Parent $PSScriptRoot
$Agent     = Join-Path $Repo "agent"
$Py        = Join-Path $Agent ".venv\Scripts\python.exe"
$Check     = Join-Path $Agent "scripts\game_check.py"
$Game      = "C:\Program Files (x86)\Steam\steamapps\common\Satisfactory"
$TokenFile = Join-Path $Game "FactoryGame\Mods\SatisfactoryMCP\mcp_token.txt"
$Project   = "C:/Modding/Satisfactory/SatisfactoryModLoader/FactoryGame.uproject"
$RunUAT    = "C:\Program Files\Unreal Engine - CSS\Engine\Build\BatchFiles\RunUAT.bat"
$Saves     = Join-Path $env:LOCALAPPDATA "FactoryGame\Saved\SaveGames"
$ReportDir = Join-Path $Repo "devcycle"
New-Item -ItemType Directory -Force $ReportDir | Out-Null
$Report    = Join-Path $ReportDir "last_report.txt"

$lines = New-Object System.Collections.Generic.List[string]
function Note($text) { Write-Host $text; $lines.Add($text) }
function Finish($ok) {
    $status = if ($ok) { "PASSED" } else { "FAILED" }
    $branch = git -C $Repo rev-parse --abbrev-ref HEAD
    $commit = git -C $Repo log --oneline -1
    $block = @("", "Dev cycle $(Get-Date -Format 'yyyy-MM-dd HH:mm'): $status", "- branch $branch at $commit") + ($lines | ForEach-Object { "- $_" })
    $block | Set-Content -Encoding utf8 $Report
    Write-Host ""
    Write-Host '```'
    $block | Select-Object -Skip 1 | ForEach-Object { Write-Host $_ }
    Write-Host '```'
    Write-Host "Report: $Report"
    if ($ok) { exit 0 } else { exit 1 }
}
function GameStep([string[]]$stepArgs) {
    # Runs one game_check step; returns the parsed JSON line. The token file path is passed, never its contents.
    Push-Location $Agent
    try { $raw = & $Py $Check $TokenFile @stepArgs | Select-Object -Last 1 } finally { Pop-Location }
    try { return $raw | ConvertFrom-Json } catch { return [pscustomobject]@{ ok = $false; error = "$raw" } }
}
function GameProcs { Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.ProcessName -like "FactoryGame*" } }

# 1. Tests
if (-not $SkipTests) {
    Push-Location $Agent
    $tout = & $Py -m pytest -q -rf 2>&1 | ForEach-Object { "$_" }
    $testsOk = $LASTEXITCODE -eq 0
    Pop-Location
    Note "tests: $($tout | Select-Object -Last 1)"
    $tout | Where-Object { $_ -like "FAILED*" } | ForEach-Object { Note "  $_" }
    if (-not $testsOk) { Finish $false }
}

# 2. Save and close the game
$loadName = $null
if (GameProcs) {
    $s = GameStep @("save", "${Save}_devcycle")
    if ($s.ok -and $s.saved) { Note "saved the running game as '${Save}_devcycle'"; $loadName = "${Save}_devcycle" }
    elseif ($s.ok) { Note "game was at the main menu, nothing to save" }
    else { Note "save before closing failed: $($s.error)"; Finish $false }
    GameProcs | ForEach-Object { [void]$_.CloseMainWindow() }
    $deadline = (Get-Date).AddSeconds(60)
    while ((GameProcs) -and (Get-Date) -lt $deadline) { Start-Sleep -Seconds 2 }
    if (GameProcs) { GameProcs | Stop-Process -Force; Start-Sleep -Seconds 3 }
    Note "closed the game"
}

# 3. Repackage, the same command Alpakit runs
if (-not $SkipPackage) {
    $log = Join-Path $ReportDir "package.log"
    & $RunUAT "-ScriptsForProject=$Project" PackagePlugin "-project=$Project" -clientconfig=Shipping -serverconfig=Shipping `
        -utf8output -DLCName=SatisfactoryMCP -build -platform=Win64 -nocompileeditor -installed `
        "-CopyToGameDirectory_Windows=$Game" 2>&1 | ForEach-Object { "$_" } | Out-File -Encoding utf8 $log
    $pkgOk = $LASTEXITCODE -eq 0
    if (-not $pkgOk) {
        Note "package FAILED (exit $LASTEXITCODE), see $log"
        Get-Content $log | Select-String -Pattern "error" | Select-Object -First 5 | ForEach-Object { Note "  $($_.Line.Trim())" }
        Finish $false
    }
    Note "packaged and copied to the game"
}

# 4. Start the game and load the save
if (-not $loadName) {
    $file = Get-ChildItem -Path $Saves -Recurse -Filter "$Save*.sav" -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if (-not $file) { Note "no save named '$Save*' found"; Finish $false }
    $loadName = $file.BaseName
    $age = [int]((Get-Date) - $file.LastWriteTime).TotalMinutes
    # The game was at the menu, so nothing was saved just now: say how old the save being loaded is
    # (Dec 28: an older save came back this way and Steve lost a rebuilt line).
    if ($age -gt 5) { Note "WARNING: loading '$loadName' from $($file.LastWriteTime.ToString('HH:mm')) ($age min old); anything played since then that wasn't saved is not in it" }
}
# Through Steam (starting the exe directly makes Steam restart it); the mod opens the save from the menu.
Start-Process "steam://rungameid/526870"
Note "started the game"
$w = GameStep @("open", $loadName, "$LoadTimeoutSec")
if (-not $w.ok) { Note "save not loaded: $($w.error)"; Finish $false }
Note "loaded '$loadName'"

# 5. Checks and the test job
$c = GameStep @("check")
Note ("checks: {0} tools, fair play {1}, {2} unlocked buildings, To Do list {3}" -f $c.tools, $c.fairPlay, $c.unlocked, (($c.todo | ForEach-Object { "$($_.amount) $($_.name)" }) -join ", "))
foreach ($p in @($c.problems)) { if ($p) { Note "  problem: $p" } }
$allOk = [bool]$c.ok
if (-not $SkipJob) {
    $j = GameStep @("job")
    $r = $j.result
    if ($r.error) { Note "job (iron ingot line): $($r.error)" } else { Note "job (iron ingot line): $($r.machinesProducing) of $($r.machines) machines producing" }
    Note ("  To Do list after: {0}" -f (($j.todoAfter | ForEach-Object { "$($_.amount) $($_.name)" }) -join ", "))
    $allOk = $allOk -and [bool]$j.ok
}

# 6. Playtest: Rusty and a pretend player in the loaded save; the save is loaded again afterwards
if ($Playtest) {
    $ptDir = Join-Path $ReportDir "playtest"
    Push-Location $Agent
    try { $raw = & $Py (Join-Path $Agent "scripts\playtest.py") $TokenFile $ptDir $loadName | Select-Object -Last 1 } finally { Pop-Location }
    try { $pt = $raw | ConvertFrom-Json } catch { $pt = [pscustomobject]@{ ok = $false; findings = @("playtest crashed: $raw") } }
    if ($pt.ok) { Note "playtest: clean ($(@($pt.screenshots).Count) screenshots)" }
    else { Note "playtest: $(@($pt.findings).Count) findings"; foreach ($f in @($pt.findings) | Select-Object -First 8) { Note "  $f" } }
    Note "  report: $(Join-Path $ptDir 'playtest_report.txt')"
    $allOk = $allOk -and [bool]$pt.ok
}

# 7. Push only when asked and everything passed
if ($Push) {
    if (-not $allOk) { Note "push skipped: something failed" }
    elseif (git -C $Repo status --porcelain) { Note "push skipped: uncommitted changes" }
    else {
        $branch = git -C $Repo rev-parse --abbrev-ref HEAD
        git -C $Repo push origin $branch 2>&1 | Select-Object -Last 1 | ForEach-Object { Note "push: $_" }
    }
}
Finish $allOk
