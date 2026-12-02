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
    # A synchronous resize returns no task, which is the common case. Tests that care about
    # the UPID override this explicitly.
    vm.resize.put.return_value = None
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


# --- validation ---

@pytest.mark.parametrize("disk", [
    "efidisk0", "tpmstate0", "scsi31", "virtio16", "sata6", "ide4", "net0",
    "scsi0;virtio0", "", "../scsi0",
])
def test_rejects_non_resizable_disk_keys(api, disk):
    with pytest.raises(ValueError, match='resizable QEMU disk bus'):
        VMTools(api).update_vm_resources('pve1', '100', disk_gb=5, disk=disk)
    # Nothing was sent to the API.
    api.nodes.return_value.qemu.return_value.resize.put.assert_not_called()


@pytest.mark.parametrize("disk", ["scsi0", "scsi30", "virtio15", "sata5", "ide3"])
def test_accepts_every_resizable_disk_bus(api, disk):
    VMTools(api).update_vm_resources('pve1', '100', disk_gb=1, disk=disk)
    api.nodes.return_value.qemu.return_value.resize.put.assert_called_once_with(
        disk=disk, size="+1G")


def test_rejects_disk_gb_below_one(api):
    with pytest.raises(ValueError, match='at least 1'):
        VMTools(api).update_vm_resources('pve1', '100', disk_gb=0)


def test_rejects_negative_balloon(api):
    with pytest.raises(ValueError, match='balloon must be 0'):
        VMTools(api).update_vm_resources('pve1', '100', balloon=-1)


def test_balloon_may_not_exceed_requested_memory(api):
    with pytest.raises(ValueError, match='cannot exceed memory'):
        VMTools(api).update_vm_resources('pve1', '100', memory=1024, balloon=2048)


def test_balloon_is_checked_against_current_memory(api):
    api.nodes.return_value.qemu.return_value.config.get.return_value = {
        "name": "test-vm", "hotplug": "disk", "memory": "4096"}
    with pytest.raises(ValueError, match='cannot exceed memory'):
        VMTools(api).update_vm_resources('pve1', '100', balloon=8192)


def test_balloon_equal_to_memory_is_allowed(api):
    api.nodes.return_value.qemu.return_value.config.get.return_value = {
        "name": "test-vm", "hotplug": "disk", "memory": "4096"}
    VMTools(api).update_vm_resources('pve1', '100', balloon=4096)
    api.nodes.return_value.qemu.return_value.config.put.assert_called_once_with(balloon=4096)


# --- hotplug semantics ---

@pytest.mark.parametrize("hotplug_value", [None, "0", "1", "disk,network,usb"])
def test_running_vm_without_cpu_hotplug_warns(api, hotplug_value):
    vm = api.nodes.return_value.qemu.return_value
    vm.status.current.get.return_value = {"status": "running", "name": "test-vm"}
    config = {"name": "test-vm"}
    if hotplug_value is not None:
        config["hotplug"] = hotplug_value
    vm.config.get.return_value = config

    text = _text(VMTools(api).update_vm_resources('pve1', '100', cores=4))
    assert "does not include cpu" in text
    assert "shutdown/start" in text


def test_hotplug_unset_is_reported_as_unset(api):
    vm = api.nodes.return_value.qemu.return_value
    vm.status.current.get.return_value = {"status": "running", "name": "test-vm"}
    vm.config.get.return_value = {"name": "test-vm"}

    text = _text(VMTools(api).update_vm_resources('pve1', '100', memory=4096))
    assert "hotplug is unset" in text


def test_hotplug_zero_disables_everything(api):
    vm = api.nodes.return_value.qemu.return_value
    vm.status.current.get.return_value = {"status": "running", "name": "test-vm"}
    vm.config.get.return_value = {"name": "test-vm", "hotplug": "0"}

    text = _text(VMTools(api).update_vm_resources('pve1', '100', cores=4, memory=4096))
    assert "does not include cpu, memory" in text


def test_explicit_cpu_and_memory_hotplug_is_not_warned(api):
    vm = api.nodes.return_value.qemu.return_value
    vm.status.current.get.return_value = {"status": "running", "name": "test-vm"}
    vm.config.get.return_value = {"name": "test-vm", "hotplug": "cpu,memory,disk"}

    text = _text(VMTools(api).update_vm_resources('pve1', '100', cores=4, memory=4096))
    assert "does not include" not in text
    assert "may take effect without a reboot" in text


# --- background job tracking ---

