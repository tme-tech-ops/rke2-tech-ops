"""The blueprint YAML: how the install nodes run, and what the inputs accept.

    python3 -m unittest discover -s tests
"""
import re
import unittest
from pathlib import Path

import jmespath
import yaml

ROOT = Path(__file__).resolve().parents[1]


def nodes(path):
    return yaml.safe_load((ROOT / path).read_text())["node_templates"]


def inputs(path):
    return yaml.safe_load((ROOT / path).read_text())["inputs"]


def op(node, name):
    return node["interfaces"]["dell.interfaces.lifecycle"][name]


def process(operation):
    return (operation["inputs"].get("process") or {}).get("env") or {}


def quoted(value):
    """A text value the fabric plugin exports unquoted must be wrapped in single quotes."""
    return isinstance(value, dict) and "concat" in value and value["concat"][0] == "'" and value["concat"][-1] == "'"


STANDALONE = "tech-ops/definitions.yaml"
BASE = "multi-node/base_definitions.yaml"
SCALE = "multi-node/vm/scale_definitions.yaml"
# Booleans, numbers and fixed words, which need no quotes.
UNQUOTED = {"OFFLINE_MODE", "ENABLE_CIS", "MAX_PODS", "INSTALL_INGRESS", "INSTALL_SERVICELB",
            "INSTALL_LOCAL_PATH_PROVISIONER", "INSTALL_DNS_UTILITY", "CONTROL_PLANE_TAINT", "DEBUG",
            "RKE2_FORCE_ONLINE", "PUSH_SAVE_VELERO", "PUSH_SAVE_MONITORING", "MONITORING_LOKI_PORT",
            "MONITORING_PROMETHEUS_PORT", "UPLOAD_OFFLINE_PACKAGE", "ROLE", "PUSH_IMAGES", "UPGRADE_WAIT_TIMEOUT"}

SCRIPT_NODES = [
    (STANDALONE, "env_precheck", "create"), (STANDALONE, "install_app", "create"),
    (STANDALONE, "install_app", "stop"), (STANDALONE, "env_postcheck", "create"),
    (BASE, "env_precheck", "create"), (BASE, "install_app", "create"), (BASE, "install_app", "stop"),
    (BASE, "env_postcheck", "create"),
    (SCALE, "cp_env_precheck", "create"), (SCALE, "install_cp", "create"), (SCALE, "install_cp", "stop"),
    (SCALE, "cp_env_postcheck", "create"), (SCALE, "ag_env_precheck", "create"),
    (SCALE, "install_ag", "create"), (SCALE, "install_ag", "stop"), (SCALE, "ag_env_postcheck", "create"),
    # The update steps of an RKE2 upgrade (1.4.0.0).
    (STANDALONE, "env_precheck", "update"), (STANDALONE, "install_app", "update"),
    (BASE, "env_precheck", "update"), (BASE, "install_app", "update"), (SCALE, "install_cp", "update"),
    (SCALE, "cluster_upgrade", "create"), (SCALE, "cluster_upgrade", "update"),
]


