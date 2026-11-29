"""``update_vm_resources``: partial config updates, hotplug warnings, disk resize."""

from unittest.mock import Mock

import pytest

from proxmox_mcp.tools.vm import VMTools


@pytest.fixture
def api():
    api = Mock()
    vm = api.nodes.return_value.qemu.return_value
    vm.status.current.get.return_value = {'status': 'stopped', 'name': 'test-vm'}
    vm.config.get.return_value = {'name': 'test-vm', 'hotplug': 'disk,network'}
    return api


def _text(result):
    return '\n'.join(c.text for c in result)


def test_requires_at_least_one_resource(api):
    with pytest.raises(ValueError, match='At least one of'):
        VMTools(api).update_vm_resources('pve1', '100')


def test_sends_only_the_requested_config_fields(api):
    VMTools(api).update_vm_resources('pve1', '100', cores=8)
    api.nodes.return_value.qemu.return_value.config.put.assert_called_once_with(cores=8)


def test_memory_is_sent_as_mib(api):
    VMTools(api).update_vm_resources('pve1', '100', memory=4096)
    api.nodes.return_value.qemu.return_value.config.put.assert_called_once_with(memory='4096')


def test_balloon_zero_disables_the_driver(api):
    result = VMTools(api).update_vm_resources('pve1', '100', balloon=0)
    api.nodes.return_value.qemu.return_value.config.put.assert_called_once_with(balloon=0)
    assert 'balloon=disabled' in _text(result)


def test_running_vm_without_cpu_hotplug_warns_about_restart(api):
    vm = api.nodes.return_value.qemu.return_value
    vm.status.current.get.return_value = {'status': 'running', 'name': 'test-vm'}
    result = VMTools(api).update_vm_resources('pve1', '100', cores=8)
    assert 'hotplug does not include cpu' in _text(result)
    assert 'shutdown/start' in _text(result)


def test_running_vm_with_hotplug_does_not_warn_about_restart(api):
    vm = api.nodes.return_value.qemu.return_value
    vm.status.current.get.return_value = {'status': 'running', 'name': 'test-vm'}
    vm.config.get.return_value = {'name': 'test-vm', 'hotplug': 'cpu,memory,disk'}
    result = VMTools(api).update_vm_resources('pve1', '100', cores=8, memory=4096)
    assert 'hotplug does not include' not in _text(result)
    assert 'hotplug is enabled' in _text(result)


def test_disk_resize_is_additive_and_warns_about_the_guest_filesystem(api):
    result = VMTools(api).update_vm_resources('pve1', '100', disk_gb=20)
    api.nodes.return_value.qemu.return_value.resize.put.assert_called_once_with(
        disk='scsi0', size='+20G'
    )
    text = _text(result)
    assert 'scsi0+=20G' in text
    assert 'resize2fs' in text or 'growpart' in text


def test_disk_resize_alone_does_not_put_an_empty_config(api):
    VMTools(api).update_vm_resources('pve1', '100', disk_gb=5)
    api.nodes.return_value.qemu.return_value.config.put.assert_not_called()


def test_unknown_vm_raises_a_clear_error(api):
    api.nodes.return_value.qemu.return_value.status.current.get.side_effect = Exception(
        "500 no such VM '100' does not exist"
    )
    with pytest.raises(ValueError, match='not found on node pve1'):
        VMTools(api).update_vm_resources('pve1', '100', cores=4)
