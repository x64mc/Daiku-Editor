# Measures start-up time, memory and frame cost on a fresh copy of the 1.21.11 test world.
#
#   powershell -ExecutionPolicy Bypass -File tests\perf\run_perf.ps1
#   powershell -ExecutionPolicy Bypass -File tests\perf\run_perf.ps1 -View 16 -Detail 16 -Tag wide
#
# -Workers N fixes the number of mesh worker processes; -Move also flies the camera for 600 frames.
# -Turn looks all the way round first, so everything within the distances is loaded.
# -Outside N turns the trial of outside-only meshes on (DAIKU_OUTSIDE_FACES=N: past N chunks).
# -World <folder> measures a copy of that world instead of the test world. Instead of the usual
# measurements, -Far runs far_probe.py (the cost of one region of far terrain), -DetailParts
# runs detail_probe.py (what a full-detail mesh is made of) and -OutsideParts runs
# outside_probe.py (full, outside and surface meshes of the same chunks; -Images: also pictures).
# -Look "name:x,y,z>x,y,z;..." runs look_probe.py: a picture of each view (the camera's place,
# then the place it looks at) as out\<Prefix>_<name>.png, with what was drawn; -Keep leaves the
# pictures of an earlier run with the same tag. -FarLook runs far_look_probe.py (the far terrain
# with other cell sizes and colours, from the same views). -First runs first_probe.py: how soon
# the first chunks are drawn after the click that opens the world, frames paced as in the editor
# (-Cold: the mesh workers are started only then, not in the menu; -Menu N: seconds in the menu).
# The settings folder is new for each run. The editor notes there what it found in the installed
# Minecraft jars, so the start measured is a second or later one; -FirstStart measures the very first.
# The numbers are printed and kept in tests\_work\perf_<Tag>\out\result.json.
param([string]$Tag = "default", [int]$View = 0, [int]$Detail = 0, [int]$Workers = 0, [switch]$Move, [switch]$Raw,
      [switch]$FirstStart, [string]$World = "", [switch]$Far, [switch]$DetailParts,
      [int]$Outside = -1, [switch]$OutsideParts, [switch]$Images, [switch]$Turn, [switch]$FarLook,
      [string]$Look = "", [string]$Prefix = "view", [switch]$Keep, [switch]$First, [switch]$Cold, [double]$Menu = 0)

function Stop-OrphanWorkers {
    # The chunk-mesh workers of a stopped run stay behind: stop the ones whose parent is gone.
    @(Get-CimInstance Win32_Process -Filter "Name='python.exe'") |
        Where-Object { $_.CommandLine -match "multiprocessing-fork" -and
            -not (Get-Process -Id $_.ParentProcessId -ErrorAction SilentlyContinue) } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
}

