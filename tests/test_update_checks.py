import ast
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "multi-node/scripts/update_checks.py"


def load(names):
    """The named functions and constants from update_checks.py, without its dell imports."""
    tree = ast.parse(SCRIPT.read_text())
    body = ast.parse("import os, re").body
    body += [node for node in tree.body
             if (isinstance(node, ast.FunctionDef) and node.name in names)
             or (isinstance(node, ast.Assign)
                 and any(getattr(t, "id", None) in ("UNITS", "END_STATES", "VMS_URL", "GATEWAY") for t in node.targets))]
    namespace = {}
    exec(compile(ast.Module(body=body, type_ignores=[]), SCRIPT, "exec"), namespace)
    return namespace


GB = 2**30
FNS = load(["to_bytes", "disk_sizes", "shrinks", "profile_changes"])


def applied(cpu=4, memory=8 * GB, storage=40 * GB, disks=()):
    return {"resource_constraints": {"cpu": cpu, "memory": memory, "storage": storage},
            "additional_disks": [{"name": n, "disk": "/DataStore0", "storage": s * GB} for n, s in disks]}


class ProfileChangesTests(unittest.TestCase):
    profile_changes = staticmethod(FNS["profile_changes"])
    profile = {"vcpus": 4, "memory": "8GB", "storage": "40GB"}

    def test_same_sizes(self):
        self.assertEqual(self.profile_changes(self.profile, ["cp1", "cp2"],
                                              {"cp1": applied(), "cp2": applied()}), [])

    def test_vcpus_changed(self):
        found = self.profile_changes(dict(self.profile, vcpus=6), ["cp1", "cp2"],
                                     {"cp1": applied(), "cp2": applied()})
        self.assertEqual(found, ["cp1 (vCPUs)", "cp2 (vCPUs)"])

    def test_memory_and_disk_changed(self):
        found = self.profile_changes(dict(self.profile, memory="16GB", storage="60GB"), ["cp1"],
                                     {"cp1": applied()})
        self.assertEqual(found, ["cp1 (memory, OS disk)"])

    def test_agents_are_not_checked(self):
        found = self.profile_changes(dict(self.profile, vcpus=6), ["cp1"],
                                     {"cp1": applied(), "ag1": applied(cpu=2)})
        self.assertEqual(found, ["cp1 (vCPUs)"])

    def test_vm_without_record_is_skipped(self):
        self.assertEqual(self.profile_changes(dict(self.profile, vcpus=6), ["cp1"], {}), [])


class ShrinksTests(unittest.TestCase):
    shrinks = staticmethod(FNS["shrinks"])

    def test_grow_is_fine(self):
        requested = {"ag1": {"name": "ag1", "storage": "50GB", "add_disks": True,
                             "disks": [{"name": "d1", "storage": 20, "storage_unit": "GB"}]}}
        self.assertEqual(self.shrinks(requested, {"ag1": applied(disks=[("d1", 10)])}), [])

    def test_os_disk_shrink(self):
        requested = {"ag1": {"name": "ag1", "storage": "30GB"}}
        self.assertEqual(self.shrinks(requested, {"ag1": applied()}), ["ag1: OS disk 40GB -> 30GB"])

    def test_additional_disk_shrink(self):
        requested = {"cp1": {"name": "cp1", "storage": "40GB", "add_disks": True,
                             "disks": [{"name": "d1", "storage": 5}]}}
        self.assertEqual(self.shrinks(requested, {"cp1": applied(disks=[("d1", 10)])}),
                         ["cp1: disk d1 10GB -> 5GB"])

    def test_removed_disk_is_not_a_shrink(self):
        requested = {"cp1": {"name": "cp1", "storage": "40GB", "add_disks": False, "disks": None}}
        self.assertEqual(self.shrinks(requested, {"cp1": applied(disks=[("d1", 10)])}), [])

    def test_vm_not_requested_is_skipped(self):
        self.assertEqual(self.shrinks({}, {"cp1": applied()}), [])


