#!/bin/sh
# Upgrades the RKE2 cluster in an update, from the server that installed it, and
# records what runs in the rke2_facts runtime property, which the update logic
# on the orchestrator compares with each update. The same file runs as:
#   - standalone: install_app's update (tech-ops/scripts/rke2_upgrade.sh);
#   - multi-node: cluster_upgrade's create and update, on CP1
#     (multi-node/scripts/rke2_upgrade.sh).
#
# On a deployment whose Install Task installed the cluster (install, install
# push), in this order:
#   1. reads every node's version. When they all run RKE2 Version, it only
#      records them (and warns about nodes not Ready or cordoned);
#   2. checks, changing nothing: the cluster answers, every node is Ready, the
#      version is not lower and at most one Kubernetes minor ahead, the
#      installer is v2.1.0 or later; air-gapped, the node has a registry and the
#      offline package holds the version;
#   3. saves an etcd snapshot, pre-upgrade-<version>, and names it;
#   4. air-gapped, on a deployment that pushes, pushes the package's images to
#      the registry;
#   5. runs `rke2_installer.sh upgrade both <version>` with UPGRADE_WAIT=true:
#      system-upgrade-controller upgrades one node at a time, servers first;
#   6. checks that every node runs the version, is Ready and schedulable, and
#      records the state. Otherwise the update fails, naming the nodes behind.
# A failed upgrade isn't undone: running the same update again finishes it.
# The facts keep the version the cluster ran before the last upgrade
# ("previous"): after the cluster was restored from the snapshot (README, Going
# back), an update to that version only finds every node on it, in step 1, and
# records it. Step 2 refuses it while a node runs a newer version.
#
# On a join deployment it upgrades nothing: it records the version its node
# runs when that is RKE2 Version, and refuses any other.
#
# The registry password reaches the installer as an argument only, and never
# the log.
set -u
# The fabric plugin leaves the settings in an env file on the VM. It holds passwords.
rm -f "$(dirname "$0")/env-$(basename "$0")"

log() { ctx logger info "$1"; }
warn() { ctx logger warning "$1"; }
fail() { ctx logger error "$1"; exit 1; }
# A refused update changes nothing. update_checks says why, and this node's check_drift
# recorded it in update_refused: DAP runs every node's update step even when update_checks fails.
if [ "$(ctx workflow-id 2>/dev/null)" = update ]; then
    refused=$(ctx instance runtime-properties update_refused 2>/dev/null) || refused=""
    [ "$refused" != None ] || refused=""
    [ -z "$refused" ] || fail "This update is refused, so this step changes nothing (update_checks says why): ${refused}"
fi
# An optional input cleared in the form can arrive as None.
value() { [ "${1:-}" = "None" ] && return 0; printf '%s' "${1:-}"; }
# at_least <version> <minimum>: true when the dotted version is at least the minimum.
at_least() {
    [ -n "$1" ] && [ "$(printf '%s\n%s\n' "$2" "$1" | sort -V | head -n 1)" = "$2" ]
}
# minor <version>: 36 for v1.36.8+rke2r1.
minor() { printf '%s' "$1" | sed -n 's/^v1\.\([0-9][0-9]*\)\..*/\1/p'; }
# key <version>: sortable, so v1.36.8+rke2r2 comes after v1.36.8+rke2r1 and v1.36.10 after v1.36.9.
key() { printf '%s' "$1" | sed -n 's/^v1\.\([0-9]*\)\.\([0-9]*\)\(+rke2r\([0-9]*\)\)\{0,1\}$/\1 \2 \4/p' | awk '{ printf "%05d%05d%05d", $1, $2, $3 }'; }
json_text() { printf '%s' "$1" | sed 's/[\\"]/\\&/g'; }

