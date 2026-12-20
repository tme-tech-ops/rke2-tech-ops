"""Makes an update the cluster's VMs must not take fail visibly.

Three kinds of change are refused, and the VMs stay as they are:

- A disk that would shrink. The utility VM leaves the VM alone (the Endpoint
  refuses to shrink a disk, and a failed VM update can turn into delete +
  create of the VM with "Run automatic reinstall").
- A control plane profile change (vCPUs, memory, OS disk) when the cluster has
  more than one control plane. The VMs would restart at the same time and etcd
  would lose its quorum. The control plane VMs keep their install-time sizes in
  the component inputs, so the change doesn't reach them. (CP1 keeps them from
  prep_config's record; a cluster created before 1.2 has none, so its CP1
  follows the profile while CP2-3 keep theirs: one restart, quorum kept.)
  Disks don't need this: only CP1's disks can change, so at most one control
  plane restarts for a disk change.
- A change to a VM that has moved to another cluster node and was never changed
  before. DDPC 4.4 would remove its management NIC for good (mgmt_nic_risks).

This node makes the reason visible: its check_drift reports it as drift, so its
update operation runs and fails with the reason; with automatic reinstall it is
reinstalled instead, and its create fails with the same reason.

The requested sizes come from the operation inputs (evaluated with the update's
new inputs); the current ones from each VM's record of what was last applied
(expected_configuration of the utility deployment's `vm` node).

It also warns, at the start of an update, when an app deployed on a VM will
block it (see force_warnings). Warnings never fail the update.

The same script runs as check_drift, update and create (ctx.operation.name).

Since 1.4.0.0 it also handles RKE2 upgrades, for update_checks and other nodes
(ctx.node.id):

- update_checks refuses a version the cluster can't take (lower, more than one
  Kubernetes minor ahead, air-gapped without a registry, an installer older
  than v2.1.0), and a version change together with a VM change.
- env_precheck (CP1): drift when, air-gapped, the version or the offline
  package's secret changes (its update downloads the package again), or online
  when Script URL changes.
- install_app (CP1) and install_cp (CP2-3): drift when the cluster has the
  ingress off and more than one control plane and goes from 1.35 or older to
  1.36 or later: their update adds rke2-traefik to 'disable:'
  (ingress_off_prep.sh), before the upgrade runs.
- cluster_upgrade: drift when the cluster needs work (a new version, a new
  installer, nothing recorded yet); its update runs rke2_upgrade.sh on CP1.
  postupdate checks the recorded result.

The version logic reads the update record (old inputs overlaid with the inputs
the update sent: right in preview too) and cluster_upgrade's rke2_facts.
"""
import os
import re

import requests

from dell import ctx
from dell.exceptions import NonRecoverableError
from dell.manager import get_rest_client
from dell.state import ctx_parameters as inputs

ACTIVE = ("pending", "queued", "started", "scheduled")
UNITS = {"KB": 2**10, "MB": 2**20, "GB": 2**30, "TB": 2**40, "PB": 2**50}
GATEWAY = os.getenv("EO_URL", "internal-ingress-gateway.istio-system.svc.cluster.local")
VMS_URL = "http://{0}/compute/api/v2/vms?search=extra.ece_ref_name:{1}"
END_STATES = ("deployed", "uninstalled", "uninstall_cancelled", "install_cancelled")
VM_NODES = ("base_vm", "add_cp_vm", "add_ag_vm")


def to_bytes(size, unit=None):
    if isinstance(size, int) and not unit:
        return size
    if unit:
        size = f"{size}{unit}"
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([KMGTP]B)\s*", str(size or "").upper())
    return int(float(match.group(1)) * UNITS[match.group(2)]) if match else None


