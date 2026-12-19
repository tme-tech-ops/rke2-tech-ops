"""The VM-side scripts, run under dash and bash with stand-ins for ctx, sudo, curl, systemctl and the installer.

    python3 -m unittest discover -s tests
"""
import hashlib
import os
import shutil
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SHELLS = [s for s in ("dash", "bash") if shutil.which(s)]

STUBS = {
    # ctx: log lines and runtime properties go to files; workflow-id from the test.
    "ctx": r'''#!/bin/sh
case "$1" in
  logger) shift; printf '%s %s\n' "$1" "$2" >> "$STUB_DIR/log" ;;
  workflow-id) printf '%s\n' "${CTX_WORKFLOW:-install}" ;;
  # download-resource <path>: the blueprint's file, copied where ctx would put it.
  download-resource) cp "$CTX_RESOURCES/$2" "$STUB_DIR/dl-$(basename "$2")" && printf '%s\n' "$STUB_DIR/dl-$(basename "$2")" ;;
  # A read (no value) prints CTX_READ_<property, dots as underscores>, like the recorded value.
  instance) if [ $# -ge 4 ]; then printf '%s=%s\n' "$3" "$4" >> "$STUB_DIR/props"
            else eval "printf '%s' \"\${CTX_READ_$(printf '%s' "$3" | tr '.' '_'):-}\""; fi ;;
esac
''',
    "sudo": '#!/bin/sh\n[ "$1" = "-E" ] && shift\nexec "$@"\n',
    "hostname": '#!/bin/sh\necho 10.0.0.5\n',
    # systemctl is-active --quiet <unit>: active when the unit is in $ACTIVE
    "systemctl": '#!/bin/sh\nfor u in $ACTIVE; do [ "$u" = "$3" ] && exit 0; done\nexit 3\n',
    # curl <flags> URL -o file: serves $STUB_DIR/www/<basename of URL>; fails for a missing file
    "curl": r'''#!/bin/sh
out=""; url=""
while [ $# -gt 0 ]; do
  case "$1" in -o) out="$2"; shift 2 ;; -u|--retry) shift 2 ;; http*) url="$1"; shift ;; *) shift ;; esac
done
f="$STUB_DIR/www/$(basename "$url")"
[ -f "$f" ] || exit 22
if [ -n "$out" ]; then cp "$f" "$out"; else cat "$f"; fi
''',
}

# The fake installer records each argument on its own line, and some settings.
FAKE_INSTALLER = r'''#!/bin/sh
SCRIPT_VERSION="__VERSION__"
: > "$STUB_DIR/args"
for a in "$@"; do printf '%s\n' "$a" >> "$STUB_DIR/args"; done
for n in RKE2_VERSION CLUSTER_CIDR PVC_DATA KUBELET_DATA RKE2_DATA RKE2_DATA_DIR REG_PASS JOIN_TOKEN TLS_SAN RKE2_FORCE_ONLINE CLUSTER_NAME INGRESS_CONTROLLER OFFLINE_MODE; do
  eval "v=\${$n-<unset>}"; printf '%s=%s\n' "$n" "$v" >> "$STUB_DIR/seen"
done
exit "${FAKE_RC:-0}"
'''


class Bed:
    """A temporary HOME and stub PATH. run() executes a script under a shell with exported settings."""

    def __init__(self):
        self.dir = Path(tempfile.mkdtemp())
        self.home = self.dir / "home"
        self.bin = self.dir / "bin"
        self.www = self.dir / "www"
        for d in (self.home, self.bin, self.www):
            d.mkdir()
        for name, body in STUBS.items():
            (self.bin / name).write_text(body)
            (self.bin / name).chmod(0o755)
        self.installer("2.1.0")

    def installer(self, version):
        """The fake ~/rke2_installer.sh, as the given release (its SCRIPT_VERSION line)."""
        (self.home / "rke2_installer.sh").write_text(FAKE_INSTALLER.replace("__VERSION__", version))
        (self.home / "rke2_installer.sh").chmod(0o755)

    def run(self, shell, script, settings, workflow="install", active=""):
        # Like the fabric plugin: the script sits beside env-<script>, which it must delete.
        workdir = self.dir / "scripts"
        workdir.mkdir(exist_ok=True)
        copy = workdir / Path(script).name
        shutil.copy(ROOT / script, copy)
        (workdir / ("env-" + copy.name)).write_text("x")
        for f in ("args", "seen", "log", "props", "docker"):
            (self.dir / f).unlink(missing_ok=True)
        environ = {"PATH": f"{self.bin}:/usr/bin:/bin", "HOME": str(self.home), "STUB_DIR": str(self.dir),
                   "CTX_WORKFLOW": workflow, "ACTIVE": active, "CTX_RESOURCES": str(ROOT)}
        environ.update(settings)
        proc = subprocess.run([shell, str(copy)], env=environ, cwd=self.dir, capture_output=True, text=True)
        self.env_file_left = (workdir / ("env-" + copy.name)).exists()
        return proc.returncode

    def read(self, name):
        p = self.dir / name
        return p.read_text() if p.exists() else ""

    def package(self, images=True, **versions):
        """An extracted offline package: its list of versions and, unless images is False, its image archive."""
        names = {"rke2": "RKE2 Version", "velero": "Velero Version", "velero_plugin": "Velero AWS Plugin Version",
                 "prometheus": "Prometheus Stack Version", "chart": "Fluent Bit Chart Version", "fluent": "Fluent Bit Version"}
        (self.home / "rke2-save-version.txt").write_text(
            "# RKE2 Installer Save Archive\n" + "".join(f"# {names[k]}: {v}\n" for k, v in versions.items()) + "# CNI Type: canal\n")
        tools = self.home / "rke2-install/rke2-utilities"
        shutil.rmtree(tools, ignore_errors=True)
        tools.mkdir(parents=True)
        (tools / "image_pull_push.sh").write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$STUB_DIR/docker"\nexit "${DOCKER_RC:-0}"\n')
        (tools / "image_pull_push.sh").chmod(0o755)
        if images:
            (tools / "container_images_20260101.tar.gz").write_text("x")

    def args(self):
        return self.read("args").splitlines()

    def seen(self):
        return dict(line.split("=", 1) for line in self.read("seen").splitlines())

    def close(self):
        shutil.rmtree(self.dir)


# What every installer passes whole: shell syntax but no quote, backslash, whitespace or glob.
AWKWARD = "p@ss$HOME`id`!&;|(#:x"
# What rke2_app.sh refuses with installer v1.3.1 and older (registries.yaml unescaped, the image push unquoted).
# v1.3.2 and later pass them whole (R12).
REFUSED = ["Zq9\"x", "Zq9\\x", "Zq9 x", "Zq9\tx", "Zq9*x", "Zq9?x", "Zq9[x"]
# v1.3.2 and later take all but the tab: a control character is refused (images-pull-push v1.2.0 refuses it too).
WHOLE = [pw for pw in REFUSED if "\t" not in pw]
# Spec 21's full test password without the single quote, which the plugin's export line can't carry.
FULL = "Aa1 !\"#$%&()*+,-./:;<=>?@[\\]^_`{|}~"


