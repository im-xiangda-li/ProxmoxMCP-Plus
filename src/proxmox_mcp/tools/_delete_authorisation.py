"""
Upstream fix proposal for im-xiangda-li/ProxmoxMCP-Plus#232

delete_vm / delete_container currently stop the guest BEFORE attempting the
delete. The stop is gated by VM.PowerMgmt and the delete by VM.Allocate --
two different privileges -- so a caller that holds the first but not the
second stops the guest and then fails the delete, with NO rollback. The tool
reports failure while the guest has already been force-stopped.

Fix: probe delete-authorisation (VM.Allocate / Container.Allocate on the
target path) BEFORE touching power state, and fail fast with a clear
"no permission to delete" error. The guest's power state is only changed once
the delete is known to be permitted.

Implementation notes:
  * Proxmox exposes the caller's effective privileges via
    GET /api2/json/access/permissions. The response maps a path to a map of
    privilege -> 1. We look up the target path ("/vms/<vmid>" for QEMU,
    "/lxc/<vmid>" for LXC) and check for the Allocate privilege.
  * We deliberately use the TARGET path rather than "/" so the check
    mirrors what the delete itself will be evaluated against.
  * If the permissions probe itself fails for any reason we do NOT hard-fail:
    we fall through to the existing behaviour and let the delete attempt be
    the authority. A probe failure must not turn a permitted delete into a
    refusal; it only means we cannot pre-authorise.
  * The existing stop-then-delete flow is preserved for callers that DO hold
    the privilege, so this is strictly a fail-fast improvement.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

# Privilege required to delete a guest, per Proxmox's permission model.
#   QEMU: VM.Allocate   (Container.Allocate is the LXC equivalent)
#   LXC : Container.Allocate
_VM_DELETE_PRIVILEGE = "VM.Allocate"
_CONTAINER_DELETE_PRIVILEGE = "Container.Allocate"


def _permissions_grant(proxmox: Any, path: str, privilege: str) -> Optional[bool]:
    """Return True/False if the caller holds ``privilege`` on ``path``.

    Returns ``None`` when the effective-permissions probe could not be
    completed (unsupported endpoint, transport error, malformed response).
    ``None`` means "unknown" and must never be treated as a denial.
    """
    try:
        # proxmoxer resolves arbitrary attribute paths lazily, so the
        # effective-permissions endpoint is reached as
        #   proxmox.access.permissions.get()
        # (an attribute chain -- NOT a call to access()).
        perms = proxmox.access.permissions.get()
    except Exception as exc:  # noqa: BLE001 - probe must never break the op
        logger.debug("Effective-permissions probe failed (%s); proceeding without pre-authorisation", exc)
        return None

    if not isinstance(perms, dict):
        return None

    # Proxmox keys the map by path. Some deployments return the path with a
    # trailing slash, so try both.
    node_perms: Dict[str, Any] = {}
    for candidate in (path, path + "/"):
        value = perms.get(candidate)
        if isinstance(value, dict):
            node_perms = value
            break
    else:
        # Fall back to the closest enclosing path we were granted, e.g.
        # "/vms/119" -> "/vms" -> "/". Proxmox returns privileges for the
        # deepest granted path plus its ancestors.
        for candidate in ("/", path.rsplit("/", 1)[0] + "/" if "/" in path else "/"):
            value = perms.get(candidate)
            if isinstance(value, dict):
                node_perms = value
                break

    if not node_perms:
        return None

    granted = node_perms.get(privilege)
    if granted is None:
        return False
    try:
        return bool(int(granted))
    except (TypeError, ValueError):
        return bool(granted)


def _can_delete_guest(
    proxmox: Any,
    kind: str,
    vmid: str,
) -> Optional[bool]:
    """Pre-authorise a guest deletion without changing any state.

    ``kind`` is ``"qemu"`` or ``"lxc"``. Returns True (permitted), False
    (definitely not permitted) or None (unknown -- probe failed).
    """
    if kind == "lxc":
        privilege = _CONTAINER_DELETE_PRIVILEGE
        path = f"/lxc/{vmid}"
    else:
        privilege = _VM_DELETE_PRIVILEGE
        path = f"/vms/{vmid}"
    return _permissions_grant(proxmox, path, privilege)