task="$(value "${RUN_ARG:-install}")"
[ -n "$task" ] || task=install
target="$(value "${RKE2_VERSION:-}")"
data="$(value "${RKE2_DATA:-}")"
case "$data" in ""|default) data=/var/lib/rancher/rke2 ;; esac
data=$(printf '%s' "$data" | sed 's|//*|/|g; s|\(.\)/$|\1|')
reg_url="$(value "${REG_URL:-}")"
reg_user="$(value "${REG_USER:-}")"
reg_pass="$(value "${REG_PASS:-}")"
script_url="$(value "${SCRIPT_URL:-}")"
offline_mode=$(printf '%s' "${OFFLINE_MODE:-false}" | tr '[:upper:]' '[:lower:]')
wait_timeout="$(value "${UPGRADE_WAIT_TIMEOUT:-}")"
case "$wait_timeout" in ""|*[!0-9]*) wait_timeout=3600 ;; esac
# They reach the installer as arguments only, so its environment holds no copy.
unset RUN_ARG REG_URL REG_USER REG_PASS OFFLINE_MODE SCRIPT_URL UPGRADE_WAIT_TIMEOUT
[ "$offline_mode" = "true" ] && script_url=""
installer=$(sed -n 's/^SCRIPT_VERSION=//p' ~/rke2_installer.sh 2>/dev/null | tr -d '"' | head -n 1)
installer=${installer#v}
# The snapshot saved before the last upgrade started, kept from the recorded facts:
# a run that resumes or finishes that upgrade keeps it (step 3).
snapshot=$(value "$(ctx instance runtime-properties rke2_facts.snapshot 2>/dev/null)")
# The version before the last upgrade, kept from the recorded facts (empty if none).
previous=$(value "$(ctx instance runtime-properties rke2_facts.previous 2>/dev/null)")
[ -n "$(key "$previous")" ] || previous=""

[ -n "$target" ] || fail "RKE2 Version is empty."
[ -n "$(key "$target")" ] || fail "RKE2 Version ${target} isn't a version such as v1.36.8+rke2r1."

# rke2_bin: the rke2 binary this node runs (the tarball install puts it in /usr/local/bin, the RPM in /usr/bin).
rke2_bin() {
    for b in /usr/local/bin/rke2 /opt/rke2/bin/rke2 /usr/bin/rke2 "$data/bin/rke2"; do
        [ -x "$b" ] && { printf '%s' "$b"; return 0; }
    done
    command -v rke2
}
node_version() { b=$(rke2_bin) && "$b" --version 2>/dev/null | awk '/^rke2 version/ { print $3; exit }'; }
k() { sudo env KUBECONFIG=/etc/rancher/rke2/rke2.yaml "$data/bin/kubectl" "$@"; }
# nodes: one line per node, name=version=Ready status=unschedulable.
nodes() {
    k get nodes -o jsonpath='{range .items[*]}{.metadata.name}={.status.nodeInfo.kubeletVersion}={.status.conditions[?(@.type=="Ready")].status}={.spec.unschedulable}{"\n"}{end}' 2>/dev/null \
        | grep -v '^$'
}

# record_facts <nodes list> [role]: the cluster's lowest and highest version and each node's.
record_facts() {
    list=$1
    low=""; high=""; entries=""; open_nodes=""
    for line in $list; do
        name=${line%%=*}; rest=${line#*=}; ver=${rest%%=*}
        entries="${entries}${entries:+, }\"$(json_text "$name")\": \"$(json_text "$ver")\""
        # name=version=Ready=unschedulable: a node not Ready, or cordoned, may not have finished its upgrade.
        case "$line" in
            *=*=*=*) state=${rest#*=}
                     if [ "${state%%=*}" != "True" ] || [ "${state#*=}" = "true" ]; then
                         open_nodes="${open_nodes}${open_nodes:+, }\"$(json_text "$name")\""
                     fi ;;
        esac
        if [ -z "$low" ] || [ "$(key "$ver")" -lt "$(key "$low")" ]; then low=$ver; fi
        if [ -z "$high" ] || [ "$(key "$high")" -lt "$(key "$ver")" ]; then high=$ver; fi
    done
    [ -n "$low" ] || return 1
    facts=$(printf '{"version": "%s", "highest": "%s", "nodes": {%s}, "role": "%s", "installer_version": "%s", "installer_url": "%s", "offline_mode": %s, "registry": "%s", "snapshot": "%s", "previous": "%s", "unfinished": [%s]}' \
        "$(json_text "$low")" "$(json_text "$high")" "$entries" "${2:-server}" "$(json_text "$installer")" \
        "$(json_text "$script_url")" "$([ "$offline_mode" = "true" ] && echo true || echo false)" \
        "$(json_text "$reg_url")" "$(json_text "$snapshot")" "$(json_text "${3-$previous}")" "$open_nodes")
    ctx instance runtime-properties rke2_facts "@${facts}" >/dev/null
}

# ---------------------------------------------------------------- join
if [ "$task" = join ]; then
    have=$(node_version)
    [ -n "$have" ] || fail "RKE2 isn't installed on this VM, so there is no version to record. Nothing was changed."
    if [ "$have" != "$target" ]; then
        record_facts "$(hostname)=${have}" join "" || true
        fail "This node runs RKE2 ${have}, not ${target}. A join deployment doesn't upgrade its node: it records the version the cluster gave it. Upgrade the cluster from the deployment that installed it (Install Task install or install push), then update this deployment to the version its node runs. Nothing was changed."
    fi
    record_facts "$(hostname)=${have}" join "" || fail "Couldn't record this node's version."
    log "This node runs RKE2 ${have}: recorded."
    exit 0
fi

case "$task" in
    install|"install push") ;;
    *) fail "Install Task '${task}' doesn't run RKE2's upgrade. Nothing was changed." ;;