class StandaloneAppTests(unittest.TestCase):
    script = "tech-ops/scripts/rke2_app.sh"

    def setUp(self):
        self.bed = Bed()

    def tearDown(self):
        self.bed.close()

    def run_app(self, shell, workflow="install", **settings):
        return self.bed.run(shell, self.script, settings, workflow)

    def test_tasks(self):
        reg = {"REG_URL": "reg.example.com:443", "REG_USER": "admin", "REG_PASS": AWKWARD}
        cases = [
            ({"RUN_ARG": "install"}, ["install"]),
            ({"RUN_ARG": "install", "TLS_SAN": "rke2.example.com", **reg},
             ["install", "-tls-san", "rke2.example.com", "-registry", "reg.example.com:443", "admin", AWKWARD]),
            ({"RUN_ARG": "install push", **reg}, ["install", "push", "-registry", "reg.example.com:443", "admin", AWKWARD]),
            ({"RUN_ARG": "push", "TLS_SAN": "rke2.example.com", **reg}, ["push", "-registry", "reg.example.com:443", "admin", AWKWARD]),
            ({"RUN_ARG": "save", "TLS_SAN": "rke2.example.com", **reg}, ["save"]),
            ({"RUN_ARG": "install velero", **reg}, ["install", "velero"]),
            ({"RUN_ARG": "install monitoring", "TLS_SAN": "x.example.com"}, ["install", "monitoring"]),
            ({"RUN_ARG": "uninstall", **reg}, ["uninstall"]),
            ({"RUN_ARG": "join", "JOIN_MODE": "server", "JOIN_SERVER": "10.0.0.9", "JOIN_TOKEN": "K10a b*",
              "TLS_SAN": "rke2.example.com", **reg},
             ["join", "server", "10.0.0.9", "K10a b*", "-tls-san", "rke2.example.com", "-registry",
              "reg.example.com:443", "admin", AWKWARD]),
            ({"RUN_ARG": "join", "JOIN_MODE": "agent", "JOIN_SERVER": "10.0.0.9", "JOIN_TOKEN": "K10x",
              "TLS_SAN": "rke2.example.com"}, ["join", "agent", "10.0.0.9", "K10x"]),
            ({"RUN_ARG": "None", "TLS_SAN": "None", "REG_URL": "None"}, ["install"]),
        ]
        for shell in SHELLS:
            for settings, expected in cases:
                with self.subTest(shell=shell, task=settings["RUN_ARG"]):
                    self.assertEqual(self.run_app(shell, **settings), 0, self.bed.read("log"))
                    self.assertEqual(self.bed.args(), expected)
                    self.assertFalse(self.bed.env_file_left)
                    self.assertNotIn(AWKWARD, self.bed.read("log"))
                    self.assertNotIn("K10a b*", self.bed.read("log"))
                    seen = self.bed.seen()
                    self.assertEqual(seen["REG_PASS"], "<unset>")
                    self.assertEqual(seen["JOIN_TOKEN"], "<unset>")

    def test_refusals(self):
        cases = [
            {"RUN_ARG": "push"},
            {"RUN_ARG": "install push"},
            {"RUN_ARG": "install", "REG_URL": "reg.example.com:443", "REG_USER": "admin", "REG_PASS": "None"},
            {"RUN_ARG": "join", "JOIN_MODE": "", "JOIN_SERVER": "x.example.com", "JOIN_TOKEN": "K10"},
            {"RUN_ARG": "join", "JOIN_MODE": "server", "JOIN_SERVER": "", "JOIN_TOKEN": "K10"},
            {"RUN_ARG": "join", "JOIN_MODE": "agent", "JOIN_SERVER": "x.example.com", "JOIN_TOKEN": "None"},
            {"RUN_ARG": "upgrade"},
        ]
        for shell in SHELLS:
            for settings in cases:
                with self.subTest(shell=shell, settings=settings):
                    self.assertEqual(self.run_app(shell, **settings), 1)
                    self.assertEqual(self.bed.args(), [])

    def test_uninstall_task_only_in_install(self):
        for shell in SHELLS:
            for workflow in ("update", "heal"):
                with self.subTest(shell=shell, workflow=workflow):
                    self.assertEqual(self.run_app(shell, workflow, RUN_ARG="uninstall"), 0)
                    self.assertEqual(self.bed.args(), [])

    def test_reinstall_reruns_install(self):
        for shell in SHELLS:
            self.assertEqual(self.run_app(shell, "update", RUN_ARG="install"), 0)
            self.assertEqual(self.bed.args(), ["install"])

    def test_registry_password_refusals(self):
        for version in ("1.3.1", "1.0.0", ""):
            self.bed.installer(version)
            self.check_refusals(version)

    def test_registry_password_whole_on_v132_and_later(self):
        for version in ("1.3.2", "1.4.0", "1.10.0", "2.1.0"):
            self.bed.installer(version)
            for shell in SHELLS:
                for pw in WHOLE + [FULL, " Aa1 x ", "--help"]:
                    with self.subTest(version=version, shell=shell, pw=pw):
                        rc = self.run_app(shell, RUN_ARG="install", REG_URL="reg.example.com:443", REG_USER="u", REG_PASS=pw)
                        self.assertEqual(rc, 0, self.bed.read("log"))
                        self.assertEqual(self.bed.args(), ["install", "-registry", "reg.example.com:443", "u", pw])
                        self.assertNotIn(pw, self.bed.read("log"))
                for pw in ("Aa1\nx", "Aa1\tx", "Aa1\x01x"):
                    with self.subTest(version=version, shell=shell, pw=pw):
                        rc = self.run_app(shell, RUN_ARG="install", REG_URL="reg.example.com:443", REG_USER="u", REG_PASS=pw)
                        self.assertEqual(rc, 1)
                        self.assertEqual(self.bed.args(), [])
                        self.assertIn("control character", self.bed.read("log"))

    def check_refusals(self, version):
        for shell in SHELLS:
            for task in ("install", "push", "join"):
                for pw in REFUSED:
                    with self.subTest(version=version, shell=shell, task=task, pw=pw):
                        rc = self.run_app(shell, RUN_ARG=task, JOIN_MODE="agent", JOIN_SERVER="x.example.com",
                                          JOIN_TOKEN="K10", REG_URL="reg.example.com:443", REG_USER="u", REG_PASS=pw)
                        self.assertEqual(rc, 1)
                        self.assertEqual(self.bed.args(), [])
                        self.assertNotIn(pw, self.bed.read("log"))
            # save doesn't use the registry, so its password isn't checked
            self.assertEqual(self.run_app(shell, RUN_ARG="save", REG_URL="reg.example.com:443", REG_USER="u",
                                          REG_PASS="a b"), 0)

    def test_installer_failure_is_exit_1(self):
        for shell in SHELLS:
            with self.subTest(shell=shell):
                self.assertEqual(self.run_app(shell, RUN_ARG="install", FAKE_RC="7"), 1)
                self.assertIn("exit code 7", self.bed.read("log"))

    def test_settings_pass_through(self):
        for shell in SHELLS:
            self.run_app(shell, RUN_ARG="install", RKE2_VERSION="v1.34.5+rke2r1", CLUSTER_NAME="edge-lab",
                         RKE2_FORCE_ONLINE="true")
            seen = self.bed.seen()
            self.assertEqual(seen["RKE2_VERSION"], "v1.34.5+rke2r1")
            self.assertEqual(seen["RKE2_FORCE_ONLINE"], "true")
            self.assertEqual(seen["TLS_SAN"], "<unset>")


