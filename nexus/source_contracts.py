"""Offline, operation-local fingerprints for upstream API descriptions."""

from __future__ import annotations

import hashlib
import json
import math
import re
from urllib.parse import unquote


class ContractError(ValueError):
    """A static message safe to include in an update report."""


def _object(value: object) -> dict:
    if not isinstance(value, dict):
        raise ContractError("Expected a contract object")
    return value


def _array(value: object) -> list:
    if not isinstance(value, list):
        raise ContractError("Expected a contract array")
    return value


def _name(value: object) -> str:
    if (not isinstance(value, str) or not 0 < len(value) <= 2048
            or not value.isprintable() or value.strip() != value):
        raise ContractError("Invalid contract identifier")
    return value


def _select(value: dict, *keys: str) -> dict:
    return {k: value[k] for k in keys if k in value}


def require_complete(value: dict, count: int | None = None) -> None:
    if value.get("complete") is False or any(value.get(k) for k in (
        "partial", "truncated", "incomplete", "nextCursor", "nextPageToken", "hasMore", "isError", "error",
    )):
        raise ContractError("Incomplete source snapshot")
    # A reported total is a claim about operations, before any synthetic
    # metadata keys are added. Refuse ambiguous, mistyped or partial listings.
    if count is not None:
        for key in ("total", "totalCount"):
            if key in value and (type(value[key]) is not int or value[key] != count):
                raise ContractError("Incomplete source snapshot")


class _References:
    """Collect the reachable reference graph once per field without inlining it."""

    def __init__(self, root: dict, google: bool = False):
        self.root = root
        self.google = google
        # Bound work across the entire document, including repeated uses of shared schemas.
        self.remaining = 128 * 1024 * 1024

    def _charge(self, cost: int) -> None:
        self.remaining -= cost
        if self.remaining < 0:
            raise ContractError("Contract complexity limit exceeded")

    def _scan(self, value, pending: list[str], depth: int = 0) -> None:
        self._charge(32 + (len(value) if isinstance(value, str) else 0))
        if depth > 80:
            raise ContractError("Contract complexity limit exceeded")
        if isinstance(value, dict):
            for key, item in value.items():
                if not isinstance(key, str):
                    raise ContractError("Invalid contract key")
                self.remaining -= len(key)
                if key in ("$dynamicRef", "$recursiveRef"):
                    raise ContractError("Unsupported reference type")
                if key == "$ref":
                    ref = _name(item)
                    if not (ref.startswith("#") or self.google and re.fullmatch(r"[\w.-]+", ref)):
                        raise ContractError("External references are unsupported")
                    pending.append(ref)
                self._scan(item, pending, depth + 1)
        elif isinstance(value, list):
            for item in value:
                self._scan(item, pending, depth + 1)
        elif isinstance(value, float) and not math.isfinite(value):
            raise ContractError("Invalid contract number")
        elif value is not None and not isinstance(value, (str, int, float)):
            raise ContractError("Invalid contract value")

    def _resolve(self, ref: str, root: dict | None = None):
        if self.google and not ref.startswith("#"):
            return _object(self.root.get("schemas"))[ref]
        if not ref.startswith("#") or re.search("%(?![0-9A-Fa-f]{2})", ref):
            raise ContractError("Invalid local reference")
        pointer = unquote(ref[1:], errors="strict")
        value = self.root if root is None else root
        if not pointer:
            return value
        if not pointer.startswith("/") or re.search(r"~(?![01])", pointer):
            raise ContractError("Invalid local reference")
        for token in pointer[1:].split("/"):
            key = token.replace("~1", "/").replace("~0", "~")
            if isinstance(value, list) and re.fullmatch("0|[1-9][0-9]*", key):
                value = value[int(key)]
            else:
                value = _object(value)[key]
        return value

    def expand(self, value: dict) -> dict:
        """Resolve path items and parameters before applying inheritance rules."""
        seen = set()
        while "$ref" in value:
            ref = value["$ref"]
            if ref in seen or len(seen) >= 80:
                raise ContractError("Invalid reference chain")
            seen.add(ref)
            target = _object(self._resolve(ref))
            self._charge(32 * (len(target) + len(value)))
            value = {**target, **{k: v for k, v in value.items() if k != "$ref"}}
        return value

    def digest(self, value, *, root: dict | None = None) -> str:
        pending: list[str] = []
        self._scan(value, pending)
        reachable = {}
        while pending:
            ref = pending.pop()
            if ref not in reachable:
                target = self._resolve(ref, root)
                if not isinstance(target, (dict, bool)):
                    raise ContractError("Invalid reference target")
                reachable[ref] = target
                self._scan(target, pending)
        canonical = json.dumps([value, reachable], sort_keys=True, allow_nan=False, separators=(",", ":"))
        return hashlib.sha256(canonical.encode()).hexdigest()

    def fields(self, **fields) -> dict[str, str]:
        return {key: self.digest(value) for key, value in fields.items()}


_VERBS = {"get", "head", "post", "put", "delete", "patch", "options", "trace", "query"}


def _parameters(refs: _References, path: dict, operation: dict) -> tuple[list, list]:
    merged = {}
    for level in (path, operation):
        for item in _array(level.get("parameters", [])):
            param = refs.expand(_object(item))
            merged[_name(param.get("in")), _name(param.get("name"))] = param
    parameters, body = [], []
    for (location, _), param in sorted(merged.items()):
        (body if location in ("body", "formData") else parameters).append(param)
    return parameters, body


