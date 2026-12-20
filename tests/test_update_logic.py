"""The update logic of an RKE2 upgrade (1.4.0.0): what is refused, what drifts, what is checked after.

    python3 -m unittest discover -s tests
"""
import ast
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STANDALONE = ROOT / "tech-ops/scripts/update_logic.py"
MULTI = ROOT / "multi-node/scripts/update_checks.py"


def load_standalone():
    """update_logic.py without its call to main() (main imports dell)."""
    tree = ast.parse(STANDALONE.read_text())
    tree.body = [n for n in tree.body if not (isinstance(n, ast.Expr) and isinstance(n.value, ast.Call))]
    namespace = {}
    exec(compile(tree, STANDALONE, "exec"), namespace)
    return namespace


MULTI_NAMES = ["rke2", "step_name", "version_problem", "going_back", "unfinished", "unfinished_drift", "unfinished_problem", "installer_release", "text", "setting", "desired_state",
               "airgapped", "running", "version_changes", "installer_moves", "package_moves", "upgrade_installer",
               "version_refusals", "ingress_prep_needed", "upgrade_drift", "postupdate_problems"]
MULTI_CONSTANTS = ("STEP_VERSIONS", "DEFAULT_SCRIPT_URL", "MIN_UPGRADE_INSTALLER", "DEFAULTS")


def load_multi():
    """The upgrade functions of multi-node's update_checks.py, without its dell imports."""
    tree = ast.parse(MULTI.read_text())
    body = ast.parse("import re").body
    body += [n for n in tree.body
             if (isinstance(n, ast.FunctionDef) and n.name in MULTI_NAMES)
             or (isinstance(n, ast.Assign) and any(getattr(t, "id", None) in MULTI_CONSTANTS for t in n.targets))]
    namespace = {}
    exec(compile(ast.Module(body=body, type_ignores=[]), MULTI, "exec"), namespace)
    return namespace


S = load_standalone()
M = load_multi()
V35, V36, V36_6 = "v1.35.12+rke2r1", "v1.36.8+rke2r1", "v1.36.6+rke2r1"
REG = {"registry_url": "reg.lab:443"}


def facts(version, nodes=None, highest=None, **more):
    return dict({"version": version, "highest": highest or version,
                 "nodes": nodes or {"n1": version}, "installer_version": "2.1.0",
                 "installer_url": S["DEFAULT_SCRIPT_URL"]}, **more)


class SharedTests(unittest.TestCase):
    def test_the_version_helpers_are_the_same(self):
        def shared(path):
            text = path.read_text()
            return text[text.index("# --- RKE2 versions"):text.index("# --- end of the shared part")].splitlines()[1:]
        self.assertEqual(shared(STANDALONE), shared(MULTI))

    def test_both_entry_points_have_the_same_upgrade_script(self):
        self.assertEqual((ROOT / "tech-ops/scripts/rke2_upgrade.sh").read_text(),
                         (ROOT / "multi-node/scripts/rke2_upgrade.sh").read_text())

    def test_constants_agree(self):
        for name in ("DEFAULT_SCRIPT_URL", "MIN_UPGRADE_INSTALLER"):
            self.assertEqual(S[name], M[name], name)


class VersionTests(unittest.TestCase):
    problem = staticmethod(S["version_problem"])

    def test_parse(self):
        rke2 = S["rke2"]
        self.assertEqual((1, 36, 8, 1), rke2(V36))
        self.assertEqual((1, 36, 8, 0), rke2("v1.36.8"))
        self.assertLess(rke2("v1.36.8+rke2r1"), rke2("v1.36.8+rke2r2"))
        self.assertLess(rke2("v1.36.9+rke2r1"), rke2("v1.36.10+rke2r1"))
        self.assertIsNone(rke2("stable"))

    def test_allowed(self):
        for low, high, asked in ((V35, V35, V36), (V36_6, V36_6, V36), (V35, V36, V36), (V36, V36, V36)):
            with self.subTest(low=low, asked=asked):
                self.assertIsNone(self.problem(asked, low, high))

    def test_lower_is_refused(self):
        self.assertIn("is older", self.problem(V36_6, V36, V36))
        self.assertIn("is older", self.problem("v1.36.8+rke2r1", "v1.36.8+rke2r2", "v1.36.8+rke2r2"))
        self.assertIn("is older", self.problem(V35, V35, V36))  # a partly upgraded cluster

    def test_minor_jump_names_the_step(self):
        found = self.problem(V36, "v1.34.13+rke2r1", "v1.34.13+rke2r1")
        self.assertIn("more than one Kubernetes minor", found)
        self.assertIn(f"Update to {V35} first", found)
        found = self.problem(V36, "v1.33.1+rke2r1", "v1.33.1+rke2r1")
        self.assertIn("the newest v1.34 release, then v1.35.12+rke2r1", found)

    def test_not_a_version(self):
        self.assertIn("isn't a version", self.problem("stable", V35, V35))


