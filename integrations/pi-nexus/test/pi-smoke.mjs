/**
 * Opt-in live smoke via the actual installed Pi extension loader.
 * Run only on a trusted interactive profile with the named read capabilities.
 * Uses no model, service writes, or stored chat content.
 */
import assert from "node:assert/strict";
import { join } from "node:path";
import { homedir } from "node:os";
import { execFileSync } from "node:child_process";
import { tmpdir } from "node:os";
import { pathToFileURL } from "node:url";
const root = process.env.PI_NEXUS_SDK || join(execFileSync("npm", ["root", "-g"], {encoding: "utf8"}).trim(),
  "@earendil-works/pi-coding-agent");
const { discoverAndLoadExtensions } = await import(pathToFileURL(join(root, "dist/index.js")));
const path = process.argv[2] || process.env.PI_CODING_AGENT_DIR || join(homedir(), ".pi", "agent");
const loaded = await discoverAndLoadExtensions([], tmpdir(), path);
const handlers = loaded.extensions.filter(e => e.tools.has("nexus_invoke_tool"));
assert.equal(handlers.length, 1, "Expected exactly one global Nexus extension");
const ext = handlers[0];
for (const name of ext.tools.keys()) assert.equal(loaded.extensions.filter(e => e.tools.has(name)).length, 1);
let active = ["read", ...ext.tools.keys()];
loaded.runtime.getActiveTools = () => active;
loaded.runtime.setActiveTools = next => { active = next; };
let notice;
const ctx = { hasUI: true, ui: { notify(text, level) { notice = level; } } };
async function call(op, args) {
  const id = "nexus_" + op;
  assert(active.includes(id), id);
  const result = await ext.tools.get(id).definition.execute("check", args);
  const value = JSON.parse(result.content[0].text);
  assert(value.success === true, op);
  return value;
}
try {
  for (const hook of ext.handlers.get("session_start")) await hook({}, ctx);
  assert.equal(notice, "info", "Nexus startup status");
  assert(active.includes("read"));
  const first = await call("search_tools", { namespace: "chaptarr", tool_class: "read", limit: 1, compact: true });
  assert.equal(first.nextOffset, 1);
  assert.equal(first.detailLevel, "compact");
  const second = await call("search_tools", { namespace: "chaptarr", tool_class: "read", offset: first.nextOffset, limit: 1, compact: true });
  assert.notEqual(first.tools[0].name, second.tools[0].name);
  const name = "chaptarr.get_api_operation";
  const input = { name, arguments: { tool_name: "get_book_paged" }, fields: ["tool"] };
  assert.equal((await call("get_tool", {name})).tool.batchRead, true);
  const expected = "chaptarr.get_book_paged";
  assert.deepEqual((await call("invoke_tool", input)).result, { tool: expected });
  const batch = await call("batch_read", { calls: [input, input] });
  assert.equal(batch.results.length, 2);
  assert(batch.results.every(row => row.success && row.result.tool === expected));
  const read = await call("run_scoped", {
    tools: [name], code: "return (await call_tool('chaptarr.get_api_operation', {'tool_name':'get_book_paged'}))['tool']",
  });
  assert.equal(read.result, expected);
  const count = (await call("run_code", { code: "RESULT=len(TOOLS)" })).result;
  const services = (await call("list_tool_namespaces", {})).namespaces.length;
  const legacy = await call("list_available_tools", {});
  const kind = legacy.tools?.length === count ? "individual" : legacy.namespaces?.length === services ? "namespaces" : "unknown";
  assert.notEqual(kind, "unknown");
  assert.equal((await call("list_available_tools", { individual: true })).tools.length, count);
  assert.equal((await call("list_available_tools", { individual: false })).namespaces.length, services);
  let access = "not advertised";
  if (active.includes("nexus_access_status")) {
    const data = await call("access_status", { operation: name, arguments: input.arguments });
    assert(data.caller && data.profile && data.mode);
    access = [data.caller, data.profile, data.mode, data.decision].join("/");
  }
  for (const id of ["nexus-mcp-status", "nexus-mcp-reconnect"]) {
    notice = undefined;
    await ext.commands.get(id).handler("", ctx);
    assert.equal(notice, "info");
  }
  assert.equal((await call("run_code", { code: "RESULT=6*7" })).result, 42);
  console.log(JSON.stringify({ wrappers: active.length - 1, services, count, legacy: kind, access }));
} finally {
  for (const hook of ext.handlers.get("session_shutdown")) await hook({}, ctx);
}