esac

# ---------------------------------------------------------------- 1. read
list=$(nodes) || list=""
[ -n "$list" ] || fail "The cluster doesn't answer on this server (kubectl get nodes failed). An upgrade needs the API. Nothing was changed."
behind=""; not_ready=""; cordoned=""
for line in $list; do
    name=${line%%=*}; rest=${line#*=}; ver=${rest%%=*}; rest=${rest#*=}; ready=${rest%%=*}; unsched=${rest#*=}
    [ "$ver" = "$target" ] || behind="${behind} ${name}(${ver})"
    [ "$ready" = "True" ] || not_ready="${not_ready} ${name}"
    [ "$unsched" = "true" ] && cordoned="${cordoned} ${name}"
done
# failed_jobs: system-upgrade-controller's jobs that ran out of retries. SUC
# doesn't try that node again while they exist, and the node stays cordoned.
failed_jobs() {
    k -n system-upgrade get jobs -o jsonpath='{range .items[*]}{.metadata.name}={.status.conditions[?(@.type=="Failed")].status}={.metadata.labels.upgrade\.cattle\.io/plan}{"\n"}{end}' 2>/dev/null \
        | awk -F= '$2 == "True" { print $1, $3 }'
}
# failed_plans: plans whose last job failed. SUC deletes a finished job after
# its TTL (15 minutes by default), so the plan's status is what's left of it.
failed_plans() {
    k -n system-upgrade get plans -o jsonpath='{range .items[*]}{.metadata.name}={.status.conditions[?(@.type=="Complete")].reason}{"\n"}{end}' 2>/dev/null \
        | awk -F= '$2 == "JobFailed" { print $1 }'
}
if [ -z "$behind" ] && { [ -n "$not_ready" ] || [ -n "$cordoned" ]; } && [ -n "$(failed_jobs)$(failed_plans)" ]; then
    # Every node runs the version, but the last upgrade stopped on some of them:
    # run it again below, so SUC redoes those nodes and uncordons them.
    log "Every node runs RKE2 ${target}, but the last upgrade didn't finish on:${not_ready}${cordoned}. Finishing it."
elif [ -z "$behind" ]; then
    # Going back to it, or to an older version still, ends what can be gone back to.
    # Its snapshot goes with it: it held the cluster before the upgrade that was undone.
    if [ -n "$previous" ] && [ "$(key "$target")" -le "$(key "$previous")" ]; then previous=""; snapshot=""; fi
    record_facts "$list" || fail "Couldn't record the cluster's state."
    log "Every node runs RKE2 ${target}: nothing to upgrade. Recorded."
    # An upgrade wouldn't change these: say so, and leave them to the user.
    [ -z "$not_ready" ] || warn "These nodes aren't Ready:${not_ready}."
    [ -z "$cordoned" ] || warn "These nodes are cordoned (unschedulable):${cordoned}. Uncordon them with kubectl uncordon if nothing else should keep them so."
    exit 0
fi

# ---------------------------------------------------------------- 2. check
record_facts "$list" || warn "Couldn't record the cluster's state before the upgrade."
low=$(printf '%s\n' $list | cut -d= -f2 | while read -r v; do printf '%s %s\n' "$(key "$v")" "$v"; done | sort | head -n 1 | cut -d' ' -f2)
high=$(printf '%s\n' $list | cut -d= -f2 | while read -r v; do printf '%s %s\n' "$(key "$v")" "$v"; done | sort | tail -n 1 | cut -d' ' -f2)
[ -z "$not_ready" ] || fail "These nodes aren't Ready:${not_ready}. The upgrade takes one node at a time and would stop at them. Bring them back first, then run the same update again. Nothing was changed."
if [ "$(key "$target")" -lt "$(key "$high")" ]; then
    fail "The cluster runs ${high} and ${target} is older. An update never takes RKE2 back a version: it records an older one only once every node runs it again, after the cluster was restored from its snapshot (README, Going back). Not on ${target}:${behind}. Nothing was changed."
fi
if [ -n "$(minor "$low")" ] && [ "$(minor "$target")" -gt $(( $(minor "$low") + 1 )) ]; then
    fail "${target} is more than one Kubernetes minor version ahead of the ${low} a node runs. Upgrade one minor version at a time. Nothing was changed."
fi
at_least "$installer" 2.1.0 \
    || fail "This upgrade would run rke2-installer ${installer:-(unknown version)}, and an upgrade needs v2.1.0 or later. Nothing was changed. Online, set Script URL to the installer release this blueprint version names as its default. Air-gapped, save a new offline package with this blueprint version."
cd ~ || fail "No home directory."
[ -x ./rke2_installer.sh ] || fail "~/rke2_installer.sh is missing: env_precheck didn't put it there."
if [ "$offline_mode" = "true" ]; then
    sudo test -f /etc/rancher/rke2/registries.yaml \
        || fail "An air-gapped upgrade pulls the new RKE2 through a private registry, and this cluster was installed without one. Nothing was changed."
    [ -n "$reg_url" ] && [ -n "$reg_user" ] && [ -n "$reg_pass" ] \
        || fail "An air-gapped upgrade needs Registry URL and the Registry Authentication Secret. Nothing was changed."
    held=$(sed -n 's/^# RKE2 Version: //p' ~/rke2-save-version.txt 2>/dev/null | head -n 1)
    [ "$held" = "$target" ] \
        || fail "The offline package holds RKE2 ${held:-(no version)}, not ${target}. Nothing was changed. Save a package for ${target}, put it on the file server, and select its secret in Offline Binary Configuration Secret in the same update."
fi
log "Upgrading the cluster to ${target}. Behind:${behind}${cordoned:+. Still cordoned from an earlier run:${cordoned}}."

# ---------------------------------------------------------------- 3. snapshot
bin=$(rke2_bin) || fail "rke2 isn't installed on this server. Nothing was changed."
# The version to go back to: the one before this upgrade (unchanged when finishing one).
[ "$(key "$low")" -lt "$(key "$target")" ] && previous=$low
# Only a snapshot saved before any node runs the target restores the cluster as
# it was on the old version. A run that resumes or finishes an upgrade keeps the
# one the first run saved; a new one now would hold the half-upgraded cluster.
if [ "$(key "$high")" -lt "$(key "$target")" ]; then
    name="pre-upgrade-$(printf '%s' "$target" | tr '+' '-')"
elif [ -n "$snapshot" ]; then
    name=""
    log "Some nodes already run ${target}: this run finishes the upgrade an earlier one started. The snapshot from before it stays the one to go back to: ${snapshot}."
else
    name="resume-upgrade-$(printf '%s' "$target" | tr '+' '-')"
    warn "Some nodes already run ${target}, and no snapshot from before this upgrade is recorded. Saving one now: it holds the cluster as it is, partly upgraded, not as it was before the upgrade."
fi
if [ -n "$name" ]; then
    out=$(sudo "$bin" etcd-snapshot save --data-dir "$data" --name "$name" 2>&1) \
        || fail "The etcd snapshot before the upgrade failed, so the upgrade didn't start. Nothing was changed. $(printf '%s' "$out" | tail -n 3 | tr '\n' ' ')"
    snapshot=$(sudo sh -c "ls -t '$data'/server/db/snapshots/${name}-* 2>/dev/null | head -n 1")
    [ -n "$snapshot" ] || snapshot="${name} (in the cluster's snapshot directory)"
    log "etcd snapshot saved: ${snapshot}. It restores the cluster as it is now (README, Going back)."
    # Recorded at once, so a run that resumes this upgrade finds it even if this one ends with no API.
    record_facts "$list" || warn "Couldn't record the snapshot's name; the log above has it."
fi

# ---------------------------------------------------------------- 4. push (air-gapped)
if [ "$offline_mode" = "true" ] && [ "$task" = "install push" ]; then
    command -v docker >/dev/null 2>&1 \
        || fail "Pushing the package's images needs Docker, which this server doesn't have anymore. Install it, or push the package with a push deployment and update without Push. Nothing was changed but the snapshot."
    log "Pushing the offline package's images to ${reg_url}."
    sudo -E ./rke2_installer.sh push -registry "$reg_url" "$reg_user" "$reg_pass" \
        || fail "Pushing the offline package's images to ${reg_url} failed. Its output is above. The cluster wasn't changed. Run the same update again once the cause is fixed."
fi

# ---------------------------------------------------------------- 5. upgrade
# SUC doesn't make a new job for a plan whose job failed until the plan itself
# changes, so touch the plan too (seen with SUC v0.21: the deleted job wasn't
# made again in 25 minutes; touching the plan made it at once). The failed job
# may be gone already (SUC's job TTL), and then only the plan's status says so.
gave_up=$(failed_jobs)
retry=$(failed_plans)
while read -r job plan; do
    [ -n "$job" ] || continue
    if k -n system-upgrade delete job "$job" >/dev/null 2>&1; then
        log "Deleted system-upgrade job ${job}, which had failed."
    else
        warn "Couldn't delete the failed system-upgrade job ${job}."
    fi
    [ -z "$plan" ] || retry="${retry} ${plan}"
done <<EOF
${gave_up}
EOF
for plan in $(printf '%s\n' $retry | sort -u); do
    if k -n system-upgrade annotate plan "$plan" "rke2-tech-ops/retried-at=$(date +%s)" --overwrite >/dev/null 2>&1; then
        log "Asked for system-upgrade plan ${plan} again: its last job failed, and system-upgrade-controller doesn't retry it by itself."
    else
        warn "Couldn't touch system-upgrade plan ${plan}, whose last job failed: system-upgrade-controller may not upgrade its nodes again until the plan changes."
    fi
done
set -- upgrade both "$target"
shown="upgrade both ${target}"
if [ -n "$reg_url" ]; then
    set -- "$@" -registry "$reg_url" "$reg_user" "$reg_pass"
    shown="${shown} -registry ${reg_url} ${reg_user} ****"
fi
start=$(date +%s)
log "Running: rke2_installer.sh ${shown} (installer ${installer}, waiting up to ${wait_timeout}s)"
UPGRADE_WAIT=true UPGRADE_WAIT_TIMEOUT="$wait_timeout" sudo -E ./rke2_installer.sh "$@"
rc=$?
list=$(nodes) || list=""
[ -n "$list" ] && record_facts "$list"
[ "$rc" -eq 0 ] || fail "rke2_installer.sh ${shown} failed with exit code ${rc}; its output is above. The nodes upgraded so far keep the new version and the others the old one; the cluster keeps running. Fix the cause, then run the same update again: it finishes the remaining nodes. To go back instead, restore ${snapshot} (README, Going back)."

# ---------------------------------------------------------------- 6. check and record
n=0
while :; do
    list=$(nodes) || list=""
    behind=""
    for line in $list; do
        name=${line%%=*}; rest=${line#*=}; ver=${rest%%=*}; rest=${rest#*=}; ready=${rest%%=*}; unsched=${rest#*=}
        [ "$ver" = "$target" ] && [ "$ready" = "True" ] && [ "$unsched" != "true" ] || behind="${behind} ${name}(${ver}, Ready=${ready:-?}${unsched:+, cordoned})"
    done
    [ -n "$list" ] && [ -z "$behind" ] && break
    n=$((n + 1))
    if [ "$n" -ge 40 ]; then
        [ -n "$list" ] && record_facts "$list"
        fail "After the upgrade, these nodes don't run ${target}, aren't Ready or are still cordoned:${behind:- (no answer from the API)}. Run the same update again once they are back."
    fi
    sleep 15
done
record_facts "$list" || fail "The cluster runs ${target}, but its state couldn't be recorded."
log "Every node runs RKE2 ${target}, is Ready and schedulable ($(( $(date +%s) - start ))s). Snapshot from before: ${snapshot}."