class StandaloneRefusalTests(unittest.TestCase):
    refusals = staticmethod(S["refusals"])

    def test_install_upgrade_allowed(self):
        old = {"run_arg": "install", "rke2_version": V35}
        self.assertEqual([], self.refusals(dict(old, rke2_version=V36), old, facts(V35)))
        self.assertEqual([], self.refusals(dict(old, rke2_version=V36), old, None))  # from 1.3.0.0

    def test_without_facts_the_stored_version_counts(self):
        old = {"run_arg": "install", "rke2_version": V36}
        self.assertIn("is older", self.refusals(dict(old, rke2_version=V35), old, None)[0])

    def test_the_recorded_version_wins_over_the_form(self):
        old = {"run_arg": "install", "rke2_version": V36_6}
        self.assertIn("is older", self.refusals(dict(old, rke2_version=V36_6), old, facts(V36))[0])

    def test_other_tasks_refuse_a_version_change(self):
        for run_arg in ("save", "push", "install velero", "install monitoring"):
            old = {"run_arg": run_arg, "rke2_version": V35}
            with self.subTest(run_arg=run_arg):
                found = self.refusals(dict(old, rke2_version=V36), old, None)
                self.assertIn(f"Install Task is {run_arg}", found[0])
                self.assertEqual([], self.refusals(dict(old), old, None))

    def test_join_is_checked_on_the_vm(self):
        old = {"run_arg": "join", "rke2_version": V35}
        self.assertEqual([], self.refusals(dict(old, rke2_version=V36), old, facts(V35)))
        self.assertEqual([], self.refusals(dict(old, rke2_version=V36_6), old, facts(V35)))

    def test_airgapped_needs_a_registry(self):
        old = {"run_arg": "install", "rke2_version": V36_6, "offline_mode": True, "offline_binary_secret": "a"}
        found = self.refusals(dict(old, rke2_version=V36, offline_binary_secret="b"), old, facts(V36_6))
        self.assertIn("private registry", found[0])
        old.update(REG)
        self.assertEqual([], self.refusals(dict(old, rke2_version=V36, offline_binary_secret="b"), old, facts(V36_6)))

    def test_old_installer(self):
        old_url = S["DEFAULT_SCRIPT_URL"].replace("v2.1.0", "v1.4.0")
        old = {"run_arg": "install", "rke2_version": V35, "script_url": old_url}
        rec = facts(V35, installer_version="1.4.0", installer_url=old_url)
        found = self.refusals(dict(old, rke2_version=V36), old, rec)
        self.assertIn("needs rke2-installer v2.1.0", found[0])
        # Script URL moved to v2.1.0 in the same update: allowed.
        self.assertEqual([], self.refusals(dict(old, rke2_version=V36, script_url=S["DEFAULT_SCRIPT_URL"]), old, rec))
        # Script URL moved to an older release: refused even without a version change.
        found = self.refusals(dict(old, script_url=old_url.replace("v1.4.0", "v1.3.2")), old, facts(V35))
        self.assertIn("runs only v2.1.0", found[0])


