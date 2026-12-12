"""Lazy tool catalog for progressive disclosure.

This module scans configured tool packages on disk using AST to build a catalog
of available tools without importing them. Tools are identified by the
`@register_tool` decorator.

The catalog supports text search and detail levels for context-efficient
tool discovery.
"""

from __future__ import annotations

import ast
from functools import lru_cache
import importlib.util
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from threading import RLock
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple, Union

from .config import get_setting
from .tool_policy import (
    CLASS_ADMIN, CLASS_DESTRUCTIVE, CLASS_READ, CLASS_UTILITY, CLASS_WRITE,
    ToolPolicy,
    classify_tool_name,
    namespace_for_tool,
)


TOOL_PACKAGES_ENV = "NEXUS_TOOL_PACKAGES"
CATALOG_IMMUTABLE_ENV = "NEXUS_CATALOG_IMMUTABLE"
NAMESPACE_METADATA_VARIABLE = "NEXUS_NAMESPACES"
MAX_NAMESPACE_DESCRIPTION_LENGTH = 240
DEFAULT_TOOL_PACKAGES: Tuple[str, ...] = ()
REPO_ROOT = Path(__file__).resolve().parents[1]
LOCAL_TOOL_PACKS_ROOT = REPO_ROOT / "tool_packs"
LEGACY_ALL_PACKAGES_ALIASES = frozenset({"tools"})
FIRST_PARTY_TOOL_PACK_ORDER: Tuple[str, ...] = (
    "nexus_tools_jira",
    "nexus_tools_n8n",
    "nexus_tools_radarr",
    "nexus_tools_sonarr",
    "nexus_tools_tautulli",
    "nexus_tools_starling",
    "nexus_tools_agent_memory",
)


@dataclass(frozen=True)
class ToolSpec:
    """Metadata for a tool discovered on disk but not yet imported."""

    name: str
    module: str
    description: str
    signature: str
    examples: Tuple[str, ...] = ()
    tool_class: str = "read"
    # If set, this ToolSpec name is an alias for the canonical tool name.
    alias_of: Optional[str] = None
    # An inferred name is a discovery hint, not a grant to a limited caller.
    class_inferred: bool = False


@dataclass(frozen=True)
class CatalogProblem:
    """Non-fatal problem encountered while building the tool catalog."""

    code: str
    message: str
    package: Optional[str] = None
    path: Optional[str] = None


@dataclass(frozen=True)
class NamespaceMetadata:
    """Literal namespace metadata discovered from a tool package initializer."""

    name: str
    display_name: str
    description: str


@dataclass(frozen=True)
class ToolNamespace:
    """Policy-filtered summary for one canonical tool namespace."""

    name: str
    display_name: str
    description: str
    tool_count: int


_CATALOG_LOCK = RLock()
_IMMUTABLE_PACKAGES: Optional[Tuple[str, ...]] = None
_CATALOG: Optional[Dict[str, ToolSpec]] = None
_CATALOG_PROBLEMS: Tuple[CatalogProblem, ...] = ()
_NAMESPACE_METADATA: Dict[str, NamespaceMetadata] = {}
_NAMESPACE_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_DISCOVERY_VERBS = ("get", "create", "update", "delete", "set", "head")
_STOPWORDS = {
    "a",
    "all",
    "an",
    "for",
    "from",
    "i",
    "in",
    "is",
    "items",
    "me",
    "most",
    "of",
    "on",
    "please",
    "show",
    "the",
    "to",
    "what",
}
_TOKEN_NORMALIZATIONS = {
    "display": "get",
    "fetch": "get",
    "films": "movie",
    "issues": "issue",
    "latest": "recent",
    "list": "get",
    "members": "user",
    "movies": "movie",
    "plays": "play",
    "played": "play",
    "playing": "play",
    "recently": "recent",
    "rerun": "retry",
    "reruns": "retry",
    "shows": "series",
    "statuses": "status",
    "tickets": "issue",
    "transitions": "transition",
    "users": "user",
    "watched": "watch",
    "watching": "watch",
    "workflows": "workflow",
}
_TOKEN_EXPANSIONS = {
    "activity": {"stream", "session", "watch"},
    "episode": {"episodes", "series"},
    "execution": {"retry", "run"},
    "get": {"list", "show", "fetch"},
    "history": {"play", "playback", "watch", "recent"},
    "item": {"media", "movie", "episode", "series"},
    "issue": {"status", "transition", "ticket"},
    "lookup": {"search", "find"},
    "missing": {"wanted"},
    "movie": {"media", "lookup"},
    "play": {"history", "playback", "watch"},
    "queue": {"status", "download"},
    "recent": {"history", "latest", "last"},
    "retry": {"execution", "run"},
    "series": {"show", "episode"},
    "status": {"state", "transition"},
    "stream": {"activity", "session", "watch"},
    "user": {"users", "member", "account"},
    "watch": {"history", "play", "playback", "activity", "stream", "session"},
    "workflow": {"automation", "node"},
}
_SERVICE_ALIASES = {
    "jira": {"jira", "issue", "ticket"},
    "n8n": {"n8n", "workflow", "execution", "credential", "project"},
    "radarr": {"radarr", "movie", "movies"},
    "sonarr": {"sonarr", "series", "episode", "episodes", "show", "shows"},
    "tautulli": {"tautulli", "plex", "stream", "streams"},
}
_QUERY_INTENTS = (
    ({"current", "watch"}, {"activity", "stream", "session"}, {"recently", "added"}),
    ({"who", "watch"}, {"activity", "stream", "session", "user"}, set()),
    ({"recent", "watch"}, {"history", "play", "playback"}, {"recently", "added"}),
    ({"recent", "play"}, {"history", "play", "playback"}, {"recently", "added"}),
    ({"missing", "episode"}, {"wanted", "missing", "series", "episode"}, set()),
    ({"missing", "movie"}, {"wanted", "missing", "movie"}, set()),
    ({"queue", "status"}, {"queue", "status"}, set()),
    ({"add", "node"}, {"add", "node", "workflow"}, set()),
    ({"create", "workflow"}, {"create", "workflow"}, set()),
    ({"retry", "execution"}, {"retry", "execution"}, set()),
    ({"issue", "status"}, {"issue", "status", "transition"}, set()),
    ({"user", "get"}, {"user", "users", "get"}, set()),
)
_VERB_TOKENS = {"get", "create", "update", "delete", "set", "add", "retry", "lookup"}
_READ_INTENT_TOKENS = {"get", "history", "status", "watch", "play", "activity", "queue"}
_WRITE_VERBS = {"create", "update", "delete", "set", "add"}
_SPECIFICITY_PENALTIES = {
    "action": 10,
    "all": 8,
    "bulk": 10,
    "by": 6,
    "detail": 8,
    "details": 8,
    "editor": 10,
    "folder": 8,
    "history": 9,
    "id": 10,
    "imdb": 12,
    "schema": 10,
    "test": 10,
    "testall": 12,
    "tmdb": 12,
    "upload": 10,
}