def disk_sizes(disks, requested=False):
    """{disk name: bytes}. The VM record stores bytes without a unit; requested
    disks give a size in storage_unit (GB when it's left out)."""
    return {d.get("name"): (d["storage"] if not requested and "storage_unit" not in d
                            and isinstance(d.get("storage"), int)
                            else to_bytes(d.get("storage"), d.get("storage_unit") or "GB"))
            for d in disks or [] if isinstance(d, dict)}


def updating(client):
    return any(e.get("workflow_id") == "update" and e.get("status") in ACTIVE
               for e in client.executions.list(deployment_id=ctx.deployment.id,
                                                _include=["workflow_id", "status"]))


def vm_deployments(client):
    """Ids of this deployment's VM deployments (the utility components)."""
    found = []
    for node_id in VM_NODES:
        for inst in client.node_instances.list(deployment_id=ctx.deployment.id, node_id=node_id):
            child_id = ((inst.runtime_properties or {}).get("deployment") or {}).get("id")
            if child_id:
                found.append(child_id)
    return found


def applied_configs(client, children):
    """{vm name: expected_configuration} of this deployment's VMs."""
    found = {}
    for child_id in children:
        for vm in client.node_instances.list(deployment_id=child_id, node_id="vm"):
            config = (vm.runtime_properties or {}).get("expected_configuration") or {}
            if config.get("name"):
                found[config["name"]] = config
    return found


def shrinks(requested, applied):
    """Disks the update would make smaller, per VM."""
    found = []
    for name, config in applied.items():
        want = requested.get(name)
        if not want:
            continue
        new = to_bytes(want.get("storage"))
        old = to_bytes((config.get("resource_constraints") or {}).get("storage"))
        if new and old and new < old:
            found.append(f"{name}: OS disk {old // 2**30}GB -> {new // 2**30}GB")
        new_disks = disk_sizes(want.get("disks") if want.get("add_disks") else [], requested=True)
        for disk, old_size in disk_sizes(config.get("additional_disks")).items():
            new_size = new_disks.get(disk)
            if new_size and old_size and new_size < old_size:
                found.append(f"{name}: disk {disk} {old_size // 2**30}GB -> {new_size // 2**30}GB")
    return found


def profile_changes(profile, cp_names, applied):
    """Control plane VMs whose size differs from the requested profile."""
    want = {"vCPUs": profile.get("vcpus"), "memory": to_bytes(profile.get("memory")),
            "OS disk": to_bytes(profile.get("storage"))}
    found = []
    for name in cp_names:
        limits = (applied.get(name) or {}).get("resource_constraints")
        if not limits:
            continue
        have = {"vCPUs": limits.get("cpu"), "memory": to_bytes(limits.get("memory")),
                "OS disk": to_bytes(limits.get("storage"))}
        changed = [key for key in want if want[key] and have[key] and want[key] != have[key]]
        if changed:
            found.append(f"{name} ({', '.join(changed)})")
    return found


def cp1_keeps_sizes(client):
    """Has CP1 an install-time size record (prep_config, 1.2 and later)?"""
    for inst in client.node_instances.list(deployment_id=ctx.deployment.id, node_id="prep_config"):
        if (inst.runtime_properties or {}).get("cp_vcpus") is not None:
            return True
    return False


def problem(client, children):
    vms = [vm for vm in inputs.get("vms") or [] if vm.get("name")]
    requested = {vm["name"]: vm for vm in vms}
    applied = applied_configs(client, children)
    reasons = []
    control_planes = int(inputs.get("control_planes") or 1)
    if control_planes > 1:
        cp_names = [vm["name"] for vm in vms if vm.get("role") == "control_plane"]
        changed = profile_changes(inputs.get("cp_profile") or {}, cp_names, applied)
        if changed:
            kept = ("The control planes keep their sizes" if cp1_keeps_sizes(client) else
                    "CP2-3 were not changed; this cluster was created before 1.2, so CP1 "
                    "follows the profile (one restart, quorum kept)")
            reasons.append(
                f"This cluster has {control_planes} control planes. A control plane profile change "
                f"(vCPUs, memory, OS disk) would restart them at the same time and etcd would lose "
                f"its quorum, so it isn't applied: {'; '.join(changed)}. {kept}; set the Control "
                f"Plane Profile back to the current sizes. Agent sizes and disks, and CP1's disks, "
                f"can change.")
    found = shrinks(requested, applied)
    if found:
        reasons.append("Disks can only grow (the Endpoint refuses to shrink them): " + "; ".join(found)
                       + ". The Endpoint refuses a smaller disk; update again with sizes at least as large as now.")
    return " ".join(reasons) or None


