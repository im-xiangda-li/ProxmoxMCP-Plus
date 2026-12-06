"""Regression tests for im-xiangda-li/ProxmoxMCP-Plus#232.

delete_vm / delete_container must not stop the guest when the delete itself
would be refused. The stop is gated by VM.PowerMgmt and the delete by
VM.Allocate / Container.Allocate -- two different privileges. Before the fix
the tool stopped first and then failed the delete, leaving a force-stopped
guest behind while reporting failure.

These tests assert the ordering invariant directly: when the effective
permissions show the caller cannot delete, ``status.stop.post()`` is never
called.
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
    """A Mock api shaped like upstream's own fixtures.

    ``perms`` is the effective-permissions map returned by
    ``api.access.permissions.get()``; a bare Exception instance makes the
    probe raise (simulating an unreachable permissions endpoint).
    """
    api = Mock()
    status = 'running' if running else 'stopped'
    vm = api.nodes.return_value.qemu.return_value
    vm.status.current.get.return_value = {'status': status, 'name': 'thor'}
    vm.delete.return_value = 'UPID:pve1:qmdestroy'
    ct = api.nodes.return_value.lxc.return_value
    ct.status.current.get.return_value = {'status': status, 'name': 'Aqua2'}
    ct.delete.return_value = 'UPID:pve1:vzdestroy'
    api.nodes.return_value.tasks.return_value.status.get.return_value = {
        'status': 'stopped', 'exitstatus': 'OK'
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

def test_permissions_grant_detects_granted_privilege():
    api = _api({'/vms/119': {'VM.Allocate': 1, 'VM.PowerMgmt': 1}})
    assert _permissions_grant(api, '/vms/119', 'VM.Allocate') is True


def test_permissions_grant_detects_missing_privilege():
    api = _api({'/vms/119': {'VM.PowerMgmt': 1}})
    assert _permissions_grant(api, '/vms/119', 'VM.Allocate') is False


def test_permissions_grant_returns_none_on_probe_failure():
    api = _api(RuntimeError('permissions endpoint unavailable'))
    assert _permissions_grant(api, '/vms/119', 'VM.Allocate') is None


def test_permissions_grant_returns_none_on_empty_map():
    api = _api({})
    assert _permissions_grant(api, '/vms/119', 'VM.Allocate') is None


def test_can_delete_guest_uses_container_allocate_for_lxc():
    api = _api({'/lxc/105': {'VM.Allocate': 1}})
    assert _can_delete_guest(api, 'lxc', 105) is False


def test_can_delete_guest_uses_vm_allocate_for_qemu():
    api = _api({'/vms/119': {'Container.Allocate': 1}})
    assert _can_delete_guest(api, 'qemu', 119) is False


# --------------------------------------------------------------------------
# Regression: the stop must not happen when the delete is denied
# --------------------------------------------------------------------------

def test_delete_vm_does_not_stop_guest_when_delete_is_denied():
    """The incident shape: caller holds VM.PowerMgmt but not VM.Allocate."""
    api = _api({'/vms/100': {'VM.PowerMgmt': 1}})
    vm = api.nodes.return_value.qemu.return_value
    tools = VMTools(api)
    # Stub the wait helpers so that if the unfixed code reaches the stop path
    # the test fails on the ASSERTION (the stop call) rather than hanging.
    with patch.object(tools, '_wait_for_task', return_value=None), \
         patch.object(tools, '_wait_for_guest_stopped', return_value=None), \
         patch('proxmox_mcp.tools.base.time.sleep'):
        with pytest.raises(Exception) as exc:
            tools.delete_vm('pve1', '100', force=True)

    assert 'No permission to delete' in str(exc.value)
    vm.status.stop.post.assert_not_called()
    vm.delete.assert_not_called()


def test_delete_vm_still_stops_when_delete_is_permitted():
    api = _api({'/vms/100': {'VM.PowerMgmt': 1, 'VM.Allocate': 1}})
    # The guest reports running once, then stopped -- the wait loop must
    # observe the transition or it polls forever.
    vm = api.nodes.return_value.qemu.return_value
    vm.status.current.get.side_effect = [
        {'status': 'running', 'name': 'thor'},
        {'status': 'stopped', 'name': 'thor'},
    ]

    with patch('proxmox_mcp.tools.base.time.sleep'):
        VMTools(api).delete_vm('pve1', '100', force=True)

    vm.status.stop.post.assert_called_once()
    vm.delete.assert_called_once()


def test_delete_vm_probe_failure_falls_through_to_previous_behaviour():
    """A probe failure must not turn a permitted delete into a refusal."""
    api = _api(RuntimeError('permissions endpoint unavailable'))
    vm = api.nodes.return_value.qemu.return_value
    vm.status.current.get.side_effect = [
        {'status': 'running', 'name': 'thor'},
        {'status': 'stopped', 'name': 'thor'},
    ]

    with patch('proxmox_mcp.tools.base.time.sleep'):
        VMTools(api).delete_vm('pve1', '100', force=True)

    vm.status.stop.post.assert_called_once()
    vm.delete.assert_called_once()


def test_delete_vm_already_stopped_is_unchanged():
    """A stopped guest never triggers the stop path at all."""
    api = _api({'/vms/100': {'VM.PowerMgmt': 1}}, running=False)

    VMTools(api).delete_vm('pve1', '100')

    api.nodes.return_value.qemu.return_value.status.stop.post.assert_not_called()
    api.nodes.return_value.qemu.return_value.delete.assert_called_once()


def test_delete_container_does_not_stop_when_delete_is_denied():
    api = _api({'/lxc/101': {'VM.PowerMgmt': 1}})
    ct = api.nodes.return_value.lxc.return_value
    # If the unfixed code reaches the stop path it would poll for the guest
    # to go down; stub the wait helpers so the test fails on the ASSERTION
    # (the stop call) instead of hanging.
    tools = ContainerTools(api)
    with patch.object(tools, '_resolve_targets', return_value=[('pve1', 101, 'Aqua2')]), \
         patch.object(tools, '_wait_for_task', return_value=None), \
         patch.object(tools, '_wait_for_guest_stopped', return_value=None), \
         patch('proxmox_mcp.tools.base.time.sleep'):
        result = json.loads(tools.delete_container('101', force=True, format_style='json')[0].text)

    ct.status.stop.post.assert_not_called()
    ct.delete.assert_not_called()
    assert result[0]['ok'] is False
    assert 'No permission to delete' in result[0]['error']


def test_delete_container_still_stops_when_delete_is_permitted():
    api = _api({'/lxc/101': {'VM.PowerMgmt': 1, 'Container.Allocate': 1}})
    ct = api.nodes.return_value.lxc.return_value
    ct.status.current.get.side_effect = [
        {'status': 'running', 'name': 'Aqua2'},
        {'status': 'stopped', 'name': 'Aqua2'},
    ]
    tools = ContainerTools(api)
    with patch.object(tools, '_resolve_targets', return_value=[('pve1', 101, 'Aqua2')]), \
         patch('proxmox_mcp.tools.base.time.sleep'):
        result = json.loads(tools.delete_container('101', force=True, format_style='json')[0].text)

    ct.status.stop.post.assert_called_once()
    ct.delete.assert_called_once()
    assert result[0]['ok'] is True
