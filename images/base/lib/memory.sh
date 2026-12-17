#!/usr/bin/env bash
# Per-agent long-term memory (opt-in, MULTICA_MEMORY_MCP=1): registers
# lib/memory-mcp.py as the `memory` MCP server with Claude Code and OpenCode.
# Runs after both CLIs are configured, because the OpenCode config is
# regenerated at every start and this amends it.

# shellcheck shell=bash

mr_configure_memory() {
    is_true "${MULTICA_MEMORY_MCP:-0}" || return 0

    local script="${MR_LIB_DIR:-/usr/local/lib/multica}/memory-mcp.py" config_file tmp
    # Exported so every agent process, and the MCP server it spawns, sees it.
    export MULTICA_MEMORY_DIR="${MULTICA_MEMORY_DIR:-${MULTICA_WORKSPACES_ROOT:-/workspaces}/.memory}"
    if ! mkdir -p "$MULTICA_MEMORY_DIR" 2>/dev/null; then
        warn "cannot create ${MULTICA_MEMORY_DIR}; agent memory disabled"
        return 0
    fi
    chmod 700 "$MULTICA_MEMORY_DIR" 2>/dev/null || true

    if command -v claude >/dev/null 2>&1; then
        # Remove first: user scope persists on the volume and add refuses duplicates.
        claude mcp remove --scope user memory >/dev/null 2>&1 </dev/null || true
        if claude mcp add --scope user memory -- python3 "$script" >/dev/null 2>&1 </dev/null; then
            log "Claude Code MCP → memory"
        else
            warn "could not register the memory MCP server with Claude Code"
        fi
    fi

    config_file="${OPENCODE_CONFIG:-${XDG_CONFIG_HOME:-$HOME/.config}/opencode/opencode.json}"
    if [ -f "$config_file" ]; then
        tmp="$(mktemp "${config_file}.XXXXXX" 2>/dev/null || true)"
        if [ -n "$tmp" ] && jq --arg s "$script" \
            '.mcp = ((.mcp // {}) + {memory: {type: "local", command: ["python3", $s], enabled: true}})' \
            "$config_file" >"$tmp" 2>/dev/null; then
            chmod 600 "$tmp" 2>/dev/null || true
            mv "$tmp" "$config_file"
            log "OpenCode MCP → memory"
        else
            rm -f "${tmp:-}"
            warn "could not register the memory MCP server with OpenCode"
        fi
    fi
}