@dataclass(frozen=True)
class _FileCacheEntry:
    fingerprint: Tuple[int, int]  # (mtime_ns, size)
    specs: Tuple[ToolSpec, ...]
    problems: Tuple[CatalogProblem, ...]


@dataclass(frozen=True)
class _NamespaceMetadataCacheEntry:
    fingerprint: Tuple[int, int]  # (mtime_ns, size)
    metadata: Tuple[NamespaceMetadata, ...]
    problems: Tuple[CatalogProblem, ...]


_FILE_CACHE: Dict[str, _FileCacheEntry] = {}
_NAMESPACE_METADATA_CACHE: Dict[Tuple[str, str], _NamespaceMetadataCacheEntry] = {}


def get_tool_package_names() -> Sequence[str]:
    """Return configured tool package names.

    Reads comma-separated names from NEXUS_TOOL_PACKAGES. Defaults to no tool packs.
    """

    raw = (get_setting(TOOL_PACKAGES_ENV) or "").strip()
    if not raw:
        return DEFAULT_TOOL_PACKAGES
    names = [name.strip() for name in raw.split(",") if name.strip()]
    expanded = _expand_tool_package_names(names)
    return tuple(expanded) or DEFAULT_TOOL_PACKAGES


def get_catalog(*, refresh: bool = False) -> Dict[str, ToolSpec]:
    """Reuse immutable image metadata, never caller-specific grants.

    Source checkouts keep incremental file refreshes by default. A production
    image can opt out of per-call scans until restart or a package list change.
    """

    global _CATALOG, _IMMUTABLE_PACKAGES
    with _CATALOG_LOCK:
        immutable = (get_setting(CATALOG_IMMUTABLE_ENV) or "").strip().lower() in {
            "1", "yes", "true", "on",
        }
        packages = tuple(get_tool_package_names()) if immutable else None
        if (
            _CATALOG is None
            or packages != _IMMUTABLE_PACKAGES
            or (refresh and not immutable)
        ):
            _CATALOG = build_catalog()
            _IMMUTABLE_PACKAGES = packages
        return _CATALOG


def get_catalog_problems(*, refresh: bool = False) -> Tuple[CatalogProblem, ...]:
    """Return non-fatal problems seen during the most recent catalog build."""

    with _CATALOG_LOCK:
        get_catalog(refresh=refresh)
        return _CATALOG_PROBLEMS


def get_catalog_diagnostics(*, refresh: bool = False) -> Dict[str, List[str]]:
    """Return a simplified warning view for client-facing responses."""

    problems = get_catalog_problems(refresh=refresh)
    return {"warnings": [problem.message for problem in problems]}


def build_catalog() -> Dict[str, ToolSpec]:
    """Scan all configured packages and build a name->ToolSpec catalog."""

    global _CATALOG_PROBLEMS, _NAMESPACE_METADATA

    catalog: Dict[str, ToolSpec] = {}
    namespace_metadata: Dict[str, NamespaceMetadata] = {}
    duplicates: List[Tuple[str, str, str]] = []
    problems: List[CatalogProblem] = []
    seen_files: Set[str] = set()
    seen_metadata_files: Set[Tuple[str, str]] = set()
    package_names = tuple(get_tool_package_names())

    _ensure_tool_pack_paths(package_names)

    for package_name in package_names:
        spec = importlib.util.find_spec(package_name)
        if spec is None or spec.submodule_search_locations is None:
            problems.append(
                CatalogProblem(
                    code="missing_package",
                    message=f"Configured tool package '{package_name}' could not be found.",
                    package=package_name,
                )
            )
            continue

        package_metadata_names: Set[str] = set()
        package_tool_namespaces: Set[str] = set()
        package_namespace_problem_codes: Set[str] = set()
        for location in spec.submodule_search_locations:
            package_path = Path(location)
            seen_metadata_files.add(
                (package_name, str(package_path / "__init__.py"))
            )
            problems_before_metadata = len(problems)
            for metadata in scan_namespace_metadata(
                package_name,
                package_path,
                problems=problems,
            ):
                package_metadata_names.add(metadata.name)
                existing_metadata = namespace_metadata.get(metadata.name)
                if existing_metadata is not None and existing_metadata != metadata:
                    problems.append(
                        CatalogProblem(
                            code="conflicting_namespace_metadata",
                            message=(
                                f"Tool package '{package_name}' declares conflicting metadata "
                                f"for namespace '{metadata.name}'; using the first declaration."
                            ),
                            package=package_name,
                            path=str(package_path / "__init__.py"),
                        )
                    )
                    continue
                namespace_metadata.setdefault(metadata.name, metadata)
            package_namespace_problem_codes.update(
                problem.code
                for problem in problems[problems_before_metadata:]
                if problem.package == package_name
            )

            for tool_spec in scan_package(
                package_name,
                package_path,
                seen_files=seen_files,
                problems=problems,
            ):
                if tool_spec.alias_of is None:
                    namespace = namespace_for_tool(tool_spec.name)
                    if namespace:
                        package_tool_namespaces.add(namespace)
                existing = catalog.get(tool_spec.name)
                if existing is not None:
                    duplicates.append((tool_spec.name, existing.module, tool_spec.module))
                    continue
                catalog[tool_spec.name] = tool_spec

        if package_namespace_problem_codes & {
            "missing_namespace_metadata",
            "malformed_namespace_metadata",
        }:
            continue
        for namespace in sorted(package_tool_namespaces - package_metadata_names):
            problems.append(
                CatalogProblem(
                    code="missing_namespace_metadata",
                    message=(
                        f"Tool package '{package_name}' has no usable namespace metadata "
                        f"for '{namespace}'; using inferred namespace metadata."
                    ),
                    package=package_name,
                )
            )

    if duplicates:
        lines = [
            f"  - {name}: {old_module} vs {new_module}"
            for name, old_module, new_module in duplicates
        ]
        raise ValueError(
            "Duplicate tool names found across packages:\n" + "\n".join(lines)
        )

    # Drop cache entries for deleted/unseen files.
    stale = [path for path in _FILE_CACHE.keys() if path not in seen_files]
    for path in stale:
        _FILE_CACHE.pop(path, None)
    stale_metadata = [
        path for path in _NAMESPACE_METADATA_CACHE.keys() if path not in seen_metadata_files
    ]
    for path in stale_metadata:
        _NAMESPACE_METADATA_CACHE.pop(path, None)

    _NAMESPACE_METADATA = namespace_metadata
    _CATALOG_PROBLEMS = tuple(problems)
    return catalog


