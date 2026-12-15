# PyInstaller spec for Daiku Editor (Windows, one folder).
# Build with packaging\build.ps1; the result is dist\DaikuEditor\DaikuEditor.exe.
#
# One folder (not one file): pygame and SDL stay separate, replaceable DLLs
# as the LGPL asks (see THIRD_PARTY_NOTICES.md), and start-up needs no
# unpacking, which matters because every mesh worker process is the exe too.
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

ROOT = Path(SPECPATH).parent
SRC = ROOT / "src"

hidden = collect_submodules("daiku") + collect_submodules("OpenGL_accelerate") + [
    "OpenGL.platform.win32",
    "OpenGL.arrays.numpymodule",
    "OpenGL.arrays.ctypesarrays",
    "OpenGL.arrays.ctypespointers",
    "OpenGL.arrays.numbers",
    "OpenGL.arrays.strings",
    "OpenGL.arrays.lists",
    "OpenGL.arrays.nones",
]

a = Analysis(
    [str(ROOT / "packaging" / "launcher.py")],
    pathex=[str(SRC)],
    datas=[(str(SRC / "daiku" / "data"), "daiku/data")],
    hiddenimports=hidden,
    # ssl, _hashlib: OpenSSL (6 MB). The editor uses no network, and hashlib's
    # sha1 and the others are built into Python itself.
    excludes=["matplotlib", "scipy", "pandas", "IPython", "pytest", "PyInstaller", "ssl", "_ssl", "_hashlib"],
    noarchive=False,
)


def _where(entry):
    """(folder, file name in lower case) of a collected file inside the package."""
    place = Path(entry[0])
    return place.parent.as_posix(), place.name.lower()


# Files nothing loads (about 8 MB):
# - pygame's DLLs are collected twice, next to pygame's modules (found as what
#   those modules link to) and at the top (pygame's own hook). Windows loads
#   the copy next to the module, so the top copy of the same file goes -
#   unless something outside pygame names it too: Tk's tcl86t.dll needs
#   zlib1.dll, and tkinter is loaded before pygame.
# - OpenGL/DLLS is GLUT and GLE, which the editor does not use, and
#   MSVCR100.dll is there only for them.
_pygame_dlls = {name for folder, name in map(_where, a.binaries) if folder == "pygame" and name.endswith(".dll")}


def _names_in(path, names):
    """Which of these DLL names a binary names (they are plain text in its import table)."""
    try:
        data = Path(path).read_bytes().lower()
    except OSError:
        return set(names)  # cannot tell: keep them all
    return {name for name in names if name.encode("ascii") in data}


_unused_copies = set(_pygame_dlls)
_to_read = [entry for entry in a.binaries
            if _where(entry)[0] not in ("pygame", "OpenGL/DLLS") and _where(entry)[1] not in _pygame_dlls]
while _to_read:
    _needed = set()
    for entry in _to_read:
        _needed |= _names_in(entry[1], _unused_copies)
    _unused_copies -= _needed
    # What is kept may name others in turn.
    _to_read = [entry for entry in a.binaries if _where(entry) in {(".", name) for name in _needed}]


def _is_loaded(entry):
    folder, name = _where(entry)
    if folder == "." and name in _unused_copies:
        return False
    if folder == "OpenGL/DLLS" or name == "msvcr100.dll":
        return False
    return True


a.binaries = [entry for entry in a.binaries if _is_loaded(entry)]
a.datas = [entry for entry in a.datas if _is_loaded(entry)]
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="DaikuEditor",
    console=False,
    upx=False,
    version=str(ROOT / "packaging" / "version_info.txt"),
    icon=str(ROOT / "packaging" / "DaikuEditor.ico"),  # made by packaging\make_icon.py
)
coll = COLLECT(exe, a.binaries, a.datas, name="DaikuEditor", upx=False)
