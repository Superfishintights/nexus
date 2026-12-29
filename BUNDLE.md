# Use the Nexus core bundle

The single-file bundle contains the gateway runtime, Python package metadata and core tests. Use a full [source checkout](README.md) for Docker builds and integration packs.

## Check and apply

Run the following from the directory containing the downloaded bundle. Replace the target with the checkout you want to update.

```sh
python3 nexus_bundle.py /path/to/checkout --list
python3 nexus_bundle.py /path/to/checkout --dry-run
```

Review the file list and differences, then run `python3 nexus_bundle.py /path/to/checkout` to apply them. Changed files have backups by default. Use `--backup-dir` for another location. Files absent from the bundle remain on disk.

## Build from source

From a clean checkout, run `python3 scripts/build_nexus_bundle.py`. The script uses tracked files under `nexus/` and skips symlinks, hidden directories and build outputs. New files need to be added to Git before they can enter a bundle. Commit reviewed source before building to embed the correct revision.

When building from an extracted source archive, there is no Git index. Use a fresh archive and check the file list before sharing it.