def _expand_tool_package_names(names: Sequence[str]) -> List[str]:
    expanded: List[str] = []
    seen: Set[str] = set()

    for name in names:
        if name in LEGACY_ALL_PACKAGES_ALIASES:
            candidates = discover_local_tool_packages()
        else:
            candidates = (name,)

        for candidate in candidates:
            normalized = candidate.strip()
            if not normalized or normalized in seen:
                continue
            expanded.append(normalized)
            seen.add(normalized)

    return expanded


def discover_local_tool_packages(tool_packs_root: Path = LOCAL_TOOL_PACKS_ROOT) -> Tuple[str, ...]:
    """Return first-party tool package roots available in the local monorepo."""

    if not tool_packs_root.exists():
        return ()

    discovered: List[str] = []
    for package_root in tool_packs_root.iterdir():
        if not package_root.is_dir():
            continue
        package_name = package_root.name
        if not package_name.startswith("nexus_tools_"):
            continue
        if not (package_root / "pyproject.toml").exists():
            continue
        if not (package_root / package_name / "__init__.py").exists():
            continue
        discovered.append(package_name)

    preferred_index = {
        package_name: index for index, package_name in enumerate(FIRST_PARTY_TOOL_PACK_ORDER)
    }
    package_names = sorted(
        discovered,
        key=lambda name: (preferred_index.get(name, len(FIRST_PARTY_TOOL_PACK_ORDER)), name),
    )
    return tuple(package_names)


def _ensure_tool_pack_paths(package_names: Sequence[str]) -> None:
    """Expose local monorepo tool packs on sys.path when available."""

    if not package_names or not LOCAL_TOOL_PACKS_ROOT.exists():
        return

    for package_name in package_names:
        package_root = LOCAL_TOOL_PACKS_ROOT / package_name
        if not package_root.is_dir():
            continue
        if not (package_root / package_name / "__init__.py").exists():
            continue
        package_root_s = str(package_root)
        if package_root_s not in sys.path:
            sys.path.insert(0, package_root_s)


def scan_namespace_metadata(
    package_name: str,
    package_path: Path,
    *,
    problems: Optional[List[CatalogProblem]] = None,
) -> Tuple[NamespaceMetadata, ...]:
    """Read literal ``NEXUS_NAMESPACES`` metadata without importing the package."""

    initializer = package_path / "__init__.py"
    try:
        st = initializer.stat()
    except OSError:
        local_problems: List[CatalogProblem] = []
        _append_namespace_problem(
            local_problems,
            code="missing_namespace_metadata",
            package_name=package_name,
            initializer=initializer,
            reason=f"{initializer} could not be read",
        )
        if problems is not None:
            problems.extend(local_problems)
        return ()

    fingerprint = (getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)), st.st_size)
    cache_key = (package_name, str(initializer))
    cached = _NAMESPACE_METADATA_CACHE.get(cache_key)
    if cached is not None and cached.fingerprint == fingerprint:
        if problems is not None:
            problems.extend(cached.problems)
        return cached.metadata

    local_problems = []
    metadata = _scan_namespace_metadata_uncached(
        package_name,
        package_path,
        problems=local_problems,
    )
    _NAMESPACE_METADATA_CACHE[cache_key] = _NamespaceMetadataCacheEntry(
        fingerprint=fingerprint,
        metadata=metadata,
        problems=tuple(local_problems),
    )
    if problems is not None:
        problems.extend(local_problems)
    return metadata