class MultiNodeAppTests(unittest.TestCase):
    script = "multi-node/scripts/rke2_app.sh"
    server_only = {"CLUSTER_CIDR": "10.42.0.0/16", "PVC_DATA": "/opt/pvc", "INGRESS_CONTROLLER": "traefik"}

    def setUp(self):
        self.bed = Bed()

    def tearDown(self):
        self.bed.close()

    def test_roles(self):
        reg = {"REG_URL": "reg.example.com:443", "REG_USER": "admin", "REG_PASS": AWKWARD}
        join = {"JOIN_SERVER": "10.0.0.5", "JOIN_TOKEN": "K10abc::server:def"}
        cases = [
            ({"ROLE": "cp1"}, ["install"]),
            ({"ROLE": "cp1", "PUSH_IMAGES": "true"}, ["install"]),
            ({"ROLE": "cp1", "PUSH_IMAGES": "true", "TLS_SAN": "rke2.example.com", **reg},
             ["install", "push", "-tls-san", "rke2.example.com", "-registry", "reg.example.com:443", "admin", AWKWARD]),
            ({"ROLE": "cp1", "PUSH_IMAGES": "false", **reg}, ["install", "-registry", "reg.example.com:443", "admin", AWKWARD]),
            ({"ROLE": "cp", **join}, ["join", "server", "10.0.0.5", "K10abc::server:def"]),
            ({"ROLE": "cp", "TLS_SAN": "rke2.example.com", **join, **reg},
             ["join", "server", "rke2.example.com", "K10abc::server:def", "-tls-san", "rke2.example.com",
              "-registry", "reg.example.com:443", "admin", AWKWARD]),
            ({"ROLE": "agent", "TLS_SAN": "rke2.example.com", **join, **reg},
             ["join", "agent", "rke2.example.com", "K10abc::server:def", "-registry", "reg.example.com:443", "admin", AWKWARD]),
            ({"ROLE": "agent", "TLS_SAN": "None", "REG_URL": "None", **join}, ["join", "agent", "10.0.0.5", "K10abc::server:def"]),
        ]
        for shell in SHELLS:
            for settings, expected in cases:
                with self.subTest(shell=shell, settings=settings):
                    self.assertEqual(self.bed.run(shell, self.script, {**settings, **self.server_only}), 0,
                                     self.bed.read("log"))
                    self.assertEqual(self.bed.args(), expected)
                    self.assertFalse(self.bed.env_file_left)
                    self.assertNotIn("K10abc", self.bed.read("log"))
                    self.assertNotIn(AWKWARD, self.bed.read("log"))
                    seen = self.bed.seen()
                    self.assertEqual(seen["JOIN_TOKEN"], "<unset>")
                    # Agents don't get the server-only settings, so the installer doesn't warn.
                    agent = settings["ROLE"] == "agent"
                    self.assertEqual(seen["CLUSTER_CIDR"] == "<unset>", agent)
                    self.assertEqual(seen["PVC_DATA"] == "<unset>", agent)
                    self.assertEqual(seen["INGRESS_CONTROLLER"] == "<unset>", agent)

    def test_registry_password_refusals(self):
        for version in ("1.3.1", ""):
            self.bed.installer(version)
            for shell in SHELLS:
                for role in ("cp1", "cp", "agent"):
                    for pw in REFUSED:
                        with self.subTest(version=version, shell=shell, role=role, pw=pw):
                            rc = self.bed.run(shell, self.script, {"ROLE": role, "JOIN_SERVER": "10.0.0.5",
                                                                   "JOIN_TOKEN": "K10x", "REG_URL": "reg.example.com:443",
                                                                   "REG_USER": "u", "REG_PASS": pw})
                            self.assertEqual(rc, 1)
                            self.assertEqual(self.bed.args(), [])

    def test_registry_password_whole_on_v132_and_later(self):
        self.bed.installer("2.1.0")
        for shell in SHELLS:
            for role in ("cp1", "cp", "agent"):
                for pw in WHOLE + [FULL]:
                    with self.subTest(shell=shell, role=role, pw=pw):
                        rc = self.bed.run(shell, self.script, {"ROLE": role, "JOIN_SERVER": "10.0.0.5",
                                                               "JOIN_TOKEN": "K10x", "REG_URL": "reg.example.com:443",
                                                               "REG_USER": "u", "REG_PASS": pw})
                        self.assertEqual(rc, 0, self.bed.read("log"))
                        self.assertEqual(self.bed.args()[-4:], ["-registry", "reg.example.com:443", "u", pw])
                        self.assertNotIn(pw, self.bed.read("log"))
                rc = self.bed.run(shell, self.script, {"ROLE": role, "JOIN_SERVER": "10.0.0.5", "JOIN_TOKEN": "K10x",
                                                       "REG_URL": "reg.example.com:443", "REG_USER": "u",
                                                       "REG_PASS": "Aa1\nx"})
                self.assertEqual(rc, 1)

    def test_token_check(self):
        for shell in SHELLS:
            for token in ("N/A", "", "None", "secret"):
                for role in ("cp", "agent"):
                    with self.subTest(shell=shell, token=token, role=role):
                        rc = self.bed.run(shell, self.script, {"ROLE": role, "JOIN_SERVER": "10.0.0.5", "JOIN_TOKEN": token})
                        self.assertEqual(rc, 1)
                        self.assertEqual(self.bed.args(), [])

    def test_unknown_role(self):
        for shell in SHELLS:
            self.assertEqual(self.bed.run(shell, self.script, {}), 1)


class OfflinePackageTests(unittest.TestCase):
    """The versions in the offline package, and Docker for an airgapped push."""
    reg = {"REG_URL": "reg.example.com:443", "REG_USER": "admin", "REG_PASS": "pw"}
    new = {"RKE2_VERSION": "v1.36.6+rke2r1", "VELERO_VERSION": "v1.18.4", "VELERO_AWS_PLUGIN_VERSION": "v1.14.4",
           "KUBE_PROMETHEUS_STACK_VERSION": "92.22.0", "FLUENT_BIT_CHART_VERSION": "0.58.3", "FLUENT_BIT_VERSION": "5.1.5"}
    old_package = {"rke2": "v1.34.5+rke2r1", "velero": "v1.17.1", "velero_plugin": "v1.13.0", "prometheus": "69.8.0",
                   "chart": "0.55.0", "fluent": "4.2.2"}
    new_package = dict(zip(old_package, new.values()))
    standalone, multi = StandaloneAppTests.script, MultiNodeAppTests.script
    join = {"JOIN_SERVER": "10.0.0.5", "JOIN_TOKEN": "K10abc::server:def"}

    def setUp(self):
        self.bed = Bed()
        # Docker is on the machine that runs the tests, so the scripts get a PATH without it.
        for tool in ("cat", "rm", "dirname", "basename", "tr", "sed", "head", "sort", "ls", "env", "sh", "bash"):
            (self.bed.bin / tool).exists() or os.symlink(shutil.which(tool), self.bed.bin / tool)

    def tearDown(self):
        self.bed.close()

    def run_app(self, shell, script, **settings):
        return self.bed.run(shutil.which(shell), script, {"PATH": str(self.bed.bin), "OFFLINE_MODE": "True", **self.new, **settings})

    def test_old_package_is_refused(self):
        self.bed.installer("1.3.1")
        self.bed.package(**self.old_package)
        cases = [(self.standalone, {"RUN_ARG": "install"}, ["RKE2 Version: the package has v1.34.5+rke2r1, the form says v1.36.6+rke2r1"]),
                 (self.standalone, {"RUN_ARG": "install", **self.reg}, ["v1.34.5+rke2r1"]),
                 (self.standalone, {"RUN_ARG": "push", **self.reg}, ["v1.34.5+rke2r1"]),
                 (self.standalone, {"RUN_ARG": "join", "JOIN_MODE": "agent", **self.join}, ["v1.34.5+rke2r1"]),
                 (self.standalone, {"RUN_ARG": "install velero"}, ["Velero Version: the package has v1.17.1", "v1.13.0"]),
                 (self.standalone, {"RUN_ARG": "install monitoring"}, ["69.8.0", "0.55.0", "Fluent Bit Version: the package has 4.2.2"]),
                 (self.multi, {"ROLE": "cp1"}, ["v1.34.5+rke2r1"]), (self.multi, {"ROLE": "cp1", "PUSH_IMAGES": "true", **self.reg}, ["v1.34.5+rke2r1"]),
                 (self.multi, {"ROLE": "cp", **self.join}, ["v1.34.5+rke2r1"]), (self.multi, {"ROLE": "agent", **self.join}, ["v1.34.5+rke2r1"])]
        for shell in SHELLS:
            for script, settings, named in cases:
                with self.subTest(shell=shell, script=script, settings=settings):
                    self.assertEqual(self.run_app(shell, script, **settings), 1)
                    self.assertEqual([], self.bed.args())
                    self.assertEqual("", self.bed.read("docker"))
                    for text in named:
                        self.assertIn(text, self.bed.read("log"))

    def test_matching_package_runs(self):
        for version, package, form in (("2.1.0", self.new_package, {}),
                                       ("1.3.1", self.old_package, dict(zip(self.new, self.old_package.values())))):
            self.bed.installer(version)
            self.bed.package(**package)
            for shell in SHELLS:
                for script, settings in ((self.standalone, {"RUN_ARG": "install"}), (self.standalone, {"RUN_ARG": "install velero"}),
                                         (self.standalone, {"RUN_ARG": "install monitoring"}), (self.multi, {"ROLE": "cp1"}),
                                         (self.multi, {"ROLE": "agent", **self.join})):
                    with self.subTest(shell=shell, version=version, settings=settings):
                        self.assertEqual(self.run_app(shell, script, **{**form, **settings}), 0, self.bed.read("log"))
                        self.assertEqual("<unset>", self.bed.seen()["OFFLINE_MODE"])
                        self.assertEqual("", self.bed.read("docker"))

    def test_only_the_tasks_own_versions_count(self):
        self.bed.package(**{**self.new_package, "velero": "v1.17.1", "fluent": "4.2.2"})
        for shell in SHELLS:
            self.assertEqual(self.run_app(shell, self.standalone, RUN_ARG="install"), 0, self.bed.read("log"))

    def test_empty_version_and_online_are_not_compared(self):
        self.bed.package(**self.old_package)
        for shell in SHELLS:
            self.assertEqual(self.run_app(shell, self.standalone, RUN_ARG="install velero", VELERO_VERSION="None",
                                          VELERO_AWS_PLUGIN_VERSION=""), 0, self.bed.read("log"))
            # An online deployment ignores a list another deployment left.
            self.assertEqual(self.run_app(shell, self.standalone, RUN_ARG="install", OFFLINE_MODE="False"), 0)
            self.assertEqual(self.run_app(shell, self.multi, ROLE="cp1", OFFLINE_MODE="False"), 0)

    push = [(StandaloneAppTests.script, {"RUN_ARG": "push"}), (StandaloneAppTests.script, {"RUN_ARG": "install push"}),
            (MultiNodeAppTests.script, {"ROLE": "cp1", "PUSH_IMAGES": "true"})]

    def test_push_installs_docker_first(self):
        self.bed.package(**self.new_package)
        for shell in SHELLS:
            for script, settings in self.push:
                with self.subTest(shell=shell, settings=settings):
                    self.assertEqual(self.run_app(shell, script, **settings, **self.reg), 0, self.bed.read("log"))
                    self.assertEqual(["docker", "-f", "rke2-install/rke2-utilities/container_images_20260101.tar.gz"],
                                     self.bed.read("docker").splitlines())
                    self.assertIn("push", self.bed.args())

    def test_docker_isnt_touched_when_it_is_there_or_not_needed(self):
        self.bed.package(**self.new_package)
        for shell in SHELLS:
            # No push, a push online, and an installer that pushes in the old order.
            self.assertEqual(self.run_app(shell, self.multi, ROLE="cp1", PUSH_IMAGES="false", **self.reg), 0)
            self.assertEqual("", self.bed.read("docker"))
            self.assertEqual(self.run_app(shell, self.multi, ROLE="cp1", PUSH_IMAGES="true", OFFLINE_MODE="False", **self.reg), 0)
            self.assertEqual("", self.bed.read("docker"))
            self.bed.installer("2.0.0")
            self.assertEqual(self.run_app(shell, self.multi, ROLE="cp1", PUSH_IMAGES="true", **self.reg), 0)
            self.assertEqual("", self.bed.read("docker"))
            self.bed.installer("2.1.0")
            docker = self.bed.bin / "docker"
            docker.write_text("#!/bin/sh\n")
            docker.chmod(0o755)
            self.assertEqual(self.run_app(shell, self.multi, ROLE="cp1", PUSH_IMAGES="true", **self.reg), 0)
            self.assertEqual("", self.bed.read("docker"))
            docker.unlink()

    def test_docker_failures_stop_the_install(self):
        for shell in SHELLS:
            for script, settings in self.push:
                with self.subTest(shell=shell, settings=settings):
                    self.bed.package(**self.new_package)
                    self.assertEqual(self.run_app(shell, script, **settings, **self.reg, DOCKER_RC="1"), 1)
                    self.assertEqual([], self.bed.args())
                    self.bed.package(images=False, **self.new_package)
                    self.assertEqual(self.run_app(shell, script, **settings, **self.reg), 1)
                    self.assertEqual([], self.bed.args())
                    self.assertIn("no Docker packages", self.bed.read("log"))