def vm_changes(want, size, applied):
    """Does the update change this VM? Compares the settings an update can change:
    vCPUs, memory and disks (size is the profile its role uses, None when the VM
    keeps its sizes)."""
    limits = applied.get("resource_constraints") or {}
    if size and (size.get("vcpus") != limits.get("cpu")
                 or to_bytes(size.get("memory")) != to_bytes(limits.get("memory"))
                 or to_bytes(want.get("storage")) != to_bytes(limits.get("storage"))):
        return True
    return (disk_sizes(want.get("disks") if want.get("add_disks") else [], requested=True)
            != disk_sizes(applied.get("additional_disks")))


def moved_to(props):
    """The node this VM moved to, if it has its management NIC. None if it didn't move."""
    ref = (props.get("vm_details") or {}).get("name")
    created_on = (props.get("expected_configuration") or {}).get("location")
    if not ref or not created_on:
        return None
    response = requests.get(VMS_URL.format(GATEWAY, ref), timeout=30)
    response.raise_for_status()
    for record in response.json().get("results") or []:
        extra = record.get("extra") or {}
        if extra.get("ece_ref_name") != ref or not extra.get("cluster_id"):
            continue
        taps = [(t.get("vmInterface") or {}).get("name") for t in extra.get("tap_interfaces") or []]
        if extra.get("parent_id") not in (None, created_on) and "MGMT-VNIC" in taps:
            return extra["parent_id"]
    return None


def mgmt_nic_risks(client, children):
    """VMs this update would cut off. On a DDPC 4.4 cluster, a VM whose first
    change comes after a move loses its management NIC for good. One change
    before the move makes it safe: the one the utility blueprint (1.3.0.0 and
    later) sends at install, or an earlier update (update_vm_config)."""
    several = int(inputs.get("control_planes") or 1) > 1
    vms = {vm["name"]: vm for vm in inputs.get("vms") or [] if vm.get("name")}
    cp1 = next(iter(vms), None)  # CP1 is first in the list
    found = []
    for child_id in children:
        for vm in client.node_instances.list(deployment_id=child_id, node_id="vm"):
            props = vm.runtime_properties or {}
            applied = props.get("expected_configuration") or {}
            name = applied.get("name")
            want = vms.get(name)
            if not want or props.get("update_vm_config"):
                continue
            if want.get("role") == "control_plane":
                if name != cp1:
                    continue  # CP2-3's sizes and disks never change
                # With several control planes the profile doesn't reach CP1 either.
                size = None if several else inputs.get("cp_profile")
            else:
                size = inputs.get("ag_profile")
            if not vm_changes(want, size, applied):
                continue
            infos = client.node_instances.list(deployment_id=child_id, node_id="vm_info")
            if any((i.runtime_properties or {}).get("mgmt_nic_kept") for i in infos):
                continue
            node = moved_to(props)
            if node:
                found.append(f"{name} (created on {applied['location']}, now on {node})")
    if not found:
        return None
    return ("These VMs moved to another node and were never changed before: " + ", ".join(found)
            + ". Changing them now would remove their management NIC for good (a DDPC 4.4 problem), and "
            "blueprints could no longer reach them. No VM was changed. Update again with these VMs' "
            "current settings. To get other sizes, deploy a new cluster.")


