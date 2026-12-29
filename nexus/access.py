"""Request-specific access decisions. Only the host reads the credential map."""

from __future__ import annotations

import ast
from dataclasses import dataclass
from functools import lru_cache
import json
from pathlib import Path
import re
import sys
import time

from . import access_log
from .env import get_setting
from .tool_policy import ToolPolicy, namespace_for_tool

_LABEL = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.:-]{0,127}")
_LISTS = {"allow_tools", "allow_namespaces", "allow_classes", "deny_tools",
          "deny_namespaces", "deny_classes", "approval_tools"}


def _valid(value):
    return isinstance(value, str) and _LABEL.fullmatch(value)


def _unique(items):
    obj = {}
    for k, v in items:
        if k in obj:
            raise ValueError("Duplicate access setting")
        obj[k] = v
    return obj


def _check_profile(profile):
    if not isinstance(profile, dict) or profile.keys() - _LISTS - {"files", "python", "constraints", "allow_all"}:
        raise ValueError("Unknown profile option")
    for k in ("python", "files", "allow_all"):
        if not isinstance(profile.get(k, False), bool):
            raise ValueError("Invalid capability")
    if profile.get("python") and profile.keys() - {"python", "files"}:
        raise ValueError("Unrestricted Python cannot have operation constraints")
    if profile.get("allow_all") and any(k in profile for k in ("allow_tools", "allow_classes", "allow_namespaces")):
        raise ValueError("Conflicting allow selectors")
    for k in _LISTS.intersection(profile):
        items = profile[k]
        if not isinstance(items, list) or not items or not all(map(_valid, items)):
            raise ValueError("Invalid operation selector")
    rules = profile.get("constraints", {})
    if not isinstance(rules, dict):
        raise ValueError("Invalid constraints")
    for op, fields in rules.items():
        if not _valid(op) or not isinstance(fields, dict) or not fields:
            raise ValueError("Invalid constraint")
        for key, values in fields.items():
            if not _valid(key) or not isinstance(values, list) or not values or not all(
                type(v) in (str, int, bool) and v != "" for v in values
            ):
                raise ValueError("Invalid allowed values")


@dataclass(frozen=True)
class Caller:
    name: str
    profile: str
    mode: str
    options: dict

    def policy(self, base, *, catalog=None):
        if self.mode == "observe" or self.options.get("python"):
            return base
        # A named HTTP grant must never lift a server-wide restriction.
        rules = self.options
        names = frozenset(rules.get("allow_namespaces", ()))
        tools = frozenset(rules.get("allow_tools", ()))
        classes = frozenset(rules.get("allow_classes", ()))
        permitted = ToolPolicy(
            name=self.profile, mode="restricted", allowed_namespaces=names,
            allow_all=rules.get("allow_all", False),
            allowed_tools=tools, allowed_classes=classes,
            denied_tools=frozenset(rules.get("deny_tools", ())),
            denied_classes=frozenset(rules.get("deny_classes", ())),
            denied_namespaces=frozenset(rules.get("deny_namespaces", ())),
        )
        if not base.is_restricted:
            return permitted
        from .tool_catalog import get_catalog, is_spec_allowed
        if catalog is None:
            catalog = get_catalog()
        return ToolPolicy(name=self.profile, mode="restricted", allowed_tools=frozenset(
            n for n, spec in catalog.items() if spec.alias_of is None and all(
                is_spec_allowed(spec, catalog=catalog, policy=p, allow_aliases=False)
                for p in (base, permitted)
            )
        ))

    def log(self, op, decision, reason="", start=None):
        elapsed = int((time.monotonic() - start) * 1000) if start is not None else None
        access_log.event(self.name, self.profile, op, decision, reason=reason, duration_ms=elapsed)


@lru_cache(maxsize=4)
def _load(path, stamp):
    data = json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=_unique)
    if set(data) != {"clients", "profiles"} or not all(isinstance(v, dict) for v in data.values()):
        raise ValueError("Invalid access configuration")
    for name, profile in data["profiles"].items():
        if not _valid(name):
            raise ValueError("Invalid profile")
        _check_profile(profile)
    result = {}
    for name, item in data["clients"].items():
        if not _valid(name) or not isinstance(item, dict) or item.keys() != {"sha256", "profile", "mode"}:
            raise ValueError("Invalid client")
        digest = item["sha256"]
        if not re.fullmatch("[0-9a-f]{64}", digest) or digest in result:
            raise ValueError("Invalid or duplicate credential")
        if item["mode"] not in ("enforce", "observe", "disabled"):
            raise ValueError("Invalid mode")
        profile = item["profile"]
        result[digest] = Caller(name, profile, item["mode"], data["profiles"][profile])
    return result