def _scan_namespace_metadata_uncached(
    package_name: str,
    package_path: Path,
    *,
    problems: Optional[List[CatalogProblem]] = None,
) -> Tuple[NamespaceMetadata, ...]:
    initializer = package_path / "__init__.py"
    try:
        source = initializer.read_text(encoding="utf-8")
    except OSError:
        _append_namespace_problem(
            problems,
            code="missing_namespace_metadata",
            package_name=package_name,
            initializer=initializer,
            reason=f"{initializer} could not be read",
        )
        return ()

    try:
        tree = ast.parse(source, filename=str(initializer))
    except SyntaxError as exc:
        line = f"{exc.lineno}:{exc.offset}" if exc.lineno is not None else "?"
        _append_namespace_problem(
            problems,
            code="malformed_namespace_metadata",
            package_name=package_name,
            initializer=initializer,
            reason=f"package initializer has a syntax error at {line}: {exc.msg}",
        )
        return ()

    values: List[ast.AST] = []
    for node in tree.body:
        if isinstance(node, ast.Assign):
            if any(
                isinstance(target, ast.Name)
                and target.id == NAMESPACE_METADATA_VARIABLE
                for target in node.targets
            ):
                values.append(node.value)
        elif (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == NAMESPACE_METADATA_VARIABLE
            and node.value is not None
        ):
            values.append(node.value)

    if not values:
        _append_namespace_problem(
            problems,
            code="missing_namespace_metadata",
            package_name=package_name,
            initializer=initializer,
            reason=f"{NAMESPACE_METADATA_VARIABLE} is not declared",
        )
        return ()
    if len(values) > 1:
        _append_namespace_problem(
            problems,
            code="malformed_namespace_metadata",
            package_name=package_name,
            initializer=initializer,
            reason=f"{NAMESPACE_METADATA_VARIABLE} must be declared exactly once",
        )
        return ()

    try:
        payload = ast.literal_eval(values[0])
    except (ValueError, TypeError, SyntaxError):
        _append_namespace_problem(
            problems,
            code="malformed_namespace_metadata",
            package_name=package_name,
            initializer=initializer,
            reason=f"{NAMESPACE_METADATA_VARIABLE} must be a literal list of dictionaries",
        )
        return ()

    if not isinstance(payload, list):
        _append_namespace_problem(
            problems,
            code="malformed_namespace_metadata",
            package_name=package_name,
            initializer=initializer,
            reason=f"{NAMESPACE_METADATA_VARIABLE} must be a list",
        )
        return ()

    metadata: List[NamespaceMetadata] = []
    seen_names: Set[str] = set()
    required_keys = {"name", "display_name", "description"}
    for index, item in enumerate(payload):
        reason = _namespace_metadata_item_error(item, required_keys=required_keys)
        if reason is None:
            name = item["name"].strip()
            if name in seen_names:
                reason = f"entry {index} duplicates namespace '{name}'"
            else:
                seen_names.add(name)
        if reason is not None:
            _append_namespace_problem(
                problems,
                code="malformed_namespace_metadata",
                package_name=package_name,
                initializer=initializer,
                reason=reason,
            )
            continue

        metadata.append(
            NamespaceMetadata(
                name=item["name"].strip(),
                display_name=item["display_name"].strip(),
                description=item["description"].strip(),
            )
        )

    return tuple(metadata)


def _namespace_metadata_item_error(
    item: object,
    *,
    required_keys: Set[str],
) -> Optional[str]:
    if not isinstance(item, dict):
        return "each namespace entry must be a dictionary"
    if set(item) != required_keys:
        return (
            "each namespace entry must contain exactly name, display_name, and description"
        )
    if not all(isinstance(item[key], str) for key in required_keys):
        return "namespace entry fields must all be strings"

    name = item["name"].strip()
    display_name = item["display_name"].strip()
    description = item["description"].strip()
    if not _NAMESPACE_NAME_RE.fullmatch(name):
        return f"namespace name '{name}' is not canonical"
    if not display_name or "\n" in display_name or "\r" in display_name:
        return "display_name must be a non-empty single line"
    if not description or "\n" in description or "\r" in description:
        return "description must be a non-empty single line"
    if len(description) > MAX_NAMESPACE_DESCRIPTION_LENGTH:
        return (
            f"description exceeds {MAX_NAMESPACE_DESCRIPTION_LENGTH} characters"
        )
    return None


def _append_namespace_problem(
    problems: Optional[List[CatalogProblem]],
    *,
    code: str,
    package_name: str,
    initializer: Path,
    reason: str,
) -> None:
    if problems is None:
        return
    problems.append(
        CatalogProblem(
            code=code,
            message=(
                f"Tool package '{package_name}' has no usable namespace metadata "
                f"({reason}); using inferred namespace metadata."
            ),
            package=package_name,
            path=str(initializer),
        )
    )


def scan_package(
    package_name: str,
    package_path: Path,
    *,
    seen_files: Optional[Set[str]] = None,
    problems: Optional[List[CatalogProblem]] = None,
) -> Iterable[ToolSpec]:
    """Yield ToolSpec objects discovered inside *package_path*."""

    for file_path in package_path.rglob("*.py"):
        if file_path.name == "__init__.py":
            continue
        if file_path.name.startswith("test_") or file_path.name.endswith("_test.py"):
            continue
        if seen_files is not None:
            seen_files.add(str(file_path))
        yield from scan_file(
            package_name,
            package_path,
            file_path,
            problems=problems,
        )


def scan_file(
    package_name: str,
    package_root: Path,
    file_path: Path,
    *,
    problems: Optional[List[CatalogProblem]] = None,
) -> Iterable[ToolSpec]:
    """Parse a single file and yield any ToolSpec definitions found."""

    try:
        st = file_path.stat()
    except OSError:
        return []

    fingerprint = (getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)), st.st_size)
    cache_key = str(file_path)
    cached = _FILE_CACHE.get(cache_key)
    if cached is None or cached.fingerprint != fingerprint:
        local_problems: List[CatalogProblem] = []
        specs = _scan_file_uncached(
            package_name,
            package_root,
            file_path,
            problems=local_problems,
        )
        cached = _FileCacheEntry(
            fingerprint=fingerprint, specs=tuple(specs), problems=tuple(local_problems),
        )
        _FILE_CACHE[cache_key] = cached
    if problems is not None:
        problems.extend(cached.problems)
    return list(cached.specs)


def _scan_file_uncached(
    package_name: str,
    package_root: Path,
    file_path: Path,
    *,
    problems: Optional[List[CatalogProblem]] = None,
) -> Iterable[ToolSpec]:
    """Uncached scan of a single file (used by scan_file cache wrapper)."""

    try:
        source = file_path.read_text(encoding="utf-8")
    except OSError:
        if problems is not None:
            problems.append(
                CatalogProblem(
                    code="read_error",
                    message=f"Failed to read tool file: {file_path}",
                    package=package_name,
                    path=str(file_path),
                )
            )
        return []

    try:
        tree = ast.parse(source, filename=str(file_path))
    except SyntaxError as exc:
        if problems is not None:
            line = f"{exc.lineno}:{exc.offset}" if exc.lineno is not None else "?"
            problems.append(
                CatalogProblem(
                    code="syntax_error",
                    message=f"Syntax error at {line}: {exc.msg}",
                    package=package_name,
                    path=str(file_path),
                )
            )
        return []

    module_path = module_name_for_file(package_name, package_root, file_path)

    specs: List[ToolSpec] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and has_register_tool_decorator(node):
            decorator_meta = extract_decorator_metadata(node)
            base_name = decorator_meta.name or node.name
            namespace = (decorator_meta.namespace or "").strip()
            tool_name = f"{namespace}.{base_name}" if namespace else base_name
            docstring = decorator_meta.description or (ast.get_docstring(node) or "")
            signature = signature_from_ast(node, source)
            examples = tuple(decorator_meta.examples or ())
            canonical = ToolSpec(
                name=tool_name,
                module=module_path,
                description=docstring.strip(),
                signature=signature,
                examples=examples,
                tool_class=decorator_meta.tool_class or classify_tool_name(tool_name),
                class_inferred=not decorator_meta.tool_class,
                alias_of=None,
            )
            specs.append(canonical)

            for alias in list(decorator_meta.aliases or ()):
                alias_name = (alias or "").strip()
                if not alias_name or alias_name == tool_name:
                    continue
                specs.append(
                    ToolSpec(
                        name=alias_name,
                        module=module_path,
                        description=canonical.description,
                        signature=canonical.signature,
                        examples=canonical.examples,
                        tool_class=canonical.tool_class,
                        alias_of=tool_name,
                        class_inferred=canonical.class_inferred,
                    )
                )

    return specs