def changes_something(record):
    """Does the update change an input or the blueprint? The record's new_inputs
    hold only the inputs the update sent; old_inputs hold all of them."""
    old, new = record.get("old_inputs") or {}, record.get("new_inputs") or {}
    return (any(old.get(name) != value for name, value in new.items())
            or record.get("old_blueprint_id") != record.get("new_blueprint_id")
            or record.get("old_blueprint_version") != record.get("new_blueprint_version"))


def needs_repair(deployment):
    """Would the component heal this VM deployment before updating it? Same
    rule as its check_status (validate_deployment_status)."""
    return (deployment.get("installation_status") != "active"
            or deployment.get("deployment_status") not in END_STATES
            or deployment.get("latest_execution_status") == "failed"
            or (deployment.get("unavailable_instances") or 0) > 0
            or (deployment.get("drifted_instances") or 0) > 0)


def force_warnings(client, children):
    """Apps deployed on a VM (its utility deployment is their "Deploy On"
    target) block that VM's update unless the update has Force, and block the
    repair (heal) of a failed VM deployment even with Force: the parent doesn't
    pass Force to a heal. DAP refuses either one and the parent retries for
    about 20 minutes before the update fails, so say it at the start."""
    params = client.executions.get(ctx.execution_id).parameters or {}
    record = {}
    if params.get("update_id"):
        record = client.deployment_updates.get(params["update_id"], _include=[
            "old_inputs", "new_inputs", "old_blueprint_id", "new_blueprint_id",
            "old_blueprint_version", "new_blueprint_version"])
    changes = changes_something(record) if record else True
    warnings = []
    for child_id in children:
        apps = client.deployments.list(_include=["id", "display_name"], filter_rules=[
            {"key": "csys-obj-parent", "values": [child_id], "operator": "any_of", "type": "label"}])
        if not apps:
            continue
        child = client.deployments.get(child_id, _include=[
            "id", "display_name", "installation_status", "deployment_status",
            "latest_execution_status", "unavailable_instances", "drifted_instances"])
        name = child.get("display_name") or child_id
        on_it = ", ".join(app.get("display_name") or app.get("id") for app in apps)
        if needs_repair(child):
            warnings.append(
                f"The VM deployment {name} needs a repair and has {on_it} deployed on it. DAP "
                f"refuses that repair (heal) while an app is deployed on it, even with Force, so if "
                f"this update changes that VM it fails after about 20 minutes. Cancel this update, "
                f"run Heal with Force on {name}, then update again.")
        elif changes and not params.get("force"):
            warnings.append(
                f"{on_it} is deployed on the VM deployment {name}. If this update changes that VM, "
                f"it needs Force: DAP refuses it otherwise and the update fails after about 20 "
                f"minutes. Cancel this update and run it again with Force ticked (Advanced).")
    return warnings


# --- RKE2 versions: the same in tech-ops/scripts/update_logic.py (tests/test_update_logic.py checks).

# The version to name for each minor when an update has to go through it first:
# the ones this release was tested with.
STEP_VERSIONS = {35: "v1.35.12+rke2r1", 36: "v1.36.8+rke2r1"}


def rke2(value):
    """'v1.36.8+rke2r1' -> (1, 36, 8, 1); a Kubernetes 'v1.36.8' -> (1, 36, 8, 0). None if it isn't one."""
    match = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)(?:\+rke2r(\d+))?", str(value or "").strip())
    if not match:
        return None
    return tuple(int(part or 0) for part in match.groups())


def step_name(minor):
    return STEP_VERSIONS.get(minor) or f"the newest v1.{minor} release"