class SavePackageTests(unittest.TestCase):
    """Only a save deployment publishes and uploads the offline package in the home directory."""
    script = "tech-ops/scripts/env_postcheck.sh"
    upload = {"UPLOAD_OFFLINE_PACKAGE": "True", "UPLOAD_BASE_URL": "http://files.example.com/",
              "UPLOAD_OFFLINE_PACKAGE_USER": "u", "UPLOAD_OFFLINE_PACKAGE_PASSWORD": "p"}

    def setUp(self):
        self.bed = Bed()
        self.package = self.bed.home / "rke2-save.tar.gz"

    def tearDown(self):
        self.bed.close()

    def props(self):
        return dict(line.split("=", 1) for line in self.bed.read("props").splitlines())

    def test_other_tasks_leave_it_alone(self):
        self.package.write_text("another deployment's")
        for shell in SHELLS:
            for task in ("install", "install push", "join", "install velero", "install monitoring", "push", "uninstall"):
                with self.subTest(shell=shell, task=task):
                    self.assertEqual(self.bed.run(shell, self.script, {"RUN_ARG": task, **self.upload}, active="rke2-agent"), 0)
                    self.assertTrue(self.package.exists())
                    props = self.props()
                    self.assertEqual("N/A", props["capabilities.offline_package_name"])
                    self.assertEqual("false", props["capabilities.offline_package_uploaded"])

    def test_save(self):
        for shell in SHELLS:
            with self.subTest(shell=shell):
                self.package.write_text("mine")
                self.assertEqual(self.bed.run(shell, self.script, {"RUN_ARG": "save"}), 0)
                self.assertEqual("rke2-save.tar.gz", self.props()["capabilities.offline_package_name"])
                self.package.unlink()
                self.assertEqual(self.bed.run(shell, self.script, {"RUN_ARG": "save"}), 0)
                self.assertEqual("N/A", self.props()["capabilities.offline_package_name"])


class StopTests(unittest.TestCase):
    def setUp(self):
        self.bed = Bed()

    def tearDown(self):
        self.bed.close()

    def test_standalone(self):
        paths = {"RKE2_DATA": "/opt/rke2", "PVC_DATA": "/opt/pvc"}
        for shell in SHELLS:
            for workflow, task, expected in [("uninstall", "install", ["uninstall"]), ("uninstall", "join", ["uninstall"]),
                                             ("uninstall", "save", []), ("uninstall", "uninstall", []),
                                             ("heal", "install", []), ("update", "install", [])]:
                with self.subTest(shell=shell, workflow=workflow, task=task):
                    rc = self.bed.run(shell, "tech-ops/scripts/rke2_stop.sh", {"RUN_ARG": task, **paths}, workflow)
                    self.assertEqual(rc, 0)
                    self.assertEqual(self.bed.args(), expected)
                    self.assertFalse(self.bed.env_file_left)
                    if expected:
                        self.assertEqual(self.bed.seen()["RKE2_DATA"], "/opt/rke2")
                        # Rancher's uninstall scripts find the pods under RKE2_DATA_DIR.
                        self.assertEqual(self.bed.seen()["RKE2_DATA_DIR"], "/opt/rke2")

    def test_default_data_path_sets_no_data_dir(self):
        for shell in SHELLS:
            for script in ("tech-ops/scripts/rke2_stop.sh", "multi-node/scripts/rke2_stop.sh"):
                for data in ("default", "None", ""):
                    with self.subTest(shell=shell, script=script, data=data):
                        self.bed.run(shell, script, {"RUN_ARG": "install", "RKE2_DATA": data}, "uninstall")
                        self.assertEqual(self.bed.seen()["RKE2_DATA_DIR"], "<unset>")

    def test_paths_tidied(self):
        # /opt//rke2/ would leave the pods running: Rancher's killall matches the path as typed.
        for shell in SHELLS:
            for script, settings in (("tech-ops/scripts/rke2_stop.sh", {"RUN_ARG": "install"}),
                                     ("multi-node/scripts/rke2_stop.sh", {})):
                for typed, tidy in (("/opt//rke2/", "/opt/rke2"), ("//data///rke2", "/data/rke2"), ("/opt/rke2", "/opt/rke2"),
                                    ("/opt/rke2/", "/opt/rke2"), ("/", "/")):
                    with self.subTest(shell=shell, script=script, typed=typed):
                        rc = self.bed.run(shell, script, {**settings, "RKE2_DATA": typed, "KUBELET_DATA": typed + "k/",
                                                          "PVC_DATA": "//pvc//"}, "uninstall")
                        self.assertEqual(rc, 0)
                        seen = self.bed.seen()
                        self.assertEqual(seen["RKE2_DATA"], tidy)
                        self.assertEqual(seen["RKE2_DATA_DIR"], tidy)
                        self.assertEqual(seen["PVC_DATA"], "/pvc")
                        self.assertNotIn("//", seen["KUBELET_DATA"])
                        self.assertFalse(seen["KUBELET_DATA"].endswith("/"))

    def test_multi_node(self):
        for shell in SHELLS:
            for workflow, expected in [("uninstall", ["uninstall"]), ("scale", ["uninstall"]), ("heal", []), ("update", [])]:
                with self.subTest(shell=shell, workflow=workflow):
                    rc = self.bed.run(shell, "multi-node/scripts/rke2_stop.sh",
                                      {"PVC_DATA": "/opt/pvc", "RKE2_DATA": "/data/rke2"}, workflow)
                    self.assertEqual(rc, 0)
                    self.assertEqual(self.bed.args(), expected)
                    if expected:
                        self.assertEqual(self.bed.seen()["PVC_DATA"], "/opt/pvc")
                        self.assertEqual(self.bed.seen()["RKE2_DATA_DIR"], "/data/rke2")


