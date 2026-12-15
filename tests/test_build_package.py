import importlib.util
import tempfile
import unittest
import zipfile
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("build_package", ROOT / "tools/build_package.py")
build_package = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build_package)


class BuildPackageTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)

    def blueprint(self, name, version, changelog=None, pin=None, file_name=None, main=None):
        path = self.dir / f"{file_name or name}.zip"
        with zipfile.ZipFile(path, "w") as z:
            z.writestr(f"{name}/{main or name}.yaml", yaml.safe_dump({"labels": {"version": {"values": [version]}}}))
            z.writestr(f"{name}/CHANGELOG.md", f"# Changelog\n\n## {changelog or version} - 2026-01-01\n\n## 0.1\n")
            if pin:
                z.writestr(f"{name}/multi-node/deploy_inputs.yaml", yaml.safe_dump({"inputs": {
                    "utility_blueprint_id": {"default": pin[0]},
                    "utility_blueprint_revision": {"default": pin[1]}}}))
        return path

    def test_package_content(self):
        cluster, util = self.blueprint("rke2", "1.3.0.0", pin=("util", "1.3.0.0"), main="rke2_main"), self.blueprint("util", "1.3.0.0")
        out, _ = build_package.build(cluster, util, self.dir / "out")
        self.assertEqual("rke2-1.3.0.0-all.zip", out.name)
        with zipfile.ZipFile(out) as z:
            entries = yaml.safe_load(z.read("manifest.yaml"))["blueprints"]
            self.assertEqual([("rke2", "1.3.0.0", "rke2_main.yaml"), ("util", "1.3.0.0", "util.yaml")],
                             [(e["id"], e["revision"], e["application_file_name"]) for e in entries])
            self.assertEqual(util.read_bytes(), z.read(entries[1]["archive"]))

    def refused(self, text, cluster, util):
        with self.assertRaisesRegex(build_package.PackageError, text):
            build_package.build(cluster, util, self.dir / "out")
        self.assertFalse((self.dir / "out").exists())

    def test_wrong_utility_revision(self):
        self.refused("utility_blueprint_revision '1.2.0.0'",
                     self.blueprint("rke2", "1.3.0.0", pin=("util", "1.2.0.0")), self.blueprint("util", "1.3.0.0"))

    def test_wrong_utility_name(self):
        self.refused("utility_blueprint_id 'other'",
                     self.blueprint("rke2", "1.3.0.0", pin=("other", "1.3.0.0")), self.blueprint("util", "1.3.0.0"))

    def test_version_label_and_changelog_differ(self):
        self.refused("latest entry is 1.2.0.0",
                     self.blueprint("rke2", "1.3.0.0", pin=("util", "1.3.0.0"), changelog="1.2.0.0"),
                     self.blueprint("util", "1.3.0.0"))

    def test_renamed_zip(self):
        self.refused("doesn't match the top folder",
                     self.blueprint("rke2", "1.3.0.0", pin=("util", "1.3.0.0"), file_name="rke2-main"),
                     self.blueprint("util", "1.3.0.0"))

    def test_two_main_files(self):
        # The repo has two entry points; a zip with both would let the platform pick the wrong one.
        cluster = self.blueprint("rke2", "1.3.0.0", pin=("util", "1.3.0.0"))
        with zipfile.ZipFile(cluster, "a") as z:
            z.writestr("rke2/other.yaml", "x: 1")
        self.refused("exactly one main", cluster, self.blueprint("util", "1.3.0.0"))


if __name__ == "__main__":
    unittest.main()