def _openapi(doc: dict, refs: _References):
    swagger = doc.get("swagger") == "2.0"
    if not swagger and not re.fullmatch(r"3\.\d+\.\d+", doc.get("openapi", "")):
        raise ContractError("Unsupported OpenAPI version")
    if swagger:
        schemes = _object(doc.get("securityDefinitions", {}))
    else:
        schemes = _object(_object(doc.get("components", {})).get("securitySchemes", {}))
    for path, raw in _object(doc.get("paths")).items():
        if path.startswith("x-"):
            continue
        if not _name(path).startswith("/"):
            raise ContractError("Invalid OpenAPI path")
        item = refs.expand(_object(raw))
        if not _VERBS.intersection(item):
            raise ContractError("Missing OpenAPI operations")
        for verb, operation in item.items():
            if verb in ("summary", "description", "servers", "parameters") or verb.startswith("x-"):
                continue
            if verb not in _VERBS or not _object(operation):
                raise ContractError("Invalid OpenAPI operation")
            # Curated operation inventories can have just a summary.
            responses = _object(operation.get("responses", {}))
            if not responses:
                if set(operation) != {"summary"} or not isinstance(operation["summary"], str) or not operation["summary"]:
                    raise ContractError("Missing OpenAPI responses")
            for response in responses.values():
                _object(response)
            parameters, body = _parameters(refs, item, operation)
            request = _object(operation.get("requestBody", {}))
            requirements = _array(operation.get("security", doc.get("security", [])))
            used = {}
            for entry in requirements:
                for name, scopes in _object(entry).items():
                    _array(scopes)
                    used[name] = _object(schemes[name])
            if swagger:
                servers = [_select(doc, "host", "basePath"), operation.get("schemes", doc.get("schemes", []))]
                request = [body, operation.get("consumes", doc.get("consumes", []))]
                responses = [responses, operation.get("produces", doc.get("produces", []))]
            else:
                if body:
                    raise ContractError("Invalid OpenAPI body parameter")
                servers = _array(operation.get("servers", item.get("servers", doc.get("servers", []))))
                for server in servers:
                    _name(_object(server).get("url"))
            yield f"{verb.upper()} {path}", refs.fields(
                parameters=parameters, requestBody=request, responses=responses,
                security=[requirements, used], servers=servers, operationId=operation.get("operationId"),
                description=[_select(node, "summary", "description") for node in (item, operation)],
                annotations=_select(operation, "deprecated", "tags", "callbacks"),
            )


def _google(doc: dict, refs: _References):
    if doc.get("discoveryVersion") != "v1" or doc.get("kind", "discovery#restDescription") != "discovery#restDescription":
        raise ContractError("Unsupported Google Discovery document")
    servers = _select(doc, "rootUrl", "baseUrl", "basePath", "servicePath", "mtlsRootUrl")
    common = _object(doc.get("parameters", {}))
    declared = _object(_object(_object(doc.get("auth", {})).get("oauth2", {})).get("scopes", {}))
    pending = [doc]
    while pending:
        resource = pending.pop()
        methods = _object(resource.get("methods", {}))
        children = _object(resource.get("resources", {}))
        if not methods and not children:
            raise ContractError("Missing Google methods")
        pending.extend(_object(child) for child in children.values())
        for raw in methods.values():
            method = _object(raw)
            scopes = sorted(_name(s) for s in _array(method.get("scopes", [])))
            yield _name(method.get("id")), refs.fields(
                path=[_name(method.get("path")), method.get("flatPath")],
                httpMethod=_name(method.get("httpMethod")), servers=servers,
                parameters=[{**common, **_object(method.get("parameters", {}))}, method.get("parameterOrder")],
                request=[_object(method.get("request", {})), method.get("mediaUpload")],
                response=_object(method.get("response", {})),
                scopes=[scopes, {s: declared.get(s) for s in scopes}],
                description=method.get("description"),
                annotations=_select(method, "deprecated", "supportsMediaDownload", "supportsMediaUpload",
                                    "supportsSubscription", "useMediaDownloadService"),
            )


def _mcp(doc: dict, refs: _References):
    result = _object(doc.get("result", doc))
    tools = _array(result.get("tools"))
    require_complete(result, len(tools))
    for raw in tools:
        tool = _object(raw)
        fields = refs.fields(description=_select(tool, "title", "description"),
                             annotations=[_object(tool.get("annotations", {})), tool.get("execution")])
        for key in ("inputSchema", "outputSchema"):
            if key == "outputSchema" and key not in tool:
                fields[key] = refs.digest(None)
                continue
            schema = _object(tool.get(key))
            if schema.get("type") != "object":
                raise ContractError("Invalid MCP tool schema")
            _object(schema.get("properties", {}))
            _array(schema.get("required", []))
            # Each MCP schema is a standalone JSON Schema, with its own pointer root.
            direct = {k: v for k, v in schema.items() if k not in ("$defs", "definitions")}
            fields[key] = refs.digest(direct, root=schema)
        yield _name(tool.get("name")), fields


def contracts(kind: str, document: dict) -> dict[str, dict[str, str]]:
    """Return SHA-256 field digests keyed by stable operation name. Never fetch references."""
    try:
        parse = {"openapi": _openapi, "google": _google, "mcp": _mcp}.get(kind)
        if parse is None:
            raise ContractError("Unsupported contract kind")
        require_complete(_object(document))
        refs = _References(document, google=kind == "google")
        refs._scan(document, [])
        result = {}
        for name, fields in parse(document, refs):
            if name in result:
                raise ContractError("Duplicate operation identifier")
            if len(result) >= 10000:
                raise ContractError("Too many operations")
            result[name] = fields
        if not result:
            raise ContractError("Empty source snapshot")
        require_complete(document, len(result))
        return result
    except ContractError:
        raise
    except (KeyError, IndexError, TypeError, ValueError, RecursionError, OverflowError):
        raise ContractError("Invalid contract or unresolved reference") from None
