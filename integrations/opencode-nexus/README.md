# OpenCode relay session recovery

This helper connects an existing OpenCode stdio server to the same Nexus streamable HTTP client across session expiry. The installer owns the endpoint, TLS settings, caller, private header loading and process shutdown. Keep those in the existing launcher. The helper requires the MCP 2.3.0 transport API used by that launcher.

Call the helper inside the existing client and stdio context, with a factory for a new stream on the same authenticated client.

```python
def connect():
    return streamable_http_client(
        endpoint, http_client=client, max_sse_event_size=4 * 1024 * 1024
    )

await forward_sessions(from_opencode, to_opencode, connect)
```

The helper owns both stdio streams for the duration of the exchange. It retains the original initialization messages in memory and checks the negotiated protocol version and capabilities during recovery. It never selects another client, gateway or identity.

On a recognised missing-session protocol error, the relay can repeat a lone metadata lookup once. Eligible lookups are ping, the MCP tool list, the Nexus list and search operations, one tool definition and the access check. A concurrent request or pending server question prevents that recovery. The original error reaches the caller if another request is active.

The relay forwards execution errors. It never retries direct calls, batches, scoped calls, Python programs or unknown methods. Reconcile ambiguous operations before another attempt. Authentication failures, policy denials, method errors and provider failures do not trigger renewal. Closing the stdio input also closes the output stream so the SDK can finish.

Run the tests from this directory with the launcher's Python environment.

```sh
python -B -m unittest -v test_session_relay
```

Tests use the real streamable HTTP transport and an in-memory synthetic endpoint. No login, external server or provider is required.
