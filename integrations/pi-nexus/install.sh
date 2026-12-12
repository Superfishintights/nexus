#!/usr/bin/env bash
# Install a pinned, user-local Pi package. No secrets live in this tree.
set -euo pipefail
umask 077
cd "$(dirname "$0")"
agent=${PI_CODING_AGENT_DIR:-"$HOME/.pi/agent"}
[[ $agent = /* ]] || { echo "Use an absolute Pi agent directory." >&2; exit 1; }
releases=$agent/.nexus-releases
target=$agent/extensions/nexus-mcp
mkdir -p "$releases" "$agent/extensions"
exec 9>"$releases/install.lock"
flock -n 9 || { echo "An install is already running." >&2; exit 1; }
old=
if [[ -L $target ]]; then
  old=$(readlink -f "$target")
  [[ $old == "$releases/"* ]] || { echo "Existing symlink belongs to another installation." >&2; exit 1; }
elif [[ -e $target ]]; then
  [[ ${1:-} == --replace-existing && -f $target/index.ts ]] || {
    echo "Inspect the existing extension. Use --replace-existing to back it up and migrate." >&2; exit 1;
  }
fi

if [[ ${1:-} == --rollback ]]; then
  next=$(readlink -f "$releases/previous")
  [[ $next == "$releases/"* && -f $next/index.ts ]] || { echo "No previous release." >&2; exit 1; }
else
  [[ $# == 0 || ${1:-} == --replace-existing ]] || { echo "Usage: install.sh [--replace-existing|--rollback]" >&2; exit 1; }
  files=(package.json package-lock.json index.ts bridge.mjs test/bridge.test.mjs)
  hash=$(sha256sum "${files[@]}" | sha256sum | cut -d' ' -f1)
  next=$releases/$hash
  if [[ ! -d $next ]]; then
    stage=$(mktemp -d "$releases/.stage.XXXXXX")
    trap 'rm -rf -- "$stage"' EXIT
    mkdir -p "$stage/test"
    cp --parents "${files[@]}" "$stage/"
    (cd "$stage"; npm ci --ignore-scripts --no-audit --no-fund --prefer-offline; npm test)
    mv "$stage" "$next"
  fi
fi
if [[ $old == "$next" ]]; then echo "Pi Nexus already current."; exit 0; fi
ln -sfn "$next" "$releases/new"
if [[ -d $target && ! -L $target ]]; then
  old=$releases/original-$(date +%s)
  mv -T "$target" "$old"
fi
if ! mv -Tf "$releases/new" "$target"; then
  if [[ -n $old && ! -e $target ]]; then mv -T "$old" "$target"; fi
  exit 1
fi
if [[ -n $old ]]; then ln -sfn "$old" "$releases/previous"; fi
echo "Pi Nexus installed. Use /reload in existing interactive sessions."
