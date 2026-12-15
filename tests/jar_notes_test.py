"""The installed Minecraft jars are read once and noted in the settings folder;
a later start reads only the jars that changed. Arg: out (a made-up .minecraft
is built there, the real one is not touched)."""
import json
import os
import shutil
import sys
import zipfile
from pathlib import Path


def make_jar(versions_folder, folder_name, world_version=None, name=None, version_json=None, padding=0):
    folder = versions_folder / folder_name
    folder.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(folder / f"{folder_name}.jar", "w") as archive:
        archive.writestr("assets/minecraft/blockstates/stone.json", "{}" + " " * padding)
        if world_version is not None:
            archive.writestr("version.json", json.dumps({"name": name or folder_name, "world_version": world_version}))
    if version_json is not None:
        (folder / f"{folder_name}.json").write_text(json.dumps(version_json), encoding="utf-8")


def main():
    out = Path(sys.argv[1])
    shutil.rmtree(out, ignore_errors=True)
    appdata, settings = out / "appdata", out / "settings"
    versions_folder = appdata / ".minecraft" / "versions"
    os.environ["APPDATA"] = str(appdata)
    os.environ.pop("DAIKU_SETTINGS_DIR", None)
    os.environ["MCEDIT_SETTINGS_DIR"] = str(settings)
    os.environ.pop("DAIKU_MINECRAFT_JAR", None)
    os.environ.pop("MCEDIT_MINECRAFT_JAR", None)
    from daiku import versions
    fails = []

    def check(name, ok, info=""):
        print(("PASS " if ok else "FAIL ") + name, info, flush=True)
        if not ok:
            fails.append(name)

    make_jar(versions_folder, "1.20.1", 3465)
    make_jar(versions_folder, "1.21.11", 4671)
    make_jar(versions_folder, "1.12.2", version_json={"id": "1.12.2"})
    make_jar(versions_folder, "1.12.2-forge-jar", version_json={"id": "1.12.2-forge-jar", "inheritsFrom": "1.12.2"})
    (versions_folder / "1.16.5-forge").mkdir()  # a modded profile: no jar of its own
    (versions_folder / "1.16.5-forge" / "1.16.5-forge.json").write_text("{}", encoding="utf-8")
    (versions_folder / "version_manifest_v2.json").write_text("{}", encoding="utf-8")  # a file, not a version

    reads = []
    read_jar = versions._read_jar

    def counted(folder):
        reads.append(folder.name)
        return read_jar(folder)
    versions._read_jar = counted

    def scan():
        reads.clear()
        versions.refresh()
        return {(jar.path.parent.name, jar.name, jar.data_version) for jar in versions.installed()}

    expected = {("1.20.1", "1.20.1", 3465), ("1.21.11", "1.21.11", 4671),
                ("1.12.2", "1.12.2", 1343), ("1.12.2-forge-jar", "1.12.2", 1343)}
    notes_file = settings / "installed_jars.json"

    found = scan()
    check("first start: every jar is read", found == expected and sorted(reads) == sorted(n for n, _, _ in expected),
          (found, reads))
    check("the notes are written to the settings folder", notes_file.is_file()
          and len(json.loads(notes_file.read_text(encoding="utf-8"))["jars"]) == 4)
    check("the jar for drawing is the newest tested one", versions.newest_supported_jar().name == "1.21.11")

    found = scan()
    check("second start: no jar is read, same result", found == expected and reads == [], (found, reads))
    written = notes_file.stat().st_mtime_ns
    scan()
    check("unchanged notes are not written again", notes_file.stat().st_mtime_ns == written)

    make_jar(versions_folder, "1.20.1", 3463, name="1.20", padding=40)  # the launcher replaced the jar
    found = scan()
    check("a changed jar is read again, the others are not",
          ("1.20.1", "1.20", 3463) in found and len(found) == 4 and reads == ["1.20.1"], (found, reads))

    make_jar(versions_folder, "1.19.4", 3337)
    found = scan()
    check("a new version is read, the others are not",
          ("1.19.4", "1.19.4", 3337) in found and len(found) == 5 and reads == ["1.19.4"], (found, reads))

    (versions_folder / "1.12.2-forge-jar" / "1.12.2-forge-jar.json").write_text(
        json.dumps({"id": "1.12.2-forge-jar", "inheritsFrom": "1.12.1", "note": "changed"}), encoding="utf-8")
    found = scan()
    check("a changed version .json is read again",
          ("1.12.2-forge-jar", "1.12.1", 1241) in found and reads == ["1.12.2-forge-jar"], (found, reads))

    shutil.rmtree(versions_folder / "1.19.4")
    found = scan()
    noted = json.loads(notes_file.read_text(encoding="utf-8"))["jars"]
    check("a removed version is gone from the result and the notes",
          len(found) == 4 and not any("1.19.4" in key for key in noted) and reads == [], (found, reads))

    (versions_folder / "1.18.2").mkdir()
    (versions_folder / "1.18.2" / "1.18.2.jar").write_bytes(b"not a zip file")
    found = scan()
    first = list(reads)
    scan()
    check("an unreadable jar is skipped and tried again next time",
          len(found) == 4 and first == ["1.18.2"] and reads == ["1.18.2"], (found, first, reads))
    shutil.rmtree(versions_folder / "1.18.2")

    notes_file.write_text("{ broken", encoding="utf-8")
    found = scan()
    check("broken notes: every jar is read again and the notes are repaired",
          len(found) == 4 and len(reads) == 4 and len(json.loads(notes_file.read_text(encoding="utf-8"))["jars"]) == 4,
          (found, reads))

    data = json.loads(notes_file.read_text(encoding="utf-8"))
    data["key"] = "another build"
    for note in data["jars"].values():
        note["data_version"] = 1
    notes_file.write_text(json.dumps(data), encoding="utf-8")
    found = scan()
    check("notes of another build are not used", len(reads) == 4 and all(v != 1 for _, _, v in found), (found, reads))

    data = json.loads(notes_file.read_text(encoding="utf-8"))
    for note in data["jars"].values():
        note["data_version"] = "4671"
    notes_file.write_text(json.dumps(data), encoding="utf-8")
    found = scan()
    check("notes with a wrong kind of value are not used",
          len(reads) == 4 and all(isinstance(v, int) for _, _, v in found), (found, reads))

    shutil.rmtree(appdata / ".minecraft")
    found = scan()
    check("no .minecraft: nothing installed, no error", found == set() and versions.newest_supported_jar() is None)
    print("FAILS", fails, flush=True)


if __name__ == "__main__":
    main()