def version_problem(asked, low, high):
    """Why a cluster whose nodes run versions low to high can't go to asked; None if it can.
    Forward only (a lower patch included), and one Kubernetes minor at a time."""
    want, lo, hi = rke2(asked), rke2(low), rke2(high)
    if not want:
        return f"RKE2 Version {asked} isn't a version such as {STEP_VERSIONS[36]}."
    if hi and want < hi:
        return (f"The cluster runs {high} and {asked} is older. RKE2 doesn't go back a version, and an update "
                f"never does it (see the README, Going back). Update again with {high} or later.")
    if lo and want[1] > lo[1] + 1:
        steps = ", then ".join(step_name(m) for m in range(lo[1] + 1, want[1]))
        return (f"{asked} is more than one Kubernetes minor version ahead of the {low} the cluster runs, and "
                f"skipping one can leave the cluster unable to start. Update to {steps} first, then to {asked}: "
                f"one update for each minor version.")
    return None


def going_back(asked, facts):
    """True when asked is the version the cluster ran before its last upgrade,
    recorded with the snapshot. After the cluster was restored from that snapshot
    (README, Going back), such an update only records it: the VM checks that every
    node runs it, and refuses otherwise, changing nothing."""
    before = (facts or {}).get("previous")
    return bool(before) and rke2(before) is not None and rke2(asked) == rke2(before)


def unfinished(facts):
    """The nodes the last record found not Ready or cordoned: an upgrade may have stopped on them."""
    return list((facts or {}).get("unfinished") or [])


def unfinished_drift(facts):
    nodes = unfinished(facts)
    return (f"{', '.join(nodes)} not Ready or cordoned at the last update: the update checks the cluster again "
            f"and finishes an upgrade that stopped there") if nodes else None


def unfinished_problem(want, old, facts):
    """After an update that changed the version, every node must be Ready and schedulable."""
    nodes = unfinished(facts)
    if nodes and setting(want, "rke2_version") != setting(old, "rke2_version"):
        return (f"These nodes aren't Ready or are still cordoned: {', '.join(nodes)}. Bring them back, then run "
                f"the same update again: it finishes their upgrade.")
    return None

# --- end of the shared part


DEFAULT_SCRIPT_URL = ("https://github.com/Chubtoad5/rke2-installer/releases/download/"
                      "v2.1.0/rke2_installer.sh")
MIN_UPGRADE_INSTALLER = (2, 1, 0)
DEFAULTS = {"offline_mode": False, "install_ingress": True, "number_of_control_plane": 1}


def installer_release(url):
    """The version of a GitHub release asset URL of rke2_installer.sh, or None."""
    match = re.search(r"/releases/download/v?(\d+)\.(\d+)\.(\d+)/rke2_installer\.sh$", str(url or ""))
    return tuple(int(p) for p in match.groups()) if match else None


def text(ver):
    return ".".join(str(part) for part in ver)


def setting(values, name):
    """An input's value, with the blueprint default for a null or missing one."""
    value = (values or {}).get(name)
    return DEFAULTS.get(name) if value is None else value


def desired_state(deployment_inputs, record):
    """Old inputs overlaid with the inputs the update sent; the deployment's inputs without an update."""
    if not record:
        return dict(deployment_inputs or {})
    values = dict(record.get("old_inputs") or {})
    values.update(record.get("new_inputs") or {})
    return values


def airgapped(want):
    return bool(setting(want, "offline_mode"))


def running(facts, old):
    """(lowest, highest) version the cluster runs: the recorded ones, or before
    anything was recorded (a deployment from 1.3.0.0) the stored input."""
    facts = facts or {}
    low = facts.get("version") or setting(old, "rke2_version")
    return low, facts.get("highest") or low


def version_changes(want, old, facts):
    """The version this update moves to, or None."""
    asked = setting(want, "rke2_version")
    if not asked:
        return None
    if facts:
        nodes = facts.get("nodes") or {}
        if facts.get("version") == asked and all(v == asked for v in nodes.values()):
            return None
        return asked
    return asked if asked != setting(old, "rke2_version") else None


def installer_moves(want, old, facts):
    url = setting(want, "script_url")
    if airgapped(want) or not url:
        return False
    before = (facts or {}).get("installer_url") or setting(old, "script_url")
    return url != before