class PrecheckTests(unittest.TestCase):
    url = "https://github.com/Chubtoad5/rke2-installer/releases/download/v2.1.0/rke2_installer.sh"
    body = b"#!/bin/sh\nSCRIPT_VERSION=\"2.1.0\"\n"

    def setUp(self):
        self.bed = Bed()
        (self.bed.home / "rke2_installer.sh").unlink()

    def tearDown(self):
        self.bed.close()

    def serve(self, body=None, sums=None):
        for f in self.bed.www.iterdir():
            f.unlink()
        if body is not None:
            (self.bed.www / "rke2_installer.sh").write_bytes(body)
        if sums is not None:
            (self.bed.www / "SHA256SUMS").write_text(sums)

    def run_precheck(self, shell, script, **settings):
        target = self.bed.home / "rke2_installer.sh"
        target.unlink(missing_ok=True)
        rc = self.bed.run(shell, script, {"OFFLINE_MODE": "False", "SCRIPT_URL": self.url, **settings})
        return rc, target.exists()

    def test_checksum(self):
        good = hashlib.sha256(self.body).hexdigest()
        cases = [
            ("match", self.body, f"{good}  rke2_installer.sh\n", 0, True),
            ("match, binary mode", self.body, f"{good} *rke2_installer.sh\n", 0, True),
            ("mismatch", self.body + b"x", f"{good}  rke2_installer.sh\n", 1, False),
            ("no entry", self.body, f"{good}  other.sh\n", 1, False),
            ("no SHA256SUMS", self.body, None, 1, False),
            ("download fails", None, f"{good}  rke2_installer.sh\n", 1, False),
        ]
        for script in ("tech-ops/scripts/env_precheck.sh", "multi-node/scripts/env_precheck.sh"):
            for shell in SHELLS:
                for name, body, sums, rc, kept in cases:
                    with self.subTest(script=script, shell=shell, case=name):
                        self.serve(body, sums)
                        self.assertEqual(self.run_precheck(shell, script), (rc, kept), self.bed.read("log"))
                        self.assertFalse(self.bed.env_file_left)
                        self.assertFalse((self.bed.home / "rke2_installer.sh.download").exists())

    def test_package_over_an_earlier_save(self):
        """The save task leaves root's package and folders in the home directory of the same VM."""
        stage = self.bed.dir / "stage"
        (stage / "LICENSES").mkdir(parents=True)
        (stage / "LICENSES" / "a.txt").write_text("new")
        (stage / "rke2_installer.sh").write_bytes(b'#!/bin/sh\nSCRIPT_VERSION="2.1.0"\n')
        (stage / "rke2_installer.sh").chmod(0o755)
        subprocess.run(["tar", "-czf", str(self.bed.www / "x-rke2-save.tar.gz"), "-C", str(stage), "."], check=True)
        # A read-only folder stands in for root's; the sudo stand-in makes it writable, as chown does.
        (self.bed.bin / "sudo").write_text('#!/bin/sh\n[ "$1 $2" = "chown -R" ] || exit 1\nchmod -R u+w "$4"\n')
        settings = {"OFFLINE_MODE": "True", "OFFLINE_BINARY_URL": "https://files.example.com/x-rke2-save.tar.gz",
                    "OFFLINE_BINARY_USER": "u", "OFFLINE_BINARY_PASSWORD": "p"}
        for script in ("tech-ops/scripts/env_precheck.sh", "multi-node/scripts/env_precheck.sh"):
            for shell in SHELLS:
                with self.subTest(script=script, shell=shell):
                    (self.bed.home / "x-rke2-save.tar.gz").unlink(missing_ok=True)
                    shutil.rmtree(self.bed.home / "LICENSES", ignore_errors=True)
                    (self.bed.home / "x-rke2-save.tar.gz").write_text("old")
                    (self.bed.home / "x-rke2-save.tar.gz").chmod(0o444)
                    (self.bed.home / "LICENSES").mkdir()
                    (self.bed.home / "LICENSES" / "a.txt").write_text("old")
                    (self.bed.home / "LICENSES").chmod(0o555)
                    self.assertEqual(self.bed.run(shell, script, settings), 0, self.bed.read("log"))
                    self.assertEqual((self.bed.home / "LICENSES" / "a.txt").read_text(), "new")

    def test_not_a_release_asset(self):
        self.serve(self.body)
        for shell in SHELLS:
            rc, kept = self.run_precheck(shell, "tech-ops/scripts/env_precheck.sh",
                                         SCRIPT_URL="https://example.com/raw/abc/rke2_installer.sh")
            self.assertEqual((rc, kept), (0, True))
            self.assertIn("isn't a GitHub release asset", self.bed.read("log"))


class StandalonePostcheckTests(unittest.TestCase):
    script = "tech-ops/scripts/env_postcheck.sh"

    def setUp(self):
        self.bed = Bed()

    def tearDown(self):
        self.bed.close()

    def test_rke2_must_run_after_install(self):
        for shell in SHELLS:
            for task, active, rc in [("install", "", 1), ("join", "", 1), ("install push", "", 1),
                                     ("save", "", 0), ("uninstall", "", 0), ("push", "", 0),
                                     ("join", "rke2-agent", 0)]:
                with self.subTest(shell=shell, task=task, active=active):
                    self.assertEqual(self.bed.run(shell, self.script, {"RUN_ARG": task}, active=active), rc,
                                     self.bed.read("log"))
                    self.assertFalse(self.bed.env_file_left)

    def test_token_from_data_path(self):
        data = self.bed.dir / "rke2data"
        (data / "server").mkdir(parents=True)
        (data / "bin").mkdir()
        (data / "server" / "node-token").write_text("K10tok::server:x")
        kubectl = data / "bin" / "kubectl"
        kubectl.write_text("#!/bin/sh\nexit 0\n")
        kubectl.chmod(0o755)
        for shell in SHELLS:
            self.assertEqual(self.bed.run(shell, self.script, {"RUN_ARG": "install", "RKE2_DATA": str(data)},
                                          active="rke2-server"), 0, self.bed.read("log"))
            props = self.bed.read("props")
            self.assertIn("capabilities.rke2_join_token=K10tok::server:x", props)
            self.assertIn("capabilities.rke2_node_status=Ready", props)

    def test_save_package_in_home(self):
        (self.bed.home / "rke2-save.tar.gz").write_text("x")
        for shell in SHELLS:
            self.assertEqual(self.bed.run(shell, self.script, {"RUN_ARG": "save", "UPLOAD_OFFLINE_PACKAGE": "False"}), 0)
            self.assertIn("capabilities.offline_package_name=rke2-save.tar.gz", self.bed.read("props"))


if __name__ == "__main__":
    unittest.main()


# --- The upgrade (1.4.0.0) -------------------------------------------------------------------------

V35, V36 = "v1.35.12+rke2r1", "v1.36.8+rke2r1"

