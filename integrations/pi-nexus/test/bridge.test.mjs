import test from "node:test";
import assert from "node:assert/strict";
import { createServer } from "node:http";
import { mkdtempSync, mkdirSync, writeFileSync, rmSync } from "node:fs";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { bridge, configuration, legacyListing } from "../bridge.mjs";

function fixture(t) {
  const dir = mkdtempSync(join(tmpdir(), "pi-nexus-test-"));
  const files = join(dir, "nexus");
  mkdirSync(files);
  t.after(() => rmSync(dir, { force: true, recursive: true }));
  return {
    env: { XDG_CONFIG_HOME: dir },
    write(name, value) { writeFileSync(join(files, name), value); },
  };
}

async function serve(t, handler) {
  let sessions = 0;
  const requests = [];
  const server = createServer(async (req, res) => {
    const data = [];
    for await (const chunk of req) data.push(chunk);
    const input = data.length ? JSON.parse(Buffer.concat(data).toString()) : {};
    const { id, method, params } = input;
    requests.push({ method: method || req.method, params, token: req.headers.authorization });
    if (req.method === "GET") return res.writeHead(405).end();
    if (req.method === "DELETE" || id == null) return res.writeHead(202).end();
    const respond = result => {
      res.setHeader("Content-Type", "application/json");
      res.end(JSON.stringify({ jsonrpc: "2.0", id, result }));
    };
    if (method === "initialize") {
      res.setHeader("Mcp-Session-Id", "test-" + ++sessions);
      return respond({
        protocolVersion: params.protocolVersion, capabilities: { tools: {} },
        serverInfo: { name: "fixture", version: "0" },
      });
    }
    if (method === "tools/list") {
      const names = params.cursor ? ["access_status", "invoke_tool", "batch_read"] : ["search_tools"];
      return respond({
        tools: names.map(name => ({ name, inputSchema: { type: "object" } })),
        nextCursor: params.cursor ? undefined : "second",
      });
    }
    return handler(params, res, result => respond({ content: [{ type: "text", text: JSON.stringify(result) }] }));
  });
  await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
  const f = fixture(t);
  f.write("pi-http-url", "http://127.0.0.1:" + server.address().port + "/mcp");
  f.write("pi-http-token", "fixture");
  const b = bridge(f.env);
  t.after(async () => { await b.disconnect(); server.closeAllConnections(); server.close(); });
  return { ...f, b, requests, count: name => requests.filter(r => r.params?.name === name).length };
}

test("stored identity and CA override inherited generic owner credentials", t => {
  const { env, write } = fixture(t);
  write("pi-http-url", "https://example.invalid/mcp");
  write("ca.pem", "trusted-pem");
  write("unrelated-service-token", "old-owner");
  env.NEXUS_HTTP_BEARER_TOKEN = "inherited-owner";
  assert.throws(() => configuration(env), /pi-http-token/);
  write("pi-http-token", "new");
  assert.deepEqual(configuration(env), { url: "https://example.invalid/mcp", token: "new", ca: "trusted-pem" });
  env.PI_NEXUS_MCP_URL = "https://different.invalid/mcp";
  assert.throws(() => configuration(env), /explicit Pi/);
  env.PI_NEXUS_MCP_TOKEN = "explicit";
  assert.equal(configuration(env).ca, undefined);
  env.PI_NEXUS_MCP_TOKEN_FILE = join(env.XDG_CONFIG_HOME, "missing");
  assert.throws(() => configuration(env), /unreadable/);
});

test("alternate agent directory cannot inherit owner profile or generic token", t => {
  const { env, write } = fixture(t);
  write("pi-http-url", "https://example.invalid/mcp");
  write("pi-http-token", "owner");
  env.PI_CODING_AGENT_DIR = "/tmp/separate-agent";
  env.NEXUS_HTTP_TOKEN = "owner";
  assert.throws(() => configuration(env), /separate Pi/);
  env.PI_NEXUS_MCP_URL = "https://client.invalid/mcp";
  env.PI_NEXUS_MCP_TOKEN = "service";
  assert.equal(configuration(env).token, "service");
});

test("endpoint enforces TLS outside loopback and excludes secrets from errors", t => {
  const { env } = fixture(t);
  env.PI_NEXUS_MCP_TOKEN = "test";
  for (const url of ["http://example.invalid/mcp", "https://sensitive@example.invalid", "https://example.invalid/?sensitive", "sensitive"]) {
    env.PI_NEXUS_MCP_URL = url;
    assert.throws(() => configuration(env), err => !err.message.includes("sensitive") && err.message.includes("HTTPS"));
  }
});

test("both legacy listing conventions are selectable", t => {
  const { env, write } = fixture(t);
  assert.equal(legacyListing(env), false);
  write("pi-legacy-list", "individual");
  assert.equal(legacyListing(env), true);
});

test("negotiation follows pages, keeps access labels and skips unavailable tools", async t => {
  const { b, count } = await serve(t, (_, _res, reply) => reply({ caller: "fixture", profile: "safe", mode: "observe", secret: "private" }));
  const { message, tools } = await b.inspect();
  assert.deepEqual(tools, ["search_tools", "access_status", "invoke_tool", "batch_read"]);
  assert.match(message, /caller=fixture.*profile=safe.*mode=observe/);
  assert(!message.includes("private"));
  await assert.rejects(b.call("run_code", {}), /does not advertise/);
  assert.equal(count("run_code"), 0);
});

test("concurrent calls share one connection and credential rotation starts a new session", async t => {
  const { b, write, requests } = await serve(t, (params, _, reply) => reply(params.arguments));
  const input = { namespace: "fixture", tool_class: "utility", compact: true, offset: 4, limit: 1 };
  const result = await Promise.all([b.call("search_tools", input), b.call("search_tools", input)]);
  assert.deepEqual(JSON.parse(result[0].content[0].text), input);
  assert.equal(requests.filter(r => r.method === "initialize").length, 1);
  write("pi-http-token", "replacement");
  await b.call("search_tools", {});
  await b.disconnect();
  assert.deepEqual(requests.filter(r => r.method === "initialize").map(r => r.token), ["Bearer fixture", "Bearer replacement"]);
  assert.equal(requests.filter(r => r.method === "DELETE").length, 2);
});

test("expired discovery reconnects once, while uncertain writes do not retry", async t => {
  let calls = 0;
  const { b, count } = await serve(t, (params, res, reply) => {
    if (params.name === "invoke_tool" || !calls++) return res.writeHead(404).end("private");
    reply({ success: true });
  });
  await b.call("search_tools", {});
  assert.equal(count("search_tools"), 2);
  await assert.rejects(b.call("invoke_tool", { name: "fixture.write" }), /Outcome unknown/);
  assert.equal(count("invoke_tool"), 1);
});

test("auth failures never retry or expose the response body", async t => {
  const { b, count } = await serve(t, (_, res) => res.writeHead(403).end("private"));
  await assert.rejects(b.call("search_tools", {}), err => !err.message.includes("private") && err.message.includes("403"));
  assert.equal(count("search_tools"), 1);
});

test("partial outcomes and access references are retained exactly, aborts do not send", async t => {
  const part = { success: false, results: [{ success: true, result: 42 }, { success: false, decision: "deny", reference: "policy.1" }] };
  const { b, count } = await serve(t, (_, _res, reply) => reply(part));
  assert.deepEqual(JSON.parse((await b.call("batch_read", {})).content[0].text), part);
  await assert.rejects(b.call("invoke_tool", {}, AbortSignal.abort()), /abort/i);
  assert.equal(count("invoke_tool"), 0);
});
