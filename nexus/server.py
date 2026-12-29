#!/usr/bin/env python3
"""Shared MCP gateway for discovery, direct operations and Python workflows."""

from importlib.metadata import PackageNotFoundError, version
from importlib.util import find_spec
import json
import os
import sys
import time
from typing import Any

os.environ.setdefault("FASTMCP_LOG_LEVEL", "ERROR")
os.environ.setdefault("FASTMCP_CHECK_FOR_UPDATES", "off")

try:
    from fastmcp import FastMCP
except ImportError:
    print("Error: fastmcp is required. Install with: pip install fastmcp", file=sys.stderr)
    sys.exit(1)

from nexus import access
from nexus.dispatch import dispatch
from nexus.runner import run_user_code, RunnerExecutionError
from nexus.lazy_tools import LazyTools
from nexus.tool_catalog import (
    get_catalog,
    get_catalog_diagnostics,
    list_catalog_namespaces,
)
from nexus.tool_policy import get_active_tool_policy

mcp = FastMCP("Nexus MCP Server")


def _json_dumps(payload: Any) -> str:
    # Compact output for MCP responses (no pretty-printing).
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def access_status(operation: str | None = None, arguments: dict[str, Any] | None = None) -> str:
    """Inspect your caller, profile, mode and access to a canonical operation.

    Optionally supply the intended keyword arguments for account or resource
    checks. This never calls a provider or spends an approval. Observe means
    the proposed rule would block the call if enforced. A denial is final.
    """
    return _json_dumps({"success": True, **access.status(operation, arguments)})


def run_code(code: str) -> str:
    """
    Execute Python code that calls tool functions from configured Nexus tool packs.

    The code must set RESULT to the final value. Available tools can be discovered
    via search_tools/get_tool or through TOOLS in the execution environment.
    TOOLS.namespaces() lists available services and counts. Use
    TOOLS.search_page("messages", namespace="waha", tool_class="read")
    for filtered discovery with totalMatches and nextOffset. Inspect the
    contract with TOOLS.get_tool(name) before calling load_tool(name).

    Examples:
        # Discover tools and call one lazily.
        # (Model would typically call search_tools/get_tool first.)
        issue_status = load_tool("jira.get_issue_status")
        RESULT = issue_status("PROJ-123")

    Args:
        code: The Python source code to execute

    Returns:
        JSON string containing the execution result and logs
    """
    try:
        policy = get_active_tool_policy()
        caller = access.check("run_code")
        start = time.monotonic()
        try:
            result = run_user_code(code, policy=policy)
        except BaseException:
            if caller:
                caller.log("run_code", "error", start=start)
            raise
        if caller:
            caller.log("run_code", "completed", start=start)

        response = {
            'success': True,
            'result': result.result,
            'logs': result.logs,
            'metadata': result.metadata,
        }

        return _json_dumps(response)

    except access.Blocked as exc:
        return _json_dumps({"success": False, "error": "Access denied", "outcome": "not_started", **exc.status})
    except RunnerExecutionError as e:
        error_response = {
            'success': False,
            'error': 'Code execution failed',
            'details': e.details.to_dict(),
        }
        return _json_dumps(error_response)
    except Exception as e:
        error_response = {
            'success': False,
            'error': 'Unexpected error',
            'details': str(e),
        }
        return _json_dumps(error_response)


def _dispatch(calls: list[dict[str, Any]], *, batch: bool) -> str:
    try:
        catalog = get_catalog(refresh=True)
        policy = get_active_tool_policy(catalog=catalog)
    except Exception:
        return _json_dumps({
            "success": False, "error": "Gateway unavailable", "outcome": "not_started"
        })
    return _json_dumps(dispatch(
        calls, batch=batch, policy=policy, catalog=catalog, catalog_source=get_catalog,
    ))


def invoke_tool(
    name: str,
    arguments: dict[str, Any] | None = None,
    fields: list[str] | None = None,
) -> str:
    """Call one approved tool by name, without writing Python.

    Use the search signature for explicit reads. Check get_tool before writes
    and inferred effects. Pass keyword arguments as an object. Optional fields
    select keys from objects or rows. Include page keys such as next or
    nextOffset when needed. Check omitted fields and providerFailure.
    Check outcome after errors. Never repeat an
    uncertain or completed write, or a timed-out full scan.
    """
    return _dispatch([{
        "name": name, "arguments": arguments if arguments is not None else {}, "fields": fields,
    }], batch=False)


def batch_read(calls: list[dict[str, Any]]) -> str:
    """Run 1 to 8 independent reads, up to 4 at once, in input order.

    Each call contains name (canonical), optional arguments (object) and
    optional fields (list of keys to keep on each result or row). Only use
    tools with batchRead=true in search or get_tool. Example call list:
    [{"name":"sonarr.get_system_status","fields":["version"]}].
    A rejected group runs no calls. Otherwise inspect each entry in results,
    including when the top-level success flag is false.
    """
    return _dispatch(calls, batch=True)