class GoingBackTests(unittest.TestCase):
    """After the cluster was restored from the pre-upgrade snapshot, an update to
    the version before records it; any other older version is still refused."""
    def test_standalone(self):
        old = {"run_arg": "install", "rke2_version": V36}
        rec = facts(V36, previous=V35)
        self.assertEqual([], S["refusals"](dict(old, rke2_version=V35), old, rec))
        self.assertIn("is older", S["refusals"](dict(old, rke2_version="v1.35.11+rke2r1"), old, rec)[0])
        self.assertIn("is older", S["refusals"](dict(old, rke2_version=V35), old, facts(V36))[0])
        drift = S["install_drift"](dict(old, rke2_version=V35), old, rec)
        self.assertIn("going back", drift["rke2_version"])
        self.assertIn("Recording", S["warnings"](dict(old, rke2_version=V35), old, rec)[0])

    def test_after_a_partial_upgrade(self):
        old = {"run_arg": "install", "rke2_version": V36}
        rec = facts(V35, nodes={"s1": V36, "a1": V35}, highest=V36, previous=V35)
        self.assertEqual([], S["refusals"](dict(old, rke2_version=V35), old, rec))

    def test_airgapped_needs_no_registry_to_go_back(self):
        old = {"run_arg": "install", "rke2_version": V36, "offline_mode": True}
        self.assertEqual([], S["refusals"](dict(old, rke2_version=V35), old, facts(V36, previous=V35)))

    def test_multi_node(self):
        old = {"rke2_version": V36}
        rec = facts(V36, previous=V35)
        self.assertEqual([], M["version_refusals"](dict(old, rke2_version=V35), old, rec))
        self.assertIn("going back", M["upgrade_drift"]("cluster_upgrade", dict(old, rke2_version=V35), old, rec)["rke2_version"])
        self.assertTrue(M["version_refusals"](dict(old, rke2_version=V35), old, facts(V36)))


class StandaloneDriftTests(unittest.TestCase):
    def test_install_app(self):
        drift = S["install_drift"]
        old = {"run_arg": "install", "rke2_version": V35}
        self.assertEqual({}, drift(dict(old), old, facts(V35)))
        self.assertEqual({"rke2_version"}, set(drift(dict(old, rke2_version=V36), old, facts(V35))))
        self.assertEqual({"state"}, set(drift(dict(old), old, None)))
        self.assertEqual({}, drift(dict(old, rke2_version=V36_6), old, facts(V36)))  # refused: no drift
        # A partly upgraded cluster, the same version asked again: drift, so the update finishes it.
        partly = facts(V35, nodes={"s1": V36, "a1": V35}, highest=V36)
        self.assertEqual({"rke2_version"}, set(drift(dict(old, rke2_version=V36), dict(old, rke2_version=V36), partly)))
        self.assertEqual({}, drift(dict(old, run_arg="save", rke2_version=V36), dict(old, run_arg="save"), None))

    def test_join(self):
        drift = S["install_drift"]
        old = {"run_arg": "join", "rke2_version": V35}
        found = drift(dict(old, rke2_version=V36), old, facts(V35, role="join"))
        self.assertIn("recorded if this node runs it", found["rke2_version"])

    def test_env_precheck(self):
        drift = S["precheck_drift"]
        old = dict({"run_arg": "install", "rke2_version": V36_6, "offline_mode": True, "offline_binary_secret": "a"}, **REG)
        self.assertEqual({"offline_package"}, set(drift(dict(old, rke2_version=V36, offline_binary_secret="b"), old, facts(V36_6))))
        self.assertEqual({"offline_package"}, set(drift(dict(old, offline_binary_secret="b"), old, facts(V36_6))))
        self.assertEqual({}, drift(dict(old), old, facts(V36_6)))
        online = {"run_arg": "install", "rke2_version": V36, "script_url": S["DEFAULT_SCRIPT_URL"]}
        moved = S["DEFAULT_SCRIPT_URL"].replace("v2.1.0", "v2.2.0")
        self.assertEqual({"script_url"}, set(drift(dict(online, script_url=moved), online, facts(V36))))
        # A refused change downloads nothing.
        self.assertEqual({}, drift(dict(online, rke2_version=V36_6, script_url=moved), online, facts(V36)))

    def test_postupdate(self):
        problems = S["postupdate_problems"]
        old = {"run_arg": "install", "rke2_version": V35}
        self.assertEqual([], problems(dict(old, rke2_version=V36), old, facts(V36, nodes={"s1": V36, "a1": V36})))
        found = problems(dict(old, rke2_version=V36), old, facts(V35, nodes={"s1": V36, "a1": V35}, highest=V36))
        self.assertIn("behind: a1", found[0])
        self.assertIn("didn't record", problems(dict(old), old, None)[0])
        self.assertEqual([], problems(dict(old, run_arg="save"), dict(old, run_arg="save"), None))

    def test_desired_state(self):
        record = {"old_inputs": {"rke2_version": V35, "cni_type": "canal"}, "new_inputs": {"rke2_version": V36}}
        self.assertEqual({"rke2_version": V36, "cni_type": "canal"}, S["desired_state"](None, record))
        self.assertEqual({"a": 1}, S["desired_state"]({"a": 1}, None))