# rke2: its version from $RKE2_STUB_VERSION; etcd-snapshot save writes a file where RKE2 would.
RKE2_STUB = r'''#!/bin/sh
case "$1" in
  --version) echo "rke2 version ${RKE2_STUB_VERSION} (abc123)"; echo "go version go1.25" ;;
  etcd-snapshot) [ -n "${SNAPSHOT_FAILS:-}" ] && { echo "snapshot failed" >&2; exit 1; }
                 mkdir -p "$4/server/db/snapshots" && : > "$4/server/db/snapshots/$6-node1-1766000000" ;;
esac
'''
# kubectl get nodes: $STUB_DIR/nodes.after once the fake installer ran an upgrade, nodes.before until then.
KUBECTL_STUB = r'''#!/bin/sh
# system-upgrade jobs: $STUB_DIR/jobs (name=Failed status=plan lines); a delete is noted in $STUB_DIR/deleted,
# a plan touched in $STUB_DIR/touched. Plans' last results: $STUB_DIR/plans (name=reason lines).
case " $* " in
  *" annotate plan "*) echo "$*" >> "$STUB_DIR/touched"; exit 0 ;;
  *" get plans "*) cat "$STUB_DIR/plans" 2>/dev/null; exit 0 ;;
  *" delete job "*) echo "$*" >> "$STUB_DIR/deleted"; : > "$STUB_DIR/jobs"; exit 0 ;;
  *" jobs "*) cat "$STUB_DIR/jobs" 2>/dev/null; exit 0 ;;
esac
if grep -qx upgrade "$STUB_DIR/args" 2>/dev/null && [ -f "$STUB_DIR/nodes.after" ]; then
  cat "$STUB_DIR/nodes.after"
else
  cat "$STUB_DIR/nodes.before"
fi
'''


def node_lines(*nodes):
    """'s1=v1.35.12+rke2r1' or 's1=v1.35.12+rke2r1=False=true' -> kubectl's line (Ready, schedulable by default)."""
    out = []
    for n in nodes:
        parts = n.split("=") + ["True", ""][len(n.split("=")) - 2:]
        out.append("=".join(parts[:4]))
    return "\n".join(out) + "\n"