class DefinitionsTests(unittest.TestCase):
    def test_scripts_exist_and_values_quoted(self):
        for path, node, name in SCRIPT_NODES:
            with self.subTest(node=node, op=name, file=path):
                operation = op(nodes(path)[node], name)
                self.assertEqual(operation["implementation"], "fabric.fabric_plugin.tasks.run_script")
                self.assertTrue((ROOT / operation["inputs"]["script_path"]).is_file())
                for key, value in process(operation).items():
                    if key not in UNQUOTED:
                        self.assertTrue(quoted(value), f"{key} isn't single-quoted")

    def test_no_retries(self):
        for path, node, name in SCRIPT_NODES:
            if name == "stop":
                continue
            with self.subTest(node=node, file=path):
                self.assertEqual(op(nodes(path)[node], name)["inputs"].get("non_recoverable_error_exit_codes"), [1])

    def test_roles(self):
        self.assertEqual(process(op(nodes(BASE)["install_app"], "create"))["ROLE"], "cp1")
        self.assertEqual(process(op(nodes(SCALE)["install_cp"], "create"))["ROLE"], "cp")
        self.assertEqual(process(op(nodes(SCALE)["install_ag"], "create"))["ROLE"], "agent")

    def test_secrets_only_where_used(self):
        """The prechecks no longer see the join token or the registry password."""
        for path, node in [(STANDALONE, "env_precheck"), (BASE, "env_precheck"), (SCALE, "cp_env_precheck"),
                           (SCALE, "ag_env_precheck")]:
            names = set(process(op(nodes(path)[node], "create")))
            self.assertFalse(names & {"REG_PASS", "JOIN_TOKEN"}, node)
        for path, node in [(SCALE, "install_cp"), (SCALE, "install_ag")]:
            self.assertIn("JOIN_TOKEN", process(op(nodes(path)[node], "create")))

    def test_stop_gets_the_data_paths(self):
        for path, node in [(STANDALONE, "install_app"), (BASE, "install_app"), (SCALE, "install_cp"),
                           (SCALE, "install_ag")]:
            names = set(process(op(nodes(path)[node], "stop")))
            self.assertTrue({"RKE2_DATA", "KUBELET_DATA", "PVC_DATA", "INSTALL_LOCAL_PATH_PROVISIONER"} <= names)

    def test_upgrade_steps(self):
        """The upgrade runs from the server that installed the cluster, and no VM step
        of an install or a join reinstalls RKE2 in an update."""
        self.assertEqual(op(nodes(STANDALONE)["install_app"], "update")["inputs"]["script_path"],
                         "tech-ops/scripts/rke2_upgrade.sh")
        self.assertEqual(op(nodes(SCALE)["cluster_upgrade"], "update")["inputs"]["script_path"],
                         "multi-node/scripts/rke2_upgrade.sh")
        for path, node in [(BASE, "install_app"), (SCALE, "install_cp")]:
            self.assertEqual(op(nodes(path)[node], "update")["inputs"]["script_path"],
                             "multi-node/scripts/ingress_off_prep.sh")
        self.assertNotIn("update", nodes(SCALE)["install_ag"]["interfaces"]["dell.interfaces.lifecycle"])
        env = process(op(nodes(SCALE)["cluster_upgrade"], "update"))
        self.assertEqual(env["JOIN_TOKEN"], {"concat": ["'", "", "'"]})
        expression = env["RUN_ARG"]["concat"][1]["jmespath"][0]
        found = {args: jmespath.search(expression, list(args)) for args in
                 ((True, "reg:443"), (True, ""), (False, "reg:443"), (True, None), (False, None))}
        self.assertEqual({(True, "reg:443"): "install push", (True, ""): "install", (False, "reg:443"): "install",
                          (True, None): "install", (False, None): "install"}, found)
        # It runs after every other node of the cluster.
        targets = {r["target"] for r in nodes(SCALE)["cluster_upgrade"]["relationships"]}
        self.assertEqual({"env_postcheck", "cp_env_postcheck", "ag_env_postcheck"}, targets)

    def test_package_secret_read_directly(self):
        """An update that selects another package secret changes its URL and user too."""
        for path, node in [(STANDALONE, "env_precheck"), (BASE, "env_precheck"), (SCALE, "cp_env_precheck")]:
            env = process(op(nodes(path)[node], "create"))
            for name, key in (("OFFLINE_BINARY_URL", "binary_image_url"),
                              ("OFFLINE_BINARY_USER", "binary_image_access_user")):
                self.assertEqual({"get_secret": [{"get_input": "offline_binary_secret"}, key]},
                                 env[name]["concat"][1], (path, node, name))

    def test_postchecks_sudo(self):
        # Standalone runs as the VM user, so ~ is where the installer left the save package.
        self.assertFalse(op(nodes(STANDALONE)["env_postcheck"], "create")["inputs"].get("use_sudo", False))


