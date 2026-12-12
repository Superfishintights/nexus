"""Regression coverage for bounded discovery of policy-visible tools."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from nexus import tool_catalog
from nexus.tool_catalog import (
    ToolSpec,
    namespace_counts,
    search_catalog,
    search_catalog_page,
    search_specs,
    search_specs_page,
)
from nexus.tool_policy import ToolPolicy


@pytest.fixture
def catalog() -> dict[str, ToolSpec]:
    entries = [
        ("waha.get_messages", "Get WhatsApp messages without marking them read.", "read", None),
        ("waha.mark_chat_read", "Mark WhatsApp messages as read and send read receipts.", "write", None),
        ("waha.delete_message", "Delete a WhatsApp message.", "destructive", None),
        ("waha.get_sessions", "List WhatsApp sessions.", "read", None),
        ("waha.restart_session", "Restart a WhatsApp session.", "admin", None),
        ("waha_archive.get_messages", "Read archived WhatsApp messages.", "read", None),
        ("audiobookshelf.list_sessions", "List listening sessions.", "read", None),
        ("health", "Check local health.", "read", None),
        ("legacy_messages", "Get WhatsApp messages.", "read", "waha.get_messages"),
        ("waha.get_get_messages", "Get WhatsApp messages.", "read", None),
    ]
    return {
        name: ToolSpec(
            name=name,
            module="unimported_tools.api",
            description=description,
            signature="()",
            tool_class=tool_class,
            alias_of=alias,
        )
        for name, description, tool_class, alias in entries
    }


def test_message_discovery_can_exclude_read_receipt_changes(catalog):
    page = search_specs_page(
        catalog.values(), "messages", namespace="waha", tool_class="read", catalog=catalog,
    )

    assert [spec.name for spec in page.specs] == ["waha.get_messages"]
    assert page.total_matches == 1
    assert page.next_offset is None
    assert not page.has_more


def test_namespace_is_exact_and_empty_string_selects_unnamespaced(catalog):
    assert search_specs_page(catalog.values(), namespace="wah", catalog=catalog).total_matches == 0
    assert search_specs_page(catalog.values(), namespace="WAHA", catalog=catalog).total_matches == 0
    assert search_specs_page(catalog.values(), namespace="missing", catalog=catalog).specs == ()
    assert [spec.name for spec in search_specs_page(
        catalog.values(), namespace="", catalog=catalog,
    ).specs] == ["health"]
    assert search_specs_page(catalog.values(), namespace="waha", catalog=catalog).total_matches == 5


@pytest.mark.parametrize("query", ["", "WhatsApp messages"])
def test_pages_preserve_ranking_with_no_gaps_and_true_totals(catalog, query):
    expected = search_specs(catalog.values(), query, limit=100, catalog=catalog)
    collected = []
    offset = 0
    while True:
        page = search_specs_page(catalog.values(), query, limit=2, offset=offset, catalog=catalog)
        assert page.total_matches == len(expected)
        assert page.offset == offset
        assert page.limit == 2
        collected.extend(page.specs)
        if page.next_offset is None:
            assert not page.has_more
            break
        assert page.next_offset == offset + len(page.specs)
        assert page.next_offset > offset
        offset = page.next_offset

    assert collected == expected
    assert len({spec.name for spec in collected}) == len(expected)
    beyond = search_specs_page(catalog.values(), query, limit=2, offset=100, catalog=catalog)
    assert beyond.specs == ()
    assert beyond.total_matches == len(expected)
    assert beyond.next_offset is None
    assert not beyond.has_more


def test_whitespace_query_browses_and_aliases_stay_hidden(catalog):
    page = search_specs_page(iter(catalog.values()), " \n\t", limit=100)
    assert page == search_specs_page(catalog.values(), "", limit=100, catalog=catalog)
    assert page.total_matches == 8
    assert "legacy_messages" not in {spec.name for spec in page.specs}
    assert "waha.get_get_messages" not in {spec.name for spec in page.specs}
    with_aliases = search_specs_page(catalog.values(), "", limit=100, include_aliases=True, catalog=catalog)
    assert "legacy_messages" in {spec.name for spec in with_aliases.specs}


def test_namespace_counts_include_class_counts_not_aliases_or_duplicates(catalog):
    assert namespace_counts(iter(catalog.values())) == [
        {"namespace": "", "toolCount": 1, "classes": {"read": 1}},
        {"namespace": "audiobookshelf", "toolCount": 1, "classes": {"read": 1}},
        {"namespace": "waha", "toolCount": 5, "classes": {"admin": 1, "destructive": 1, "read": 2, "write": 1}},
        {"namespace": "waha_archive", "toolCount": 1, "classes": {"read": 1}},
    ]


def test_policy_filters_counts_and_pages_before_totals(catalog):
    policy = ToolPolicy(
        mode="restricted",
        allowed_namespaces=frozenset({"waha"}),
        denied_tools=frozenset({"waha.get_sessions"}),
        denied_classes=frozenset({"admin", "destructive", "write"}),
    )
    assert namespace_counts(catalog.values(), policy=policy, catalog=catalog) == [
        {"namespace": "waha", "toolCount": 1, "classes": {"read": 1}},
    ]
    page = search_specs_page(catalog.values(), limit=1, policy=policy, catalog=catalog)
    assert [spec.name for spec in page.specs] == ["waha.get_messages"]
    assert page.total_matches == 1
    assert page.next_offset is None
    denied = search_specs_page(
        catalog.values(), namespace="audiobookshelf", policy=policy, catalog=catalog,
    )
    assert denied.total_matches == 0
    assert namespace_counts(catalog.values(), policy=ToolPolicy(mode="restricted"), catalog=catalog) == []


@pytest.mark.parametrize("kwargs, message", [
    ({"limit": 0}, "limit"),
    ({"limit": -1}, "limit"),
    ({"limit": True}, "limit"),
    ({"limit": 1.5}, "limit"),
    ({"offset": -1}, "offset"),
    ({"offset": False}, "offset"),
    ({"offset": "1"}, "offset"),
    ({"namespace": []}, "namespace"),
    ({"tool_class": "readonly"}, "tool_class"),
    ({"tool_class": []}, "tool_class"),
    ({"tool_class": True}, "tool_class"),
    ({"query": None}, "query"),
])
def test_page_arguments_fail_clearly(catalog, kwargs, message):
    with pytest.raises(ValueError, match=message):
        search_specs_page(catalog.values(), catalog=catalog, **kwargs)


@pytest.mark.parametrize("tool_class", ["read", "write", "destructive", "admin"])
def test_all_declared_classes_can_be_selected(catalog, tool_class):
    page = search_specs_page(catalog.values(), namespace="waha", tool_class=tool_class, catalog=catalog)
    assert page.specs
    assert all(spec.tool_class == tool_class for spec in page.specs)


def test_list_api_preserves_legacy_empty_limits_and_forwards_filters(catalog, monkeypatch):
    monkeypatch.setattr(tool_catalog, "get_catalog", lambda **kwargs: catalog)
    assert search_specs(catalog.values(), limit=0) == []
    assert search_specs(catalog.values(), limit=-1) == []
    assert search_catalog(limit=0) == []
    expected = search_specs_page(
        catalog.values(), namespace="waha", tool_class="read", offset=1, limit=1, catalog=catalog,
    )
    assert search_specs(catalog.values(), namespace="waha", tool_class="read", offset=1, limit=1) == list(expected.specs)
    assert search_catalog(namespace="waha", tool_class="read", offset=1, limit=1) == list(expected.specs)
    assert search_catalog_page(namespace="waha", tool_class="read", offset=1, limit=1) == expected


def test_catalog_page_refreshes_once(monkeypatch, catalog):
    refreshes = []

    def get_catalog(*, refresh=False):
        refreshes.append(refresh)
        return catalog

    monkeypatch.setattr(tool_catalog, "get_catalog", get_catalog)
    search_catalog_page(namespace="waha", limit=1)
    assert refreshes == [True]


def test_discovery_does_not_import_tool_modules(tmp_path: Path, monkeypatch):
    package = tmp_path / "discovery_unimported_tools"
    package.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "api.py").write_text(
        'raise AssertionError("Discovery must not import this provider")\n'
        'from nexus.tool_registry import register_tool\n'
        '@register_tool(namespace="demo", description="Read messages")\n'
        'def get_messages():\n'
        '    return []\n',
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setenv(tool_catalog.TOOL_PACKAGES_ENV, package.name)
    monkeypatch.setattr(tool_catalog, "_CATALOG", None)
    monkeypatch.setattr(tool_catalog, "_FILE_CACHE", {})
    monkeypatch.setattr(tool_catalog, "_CATALOG_PROBLEMS", ())

    page = search_catalog_page("messages", namespace="demo", tool_class="read")
    assert [spec.name for spec in page.specs] == ["demo.get_messages"]
    assert namespace_counts(tool_catalog.get_catalog().values()) == [
        {"namespace": "demo", "toolCount": 1, "classes": {"read": 1}},
    ]
    assert f"{package.name}.api" not in sys.modules


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"])
def test_signature_segments_keep_exact_source(newline):
    import ast

    source = newline.join([
        "# a form feed\f is not a newline",
        "def f(café: str = 'λ', *, x: list[",
        "    int",
        "] = [1, 2]): pass",
    ])
    args = ast.parse(source).body[0].args
    for node in [args.args[0].annotation, args.kwonlyargs[0].annotation,
                 *args.defaults, *args.kw_defaults]:
        assert tool_catalog._source_segment(source, node) == ast.get_source_segment(source, node)
