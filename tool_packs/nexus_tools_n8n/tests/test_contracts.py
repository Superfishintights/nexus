import json
from importlib import import_module
from unittest.mock import Mock, call

import pytest


def setup_tool(monkeypatch, name, responses):
    module = import_module(f"nexus_tools_n8n.{name}")
    client = Mock()
    client._make_request.side_effect = responses
    monkeypatch.setattr(module, "get_client", lambda: client)
    return getattr(module, name), client._make_request


def test_create_with_named_tag_and_activation(monkeypatch):
    create, request = setup_tool(monkeypatch, "create_workflow", [
        {"data": [], "nextCursor": "p2"}, {"data": [{"id": "tag1", "name": "Team"}]},
        {"id": "w1", "active": False}, [{"id": "tag1"}], {"id": "w1", "active": True},
    ])
    workflow = create("W", active=True, tags=["Team"])
    assert workflow["active"]
    assert request.call_args_list[2:] == [
        call("workflows", method="POST", data={"name": "W", "nodes": [], "connections": {}, "settings": {}}),
        call("workflows/w1/tags", method="PUT", data=[{"id": "tag1"}]),
        call("workflows/w1/activate", method="POST"),
    ]


def test_create_partial_failure_identifies_saved_workflow(monkeypatch):
    create, _ = setup_tool(monkeypatch, "create_workflow", [{"id": "w1"}, ValueError("activation failed")])
    with pytest.raises(RuntimeError, match="Workflow w1 was saved"):
        create("W", active=True)


def test_update_and_add_node_use_required_fields(monkeypatch):
    current = {"name": "W", "id": "w1", "active": True, "tags": [], "nodes": [],
               "connections": {}, "settings": {"timezone": "UTC"}}
    for tool, args in [("update_workflow", {"name": "new"}), ("add_node", {"node_name": "New", "node_type": "test"})]:
        invoke, request = setup_tool(monkeypatch, tool, [current, current])
        invoke("w1", **args)
        payload = request.call_args.kwargs["data"]
        assert set(payload) == {"nodes", "connections", "settings", "name"}
        assert payload["name"] == args.get("name", "W")
        assert payload["settings"] == current["settings"]


@pytest.mark.parametrize("name", ["update_execution_tags", "update_workflow_tags"])
def test_tag_ids_are_objects(monkeypatch, name):
    invoke, request = setup_tool(monkeypatch, name, [[]])
    invoke("123", ["A", "B"])
    assert request.call_args.kwargs["data"] == [{"id": "A"}, {"id": "B"}]


@pytest.mark.parametrize("name", ["update_data_table_rows", "upsert_data_table_row"])
def test_body_filters_accept_json_or_object(monkeypatch, name):
    invoke, request = setup_tool(monkeypatch, name, [{}, {}])
    condition = {"filters": [{"columnName": "status", "condition": "eq", "value": "done"}]}
    for value in (condition, json.dumps(condition)):
        invoke("table", value, {"status": "closed"})
        assert request.call_args.kwargs["data"]["filter"] == condition
    with pytest.raises(ValueError):
        invoke("table", "{}", {})
    assert request.call_count == 2


def test_execution_detail_flag_matches_deployed_signature(monkeypatch):
    invoke, request = setup_tool(monkeypatch, "get_execution", [{}, {}])
    invoke("9")
    invoke("9", include_data=True)
    assert request.call_args_list == [
        call("executions/9", query_params={"includeData": "false"}),
        call("executions/9", query_params={"includeData": "true"}),
    ]
