import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StreamableHTTPClientTransport } from "@modelcontextprotocol/sdk/client/streamableHttp.js";
import { Agent } from "undici";
import { readFileSync } from "node:fs";
import { homedir } from "node:os";
import { join, resolve } from "node:path";

function read(path, optional = false) {
  let value;
  try {
    value = readFileSync(path, "utf8").trim();
  } catch (error) {
    if (optional && error.code === "ENOENT") return undefined;
    throw new Error(`Nexus configuration missing or unreadable: ${path}`);
  }
  if (!value) throw new Error(`Nexus configuration is empty: ${path}`);
  return value;
}

function endpoint(raw) {
  try {
    const url = new URL(raw);
    const loopback = ["127.0.0.1", "localhost", "[::1]"].includes(url.hostname);
    if ((url.protocol === "https:" || (loopback && url.protocol === "http:")) &&
        !url.username && !url.password && !url.search && !url.hash)
      return url.href;
  } catch { /* Don't include untrusted or sensitive values in errors. */ }
  throw new Error("Nexus requires HTTPS (or loopback HTTP) without credentials, query or fragment.");
}

function configDir(env) {
  return join(env.XDG_CONFIG_HOME || join(homedir(), ".config"), "nexus");
}

export function legacyListing(env = process.env) {
  return (env.PI_NEXUS_LEGACY_LIST || read(join(configDir(env), "pi-legacy-list"), true)) === "individual";
}

export function configuration(env = process.env) {
  const dir = configDir(env);
  const urlOverride = env.PI_NEXUS_MCP_URL?.trim();
  const explicitFile = env.PI_NEXUS_MCP_TOKEN_FILE?.trim();
  const explicitToken = env.PI_NEXUS_MCP_TOKEN?.trim();
  const alternate = env.PI_CODING_AGENT_DIR && resolve(env.PI_CODING_AGENT_DIR) !== join(homedir(), ".pi", "agent");
  if (alternate && !(urlOverride && (explicitToken || explicitFile)))
    throw new Error("A separate Pi agent directory requires its own Nexus URL and Pi credential.");
  const configured = alternate ? undefined : read(join(dir, "pi-http-url"), true);
  if (!urlOverride && !configured) throw new Error("Configure Nexus pi-http-url or PI_NEXUS_MCP_URL.");
  const url = endpoint(urlOverride || configured);
  const trusted = configured && url === endpoint(configured);
  if (configured && !trusted && !explicitToken && !explicitFile)
    throw new Error("A different Nexus endpoint requires an explicit Pi token or token file.");
  // Never adopt an inherited generic owner token for a provisioned identity.
  const token = explicitFile ? read(explicitFile) : explicitToken ||
    (trusted ? read(join(dir, "pi-http-token")) :
      env.NEXUS_HTTP_BEARER_TOKEN?.trim() || env.NEXUS_HTTP_TOKEN?.trim());
  if (!token || /\s/.test(token)) throw new Error("Configure the Nexus pi-http-token file for this identity.");
  const ca = !url.startsWith("https:") ? undefined : env.PI_NEXUS_MCP_CA_FILE?.trim()
    ? read(env.PI_NEXUS_MCP_CA_FILE.trim()) : trusted ? read(join(dir, "ct108-ca.pem"), true) : undefined;
  return { url, token, ca };
}

function failure(error) {
  const code = error?.cause?.code || error?.code;
  if (code === 401) return "Nexus HTTP 401. Credential expired or revoked. Check the assigned Pi token.";
  if (code === 403) return "Nexus HTTP 403. Check the profile and request with /nexus-mcp-status.";
  if (code === 404 || code === 410) return `Nexus HTTP ${code}. Endpoint or session unavailable.`;
  if (Number.isInteger(code) && code >= 400 && code < 600) return `Nexus HTTP ${code}.`;
  if (error?.name === "AbortError") return "Nexus request cancelled.";
  if (code === -32001 || error?.name === "TimeoutError") return "Nexus request timed out.";
  if (typeof code === "string" && /^[A-Z0-9_]+$/.test(code))
    return `Nexus connection failed (${code}). Check the endpoint and TLS trust.`;
  return "Nexus connection failed. Check /nexus-mcp-status.";
}

function flatten(result) {
  const text = (result.content || []).map(item =>
    item.type === "text" ? item.text : JSON.stringify(item)).join("\n").trim();
  return text || (typeof result.structuredContent?.result === "string"
    ? result.structuredContent.result : JSON.stringify(result.structuredContent ?? {}));
}

async function close(link) {
  // Explicitly release server resources. Some transports have no session ID.
  try { await link.transport.terminateSession(); } catch { /* best effort */ }
  try { await link.client.close(); } catch { /* already closed */ }
  await link.agent?.destroy();
}

