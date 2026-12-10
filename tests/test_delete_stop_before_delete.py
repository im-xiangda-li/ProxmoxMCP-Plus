"""Regression tests for im-xiangda-li/ProxmoxMCP-Plus#232.

``delete_vm`` / ``delete_container`` must not stop a running guest when the
delete itself would be refused. Stopping is gated by ``VM.PowerMgmt`` and
deleting (both QEMU VMs and LXC containers) is gated by ``VM.Allocate`` on
``/vms/{vmid}``. Before the fix, ``force=True`` stopped the guest first and
then failed the delete, leaving a force-stopped guest behind while reporting
failure.
"""

from __future__ import annotations

import json
from unittest.mock import Mock, patch

import pytest

from proxmox_mcp.tools._delete_authorisation import (
    _can_delete_guest,
    _permissions_grant,
)
from proxmox_mcp.tools.containers import ContainerTools
from proxmox_mcp.tools.vm import VMTools


def _api(perms, running=True):
    """Build a Mock Proxmox API client shaped like the existing unit fixtures.

    ``perms`` is the effective-permissions response returned by
    ``api.access.permissions.get(path=...)``; passing an Exception instance
    makes the probe raise (simulating an unreachable permissions endpoint).
    """
    api = Mock()
    status = "running" if running else "stopped"
    vm = api.nodes.return_value.qemu.return_value
    vm.status.current.get.return_value = {"status": status, "name": "thor"}
    vm.delete.return_value = "UPID:pve1:qmdestroy"
    ct = api.nodes.return_value.lxc.return_value
    ct.status.current.get.return_value = {"status": status, "name": "Aqua2"}
    ct.delete.return_value = "UPID:pve1:vzdestroy"
    api.nodes.return_value.tasks.return_value.status.get.return_value = {
        "status": "stopped",
        "exitstatus": "OK",
    }
    api.nodes.return_value.tasks.return_value.log.get.return_value = []
    if isinstance(perms, Exception):
        api.access.permissions.get.side_effect = perms
    else:
        api.access.permissions.get.return_value = perms
    return api


# --------------------------------------------------------------------------
# Unit: the effective-permissions probe
# --------------------------------------------------------------------------


def test_permissions_grant_detects_propagated_privilege():
    api = _api({"/vms/119": {"VM.Allocate": 1, "VM.PowerMgmt": 1}})
    assert _permissions_grant(api, "/vms/119", "VM.Allocate") is True
    api.access.permissions.get.assert_called_once_with(path="/vms/119")


def test_permissions_grant_accepts_non_propagating_zero_flag():
    """Proxmox uses 0 for propagate=0 and resource-pool-derived grants."""
    api = _api({"/vms/119": {"VM.Allocate": 0, "VM.PowerMgmt": 1}})
    assert _permissions_grant(api, "/vms/119", "VM.Allocate") is True
    api.access.permissions.get.assert_called_once_with(path="/vms/119")


def test_permissions_grant_detects_missing_privilege():
    api = _api({"/vms/119": {"VM.PowerMgmt": 1}})
    assert _permissions_grant(api, "/vms/119", "VM.Allocate") is False


def test_permissions_grant_denies_empty_privilege_map_for_target_path():
    """When Proxmox explicitly returns an empty dict for the target path, no privilege is held."""
    api = _api({"/vms/119": {}})
    assert _permissions_grant(api, "/vms/119", "VM.Allocate") is False


def test_permissions_grant_denies_explicit_none_or_false():
    api_none = _api({"/vms/119": {"VM.Allocate": None}})
    assert _permissions_grant(api_none, "/vms/119", "VM.Allocate") is False
    api_false = _api({"/vms/119": {"VM.Allocate": False}})
    assert _permissions_grant(api_false, "/vms/119", "VM.Allocate") is False


def test_permissions_grant_returns_none_on_probe_failure():
    api = _api(RuntimeError("permissions endpoint unavailable"))
    assert _permissions_grant(api, "/vms/119", "VM.Allocate") is None


def test_permissions_grant_returns_none_on_non_dict_or_missing_path():
    assert _permissions_grant(_api(None), "/vms/119", "VM.Allocate") is None
    assert _permissions_grant(_api(["unexpected"]), "/vms/119", "VM.Allocate") is None
    assert _permissions_grant(_api({}), "/vms/119", "VM.Allocate") is None
    assert _permissions_grant(_api({"/vms/119": None}), "/vms/119", "VM.Allocate") is None


def test_can_delete_guest_checks_vm_allocate_on_vms_path_for_str_and_int():
    api_granted = _api({"/vms/105": {"VM.Allocate": 0}})
    assert _can_delete_guest(api_granted, 105) is True
    api_granted.access.permissions.get.assert_called_once_with(path="/vms/105")

    api_denied = _api({"/vms/119": {"VM.PowerMgmt": 1}})
    assert _can_delete_guest(api_denied, "119") is False
    api_denied.access.permissions.get.assert_called_once_with(path="/vms/119")


# --------------------------------------------------------------------------
# Regression: the stop must not happen when the delete is denied
# --------------------------------------------------------------------------


