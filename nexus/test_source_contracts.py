"""Only synthetic, in-memory source descriptions are needed to run these checks."""

from copy import deepcopy
from unittest import TestCase

from nexus.source_contracts import ContractError, contracts


def _changes(kind, source, path, replacement):
    old = contracts(kind, source)
    changed = deepcopy(source)
    node = changed
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = replacement
    new = contracts(kind, changed)
    return {(name, key) for name, fields in old.items() for key, value in fields.items() if new[name][key] != value}


def _openapi():
    return {
        "openapi": "3.1.0",
        "servers": [{"url": "/v1"}],
        "security": [{"key": []}],
        "components": {
            "securitySchemes": {"key": {"type": "apiKey", "in": "header", "name": "X-Example"}},
            "schemas": {
                "A/B ~X": {"properties": {"child": {"$ref": "#/components/schemas/Child"}}},
                "Child": {"maxProperties": 2, "properties": {"parent": {"$ref": "#/components/schemas/A~1B%20~0X"}}},
                "Unused": {"type": "boolean"},
            },
            "parameters": {"count": {"in": "query", "name": "count", "schema": {"minimum": 1}}},
            "pathItems": {
                "items": {
                    "parameters": [{"$ref": "#/components/parameters/count"}],
                    "get": {
                        "operationId": "listItems",
                        "summary": "List",
                        "responses": {"200": {"description": "OK"}},
                    },
                    "post": {
                        "parameters": [{"in": "query", "name": "count", "schema": {"minimum": 3}}],
                        "requestBody": {"content": {"application/json": {
                            "schema": {"$ref": "#/components/schemas/A~1B%20~0X"},
                        }}},
                        "responses": {"201": {"description": "Created"}},
                        "servers": [{"url": "/other"}],
                        "security": [],
                    },
                }
            },
        },
        "paths": {"/items": {"$ref": "#/components/pathItems/items"}},
    }