$tests = Split-Path $PSScriptRoot -Parent
$root = Split-Path $tests -Parent
$work = "$tests\_work\perf_$Tag"
if ($Keep) {
    # -Keep: the pictures of an earlier run with this tag stay (the world is copied afresh).
    Remove-Item -Recurse -Force "$work\world", "$work\settings" -ErrorAction SilentlyContinue
} else {
    Remove-Item -Recurse -Force $work -ErrorAction SilentlyContinue
}
New-Item -ItemType Directory -Force "$work\settings" | Out-Null
Copy-Item -Recurse $(if ($World) { $World } else { "$tests\fixtures\world_1.21.11" }) "$work\world"
Remove-Item "$work\world\session.lock" -ErrorAction SilentlyContinue
$options = @{ language = "ja" }
if ($View) { $options.view_distance = $View }
if ($Detail) { $options.detail_distance = $Detail }
Set-Content "$work\settings\options.json" ($options | ConvertTo-Json -Compress)
Remove-Item Env:DAIKU_SETTINGS_DIR -ErrorAction SilentlyContinue
$env:MCEDIT_SETTINGS_DIR = "$work\settings"
$env:PYTHONPATH = "$root\src"
$env:PYTHONUNBUFFERED = "1"
if ($Workers) { $env:PROBE_WORKERS = "$Workers" } else { Remove-Item Env:PROBE_WORKERS -ErrorAction SilentlyContinue }
if ($Outside -ge 0) { $env:DAIKU_OUTSIDE_FACES = "$Outside" } else { Remove-Item Env:DAIKU_OUTSIDE_FACES -ErrorAction SilentlyContinue }
if ($Look) { $env:PROBE_VIEWS = $Look; $env:PROBE_PREFIX = $Prefix }
$probe = if ($Far) { "far_probe.py" } elseif ($Look) { "look_probe.py" } elseif ($FarLook) { "far_look_probe.py" } elseif ($DetailParts) { "detail_probe.py" } elseif ($OutsideParts) { "outside_probe.py" } else { "perf_probe.py" }
$arguments = @("$PSScriptRoot\$probe", "$work\world", "$work\out")
if ($Move) { $arguments += "--move" }
if ($Turn) { $arguments += "--turn" }
if ($Images) { $arguments += "--images" }
if ($Cold) { $arguments += "--cold" }
if ($First) {
    # Twice: the first run notes what it reads from the game's jar (as the first start of the
    # editor does) and opens region files that were only just written (the copy: a virus
    # scanner looks at each of them first), the second is what every later start is like.
    $arguments[0] = "$PSScriptRoot\first_probe.py"
    if ($Menu) { $arguments += @("--menu", "$Menu") }
    Push-Location $root
    & "$root\.venv\Scripts\python.exe" -c "from daiku import versions; versions.installed()"
    foreach ($run in "first start", "later starts") {
        Remove-Item "$work\world\session.lock" -ErrorAction SilentlyContinue
        $json = & "$root\.venv\Scripts\python.exe" @arguments 2>&1 | Where-Object { "$_" -match "^\{" } | Select-Object -Last 1
        if (-not $json) { "$run`: no result"; continue }
        $r = $json | ConvertFrom-Json
        "$run`: opening $($r.open_s) s, first frame $($r.first_frame_s) s; chunk meshes 1: $($r.meshes_s.'1') s, " +
            "10: $($r.meshes_s.'10') s, 40: $($r.meshes_s.'40') s, 81: $($r.meshes_s.'81') s, 289: $($r.meshes_s.'289') s " +
            "(workers before the click: $($r.workers_before), $($r.workers_memory_menu.ws_total) MB)"
    }
    Pop-Location
    Stop-OrphanWorkers
    exit 0
}
if ($Far -or $Look -or $FarLook -or $DetailParts -or $OutsideParts) {
    Push-Location $root
    & "$root\.venv\Scripts\python.exe" @arguments 2>&1 | Where-Object { "$_" -match "^\{|Error|Traceback|^\s+File " }
    Pop-Location
    exit 0
}
Push-Location $root
if (-not $FirstStart) { & "$root\.venv\Scripts\python.exe" -c "from daiku import versions; versions.installed()" }
$lines = & "$root\.venv\Scripts\python.exe" @arguments 2>&1
Pop-Location
Remove-Item Env:PROBE_WORKERS -ErrorAction SilentlyContinue
Remove-Item Env:DAIKU_OUTSIDE_FACES -ErrorAction SilentlyContinue

Stop-OrphanWorkers

$json = $lines | Where-Object { "$_" -match "^\{" } | Select-Object -Last 1
if (-not $json) { $lines; exit 1 }
if ($Raw) { $json; exit 0 }
$r = $json | ConvertFrom-Json
"view $($r.view_distance) / detail $($r.detail_distance), $($r.meshes) meshes"
"meshes          : $($r.meshes_by_kind.full) full, $($r.meshes_by_kind.outside) outside, $($r.meshes_by_kind.surface) surface; $($r.mesh_vertices_M) M corners, $($r.mesh_bytes_MB) MB$(if ($null -ne $r.outside_from) { " (outside meshes past $($r.outside_from) chunks)" })"
if ($null -ne $r.turn_s) { "looking round   : $($r.turn_s) s more to load the rest ($($r.meshes_first_view) meshes in the first view)" }
"start-up        : import $($r.import_s) s + init $($r.init_s) s"
"menu            : $($r.mem_menu[0]) MB working set, frame $($r.menu_frame_ms) ms"
if ($null -ne $r.workers_menu) { "memory (workers): $($r.workers_menu.count) waiting in the menu, $($r.workers_menu.ws_total) MB (all but two stop after 30 s)" }
"world loaded    : first 40 meshes $($r.first_40_meshes_s) s, all $($r.all_meshes_s) s"
"workers         : $($r.workers_most[0]) ready at $($r.pool_ready_s) s, $($r.workers_most[1]) at $(if ($null -ne $r.extra_ready_s) { "$($r.extra_ready_s) s" } else { '- (not needed)' })"
if ($r.far_regions) { "far terrain     : $($r.far_regions) regions, $($r.far_MB) MB" }
"memory (main)   : $($r.mem_world[0]) MB working set, $($r.mem_world[1]) MB private"
"memory (workers): $($r.workers_after_load.count) right after loading, $($r.workers_after_load.ws_total) MB"
if ($null -ne $r.workers_idle) {
    "memory (workers): $($r.workers_idle.count) after $($r.idle_wait_s) s idle, $($r.workers_idle.ws_total) MB"
    "memory (total)  : $([math]::Round($r.mem_idle[0] + $r.workers_idle.ws_total)) MB working set when idle"
}
"frame (editor)  : $($r.editor_frame_ms) ms$(if ($null -ne $r.level_frame_ms) { "; looking out level: $($r.level_frame_ms) ms" })"
if ($Move) { "frame (flying)  : $($r.moving_frame_ms) ms" }
