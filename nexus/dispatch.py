"""Direct calls and bounded, read-only batches against a single catalog snapshot."""

from __future__ import annotations

import json
import math
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, wait
from contextvars import copy_context
from threading import BoundedSemaphore
from typing import Any

from . import access, runner, tool_policy
from .tool_catalog import ToolSpec, resolve_tool_request
from .tool_policy import ToolPolicy

MAX_CALLS = 8
MAX_INPUT_BYTES = 256 * 1024
# Share the worker budget across requests, including independent HTTP clients.
# Bound admitted groups too, since ThreadPoolExecutor itself has an unbounded queue.
_EXECUTOR = ThreadPoolExecutor(max_workers=4, thread_name_prefix="nexus-dispatch")
_CAPACITY = BoundedSemaphore(4)
_ROWS = ("records", "items", "rows", "results", "bookmarks", "pages")
_PAGE_FIELDS = frozenset({
    "next", "cursor", "nextCursor", "next_cursor", "nextOffset", "next_offset",
    "nextPageToken", "next_page_token", "hasMore", "has_more", "totalRecords",
    "nextPage", "next_page", "nextToken", "next_token", "total", "page",
    "pageSize", "complete", "partial", "truncated", "isLast", "hasNextPage",
})
_OUTCOME_FIELDS = frozenset({"ok", "success", "error", "errors", "statusCode"})


def _validate(call: dict, policy: ToolPolicy, catalog: dict[str, ToolSpec], batch: bool) -> str | None:
    if not isinstance(call, dict) or call.keys() - {"name", "arguments", "fields"}:
        return "Invalid call. Use name, arguments and optional fields."
    name = call.get("name")
    if not isinstance(name, str) or not name or len(name) > 512:
        return "Invalid tool name"
    arguments = call.get("arguments", {})
    if not isinstance(arguments, dict) or not all(isinstance(k, str) for k in arguments):
        return "arguments must be an object"
    fields = call.get("fields")
    if fields is not None and (
        not isinstance(fields, list)
        or not 1 <= len(fields) <= 64
        or not all(isinstance(f, str) and 0 < len(f) <= 256 for f in fields)
    ):
        return "fields must contain 1 to 64 non-empty field names"
    if name in catalog:
        original = catalog[name]
        canonical = catalog[original.alias_of] if original.alias_of else original
        access.check(canonical.name, canonical, kwargs=arguments, preflight=True)
    try:
        spec = resolve_tool_request(
            name, catalog=catalog, policy=policy,
            allow_aliases=not batch and not policy.is_restricted,
        )
    except KeyError:
        return "Unknown tool"
    if batch and not tool_policy.is_batch_read(spec.name, spec):
        return "Tool is not approved for batch reads"
    return None


def _project(value: Any, fields: list[str]) -> tuple[Any, list[str]]:
    """Select exact keys only, never traverse paths or unrequested metadata."""
    def select(row: dict, keys: list[str]) -> dict:
        if not isinstance(row, dict):
            raise ValueError("Expected object")
        return {key: row[key] for key in keys if key in row}

    if isinstance(value, list):
        return [select(row, fields) for row in value], []
    selected = select(value, fields)
    rows = [key for key in _ROWS if isinstance(value.get(key), list)]
    # A cursor and individual row fields can be requested together. Keep
    # explicit top-level selection (including whole collections) intact.
    row_keys = [key for key in fields if key not in value]
    if not rows:
        return selected, []
    if row_keys and selected.keys().isdisjoint(rows):
        if len(rows) != 1:
            raise ValueError("Ambiguous row collection")
        key = rows[0]
        selected[key] = [select(row, row_keys) for row in value[key]]
    # Surface the omission, never the value of an unrequested cursor.
    return selected, sorted((_PAGE_FIELDS & value.keys()) - selected.keys())


def _failure(name: str, error: str, outcome: str) -> dict:
    response = {"success": False, "name": name, "error": error, "outcome": outcome}
    if outcome == "unknown" and error == "Deadline exceeded":
        response["advice"] = (
            "The provider may still be working. Check progress before taking further action. "
            "Do not repeat a write or a full scan. A timeout is not an empty result."
        )
    return response