class MultiNodeTests(unittest.TestCase):
    def test_refusals_match_standalone(self):
        old = {"rke2_version": V35}
        for want, rec in ((dict(old, rke2_version=V36), facts(V35)), (dict(old, rke2_version="v1.34.1+rke2r1"), facts(V35)),
                          (dict(old, rke2_version="v1.37.0+rke2r1"), facts(V35))):
            with self.subTest(want=want["rke2_version"]):
                self.assertEqual(S["refusals"](want, dict(old, run_arg="install"), rec),
                                 M["version_refusals"](want, old, rec))

    def test_ingress_prep(self):
        need = M["ingress_prep_needed"]
        old = {"rke2_version": V35, "number_of_control_plane": 3, "install_ingress": False}
        self.assertTrue(need(dict(old, rke2_version=V36), old, facts(V35)))
        on = dict(old, install_ingress=True)
        self.assertFalse(need(dict(on, rke2_version=V36), on, facts(V35)))
        self.assertFalse(need(dict(old, rke2_version=V36, number_of_control_plane=1), old, facts(V35)))
        self.assertFalse(need(dict(old, rke2_version=V36), dict(old, rke2_version=V36_6), facts(V36_6)))
        self.assertFalse(need(dict(old, rke2_version="v1.37.0+rke2r1"), old, facts(V35)))

    def test_drift(self):
        drift = M["upgrade_drift"]
        old = {"rke2_version": V35, "number_of_control_plane": 3, "install_ingress": False}
        want = dict(old, rke2_version=V36)
        self.assertEqual({"rke2_version"}, set(drift("cluster_upgrade", want, old, facts(V35))))
        self.assertEqual({"state"}, set(drift("cluster_upgrade", dict(old), old, None)))
        self.assertEqual({"ingress"}, set(drift("install_cp", want, old, facts(V35))))
        self.assertEqual({"ingress"}, set(drift("install_app", want, old, facts(V35))))
        self.assertEqual({}, drift("install_cp", dict(want, install_ingress=True), dict(old, install_ingress=True), facts(V35)))
        self.assertEqual({}, drift("install_ag", want, old, facts(V35)))
        self.assertEqual({}, drift("env_precheck", want, old, facts(V35)))
        gapped = dict(old, offline_mode=True, offline_binary_secret="a", **REG)
        self.assertEqual({"offline_package"}, set(drift("env_precheck", dict(gapped, rke2_version=V36, offline_binary_secret="b"), gapped, facts(V35))))
        # Refused: nothing drifts.
        self.assertEqual({}, drift("cluster_upgrade", dict(old, rke2_version="v1.34.1+rke2r1"), old, facts(V35)))

    def test_postupdate(self):
        problems = M["postupdate_problems"]
        old = {"rke2_version": V35}
        self.assertEqual([], problems({"rke2_version": V36}, old, facts(V36, nodes={"cp1": V36, "ag1": V36})))
        self.assertIn("behind: ag1", problems({"rke2_version": V36}, old, facts(V35, nodes={"cp1": V36, "ag1": V35}, highest=V36))[0])
        self.assertIn("still cordoned: ag1", problems({"rke2_version": V36}, old, facts(V36, unfinished=["ag1"]))[0])
        # Without a version change, a node down isn't this update's failure.
        self.assertEqual([], problems({"rke2_version": V36}, {"rke2_version": V36}, facts(V36, unfinished=["ag1"])))


