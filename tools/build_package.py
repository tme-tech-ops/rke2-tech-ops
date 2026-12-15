#!/usr/bin/env python3
"""Builds the one-upload package from the two release zips.

  build_package.py <rke2-tech-ops-multi-node.zip> <edge-cloudinit-utility-vm.zip> <out dir>

Writes <out dir>/rke2-tech-ops-multi-node-<version>-all.zip:

  manifest.yaml                                names, revisions, main files, checksums
  blueprints/rke2-tech-ops-multi-node-<version>.zip
  blueprints/edge-cloudinit-utility-vm-<version>.zip

The Dell Automation Platform uploads both blueprints from it, with the names and
revisions in the manifest. Use the zips attached to the releases: if a catalog
already has the utility revision, the platform keeps that one without a message,
so a package with a different utility under the same revision would go unnoticed.

Names and revisions come from the zips themselves (the top folder and the version
label). The build stops if the utility isn't the one rke2-tech-ops-multi-node asks for
by default, or if a zip doesn't have the layout the platform needs. Needs PyYAML.
The standalone blueprint creates no VM, so it has no utility and its own zip.
"""
import hashlib
import sys
import zipfile
from pathlib import Path, PurePosixPath

import yaml


class PackageError(Exception):
    pass


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def read_blueprint(path):
    """Name, version, main file and content of one release zip."""
    path = Path(path)
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        tops = {PurePosixPath(name).parts[0] for name in names}
        if len(tops) != 1:
            raise PackageError(f"{path.name}: needs exactly one top folder, has {sorted(tops)}")
        name = tops.pop()
        if path.stem != name:
            raise PackageError(f"{path.name}: the file name doesn't match the top folder '{name}'")
        mains = [n for n in names if PurePosixPath(n).parent == PurePosixPath(name) and n.endswith(".yaml")]
        if len(mains) != 1:
            raise PackageError(f"{path.name}: needs exactly one main .yaml in {name}/, has {sorted(mains)}")
        main_file = mains[0]
        main = yaml.safe_load(archive.read(main_file))
        try:
            version = str(main["labels"]["version"]["values"][0])
        except (KeyError, IndexError, TypeError):
            raise PackageError(f"{path.name}: {main_file} has no version label")
        changelog = archive.read(f"{name}/CHANGELOG.md").decode() if f"{name}/CHANGELOG.md" in names else ""
        latest = next((line.split()[1] for line in changelog.splitlines() if line.startswith("## ")), None)
        if latest != version:
            raise PackageError(f"{path.name}: version label {version}, but the changelog's latest entry is {latest}")
        inputs = {}
        if f"{name}/multi-node/deploy_inputs.yaml" in names:
            inputs = yaml.safe_load(archive.read(f"{name}/multi-node/deploy_inputs.yaml")).get("inputs") or {}
    return {"name": name, "version": version, "main_file": PurePosixPath(main_file).name,
            "data": path.read_bytes(), "inputs": inputs}


def check_pin(main, utility):
    """The main blueprint must ask for exactly this utility by default."""
    for field, wanted in (("utility_blueprint_id", utility["name"]),
                          ("utility_blueprint_revision", utility["version"])):
        default = (main["inputs"].get(field) or {}).get("default")
        if str(default) != wanted:
            raise PackageError(f"{main['name']} {main['version']} asks for {field} '{default}', "
                               f"but the utility zip is '{wanted}'")


def build(main_zip, utility_zip, out_dir):
    main, utility = read_blueprint(main_zip), read_blueprint(utility_zip)
    check_pin(main, utility)
    entries, files = [], {}
    for blueprint in (main, utility):  # the upload form preselects the first one
        archive = f"blueprints/{blueprint['name']}-{blueprint['version']}.zip"
        files[archive] = blueprint["data"]
        entries.append({"id": blueprint["name"], "revision": blueprint["version"],
                        "title": blueprint["name"], "archive": archive,
                        "application_file_name": blueprint["main_file"],
                        "checksum": f"sha256:{sha256(blueprint['data'])}"})
    out = Path(out_dir) / f"{main['name']}-{main['version']}-all.zip"
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as package:
        package.writestr("manifest.yaml", yaml.safe_dump({"blueprints": entries}, sort_keys=False))
        for archive, data in files.items():
            package.writestr(archive, data)
    verify(out)
    return out, entries


def verify(path):
    """Reads the package back: every manifest entry is there, with its checksum."""
    with zipfile.ZipFile(path) as package:
        entries = yaml.safe_load(package.read("manifest.yaml"))["blueprints"]
        if sorted(package.namelist()) != sorted(["manifest.yaml"] + [e["archive"] for e in entries]):
            raise PackageError(f"{path.name}: the content doesn't match its manifest")
        for entry in entries:
            if entry["checksum"] != f"sha256:{sha256(package.read(entry['archive']))}":
                raise PackageError(f"{path.name}: wrong checksum for {entry['archive']}")


def main():
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    try:
        out, entries = build(*sys.argv[1:])
    except (PackageError, OSError, zipfile.BadZipFile, yaml.YAMLError) as err:
        sys.exit(f"Not built: {err}")
    print(out)
    for entry in entries:
        print(f"  {entry['id']} {entry['revision']} {entry['checksum']}")


if __name__ == "__main__":
    main()
