import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { StringEnum } from "@earendil-works/pi-ai";
import { Type, type TSchema } from "typebox";
import { bridge, legacyListing } from "./bridge.mjs";

const detail = StringEnum(["name", "summary", "full"] as const);
const name = Type.String({ minLength: 1, description: "Canonical service.operation name" });
const request = {
  name,
  arguments: Type.Optional(Type.Object({}, { additionalProperties: true, description: "Keyword arguments for this operation" })),
  fields: Type.Optional(Type.Array(Type.String({ minLength: 1 }), { minItems: 1, maxItems: 64,
    description: "Exact keys to keep from a result or each row" })),
};

export default function nexus(pi: ExtensionAPI) {
  const gateway = bridge();
  const registrations = new Map<string, string>();
  const defaultListing = legacyListing();
  function tool(id: string, label: string, description: string, parameters: TSchema, promptGuidelines: string[] = []) {
    registrations.set("nexus_" + id, id === "list_available_tools" && !defaultListing ? "list_tool_namespaces" : id);
    pi.registerTool({
      name: "nexus_" + id,
      label: "Nexus " + label,
      description, promptSnippet: description, parameters, promptGuidelines,
      async execute(_callId, params, signal) {
        if (id === "list_available_tools")
          return gateway.call((params.individual ?? defaultListing) ? id : "list_tool_namespaces", {}, signal);
        return gateway.call(id, params, signal);
      },
    });
  }

  tool("list_tool_namespaces", "Namespaces", "List visible services and tool counts.", Type.Object({}));
  tool("search_tools", "Search", "Discover tools with optional service, effect and page filters.", Type.Object({
    query: Type.Optional(Type.String()),
    detail_level: Type.Optional(StringEnum(["name", "summary", "full", "callable"] as const)),
    namespace: Type.Optional(Type.String()),
    tool_class: Type.Optional(StringEnum(["read", "write", "admin", "destructive", "utility"] as const)),
    limit: Type.Optional(Type.Integer({ minimum: 1 })),
    offset: Type.Optional(Type.Integer({ minimum: 0 })),
    compact: Type.Optional(Type.Boolean({ description: "Return short descriptions without signatures" })),
  }), ['For reads, use detail_level="callable", limit=5 and tool_class="read". Use the signature for explicit reads. Check nexus_get_tool before writes, for classInferred=true or if the contract is unclear.']);
  tool("get_tool", "Get tool", "Inspect arguments, examples, effect and batchRead eligibility.", Type.Object({
    name, detail_level: Type.Optional(detail),
  }));
  tool("invoke_tool", "Invoke", "Call one permitted operation, including authorized writes.", Type.Object(request),
    ["Check the result, page continuation and outcome. Never repeat an uncertain or completed write, or a timed-out full scan."]);
  tool("batch_read", "Batch read", "Run up to eight independent batchRead=true reads in input order.", Type.Object({
    calls: Type.Array(Type.Object(request, { additionalProperties: false }), { minItems: 1, maxItems: 8 }),
  }), ["Check each batch result, including when the overall success flag is false."]);
  tool("run_scoped", "Scoped reads", "Compose approved reads with a limited Python subset. Use return await call_tool('service.operation', {}).", Type.Object({
    tools: Type.Array(name, { minItems: 1, maxItems: 8, uniqueItems: true }),
    code: Type.String({ minLength: 1 }),
  }));
  tool("run_code", "Python", "Run trusted Python workflows with TOOLS and load_tool. Set RESULT to return a value.", Type.Object({
    code: Type.String({ minLength: 1 }),
  }), ["Prefer nexus_invoke_tool for one operation. Never use a different identity or execution path to bypass a denial."]);
  tool("list_available_tools", "Legacy listing", defaultListing
    ? "Legacy listing. Pass individual=false to summarize namespaces."
    : "Legacy namespace overview. Pass individual=true for the full legacy listing.", Type.Object({
    individual: Type.Optional(Type.Boolean()),
  }));
  tool("access_status", "Access", "Inspect the current caller, profile and mode or check an operation without running it.", Type.Object({
    operation: Type.Optional(name),
    arguments: request.arguments,
  }), ["For a block, report the caller, operation, mode and reason or reference. An observation is not a denial."]);

  // Filter only this extension's active tools. Never turn on a tool the host
  // or a restricted --tools invocation omitted. /reload can add new tools.
  function narrow(available: string[]) {
    const active = pi.getActiveTools();
    const kept = active.filter(id => !registrations.has(id) || available.includes(registrations.get(id)!));
    if (kept.length !== active.length) pi.setActiveTools(kept);
  }

  for (const reconnect of [false, true]) {
    pi.registerCommand(reconnect ? "nexus-mcp-reconnect" : "nexus-mcp-status", {
      description: reconnect ? "Reconnect to Nexus with the current configuration" : "Show the Nexus connection and available tools",
      async handler(_args, ctx) {
        try {
          if (reconnect) await gateway.disconnect();
          const { message, tools } = await gateway.inspect();
          narrow(tools);
          ctx.ui.notify(message + (reconnect ? " | /reload to add any newly available tools." : ""), "info");
        } catch (error) {
          ctx.ui.notify(String(error), "error");
        }
      },
    });
  }

  pi.on("session_start", async (_event, ctx) => {
    try {
      const { message: status, tools } = await gateway.inspect();
      narrow(tools);
      if (ctx.hasUI) ctx.ui.notify(status, "info");
    } catch (error) {
      if (ctx.hasUI) ctx.ui.notify(String(error), "warning");
    }
  });
  pi.on("session_shutdown", async () => { await gateway.disconnect(); });
}
