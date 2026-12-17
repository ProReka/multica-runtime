#!/usr/bin/env bash
# No network, credentials, or real agent CLIs required.
set -eu
cd "$(dirname "$0")/.."
python3 images/base/lib/memory-mcp.py --selftest
source images/base/lib/common.sh
source images/base/lib/memory.sh
root="$(mktemp -d)"
trap 'rm -rf "$root"' EXIT
mkdir -p "$root/bin" "$root/oc"
printf '#!/bin/sh\necho "$*" >> "%s/claude.log"\n' "$root" > "$root/bin/claude"
chmod +x "$root/bin/claude"
export PATH="$root/bin:$PATH" HOME="$root" MULTICA_WORKSPACES_ROOT="$root" \
    OPENCODE_CONFIG="$root/oc/opencode.json" MR_LIB_DIR=/lib-dir
log() { :; }
echo '{"mcp":{"other":{}}}' > "$OPENCODE_CONFIG"

mr_configure_memory
[ ! -e "$root/claude.log" ] && [ ! -d "$root/.memory" ] || { echo "memory must be opt-in"; exit 1; }

MULTICA_MEMORY_MCP=1 mr_configure_memory
MULTICA_MEMORY_MCP=1 mr_configure_memory
[ "$MULTICA_MEMORY_DIR" = "$root/.memory" ] && [ "$(stat -c %a "$root/.memory" 2>/dev/null || stat -f %Lp "$root/.memory")" = 700 ]
grep -qx 'mcp add --scope user memory -- python3 /lib-dir/memory-mcp.py' "$root/claude.log"
jq -e '.mcp.other and .mcp.memory.command == ["python3", "/lib-dir/memory-mcp.py"]' "$OPENCODE_CONFIG" >/dev/null
printf 'Memory MCP OK.\n'
