"""Pre-flight delete authorisation helpers for guest deletion tools.

``delete_vm`` and ``delete_container`` stop a running guest before calling
Proxmox's delete endpoint when ``force=True``. Because stopping requires
``VM.PowerMgmt`` while deleting requires ``VM.Allocate`` on ``/vms/{vmid}``
(for both QEMU VMs and LXC containers), a caller holding ``VM.PowerMgmt``
without ``VM.Allocate`` would otherwise force-stop the guest and then fail the
delete with ``403 Forbidden``.

These helpers query ``GET /api2/json/access/permissions?path=/vms/{vmid}`` so
Proxmox computes the caller's exact effective privileges on the target path
(accounting for inheritance, ``propagate=0``, resource pools, ``NoAccess``, and
API token privilege separation). If the probe fails or returns an unexpected
shape, ``None`` is returned so callers fall through rather than turning an
indeterminate probe into a false refusal.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

logger = logging.getLogger(__name__)

# In Proxmox VE, both QEMU VMs and LXC containers require VM.Allocate on
# /vms/{vmid} to be destroyed (PVE::API2::Qemu::destroy_vm and
# PVE::API2::LXC::destroy_vm).
_GUEST_DELETE_PRIVILEGE = "VM.Allocate"


def _permissions_grant(proxmox: Any, path: str, privilege: str) -> Optional[bool]:
    """Return True/False if the caller holds ``privilege`` on ``path``.

    Proxmox's ``GET /access/permissions?path=<path>`` returns
    ``{path: {privilege: 0|1, ...}}`` containing only granted privileges, where
    ``0``/``1`` is the propagation flag (not allow/deny). A key with value ``0``
    (e.g. non-propagating or resource-pool-derived ACLs) is therefore granted.

    Returns ``None`` when the effective-permissions probe could not be
    completed (unsupported endpoint, transport error, malformed response).
    ``None`` means "unknown" and must never be treated as a denial.
    """
    try:
        # proxmoxer resolves arbitrary attribute paths lazily, so the
        # effective-permissions endpoint is reached as
        #   proxmox.access.permissions.get(path=path)
        perms = proxmox.access.permissions.get(path=path)
    except Exception as exc:  # noqa: BLE001 - probe must never break the op
        logger.debug(
            "Effective-permissions probe failed (%s); proceeding without pre-authorisation",
            exc,
        )
        return None

    if not isinstance(perms, dict):
        return None

    path_perms = perms.get(path)
    if not isinstance(path_perms, dict):
        return None

    granted = path_perms.get(privilege)
    return granted is not None and granted is not False


def _can_delete_guest(
    proxmox: Any,
    vmid: str | int,
) -> Optional[bool]:
    """Pre-authorise a QEMU VM or LXC container deletion without changing state.

    Returns ``True`` (permitted), ``False`` (definitely not permitted), or
    ``None`` (unknown -- probe failed or returned an unexpected shape).
    """
    return _permissions_grant(proxmox, f"/vms/{vmid}", _GUEST_DELETE_PRIVILEGE)
