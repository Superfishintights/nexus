#!/usr/bin/env python3
"""Run inside an isolated Nexus image via docker exec. See docs/docker.md."""

import argparse
import asyncio
import importlib.metadata as metadata
from importlib.resources import files
import importlib.util
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from zoneinfo import ZoneInfo

from fastmcp import Client

from nexus.pack_cli import PACKS, packages
from nexus.tool_catalog import (
    discoverable_specs,
    get_catalog,
    get_catalog_problems,
    get_tool_package_names,
)
from nexus.tool_registry import ensure_tool_loaded


def check_installed(names):
    expected = set(packages(names))
    assert set(get_tool_package_names()) == expected
    if any(p.startswith("google_") for p in names):
        expected.add("nexus_tools_google_common")
    found = {
        d.name.replace("-", "_")
        for d in metadata.distributions()
        if d.name.startswith("nexus")
    }
    assert found == expected | {"nexus_core"}, found
    for module in [
        *packages(PACKS),
        "nexus_tools_google_common",
        "nexus_tools_agent_blackboard",
    ]:
        assert (importlib.util.find_spec(module) is not None) == (module in expected), (
            module
        )
    assert not any(
        Path(p).exists() for p in ("/app/tool_packs", "/packs", "/src/nexus")
    )
    for exe in ("bw", "node"):
        assert bool(shutil.which(exe)) == ("vaultwarden" in names), exe
    if "vaultwarden" in names:
        with tempfile.TemporaryDirectory() as home:
            assert (
                subprocess.check_output(
                    ["bw", "--version"],
                    env={"PATH": os.environ["PATH"], "HOME": home},
                    stderr=subprocess.DEVNULL,
                ).strip()
                == b"2025.12.1"
            )
    if {"playtomic", "matchi"}.intersection(names):
        ZoneInfo("Europe/London")
    for name, resources in {
        "chaptarr": ("openapi.json", "coverage-manifest.json"),
        "matchi": ("upstream.json",),
        "playtomic": ("venues.json", "_bot/LICENSE"),
        "sonarr": ("v3.json", "phase5_connector/source.v1.json"),
    }.items():
        if name in names:
            for resource in resources:
                assert files("nexus_tools_" + name).joinpath(resource).read_bytes()
    subprocess.run([sys.executable, "-m", "pip", "--no-cache-dir", "check"], check=True)
    tools = get_catalog(refresh=True)
    assert not get_catalog_problems()
    for name in tools:
        ensure_tool_loaded(name)
    visible = list(discoverable_specs(tools.values(), catalog=tools))
    aliases = sum(bool(tool.alias_of) for tool in tools.values())
    if set(names) == set(PACKS):
        assert (len(tools), len(visible), aliases) == (2382, 2310, 66)
    assert {t.module.split(".")[0] for t in visible} == set(packages(names))
    with tempfile.TemporaryDirectory() as temp:
        config = Path(temp) / "config.json"
        config.write_text('{"format":1,"state":"state","sources":[]}')
        check = subprocess.run(
            ["nexus-sources", "check", "--brief", "--config", str(config)],
            capture_output=True,
        )
        report = json.loads(check.stdout)
        assert check.returncode == (2 if expected else 0)
        assert (
            report["totals"]["visible"] == len(visible)
            and not report["totals"]["unavailable"]
        )
    return visible, aliases


async def check_transport(visible):
    base = "http://127.0.0.1:8000"
    for _ in range(100):
        try:
            with urllib.request.urlopen(base + "/healthz", timeout=1) as reply:
                if json.load(reply)["status"] == "ok":
                    break
        except OSError:
            time.sleep(0.1)
    else:
        raise RuntimeError("Gateway did not start")
    try:
        urllib.request.urlopen(base + "/mcp", timeout=2)
    except urllib.error.HTTPError as exc:
        assert exc.code == 401
    else:
        raise AssertionError("Anonymous access accepted")
    async with Client(
        base + "/mcp", auth=os.environ["NEXUS_HTTP_BEARER_TOKEN"]
    ) as client:
        names = {t.name for t in await client.list_tools()}
        assert names == {
            "run_scoped",
            "run_code",
            "access_status",
            "get_tool",
            "search_tools",
            "invoke_tool",
            "batch_read",
            "list_available_tools",
            "list_tool_namespaces",
        }

        async def call(operation, **args):
            value = json.loads(
                (await client.call_tool(operation, args)).content[0].text
            )
            assert value["success"], operation
            return value

        assert (await call("run_code", code="RESULT = 40 + 2"))["result"] == 42
        namespace = await call("list_tool_namespaces")
        assert {row["name"] for row in namespace["namespaces"]} == {
            tool.name.partition(".")[0] for tool in visible
        }
        listed = await call("search_tools", query="", compact=True, limit=5)
        assert len(listed["tools"]) == min(5, len(visible))
        if visible:
            name = listed["tools"][0]["name"]
            assert (await call("get_tool", name=name))["tool"]["name"] == name
        if any(t.name == "chaptarr.get_api_schema" for t in visible):
            value = await call(
                "invoke_tool", name="chaptarr.get_api_schema", fields=["schema_count"]
            )
            assert value["result"]["schema_count"] > 0


def main():
    if not __debug__ or os.getuid() == 0 or socket.if_nameindex() != [(1, "lo")]:
        raise RuntimeError(
            "Use an unprivileged disposable container with --network none and assertions enabled"
        )
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("packs", nargs="*")
    args.add_argument("--all", action="store_true")
    opts = args.parse_args()
    requested = PACKS if opts.all else opts.packs
    visible, aliases = check_installed(requested)
    asyncio.run(check_transport(visible))
    print(
        json.dumps(
            {
                "packs": len(requested),
                "discoverable": len(visible),
                "aliases": aliases,
                "http": "ok",
            }
        )
    )


if __name__ == "__main__":
    main()