def module_name_for_file(package_name: str, package_root: Path, file_path: Path) -> str:
    rel = file_path.relative_to(package_root).with_suffix("")
    parts = ".".join(rel.parts)
    return f"{package_name}.{parts}" if parts else package_name


@dataclass(frozen=True)
class DecoratorMetadata:
    name: Optional[str] = None
    namespace: Optional[str] = None
    description: Optional[str] = None
    examples: Optional[List[str]] = None
    tool_class: Optional[str] = None
    aliases: Optional[List[str]] = None


def has_register_tool_decorator(
    node: Union[ast.FunctionDef, ast.AsyncFunctionDef]
) -> bool:
    for decorator in node.decorator_list:
        if is_register_tool_decorator(decorator):
            return True
    return False


def is_register_tool_decorator(decorator: ast.expr) -> bool:
    if isinstance(decorator, ast.Call):
        decorator = decorator.func
    if isinstance(decorator, ast.Name):
        return decorator.id == "register_tool"
    if isinstance(decorator, ast.Attribute):
        return decorator.attr == "register_tool"
    return False


def extract_decorator_metadata(
    node: Union[ast.FunctionDef, ast.AsyncFunctionDef]
) -> DecoratorMetadata:
    for decorator in node.decorator_list:
        if isinstance(decorator, ast.Call) and is_register_tool_decorator(decorator):
            name = None
            namespace = None
            description = None
            examples: Optional[List[str]] = None
            tool_class = None
            aliases: Optional[List[str]] = None
            for keyword in decorator.keywords:
                if keyword.arg == "name":
                    name = literal_str(keyword.value)
                elif keyword.arg == "namespace":
                    namespace = literal_str(keyword.value)
                elif keyword.arg == "description":
                    description = literal_str(keyword.value)
                elif keyword.arg == "examples":
                    examples = literal_str_list(keyword.value)
                elif keyword.arg == "tool_class":
                    tool_class = literal_str(keyword.value)
                elif keyword.arg == "aliases":
                    aliases = literal_str_list(keyword.value)
            return DecoratorMetadata(
                name=name,
                namespace=namespace,
                description=description,
                examples=examples,
                tool_class=tool_class,
                aliases=aliases,
            )
    return DecoratorMetadata()


def literal_str(node: ast.AST) -> Optional[str]:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def literal_str_list(node: ast.AST) -> Optional[List[str]]:
    if isinstance(node, (ast.List, ast.Tuple)):
        items: List[str] = []
        for element in node.elts:
            value = literal_str(element)
            if value is not None:
                items.append(value)
        return items
    return None


def signature_from_ast(
    node: Union[ast.FunctionDef, ast.AsyncFunctionDef], source: str
) -> str:
    args = node.args

    parts: List[str] = []

    posonly = list(getattr(args, "posonlyargs", []))
    normal_pos = list(args.args)
    positional = posonly + normal_pos
    defaults = [None] * (len(positional) - len(args.defaults)) + list(args.defaults)

    for index, (arg, default) in enumerate(zip(positional, defaults)):
        parts.append(format_arg(arg, default, source))
        if posonly and index == len(posonly) - 1:
            parts.append("/")

    if args.vararg is not None:
        parts.append(format_vararg(args.vararg, source))
    elif args.kwonlyargs:
        parts.append("*")

    for arg, default in zip(args.kwonlyargs, args.kw_defaults):
        parts.append(format_arg(arg, default, source, kw_only=True))

    if args.kwarg is not None:
        parts.append(format_kwarg(args.kwarg, source))

    return f"({', '.join(parts)})"


def format_arg(
    arg: ast.arg,
    default: Optional[ast.expr],
    source: str,
    *,
    kw_only: bool = False,
) -> str:
    del kw_only
    text = arg.arg
    annotation = annotation_text(arg.annotation, source)
    if annotation:
        text += f": {annotation}"

    if default is not None:
        default_text = default_source(default, source)
        text += f"={default_text}"

    return text


def format_vararg(arg: ast.arg, source: str) -> str:
    text = f"*{arg.arg}"
    annotation = annotation_text(arg.annotation, source)
    if annotation:
        text += f": {annotation}"
    return text


def format_kwarg(arg: ast.arg, source: str) -> str:
    text = f"**{arg.arg}"
    annotation = annotation_text(arg.annotation, source)
    if annotation:
        text += f": {annotation}"
    return text


@lru_cache(maxsize=1)
def _source_lines(source: str) -> list[bytes]:
    # AST offsets count UTF-8 bytes. Do not split form feeds or Unicode line
    # separators. read_text normalizes CRLF and CR in pack source to LF.
    return source.encode("utf-8").split(b"\n")


def _source_segment(source: str, node: ast.expr) -> str | None:
    # Most annotations and defaults occupy a single line. Splitting the entire
    # module for each argument dominates discovery in generated tool packs.
    if (
        getattr(node, "lineno", None) is not None
        and node.lineno == node.end_lineno
        and node.end_col_offset is not None
        and "\r" not in source
    ):
        line = _source_lines(source)[node.lineno - 1]
        return line[node.col_offset:node.end_col_offset].decode("utf-8")
    return ast.get_source_segment(source, node)