class UnfinishedTests(unittest.TestCase):
    """An upgrade SUC gave up on: the facts list the nodes, and the same update runs again."""
    def test_standalone_drift_and_postupdate(self):
        old = {"run_arg": "install", "rke2_version": V36}
        rec = facts(V36, unfinished=["a1"])
        drift = S["install_drift"](dict(old), old, rec)
        self.assertIn("a1 not Ready or cordoned", drift["unfinished"])
        self.assertEqual({}, S["install_drift"](dict(old), old, facts(V36)))
        self.assertIn("still cordoned: a1", S["postupdate_problems"](dict(old), dict(old, rke2_version=V35), rec)[0])
        # A join deployment doesn't finish the cluster's upgrade.
        join = {"run_arg": "join", "rke2_version": V36}
        self.assertNotIn("unfinished", S["install_drift"](dict(join), join, rec))

    def test_multi_node_drift(self):
        old = {"rke2_version": V36}
        self.assertIn("ag1", M["upgrade_drift"]("cluster_upgrade", dict(old), old, facts(V36, unfinished=["ag1"]))["unfinished"])


class NoSecretsLoggedTests(unittest.TestCase):
    def test_no_input_values_in_logs(self):
        """The update logic logs reasons and drift items, never the inputs (they hold passwords)."""
        for path in (STANDALONE, MULTI):
            for line in path.read_text().splitlines():
                if "ctx.logger" in line:
                    with self.subTest(file=path.name, line=line.strip()):
                        self.assertNotRegex(line, r"\{(want|old|inputs|record|deployment_inputs)\}")


if __name__ == "__main__":
    unittest.main()


class RefusedUpdateDriftTests(unittest.TestCase):
    """main() of update_logic.py with a fake dell: a node other than update_checks gets no drift in a refused
    update, and records why in update_refused for its scripts."""

    def run_main(self, node, new_inputs, recorded):
        import sys
        import types
        returned, props = [], {"rke2_facts": recorded}

        class Ctx:
            class node: id = node
            class operation: name = "dell.interfaces.lifecycle.check_drift"
            class deployment: id = "dep"
            class instance: runtime_properties = props
            class logger:
                info = warning = staticmethod(lambda msg: None)
            workflow_id, execution_id = "update", "ex"
            returns = staticmethod(returned.append)

        class Client:
            class executions:
                get = staticmethod(lambda i: types.SimpleNamespace(parameters={"update_id": "u"}))
            class deployment_updates:
                get = staticmethod(lambda i, _include=None: {
                    "old_inputs": {"run_arg": "install", "rke2_version": V36},
                    "new_inputs": new_inputs})
            class node_instances:
                list = staticmethod(lambda **kw: [types.SimpleNamespace(runtime_properties=props)])

        dell = types.ModuleType("dell")
        dell.ctx = Ctx
        exceptions = types.ModuleType("dell.exceptions")
        exceptions.NonRecoverableError = RuntimeError
        manager = types.ModuleType("dell.manager")
        manager.get_rest_client = lambda: Client
        saved = {k: sys.modules.get(k) for k in ("dell", "dell.exceptions", "dell.manager")}
        sys.modules.update({"dell": dell, "dell.exceptions": exceptions, "dell.manager": manager})
        try:
            S["main"]()
        finally:
            for k, v in saved.items():
                if v is None:
                    sys.modules.pop(k, None)
                else:
                    sys.modules[k] = v
        return returned, props

    def test_refused(self):
        for node in ("install_app", "env_precheck"):
            with self.subTest(node=node):
                returned, props = self.run_main(node, {"rke2_version": V36_6}, facts(V36))
                self.assertEqual([None], returned)
                self.assertIn("older", props["update_refused"])

    def test_not_refused(self):
        returned, props = self.run_main("install_app", {"rke2_version": V36}, facts(V36))
        self.assertEqual("", props["update_refused"])
