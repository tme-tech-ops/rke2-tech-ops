# rke2-tech-ops

Automated RKE2 Kubernetes deployment blueprints for the Dell Automation Platform (DAP) Orchestrator. This repository provides two blueprint entry points for deploying RKE2 clusters on Dell NativeEdge infrastructure: a **multi-node** blueprint that provisions VMs and installs a full cluster in a single deployment, and a **standalone** blueprint that installs RKE2 onto an existing edge-cloud-init VM.

Both blueprints leverage the [Fabric plugin](https://docs.getcloudify.org/latest/working_with/official_plugins/configuration/fabric/) to execute the [rke2_installer.sh](https://github.com/Chubtoad5/rke2-installer) script over SSH, supporting online, air-gapped, and private-registry deployment models.

> **Disclaimer:** This is a community-driven, open-source project provided as-is with no warranty or support obligations. It is not officially affiliated with, endorsed by, or supported by Dell Technologies. Use at your own risk. Contributions and feedback are welcome.

---

## Releases

| Release | DAP | DDPC | Version | Tested |
|---|---|---|---|---|
| [`1.4.0.0`](https://github.com/tme-tech-ops/rke2-tech-ops/releases/tag/1.4.0.0) | 2.1.1.3 | 4.4.0.0 | 1.4.0.0 | yes |
| [`1.3.0.0`](https://github.com/tme-tech-ops/rke2-tech-ops/releases/tag/1.3.0.0) | 2.1.1.3 | 4.4.0.0 | 1.3.0.0 | yes |
| [`1.2.1.0`](https://github.com/tme-tech-ops/rke2-tech-ops/releases/tag/1.2.1.0) | 2.1.1.0 | 4.3.0.0 | 1.2.1.0 | yes |
| [`1.2.0.0`](https://github.com/tme-tech-ops/rke2-tech-ops/releases/tag/1.2.0.0) | 2.1.1.0 | 4.3.0.0 | 1.2.0.0 | yes |
| [`1.1.5.0`](https://github.com/tme-tech-ops/rke2-tech-ops/releases/tag/1.1.5.0) | 2.0.0.1 | 4.2.0.0 | 1.1.5.0 (branch `ddpc-4.2.0.0-snapshot`) | no |

### Getting started

Download from the [release](https://github.com/tme-tech-ops/rke2-tech-ops/releases) that
matches your DAP and DDPC versions (not "Source code"):

| You want | File | Upload |
|---|---|---|
| A cluster with its VMs (multi-node) | `rke2-tech-ops-multi-node-<version>-all.zip` | On the **Blueprints** page, choose **Upload** and pick the file. Name and revision are filled in. Keep them, and tick the "I understand the risks" box. The package also brings `edge-cloudinit-utility-vm`, which creates the VMs |
| RKE2 on a VM you already have (standalone) | `rke2-tech-ops.zip` | Name `rke2-tech-ops`, revision = the version |

- **A newer version later:** Upload doesn't work for a blueprint that is already in the
  catalog. Select it, choose **More > Update**, pick the new package and type the revision.
- **If the catalog already has the same utility revision**, it is kept and the one in the
  package is ignored, without a message.
- **Two separate uploads** work too: `edge-cloudinit-utility-vm.zip` from its
  [releases](https://github.com/tme-tech-ops/edge-cloudinit-utility-vm/releases) with that
  name and revision `1.3.0.0`, then `rke2-tech-ops-multi-node.zip`.

### RKE2 installer

Each version runs a fixed release of
[rke2-installer](https://github.com/Chubtoad5/rke2-installer), the default of
**Script URL**, in both entry points:

| Blueprint | Installer |
|---|---|
| 1.4.0.0, 1.3.0.0 | [`v2.1.0`](https://github.com/Chubtoad5/rke2-installer/releases/tag/v2.1.0), checked against the release's `SHA256SUMS` |
| 1.2.1.0 | [`v1.3.1`](https://github.com/Chubtoad5/rke2-installer/releases/tag/v1.3.1), checked against the release's `SHA256SUMS` |
| 1.2.0.0 | commit `0e066ba`, since tagged [`v1.0.0`](https://github.com/Chubtoad5/rke2-installer/releases/tag/v1.0.0) |

What to know about installer `v2.1.0`:

- **RKE2 versions:** up to 1.36. New clusters get `v1.36.8+rke2r1`, which this blueprint is
  tested with. The add-on versions (Velero, monitoring) are tested on 1.36 too. A running
  cluster can be upgraded by an update: see [Upgrading RKE2](#upgrading-rke2).
- **Ingress:** RKE2 1.36 installs Traefik instead of NGINX. See
  [Ingress controller](#ingress-controller). A server with an ingress controller needs
  `iptables` on the VM, or the installer stops before it installs anything. Ubuntu cloud
  images have it; minimal images may not.
- With CNI `none` the install completes, but the nodes stay `NotReady` until you
  install a CNI. `rke2_node_status` then reports `NotReady`.
- The installer waits up to 300 seconds for the cluster's pods. On a slow internet
  connection the image downloads can take longer and the install fails there. Run
  **Install** again: it continues where it stopped.
- The registry password reaches `registries.yaml` and the image push whole,
  whatever printable characters it holds, except a single quote (below). A
  control character, such as a newline, stops the install before the installer
  runs. With an installer older than `v1.3.2` on the VM (an older airgapped
  package), the install also stops for a double quote, a backslash, a space or
  tab, `*`, `?` or `[`, which that installer would change.
- The image push (`install push`, `push`, Push Images) goes through
  images-pull-push `v1.2.0`: a registry username can't contain a colon or start
  or end with a space, and a registry password that starts or ends with a space
  needs Docker 29.3 or later on the VM. A push leaves its registry login in
  root's Docker settings on the VM: run `sudo docker logout <registry>` there if
  that matters to you.
- With CIS hardening on, Kubernetes refuses apps that run as root or need access to
  the host, in every namespace that isn't exempt. Velero and monitoring weren't
  tested with it.
- Velero's S3 keys can't be wrapped in double quotes, be a lone double quote, or
  hold a backslash before a double quote or `n`: Velero's credentials file would
  read them changed, so the installer refuses them, and so does the form.
- `stop` uninstalls RKE2 with the deployment's three data paths, written with single
  slashes and no slash at the end, so `/opt//rke2/` uninstalls like `/opt/rke2`.

The values in the registry and offline secrets reach the VMs single-quoted, so
they can't contain a single quote (`'`). Text inputs are validated in the form;
each input's description says what it accepts. Optional text inputs left blank
get the installer's default.

### Ingress controller

**Install Ingress Controller** turns RKE2's built-in controller on or off, and **Ingress
Controller** picks it:

| Ingress Controller | RKE2 up to 1.35 | RKE2 1.36 |
|---|---|---|
| Automatic (default) | NGINX | Traefik |
| Traefik | refused by the installer | Traefik |
| NGINX | NGINX | NGINX (deprecated) |

Traefik doesn't serve an Ingress that names the class `nginx`. For such apps choose NGINX, or
change the app's class. RKE2 1.37 removes NGINX, so plan to change the apps.

### Airgapped installs

An offline package (`rke2-save.tar.gz`) holds one RKE2 version, one CNI, one version of each
add-on, and the installer that saved it. Create it on a VM with internet access, with the
standalone Install Task `save`. It is downloaded and extracted again on every install.

- **The form must ask for what the package holds.** If the RKE2, Velero or monitoring version
  differs, the install stops before it changes anything and names both. Save a new package, or
  enter the package's versions in the form. A package saved with 1.2.1.0 holds RKE2
  `v1.34.5+rke2r1`, Velero `v1.17.1` (plugin `v1.13.0`), kube-prometheus-stack `69.8.0` and
  Fluent Bit `4.2.2` (chart `0.55.0`), unless you changed them. A package saved with 1.3.0.0 holds RKE2
  `v1.36.6+rke2r1` unless you changed it: enter that version, or save a new package.
- **Pushing from the package** (Push Images to Registry) needs Docker. If the VM has none, it is
  installed from the package first.
- **The registry password rules are those of the package's installer.** With one older than
  `v1.3.2` the install stops for a double quote, a backslash, a space or tab, `*`, `?` or `[`.

### On a cluster

A DDPC cluster can move a VM from one node to another. RKE2 keeps running, and a reinstall, Heal,
update or uninstall finds every VM on its new node.

- **VMs created with this version** stay reachable within seconds of a move. At the end of their
  install they restart once, before RKE2 is installed: without that, DDPC 4.4 removes a VM's
  management NIC for good when the VM is first changed after a move.
- **Clusters created with 1.2.1.0 or earlier:** update the deployment to this version, with
  **Utility VM Blueprint Revision** set to `1.3.0.0`. RKE2 isn't touched and the VMs don't
  restart. A VM that has just moved can be out of reach for up to an hour, so wait until then.
  An update started earlier retries for about 30 minutes and then fails without changing the VM:
  run it again once the VM is reachable.
  Resizing such a VM after it moved is refused, because it would cut the VM off for good. Agents
  and a single control plane can be changed once **before** they move; after that they are safe.
- **Standalone:** the VM comes from
  [edge-cloudinit-linux](https://github.com/tme-tech-ops/edge-cloudinit-linux). Use 1.3.0.0 or
  later, or update the VM's deployment to it.
- **Don't move a VM while an install, update or uninstall is running**, and don't move another VM
  onto its node either. Every node hands out its own management addresses, so the arriving VM can
  have the same one for a few seconds. Either way the connection breaks and the run can fail.
- **Control planes can end up on the same node.** You choose a location for each VM at install, and
  later moves can change that. With three control planes the cluster survives the loss of one. If
  two of them share a node and it fails, the Kubernetes API stops. Check the **VMs** page after
  moving VMs or emptying a node, and move one back.
- **Node outages:** a VM only restarts on another node if it's in an HA group of the cluster. The
  blueprint can't set that, so add the VMs to an HA group in the orchestrator after the install.
- **Disks:** `/DataStore0` can't be used on a cluster, because it became part of
  `/Shared_DataStore`. A VM with a disk on a node's own datastore, such as `/DataStore1`, stays on
  that node.

### Upgrading RKE2

Update the deployment with a newer **RKE2 Version**, such as `v1.36.8+rke2r1`. Use
**Preview** first: it lists the change (`v1.35.12+rke2r1 -> v1.36.8+rke2r1`), or the reason the
update would be refused. Multi-node: update the rke2 deployment. Standalone: update the
deployment with Install Task `install` or `install push`.

- **What happens.** On the first server (multi-node: CP1) the update:
  1. checks that every node is `Ready` and the installer is `v2.1.0` or later;
  2. saves an etcd snapshot named `pre-upgrade-<version>` (`+` written as `-`) in
     `<data dir>/server/db/snapshots` and names it in the log. An update that finishes an
     upgrade an earlier one started (some nodes already run the new version) saves none and
     names that earlier snapshot again: a new one would hold the half-upgraded cluster;
  3. runs the installer's `upgrade both <version>`. RKE2's system-upgrade-controller upgrades
     the servers, then the agents, one node at a time: it cordons the node (without draining
     it), replaces RKE2, restarts it and uncordons it. The pods on a node restart with it; on a
     single server the Kubernetes API is away for a minute or two;
  4. waits until every node runs the new version, is `Ready` and schedulable (at most
     `upgrade_wait_timeout`, a hidden input, 3600 seconds by default), and records it.
- **One Kubernetes minor at a time, forward only.** 1.35 goes to 1.36 in one update. From 1.34,
  update to `v1.35.12+rke2r1` first: the refusal names it. A lower version, a lower patch
  included, is refused. The form doesn't offer 1.37 yet.
- **Ingress controller off, 1.35 to 1.36.** RKE2 1.36 brings Traefik, which would start on ports
  80 and 443 unless `rke2-traefik` is listed under `disable:` in each server's
  `/etc/rancher/rke2/config.yaml`.
  - Multi-node: the update adds it on every server before the upgrade, and keeps the old file
    as `config.yaml.pre-traefik`.
  - Standalone with one server: the installer adds it.
  - Standalone with more servers: the installer stops before the upgrade ("Upgraded as they
    are, its 3 servers would start Traefik on ports 80 and 443"). On every server, add
    `- rke2-traefik` under `disable:`, on its own line after `- rke2-ingress-nginx` and indented
    the same, then run the same update again. Don't restart RKE2 for it: the upgrade restarts
    each server.
- **NGINX on 1.36** keeps running (deprecated). RKE2 1.37 removes it: move the apps to another
  controller before then.
- **Standalone `join` deployments.** The upgrade covers every node of the cluster, the joined ones
  too. Afterwards, update each `join` deployment to the same RKE2 Version: it checks that its node
  runs it and records it. Before the cluster is upgraded, that update is refused.
- **Other standalone tasks** (`install velero`, `install monitoring`, `save`, `push`) refuse a
  new version. Velero and monitoring stay as they were installed: an update doesn't upgrade them.
- **Installer.** The upgrade needs installer `v2.1.0`, which 1.3.0.0 and this version install. A
  deployment from 1.2.x runs an older one: set **Script URL** to `v2.1.0` in the same update.
- **Air-gapped.** The cluster needs a private registry, set at install (**Registry URL**): each
  node pulls the new RKE2 from it. Without one, the update is refused.
  1. Save a package for the new version: a standalone `save` deployment of this version, on a VM
     with internet access, with the new RKE2 Version and the cluster's CNI, Velero and monitoring
     versions.
  2. Put it on the file server and create a `binary_configuration` secret for it.
  3. Standalone, and multi-node with Push Images off: push the new version's images to the
     registry with a standalone `push` deployment, on a VM that reaches both the internet and the
     registry. A standalone deployment never pushes at install (Airgapped Mode hides Install
     Task). Multi-node with Push Images on: the update pushes them from the package.
  4. Update with the new RKE2 Version and the new secret in **Offline Binary Configuration
     Secret** together.

  The update downloads the package on the first server and stops before the upgrade when it
  holds another version, or when the registry lacks `rancher/rke2-upgrade` or
  `rancher/rke2-runtime` for it. Only the first server gets the new package: a later reinstall
  or Heal of another node stops before it changes anything, because its package holds the old
  version.
- **If it fails**, the update names the nodes that aren't upgraded, aren't Ready or are still
  cordoned, and the snapshot. The cluster keeps running, partly upgraded. Fix the cause and run the
  same update again: the nodes already upgraded are skipped. A node whose upgrade job ran out of
  time is left cordoned, on the new version or still on the old one, and system-upgrade-controller
  doesn't try it again by itself. That happens when the node was down for a while, or when pulling
  the upgrade image took longer than the job's 15 minutes. The same update deletes any failed
  upgrade job still there and touches the plans whose last job failed, so system-upgrade-controller
  redoes those nodes, which uncordons them. A failed update keeps the new input values.
- **Automatic reinstall** can't hide a failed upgrade. Once an upgrade has failed with "Run
  automatic reinstall", DAP reinstalls the standalone `install` deployment's node in that update
  and in every later one, instead of running its update step. So in an update, while a node is
  behind, not Ready or cordoned, that reinstall runs the upgrade step itself: it finishes the
  upgrade, or fails and says why, as the update step would. In multi-node the reinstall of the
  upgrade step is the upgrade step. Still keep "Run automatic reinstall" unchecked in multi-node
  (see [Updating a Multi-Node Deployment](#updating-a-multi-node-deployment)).
- **Moving from 1.3.0.0.** An update to this version with the same RKE2 Version reads each node's
  version, records it and changes nothing. The upgrade can come in the same update.
- **Separate updates (multi-node).** An update that changes the RKE2 version and a VM's size or
  disks is refused: a VM that restarts for a resize while the upgrade restarts RKE2 node by node
  can stall either one.
- **A refused update runs no RKE2 step.** When the update checks refuse an update (they say why on
  `update_checks`), no node of the deployment runs its update step: neither the upgrade, nor the
  installer download, nor the Traefik line in `config.yaml`.
- **A refused multi-node update can still resize a VM.** The agents' sizes and disks, and CP1's
  disks, go to the VM deployments straight from the inputs, and DAP updates those whatever the
  update checks say. In a refused update that also changes them, those VMs are still resized or
  get their disks changed, and restart; the refusal names them. With an app deployed on such a VM,
  DAP refuses that instead and the update fails after about 20 minutes. To keep a VM as it is, set
  its sizes and disks back before you run the update again. The control planes' sizes are kept.

### Going back

An update never takes RKE2 back a version. If an upgrade went wrong, restore the snapshot it saved,
on the version it was saved on. The cluster goes back to its state when the snapshot was taken:
what changed in Kubernetes since then is lost; volumes on the nodes keep their data. Follow RKE2's
[Rollback](https://docs.rke2.io/upgrades/roll_back) steps; in short:

1. Stop RKE2 on every node: `sudo systemctl stop rke2-server` on the servers,
   `sudo systemctl stop rke2-agent` on the agents, then `sudo rke2-killall.sh` on each.
2. Install the old version on every node: online,
   `curl -sfL https://get.rke2.io | sudo INSTALL_RKE2_VERSION=<old version> sh -`
   (agents add `INSTALL_RKE2_TYPE=agent`). Air-gapped, add
   `INSTALL_RKE2_ARTIFACT_PATH=<folder>` with the RKE2 files of the old offline package.
3. On the first server, restore:
   `sudo rke2 server --cluster-reset --cluster-reset-restore-path=<snapshot>` (the log of the
   update names it; use a `pre-upgrade-` one, not a `resume-upgrade-` one, which an update saves
   only when it resumes an upgrade with no snapshot on record), then `sudo systemctl start rke2-server`.
4. On the other servers, `sudo rm -rf <data dir>/server/db`, then start `rke2-server`. Then start
   `rke2-agent` on the agents.
5. Update the deployment with the old RKE2 Version (air-gapped: and the old package's secret).
   The update checks that every node runs it, records it, and changes nothing. Only the version
   the cluster ran before its last upgrade is accepted, and only once every node runs it again.
   Standalone: update the `join` deployments to it too.

## Table of Contents

- [Releases](#releases)
  - [Getting started](#getting-started)
  - [Ingress controller](#ingress-controller)
  - [Airgapped installs](#airgapped-installs)
  - [On a cluster](#on-a-cluster)
  - [Upgrading RKE2](#upgrading-rke2)
  - [Going back](#going-back)
- [Multi-Node Deployment](#multi-node-deployment)
  - [Overview](#multi-node-overview)
  - [Prerequisites](#multi-node-prerequisites)
  - [Basic Deployment Inputs](#basic-deployment-inputs)
  - [Advanced Deployment Inputs](#advanced-deployment-inputs)
  - [Control Plane Profile Inputs](#control-plane-profile-inputs)
  - [Agent Node Profile Inputs](#agent-node-profile-inputs)
  - [Per-Node Inputs](#per-node-inputs)
  - [Deployment Scenarios](#deployment-scenarios)
    - [Single-Node Cluster](#single-node-cluster)
    - [Control-Plane Only (3 Nodes)](#control-plane-only-3-nodes)
    - [Control-Plane with Agent Nodes](#control-plane-with-agent-nodes)
  - [Deployment Outputs](#multi-node-deployment-outputs)
  - [Updating a Multi-Node Deployment](#updating-a-multi-node-deployment)
  - [Technical Details](#multi-node-technical-details)
- [Standalone Deployment](#standalone-deployment)
  - [Overview](#standalone-overview)
  - [Prerequisites](#standalone-prerequisites)
  - [RKE2 Cluster Configuration Inputs](#rke2-cluster-configuration-inputs)
  - [Velero Backup Configuration Inputs](#velero-backup-configuration-inputs)
  - [Monitoring Configuration Inputs](#monitoring-configuration-inputs)
  - [Environment Configuration Inputs](#environment-configuration-inputs)
  - [Install Tasks](#install-tasks)
  - [Deployment Outputs](#standalone-deployment-outputs)
  - [Updating a Standalone Deployment](#updating-a-standalone-deployment)
  - [Technical Details](#standalone-technical-details)
- [Input Examples](#input-examples)
  - [Multi-Node Examples](#multi-node-examples)
  - [Standalone Examples](#standalone-examples)
- [References](#references)

---

## Multi-Node Deployment

**Blueprint:** `rke2_tech_ops_multi-node.yaml`

### Multi-Node Overview

The multi-node blueprint provisions one or more VMs on a Dell NativeEdge Endpoint and deploys a complete RKE2 Kubernetes cluster in a single orchestrated workflow. It supports up to 3 control-plane nodes and up to 6 agent (worker) nodes.

The workflow performs the following steps:

1. Generates SSH key pairs for VM access
2. Downloads and validates the OS image binary
3. Prepares cloud-init and network configuration for the base (first control-plane) VM
4. Deploys the base VM using the `edge-cloudinit-utility-vm` sub-blueprint
5. Transfers and executes the `rke2_installer.sh` script on the base VM
6. Collects cluster credentials (API URL, join token, CA certificate, bearer token)
7. For multi-node clusters: provisions additional control-plane and agent VMs in parallel, joining each to the cluster
8. Collects and exposes cluster-wide results
9. Optionally registers the cluster as external infrastructure in DAP

### Multi-Node Prerequisites

- A Dell NativeEdge Endpoint registered in DAP
- The `edge-cloudinit-utility-vm` blueprint in the catalog with revision `1.3.0.0` (the default
  of **Utility VM Blueprint Revision**). The package brings it: see [Getting started](#getting-started)
- An OS image secret configured in the DAP secret store (binary configuration type)
- A VM password secret configured in the DAP secret store (password type)
- Network connectivity between the Endpoint and the internet (or a configured offline archive / private registry)

### Basic Deployment Inputs

These inputs appear in the **Basic Deployment Configuration** group.

| Display Label | Input | Type | Default | Description |
|---|---|---|---|---|
| RKE2 Version | `rke2_version` | string | `v1.36.8+rke2r1` | RKE2 Kubernetes version to install, up to 1.36. A newer version in an update upgrades the cluster: see [Upgrading RKE2](#upgrading-rke2) |
| Number of Control Plane Nodes | `number_of_control_plane` | integer | `1` | Number of control-plane nodes (1 or 3) |
| Number of Agent (Worker) Nodes | `number_of_agent_nodes` | integer | `0` | Number of agent/worker nodes (0--6) |
| OS Image Secret | `edge_os_image_secret` | secret_key | -- | Secret containing OS image URL, credentials, and version |
| OS Type | `os_type` | string | `UBUNTU22.04` | VM operating system type |
| VM Username | `cp_1_vm_user_name` | string | `edgeuser` | Username for all cluster VMs |
| VM Password | `cp_1_vm_password` | secret_key | -- | Secret containing the VM password |
| Install Ingress Controller | `install_ingress` | boolean | `false` | Install RKE2's built-in ingress controller |
| Ingress Controller | `ingress_controller` | string | `Automatic` | `Automatic`, `Traefik` or `NGINX`; see [Ingress controller](#ingress-controller) (shown when the one above is on) |
| Install ServiceLB | `install_servicelb` | boolean | `false` | Install Klipper service load balancer |
| Install Local Path Provisioner | `install_local_path_provisioner` | boolean | `false` | Install Rancher local-path-provisioner storage class |
| Local Path Provisioner Version | `local_path_provisioner_version` | string | `v0.0.32` | Version (shown when provisioner is enabled) |
| Install DNS Utility | `install_dns_utility` | boolean | `false` | Install Kubernetes DNS utility container |
| TLS SAN | `tls_san` | string | `""` | Additional TLS SAN (FQDN or IP) for the API server certificate |
| Use Private Registry | `use_registry` | boolean | `false` | Enable private container registry for RKE2 images |
| Registry Authentication Secret | `registry_secret` | secret_key | -- | Registry auth secret (shown when registry is enabled) |
| Registry URL | `registry_url` | string | `""` | Registry URL, e.g. `myregistry.lab:5000` (shown when registry is enabled) |
| Push Images to Registry | `push_images` | boolean | `false` | Push RKE2 images to the private registry (shown when registry is enabled) |
| VM Firmware | `firmware_type` | string | `BIOS` | Enable UEFI firmware for all VMs (default is BIOS) |
| Secure Boot | `secure_boot` | boolean | `false` | Enable Secure Boot for all VMs (shown when UEFI is enabled) |
| Virtual TPM (vTPM) | `vtpm` | boolean | `false` | Enable vTPM for all VMs (shown when UEFI is enabled) |

### Advanced Deployment Inputs

These inputs appear in the **Advanced Deployment Configuration** group.

| Display Label | Input | Type | Default | Description |
|---|---|---|---|---|
| CNI Plugin | `cni_type` | string | `canal` | CNI plugin: `calico`, `canal`, `cilium`, or `none` |
| Cluster CIDR | `cluster_cidr` | string | `10.42.0.0/16` | Pod network CIDR range |
| Service CIDR | `service_cidr` | string | `10.43.0.0/16` | Service network CIDR range |
| Max Pods Per Node | `max_pods` | integer | `110` | Maximum pods per node |
| RKE2 Data Path | `rke2_data` | string | `default` | RKE2 data path (`default` = `/var/lib/rancher/rke2`) |
| Kubelet Data Path | `kubelet_data` | string | `default` | Kubelet data path (`default` = `/var/lib/kubelet`) |
| PVC Data Path | `pvc_data` | string | `default` | PVC storage path (`default` = `/opt/local-path-provisioner`) |
| Airgapped Mode | `offline_mode` | boolean | `false` | Enable air-gapped installation from an offline archive |
| Offline Binary Configuration Secret | `offline_binary_secret` | secret_key | -- | Offline archive binary secret (shown when offline mode is enabled). Another secret in an update brings a new version's package |
| Enable CIS Hardening | `enable_cis` | boolean | `false` | Enable CIS Kubernetes hardening profile |
| Utility VM Blueprint Name | `utility_blueprint_id` | string | `edge-cloudinit-utility-vm` | Name of the uploaded edge-cloudinit utility VM blueprint |
| Utility VM Blueprint Revision | `utility_blueprint_revision` | string | `1.3.0.0` | Revision of the utility blueprint the VMs are created from; upload the utility with exactly this revision |
| Script URL | `script_url` | string | *(installer `v2.1.0`)* | URL of the `rke2_installer.sh` script; the default is the installer release this version was tested with, checked against its `SHA256SUMS`. Can change in an update (`v2.1.0` or later) |
| Log Output to hide | `hide_log_output` | list | `["stdout"]` | Log output to suppress: `stdout`, `stderr`, or `both` |
| Debug Logging | `debug` | integer | `1` | 1 shows the installer's full output; 0 shows only the output of a failed step |
| Service Account Namespace | `sa_namespace` | string | `kube-system` | Namespace for the DAP service account and bearer token |
| Register as DAP Infrastructure | `register_dap_infrastructure` | boolean | `false` | Register the cluster as external Kubernetes infrastructure in DAP |
| DAP Endpoint Name | `dap_endpoint_name` | string | `""` | Human-readable endpoint name in DAP inventory (shown when DAP registration is enabled) |

### Control Plane Profile Inputs

These inputs appear in the **Control Plane Profile** group and apply to all control-plane VMs.

| Display Label | Input | Type | Default | Description |
|---|---|---|---|---|
| Taint Control Plane | `control_plane_taint` | boolean | `false` | Taint control-plane nodes so workloads only run on agents |
| Control Plane vCPUs | `cp_vcpus` | integer | `4` | vCPUs per control-plane VM (minimum 2) |
| Control Plane Memory Size | `cp_memory_size` | string | `8GB` | Memory per control-plane VM |
| Control Plane OS Disk Size | `cp_os_disk_size` | string | `100GB` | OS disk size per control-plane VM |
| Control Plane Disk Controller | `cp_disk_controller` | string | `VIRTIO` | Disk controller: `VIRTIO`, `SATA`, or `SCSI` |

### Agent Node Profile Inputs

These inputs appear in the **Agent Node Profile** group and apply to all agent VMs.

| Display Label | Input | Type | Default | Description |
|---|---|---|---|---|
| Agent Node vCPUs | `ag_vcpus` | integer | `4` | vCPUs per agent VM (minimum 2) |
| Agent Node Memory Size | `ag_memory_size` | string | `8GB` | Memory per agent VM |
| Agent Node OS Disk Size | `ag_os_disk_size` | string | `100GB` | OS disk size per agent VM |
| Agent Node Disk Controller | `ag_disk_controller` | string | `VIRTIO` | Disk controller: `VIRTIO`, `SATA`, or `SCSI` |

### Per-Node Inputs

Each control-plane node (CP1, CP2, CP3) and agent node (AG1--AG6) has its own set of inputs for VM-specific configuration. The first control-plane node (CP1) inputs appear in the **First Control Plane Details** group; additional control-plane nodes appear in the **Additional Control Plane Details** group; agent nodes appear in the **Agent Node Details** group.

Common per-node inputs include:

| Display Label | Input Pattern | Type | Description |
|---|---|---|---|
| VM Name | `<prefix>_vm_name` / `<prefix>_name` | string | VM display name |
| Hostname | `<prefix>_hostname` | string | VM hostname (alphanumeric and hyphens, max 63 chars) |
| DataStore Path | `<prefix>_disk_wrapper` | string | Datastore path on the Endpoint (e.g. `/DataStore0`, or `/Shared_DataStore` on a cluster) |
| Virtual Network Segment | `<prefix>_vnic_0_segment_name` | string | Primary NIC virtual network segment |
| Use DHCP | `<prefix>_use_dhcp` | boolean | Use DHCP for the primary NIC |
| Static IP (CIDR) | `<prefix>_static_ip` | string | Static IP in CIDR notation (when DHCP is disabled) |
| Use Gateway | `<prefix>_use_gateway` | boolean | Configure a gateway (when DHCP is disabled) |
| Gateway IP | `<prefix>_gateway` | string | Gateway IP address |
| Use DNS | `<prefix>_use_dns` | boolean | Configure DNS servers (when DHCP is disabled) |
| DNS Servers | `<prefix>_dns` | list | DNS server IP addresses |
| Add Disks | `<prefix>_add_disks` | boolean | Add additional virtual disks |
| Additional Virtual Disks | `<prefix>_additional_disks` | list | Additional disk definitions. A disk with an empty **Disk Path** goes to the datastore of the VM's OS disk |
| Add Network Interfaces | `<prefix>_add_nics` | boolean | Add additional network interfaces |
| Additional Network Interfaces | `<prefix>_vm_add_nics` | list | Additional NIC definitions |
| Enable Device Passthrough | `<prefix>_use_passthrough` | boolean | Enable device passthrough |
| USB Device List | `<prefix>_usb_wrapper` | list | USB device passthrough list |
| GPU Passthrough | `<prefix>_gpu_wrapper` | list | GPU passthrough list |
| PCIe Passthrough | `<prefix>_pcie_wrapper` | list | PCIe passthrough list |
| Video Passthrough | `<prefix>_video` | list | Video passthrough list |
| Serial Port | `<prefix>_serial_port_wrapper` | list | Serial port passthrough list |

> The `<prefix>` is `cp_1` for the first control plane, `cp_2`/`cp_3` for additional control planes, and `ag_1` through `ag_6` for agent nodes. Additional CP and AG nodes also include a `deployment_id` input that references an Endpoint service tag for placement.

### Deployment Scenarios

#### Single-Node Cluster

A single control-plane node with no agent nodes. The control-plane node runs all workloads (untainted by default).

- `number_of_control_plane` = `1`
- `number_of_agent_nodes` = `0`
- `control_plane_taint` = `false`

This is the simplest deployment and is suitable for development, testing, or resource-constrained edge environments.

#### Control-Plane Only (3 Nodes)

A highly available control-plane cluster with 3 nodes and no dedicated agent nodes. All 3 control-plane nodes participate in etcd quorum and can run workloads.

- `number_of_control_plane` = `3`
- `number_of_agent_nodes` = `0`
- `control_plane_taint` = `false`

This configuration provides etcd fault tolerance (tolerates 1 node failure) while keeping the cluster compact.

To taint the control-plane and prevent workloads from being scheduled on control-plane nodes, set `control_plane_taint` = `true`. Note that with 0 agent nodes and tainted control-plane nodes, no workloads will be schedulable.

#### Control-Plane with Agent Nodes

A production-grade cluster with dedicated control-plane and worker nodes. Control-plane nodes manage etcd and the Kubernetes API while agent nodes run application workloads.

- `number_of_control_plane` = `3`
- `number_of_agent_nodes` = `3` (or any value 1--6)
- `control_plane_taint` = `true` (recommended for workload separation)

This configuration is recommended for production environments where workload isolation from the control plane is desired.

### Multi-Node Deployment Outputs

After a successful deployment, the following capabilities are exposed:

| Output | Description |
|---|---|
| `rke2_api_url` | RKE2 API server URL (`https://<mgmt_ip>:6443`) |
| `rke2_join_token` | Cluster join token for adding nodes externally |
| `rke2_kubeconfig` | Path to the kubeconfig file on the CP1 node |
| `rke2_ca_cert` | Cluster CA certificate (PEM) |
| `rke2_ca_cert_b64` | Cluster CA certificate (base64-encoded) |
| `service_account` | DAP service account name |
| `bearer_token` | Bearer token for the DAP service account |
| `cluster_info` | Cluster summary (API URL, management IP, node counts) |
| `control_plane_nodes` | List of control-plane node details |
| `agent_nodes` | List of agent node details |
| `vm_user_name` | SSH username for all cluster VMs |
| `vm_ssh_private_key` | Secret name for the SSH private key |
| `dap_endpoint` | DAP infrastructure endpoint registration details |

### Updating a Multi-Node Deployment

An update changes the cluster's VMs, or upgrades RKE2: see
[Upgrading RKE2](#upgrading-rke2). The other RKE2 settings are fixed at install,
and an update never re-runs the installer, so an update with no change, or a move
to a new revision of this blueprint, leaves the cluster as it is. Update the
**rke2 deployment**, not the `utility-vm-...` deployments it creates (they refuse
direct updates).

What an update can change:

| Input | Change | Notes |
|---|---|---|
| Control Plane vCPUs, Memory Size | up or down, **one control plane only** | The VM restarts; the Kubernetes API is down until it is back. With three control planes the update is refused ("This cluster has 3 control planes ...") and the VMs stay as they are: they would restart together and etcd would lose its quorum. |
| Control Plane OS Disk Size | grow only, one control plane only | As above. A smaller size is refused ("Disks can only grow"). |
| Agent Node vCPUs, Memory Size | up or down | Applies to every agent. The agents restart, possibly at the same time, so their workloads restart. |
| Agent Node OS Disk Size | grow only | A smaller size is refused ("Disks can only grow"); the Endpoint refuses it too. |
| Add Disks, Additional Virtual Disks (CP1 and agents) | add, grow, remove | Removing a disk (or unticking Add Disks) deletes it and its data. The guest doesn't partition or mount the disks. The Endpoint may restart the VM for a disk change. CP2-3's disks are fixed, so with three control planes at most one (CP1) restarts for a disk change. |
| Utility VM Blueprint Revision | a newer revision of the same major version | Upload that revision first. |
| RKE2 Version | up, one Kubernetes minor at a time | Upgrades every node: see [Upgrading RKE2](#upgrading-rke2). Not together with a VM change. |
| Script URL | another installer release, `v2.1.0` or later | Downloaded to CP1 for the next upgrade. |
| Offline Binary Configuration Secret | another secret | Air-gapped: the new version's package, in the same update as RKE2 Version. |

Everything else is locked: the cluster settings, the number of control planes
and agents, VM names and hostnames, OS image and type, network settings, the
registry, offline mode, the add-on versions, the disk controller and device
passthrough. Changing those needs a new deployment (scaling is planned).

- **Keep "Run automatic reinstall" unchecked.** The refusals above leave the control
  planes as they are (see [A refused multi-node update can still resize a VM](#upgrading-rke2)
  for the agents), but with automatic reinstall any failed step of the update, even
  a passing error on the orchestrator, makes it delete and recreate that VM
  instead of failing the update. A recreated VM is a new, empty cluster node.
- **Reinstalling an install node keeps the cluster.** A reinstall list, Heal or
  automatic reinstall of `install_app`, `install_cp` or `install_ag` keeps RKE2
  and its data: the installer runs again on that VM, finds RKE2 installed with
  the same settings, and changes nothing. Only uninstalling the deployment (or
  scaling a node away) removes RKE2, with the cluster's data paths. A Heal runs
  an install node only with **Force reinstall** ticked: without it, DAP's Heal
  skips them, because they have no status check.
- **Updating a 1.2.0.0 or 1.2.1.0 deployment to 1.3.0.0** leaves RKE2 as it is: the
  cluster keeps its version, and the VMs keep the installer copy they were
  installed with. Set **Utility VM Blueprint Revision** to `1.3.0.0` in the same
  update: see [On a cluster](#on-a-cluster).
- **A resize is refused for a VM that moved and was never changed** ("These VMs moved
  to another node ..."), and no VM changes. It only concerns VMs created before
  1.3.0.0: see [On a cluster](#on-a-cluster).
- **After a refused or failed update**, the deployment keeps the new input
  values. Run another update with the values the VMs really have.
- **Deployments created with 1.0.x** move to this version with an update, after
  `edge-cloudinit-utility-vm` 1.3.0.0 is uploaded. The
  VMs aren't recreated. On such a cluster with three control planes, CP1 has no
  record of its install-time size, so a later Control Plane Profile change
  reaches CP1 alone (the update is still refused and CP2-3 keep their sizes);
  set the profile back afterwards.

### Multi-Node Technical Details

The multi-node blueprint is composed of several imported YAML files:

| File | Purpose |
|---|---|
| `multi-node/base_definitions.yaml` | Core node templates (SSH keys, binary image, base VM, env checks, installer) |
| `multi-node/deploy_inputs.yaml` | All deployment-level inputs (basic + advanced) |
| `multi-node/capabilities.yaml` | Deployment output capabilities |
| `multi-node/vm/profile_inputs.yaml` | Control-plane and agent VM hardware profiles |
| `multi-node/vm/scale_definitions.yaml` | Additional CP and AG node templates (scaling groups) |
| `multi-node/vm/cp_N_inputs.yaml` | Per-node inputs for control-plane nodes 1--3 |
| `multi-node/vm/ag_N_inputs.yaml` | Per-node inputs for agent nodes 1--6 |

**Plugins used:**

- `edge-plugin` (>=3.3.17.0) -- VM provisioning on NativeEdge
- `fabric-plugin` (>=3.4.2.0) -- SSH script execution via Python Fabric
- `utilities-plugin` (>=3.1.4.0) -- SSH key generation and utilities

---

## Standalone Deployment

**Blueprint:** `rke2_tech_ops.yaml`

### Standalone Overview

The standalone blueprint deploys RKE2 Kubernetes onto an existing edge-cloud-init VM deployment. It does not provision VMs; instead, it connects to a previously deployed VM via SSH using capabilities from the parent environment (e.g. `vm_name_id`, `vm_user_name`, `vm_ssh_private_key`).

This blueprint supports multiple operational tasks via the `run_arg` input, including fresh installation, Velero backup setup, monitoring stack installation, air-gapped archive creation, image pushing to a private registry, cluster joining, and uninstallation.

### Standalone Prerequisites

- An existing edge-cloud-init VM deployment in DAP that exposes the required capabilities (`vm_name_id`, `vm_user_name`, `vm_ssh_private_key`, `proxy_target_id`)
- The standalone blueprint must be deployed as a sub-environment or service of the parent VM deployment
- Network connectivity between the VM and the internet (or a configured offline archive / private registry)

### RKE2 Cluster Configuration Inputs

These inputs appear in the **RKE2 Cluster Configuration** group.

| Display Label | Input | Type | Default | Description |
|---|---|---|---|---|
| RKE2 Version | `rke2_version` | string | `v1.36.8+rke2r1` | RKE2 Kubernetes version to install, up to 1.36. A newer version in an update upgrades the cluster: see [Upgrading RKE2](#upgrading-rke2) |
| CNI Plugin | `cni_type` | string | `canal` | CNI plugin: `calico`, `canal`, `cilium`, or `none` |
| Enable CIS Hardening | `enable_cis` | boolean | `false` | Enable CIS Kubernetes hardening profile |
| Cluster CIDR | `cluster_cidr` | string | `10.42.0.0/16` | Pod network CIDR range |
| Service CIDR | `service_cidr` | string | `10.43.0.0/16` | Service network CIDR range |
| Max Pods Per Node | `max_pods` | integer | `110` | Maximum pods per node |
| Install Ingress Controller | `install_ingress` | boolean | `true` | Install RKE2's built-in ingress controller |
| Ingress Controller | `ingress_controller` | string | `Automatic` | `Automatic`, `Traefik` or `NGINX`; see [Ingress controller](#ingress-controller) (shown when the one above is on) |
| Install ServiceLB | `install_servicelb` | boolean | `true` | Install Klipper service load balancer |
| Install Local Path Provisioner | `install_local_path_provisioner` | boolean | `true` | Install Rancher local-path-provisioner storage class |
| Local Path Provisioner Version | `local_path_provisioner_version` | string | `v0.0.32` | Local-path-provisioner version |
| Install DNS Utility | `install_dns_utility` | boolean | `true` | Install Kubernetes DNS utility container |
| RKE2 Data Path | `rke2_data` | string | `default` | RKE2 data path (`default` = `/var/lib/rancher/rke2`) |
| Kubelet Data Path | `kubelet_data` | string | `default` | Kubelet data path (`default` = `/var/lib/kubelet`) |
| PVC Data Path | `pvc_data` | string | `default` | PVC storage path (`default` = `/opt/local-path-provisioner`) |
| Taint Control Plane | `control_plane_taint` | boolean | `false` | Taint the control-plane node for workload separation |
| TLS SAN | `tls_san` | string | `""` | Additional TLS SAN for the API server certificate |

### Velero Backup Configuration Inputs

These inputs appear in the **Velero Backup Configuration** group. Velero provides Kubernetes cluster backup and restore using an S3-compatible object store and CSI volume snapshots.

| Display Label | Input | Type | Default | Description |
|---|---|---|---|---|
| Velero Version | `velero_version` | string | `v1.18.4` | Velero CLI/server version |
| Velero AWS Plugin Version | `velero_aws_plugin_version` | string | `v1.14.4` | Velero AWS S3-compatible plugin version |
| Velero S3 Endpoint URL | `velero_s3_url` | string | `""` | S3 endpoint URL (e.g. `https://s3.example.com:8333`) |
| Velero S3 Access Key | `velero_s3_access_key` | string | `""` | S3 access key. No single quotes, spaces or control characters, no double quotes around it, and no backslash before a double quote or `n` |
| Velero S3 Secret Key | `velero_s3_secret_key` | string | `""` | S3 secret key. The same rules as the access key |
| Velero S3 Bucket | `velero_bucket` | string | `velero` | S3 bucket name |
| Velero Backup Namespaces | `velero_backup_namespaces` | string | `default` | Comma-separated namespaces to back up |
| Velero Backup Schedule | `velero_backup_schedule` | string | `0 2 * * *` | Cron schedule for daily backups |
| Velero Backup TTL | `velero_backup_ttl` | string | `720h` | Backup retention period |
| VolumeSnapshotClass Name | `vsc_name` | string | `longhorn-snapshot-vsc` | VolumeSnapshotClass name for CSI snapshots |
| VolumeSnapshotClass Driver | `vsc_driver` | string | `driver.longhorn.io` | CSI driver for VolumeSnapshotClass |
| Push/Save Velero Images | `push_save_velero` | boolean | `true` | Include Velero images in push/save operations |

### Monitoring Configuration Inputs

These inputs appear in the **Monitoring Configuration** group. The monitoring stack ships metrics and logs from the in-cluster Prometheus and Fluent Bit to an external monitoring host running Grafana, Loki, and Prometheus.

| Display Label | Input | Type | Default | Description |
|---|---|---|---|---|
| Monitoring Host | `monitoring_host` | string | `""` | IP or FQDN of the external monitoring host |
| Loki Port | `monitoring_loki_port` | integer | `3100` | Loki HTTP port on the monitoring host |
| Prometheus Port | `monitoring_prometheus_port` | integer | `9090` | Prometheus remote-write receiver port |
| Cluster Name | `cluster_name` | string | `edge-lab` | Label applied to metrics/logs for cluster identification |
| Kube Prometheus Stack Version | `kube_prometheus_stack_version` | string | `92.22.0` | kube-prometheus-stack Helm chart version |
| Fluent Bit Chart Version | `fluent_bit_chart_version` | string | `0.58.3` | Fluent Bit Helm chart version |
| Fluent Bit Version | `fluent_bit_version` | string | `5.1.5` | Fluent Bit application/image version |
| Helm Version | `helm_version` | string | `4.0.1` | Helm version to install if not present |
| Prometheus Retention | `prometheus_retention` | string | `48h` | In-cluster Prometheus data retention |
| Prometheus Storage Size | `prometheus_storage_size` | string | `50Gi` | PVC size for in-cluster Prometheus |
| Prometheus Storage Class | `prometheus_storage_class` | string | `longhorn` | StorageClass for Prometheus PVCs. Without Longhorn, use `local-path` |
| Monitor Exclude Namespaces | `monitor_exclude_ns` | string | *(see default)* | Space-separated namespaces to skip during ServiceMonitor discovery |
| Monitor Port Names | `monitor_port_names` | string | *(see default)* | Space-separated port names treated as Prometheus metrics endpoints |
| Monitor Configs Directory | `monitor_configs_dir` | string | `""` | Optional directory of additional ServiceMonitor YAML files |
| Push/Save Monitoring Images | `push_save_monitoring` | boolean | `true` | Include monitoring images in push/save operations |

**Sizing:** the monitoring stack needs room on one node: Prometheus alone asks for 500m CPU
and 1 GiB of memory. On a one-VM cluster with 2 vCPUs it stays `Pending` and the task fails
after about five minutes; 4 vCPUs and 8 GB are enough.

### Environment Configuration Inputs

These inputs appear in the **Environment Configuration** group.

| Display Label | Input | Type | Default | Description |
|---|---|---|---|---|
| Install Task | `run_arg` | string | `install` | Operation to perform (see [Install Tasks](#install-tasks)) |
| Join Mode | `join_mode` | string | `""` | Join type: `server` or `agent` (required for `join` task) |
| Join Server FQDN/IP | `join_server` | string | `""` | FQDN or IP of the RKE2 server to join |
| Join Token | `join_token` | string | `""` | Cluster join token from the RKE2 server |
| Script URL | `script_url` | string | *(installer `v2.1.0`)* | URL of the `rke2_installer.sh` script; the default is the installer release this version was tested with, checked against its `SHA256SUMS`. Can change in an update (`v2.1.0` or later) |
| Airgapped Mode | `offline_mode` | boolean | `false` | Enable air-gapped installation |
| Offline Binary Configuration Secret | `offline_binary_secret` | secret_key | -- | Offline archive secret (shown when offline mode is enabled). Another secret in an update brings a new version's package |
| Registry Authentication Secret | `registry_secret` | secret_key | -- | Registry authentication secret |
| Registry URL | `registry_url` | string | `""` | Private registry URL (e.g. `myregistry.lab:5000`) |
| Upload save package | `upload_package` | boolean | `false` | Upload the offline archive after creation (for `save` task) |
| Upload URL location | `upload_binary_secret` | secret_key | -- | Upload destination secret (shown when upload is enabled) |
| Log Output to hide | `hide_log_output` | list | `["stdout"]` | Log output to suppress: `stdout`, `stderr`, or `both` |
| Debug Logging | `debug` | integer | `1` | 1 shows the installer's full output; 0 shows only the output of a failed step |

### Install Tasks

The `run_arg` input controls which operation the standalone blueprint performs:

| Task | Description |
|---|---|
| `install` | Install RKE2 as a single-node server (untainted). Default task. |
| `install velero` | Install Velero backup into an existing RKE2 cluster. Requires S3 inputs. |
| `install monitoring` | Install kube-prometheus-stack and Fluent Bit. Requires `monitoring_host`. |
| `install push` | Install RKE2 and push all images to a private registry. Requires registry inputs. |
| `uninstall` | Fully uninstall RKE2 from the host (when the deployment is installed only). |
| `save` | Create an offline archive (`rke2-save.tar.gz`) for air-gapped use. |
| `push` | Push images to a private registry. Requires registry inputs. |
| `join` | Join an existing cluster. Requires `join_mode`, `join_server`, and `join_token`. |

In Airgapped Mode the form hides Install Task, and the deployment installs RKE2 from the
offline package (`install`).

TLS SAN goes to the installer with `install`, `install push` and `join` as a
server, and Registry URL with `install`, `install push`, `push` and `join`: the
installer refuses them with the other tasks.

**Joining an existing cluster:** enter the RKE2 version the cluster runs. With a newer one the
installer stops and names the cluster's version. The new node must also use the cluster's CNI.
Join servers so the cluster has one or three of them: uninstalling one of two servers stops
the other one's Kubernetes API, because etcd keeps no quorum with one of two members.

**Velero backups:** on a cluster without Longhorn, Velero copies the volumes' files.

- Volumes that were created with installer `v2.0.0` or older aren't in the backup. `install velero`
  names them. To include one, create the volume again and copy its data.
- Back up by hand from the schedule: `velero backup create <name> --from-schedule daily-full-backup`.
  A plain `velero backup create` leaves out the volumes' files.
- Restored pods stay `Pending` until a node has room for them.

### Standalone Deployment Outputs

After a successful deployment, the following capabilities are exposed:

| Output | Description |
|---|---|
| `rke2_service_running` | RKE2 service running status |
| `rke2_api_url` | RKE2 Kubernetes API server URL |
| `rke2_node_status` | Cluster node status |
| `rke2_join_token` | Cluster join token for adding nodes |
| `rke2_kubeconfig` | Path to the kubeconfig file |
| `offline_package_name` | Name of the offline archive (after `save` task) |
| `offline_package_uploaded` | Whether the offline archive was uploaded |
| `offline_package_url` | URL where the offline archive was uploaded |

### Updating a Standalone Deployment

A standalone deployment runs its Install Task once, at install. An update can
change three inputs: **RKE2 Version**, which upgrades the cluster (see
[Upgrading RKE2](#upgrading-rke2)), **Script URL** and **Offline Binary
Configuration Secret**, for that upgrade. Every other input is locked and an
update never re-runs the task, so an update with no change, or a move to a new
revision of this blueprint, leaves the VM and the cluster as they are. To change
another setting, run a new deployment with the task you need (for example
`install velero` with new Velero settings).

- **Uninstalling** a deployment whose task installed RKE2 (`install`,
  `install push`, `join`) uninstalls RKE2 from the VM. Uninstalling any other
  task deployment (`install velero`, `install monitoring`, `save`, `push`,
  `uninstall`) leaves RKE2, and what the task added, in place.
- **A reinstall or Heal** of `install_app` runs the Install Task again with the
  installer on the VM; for `install`, `install push` and `join` the installer
  finds RKE2 installed with the same settings and changes nothing. The
  `uninstall` task runs only when its deployment is installed, so a reinstall or
  Heal doesn't uninstall RKE2 again. A Heal runs `install_app` only with
  **Force reinstall** ticked: without it, DAP's Heal skips `install_app`, which
  has no status check.
- **Updating a 1.2.0.0 or 1.2.1.0 deployment to 1.3.0.0** changes nothing on
  the VM, and the deployment keeps the Script URL it was installed with, so the
  VM keeps its installer.
- **Updating a 1.3.0.0 deployment to 1.4.0.0** changes nothing on the VM either. A
  deployment that installed or joined RKE2 records the version its node runs.
- **Several deployments on one VM** (an `install` and then `install velero`, for
  example) share `~/rke2_installer.sh`. The newest deployment's installer
  replaces it, and the older deployment's uninstall or reinstall then runs that
  one: on a VM that 1.2.1.0 installed, a 1.3.0.0 deployment brings `v2.1.0`.
- To resize the VM under the cluster, update its **edge-cloudinit-linux**
  deployment with Force ticked (this deployment depends on it); RKE2 comes back
  after the VM restarts.

- **On a cluster** the VM can move to another node: see [On a cluster](#on-a-cluster).

### Standalone Technical Details

The standalone blueprint is composed of several imported YAML files:

| File | Purpose |
|---|---|
| `tech-ops/definitions.yaml` | Node templates (vm_info, env checks, installer) and DSL definitions |
| `tech-ops/inputs.yaml` | All inputs (RKE2 config, Velero, monitoring, environment) |
| `tech-ops/outputs.yaml` | Deployment output capabilities |

**Plugins used:**

- `fabric-plugin` (>=3.4.2.0) -- SSH script execution via Python Fabric

---

## Input Examples

The DAP Orchestrator supports providing inputs as a YAML or JSON file. Below are example input files for common deployment scenarios.

### Multi-Node Examples

#### Single-Node Cluster (YAML)

```yaml
rke2_version: "v1.36.8+rke2r1"
number_of_control_plane: 1
number_of_agent_nodes: 0
edge_os_image_secret: my-os-image-secret
os_type: UBUNTU22.04
cp_1_vm_user_name: edgeuser
cp_1_vm_password: my-vm-password-secret
install_ingress: false
install_servicelb: false
install_local_path_provisioner: false
install_dns_utility: false
control_plane_taint: false
cp_vcpus: 4
cp_memory_size: 8GB
cp_os_disk_size: 100GB
cp_disk_controller: VIRTIO
cp_1_vm_name: rke2-cp-01
cp_1_hostname: rke2cp-01
cp_1_disk_wrapper: /DataStore0
cp_1_vnic_0_segment_name: my-bridge-segment
cp_1_use_dhcp: true
```

#### Single-Node Cluster (JSON)

```json
{
  "rke2_version": "v1.36.8+rke2r1",
  "number_of_control_plane": 1,
  "number_of_agent_nodes": 0,
  "edge_os_image_secret": "my-os-image-secret",
  "os_type": "UBUNTU22.04",
  "cp_1_vm_user_name": "edgeuser",
  "cp_1_vm_password": "my-vm-password-secret",
  "install_ingress": false,
  "install_servicelb": false,
  "install_local_path_provisioner": false,
  "install_dns_utility": false,
  "control_plane_taint": false,
  "cp_vcpus": 4,
  "cp_memory_size": "8GB",
  "cp_os_disk_size": "100GB",
  "cp_disk_controller": "VIRTIO",
  "cp_1_vm_name": "rke2-cp-01",
  "cp_1_hostname": "rke2cp-01",
  "cp_1_disk_wrapper": "/DataStore0",
  "cp_1_vnic_0_segment_name": "my-bridge-segment",
  "cp_1_use_dhcp": true
}
```

#### 3-Node HA Cluster with Agent Nodes (YAML)

```yaml
rke2_version: "v1.36.8+rke2r1"
number_of_control_plane: 3
number_of_agent_nodes: 3
edge_os_image_secret: my-os-image-secret
os_type: UBUNTU22.04
cp_1_vm_user_name: edgeuser
cp_1_vm_password: my-vm-password-secret

# Cluster options
install_ingress: true
install_servicelb: true
install_local_path_provisioner: true
local_path_provisioner_version: "v0.0.32"
install_dns_utility: true
cni_type: canal
control_plane_taint: true
tls_san: "rke2-cluster.lab.local"

# Control plane profile
cp_vcpus: 4
cp_memory_size: 16GB
cp_os_disk_size: 200GB
cp_disk_controller: VIRTIO

# Agent node profile
ag_vcpus: 8
ag_memory_size: 32GB
ag_os_disk_size: 200GB
ag_disk_controller: VIRTIO

# CP1 (base node)
cp_1_vm_name: rke2-cp-01
cp_1_hostname: rke2cp-01
cp_1_disk_wrapper: /DataStore0
cp_1_vnic_0_segment_name: my-bridge-segment
cp_1_use_dhcp: false
cp_1_static_ip: "192.168.1.101/24"
cp_1_use_gateway: true
cp_1_gateway: "192.168.1.1"
cp_1_use_dns: true
cp_1_dns:
  - "8.8.8.8"
  - "8.8.4.4"

# CP2
cp_2_name: rke2-cp-02
cp_2_hostname: rke2cp-02
cp_2_disk_wrapper: /DataStore0
cp_2_vnic_0_segment_name: my-bridge-segment
cp_2_use_dhcp: false
cp_2_static_ip: "192.168.1.102/24"
cp_2_use_gateway: true
cp_2_gateway: "192.168.1.1"
cp_2_use_dns: true
cp_2_dns:
  - "8.8.8.8"
  - "8.8.4.4"

# CP3
cp_3_name: rke2-cp-03
cp_3_hostname: rke2cp-03
cp_3_disk_wrapper: /DataStore0
cp_3_vnic_0_segment_name: my-bridge-segment
cp_3_use_dhcp: false
cp_3_static_ip: "192.168.1.103/24"
cp_3_use_gateway: true
cp_3_gateway: "192.168.1.1"
cp_3_use_dns: true
cp_3_dns:
  - "8.8.8.8"
  - "8.8.4.4"

# AG1
ag_1_name: rke2-ag-01
ag_1_hostname: rke2-ag-01
ag_1_disk_wrapper: /DataStore0
ag_1_vnic_0_segment_name: my-bridge-segment
ag_1_use_dhcp: false
ag_1_static_ip: "192.168.1.111/24"
ag_1_use_gateway: true
ag_1_gateway: "192.168.1.1"
ag_1_use_dns: true
ag_1_dns:
  - "8.8.8.8"

# AG2
ag_2_name: rke2-ag-02
ag_2_hostname: rke2-ag-02
ag_2_disk_wrapper: /DataStore0
ag_2_vnic_0_segment_name: my-bridge-segment
ag_2_use_dhcp: false
ag_2_static_ip: "192.168.1.112/24"
ag_2_use_gateway: true
ag_2_gateway: "192.168.1.1"
ag_2_use_dns: true
ag_2_dns:
  - "8.8.8.8"

# AG3
ag_3_name: rke2-ag-03
ag_3_hostname: rke2-ag-03
ag_3_disk_wrapper: /DataStore0
ag_3_vnic_0_segment_name: my-bridge-segment
ag_3_use_dhcp: false
ag_3_static_ip: "192.168.1.113/24"
ag_3_use_gateway: true
ag_3_gateway: "192.168.1.1"
ag_3_use_dns: true
ag_3_dns:
  - "8.8.8.8"
```

#### Multi-Node with Private Registry (YAML)

```yaml
rke2_version: "v1.36.8+rke2r1"
number_of_control_plane: 1
number_of_agent_nodes: 0
edge_os_image_secret: my-os-image-secret
os_type: UBUNTU22.04
cp_1_vm_user_name: edgeuser
cp_1_vm_password: my-vm-password-secret
install_ingress: false
install_servicelb: false
install_local_path_provisioner: false
install_dns_utility: false
control_plane_taint: false

# Private registry
use_registry: true
registry_secret: my-registry-auth-secret
registry_url: "myregistry.lab:5000"
push_images: true

# Node config
cp_vcpus: 4
cp_memory_size: 8GB
cp_os_disk_size: 100GB
cp_1_vm_name: rke2-cp-01
cp_1_hostname: rke2cp-01
cp_1_disk_wrapper: /DataStore0
cp_1_vnic_0_segment_name: my-bridge-segment
cp_1_use_dhcp: true
```

#### Multi-Node with DAP Infrastructure Registration (YAML)

```yaml
rke2_version: "v1.36.8+rke2r1"
number_of_control_plane: 1
number_of_agent_nodes: 0
edge_os_image_secret: my-os-image-secret
os_type: UBUNTU22.04
cp_1_vm_user_name: edgeuser
cp_1_vm_password: my-vm-password-secret
install_ingress: false
install_servicelb: false
install_local_path_provisioner: false
install_dns_utility: false
control_plane_taint: false

# DAP registration
register_dap_infrastructure: true
dap_endpoint_name: "my-edge-rke2-cluster"

# Node config
cp_vcpus: 4
cp_memory_size: 8GB
cp_os_disk_size: 100GB
cp_1_vm_name: rke2-cp-01
cp_1_hostname: rke2cp-01
cp_1_disk_wrapper: /DataStore0
cp_1_vnic_0_segment_name: my-bridge-segment
cp_1_use_dhcp: true
```

### Standalone Examples

#### Basic Install (YAML)

```yaml
rke2_version: "v1.36.8+rke2r1"
cni_type: canal
run_arg: install
install_ingress: true
install_servicelb: true
install_local_path_provisioner: true
install_dns_utility: true
debug: 1
```

#### Basic Install (JSON)

```json
{
  "rke2_version": "v1.36.8+rke2r1",
  "cni_type": "canal",
  "run_arg": "install",
  "install_ingress": true,
  "install_servicelb": true,
  "install_local_path_provisioner": true,
  "install_dns_utility": true,
  "debug": 1
}
```

#### Install with Velero Backup (YAML)

```yaml
rke2_version: "v1.36.8+rke2r1"
cni_type: canal
run_arg: "install velero"
install_ingress: true
install_servicelb: true
install_local_path_provisioner: true
install_dns_utility: true

# Velero S3 configuration
velero_version: "v1.18.4"
velero_aws_plugin_version: "v1.14.4"
velero_s3_url: "https://s3.example.com:8333"
velero_s3_access_key: "my-access-key"
velero_s3_secret_key: "my-secret-key"
velero_bucket: "velero"
velero_backup_namespaces: "default,my-app"
velero_backup_schedule: "0 2 * * *"
velero_backup_ttl: "720h"
```

#### Install with Monitoring Stack (YAML)

```yaml
rke2_version: "v1.36.8+rke2r1"
cni_type: canal
run_arg: "install monitoring"
install_ingress: true
install_servicelb: true
install_local_path_provisioner: true
install_dns_utility: true

# Monitoring configuration
monitoring_host: "192.168.1.50"
monitoring_loki_port: 3100
monitoring_prometheus_port: 9090
cluster_name: "edge-prod-01"
```

#### Join as Agent Node (YAML)

```yaml
run_arg: join
join_mode: agent
join_server: "192.168.1.101"
join_token: "K10abc123::server:xyz789"
```

#### Join as Additional Server Node (YAML)

```yaml
run_arg: join
join_mode: server
join_server: "192.168.1.101"
join_token: "K10abc123::server:xyz789"
tls_san: "rke2-cluster.lab.local"
control_plane_taint: true
```

#### Air-Gapped Install (YAML)

```yaml
rke2_version: "v1.36.8+rke2r1"
cni_type: canal
run_arg: install
offline_mode: true
offline_binary_secret: my-offline-archive-secret
install_ingress: true
install_servicelb: true
install_local_path_provisioner: true
install_dns_utility: true
```

#### Create Offline Archive (YAML)

```yaml
run_arg: save
upload_package: true
upload_binary_secret: my-upload-destination-secret
```

---

## References

| Resource | URL |
|---|---|
| RKE2 -- Rancher's Next-Generation Kubernetes Distribution | [https://docs.rke2.io](https://docs.rke2.io) |
| rke2_installer.sh -- RKE2 Installer Script | [https://github.com/Chubtoad5/rke2-installer](https://github.com/Chubtoad5/rke2-installer) |
| Python Fabric -- SSH Remote Execution | [https://www.fabfile.org](https://www.fabfile.org) |
| Dell Technologies | [https://www.dell.com](https://www.dell.com) |
| Dell NativeEdge Documentation | [https://www.dell.com/support/home/en-us/product-support/product/dell-nativeedge/overview](https://www.dell.com/support/home/en-us/product-support/product/dell-nativeedge/overview) |
| Velero -- Kubernetes Backup and Restore | [https://velero.io](https://velero.io) |
| Prometheus -- Monitoring and Alerting | [https://prometheus.io](https://prometheus.io) |
| Grafana -- Observability Dashboards | [https://grafana.com/oss/grafana](https://grafana.com/oss/grafana) |
| Grafana Loki -- Log Aggregation | [https://grafana.com/oss/loki](https://grafana.com/oss/loki) |
| Fluent Bit -- Log Processor and Forwarder | [https://fluentbit.io](https://fluentbit.io) |
| kube-prometheus-stack -- Helm Chart | [https://github.com/prometheus-community/helm-charts/tree/main/charts/kube-prometheus-stack](https://github.com/prometheus-community/helm-charts/tree/main/charts/kube-prometheus-stack) |
| Helm -- Kubernetes Package Manager | [https://helm.sh](https://helm.sh) |
| Rancher Local Path Provisioner | [https://github.com/rancher/local-path-provisioner](https://github.com/rancher/local-path-provisioner) |
| Kubernetes CIS Benchmark | [https://www.cisecurity.org/benchmark/kubernetes](https://www.cisecurity.org/benchmark/kubernetes) |