PIN = "https://github.com/Chubtoad5/rke2-installer/releases/download/v2.1.0/rke2_installer.sh"

GOOD = {
    "rke2_version": ["v1.36.6+rke2r1", "v1.36.12+rke2r10", "v1.34.5+rke2r1", "v1.33.13+rke2r2", "v1.9.1+rke2r1"],
    "cluster_cidr": ["10.42.0.0/16", "10.42.0.0/16,2001:cafe:42::/56"],
    "rke2_data": ["default", "/opt/rke2", "/data/rke2-data_1"],
    "tls_san": ["", "rke2.example.com", "192.168.1.50"],
    "join_server": ["", "rke2.example.com", "10.0.0.5"],
    "join_token": ["", "K10abc::server:def"],
    "cluster_name": ["", "edge-lab", "Edge.Lab_2"],
    "velero_backup_namespaces": ["", "default", "default,apps"],
    "velero_backup_schedule": ["", "0 2 * * *", "@daily", "0 */6 * * MON-FRI"],
    "velero_backup_ttl": ["720h", "720h0m0s"],
    # Installer v1.4.0 writes every other key as it is (R15).
    "velero_s3_access_key": ["", "AKIAIOSFODNN7EXAMPLE", "a\"b", "ab\\c", "a#b;c", "abc\""],
    "velero_s3_secret_key": ["", "wJalrXUtnFEMI/K7MDENG+bPxRfiCY=", "\\m", "x\\"],
    "monitor_exclude_ns": ["kube-system kube-public default"],
    "prometheus_storage_size": ["50Gi", "1.5Ti"],
    "helm_version": ["", "4.0.1", "v3.12.0"],
    "script_url": [PIN, "https://example.com/x/rke2_installer.sh"],
}
BAD = {
    "rke2_version": ["1.34.5", "v1.34.5", "v1.34.5+rke2r1'", "v1.37.0+rke2r1", "v1.37.3+rke2r1", "v1.40.1+rke2r1", "v1.100.0+rke2r1", "v2.0.0+rke2r1"],
    "cluster_cidr": ["10.42.0.0", "10.42.0.0/16 ", "a'b/16"],
    "rke2_data": ["relative/path", "/opt/rke 2", "/opt/'x", ""],
    "tls_san": ["https://rke2.example.com", "Rke2.Example.com", "rke2", "a'b.com"],
    "join_server": ["rke2:6443", "x'y.com"],
    "join_token": ["K10 abc", "K10'abc"],
    "cluster_name": ["Edge Lab", "edge'lab", "-edge"],
    "velero_backup_namespaces": ["*", "default apps", "a'b"],
    "velero_backup_schedule": ["0 2 * * *'", "0  2 * * *", "$(id)"],
    # What installer v1.4.0 refuses because Velero's credentials file would read it changed (R15).
    "velero_s3_access_key": ["\"abc\"", "\"", "ab\\\"c", "ab\\nc", "a b", "a'b", "a\x01b"],
    "velero_s3_secret_key": ["\"\"", "\\n", " ab", "\tab", "(){x}", "()"],
    # sudo -E drops a value starting with () (sudoers: a possible bash function), found in r26 testing.
    "monitor_exclude_ns": ["kube-system  default", "a*b"],
    "helm_version": ["4.0 .1", "'4'"],
    "script_url": ["https://example.com/x/install.sh", "https://example.com/x'y/rke2_installer.sh",
                   "https://example.com/$x/rke2_installer.sh"],
}


