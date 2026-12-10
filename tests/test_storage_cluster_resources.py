"""get_storage reads storage status from /cluster/resources in one request (#229)."""

from unittest.mock import Mock, patch

import pytest

from proxmox_mcp.tools.storage import StorageTools

GIB = 1024 ** 3


def row(storage, node, status="available", disk=None, maxdisk=None):
    item = {"type": "storage", "id": f"storage/{node}/{storage}", "storage": storage, "node": node, "status": status}
    if disk is not None:
        item["disk"] = disk
    if maxdisk is not None:
        item["maxdisk"] = maxdisk
    return item


def make_api(storages, cluster_rows, nodes=("pve1", "pve2", "pve3")):
    api = Mock()
    api.storage.get.return_value = storages
    api.nodes.get.return_value = [{"node": name, "status": "online"} for name in nodes]
    if isinstance(cluster_rows, Exception):
        api.cluster.resources.get.side_effect = cluster_rows
    else:
        api.cluster.resources.get.return_value = cluster_rows
    return api


def raw_storage(api):
    tools = StorageTools(api)
    with patch.object(tools, "_format_response", side_effect=lambda data, kind: data):
        return {entry["storage"]: entry for entry in tools.get_storage()}


def per_storage_status(api):
    return api.nodes.return_value.storage.return_value.status.get


def test_one_cluster_request_replaces_per_storage_status_calls():
    storages = [
        {"storage": "pbs", "type": "pbs", "content": "backup", "shared": 1},
        {"storage": "local-lvm", "type": "lvmthin", "content": "images", "nodes": "pve2"},
        {"storage": "nfs", "type": "nfs", "content": "backup", "disable": 1},
    ]
    rows = [
        row("pbs", "pve1", disk=10 * GIB, maxdisk=100 * GIB),
        row("pbs", "pve2", disk=10 * GIB, maxdisk=100 * GIB),
        row("pbs", "pve3", disk=10 * GIB, maxdisk=100 * GIB),
        row("local-lvm", "pve2", disk=30 * GIB, maxdisk=50 * GIB),
    ]
    api = make_api(storages, rows)

    result = raw_storage(api)

    api.cluster.resources.get.assert_called_once_with(type="storage")
    per_storage_status(api).assert_not_called()
    assert result["pbs"]["status"] == "online"
    assert (result["pbs"]["used"], result["pbs"]["total"], result["pbs"]["available"]) == (
        10 * GIB, 100 * GIB, 90 * GIB,
    )
    assert result["local-lvm"]["status"] == "online"
    assert (result["local-lvm"]["used"], result["local-lvm"]["total"]) == (30 * GIB, 50 * GIB)
    assert result["nfs"]["status"] == "offline"
    assert (result["nfs"]["used"], result["nfs"]["total"], result["nfs"]["available"]) == (0, 0, 0)


def test_first_available_row_in_candidate_node_order_is_used():
    storages = [{"storage": "shared", "type": "nfs", "content": "images"}]
    rows = [
        row("shared", "pve3", disk=7, maxdisk=70),
        row("shared", "pve2", disk=5, maxdisk=50),
        row("shared", "pve1", status="unknown"),
    ]
    result = raw_storage(make_api(storages, rows))["shared"]
    assert result["status"] == "online"
    assert (result["used"], result["total"], result["available"]) == (5, 50, 45)


def test_rows_without_an_available_node_are_reported_offline():
    storages = [{"storage": "pbs-down", "type": "pbs", "content": "backup"}]
    rows = [row("pbs-down", "pve1", status="unknown"), row("pbs-down", "pve2", status="unknown")]
    result = raw_storage(make_api(storages, rows))["pbs-down"]
    assert result["status"] == "offline"
    assert (result["used"], result["total"], result["available"]) == (0, 0, 0)


def test_storage_without_rows_on_candidate_nodes_is_unknown():
    storages = [
        {"storage": "known", "type": "dir", "content": "iso"},
        {"storage": "elsewhere", "type": "dir", "content": "iso", "nodes": "pve3"},
        {"storage": "missing", "type": "dir", "content": "iso"},
    ]
    rows = [row("known", "pve1", disk=1, maxdisk=2), row("elsewhere", "pve1", disk=1, maxdisk=2)]
    api = make_api(storages, rows)
    result = raw_storage(api)
    per_storage_status(api).assert_not_called()
    assert result["known"]["status"] == "online"
    for name in ("elsewhere", "missing"):
        assert result[name]["status"] == "unknown"
        assert (result[name]["used"], result[name]["total"], result[name]["available"]) == (None, None, None)