def search_tools(
    query: str = "",
    detail_level: str = "summary",
    limit: int = 20,
    namespace: str | None = None,
    tool_class: str | None = None,
    offset: int = 0,
    compact: bool = False,
) -> str:
    """Find tools by task. For reads, try detail_level="callable", limit=5,
    tool_class="read" and a namespace if known. Use the returned signature
    for explicit reads. Check get_tool for classInferred=true, writes or
    unclear effects. Only batch independent batchRead=true reads.

    Args:
        query: Free-text search query. Empty means "list tools".
        detail_level: "callable" includes arguments and batchRead in a short
            result. Also supports "name", "summary" and "full".
        limit: Positive maximum number of tools to return.
        namespace: Exact service name, such as "waha". None searches all services.
        tool_class: Exact class, such as read, write, destructive, admin or utility.
        offset: Nonnegative offset. Use nextOffset to fetch the next page.
        compact: Omit signatures unless requesting "callable". Use get_tool for more detail.

    Returns:
        JSON string containing matching tool metadata.
    """

    catalog = get_catalog(refresh=True)
    policy = get_active_tool_policy(catalog=catalog)
    # An exact grant is an upper bound only. LazyTools still applies all
    # current denials, class and namespace restrictions, and alias rules.
    if (policy.is_restricted and not policy.allow_all and policy.allowed_tools
            and len(policy.allowed_tools) < len(catalog)):
        catalog = {name: catalog[name] for name in policy.allowed_tools if name in catalog}
    selected = namespace.strip() if isinstance(namespace, str) else namespace
    if isinstance(selected, str) and selected:
        # Duplicate hiding compares names within a namespace. Keep all
        # classes here, since the collapsed form can have a different class.
        prefix = selected + "."
        catalog = {name: spec for name, spec in catalog.items() if name.startswith(prefix)}
    tools = LazyTools(catalog, policy=policy)
    try:
        page = tools.search_page(
            query, limit=limit, detail_level=detail_level,
            namespace=selected,
            tool_class=tool_class, offset=offset, compact=compact,
        )
    except (TypeError, ValueError) as exc:
        return _json_dumps({
            "success": False, "error": "Invalid discovery arguments", "details": str(exc)
        })
    response = {
        "success": True,
        **page,
        "namespace": namespace,
        "policy": policy.to_dict(),
    }
    diagnostics = get_catalog_diagnostics()
    if diagnostics["warnings"]:
        response["warnings"] = diagnostics["warnings"]
    return _json_dumps(response)


def get_tool(name: str, detail_level: str = "full") -> str:
    """Return metadata for one tool. Full details include batchRead eligibility.

    Args:
        name: Registered canonical tool name (e.g., "jira.get_issue_status").
        detail_level: One of "name", "summary", "full".

    Returns:
        JSON string with tool metadata or an error if not found.
    """

    catalog = get_catalog(refresh=True)
    policy = get_active_tool_policy(catalog=catalog)
    # Detail resolution uses only this entry. Preserve the loaded-only fallback
    # and the same alias and policy checks in LazyTools.get_tool.
    tools = LazyTools({name: catalog[name]} if name in catalog else {}, policy=policy)
    try:
        tool = tools.get_tool(name, detail_level=detail_level)
    except KeyError:
        return _json_dumps({"success": False, "error": "Unknown tool", "name": name})
    response = {"success": True, "tool": tool, "policy": policy.to_dict()}
    diagnostics = get_catalog_diagnostics()
    if diagnostics["warnings"]:
        response["warnings"] = diagnostics["warnings"]
    return _json_dumps(response)


def list_tool_namespaces() -> str:
    """List policy-visible canonical tool namespaces and their tool counts."""

    catalog = get_catalog(refresh=True)
    policy = get_active_tool_policy(catalog=catalog)
    namespaces = list_catalog_namespaces(policy=policy, catalog=catalog)
    response = {
        "success": True,
        "namespaces": [
            {
                "name": namespace.name,
                "display_name": namespace.display_name,
                "description": namespace.description,
                "tool_count": namespace.tool_count,
            }
            for namespace in namespaces
        ],
        "policy": policy.to_dict(),
    }
    diagnostics = get_catalog_diagnostics()
    if diagnostics["warnings"]:
        response["warnings"] = diagnostics["warnings"]
    return _json_dumps(response)


def list_available_tools() -> str:
    """Deprecated Python compatibility wrapper; use search_tools instead."""

    return search_tools("", detail_level="name", limit=10_000)


# Keep Python entry points callable for existing gateway imports, including
# on FastMCP 2, whose decorator replaces a function with a FunctionTool.
for _handler in (
    run_code, search_tools, get_tool, list_tool_namespaces,
    invoke_tool, batch_read, list_available_tools, access_status,
):
    mcp.tool()(_handler)


def _scoped_available() -> bool:
    if find_spec("pydantic_monty") is None:
        return False
    try:
        # MontySandboxProvider has a private hook for the stdio print sink.
        # Enable only combinations exercised together, including split packages.
        fastmcp_version, mcp_version = version("fastmcp"), version("mcp")
        return (
            (fastmcp_version, mcp_version) in {("4.2.8", "2.3.0"), ("4.2.12", "2.4.1")}
            and version("fastmcp-slim") == fastmcp_version
            and version("mcp-types") == mcp_version
            and all(version(package) == "1.7.0" for package in (
                "pydantic-monty", "pydantic-monty-client", "pydantic-monty-runtime",
            ))
        )
    except PackageNotFoundError:
        return False


if _scoped_available():
    from nexus.scoped import run_scoped

    mcp.tool()(run_scoped)


def _startup_trace(message: str) -> None:
    if os.getenv("NEXUS_STARTUP_TRACE", "").strip().lower() not in {"1", "true", "yes", "on"}:
        return
    print(
        f"[nexus-startup] ts={time.time():.6f} pid={os.getpid()} {message}",
        file=sys.stderr,
        flush=True,
    )


if __name__ == "__main__":
    _startup_trace("bootstrap-complete")
    mcp.run(show_banner=False)
