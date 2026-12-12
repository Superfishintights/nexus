# Python tool packs

The [tool packs directory](../tool_packs/) contains the current packages.
Use [the gateway guide](../docs/gateway.md) to find the operations available to
a caller. Installed packages, configured packages and visible tools can differ.

## Local development

Use Python 3.11 or later in a virtual environment. Install the core and select
only the packs needed for this checkout. The scoped extra enables limited
Python composition with the supported runtime.

```bash
python -m pip install -e './nexus[scoped]' -e ./tool_packs/nexus_tools_n8n
export NEXUS_TOOL_PACKAGES=nexus_tools_n8n
python -m nexus.selftest
python -m nexus.server
```

For more packs use comma-separated Python import names in the environment or
`.env`. The legacy `tools` value expands to local pack directories in a
monorepo checkout and may include inactive packs. Keep production selections
explicit. Keep credentials outside Git.

See [Adding a Python tool pack](ADDING_TOOLSETS.md) for templates, effect
classification and tests.