class UpgradeTests(unittest.TestCase):
    script = "tech-ops/scripts/rke2_upgrade.sh"

    def setUp(self):
        self.bed = Bed()
        self.data = self.bed.dir / "rke2data"
        (self.data / "bin").mkdir(parents=True)
        (self.data / "bin/kubectl").write_text(KUBECTL_STUB)
        (self.data / "bin/kubectl").chmod(0o755)
        for name, body in (("rke2", RKE2_STUB), ("sleep", "#!/bin/sh\nexit 0\n")):
            (self.bed.bin / name).write_text(body)
            (self.bed.bin / name).chmod(0o755)

    def tearDown(self):
        self.bed.close()

    def nodes(self, before, after=None):
        (self.bed.dir / "nodes.before").write_text(node_lines(*before))
        if after:
            (self.bed.dir / "nodes.after").write_text(node_lines(*after))

    def run_it(self, shell, version=V36, running=V35, **more):
        settings = {"RUN_ARG": "install", "RKE2_VERSION": version, "RKE2_DATA": str(self.data),
                    "RKE2_STUB_VERSION": running, "OFFLINE_MODE": "false",
                    "SCRIPT_URL": "https://github.com/Chubtoad5/rke2-installer/releases/download/v2.1.0/rke2_installer.sh"}
        settings.update(more)
        return self.bed.run(shell, self.script, settings, workflow="update")

    def facts(self):
        line = [l for l in self.bed.read("props").splitlines() if l.startswith("rke2_facts=")][-1]
        import json
        return json.loads(line.split("=", 1)[1][1:])

    def test_upgrade(self):
        for shell in SHELLS:
            with self.subTest(shell=shell):
                self.nodes(["s1=" + V35, "a1=" + V35], ["s1=" + V36, "a1=" + V36])
                self.assertEqual(0, self.run_it(shell))
                self.assertFalse(self.bed.env_file_left)
                self.assertEqual(["upgrade", "both", V36], self.bed.args())
                facts = self.facts()
                self.assertEqual((V36, V36, {"s1": V36, "a1": V36}), (facts["version"], facts["highest"], facts["nodes"]))
                self.assertIn("pre-upgrade-v1.36.8-rke2r1-node1-", facts["snapshot"])
                self.assertIn("etcd snapshot saved", self.bed.read("log"))

    def test_registry_and_wait(self):
        self.nodes(["s1=" + V35], ["s1=" + V36])
        self.assertEqual(0, self.run_it(SHELLS[0], REG_URL="reg.lab:443", REG_USER="admin", REG_PASS=AWKWARD,
                                        UPGRADE_WAIT_TIMEOUT="900"))
        self.assertEqual(["upgrade", "both", V36, "-registry", "reg.lab:443", "admin", AWKWARD], self.bed.args())
        self.assertNotIn(AWKWARD, self.bed.read("log"))
        self.assertIn("waiting up to 900s", self.bed.read("log"))

    def test_nothing_to_do(self):
        self.nodes(["s1=" + V36, "a1=" + V36])
        self.assertEqual(0, self.run_it(SHELLS[0]))
        self.assertEqual([], self.bed.args())
        self.assertEqual(V36, self.facts()["version"])
        self.assertFalse((self.data / "server").exists())  # no snapshot

    def test_on_the_version_a_node_down_only_warns(self):
        # Nothing to upgrade: recording doesn't need every node Ready.
        self.nodes(["s1=" + V36, "a1=" + V36 + "=False", "a2=" + V36 + "=True=true"])
        self.assertEqual(0, self.run_it(SHELLS[0]))
        self.assertEqual([], self.bed.args())
        self.assertEqual(V36, self.facts()["version"])
        log = self.bed.read("log")
        self.assertIn("aren't Ready: a1", log)
        self.assertIn("cordoned (unschedulable): a2", log)

    def test_finishing_an_upgrade_suc_gave_up_on(self):
        # Every node on the version, one cordoned with a failed SUC job: run the upgrade again.
        self.nodes(["s1=" + V36, "a1=" + V36 + "=True=true"], ["s1=" + V36, "a1=" + V36])
        (self.bed.dir / "jobs").write_text("apply-agent-plan-on-a1-with-x=True=agent-plan\napply-server-plan-on-s1-with-x==server-plan\n")
        self.assertEqual(0, self.run_it(SHELLS[0], CTX_READ_rke2_facts_previous=V35))
        self.assertEqual(["upgrade", "both", V36], self.bed.args())
        self.assertIn("apply-agent-plan-on-a1-with-x", self.bed.read("deleted"))
        self.assertNotIn("apply-server-plan", self.bed.read("deleted"))
        touched = self.bed.read("touched")  # SUC makes a new job only once the plan changes
        self.assertIn("annotate plan agent-plan", touched)
        self.assertNotIn("server-plan", touched)
        facts = self.facts()
        self.assertEqual((V35, []), (facts["previous"], facts["unfinished"]))
        self.assertIn("didn't finish on:", self.bed.read("log"))
        # No snapshot recorded from before: the one saved now says what it holds.
        self.assertIn("resume-upgrade-v1.36.8-rke2r1-node1-", facts["snapshot"])
        self.assertIn("not as it was before the upgrade", self.bed.read("log"))

    def test_a_failed_plan_is_touched_when_its_job_is_gone(self):
        # SUC deleted the failed job after its TTL: only the plan's status says it failed.
        self.nodes(["s1=" + V36, "a1=" + V36 + "=True=true"], ["s1=" + V36, "a1=" + V36])
        (self.bed.dir / "plans").write_text("server-plan=\nagent-plan=JobFailed\n")
        self.assertEqual(0, self.run_it(SHELLS[0], CTX_READ_rke2_facts_previous=V35))
        self.assertEqual(["upgrade", "both", V36], self.bed.args())
        touched = self.bed.read("touched")
        self.assertIn("annotate plan agent-plan", touched)
        self.assertNotIn("server-plan", touched)
        self.assertEqual([], self.facts()["unfinished"])

    def test_an_upgrade_run_again_touches_the_failed_plans_once(self):
        # Behind and cordoned, as after a run whose jobs ran out of time: each failed plan is touched once.
        self.nodes(["s1=" + V35 + "=True=true", "a1=" + V35], ["s1=" + V36, "a1=" + V36])
        (self.bed.dir / "jobs").write_text("apply-server-plan-on-s1-with-x=True=server-plan\n")
        (self.bed.dir / "plans").write_text("server-plan=JobFailed\nagent-plan=JobFailed\n")
        self.assertEqual(0, self.run_it(SHELLS[0]))
        self.assertEqual(["upgrade", "both", V36], self.bed.args())
        touched = self.bed.read("touched").splitlines()
        self.assertEqual(1, sum("annotate plan server-plan" in t for t in touched))
        self.assertEqual(1, sum("annotate plan agent-plan" in t for t in touched))
        self.assertIn("Still cordoned from an earlier run: s1", self.bed.read("log"))

    def test_resuming_keeps_the_snapshot_from_before(self):
        # The server is already on the target: a new snapshot would hold the half-upgraded cluster.
        before = "/data/server/db/snapshots/pre-upgrade-v1.36.8-rke2r1-s1-1765000000"
        self.nodes(["s1=" + V36, "a1=" + V35], ["s1=" + V36, "a1=" + V36])
        self.assertEqual(0, self.run_it(SHELLS[0], CTX_READ_rke2_facts_previous=V35,
                                        CTX_READ_rke2_facts_snapshot=before))
        self.assertEqual(["upgrade", "both", V36], self.bed.args())
        self.assertFalse((self.data / "server").exists())  # no new snapshot
        facts = self.facts()
        self.assertEqual((before, V35), (facts["snapshot"], facts["previous"]))
        self.assertIn("stays the one to go back to", self.bed.read("log"))

    def test_unfinished_nodes_are_recorded(self):
        # Cordoned without a failed job: nothing for the upgrade to do, but the facts say so.
        self.nodes(["s1=" + V36, "a1=" + V36 + "=True=true", "a2=" + V36 + "=False"])
        self.assertEqual(0, self.run_it(SHELLS[0]))
        self.assertEqual([], self.bed.args())
        self.assertEqual(["a1", "a2"], self.facts()["unfinished"])

    def test_the_version_before_is_kept_for_going_back(self):
        self.nodes(["s1=" + V35, "a1=" + V35], ["s1=" + V36, "a1=" + V36])
        self.assertEqual(0, self.run_it(SHELLS[0]))
        self.assertEqual(V35, self.facts()["previous"])
        # A later update that upgrades nothing keeps it.
        self.nodes(["s1=" + V36, "a1=" + V36])
        snap = "/data/server/db/snapshots/pre-upgrade-v1.36.8-rke2r1-s1-1765000000"
        self.assertEqual(0, self.run_it(SHELLS[0], CTX_READ_rke2_facts_previous=V35, CTX_READ_rke2_facts_snapshot=snap))
        self.assertEqual((V35, snap), (self.facts()["previous"], self.facts()["snapshot"]))

    def test_going_back_records_after_the_restore(self):
        for shell in SHELLS:
            with self.subTest(shell=shell):
                self.nodes(["s1=" + V35, "a1=" + V35])
                self.assertEqual(0, self.run_it(shell, version=V35, CTX_READ_rke2_facts_previous=V35,
                                                CTX_READ_rke2_facts_snapshot="/data/x/pre-upgrade-v1.36.8-rke2r1-s1-1"))
                self.assertEqual([], self.bed.args())
                facts = self.facts()
                # Nothing to go back to any more: neither the version nor its snapshot.
                self.assertEqual((V35, "", ""), (facts["version"], facts["previous"], facts["snapshot"]))
                self.assertFalse((self.data / "server").exists())  # no snapshot

    def test_going_back_before_the_restore_is_refused(self):
        self.nodes(["s1=" + V36, "a1=" + V35])
        self.assertEqual(1, self.run_it(SHELLS[0], version=V35, CTX_READ_rke2_facts_previous=V35))
        self.assertEqual([], self.bed.args())
        self.assertFalse((self.data / "server").exists())
        log = self.bed.read("log")
        self.assertIn("is older", log)
        self.assertIn("s1(" + V36 + ")", log)
        self.assertIn("Nothing was changed", log)

    def test_refusals_change_nothing(self):
        cases = {
            "older": (dict(version="v1.35.10+rke2r1"), ["s1=" + V35]),
            "more than one Kubernetes minor": (dict(running="v1.34.13+rke2r1"), ["s1=v1.34.13+rke2r1"]),
            "aren't Ready": ({}, ["s1=" + V35, "a1=" + V35 + "=False"]),
            "needs v2.1.0": ({}, ["s1=" + V35]),
            "installed without one": (dict(OFFLINE_MODE="true", REG_URL="reg.lab:443", REG_USER="u", REG_PASS="p"), ["s1=" + V35]),
            "doesn't run RKE2's upgrade": (dict(RUN_ARG="save"), ["s1=" + V35]),
            "snapshot before the upgrade failed": (dict(SNAPSHOT_FAILS="1"), ["s1=" + V35]),
        }
        for why, (more, before) in cases.items():
            with self.subTest(why=why):
                self.bed.installer("2.0.0" if why == "needs v2.1.0" else "2.1.0")
                self.nodes(before)
                self.assertEqual(1, self.run_it(SHELLS[0], **more))
                self.assertIn(why, self.bed.read("log"))
                self.assertEqual([], self.bed.args())

    def test_installer_failure(self):
        self.nodes(["s1=" + V35, "a1=" + V35], ["s1=" + V36, "a1=" + V35])
        self.assertEqual(1, self.run_it(SHELLS[0], FAKE_RC="1"))
        log = self.bed.read("log")
        self.assertIn("run the same update again", log)
        self.assertIn("pre-upgrade-v1.36.8-rke2r1", log)
        self.assertEqual({"s1": V36, "a1": V35}, self.facts()["nodes"])

    def test_nodes_behind_after_the_upgrade(self):
        self.nodes(["s1=" + V35, "a1=" + V35], ["s1=" + V36, "a1=" + V36 + "=True=true"])
        self.assertEqual(1, self.run_it(SHELLS[0]))
        self.assertIn("a1(v1.36.8+rke2r1, Ready=True, cordoned)", self.bed.read("log"))

    def test_partly_upgraded_cluster_finishes(self):
        self.nodes(["s1=" + V36, "a1=" + V35 + "=True=true"], ["s1=" + V36, "a1=" + V36])
        self.assertEqual(0, self.run_it(SHELLS[0]))
        self.assertEqual(["upgrade", "both", V36], self.bed.args())

    def test_join_records_or_refuses(self):
        for running, rc in ((V36, 0), (V35, 1)):
            with self.subTest(running=running):
                self.assertEqual(rc, self.run_it(SHELLS[0], RUN_ARG="join", running=running))
                self.assertEqual([], self.bed.args())
                facts = self.facts()
                self.assertEqual(("join", running), (facts["role"], facts["version"]))
        self.assertIn("doesn't upgrade its node", self.bed.read("log"))


class IngressPrepTests(unittest.TestCase):
    script = "multi-node/scripts/ingress_off_prep.sh"

    def setUp(self):
        self.bed = Bed()
        self.cfg = self.bed.dir / "config.yaml"

    def tearDown(self):
        self.bed.close()

    def test_adds_traefik_once(self):
        for shell in SHELLS:
            with self.subTest(shell=shell):
                self.cfg.write_text("cni: canal\ndisable:\n  - rke2-ingress-nginx\nwrite-kubeconfig-mode: 0600\n")
                self.assertEqual(0, self.bed.run(shell, self.script, {"RKE2_CONFIG_FILE": str(self.cfg)}, workflow="update"))
                self.assertEqual("cni: canal\ndisable:\n  - rke2-ingress-nginx\n  - rke2-traefik\nwrite-kubeconfig-mode: 0600\n",
                                 self.cfg.read_text())
                self.assertTrue(Path(str(self.cfg) + ".pre-traefik").exists())
                self.assertEqual(0, self.bed.run(shell, self.script, {"RKE2_CONFIG_FILE": str(self.cfg)}, workflow="update"))
                self.assertEqual(1, self.cfg.read_text().count("rke2-traefik"))

    def test_ingress_on_is_left_alone(self):
        self.cfg.write_text("cni: canal\n")
        self.assertEqual(0, self.bed.run(SHELLS[0], self.script, {"RKE2_CONFIG_FILE": str(self.cfg)}, workflow="update"))
        self.assertEqual("cni: canal\n", self.cfg.read_text())

    def test_missing_config(self):
        self.assertEqual(1, self.bed.run(SHELLS[0], self.script, {"RKE2_CONFIG_FILE": str(self.cfg)}, workflow="update"))