def annotation_text(node: Optional[ast.expr], source: str) -> str:
    if node is None:
        return ""
    segment = _source_segment(source, node)
    return segment.strip() if segment else ""


def default_source(node: ast.expr, source: str) -> str:
    segment = _source_segment(source, node)
    if segment:
        return segment.strip()
    try:
        value = ast.literal_eval(node)
        return repr(value)
    except Exception:
        return "..."


def canonical_specs(specs: Iterable[ToolSpec]) -> List[ToolSpec]:
    """Return only canonical tool specs, excluding alias entries."""

    return [spec for spec in specs if spec.alias_of is None]


def canonical_name_for_spec(spec: ToolSpec) -> str:
    return spec.alias_of or spec.name


def get_canonical_spec(spec: ToolSpec, catalog: Dict[str, ToolSpec]) -> ToolSpec:
    if spec.alias_of is None:
        return spec
    return catalog[spec.alias_of]


def is_spec_allowed(
    spec: ToolSpec,
    *,
    policy: Optional[ToolPolicy],
    catalog: Dict[str, ToolSpec],
    allow_aliases: bool,
) -> bool:
    if spec.alias_of is not None and not allow_aliases:
        return False
    if policy is None or not policy.is_restricted:
        return True
    canonical = get_canonical_spec(spec, catalog)
    return policy.check_canonical(
        canonical.name,
        namespace=namespace_for_tool(canonical.name),
        tool_class=canonical.tool_class,
        class_inferred=canonical.class_inferred,
    )


def filter_specs_by_policy(
    specs: Iterable[ToolSpec],
    *,
    policy: Optional[ToolPolicy],
    catalog: Dict[str, ToolSpec],
    allow_aliases: bool,
) -> List[ToolSpec]:
    return [
        spec
        for spec in specs
        if is_spec_allowed(
            spec,
            policy=policy,
            catalog=catalog,
            allow_aliases=allow_aliases,
        )
    ]


def filter_catalog(
    catalog: Dict[str, ToolSpec],
    *,
    policy: Optional[ToolPolicy],
    allow_aliases: bool,
) -> Dict[str, ToolSpec]:
    return {
        spec.name: spec
        for spec in filter_specs_by_policy(
            catalog.values(),
            policy=policy,
            catalog=catalog,
            allow_aliases=allow_aliases,
        )
    }


def resolve_tool_request(
    name: str,
    *,
    catalog: Dict[str, ToolSpec],
    policy: Optional[ToolPolicy],
    allow_aliases: bool,
) -> ToolSpec:
    spec = catalog.get(name)
    if spec is None:
        raise KeyError(f"Unknown tool: {name}")
    if spec.alias_of is not None and not allow_aliases:
        raise KeyError(
            f"Tool '{name}' is not available in restricted mode; use canonical name '{spec.alias_of}'"
        )
    if not is_spec_allowed(
        spec,
        policy=policy,
        catalog=catalog,
        allow_aliases=allow_aliases,
    ):
        raise KeyError(f"Unknown tool: {name}")
    return spec


def discoverable_specs(
    specs: Iterable[ToolSpec],
    *,
    catalog: Optional[Dict[str, ToolSpec]] = None,
    include_aliases: bool = False,
    policy: Optional[ToolPolicy] = None,
) -> List[ToolSpec]:
    """Return the default agent-facing discovery surface."""

    if catalog is None:
        catalog = {spec.name: spec for spec in specs}
        spec_list = list(catalog.values())
    else:
        spec_list = list(specs)

    if not include_aliases:
        spec_list = canonical_specs(spec_list)

    spec_list = filter_specs_by_policy(
        spec_list,
        policy=policy,
        catalog=catalog,
        allow_aliases=include_aliases,
    )

    return [spec for spec in spec_list if _is_discoverable(spec, catalog)]


def list_catalog_namespaces(
    *,
    policy: Optional[ToolPolicy] = None,
    refresh: bool = False,
) -> List[ToolNamespace]:
    """Return policy-visible canonical namespace summaries sorted by name."""

    catalog = get_catalog(refresh=refresh)
    counts: Dict[str, int] = {}
    for spec in discoverable_specs(
        catalog.values(),
        include_aliases=False,
        catalog=catalog,
        policy=policy,
    ):
        namespace = namespace_for_tool(spec.name)
        if not namespace:
            continue
        counts[namespace] = counts.get(namespace, 0) + 1

    namespaces: List[ToolNamespace] = []
    for name in sorted(counts):
        metadata = _NAMESPACE_METADATA.get(name) or _fallback_namespace_metadata(name)
        namespaces.append(
            ToolNamespace(
                name=name,
                display_name=metadata.display_name,
                description=metadata.description,
                tool_count=counts[name],
            )
        )
    return namespaces


def _fallback_namespace_metadata(name: str) -> NamespaceMetadata:
    display_name = name.replace("_", " ").title()
    description = f"Tools provided by the {display_name} namespace."
    if len(description) > MAX_NAMESPACE_DESCRIPTION_LENGTH:
        description = "Tools provided by this namespace."
    return NamespaceMetadata(
        name=name,
        display_name=display_name,
        description=description,
    )


def _is_discoverable(spec: ToolSpec, catalog: Dict[str, ToolSpec]) -> bool:
    collapsed = _collapse_discovery_duplicate(spec.name)
    return collapsed == spec.name or collapsed not in catalog


def _collapse_discovery_duplicate(name: str) -> str:
    if "." not in name:
        return name
    namespace, base = name.split(".", 1)
    for verb in _DISCOVERY_VERBS:
        doubled = f"{verb}_{verb}_"
        if base.startswith(doubled):
            return f"{namespace}.{base[len(verb) + 1:]}"
    return name


def _tokenize_query(value: str) -> List[str]:
    return re.findall(r"[a-z0-9]+", value.lower())


def _tokenize_terms(value: str) -> Set[str]:
    return set(_tokenize_query(value))


def _normalize_query_tokens(tokens: Iterable[str]) -> List[str]:
    normalized: List[str] = []
    for token in tokens:
        mapped = _TOKEN_NORMALIZATIONS.get(token, token)
        if mapped in _STOPWORDS:
            continue
        normalized.append(mapped)
    return normalized


