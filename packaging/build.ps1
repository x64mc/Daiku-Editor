# Build the Windows package of Daiku Editor.
#   powershell -ExecutionPolicy Bypass -File packaging\build.ps1
# Result: dist\DaikuEditor\ (run DaikuEditor.exe) and dist\DaikuEditor-<version>-alpha-win64.zip
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$python = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) { throw "No .venv found: create it and install the project first (see README)." }

$version = & $python -c "import sys; sys.path.insert(0, 'src'); import daiku; print(daiku.__version__)"
Write-Host "Building Daiku Editor $version"

& $python -m PyInstaller --noconfirm --clean --distpath dist --workpath build\pyinstaller packaging\daiku_editor.spec
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }

$app = Join-Path $root "dist\DaikuEditor"
# Documents next to the exe.
Copy-Item LICENSE, THIRD_PARTY_NOTICES.md, README.md, README.ja.md, FEATURES.md, FEATURES.ja.md -Destination $app -Force
# The Japanese read-me (named by pattern: Windows PowerShell 5.1 misreads
# non-ASCII text in a script saved without a BOM).
Get-ChildItem packaging\*.txt | Where-Object Name -ne "version_info.txt" | Copy-Item -Destination $app -Force
# The Japanese operation guide (HTML), the same way.
Get-ChildItem packaging\*.html | Copy-Item -Destination $app -Force

# License texts of the bundled libraries and of Python itself.
$licenses = Join-Path $app "licenses"
New-Item -ItemType Directory -Force $licenses | Out-Null
& $python -c @"
import importlib.metadata as md, pathlib, shutil, sys
out = pathlib.Path(sys.argv[1])
for dist in ('pygame', 'PyOpenGL', 'PyOpenGL-accelerate', 'nbtlib', 'numpy'):
    d = md.distribution(dist)
    for f in d.files or []:
        name = f.name.upper()
        if name.startswith(('LICENSE', 'COPYING', 'NOTICE')) or 'LICENSES' in str(f).upper():
            src = pathlib.Path(d.locate_file(f))
            if src.is_file():
                target = out / dist / str(f).split('.dist-info/', 1)[-1]
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(src, target)
# Wheels that ship no license file in their dist-info.
import pygame, OpenGL
lgpl = pathlib.Path(pygame.__file__).parent / 'docs' / 'generated' / 'LGPL.txt'
if lgpl.is_file():
    (out / 'pygame').mkdir(exist_ok=True)
    shutil.copy(lgpl, out / 'pygame' / 'LGPL.txt')
(out / 'PyOpenGL').mkdir(exist_ok=True)
(out / 'PyOpenGL' / 'LICENSE.txt').write_text(
    'PyOpenGL ' + OpenGL.__version__ + ' is distributed under a BSD-style license.\n'
    'Full text: https://github.com/mcfletch/pyopengl/blob/master/license.txt\n', encoding='utf-8')
py = pathlib.Path(sys.base_prefix) / 'LICENSE.txt'
if py.is_file():
    (out / 'Python').mkdir(exist_ok=True)
    shutil.copy(py, out / 'Python' / 'LICENSE.txt')
"@ $licenses

$zip = Join-Path $root "dist\DaikuEditor-$version-alpha-win64.zip"
if (Test-Path $zip) { Remove-Item $zip }
Compress-Archive -Path $app -DestinationPath $zip -CompressionLevel Optimal
$size = [math]::Round((Get-Item $zip).Length / 1MB, 1)
Write-Host "Done: $app"
Write-Host "Zip:  $zip ($size MB)"