def package_moves(want, old):
    return airgapped(want) and (setting(want, "offline_binary_secret") != setting(old, "offline_binary_secret")
                                or setting(want, "rke2_version") != setting(old, "rke2_version"))


def upgrade_installer(want, facts):
    url = setting(want, "script_url")
    if not facts or (url and url != facts.get("installer_url")):
        return installer_release(url)
    return installer_release(f"/releases/download/v{facts.get('installer_version')}/rke2_installer.sh")


def version_refusals(want, old, facts):
    """Reasons the cluster can't take this update's version or installer. Each one leaves it unchanged."""
    reasons = []
    target = version_changes(want, old, facts)
    if target and not going_back(target, facts):
        low, high = running(facts, old)
        problem_ = version_problem(target, low, high)
        if problem_:
            reasons.append(problem_)
        elif airgapped(want) and not setting(want, "registry_url"):
            reasons.append(
                "An air-gapped cluster upgrades through a private registry: each node pulls the new RKE2 from it. "
                "This deployment has none (Registry URL is empty), and the registry can't be added by an update. "
                "Upgrading without one isn't supported by this version (README, Upgrading RKE2).")
        elif not airgapped(want):
            inst = upgrade_installer(want, facts)
            if inst and inst < MIN_UPGRADE_INSTALLER:
                reasons.append(
                    f"An upgrade needs rke2-installer v{text(MIN_UPGRADE_INSTALLER)} or later, which refuses a "
                    f"skipped minor version and keeps a turned-off ingress off, and this update would run "
                    f"v{text(inst)}. Set Script URL to {DEFAULT_SCRIPT_URL} (this version's default), in this "
                    f"update or before it.")
    release = installer_release(setting(want, "script_url"))
    if installer_moves(want, old, facts) and release and release < MIN_UPGRADE_INSTALLER:
        reasons.append(f"Script URL is rke2-installer v{text(release)}, and an update runs only "
                       f"v{text(MIN_UPGRADE_INSTALLER)} or later. Use {DEFAULT_SCRIPT_URL}, this version's default.")
    return reasons


def ingress_prep_needed(want, old, facts):
    """More than one control plane, the ingress off, and a step from 1.35 or older to 1.36 or later."""
    target = version_changes(want, old, facts)
    if not target or version_refusals(want, old, facts):
        return False
    if int(setting(want, "number_of_control_plane") or 1) < 2 or setting(want, "install_ingress"):
        return False
    low, _high = running(facts, old)
    lo, to = rke2(low), rke2(target)
    return bool(lo and to and lo[1] < 36 <= to[1])


def upgrade_drift(node, want, old, facts):
    """{item: why} for what this node's update has to do. Empty: nothing."""
    if version_refusals(want, old, facts):
        return {}
    if node == "env_precheck":
        if package_moves(want, old):
            return {"offline_package": "the update downloads and extracts the offline package again"}
        if installer_moves(want, old, facts):
            return {"script_url": "changed: the update downloads that installer"}
        return {}
    if node in ("install_app", "install_cp"):
        if ingress_prep_needed(want, old, facts):
            return {"ingress": "the ingress is off and 1.36 brings Traefik: the update adds rke2-traefik to "
                              "'disable:' on this server before the upgrade"}
        return {}
    if node == "cluster_upgrade":
        found = {}
        if not facts:
            found["state"] = ("not recorded yet (a deployment from an earlier version): the update records it, "
                              "and changes nothing else unless the version changes too")
        target = version_changes(want, old, facts)
        if target:
            found["rke2_version"] = ((f"{target}: recorded after going back with the snapshot (README, Going back); "
                                     f"every node must run it already, and nothing is changed")
                                     if going_back(target, facts) else f"{running(facts, old)[0]} -> {target}")
        if installer_moves(want, old, facts):
            found["installer"] = "Script URL changed: the update records the new installer"
        if unfinished_drift(facts):
            found["unfinished"] = unfinished_drift(facts)
        return found
    return {}