async function open(config) {
  const { url, token, ca } = config;
  const agent = ca ? new Agent({ connect: { ca, rejectUnauthorized: true } }) : undefined;
  const transport = new StreamableHTTPClientTransport(new URL(url), {
    requestInit: { headers: { Authorization: `Bearer ${token}` } },
    fetch: (target, init = {}) => {
      if (new URL(target).href !== url) throw new Error("Unexpected Nexus endpoint.");
      const options = { ...init, redirect: "error", ...(agent && { dispatcher: agent }) };
      if (init.method === "DELETE") options.signal = AbortSignal.timeout(2000);
      return fetch(target, options);
    },
  });
  const client = new Client({ name: "pi-nexus-mcp", version: "1.0.0" }, { capabilities: {} });
  const link = { config, agent, transport, client, tools: new Set(), pending: 0, retired: false };
  client.onclose = () => { link.retired = true; };
  try {
    await client.connect(transport, { timeout: 10000 });
    let cursor;
    const seen = new Set();
    do {
      const page = await client.listTools({ cursor }, { timeout: 10000 });
      for (const tool of page.tools) link.tools.add(tool.name);
      cursor = page.nextCursor;
      if (cursor && (seen.has(cursor) || seen.size >= 100)) throw new Error("Invalid tool page.");
      seen.add(cursor);
    } while (cursor);
    return link;
  } catch (error) {
    await close(link);
    throw new Error(failure(error));
  }
}

const discovery = new Set(["access_status", "get_tool", "list_tool_namespaces", "search_tools", "list_available_tools"]);

export function bridge(env = process.env) {
  let current;
  let queue = Promise.resolve();
  // Serialize only connection changes. Calls on a live connection can overlap.
  function locked(task) {
    const result = queue.then(task);
    queue = result.catch(() => {});
    return result;
  }

  function retire(link) {
    if (!link) return;
    if (link === current) current = undefined;
    link.retired = true;
    if (!link.pending) return close(link);
  }

  async function acquire() {
    return locked(async () => {
      const config = configuration(env);
      if (current && (current.retired || Object.keys(config).some(key => config[key] !== current.config[key])))
        await retire(current);
      current ??= await open(config);
      current.pending++;
      return current;
    });
  }

  async function use(task) {
    const link = await acquire();
    try { return await task(link); }
    finally {
      link.pending--;
      if (link.retired && !link.pending) await close(link);
    }
  }

  async function call(name, args, signal) {
    for (let attempt = 0; ; attempt++) {
      signal?.throwIfAborted();
      const reply = await use(async link => {
        if (!link.tools.has(name))
          throw new Error(`Nexus does not advertise ${name} for this connection. Check /nexus-mcp-status or reconnect.`);
        let result;
        try {
          result = await link.client.callTool({ name, arguments: args }, undefined, { signal, timeout: 130000 });
        } catch (error) {
          retire(link);
          // Retrying arbitrary calls could duplicate an already completed action.
          if (!attempt && discovery.has(name) && [404, 410].includes(error.code)) return;
          const warning = name === "invoke_tool" || name === "run_code"
            ? " Outcome unknown. Verify before repeating any write." : "";
          throw new Error(failure(error) + warning);
        }
        const text = flatten(result);
        if (result.isError) {
          // Protocol errors can contain a backend traceback or the submitted payload.
          const warning = name === "invoke_tool" || name === "run_code"
            ? " Outcome unknown. Verify before repeating any write." : "";
          throw new Error(`Nexus ${name} failed. Check /nexus-mcp-status and the operation contract.` + warning);
        }
        // Keep complete structured outcomes, including partial batches and policy denials.
        return { content: [{ type: "text", text }], details: { serverTool: name, server: link.client.getServerVersion()?.name,
          structuredContent: result.structuredContent, rawContent: result.content } };
      });
      if (reply) return reply;
    }
  }

  async function inspect() {
    const summary = await use(link => ({ url: link.config.url, tools: [...link.tools] }));
    let message = `Nexus ${summary.url} | ${summary.tools.join(", ")}`;
    if (summary.tools.includes("access_status")) {
      const data = JSON.parse((await call("access_status", {})).content[0].text);
      const labels = ["caller", "profile", "mode", "decision"].filter(k => typeof data[k] === "string" && /^[a-z0-9_.:-]{1,160}$/i.test(data[k]))
        .map(k => `${k}=${data[k]}`);
      if (labels.length) message += " | " + labels.join(", ");
    }
    return { message, tools: summary.tools };
  }

  return { call, inspect, status: async () => (await inspect()).message, disconnect: () => locked(() => retire(current)) };
}
