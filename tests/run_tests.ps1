# Daiku Editor regression tests: runs every test (or the ones named) on fresh
# copies of the worlds in tests\fixtures, and prints PASS / FAIL for each.
#
#   powershell -ExecutionPolicy Bypass -File tests\run_tests.ps1
#   powershell -ExecutionPolicy Bypass -File tests\run_tests.ps1 -Only settle_test,paste_turn_test
#
# Work files (world copies, screenshots, logs) go to tests\_work, emptied at
# the start of each run. Settings go there too: never %APPDATA%\DaikuEditor.
param([string[]]$Only = @(), [int]$TimeoutSeconds = 300)

$root = Split-Path $PSScriptRoot -Parent
$tests = $PSScriptRoot
$fixtures = "$tests\fixtures"
$work = "$tests\_work"
$python = "$root\.venv\Scripts\python.exe"

# name -> how it is run. lang: the UI language (tests that click fixed places expect English).
$plan = [ordered]@{
    ui_shot_test        = @{ kind = "world"; lang = "en" }
    mask_test           = @{ kind = "world"; lang = "en" }
    world_tools_test    = @{ kind = "world"; lang = "en" }
    new_features_test   = @{ kind = "world"; lang = "en" }
    line_sign_test      = @{ kind = "world"; lang = "en" }
    entity_test         = @{ kind = "world"; lang = "en"; nosummary = $true }
    folders_test        = @{ kind = "out"; lang = "en" }
    buttons_test        = @{ kind = "world"; lang = "en" }
    fill_ui_test        = @{ kind = "world"; lang = "en" }
    free_rotate_test    = @{ kind = "world"; lang = "en" }
    line_new_test       = @{ kind = "world"; lang = "ja" }
    replace_family_test = @{ kind = "world"; lang = "ja" }
    select_panel_test   = @{ kind = "world"; lang = "ja" }
    render_opts_test    = @{ kind = "world"; lang = "ja" }
    replace_more_test   = @{ kind = "world"; lang = "ja" }
    search_test         = @{ kind = "world"; lang = "ja" }
    icon_test           = @{ kind = "world"; lang = "ja" }
    defaults_test       = @{ kind = "world"; lang = "ja" }
    settle_test         = @{ kind = "world"; lang = "ja" }
    state_pick_test     = @{ kind = "world"; lang = "ja" }
    recent_forget_test  = @{ kind = "world"; lang = "ja" }
    paste_turn_test     = @{ kind = "world"; lang = "ja" }
    full_state_test     = @{ kind = "world"; lang = "ja" }
    marquee_test        = @{ kind = "world"; lang = "en" }
    lighten_test        = @{ kind = "world"; lang = "ja" }
    outside_mesh_test   = @{ kind = "world"; lang = "ja" }
    floating_test       = @{ kind = "world"; lang = "ja" }
    first_chunks_test   = @{ kind = "two_worlds"; lang = "ja" }
    alpha_polish_test   = @{ kind = "world"; lang = "en" }
    too_new_test        = @{ kind = "world"; lang = "ja" }
    notice_test         = @{ kind = "out"; lang = "ja" }
    jar_notes_test      = @{ kind = "out" }
    more_shapes_test    = @{ kind = "plain" }
    be_map_test         = @{ kind = "reports" }
    legacy17_test       = @{ kind = "legacy17"; lang = "ja" }
    be_flat_test        = @{ kind = "flat"; lang = "ja" }
    shape_rotate_test   = @{ kind = "schematics" }
}
if ($Only.Count) {
    $Only = $Only | ForEach-Object { $_ -split "," } | Where-Object { $_ }
    $unknown = $Only | Where-Object { -not $plan.Contains($_) }
    if ($unknown) { Write-Host "Unknown test(s): $($unknown -join ', ')"; exit 2 }
}

Remove-Item -Recurse -Force $work -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force $work | Out-Null
$env:PYTHONPATH = "$root\src"
$env:PYTHONUNBUFFERED = "1"
# The tests print status lines with middle dots and Japanese text, and their output goes to a
# file: there Python would use the Windows code page (cp932 here) and stop with UnicodeEncodeError.
if (-not $env:PYTHONIOENCODING) { $env:PYTHONIOENCODING = "utf-8" }

function Stop-Leftovers {
    $all = @(Get-CimInstance Win32_Process -Filter "Name='python.exe'")
    # The test's own python (from .venv) ...
    $all | Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($root, [StringComparison]::OrdinalIgnoreCase) } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    # ... and the chunk-mesh workers it started: they run on the base python
    # and stay behind when the test is stopped, so stop the ones whose parent is gone.
    $all | Where-Object { $_.CommandLine -match "multiprocessing-fork" -and
            -not (Get-Process -Id $_.ParentProcessId -ErrorAction SilentlyContinue) } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
}

function New-Settings($name, $lang) {
    $dir = "$work\settings_$name"
    New-Item -ItemType Directory -Force $dir | Out-Null
    if ($lang) { Set-Content "$dir\options.json" "{`"language`": `"$lang`"}" }
    # MCEDIT_SETTINGS_DIR only: some tests point it at a folder of their own,
    # which DAIKU_SETTINGS_DIR (read first) would override.
    Remove-Item Env:DAIKU_SETTINGS_DIR -ErrorAction SilentlyContinue
    $env:MCEDIT_SETTINGS_DIR = $dir
}

function Copy-World($fixture, $name) {
    $dest = "$work\w_$name"
    Copy-Item -Recurse "$fixtures\$fixture" $dest
    Remove-Item "$dest\session.lock" -ErrorAction SilentlyContinue
    return $dest
}