def postupdate_problems(want, old, facts):
    if not facts:
        return ["The update didn't record the cluster's state (rke2_facts)."]
    asked = setting(want, "rke2_version")
    behind = sorted(name for name, ver in (facts.get("nodes") or {}).items() if ver != asked)
    if facts.get("version") != asked or behind:
        return [f"The cluster runs {facts.get('version') or 'an unknown version'}, not {asked}"
                + (f" (behind: {', '.join(behind)})." if behind else ".")]
    problem = unfinished_problem(want, old, facts)
    return [problem] if problem else []


def read_state(client):
    """(want, old, facts) for this execution."""
    record = None
    if ctx.workflow_id == "update":
        update_id = (client.executions.get(ctx.execution_id).parameters or {}).get("update_id")
        if update_id:
            record = client.deployment_updates.get(update_id, _include=["old_inputs", "new_inputs"])
    deployment_inputs = None
    if not record:
        deployment_inputs = client.deployments.get(ctx.deployment.id, _include=["inputs"]).inputs
    want = desired_state(deployment_inputs, record)
    old = dict(record.get("old_inputs") or {}) if record else dict(want)
    if ctx.node.id == "cluster_upgrade":
        facts = ctx.instance.runtime_properties.get("rke2_facts")
    else:
        found = client.node_instances.list(deployment_id=ctx.deployment.id, node_id="cluster_upgrade")
        facts = (found[0].runtime_properties or {}).get("rke2_facts") if found else None
    return want, old, (dict(facts) if facts else None)


def vms_changing(client, children):
    """VMs whose vCPUs, memory or disks this update changes."""
    several = int(inputs.get("control_planes") or 1) > 1
    vms = {vm["name"]: vm for vm in inputs.get("vms") or [] if vm.get("name")}
    cp1 = next(iter(vms), None)
    found = []
    for name, applied in applied_configs(client, children).items():
        want = vms.get(name)
        if not want:
            continue
        if want.get("role") == "control_plane":
            if name != cp1:
                continue
            size = None if several else inputs.get("cp_profile")
        else:
            size = inputs.get("ag_profile")
        if vm_changes(want, size, applied):
            found.append(name)
    return found


def still_changed_note(names):
    """What a refused update still does: DAP updates a VM whose sizes or disks come from the inputs (the agents,
    and CP1's disks) whatever update_checks says. Only the RKE2 steps stay still."""
    if not names:
        return None
    return (f"DAP still applies this update's VM changes to {', '.join(names)}: they are resized or get their disks "
            f"changed, and restart, while no RKE2 step runs. With an app deployed on such a VM, DAP refuses that "
            f"instead and the update fails after about 20 minutes. To keep a VM as it is, set its sizes and disks "
            f"back before you run the update again.")


def refusal_reasons(client):
    """Why this update can't go ahead (an empty list if it can), with what it was read from. update_checks says why;
    every other node asks the same, because DAP runs their update steps even when update_checks fails."""
    children = vm_deployments(client)
    want, old, facts = read_state(client)
    reasons = version_refusals(want, old, facts)
    vm_reason = problem(client, children)
    if vm_reason:
        reasons.append(vm_reason)
    target = version_changes(want, old, facts)
    changing = None
    if target and not reasons:
        changing = vms_changing(client, children)
        if changing:
            reasons.append(
                f"This update changes the RKE2 version and also {', '.join(changing)}. A VM that restarts "
                f"for a resize while the upgrade restarts RKE2 node by node can stall either one, so they "
                f"go in separate updates: set the VMs back to their current sizes and upgrade, then resize "
                f"in another update. No RKE2 step runs.")
    if reasons:
        try:
            note = still_changed_note(vms_changing(client, children) if changing is None else changing)
            if note:
                reasons.append(note)
        except Exception as err:  # can't tell which VMs DAP changes: the refusal stands without it
            ctx.logger.warning(f"update checks: could not check which VMs this update changes ({err})")
    if not reasons:
        try:
            risk = mgmt_nic_risks(client, children)
            if risk:
                reasons.append(risk)
        except Exception as err:  # can't tell: the utility VM checks it again
            ctx.logger.warning(f"update checks: could not check whether a VM has moved ({err})")
    return reasons, target, want, old, facts, children