class InputPatternTests(unittest.TestCase):
    def pattern(self, path, name):
        for c in inputs(path)[name].get("constraints") or []:
            if "pattern" in c:
                return c["pattern"]
        self.fail(f"{name} has no pattern")

    def test_good_and_bad(self):
        for path in ("tech-ops/inputs.yaml", "multi-node/deploy_inputs.yaml"):
            defined = inputs(path)
            for name, values in GOOD.items():
                if name not in defined:
                    continue
                for v in values:
                    with self.subTest(file=path, input=name, value=v):
                        self.assertTrue(re.search(self.pattern(path, name), v))
            for name, values in BAD.items():
                if name not in defined:
                    continue
                for v in values:
                    with self.subTest(file=path, input=name, value=v):
                        self.assertFalse(re.search(self.pattern(path, name), v))

    def test_every_text_input_refuses_a_single_quote(self):
        for path in ("tech-ops/inputs.yaml", "multi-node/deploy_inputs.yaml"):
            for name, spec in inputs(path).items():
                if spec.get("type") != "string" or spec.get("hidden") or "valid_values" in str(spec.get("constraints")):
                    continue
                # Not for a shell: fabric's SSH user, and the VM component's blueprint.
                if name in ("cp_1_vm_user_name", "utility_blueprint_id", "utility_blueprint_revision"):
                    continue
                with self.subTest(file=path, input=name):
                    pat = self.pattern(path, name)
                    self.assertFalse(re.search(pat, "a'b"), pat)

    def test_defaults_match(self):
        for path in ("tech-ops/inputs.yaml", "multi-node/deploy_inputs.yaml"):
            for name, spec in inputs(path).items():
                default = spec.get("default")
                for c in spec.get("constraints") or []:
                    if "pattern" in c and isinstance(default, str):
                        with self.subTest(file=path, input=name):
                            self.assertTrue(re.search(c["pattern"], default))

    def test_ingress_controller(self):
        """The list's values reach the installer as its own words, and Automatic as empty."""
        for path, defs in ((STANDALONE, "tech-ops/inputs.yaml"), (BASE, "multi-node/deploy_inputs.yaml"),
                           (SCALE, "multi-node/deploy_inputs.yaml")):
            node = {STANDALONE: "install_app", BASE: "install_app", SCALE: "install_cp"}[path]
            expression = process(op(nodes(path)[node], "create"))["INGRESS_CONTROLLER"]["concat"][1]["jmespath"][0]
            spec = inputs(defs)["ingress_controller"]
            self.assertEqual("Automatic", spec["default"])
            found = {v: jmespath.search(expression, [v]) for v in spec["constraints"][0]["valid_values"] + [None]}
            self.assertEqual({"Automatic": "", "Traefik": "traefik", "NGINX": "ingress-nginx", None: ""}, found, path)

    def test_every_visible_input_is_in_a_group(self):
        for main, files in (("rke2_tech_ops.yaml", ["tech-ops/inputs.yaml"]),
                            ("rke2_tech_ops_multi-node.yaml", ["multi-node/deploy_inputs.yaml"])):
            groups = yaml.safe_load((ROOT / main).read_text())["input_groups"]
            for path in files:
                for name, spec in inputs(path).items():
                    if not spec.get("hidden"):
                        with self.subTest(input=name, file=path):
                            self.assertIn(name, groups[spec["display"]["group"]]["inputs"])

    def test_updatable(self):
        """What an update can change (1.4.0.0): the version, the package secret, Script URL
        and the wait; multi-node also the VMs' sizes and disks and the utility revision."""
        standalone = {"rke2_version", "offline_binary_secret", "script_url", "upgrade_wait_timeout"}
        for path, extra in (("tech-ops/inputs.yaml", set()), ("multi-node/deploy_inputs.yaml", None)):
            found = {name for name, spec in inputs(path).items() if spec.get("allow_update")}
            if extra is None:
                self.assertTrue(standalone <= found, path)
            else:
                self.assertEqual(standalone, found, path)

    def test_pin(self):
        for path in ("tech-ops/inputs.yaml", "multi-node/deploy_inputs.yaml"):
            self.assertEqual(inputs(path)["script_url"]["default"], PIN)


if __name__ == "__main__":
    unittest.main()
