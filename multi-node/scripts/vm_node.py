"""Finds the Endpoint the VM runs on now, just before a step connects to it.

Runs on the orchestrator (no SSH) as precreate, preupdate and prestop of every
node whose operations connect to the VM. On a DDPC cluster the VM can move to
another node at any time, and the proxy_target_id capability of its deployment
holds the node it was installed on, or had at its last update.

The compute service knows where the VM runs (the same lookup the edge-plugin
uses). If that can't be read, the capability is used, with a warning. Never
fails: a wrong node shows as a connection error in the step that follows.

Sets the runtime property proxy_target_id, which proxy_settings reads.
"""
import os
import time

import requests

from dell import ctx
from dell.state import ctx_parameters as inputs

INVENTORY_URL = os.getenv("INVENTORY_URL", "http://hzp-inventory-svc:80")
GATEWAY = os.getenv("EO_URL", "internal-ingress-gateway.istio-system.svc.cluster.local")
VMS_URL = "http://{0}/compute/api/v2/vms?search=extra.ece_ref_name:{1}"
TIMEOUT = 30
ATTEMPTS = 3
RETRY_SECONDS = 5


def get_results(url):
    """The result list of a GET, with retries. Raises when it can't be read."""
    for attempt in range(1, ATTEMPTS + 1):
        try:
            response = requests.get(url, timeout=TIMEOUT)
            response.raise_for_status()
            body = response.json()
            return (body.get("results") or []) if isinstance(body, dict) else (body or [])
        except (requests.RequestException, ValueError) as err:
            if attempt == ATTEMPTS:
                raise
            ctx.logger.info(f"Request failed ({err}), trying again")
            time.sleep(RETRY_SECONDS)


def current_service_tag(vm_ref):
    """The service tag of the Endpoint the VM runs on now."""
    vms = [vm for vm in get_results(VMS_URL.format(GATEWAY, vm_ref))
           if (vm.get("extra") or {}).get("ece_ref_name") == vm_ref]
    # More than one record only while a VM is being replaced: prefer the running one.
    vms.sort(key=lambda vm: vm.get("state") != "running")
    tag = (vms[0]["extra"].get("parent_id") or vms[0].get("service_tag")) if vms else None
    if not tag:
        raise ValueError(f"no node recorded for VM '{vm_ref}'")
    return tag


def endpoint_id(service_tag):
    """The inventory ID of an Endpoint, from its service tag."""
    found = get_results(f"{INVENTORY_URL.rstrip('/')}/api/v2/endpoints?"
                        f"search=external_id={service_tag}&only=id")
    if not found or not found[0].get("id"):
        raise ValueError(f"no Endpoint with service tag '{service_tag}' in the inventory")
    return found[0]["id"]


def main():
    stored = inputs.get("stored_target_id") or ""
    try:
        tag = current_service_tag(inputs.get("vm_ref") or "")
        target_id = endpoint_id(tag)
        ctx.logger.info(f"The VM runs on {tag}"
                        + (" (it has moved since its deployment was installed or updated)"
                           if stored and stored != target_id else ""))
    except Exception as err:
        ctx.logger.warning(f"Could not look up the node the VM runs on ({err}). Using the one stored on its "
                           "deployment. If the VM has moved, it can't be reached.")
        target_id = stored
    ctx.instance.runtime_properties["proxy_target_id"] = target_id
    ctx.instance.update()


if __name__ == "__main__":
    main()