def clients():
    path = get_setting("NEXUS_ACCESS_FILE")
    if not path:
        return {}
    file = Path(path)
    if not file.is_absolute():
        raise ValueError("Access file must use an absolute path")
    st = file.stat()
    return _load(path, (st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size))


LEGACY = Caller("legacy", "server", "enforce", {"python": True, "files": True})
REVOKED = Caller("revoked", "none", "disabled", {})


def lookup(digest):
    try:
        entry = clients().get(digest)
    except (KeyError, ValueError, TypeError, OSError, RecursionError):
        return None
    return entry if entry and entry.mode != "disabled" else None


def current():
    deps = sys.modules.get("fastmcp.server.dependencies")
    if deps is None:
        return None
    token = deps.get_access_token()
    if token is None:
        try:
            deps.get_http_request()
        except RuntimeError:
            return None  # Local stdio or Python API.
        return REVOKED
    claims = getattr(token, "claims", {})
    if claims.get("nexus_legacy") is True:
        return LEGACY
    digest = claims.get("nexus_credential")
    return (lookup(digest) if digest else None) or REVOKED


def policy_for_request(base, *, catalog=None):
    user = current()
    return user.policy(base, catalog=catalog) if user else base


def _matches(fields, args, kwargs, spec):
    supplied = dict(kwargs)
    if args:
        # Observation of legacy positional calls uses the catalog's parameter
        # order without importing providers or evaluating default expressions.
        try:
            params = ast.parse("def f" + spec.signature + ": pass").body[0].args
            order = params.posonlyargs + params.args
            if len(args) > len(order):
                return False
            supplied.update((p.arg, v) for p, v in zip(order, args))
        except (SyntaxError, ValueError, AttributeError):
            return False
    return all(
        key in supplied and any(type(supplied[key]) is type(v) and supplied[key] == v for v in values)
        for key, values in fields.items()
    )


def reason_for(user, op, spec=None, args=(), kwargs=None, *, spend=False):
    if user.mode == "disabled":
        return "revoked"
    if op in ("run_code", "files"):
        return "" if user.options.get("python" if op == "run_code" else "files") else "capability"
    if spec is None:
        return "unknown"
    if user.options.get("python"):
        return ""
    # Evaluate the proposed profile in both modes. Observation leaves the
    # previous server policy in force and is only for already trusted clients.
    proposed = Caller(user.name, user.profile, "enforce", user.options).policy(ToolPolicy())
    if not proposed.check_canonical(
        spec.name, namespace=namespace_for_tool(spec.name),
        tool_class=spec.tool_class, class_inferred=spec.class_inferred,
    ):
        return "operation"
    fields = user.options.get("constraints", {}).get(spec.name)
    if fields and not _matches(fields, args, kwargs or {}, spec):
        return "argument"
    if spec.name in user.options.get("approval_tools", []):
        approved = access_log.consume_approval if spend else access_log.has_approval
        if user.mode == "observe" or args or not approved(
            user.name, user.profile, spec.name, kwargs or {}
        ):
            return "approval_required"
    return ""


def describe(user, operation, reason):
    decision = ("observe" if user.mode == "observe" else "deny") if reason else "allow"
    return dict(caller=user.name, profile=user.profile, mode=user.mode, operation=operation,
                decision=decision, reason=reason or "permitted",
                reference=f"{user.name}/{user.profile}/{reason or 'permitted'}")


class Blocked(PermissionError):
    def __init__(self, status):
        self.status = status
        super().__init__("Nexus access denied: " + status["reference"])


def check(op, spec=None, args=(), kwargs=None, *, preflight=False):
    user = current()
    if user is None:
        return None
    reason = reason_for(user, op, spec, args, kwargs, spend=not preflight)
    if reason:
        if user.mode == "observe":
            if not preflight:
                user.log(op, "would_block", reason)
        else:
            user.log(op, "denied", reason)
            raise Blocked(describe(user, op, reason))
    return user


def status(operation=None, arguments=None):
    """Describe the current caller and one proposed call without dispatching."""
    from .tool_catalog import get_catalog, is_spec_allowed
    from .tool_policy import server_policy

    user = current()
    base = server_policy()
    if user is None:
        user = Caller("local", base.name, "enforce", {"python": True})
    reason = ""
    if operation is not None:
        if operation in ("run_code", "files"):
            reason = reason_for(user, operation)
        else:
            catalog = get_catalog(refresh=True)
            spec = catalog.get(operation)
            if spec is None:
                reason = "unknown"
            elif not is_spec_allowed(spec, catalog=catalog, policy=base, allow_aliases=not base.is_restricted):
                return dict(describe(user, operation, "server_policy"), decision="deny")
            elif spec.alias_of and not user.options.get("python"):
                reason = "canonical_name_required"
            else:
                reason = reason_for(user, operation, spec, kwargs=arguments)
    return describe(user, operation, reason)