def _expanded_query_weights(query: str) -> Dict[str, float]:
    raw_tokens = _tokenize_query(query)
    normalized = _normalize_query_tokens(raw_tokens)
    weights: Dict[str, float] = {}

    for token in normalized:
        weights[token] = max(weights.get(token, 0.0), 1.0)
        for expanded in _TOKEN_EXPANSIONS.get(token, set()):
            weights[expanded] = max(weights.get(expanded, 0.0), 0.55)

    token_set = set(normalized)
    for required, boosted, _ in _QUERY_INTENTS:
        if required.issubset(token_set):
            for token in boosted:
                weights[token] = max(weights.get(token, 0.0), 0.95)

    return weights


def _query_services(query: str) -> Set[str]:
    raw_tokens = set(_tokenize_query(query))
    normalized_tokens = set(_normalize_query_tokens(raw_tokens))
    services: Set[str] = set()
    for namespace, aliases in _SERVICE_ALIASES.items():
        if raw_tokens & aliases or normalized_tokens & aliases:
            services.add(namespace)
    return services


def _query_verbs(query: str) -> Set[str]:
    return {token for token in _normalize_query_tokens(_tokenize_query(query)) if token in _VERB_TOKENS}


def _matched_intents(query: str) -> List[Tuple[Set[str], Set[str], Set[str]]]:
    token_set = set(_normalize_query_tokens(_tokenize_query(query)))
    return [intent for intent in _QUERY_INTENTS if intent[0].issubset(token_set)]


@dataclass(frozen=True)
class SearchPage:
    """One page of a ranked, policy-filtered tool search."""

    specs: Tuple[ToolSpec, ...]
    total_matches: int
    offset: int
    limit: int

    @property
    def has_more(self) -> bool:
        return self.offset + len(self.specs) < self.total_matches

    @property
    def next_offset(self) -> Optional[int]:
        return self.offset + len(self.specs) if self.has_more else None


def search_specs_page(
    specs: Iterable[ToolSpec],
    query: str = "",
    *,
    limit: int = 20,
    offset: int = 0,
    namespace: Optional[str] = None,
    tool_class: Optional[str] = None,
    include_aliases: bool = False,
    policy: Optional[ToolPolicy] = None,
    catalog: Optional[Dict[str, ToolSpec]] = None,
) -> SearchPage:
    """Search visible tools with exact filters and totals before pagination.

    ``namespace=None`` searches every namespace; ``namespace=""`` selects
    unnamespaced tools. Class filtering uses catalog metadata, not an execution
    permission. Each call searches its supplied catalog snapshot.
    """

    if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
        raise ValueError("limit must be a positive integer")
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise ValueError("offset must be a nonnegative integer")
    if not isinstance(query, str):
        raise ValueError("query must be a string")
    if namespace is not None and not isinstance(namespace, str):
        raise ValueError("namespace must be a string or None")
    if tool_class is not None and tool_class not in (
        CLASS_READ, CLASS_WRITE, CLASS_DESTRUCTIVE, CLASS_ADMIN, CLASS_UTILITY,
    ):
        raise ValueError("tool_class must be read, write, destructive, admin, utility, or None")

    spec_list = discoverable_specs(
        specs,
        include_aliases=include_aliases,
        catalog=catalog,
        policy=policy,
    )
    spec_list = [
        spec for spec in spec_list
        if (namespace is None or namespace_for_tool(spec.name) == namespace)
        and (tool_class is None or spec.tool_class == tool_class)
    ]

    q = query.strip().lower()
    if not q:
        matches = sorted(spec_list, key=lambda spec: spec.name)
    else:
        scored: List[Tuple[int, ToolSpec]] = []
        for spec in spec_list:
            score = score_spec(spec, q)
            if score > 0:
                scored.append((score, spec))

        scored.sort(key=lambda item: (-item[0], item[1].name))
        matches = [spec for _, spec in scored]

    return SearchPage(
        specs=tuple(matches[offset:offset + limit]),
        total_matches=len(matches),
        offset=offset,
        limit=limit,
    )


def namespace_counts(
    specs: Iterable[ToolSpec],
    *,
    policy: Optional[ToolPolicy] = None,
    catalog: Optional[Dict[str, ToolSpec]] = None,
) -> List[Dict[str, object]]:
    """Summarize namespaces using only canonical, discoverable, allowed tools."""

    counts: Dict[str, Dict[str, int]] = {}
    for spec in discoverable_specs(specs, policy=policy, catalog=catalog):
        namespace = namespace_for_tool(spec.name)
        classes = counts.setdefault(namespace, {})
        classes[spec.tool_class] = classes.get(spec.tool_class, 0) + 1
    return [
        {
            "namespace": namespace,
            "toolCount": sum(classes.values()),
            "classes": dict(sorted(classes.items())),
        }
        for namespace, classes in sorted(counts.items())
    ]


def search_catalog_page(
    query: str = "",
    *,
    limit: int = 20,
    offset: int = 0,
    namespace: Optional[str] = None,
    tool_class: Optional[str] = None,
    include_aliases: bool = False,
    policy: Optional[ToolPolicy] = None,
) -> SearchPage:
    """Refresh the catalog once and return one page of matching tools."""

    catalog = get_catalog(refresh=True)
    return search_specs_page(
        catalog.values(),
        query,
        limit=limit,
        offset=offset,
        namespace=namespace,
        tool_class=tool_class,
        include_aliases=include_aliases,
        policy=policy,
        catalog=catalog,
    )


def search_specs(
    specs: Iterable[ToolSpec],
    query: str = "",
    *,
    limit: int = 20,
    include_aliases: bool = False,
    policy: Optional[ToolPolicy] = None,
    catalog: Optional[Dict[str, ToolSpec]] = None,
    offset: int = 0,
    namespace: Optional[str] = None,
    tool_class: Optional[str] = None,
) -> List[ToolSpec]:
    """Return search matches as a list, preserving the legacy empty-limit behavior."""

    if isinstance(limit, int) and not isinstance(limit, bool) and limit <= 0:
        return []

    return list(search_specs_page(
        specs,
        query,
        limit=limit,
        offset=offset,
        namespace=namespace,
        tool_class=tool_class,
        include_aliases=include_aliases,
        policy=policy,
        catalog=catalog,
    ).specs)


