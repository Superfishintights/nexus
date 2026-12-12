"""Exercise generated routes without constructing an authenticated Starling client."""

import importlib
import json
import re
from pathlib import Path
from unittest.mock import Mock

import pytest

from nexus.test_helpers import add_tool_pack_paths
from nexus.tool_catalog import scan_file

add_tool_pack_paths(("nexus_tools_starling",))

PACK = Path(__file__).resolve().parents[1] / "nexus_tools_starling"
OPERATIONS = json.loads((PACK / "generation-report.json").read_text())["canonical"]
PATHS = json.loads((PACK / "openapi.json").read_text())["paths"]


def test_savings_withdrawal_and_standing_order_cancellation_are_mutations():
    specs = scan_file("nexus_tools_starling", PACK, PACK / "curated.py")
    effects = {spec.name: spec.tool_class for spec in specs}
    assert effects["starling.withdraw_money_from_savings_goal"] == "write"
    assert effects["starling.cancel_standing_order"] == "destructive"


@pytest.mark.parametrize("route", OPERATIONS, ids=[route["name"] for route in OPERATIONS])
def test_raw_route_matches_public_contract(route, monkeypatch):
    method = route["method"].lower()
    operation = PATHS[route["path"]][method]
    module = importlib.import_module("nexus_tools_starling." + route["name"])
    call = getattr(module, route["name"])
    fake = Mock()
    monkeypatch.setattr(module, "get_client", lambda: fake)
    args = {key: f"fixture-{key}" for key, _ in route["path_params"]}
    path_keys = re.findall(r"\{([^}]+)\}", route["endpoint"])
    endpoint = route["endpoint"].format_map(dict(zip(path_keys, args.values(), strict=True)))
    query = {p["name"]: "fixture" for p in operation.get("parameters", []) if p["in"] == "query"}
    for param in operation.get("parameters", []):
        if param["in"] == "query" and param.get("required"):
            incomplete = {key: value for key, value in query.items() if key != param["name"]}
            with pytest.raises(ValueError, match=param["name"]):
                call(**args, params=incomplete)
            assert not fake.mock_calls
    if operation.get("requestBody", {}).get("required"):
        with pytest.raises(ValueError, match="body is required"):
            call(**args, params=query)
        assert not fake.mock_calls
        args["body"] = {"fixture": True}

    call(**args, params=query)
    request = getattr(fake, method)
    assert request.call_count == 1
    assert request.call_args.args == (endpoint,)
    assert request.call_args.kwargs["params"] == query
    if "body" in args:
        assert request.call_args.kwargs["body"] == args["body"]