class ReinstallKeepsTheVersionTests(unittest.TestCase):
    """A reinstall or Heal never runs the install over a node that runs another version."""

    def setUp(self):
        self.bed = Bed()
        (self.bed.bin / "rke2").write_text(RKE2_STUB)
        (self.bed.bin / "rke2").chmod(0o755)

    def tearDown(self):
        self.bed.close()

    def test_standalone(self):
        base = {"RUN_ARG": "install", "RKE2_VERSION": V36, "RKE2_STUB_VERSION": V35}
        self.assertEqual(1, self.bed.run(SHELLS[0], "tech-ops/scripts/rke2_app.sh", base, workflow="update"))
        self.assertEqual([], self.bed.args())
        self.assertIn("a reinstall or Heal keeps RKE2's version", self.bed.read("log"))
        self.assertEqual(0, self.bed.run(SHELLS[0], "tech-ops/scripts/rke2_app.sh", dict(base, RKE2_STUB_VERSION=V36), workflow="heal"))
        self.assertEqual(["install"], self.bed.args())
        # A reinstall or Heal sees one node: it leaves the cluster's recorded facts alone.
        self.assertNotIn("rke2_facts", self.bed.read("props"))
        # The install workflow isn't guarded: the installer decides there, and the facts are recorded.
        self.assertEqual(0, self.bed.run(SHELLS[0], "tech-ops/scripts/rke2_app.sh", base, workflow="install"))
        self.assertIn('"version": "v1.35.12+rke2r1"', self.bed.read("props"))
        # A join deployment records its node in a reinstall or Heal too.
        join = dict(base, RUN_ARG="join", RKE2_STUB_VERSION=V36, JOIN_MODE="agent", JOIN_SERVER="10.0.0.1",
                    JOIN_TOKEN="K10abc::server:def")
        self.assertEqual(0, self.bed.run(SHELLS[0], "tech-ops/scripts/rke2_app.sh", join, workflow="update"))
        self.assertIn('"role": "join"', self.bed.read("props"))

    def test_update_reinstall_runs_the_upgrade_when_unfinished(self):
        # After a failed upgrade with "Run automatic reinstall", DAP reinstalls install_app in this
        # and every later update instead of updating it: the reinstall runs the upgrade step.
        data = self.bed.dir / "rke2data"
        (data / "bin").mkdir(parents=True)
        (data / "bin/kubectl").write_text(KUBECTL_STUB)
        (data / "bin/kubectl").chmod(0o755)
        (self.bed.bin / "sleep").write_text("#!/bin/sh\nexit 0\n")
        (self.bed.bin / "sleep").chmod(0o755)
        self.bed.installer("2.1.0")
        base = {"RUN_ARG": "install", "RKE2_VERSION": V36, "RKE2_STUB_VERSION": V36, "RKE2_DATA": str(data),
                "OFFLINE_MODE": "false"}
        handed = "This reinstall runs the update's upgrade step instead"
        # A node down and behind: the upgrade step refuses at once, and the update fails.
        (self.bed.dir / "nodes.before").write_text(node_lines("s1=" + V36, "s2=" + V35 + "=Unknown=true"))
        self.assertEqual(1, self.bed.run(SHELLS[0], "tech-ops/scripts/rke2_app.sh", base, workflow="update"))
        self.assertEqual([], self.bed.args())
        log = self.bed.read("log")
        self.assertIn(handed, log)
        self.assertIn("Ready=Unknown, cordoned", log)
        self.assertIn("aren't Ready: s2", log)
        # The node back but behind: the upgrade runs, and the update succeeds once every node is on it.
        (self.bed.dir / "nodes.before").write_text(node_lines("s1=" + V36, "s2=" + V35))
        (self.bed.dir / "nodes.after").write_text(node_lines("s1=" + V36, "s2=" + V36))
        self.assertEqual(0, self.bed.run(SHELLS[0], "tech-ops/scripts/rke2_app.sh", base, workflow="update"))
        self.assertEqual(["upgrade", "both", V36], self.bed.args())
        self.assertIn(handed, self.bed.read("log"))
        self.assertIn("Every node runs RKE2 " + V36 + ", is Ready and schedulable", self.bed.read("log"))
        # A finished cluster: a plain reinstall.
        (self.bed.dir / "nodes.after").unlink()
        (self.bed.dir / "nodes.before").write_text(node_lines("s1=" + V36, "s2=" + V36))
        self.assertEqual(0, self.bed.run(SHELLS[0], "tech-ops/scripts/rke2_app.sh", base, workflow="update"))
        self.assertEqual(["install"], self.bed.args())
        self.assertNotIn(handed, self.bed.read("log"))
        # Heal is the user's own repair: not held back by another node, and it doesn't upgrade.
        (self.bed.dir / "nodes.before").write_text(node_lines("s1=" + V36, "s2=" + V35))
        self.assertEqual(0, self.bed.run(SHELLS[0], "tech-ops/scripts/rke2_app.sh", base, workflow="heal"))
        self.assertEqual(["install"], self.bed.args())

    def test_multi_node(self):
        base = {"ROLE": "agent", "RKE2_VERSION": V36, "RKE2_STUB_VERSION": V35, "JOIN_SERVER": "10.0.0.1",
                "JOIN_TOKEN": "K10abc::server:def"}
        self.assertEqual(1, self.bed.run(SHELLS[0], "multi-node/scripts/rke2_app.sh", base, workflow="update"))
        self.assertEqual([], self.bed.args())
        self.assertEqual(0, self.bed.run(SHELLS[0], "multi-node/scripts/rke2_app.sh", dict(base, RKE2_STUB_VERSION=V36), workflow="update"))


class RefusedUpdateTests(unittest.TestCase):
    """DAP runs every node's update step even when update_checks refuses the update: each script that changes
    the VMs reads update_refused, which its node's check_drift recorded, and changes nothing."""

    SCRIPTS = ("tech-ops/scripts/rke2_upgrade.sh", "multi-node/scripts/rke2_upgrade.sh",
               "multi-node/scripts/ingress_off_prep.sh", "tech-ops/scripts/env_precheck.sh",
               "multi-node/scripts/env_precheck.sh")

    def setUp(self):
        self.bed = Bed()
        self.cfg = self.bed.dir / "config.yaml"
        self.cfg.write_text("disable:\n  - rke2-ingress-nginx\n")

    def tearDown(self):
        self.bed.close()

    def test_a_refused_update_changes_nothing(self):
        settings = {"RUN_ARG": "install", "RKE2_VERSION": "v1.36.8+rke2r1", "RKE2_CONFIG_FILE": str(self.cfg),
                    "CTX_READ_update_refused": "This update changes the RKE2 version and also ag1 (vCPUs)."}
        for script in self.SCRIPTS:
            with self.subTest(script=script):
                self.assertEqual(1, self.bed.run(SHELLS[0], script, settings, workflow="update"))
                self.assertEqual([], self.bed.args())
                self.assertIn("This update is refused, so this step changes nothing", self.bed.read("log"))
                self.assertIn("ag1 (vCPUs)", self.bed.read("log"))
        self.assertEqual("disable:\n  - rke2-ingress-nginx\n", self.cfg.read_text())

    def test_only_an_update_is_held(self):
        # The recorded refusal is from the last update; outside one (Execute operation, install) it isn't read.
        settings = {"RKE2_CONFIG_FILE": str(self.cfg), "CTX_READ_update_refused": "Refused before."}
        self.assertEqual(0, self.bed.run(SHELLS[0], "multi-node/scripts/ingress_off_prep.sh", settings,
                                         workflow="execute_operation"))
        self.assertIn("rke2-traefik", self.cfg.read_text())

    def test_none_is_not_a_refusal(self):
        settings = {"RKE2_CONFIG_FILE": str(self.cfg), "CTX_READ_update_refused": "None"}
        self.assertEqual(0, self.bed.run(SHELLS[0], "multi-node/scripts/ingress_off_prep.sh", settings, workflow="update"))
