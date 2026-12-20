"""Update logic for rke2-tech-ops (standalone), run on the orchestrator (no SSH).

One script for several nodes and operations (ctx.node.id, ctx.operation.name):

- update_checks: create, check_drift, update. Reasons to refuse an update are
  reported as its drift. Its update raises with them, and so does its create,
  which is what runs when "Run automatic reinstall" reinstalls it.
- env_precheck: check_drift. Drift when Script URL changes online (its update
  downloads that installer), or, air-gapped, when the RKE2 version or the
  offline package secret changes (its update downloads the package again).
- install_app: check_drift and postupdate. Drift when the cluster needs work: a
  new RKE2 version (the install deployment upgrades the cluster; a join
  deployment records what its node runs), a new installer, or nothing recorded
  yet.
- env_postcheck: check_drift. No drift: an upgrade changes no capability.

The desired state is the update record's old inputs, overlaid with the inputs
the update sent. That is right in preview too, where operation inputs still
hold the old values. Outside an update it's the deployment's inputs. The
recorded state is install_app's rke2_facts runtime property, which
rke2_app.sh and rke2_upgrade.sh write on the VM. A refused change is never
drift on install_app, and rke2_upgrade.sh repeats the checks that need the
cluster.

Nothing here logs the inputs: they hold passwords and tokens.
"""
import re

DEFAULT_SCRIPT_URL = ("https://github.com/Chubtoad5/rke2-installer/releases/download/"
                      "v2.1.0/rke2_installer.sh")
# The first installer that refuses a skipped or lower minor, keeps an ingress
# that was off turned off on 1.36, and checks an air-gapped registry first.
MIN_UPGRADE_INSTALLER = (2, 1, 0)
DEFAULTS = {"run_arg": "install", "offline_mode": False}
# The Install Tasks that installed the cluster's first server: the upgrade runs from them.
INSTALL_TASKS = ("install", "install push")
APP_SETTINGS = ("rke2_version", "script_url")

# --- RKE2 versions: the same in multi-node/scripts/update_checks.py (tests/test_update_logic.py checks).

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


def installer_release(url):
    """The version of a GitHub release asset URL of rke2_installer.sh, or None."""
    match = re.search(r"/releases/download/v?(\d+)\.(\d+)\.(\d+)/rke2_installer\.sh$", str(url or ""))
    return tuple(int(p) for p in match.groups()) if match else None


def text(ver):
    return ".".join(str(part) for part in ver)


def setting(values, name):
    """An input's value, with the blueprint default for a null or missing one
    (inputs hidden by only_with or exclusive_with arrive as null)."""
    value = (values or {}).get(name)
    return DEFAULTS.get(name) if value is None else value


def desired_state(deployment_inputs, record):
    """Old inputs overlaid with the inputs the update sent (new_inputs holds
    only those); the deployment's inputs when there is no update."""
    if not record:
        return dict(deployment_inputs or {})
    values = dict(record.get("old_inputs") or {})
    values.update(record.get("new_inputs") or {})
    return values


def task(old):
    return setting(old, "run_arg")


def installs(old):
    return task(old) in INSTALL_TASKS


def joins(old):
    return task(old) == "join"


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
    """The installer version the upgrade would run online: the Script URL's
    release when the update moves it (env_precheck downloads it before
    install_app runs), otherwise the recorded one. None when it can't be told;
    rke2_upgrade.sh then checks on the VM."""
    url = setting(want, "script_url")
    if not facts or (url and url != facts.get("installer_url")):
        return installer_release(url)
    return installer_release(f"/releases/download/v{facts.get('installer_version')}/rke2_installer.sh")


def refusals(want, old, facts):
    """Reasons this update can't go ahead. Each one leaves the cluster unchanged."""
    asked = setting(want, "rke2_version")
    if not installs(old) and not joins(old):
        changed = [name for name in APP_SETTINGS if setting(want, name) != setting(old, name)]
        if changed:
            return [f"This deployment's Install Task is {task(old)}: it doesn't run RKE2, so {', '.join(changed)} "
                    f"can't change. Create a new {task(old)} deployment for the new version."]
        return []
    if joins(old):
        # Its node's version is checked on the VM: a join deployment only records it.
        return [] if not asked or rke2(asked) else [version_problem(asked, None, None)]
    reasons = []
    target = version_changes(want, old, facts)
    if target and not going_back(target, facts):
        low, high = running(facts, old)
        problem = version_problem(target, low, high)
        if problem:
            reasons.append(problem)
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


def warnings(want, old, facts):
    """Worth saying at the start of an update; never fails it."""
    if not installs(old) or refusals(want, old, facts):
        return []
    target = version_changes(want, old, facts)
    if not target:
        return []
    if going_back(target, facts):
        return [f"Recording {target} after going back with the snapshot. The update checks that every node runs it "
                f"and changes nothing; it refuses if a node still runs a newer version."]
    low, _high = running(facts, old)
    return [f"Upgrading the cluster from {low} to {target}. Each node is cordoned and restarts RKE2 in turn, "
            f"servers first; pods keep running. An etcd snapshot is saved first, and the update doesn't go back by "
            f"itself (README, Upgrading RKE2). Then update each join deployment to {target}."]


