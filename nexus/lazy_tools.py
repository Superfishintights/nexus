"""Lazy Mapping wrapper for tool metadata used inside run_code.

This avoids eagerly converting every ToolSpec into a JSON-ish dict when building
the runner execution globals. Tool dicts are generated on demand and cached.
"""

from __future__ import annotations

from collections.abc import Mapping
from functools import cached_property
from typing import Any, Dict, List, Tuple

from . import tool_policy
from .tool_catalog import (
    ToolSpec,
    discoverable_specs,
    filter_catalog,
    get_catalog_diagnostics,
    namespace_counts,
    resolve_tool_request,
    search_specs,
    search_specs_page,
    spec_to_dict,
)
from .tool_policy import ToolPolicy
from .tool_registry import ToolInfo, get_tool as get_loaded_tool, is_tool_loaded


def _tool_info_to_dict(info: ToolInfo, *, detail_level: str) -> Dict[str, Any]:
    base: Dict[str, Any] = {"name": info.name, "module": info.module}
    if detail_level == "name":
        return base
    base.update(
        {
            "description": info.description.splitlines()[0] if info.description else "",
            "signature": info.signature,
            "loaded": True,
        }
    )
    if detail_level == "full":
        base["description"] = info.description
        base["batchRead"] = False
        base["examples"] = list(info.examples)
    return base