# One python run; returns $null when it passed, or a reason.
function Invoke-Test($script, [string[]]$arguments, $log, [bool]$nosummary = $false) {
    $quoted = @("`"$tests\$script.py`"") + ($arguments | ForEach-Object { if ($_ -like "--*") { $_ } else { "`"$_`"" } })
    $p = Start-Process $python -ArgumentList $quoted -WorkingDirectory $root -PassThru -NoNewWindow `
        -RedirectStandardOutput "$log.out" -RedirectStandardError "$log.err"
    $null = $p.Handle  # keeps the exit code readable
    $timedOut = -not $p.WaitForExit($TimeoutSeconds * 1000)
    if ($timedOut) { Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue }
    Stop-Leftovers
    if ($timedOut) { return "timed out after $TimeoutSeconds s" }
    $out = @(Get-Content "$log.out" -ErrorAction SilentlyContinue)
    $err = @(Get-Content "$log.err" -ErrorAction SilentlyContinue)
    $failLines = @($out | Where-Object { $_ -match "^FAIL " -or $_ -match "^mismatch" })
    if ($failLines.Count) { return ($failLines | Select-Object -First 3) -join " / " }
    $trace = @(($out + $err) | Where-Object { $_ -cmatch "^Traceback|^\w*Error: " } | Select-Object -First 2)
    if ($trace.Count) { return ($trace -join " / ") + " (see $log.err)" }
    if ($p.ExitCode -ne 0) { return "exit code $($p.ExitCode)" }
    if (-not $nosummary -and -not ($out | Where-Object { $_ -match "^FAILS:? ?(\[\]|0\s*$)" })) {
        return "no FAILS summary line (see $log.out)"
    }
    return $null
}

$results = [ordered]@{}
$started = Get-Date
foreach ($name in $plan.Keys) {
    if ($Only.Count -and $name -notin $Only) { continue }
    $how = $plan[$name]
    Write-Host ("{0,-22}" -f $name) -NoNewline
    $begin = Get-Date
    $log = "$work\$name"
    $out = "$work\o_$name"
    New-Settings $name $how.lang
    $problem = $null
    switch ($how.kind) {
        "world" {
            $w = Copy-World "world_1.21.11" $name
            New-Item -ItemType Directory -Force $out | Out-Null
            $problem = Invoke-Test $name @($w, $out) $log ([bool]$how.nosummary)
        }
        "two_worlds" {
            # A current world and an older one (1.7.10), opened one after the other.
            $w = Copy-World "world_1.21.11" $name
            $old = Copy-World "world_1.7.10" "${name}_old"
            New-Item -ItemType Directory -Force $out | Out-Null
            $problem = Invoke-Test $name @($w, $old, $out) $log
        }
        "out" {
            $problem = Invoke-Test $name @($out) $log
        }
        "plain" {
            $problem = Invoke-Test $name @() $log
        }
        "reports" {
            $problem = Invoke-Test $name @("$fixtures\reports") $log
        }
        "legacy17" {
            # Write to a 1.7.10 world, then read it back in a new process.
            $w = Copy-World "world_1.7.10" $name
            New-Item -ItemType Directory -Force $out | Out-Null
            $problem = Invoke-Test $name @($w, $out) $log
            if (-not $problem) { $problem = Invoke-Test "legacy17_read" @($w, $out) "$log.read" }
        }
        "flat" {
            foreach ($v in "1.13.2", "1.16.5", "1.17.1") {
                $w = Copy-World "world_$v" "${name}_$v"
                $o = "${out}_$v"
                New-Item -ItemType Directory -Force $o | Out-Null
                $problem = Invoke-Test $name @($w, $o) "$log.$v"
                if (-not $problem) { $problem = Invoke-Test $name @($w, $o, "--read") "$log.$v.read" }
                if ($problem) { $problem = "$v`: $problem"; break }
            }
        }
        "schematics" {
            # Read-only: the three smallest non-empty .schematic files, if the folder is there.
            $folder = "$env:USERPROFILE\Documents\MCEdit\Schematics"
            $files = @(Get-ChildItem $folder -Filter *.schematic -ErrorAction SilentlyContinue |
                Where-Object { $_.Length -gt 2000 } | Sort-Object Length | Select-Object -First 3 -ExpandProperty FullName)
            if (-not $files.Count) { $problem = "SKIP" }
            else { $problem = Invoke-Test $name $files $log }
        }
    }
    $seconds = [int]((Get-Date) - $begin).TotalSeconds
    if ($problem -eq "SKIP") {
        Write-Host "SKIP  (no schematics in $folder)"
        $results[$name] = "SKIP"
    } elseif ($problem) {
        Write-Host "FAIL  ($seconds s) $problem" -ForegroundColor Red
        $results[$name] = "FAIL"
    } else {
        Write-Host "PASS  ($seconds s)" -ForegroundColor Green
        $results[$name] = "PASS"
    }
}

$failed = @($results.Keys | Where-Object { $results[$_] -eq "FAIL" })
$passed = @($results.Keys | Where-Object { $results[$_] -eq "PASS" }).Count
$minutes = [math]::Round(((Get-Date) - $started).TotalMinutes, 1)
Write-Host ""
Write-Host "$passed passed, $($failed.Count) failed, $minutes min. Logs and screenshots: $work"
if ($failed.Count) { Write-Host "Failed: $($failed -join ', ')" -ForegroundColor Red; exit 1 }
exit 0