def search_catalog(
    query: str = "",
    *,
    limit: int = 20,
    include_aliases: bool = False,
    policy: Optional[ToolPolicy] = None,
    offset: int = 0,
    namespace: Optional[str] = None,
    tool_class: Optional[str] = None,
) -> List[ToolSpec]:
    """Search the catalog and return best matches.

    By default, alias entries are excluded from search results to keep tool
    discovery output focused on canonical names. Alias names still exist in the
    catalog so `load_tool("old_name")` can remain backwards-compatible.
    """

    catalog = get_catalog(refresh=True)
    return search_specs(
        catalog.values(),
        query,
        limit=limit,
        offset=offset,
        namespace=namespace,
        tool_class=tool_class,
        include_aliases=include_aliases,
        policy=policy,
        catalog=catalog,
    )


def score_spec(spec: ToolSpec, query: str) -> int:
    name = spec.name.lower()
    module = spec.module.lower()
    description = spec.description.lower()
    examples = " ".join(spec.examples).lower()
    raw_tokens = _tokenize_query(query)
    if not raw_tokens:
        return 0

    name_terms = _tokenize_terms(name)
    description_terms = _tokenize_terms(description)
    example_terms = _tokenize_terms(examples)
    module_terms = _tokenize_terms(module)
    normalized_tokens = set(_normalize_query_tokens(raw_tokens))
    expanded_weights = _expanded_query_weights(query)
    services = _query_services(query)
    verbs = _query_verbs(query)
    intents = _matched_intents(query)
    namespace = spec.name.split(".", 1)[0] if "." in spec.name else ""

    score = 0
    if name == query:
        score += 200
    elif name.startswith(query):
        score += 140
    elif query in name:
        score += 100
    elif query in description:
        score += 80
    elif query in examples:
        score += 70
    elif query in module:
        score += 60

    if services and namespace in services:
        score += 120
    elif services:
        score -= 20

    matched_tokens = 0
    for token, weight in expanded_weights.items():
        token_score = 0.0
        if token in name_terms:
            token_score = 42.0 * weight
        elif token in description_terms:
            token_score = 24.0 * weight
        elif token in example_terms:
            token_score = 16.0 * weight
        elif token in module_terms:
            token_score = 12.0 * weight
        elif token in name:
            token_score = 8.0 * weight
        elif token in description:
            token_score = 6.0 * weight
        if token_score:
            matched_tokens += 1
            score += int(token_score)

    if matched_tokens >= len(normalized_tokens) and len(normalized_tokens) > 1:
        score += 25

    spec_verbs = name_terms & _VERB_TOKENS
    if verbs & spec_verbs:
        score += 22
    elif verbs & {"get"} and spec_verbs & _WRITE_VERBS:
        score -= 28
    elif verbs & _WRITE_VERBS and spec_verbs & {"get"}:
        score -= 14

    if verbs & {"get"} and normalized_tokens & _READ_INTENT_TOKENS and spec_verbs & _WRITE_VERBS:
        score -= 12

    for _, boosted_terms, penalty_terms in intents:
        if name_terms & boosted_terms:
            score += 28
        elif description_terms & boosted_terms:
            score += 18

        if penalty_terms and (name_terms | description_terms) & penalty_terms:
            score -= 36

    for token, penalty in _SPECIFICITY_PENALTIES.items():
        if token in name_terms and token not in expanded_weights:
            score -= penalty

    if _collapse_discovery_duplicate(spec.name) != spec.name:
        score -= 10
    if _is_generated_http_description(spec):
        score -= 8
    if _has_placeholder_examples(spec):
        score -= 5

    # Prefer semantic history tools over "recently added" when the query is about watching/playback.
    if normalized_tokens & {"watch", "play", "history"}:
        if {"recently", "added"} <= name_terms | description_terms:
            score -= 30
        if "history" in name_terms or "history" in description_terms:
            score += 20
        if "activity" in name_terms or "activity" in description_terms:
            score += 14

    return score


def _is_generated_http_description(spec: ToolSpec) -> bool:
    return bool(re.match(r"^(GET|POST|PUT|DELETE|PATCH|HEAD)\s+/", spec.description))


def _has_placeholder_examples(spec: ToolSpec) -> bool:
    return any("(...)" in example for example in spec.examples)


def spec_to_dict(
    spec: ToolSpec,
    *,
    detail_level: str = "summary",
    loaded: bool = False,
) -> Dict[str, object]:
    """Convert a ToolSpec into a JSON-serializable dict."""

    base: Dict[str, object] = {"name": spec.name, "module": spec.module}

    if detail_level == "name":
        return base

    description = spec.description.splitlines()[0] if spec.description else ""
    base.update(
        {
            "description": description,
            "signature": spec.signature,
            "toolClass": spec.tool_class,
            "loaded": loaded,
        }
    )
    if spec.alias_of is not None:
        base["aliasOf"] = spec.alias_of
    else:
        base["canonicalName"] = spec.name

    if detail_level == "full":
        base["description"] = spec.description
        base["examples"] = list(spec.examples)
        base["classInferred"] = spec.class_inferred

    return base


__all__ = [
    "CatalogProblem",
    "MAX_NAMESPACE_DESCRIPTION_LENGTH",
    "NAMESPACE_METADATA_VARIABLE",
    "NamespaceMetadata",
    "ToolNamespace",
    "ToolSpec",
    "canonical_name_for_spec",
    "canonical_specs",
    "discoverable_specs",
    "filter_catalog",
    "get_tool_package_names",
    "get_catalog",
    "get_catalog_diagnostics",
    "get_catalog_problems",
    "get_canonical_spec",
    "is_spec_allowed",
    "list_catalog_namespaces",
    "resolve_tool_request",
    "scan_namespace_metadata",
    "search_catalog",
    "search_specs",
    "score_spec",
    "spec_to_dict",
    "TOOL_PACKAGES_ENV",
]

__all__ += ["SearchPage", "search_specs_page", "namespace_counts", "search_catalog_page"]