class LazyTools(Mapping[str, Dict[str, Any]]):
    """Mapping-like, cache-backed view of the tool catalog.

    - `TOOLS[name]` returns summary metadata dict (default behavior in runner).
    - `TOOLS.search(...)` returns a list of metadata dicts for matches.
    - `TOOLS.get_tool(...)` returns a metadata dict at the requested detail level.

    Tool dicts are not built until accessed.
    """

    def __init__(
        self,
        catalog: Mapping[str, ToolSpec],
        *,
        policy: ToolPolicy | None = None,
    ):
        self._raw_catalog = dict(catalog)
        self._policy = policy
        self._allow_aliases = not bool(policy and policy.is_restricted)
        self._cache: Dict[Tuple[str, str], Dict[str, Any]] = {}

    @cached_property
    def _catalog(self) -> Dict[str, ToolSpec]:
        # Single-tool lookups already resolve and authorize the requested spec.
        # Defer filtering the whole catalog until enumeration or discovery.
        return filter_catalog(
            self._raw_catalog,
            policy=self._policy,
            allow_aliases=self._allow_aliases,
        )

    @cached_property
    def _discoverable_names(self) -> Tuple[str, ...]:
        return tuple(
            spec.name
            for spec in discoverable_specs(
                self._catalog.values(),
                catalog=self._catalog,
                policy=self._policy,
            )
        )

    def __iter__(self):
        return iter(self._discoverable_names)

    def __len__(self) -> int:
        return len(self._discoverable_names)

    def __contains__(self, name: object) -> bool:
        return isinstance(name, str) and name in self._catalog

    def __getitem__(self, name: str) -> Dict[str, Any]:
        spec = resolve_tool_request(
            name,
            catalog=self._raw_catalog,
            policy=self._policy,
            allow_aliases=self._allow_aliases,
        )
        return self._spec_to_tool_dict(spec, detail_level="summary")

    def _spec_to_tool_dict(self, spec: ToolSpec, *, detail_level: str) -> Dict[str, Any]:
        cache_key = (spec.name, detail_level)
        cached = self._cache.get(cache_key)
        if cached is not None:
            return cached

        loaded = is_tool_loaded(spec.name)
        short = detail_level == "callable"
        tool_dict: Dict[str, Any] = spec_to_dict(
            spec, detail_level="summary" if short else detail_level, loaded=loaded
        )

        # If already loaded, prefer runtime info (doc/signature/examples) without
        # forcing an import for unloaded tools.
        if loaded and detail_level != "name":
            info = get_loaded_tool(spec.name)
            tool_dict["module"] = info.module
            tool_dict["signature"] = info.signature
            if detail_level == "summary" or short:
                tool_dict["description"] = (
                    info.description.splitlines()[0] if info.description else ""
                )
            else:
                tool_dict["description"] = info.description
                tool_dict["examples"] = list(info.examples)

        if detail_level in ("full", "summary", "callable"):
            tool_dict["batchRead"] = tool_policy.is_batch_read(spec.name, spec)
        if short:
            # Send the actual argument contract, not a reconstructed JSON
            # schema. A canonical discovery hit can be called directly.
            tool_dict = {key: tool_dict[key] for key in (
                "name", "toolClass", "description", "signature", "batchRead",
            )}
        if spec.class_inferred and detail_level in ("summary", "callable"):
            tool_dict["classInferred"] = True
        if detail_level != "name" and spec.name == "sonarr.list_season_releases":
            tool_dict["advice"] = (
                "A season search can trigger sequential episode lookups, especially for anime. "
                "Result limits do not limit that work. After a timeout, report incomplete coverage "
                "and check progress before considering a narrower lookup. Do not repeat the scan."
            )
        self._cache[cache_key] = tool_dict
        return tool_dict

    def search(
        self,
        query: str,
        limit: int = 20,
        detail_level: str = "summary",
        *,
        namespace: str | None = None,
        tool_class: str | None = None,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        """Search this snapshot, optionally within an exact namespace and class."""

        specs = search_specs(
            self._catalog.values(),
            query,
            limit=limit,
            policy=self._policy,
            catalog=self._catalog,
            namespace=namespace,
            tool_class=tool_class,
            offset=offset,
        )
        return [self._spec_to_tool_dict(spec, detail_level=detail_level) for spec in specs]

    def search_page(
        self,
        query: str = "",
        limit: int = 20,
        detail_level: str = "summary",
        *,
        namespace: str | None = None,
        tool_class: str | None = None,
        offset: int = 0,
        compact: bool = False,
    ) -> Dict[str, Any]:
        """Use callable for signatures and batch eligibility, compact for names and summaries."""

        page = search_specs_page(
            self._catalog.values(),
            query,
            limit=limit,
            offset=offset,
            namespace=namespace,
            tool_class=tool_class,
            policy=self._policy,
            catalog=self._catalog,
        )
        if compact and detail_level != "callable":
            hits = []
            for spec in page.specs:
                text = spec.description.partition("\n")[0]
                hits.append({
                    "name": spec.name,
                    "toolClass": spec.tool_class,
                    "description": text[:96] + ("…" if len(text) > 96 else ""),
                })
        else:
            hits = [
                self._spec_to_tool_dict(spec, detail_level=detail_level)
                for spec in page.specs
            ]
        return {
            "query": query,
            "namespace": namespace,
            "toolClass": tool_class,
            "detailLevel": "compact" if compact and detail_level != "callable" else detail_level,
            "totalMatches": page.total_matches,
            "returnedCount": len(page.specs),
            "offset": page.offset,
            "limit": page.limit,
            "hasMore": page.next_offset is not None,
            "nextOffset": page.next_offset,
            "tools": hits,
        }

    def namespaces(self) -> List[Dict[str, Any]]:
        """Count discoverable tools by namespace and class under the active policy."""

        return namespace_counts(
            self._catalog.values(), policy=self._policy, catalog=self._catalog
        )

    def get_tool(self, name: str, detail_level: str = "full") -> Dict[str, Any]:
        """Return metadata for a single tool, falling back to loaded-only tools."""

        try:
            spec = resolve_tool_request(
                name,
                catalog=self._raw_catalog,
                policy=self._policy,
                allow_aliases=self._allow_aliases,
            )
        except KeyError:
            spec = None
        if spec is not None:
            return self._spec_to_tool_dict(spec, detail_level=detail_level)

        if self._allow_aliases and is_tool_loaded(name):
            return _tool_info_to_dict(get_loaded_tool(name), detail_level=detail_level)

        raise KeyError(f"Unknown tool: {name}")

    def diagnostics(self) -> Dict[str, Any]:
        """Return catalog diagnostics for the current tool snapshot."""

        diagnostics = get_catalog_diagnostics()
        if self._policy is not None:
            diagnostics = {**diagnostics, "policy": self._policy.to_dict()}
        return diagnostics


__all__ = ["LazyTools"]