def _invoke(
    call: dict, policy: ToolPolicy, catalog: dict[str, ToolSpec], deadline: float,
    batch: bool, max_result_chars: int, catalog_source: Callable | None,
) -> dict:
    name = call["name"]
    if time.monotonic() >= deadline:
        return _failure(name, "Deadline exceeded", "not_started")
    try:
        # A refresh in another request must not redirect a queued call.
        if catalog_source is not None:
            current = catalog_source(refresh=False)
            original = catalog[name]
            canonical = original.alias_of or name
            if current.get(name) != original or current.get(canonical) != catalog[canonical]:
                return _failure(name, "Tool definition changed", "not_started")
        # Recheck batch membership after queueing. The runner checks the caller's
        # policy and resolves the operation again before invoking the provider.
        if batch and not tool_policy.is_batch_read(name, catalog[name]):
            return _failure(name, "Tool is not approved for batch reads", "not_started")
        value = runner.invoke_operation(
            name, (), call.get("arguments", {}), policy=policy, catalog=catalog,
            deadline_monotonic=deadline,
        )
    except access.Blocked as exc:
        return {**_failure(name, "Access denied", "not_started"), **exc.status}
    except runner.RunnerExecutionError as exc:
        error = "Deadline exceeded" if exc.details.timed_out else "Tool execution failed"
        return _failure(name, error, "unknown")
    except Exception:
        # Provider exceptions may contain request URLs, credentials or payloads.
        return _failure(name, "Tool execution failed", "unknown")

    omitted = []
    outcome_fields = []
    provider_failure = False
    if call.get("fields") is not None:
        if isinstance(value, dict):
            outcome_fields = sorted((_OUTCOME_FIELDS & value.keys()) - set(call["fields"]))
            code = value.get("statusCode")
            provider_failure = (
                value.get("ok") is False or value.get("success") is False
                or bool(value.get("error") or value.get("errors"))
                or (type(code) is int and 400 <= code < 600)
            )
        try:
            value, omitted = _project(value, call["fields"])
        except ValueError:
            return _failure(name, "Cannot select fields from this result", "completed")
    # Release oversized intermediate values here instead of retaining all of
    # them until the slowest sibling finishes. Charge only projected data.
    try:
        encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        if len(encoded) > max_result_chars:
            return _failure(name, "Result exceeds output limit", "completed")
        encoded.encode("utf-8")
    except (TypeError, ValueError, RecursionError):
        return _failure(name, "Result is not valid JSON", "completed")
    response = {"success": True, "name": name, "result": value, "_size": len(encoded)}
    if omitted:
        response["omittedPageFields"] = omitted
    if outcome_fields:
        response["omittedOutcomeFields"] = outcome_fields
    if provider_failure:
        response["providerFailure"] = True
        response["advice"] = "Inspect the provider outcome. Do not repeat a write."
    return response


def dispatch(
    calls: list[dict], *, policy: ToolPolicy, catalog: dict[str, ToolSpec], batch: bool,
    catalog_source: Callable | None = None,
) -> dict:
    """Validate the entire group before scheduling. Never retry a dispatched operation."""
    if not isinstance(calls, list) or not 1 <= len(calls) <= (MAX_CALLS if batch else 1):
        return {"success": False, "error": "Expected 1 to 8 calls", "outcome": "not_started"}
    try:
        encoded = json.dumps(calls, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        if len(encoded.encode("utf-8")) > MAX_INPUT_BYTES:
            return {"success": False, "error": "Request exceeds 256 KiB", "outcome": "not_started"}
    except (TypeError, ValueError, RecursionError):
        return {"success": False, "error": "Invalid JSON arguments", "outcome": "not_started"}

    for index, call in enumerate(calls):
        try:
            error = _validate(call, policy, catalog, batch)
        except access.Blocked as exc:
            return {"success": False, "error": "Access denied", "outcome": "not_started",
                    **({"index": index} if batch else {"name": call["name"]}), **exc.status}
        if error:
            response = {"success": False, "error": error, "outcome": "not_started"}
            if batch:
                response["index"] = index
            elif isinstance(call, dict) and isinstance(call.get("name"), str):
                response["name"] = call["name"][:512]
            return response

    limits = runner.RunnerLimits.from_env()
    seconds = limits.timeout_seconds
    deadline = time.monotonic() + (seconds if math.isfinite(seconds) else runner.RunnerLimits().timeout_seconds)
    if not _CAPACITY.acquire(blocking=False):
        return {"success": False, "error": "Dispatcher busy", "outcome": "not_started"}
    try:
        # FastMCP keeps request and principal identity in context variables.
        jobs = [
            _EXECUTOR.submit(
                copy_context().run, _invoke, call, policy, catalog, deadline, batch,
                limits.max_result_chars, catalog_source,
            )
            for call in calls
        ]
        wait(jobs, timeout=max(0.0, deadline - time.monotonic()))
        # Allocate the shared result budget in caller order, independent of
        # which provider happened to finish first.
        budget = limits.max_result_chars
        results = []
        for call, job in zip(calls, jobs):
            if not job.done():
                outcome = "not_started" if job.cancel() else "unknown"
                results.append(_failure(call["name"], "Deadline exceeded", outcome))
                continue
            row = job.result()
            size = row.pop("_size", 0)
            if size > budget:
                row = _failure(call["name"], "Result exceeds output limit", "completed")
            else:
                budget -= size
            results.append(row)
    finally:
        _CAPACITY.release()
    if not batch:
        return results[0]
    return {"success": all(item["success"] for item in results), "results": results}