def install_drift(want, old, facts):
    """{item: why} for what install_app's update has to do. Empty: nothing."""
    if not installs(old) and not joins(old):
        return {}
    if refusals(want, old, facts):
        return {}
    found = {}
    if not facts:
        found["state"] = ("not recorded yet (a deployment from an earlier version): the update records it, "
                          "and changes nothing else unless the version changes too")
    target = version_changes(want, old, facts)
    if target:
        low, _high = running(facts, old)
        if installs(old) and going_back(target, facts):
            found["rke2_version"] = (f"{target}: recorded after going back with the snapshot (README, Going back); "
                                     f"every node must run it already, and nothing is changed")
        else:
            found["rke2_version"] = (f"{low} -> {target}" if installs(old) else
                                     f"{target}: recorded if this node runs it (upgrade the cluster first)")
    if installer_moves(want, old, facts):
        found["installer"] = "Script URL changed: the update records the new installer"
    if installs(old) and unfinished_drift(facts):
        found["unfinished"] = unfinished_drift(facts)
    return found


def precheck_drift(want, old, facts):
    """env_precheck downloads the installer when Script URL changes, and,
    air-gapped, the offline package again when the version or its secret changes.
    A join deployment too, so that a later Heal of its node finds the version it runs."""
    if not (installs(old) or joins(old)) or refusals(want, old, facts):
        return {}
    if package_moves(want, old):
        return {"offline_package": "the update downloads and extracts the offline package again"}
    if installer_moves(want, old, facts):
        return {"script_url": "changed: the update downloads that installer"}
    return {}


def postupdate_problems(want, old, facts):
    """What install_app's update should have done and didn't."""
    if not installs(old) and not joins(old):
        return []
    if not facts:
        return ["The update didn't record the cluster's state (rke2_facts)."]
    asked = setting(want, "rke2_version")
    behind = sorted(name for name, ver in (facts.get("nodes") or {}).items() if ver != asked)
    if facts.get("version") != asked or behind:
        return [f"The cluster runs {facts.get('version') or 'an unknown version'}, not {asked}"
                + (f" (behind: {', '.join(behind)})." if behind else ".")]
    problem = installs(old) and unfinished_problem(want, old, facts)
    return [problem] if problem else []


def drift(node_id, items):
    return {"resource_id": node_id, "diff_count": len(items), "diff": items} if items else None


def main():
    from dell import ctx
    from dell.exceptions import NonRecoverableError
    from dell.manager import get_rest_client

    node, op = ctx.node.id, ctx.operation.name.split(".")[-1]
    workflow = ctx.workflow_id
    if node == "update_checks" and op == "create" and workflow != "update":
        ctx.logger.info("update checks: nothing to check outside an update")
        return
    try:
        client = get_rest_client()
        record = None
        if workflow == "update":
            update_id = (client.executions.get(ctx.execution_id).parameters or {}).get("update_id")
            if update_id:
                record = client.deployment_updates.get(update_id, _include=["old_inputs", "new_inputs"])
        deployment_inputs = None
        if not record:
            deployment_inputs = client.deployments.get(ctx.deployment.id, _include=["inputs"]).inputs
        want = desired_state(deployment_inputs, record)
        old = dict(record.get("old_inputs") or {}) if record else dict(want)
        if node == "install_app":
            facts = ctx.instance.runtime_properties.get("rke2_facts")
        else:
            found = client.node_instances.list(deployment_id=ctx.deployment.id, node_id="install_app")
            facts = (found[0].runtime_properties or {}).get("rke2_facts") if found else None
        facts = dict(facts) if facts else None
    except Exception as err:  # API not reachable: don't block, rke2_upgrade.sh checks again on the VM
        ctx.logger.warning(f"{node}: could not read this update ({err}); no change from here")
        if op == "check_drift":
            ctx.returns(None)
        return

    if node == "update_checks":
        reasons = refusals(want, old, facts)
        if op == "check_drift":
            for warning in warnings(want, old, facts):
                ctx.logger.warning(f"update checks: {warning}")
            for reason in reasons:
                ctx.logger.warning(f"update checks: {reason}")
            ctx.returns(drift(node, {f"refused_{n}": r for n, r in enumerate(reasons, 1)}))
        elif reasons:
            raise NonRecoverableError(" ".join(reasons))
        else:
            ctx.logger.info(f"update checks: {op}: passed")
        return

    if op == "check_drift":
        # DAP runs every node's update step even when update_checks refuses the update, so each node asks the same
        # question: a refused update gets no drift here, and the scripts see update_refused and change nothing.
        refused = " ".join(refusals(want, old, facts)) if workflow == "update" else ""
        ctx.instance.runtime_properties["update_refused"] = refused
        if refused:
            ctx.logger.info(f"{node}: not updated: update_checks refuses this update")
            ctx.returns(None)
            return
        if node == "env_precheck":
            items = precheck_drift(want, old, facts)
        elif node == "install_app":
            items = install_drift(want, old, facts)
        else:
            items = {}
        for name, why in items.items():
            ctx.logger.info(f"{node}: {name}: {why}")
        ctx.returns(drift(node, items))
        return

    if node == "install_app" and op == "postupdate":
        problems = postupdate_problems(want, old, facts)
        if problems:
            raise NonRecoverableError("The cluster isn't as requested after the update: " + " ".join(problems))
        ctx.logger.info("install_app: the cluster is as requested")
        return

    ctx.logger.info(f"{node}: {op}: nothing to do")


main()
