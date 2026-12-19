#!/bin/sh
# update for install_app (CP1) and install_cp (CP2-3), multi-node: before a
# cluster with the ingress turned off goes from RKE2 1.35 or older to 1.36 or
# later, adds rke2-traefik to the 'disable:' list in this server's config.yaml.
#
# From 1.36 RKE2's built-in ingress is Traefik. A config that disables only
# rke2-ingress-nginx (what an install before 1.36 wrote) would start Traefik
# on ports 80 and 443 after the upgrade. rke2-installer v2.1.0 adds the line on
# a single server itself, and with more servers stops and asks for it on each
# one: this does that on every server, before cluster_upgrade runs the upgrade
# on CP1. No restart is needed; the upgrade's restart of each server applies it.
# The update logic (update_checks.py) runs this only when the step crosses 1.36
# with the ingress off and more than one control plane.
set -u
rm -f "$(dirname "$0")/env-$(basename "$0")"

log() { ctx logger info "$1"; }
fail() { ctx logger error "$1"; exit 1; }
# A refused update changes nothing. update_checks says why, and this node's check_drift
# recorded it in update_refused: DAP runs every node's update step even when update_checks fails.
if [ "$(ctx workflow-id 2>/dev/null)" = update ]; then
    refused=$(ctx instance runtime-properties update_refused 2>/dev/null) || refused=""
    [ "$refused" != None ] || refused=""
    [ -z "$refused" ] || fail "This update is refused, so this step changes nothing (update_checks says why): ${refused}"
fi

# RKE2_CONFIG_FILE is for the tests; the blueprint never sets it.
cfg=${RKE2_CONFIG_FILE:-/etc/rancher/rke2/config.yaml}
sudo test -f "$cfg" || fail "${cfg} is missing on this server. Nothing was changed."
if sudo grep -qE '^[[:space:]]*-[[:space:]]*rke2-traefik[[:space:]]*$' "$cfg"; then
    log "${cfg} already disables rke2-traefik."
    exit 0
fi
if ! sudo grep -qE '^[[:space:]]*-[[:space:]]*rke2-ingress-nginx[[:space:]]*$' "$cfg"; then
    log "${cfg} doesn't turn the ingress off: nothing to add."
    exit 0
fi
tmp=$(mktemp) || fail "No temporary file. Nothing was changed."
sudo awk '{ print } /^[[:space:]]*-[[:space:]]*rke2-ingress-nginx[[:space:]]*$/ && !done { sub(/-.*/, "- rke2-traefik"); print; done=1 }' "$cfg" > "$tmp"
if [ $(( $(wc -l < "$tmp") - $(sudo wc -l < "$cfg") )) -ne 1 ]; then
    rm -f "$tmp"
    fail "Couldn't add rke2-traefik to the 'disable:' list in ${cfg}. Nothing was changed."
fi
sudo cp -p "$cfg" "${cfg}.pre-traefik" && sudo sh -c "cat '$tmp' > '$cfg'" \
    || { rm -f "$tmp"; fail "Couldn't write ${cfg}."; }
rm -f "$tmp"
log "Added rke2-traefik to the 'disable:' list in ${cfg} (the old file is ${cfg}.pre-traefik): the ingress stays off on 1.36."