class TestContracts(TestCase):
    def test_openapi_reference_cycles_and_inheritance(self):
        source = _openapi()
        before = deepcopy(source)
        fields = contracts("openapi", source)
        self.assertEqual(source, before)
        self.assertEqual(set(fields), {"GET /items", "POST /items"})
        for operation in fields.values():
            for digest in operation.values():
                self.assertRegex(digest, "^[a-f0-9]{64}$")
        for path, updated, operation, label in (
            (["components", "schemas", "Child", "maxProperties"], 3, "POST", "requestBody"),
            (["components", "parameters", "count", "schema", "minimum"], 2, "GET", "parameters"),
            (["components", "securitySchemes", "key", "in"], "query", "GET", "security"),
            (["servers", 0, "url"], "/v2", "GET", "servers"),
            (["components", "pathItems", "items", "get", "summary"], "List all", "GET", "description"),
            (["components", "pathItems", "items", "get", "deprecated"], True, "GET", "annotations"),
            (["components", "pathItems", "items", "get", "operationId"], "list", "GET", "operationId"),
            (["components", "pathItems", "items", "post", "responses", "400"], {}, "POST", "responses"),
        ):
            with self.subTest(path=path):
                self.assertEqual(_changes("openapi", source, path, updated), {(operation + " /items", label)})

    def test_ignores_unrelated_components_versions_and_key_order(self):
        source = _openapi()
        before = contracts("openapi", source)
        source["components"]["schemas"]["Unused"]["type"] = "string"
        source["info"] = {"version": "2"}
        source["components"]["securitySchemes"]["other"] = {"type": "http"}
        source["components"]["schemas"]["Child"] = dict(reversed(source["components"]["schemas"]["Child"].items()))
        self.assertEqual(contracts("openapi", source), before)
        source["paths"]["/curated"] = {"get": {"summary": "Inventory only"}}
        self.assertIn("GET /curated", contracts("openapi", source))

    def test_swagger_body_response_and_effective_server(self):
        source = {
            "swagger": "2.0", "host": "example.invalid", "basePath": "/one", "schemes": ["https"],
            "definitions": {"Item": {"type": "string"}},
            "parameters": {"body": {"name": "item", "in": "body", "schema": {"$ref": "#/definitions/Item"}}},
            "paths": {"/items": {"put": {
                "parameters": [{"$ref": "#/parameters/body"}],
                "responses": {"200": {"description": "OK", "schema": {"$ref": "#/definitions/Item"}}},
            }}},
        }
        for key, updated, label in (
            ("host", "new.invalid", "servers"), ("basePath", "/two", "servers"), ("schemes", ["http"], "servers"),
            ("consumes", ["text/plain"], "requestBody"), ("produces", ["text/plain"], "responses"),
        ):
            self.assertEqual(_changes("openapi", source, [key], updated), {("PUT /items", label)})
        self.assertEqual(_changes("openapi", source, ["definitions", "Item", "maxLength"], 10),
                         {("PUT /items", "requestBody"), ("PUT /items", "responses")})

    def test_discovery_nested_resources_and_named_schemas(self):
        method = {"id": "store.items.add", "httpMethod": "POST", "path": "items",
                  "request": {"$ref": "Draft"}, "response": {"$ref": "Item"}, "scopes": ["write"]}
        source = {
            "discoveryVersion": "v1", "kind": "discovery#restDescription", "rootUrl": "https://example.invalid",
            "schemas": {"Draft": {"properties": {"item": {"$ref": "Item"}}}, "Item": {"type": "object"}},
            "resources": {"store": {"resources": {"items": {"methods": {"add": method}}}}},
            "methods": {"ping": {"id": "store.ping", "httpMethod": "GET", "path": "ping"}},
        }
        add = ["resources", "store", "resources", "items", "methods", "add"]
        self.assertEqual(set(contracts("google", source)), {"store.items.add", "store.ping"})
        self.assertEqual(_changes("google", source, ["schemas", "Item", "type"], "string"),
                         {("store.items.add", "request"), ("store.items.add", "response")})
        for key, value in (("httpMethod", "PUT"), ("path", "new"), ("scopes", ["create"]), ("description", "Create")):
            self.assertEqual(_changes("google", source, [*add, key], value), {("store.items.add", key)})
        self.assertEqual(_changes("google", source, ["parameters"], {"limit": {"type": "integer"}}),
                         {("store.items.add", "parameters"), ("store.ping", "parameters")})
        source["methods"]["other"] = method
        with self.assertRaises(ContractError):
            contracts("google", source)

    def test_mcp_each_tool_has_its_own_reference_root(self):
        schema = {"type": "object", "properties": {"n": {"$ref": "#/$defs/Limit"}},
                  "$defs": {"Limit": {"maximum": 4}, "Other": {"minimum": 0}}}
        tool = {"name": "list", "description": "List", "inputSchema": schema, "outputSchema": deepcopy(schema),
                "annotations": {"readOnlyHint": True}}
        source = {"tools": [tool, {"name": "ping", "inputSchema": {"type": "object"}}]}
        self.assertEqual(contracts("mcp", source), contracts("mcp", {"jsonrpc": "2.0", "id": 5, "result": source}))
        for key in ("inputSchema", "outputSchema"):
            path = ["tools", 0, key, "$defs"]
            self.assertEqual(_changes("mcp", source, [*path, "Limit", "maximum"], 5), {("list", key)})
            self.assertEqual(_changes("mcp", source, [*path, "Other", "minimum"], 3), set())
        for key, value in (("description", "Fetch"), ("annotations", {"readOnlyHint": False})):
            self.assertEqual(_changes("mcp", source, ["tools", 0, key], value), {("list", key)})

    def test_empty_partial_or_invalid_sources_never_look_like_removals(self):
        tool = {"name": "list", "inputSchema": {"type": "object"}}
        for kind, source in (
            ("unknown", {}), ("openapi", {"paths": {}}), ("openapi", {"openapi": "3.1.0", "paths": {}}),
            ("openapi", {"openapi": "3.0.3", "paths": {"/test": {"get": None}}}),
            ("openapi", {"swagger": "2.0", "paths": {"/test": {"get": {}}}}),
            ("google", {"discoveryVersion": "v1", "resources": {"items": {}}}),
            ("google", {"discoveryVersion": "v1", "methods": {"get": {"path": "test"}}}),
            ("mcp", {"tools": []}), ("mcp", {"tools": [{"name": "list"}]}), ("mcp", {"tools": [tool, tool]}),
            ("mcp", {"result": {"tools": [tool], "nextCursor": "more"}}), ("mcp", {"tools": [tool], "partial": True}),
            ("mcp", {"tools": [tool], "total": 2}), ("mcp", {"tools": [tool], "complete": False}),
            ("mcp", {"tools": [tool], "unused": float("inf")}),
        ):
            with self.subTest(kind=kind, source=source), self.assertRaises(ContractError):
                contracts(kind, source)

    def test_external_invalid_and_missing_references_do_not_escape(self):
        for ref in ("https://example.invalid/hidden", "file:///hidden", "../hidden", "#/missing/hidden",
                    "#/bad~2/hidden", "#/servers/99/hidden", "#/paths/~1items"):
            source = _openapi()
            source["paths"]["/items"]["$ref"] = ref
            with self.subTest(ref=ref), self.assertRaises(ContractError) as caught:
                contracts("openapi", source)
            self.assertNotIn("hidden", str(caught.exception))

    def test_mcp_references_to_array_items_and_unresolved_schema_names(self):
        schema = {"type": "object", "$defs": {"Kind": {"oneOf": [{"type": "integer"}, {"type": "boolean"}]}},
                  "properties": {"k": {"$ref": "#/$defs/Kind/oneOf/0"}}}
        source = {"tools": [{"name": "test", "inputSchema": schema}]}
        path = ["tools", 0, "inputSchema", "$defs", "Kind", "oneOf"]
        self.assertEqual(_changes("mcp", source, [*path, 0, "type"], "string"), {("test", "inputSchema")})
        self.assertEqual(_changes("mcp", source, [*path, 1, "type"], "string"), set())
        schema["properties"]["k"]["$ref"] = "#/$defs/Kind/oneOf/01"
        with self.assertRaises(ContractError):
            contracts("mcp", source)
        doc = _openapi()
        del doc["components"]["securitySchemes"]["key"]
        with self.assertRaises(ContractError):
            contracts("openapi", doc)

    def test_complexity_limit(self):
        source = _openapi()
        node = source
        for _ in range(100):
            node = node.setdefault("nested", {})
        with self.assertRaisesRegex(ContractError, "complexity"):
            contracts("openapi", source)