def test_available_space_is_derived_and_never_negative():
    storages = [
        {"storage": "full", "type": "dir", "content": "iso"},
        {"storage": "no-usage", "type": "dir", "content": "iso"},
    ]
    rows = [row("full", "pve1", disk=120, maxdisk=100), row("no-usage", "pve1", disk="n/a")]
    result = raw_storage(make_api(storages, rows))
    assert (result["full"]["used"], result["full"]["total"], result["full"]["available"]) == (120, 100, 0)
    assert result["no-usage"]["status"] == "online"
    assert (result["no-usage"]["used"], result["no-usage"]["total"], result["no-usage"]["available"]) == (0, 0, 0)


def test_malformed_and_foreign_rows_are_ignored():
    storages = [{"storage": "local", "type": "dir", "content": "iso"}]
    rows = [
        "not-a-row",
        {"type": "qemu", "storage": "local", "node": "pve1", "status": "available", "disk": 1, "maxdisk": 1},
        {"type": "storage", "node": "pve1", "status": "available"},
        {"type": "storage", "storage": "local", "status": "available"},
        row("local", "pve2", disk=3, maxdisk=9),
    ]
    result = raw_storage(make_api(storages, rows))["local"]
    assert (result["status"], result["used"], result["total"]) == ("online", 3, 9)


@pytest.mark.parametrize(
    "cluster_rows",
    [
        PermissionError("Permission check failed"),
        None,
        {"data": "unexpected"},
        [],
        [{"type": "node", "node": "pve1", "status": "online"}],
    ],
    ids=["error", "none", "dict", "empty", "no-storage-rows"],
)
def test_unusable_cluster_view_falls_back_to_per_storage_status(cluster_rows):
    storages = [
        {"storage": "local", "type": "dir", "content": "iso"},
        {"storage": "nfs", "type": "nfs", "content": "backup", "disable": 1},
    ]
    api = make_api(storages, cluster_rows, nodes=("pve1",))
    per_storage_status(api).return_value = {"active": 1, "enabled": 1, "used": 4, "total": 8, "avail": 3}

    result = raw_storage(api)

    api.cluster.resources.get.assert_called_once_with(type="storage")
    per_storage_status(api).assert_called_once_with()
    api.nodes.return_value.storage.assert_called_once_with("local")
    assert (result["local"]["status"], result["local"]["available"]) == ("online", 3)
    assert result["nfs"]["status"] == "offline"


def test_fallback_status_failure_is_unknown_and_disabled_storage_is_not_queried():
    storages = [
        {"storage": "local", "type": "dir", "content": "iso"},
        {"storage": "nfs", "type": "nfs", "content": "backup", "disable": 1},
    ]
    api = make_api(storages, RuntimeError("cluster view unavailable"), nodes=("pve1", "pve2"))
    per_storage_status(api).side_effect = ConnectionError("unreachable")

    result = raw_storage(api)

    assert per_storage_status(api).call_count == 2
    assert [call.args for call in api.nodes.return_value.storage.call_args_list] == [("local",), ("local",)]
    assert (result["local"]["status"], result["local"]["used"]) == ("unknown", None)
    assert (result["nfs"]["status"], result["nfs"]["used"]) == ("offline", 0)


def test_text_output_is_unchanged_for_cluster_rows():
    storages = [
        {"storage": "pbs", "type": "pbs", "content": "backup"},
        {"storage": "missing", "type": "dir", "content": "iso"},
    ]
    api = make_api(storages, [row("pbs", "pve1", disk=GIB, maxdisk=4 * GIB)])
    text = StorageTools(api).get_storage()[0].text
    assert "Status: ONLINE" in text
    assert "1.00 GB / 4.00 GB (25.0%)" in text
    assert "Status: UNKNOWN" in text
    assert "Usage: Unknown" in text
