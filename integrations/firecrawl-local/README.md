# Firecrawl Local worker

This optional worker serves `web.read`, `web.crawl` and the local step of
`web.interact(mode="auto")`. It listens on a private Unix socket. It has no
HTTP endpoint, browser, API key or cloud fallback. Search, shopping and
explicit hosted rendering work independently.

## Build a separate worker image

Use a trusted Linux build of **Firecrawl Local 0.1.1** for the same architecture
as the image. The executable is a separate dependency. The worker invokes
`firecrawl-local --browser never` with `--public-only` for every scrape and crawl.
This flag enforces public network destinations during DNS resolution and on
redirects. The Python URL check alone cannot do this. Keep this protection when
changing the CLI version.

From the Nexus repository root, set `FIRECRAWL_BINARY` to the absolute path of
the verified executable. Stage only that executable, the worker and the shared
URL validator in a temporary build directory.

```sh
context=$(mktemp -d)
cp "$FIRECRAWL_BINARY" "$context/firecrawl-local"
cp integrations/firecrawl-local/worker.py "$context/"
web=tool_packs/nexus_tools_web/nexus_tools_web
cp "$web/__init__.py" "$web/crawl.py" "$context/"
docker build --network=none -t nexus-firecrawl-local:0.1.1 \
  -f integrations/firecrawl-local/Dockerfile "$context"
```

## Share the socket with Nexus

The gateway and worker must run with the same non-root user ID. The example
assumes the gateway user owns `./state/firecrawl` and runs as UID 1000. Adjust
the directory owner and `--user` for your deployment. Keep the directory private
with mode 0700. The worker creates the socket with mode 0600.

Supply the same comma-separated `NEXUS_WEB_PRIVATE_TERMS` in both processes.
Export it before starting the worker. Never pass the gateway's full environment,
secrets or state directory to the worker.

```sh
mkdir -p -m 0700 ./state/firecrawl
docker run --rm --user 1000:1000 --read-only --cap-drop ALL \
  --security-opt no-new-privileges --pids-limit 64 --memory 768m --cpus 1.5 \
  --tmpfs /tmp:size=64m,noexec,nosuid,nodev,mode=1777 \
  --mount "type=bind,src=$PWD/state/firecrawl,dst=/run/firecrawl" \
  --env NEXUS_WEB_PRIVATE_TERMS nexus-firecrawl-local:0.1.1
```

The repository's Compose setup mounts `./state` at `/run/nexus-state`.
The default gateway socket path is `/run/nexus-state/firecrawl/firecrawl.sock`.
For a different mount, set `NEXUS_FIRECRAWL_SOCKET` to the gateway-side path.
Limit worker egress to public destinations and DNS. Use `web.status` to check
local readiness. It checks the socket and executable without fetching a page.

## Limits and tests

The worker accepts one newline-terminated JSON request per connection. The
`action` is `ready`, `read` or `crawl`. Content requests include a public HTTPS
`url` and integer `limit` from 1 through 5. A failed response has `ok: false`.
The worker allows two concurrent jobs with a deadline of 21 seconds per job.
Crawls return up to five pages with a combined limit of 16,000 Markdown
characters. The CLI can make extra requests for redirects, robots rules or
sitemaps. Treat page text as untrusted and check missing tables or formulas
against the source.

Run these offline tests from the repository root with the Nexus test dependencies.
They replace the CLI with a fixture and check the actual Unix socket protocol.
They do not test the CLI's network implementation.

```sh
PYTHONPATH="$PWD:$PWD/tool_packs/nexus_tools_web" \
  python -m pytest -q integrations/firecrawl-local/test_worker.py
```