def upgrade_node(node, op):
    """check_drift and postupdate of the nodes other than update_checks."""
    refused = ""
    try:
        client = get_rest_client()
        if op == "check_drift" and updating(client):
            reasons, _, want, old, facts, _ = refusal_reasons(client)
            refused = " ".join(reasons)
        else:
            want, old, facts = read_state(client)
    except Exception as err:  # API not reachable: rke2_upgrade.sh checks again on the VM
        ctx.logger.warning(f"{node}: could not read this update ({err}); no change from here")
        if op == "check_drift":
            ctx.returns(None)
        return
    if op == "check_drift":
        # A refused update gets no drift here, and the scripts see update_refused and change nothing.
        ctx.instance.runtime_properties["update_refused"] = refused
        if refused:
            ctx.logger.info(f"{node}: not updated: update_checks refuses this update")
            ctx.returns(None)
            return
        items = upgrade_drift(node, want, old, facts)
        for name, why in items.items():
            ctx.logger.info(f"{node}: {name}: {why}")
        ctx.returns({"resource_id": node, "diff_count": len(items), "diff": items} if items else None)
        return
    if op == "postupdate" and node == "cluster_upgrade":
        problems = postupdate_problems(want, old, facts)
        if problems:
            raise NonRecoverableError("The cluster isn't as requested after the update: " + " ".join(problems))
        ctx.logger.info("cluster_upgrade: the cluster is as requested")
        return
    ctx.logger.info(f"{node}: {op}: nothing to do")


def main():
    op = ctx.operation.name.split(".")[-1]
    if ctx.node.id != "update_checks":
        upgrade_node(ctx.node.id, op)
        return
    reason = None
    try:
        client = get_rest_client()
        if updating(client):  # not install, nor the check_drift workflow
            reasons, target, want, old, facts, children = refusal_reasons(client)
            if op == "check_drift" and target and not reasons and going_back(target, facts):
                ctx.logger.warning(
                    f"update checks: recording {target} after going back with the snapshot. The update checks "
                    f"that every node runs it and changes nothing; it refuses if a node still runs a newer version.")
            elif op == "check_drift" and target and not reasons:
                ctx.logger.warning(
                    f"update checks: upgrading the cluster from {running(facts, old)[0]} to {target}. Each node is "
                    f"cordoned and restarts RKE2 in turn, servers first; pods keep running. An etcd snapshot is "
                    f"saved first, and the update doesn't go back by itself (README, Upgrading RKE2).")
            reason = " ".join(reasons) or None
            if op == "check_drift" and not reason:
                try:
                    for warning in force_warnings(client, children):
                        ctx.logger.warning(f"update checks: {warning}")
                except Exception as err:
                    ctx.logger.warning(f"update checks: could not check the apps on the VMs ({err})")
    except Exception as err:  # API not reachable: don't block the update
        ctx.logger.warning(f"update checks: could not check this update ({err})")
        reason = None
    if op == "check_drift":
        ctx.logger.info(f"update checks: {inputs.get('control_planes')} control plane(s), "
                        f"{inputs.get('agents')} agent(s)")
        if reason:
            ctx.logger.warning(f"update checks: {reason}")
            ctx.returns({"resource_id": "update_checks", "diff_count": 1, "diff": reason})
        else:
            ctx.returns(None)
    elif reason:
        raise NonRecoverableError(reason)
    else:
        ctx.logger.info(f"update checks: {op}: passed")


main()