def test_resize_task_id_is_reported_even_without_a_job_store(api):
    vm = api.nodes.return_value.qemu.return_value
    vm.resize.put.return_value = "UPID:pve:0001:resize:100:root@pam:"

    text = _text(VMTools(api).update_vm_resources('pve1', '100', disk_gb=10))
    assert "UPID:pve:0001:resize:100:root@pam:" in text
    assert "Job:" not in text  # no job store, so no job id to report


def test_resize_upid_is_registered_as_a_background_job(api, tmp_path):
    from proxmox_mcp.services.jobs import JobStore

    vm = api.nodes.return_value.qemu.return_value
    vm.resize.put.return_value = "UPID:pve:0002:resize:100:root@pam:"

    with JobStore(api, str(tmp_path / "jobs.sqlite")) as store:
        text = _text(VMTools(api, job_store=store).update_vm_resources('pve1', '100', disk_gb=10))
        jobs = store.list_jobs(limit=5)
        assert jobs, "the resize UPID should have been registered"
        assert jobs[0]["upid"] == "UPID:pve:0002:resize:100:root@pam:"
        assert jobs[0]["tool_name"] == "update_vm_resources"
    assert "Job:" in text


# --- the remaining guard and failure paths the coverage gate requires ---

def test_rejects_cores_below_one(api):
    with pytest.raises(ValueError, match='cores must be at least 1'):
        VMTools(api).update_vm_resources('pve1', '100', cores=0)


def test_rejects_memory_below_64(api):
    with pytest.raises(ValueError, match='memory must be at least 64'):
        VMTools(api).update_vm_resources('pve1', '100', memory=32)


def test_lookup_failure_that_is_not_a_missing_vm_delegates_to_handle_error(api):
    api.nodes.return_value.qemu.return_value.status.current.get.side_effect = Exception(
        '500 connection refused'
    )
    with pytest.raises(RuntimeError, match='Failed to lookup VM 100'):
        VMTools(api).update_vm_resources('pve1', '100', cores=4)


def test_config_put_failure_delegates_to_handle_error(api):
    api.nodes.return_value.qemu.return_value.config.put.side_effect = Exception('500 boom')
    with pytest.raises(RuntimeError, match='Failed to update VM 100 config'):
        VMTools(api).update_vm_resources('pve1', '100', cores=4)


def test_resize_failure_delegates_to_handle_error(api):
    api.nodes.return_value.qemu.return_value.resize.put.side_effect = Exception('500 boom')
    with pytest.raises(RuntimeError, match='Failed to resize VM 100 disk'):
        VMTools(api).update_vm_resources('pve1', '100', disk_gb=5)


def test_balloon_skips_the_memory_check_when_config_has_no_memory(api):
    api.nodes.return_value.qemu.return_value.config.get.return_value = {
        'name': 'test-vm', 'hotplug': 'disk'}
    VMTools(api).update_vm_resources('pve1', '100', balloon=2048)
    api.nodes.return_value.qemu.return_value.config.put.assert_called_once_with(balloon=2048)


def test_balloon_skips_the_memory_check_when_config_memory_is_not_numeric(api):
    api.nodes.return_value.qemu.return_value.config.get.return_value = {
        'name': 'test-vm', 'memory': 'lots', 'hotplug': 'disk'}
    VMTools(api).update_vm_resources('pve1', '100', balloon=2048)
    api.nodes.return_value.qemu.return_value.config.put.assert_called_once_with(balloon=2048)


def test_running_vm_with_only_balloon_emits_no_hotplug_note(api):
    vm = api.nodes.return_value.qemu.return_value
    vm.status.current.get.return_value = {'status': 'running', 'name': 'test-vm'}

    text = _text(VMTools(api).update_vm_resources('pve1', '100', balloon=2048))
    assert 'hotplug' not in text
    assert 'take effect without a reboot' not in text


def test_hotplug_naming_cpu_only_still_warns_for_memory(api):
    vm = api.nodes.return_value.qemu.return_value
    vm.status.current.get.return_value = {'status': 'running', 'name': 'test-vm'}
    vm.config.get.return_value = {'name': 'test-vm', 'hotplug': 'cpu'}

    text = _text(VMTools(api).update_vm_resources('pve1', '100', memory=4096))
    assert 'does not include memory' in text
    assert 'does not include cpu' not in text


def test_hotplug_naming_memory_only_still_warns_for_cores(api):
    vm = api.nodes.return_value.qemu.return_value
    vm.status.current.get.return_value = {'status': 'running', 'name': 'test-vm'}
    vm.config.get.return_value = {'name': 'test-vm', 'hotplug': 'memory'}

    text = _text(VMTools(api).update_vm_resources('pve1', '100', cores=4))
    assert 'does not include cpu' in text
    assert 'does not include memory' not in text