def test_delete_vm_does_not_stop_guest_when_delete_is_denied():
    """The incident shape: caller holds VM.PowerMgmt but not VM.Allocate."""
    api = _api({"/vms/100": {"VM.PowerMgmt": 1}})
    vm = api.nodes.return_value.qemu.return_value
    tools = VMTools(api)
    with (
        patch.object(tools, "_wait_for_task", return_value=None),
        patch.object(tools, "_wait_for_guest_stopped", return_value=None),
        patch("proxmox_mcp.tools.base.time.sleep"),
    ):
        with pytest.raises(ValueError) as exc:
            tools.delete_vm("pve1", "100", force=True)

    assert "No permission to delete VM 100" in str(exc.value)
    assert "VM.Allocate" in str(exc.value)
    assert "/vms/100" in str(exc.value)
    api.access.permissions.get.assert_called_once_with(path="/vms/100")
    vm.status.stop.post.assert_not_called()
    vm.delete.assert_not_called()


def test_delete_vm_still_stops_when_delete_is_permitted_including_non_propagating():
    api = _api({"/vms/100": {"VM.PowerMgmt": 1, "VM.Allocate": 0}})
    vm = api.nodes.return_value.qemu.return_value
    vm.status.current.get.side_effect = [
        {"status": "running", "name": "thor"},
        {"status": "stopped", "name": "thor"},
    ]

    with patch("proxmox_mcp.tools.base.time.sleep"):
        VMTools(api).delete_vm("pve1", "100", force=True)

    api.access.permissions.get.assert_called_once_with(path="/vms/100")
    vm.status.stop.post.assert_called_once()
    vm.delete.assert_called_once()


def test_delete_vm_probe_failure_falls_through_to_previous_behaviour():
    """A probe failure must not turn a permitted delete into a refusal."""
    api = _api(RuntimeError("permissions endpoint unavailable"))
    vm = api.nodes.return_value.qemu.return_value
    vm.status.current.get.side_effect = [
        {"status": "running", "name": "thor"},
        {"status": "stopped", "name": "thor"},
    ]

    with patch("proxmox_mcp.tools.base.time.sleep"):
        VMTools(api).delete_vm("pve1", "100", force=True)

    vm.status.stop.post.assert_called_once()
    vm.delete.assert_called_once()


def test_delete_vm_already_stopped_is_unchanged():
    """A stopped guest never triggers the stop path or permission pre-flight."""
    api = _api({"/vms/100": {"VM.PowerMgmt": 1}}, running=False)

    VMTools(api).delete_vm("pve1", "100")

    api.access.permissions.get.assert_not_called()
    api.nodes.return_value.qemu.return_value.status.stop.post.assert_not_called()
    api.nodes.return_value.qemu.return_value.delete.assert_called_once()


def test_delete_container_does_not_stop_when_delete_is_denied():
    api = _api({"/vms/101": {"VM.PowerMgmt": 1}})
    ct = api.nodes.return_value.lxc.return_value
    tools = ContainerTools(api)
    with (
        patch.object(tools, "_resolve_targets", return_value=[("pve1", 101, "Aqua2")]),
        patch.object(tools, "_wait_for_task", return_value=None),
        patch.object(tools, "_wait_for_guest_stopped", return_value=None),
        patch("proxmox_mcp.tools.base.time.sleep"),
    ):
        result = json.loads(tools.delete_container("101", force=True, format_style="json")[0].text)

    api.access.permissions.get.assert_called_once_with(path="/vms/101")
    ct.status.stop.post.assert_not_called()
    ct.delete.assert_not_called()
    assert result[0]["ok"] is False
    assert "No permission to delete container 101" in result[0]["error"]
    assert "VM.Allocate" in result[0]["error"]
    assert "/vms/101" in result[0]["error"]


def test_delete_container_still_stops_when_delete_is_permitted():
    api = _api({"/vms/101": {"VM.PowerMgmt": 1, "VM.Allocate": 1}})
    ct = api.nodes.return_value.lxc.return_value
    ct.status.current.get.side_effect = [
        {"status": "running", "name": "Aqua2"},
        {"status": "stopped", "name": "Aqua2"},
    ]
    tools = ContainerTools(api)
    with (
        patch.object(tools, "_resolve_targets", return_value=[("pve1", 101, "Aqua2")]),
        patch("proxmox_mcp.tools.base.time.sleep"),
    ):
        result = json.loads(tools.delete_container("101", force=True, format_style="json")[0].text)

    api.access.permissions.get.assert_called_once_with(path="/vms/101")
    ct.status.stop.post.assert_called_once()
    ct.delete.assert_called_once()
    assert result[0]["ok"] is True


def test_delete_container_probe_failure_falls_through_to_previous_behaviour():
    api = _api(RuntimeError("permissions endpoint unavailable"))
    ct = api.nodes.return_value.lxc.return_value
    ct.status.current.get.side_effect = [
        {"status": "running", "name": "Aqua2"},
        {"status": "stopped", "name": "Aqua2"},
    ]
    tools = ContainerTools(api)
    with (
        patch.object(tools, "_resolve_targets", return_value=[("pve1", 101, "Aqua2")]),
        patch("proxmox_mcp.tools.base.time.sleep"),
    ):
        result = json.loads(tools.delete_container("101", force=True, format_style="json")[0].text)

    ct.status.stop.post.assert_called_once()
    ct.delete.assert_called_once()
    assert result[0]["ok"] is True