class VmChangesTests(unittest.TestCase):
    names = ["vm_changes", "disk_sizes", "to_bytes"]
    size = {"vcpus": 4, "memory": "8GB"}

    def changes(self, size=size, storage="40GB", disks=(), on=True, have=None):
        want = {"storage": storage, "add_disks": on,
                "disks": [{"name": n, "storage": s, "storage_unit": "GB"} for n, s in disks]}
        return load(self.names)["vm_changes"](want, size, have or applied())

    def test_unchanged(self):
        self.assertFalse(self.changes())
        self.assertFalse(self.changes(disks=[("d1", 5)], have=applied(disks=[("d1", 5)])))

    def test_each_setting(self):
        self.assertTrue(self.changes(size={"vcpus": 6, "memory": "8GB"}))
        self.assertTrue(self.changes(size={"vcpus": 4, "memory": "16GB"}))
        self.assertTrue(self.changes(storage="50GB"))
        self.assertTrue(self.changes(disks=[("d1", 5)]))

    def test_a_vm_that_keeps_its_sizes_only_counts_disks(self):
        self.assertFalse(self.changes(size=None, storage="50GB"))
        self.assertTrue(self.changes(size=None, disks=[("d1", 5)]))

    def test_disks_that_are_switched_off_do_not_count(self):
        self.assertFalse(self.changes(disks=[("d1", 5)], on=False))


class Row:
    def __init__(self, **props):
        self.runtime_properties = props


class MgmtNicRisksTests(unittest.TestCase):
    """Which VMs of a cluster the update would cut off."""

    def risks(self, control_planes=1, moved=("cp1", "cp2", "ag1"), kept=(), updated=(), **change):
        fns = load(["vm_changes", "disk_sizes", "to_bytes", "mgmt_nic_risks"])
        rows = {}
        for name in ("cp1", "cp2", "ag1"):
            config = {**applied(), "name": name, "location": "NODE1"}
            rows[name] = Row(expected_configuration=config, name=name, **({"update_vm_config": {"cpu": 4}} if name in updated else {}))

        class Instances:
            def list(self, deployment_id, node_id):
                if node_id == "vm":
                    return [rows[deployment_id]]
                return [Row(mgmt_nic_kept=True)] if deployment_id in kept else [Row()]

        fns["moved_to"] = lambda props: "NODE2" if props["name"] in moved else None
        fns["inputs"] = {
            "control_planes": control_planes,
            "cp_profile": {"vcpus": change.get("cp_vcpus", 4), "memory": "8GB", "storage": "40GB"},
            "ag_profile": {"vcpus": change.get("ag_vcpus", 4), "memory": "8GB"},
            "vms": [{"name": n, "role": "agent" if n[0] == "a" else "control_plane", "storage": "40GB",
                     "add_disks": n in change.get("disk_on", ()), "disks": [{"name": "d1", "storage": 5}]}
                    for n in ("cp1", "cp2", "ag1")]}
        client = type("Client", (), {"node_instances": Instances()})()
        return fns["mgmt_nic_risks"](client, list(rows)) or ""

    def test_nothing_changes(self):
        self.assertEqual("", self.risks())

    def test_resized_agent_that_moved(self):
        reason = self.risks(ag_vcpus=6)
        self.assertIn("ag1 (created on NODE1, now on NODE2)", reason)
        self.assertNotIn("cp1", reason)

    def test_one_control_plane(self):
        self.assertIn("cp1", self.risks(cp_vcpus=6))
        self.assertIn("cp1", self.risks(disk_on=("cp1",)))

    def test_several_control_planes_only_cp1s_disks_change(self):
        self.assertEqual("", self.risks(control_planes=3, cp_vcpus=6))
        self.assertEqual("", self.risks(control_planes=3, disk_on=("cp2",)))
        self.assertIn("cp1", self.risks(control_planes=3, disk_on=("cp1",)))

    def test_safe_vms(self):
        self.assertEqual("", self.risks(ag_vcpus=6, moved=()))
        self.assertEqual("", self.risks(ag_vcpus=6, kept=("ag1",)))
        self.assertEqual("", self.risks(ag_vcpus=6, updated=("ag1",)))


if __name__ == "__main__":
    unittest.main()
