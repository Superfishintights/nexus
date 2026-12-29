"""Optional, read-only Python composition over a small, explicit tool selection."""

from __future__ import annotations

import asyncio
import json
import threading
import time

from fastmcp.experimental.transforms.code_mode import MontySandboxProvider

from . import access, runner, tool_catalog, tool_policy


_MAX_CALLS = 8
_MAX_CODE = 16 * 1024
_MAX_ARGUMENTS = 64 * 1024
_MAX_INTERMEDIATE = 2 * 1024 * 1024
_MAX_RESULT = 64_000
_SANDBOX_SLOTS = threading.BoundedSemaphore(4)


class _QuietMonty(MontySandboxProvider):
    # The supported FastMCP versions do not expose the print callback on run().
    # The default writes to the MCP stdio stream. Retain FastMCP's callback
    # tracking and cancellation, but discard prints on this session only.
    async def _run_monty(self, pydantic_monty, *, code, inputs, external_functions):
        async with (
            pydantic_monty.AsyncMonty(max_processes=1) as pool,
            pool.checkout(limits=self.limits) as session,
        ):
            return await session.feed_run(
                code,
                inputs=inputs,
                external_lookup=external_functions,
                print_callback=lambda stream, text: None,
            )


def _json(value: object) -> str:
    return json.dumps(value, allow_nan=False, separators=(",", ":"))


def _authorize(name, catalog, policy):
    spec = tool_catalog.resolve_tool_request(
        name, catalog=catalog, policy=policy, allow_aliases=False
    )
    if not tool_policy.is_batch_read(name, spec):
        raise PermissionError
    return spec


async def run_scoped(code: str, tools: list[str]) -> str:
    """Run a Python subset with up to eight explicitly selected, approved read tools.

    Use canonical names and "return" for a JSON result. Prints are discarded.
    Example: return await call_tool("agent_memory.get_health", {})
    Use asyncio.gather for independent reads. At most eight calls, four at once.
    No writes, aliases, arbitrary packages or fallback to the owner interpreter.
    """
    calls = 0
    failure = None
    denial = {}

    def error(message: str) -> str:
        return _json({"success": False, "error": message, "calls": calls, **denial})

    if (
        not isinstance(code, str)
        or len(code) > _MAX_CODE
        or len(code.encode("utf-8", errors="replace")) > _MAX_CODE
        or not code.strip()
    ):
        return error("Expected nonempty code up to 16 KiB.")
    if (
        not isinstance(tools, list)
        or not 1 <= len(tools) <= _MAX_CALLS
        or not all(isinstance(name, str) and 0 < len(name) <= 256 for name in tools)
        or len(set(tools)) != len(tools)
    ):
        return error("Select one to eight distinct canonical read tools.")
    if not _SANDBOX_SLOTS.acquire(blocking=False):
        return error("All scoped workers are busy.")

    try:
        limits = runner.RunnerLimits.from_env()
        seconds = min(30.0, limits.timeout_seconds)
        deadline = time.monotonic() + seconds
        parallel = asyncio.Semaphore(4)

        def preflight():
            catalog = tool_catalog.get_catalog(refresh=True)
            policy = tool_policy.get_active_tool_policy(catalog=catalog)
            return {name: _authorize(name, catalog, policy) for name in tools}

        def invoke(name, arguments):
            # Recheck inside the worker thread, after both queues. Refuse a
            # changed route even when the new target would also be permitted.
            catalog = tool_catalog.get_catalog()
            policy = tool_policy.get_active_tool_policy(catalog=catalog)
            if selected[name] != _authorize(name, catalog, policy):
                raise PermissionError
            if time.monotonic() >= deadline:
                raise TimeoutError
            result = runner.invoke_operation(
                name, (), arguments, policy=policy, catalog=catalog, deadline_monotonic=deadline
            )
            if len(_json(result)) > _MAX_INTERMEDIATE:
                raise ValueError
            return result

        async def call_tool(name, arguments):
            nonlocal calls, failure
            if not isinstance(name, str) or name not in selected:
                failure = "Tool outside the approved selection."
            elif not isinstance(arguments, dict) or not all(isinstance(k, str) for k in arguments):
                failure = "Expected a JSON object for tool arguments."
            elif calls >= _MAX_CALLS:
                failure = "Scoped call limit exceeded."
            if failure:
                raise RuntimeError(failure)
            calls += 1
            try:
                if len(_json(arguments)) > _MAX_ARGUMENTS:
                    failure = "Tool arguments exceed the allowed size."
                    raise ValueError
                async with parallel:
                    if failure:
                        raise RuntimeError
                    return await asyncio.to_thread(invoke, name, arguments)
            except access.Blocked as exc:
                denial.update(exc.status)
                failure = "Access denied"
                raise RuntimeError(failure) from None
            except Exception:
                # A program can catch an exception and return its text. Never
                # forward a provider message, path or traceback to the sandbox.
                failure = failure or "Scoped read failed or is no longer permitted."
                raise RuntimeError(failure) from None

        async def execute():
            nonlocal selected
            selected = await asyncio.to_thread(preflight)
            sandbox = _QuietMonty(limits={
                "max_feed_duration_secs": seconds,
                "max_memory": 32_000_000,
                "max_recursion_depth": 128,
                "max_suspensions": 128,
            })
            # Use the provider directly. FastMCP's CodeMode transform also
            # supplies unselected resource and prompt callbacks as of 4.2.12.
            return await sandbox.run(code, external_functions={"call_tool": call_tool})

        selected = {}
        result = await asyncio.wait_for(execute(), timeout=seconds)
        if failure:
            return error(failure)
        response = _json({"success": True, "result": result, "calls": calls})
        if len(response) > min(_MAX_RESULT, limits.max_result_chars):
            return error("Scoped result exceeds the allowed size.")
        return response
    except asyncio.TimeoutError:
        return error("Scoped execution timed out.")
    except (KeyError, PermissionError):
        if access.current():
            for name in tools:
                status = access.status(name)
                if status["decision"] == "deny":
                    denial.update(status)
                    break
        return error("Selection includes an unavailable or unapproved read tool.")
    except Exception:
        return error(failure or "Scoped execution failed. Check Python syntax, supported features and limits.")
    finally:
        _SANDBOX_SLOTS.release()
