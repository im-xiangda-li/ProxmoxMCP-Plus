#!/usr/bin/env bash
# Run against a built wheel from either supported Python version.
set -euo pipefail

if [[ $# -ne 1 || ! -f "$1" ]]; then
    echo "Usage: bash scripts/check_mcp_sdk.sh <wheel>" >&2
    exit 2
fi

scratch_dir=$(mktemp -d)
trap 'rm -rf -- "$scratch_dir"' EXIT

python -m venv "$scratch_dir/sdk1" "$scratch_dir/sdk2"
sdk1="$scratch_dir/sdk1/bin/python"
sdk2="$scratch_dir/sdk2/bin/python"

"$sdk1" -m pip install "$1" 'mcp==1.30.0'
"$sdk1" -m pip check
"$sdk1" -I "$(dirname "$0")/check_mcp_stdio.py"

# The runtime lock's mcpo permits 2.x, so a newer mcpo cap cannot mask a
# missing upper bound in our wheel.
"$sdk2" -m pip install 'mcp==2.4.1' 'mcpo==0.0.20'
"$sdk2" -m pip check
"$sdk2" -I -c '
from importlib.metadata import version
from mcp.server.mcpserver import MCPServer

assert version("mcp") == "2.4.1"
assert MCPServer("compat-check").name == "compat-check"
print("Verified installed MCP SDK", version("mcp"))
'
resolver_log="$scratch_dir/resolver.log"
if "$sdk2" -m pip install "$1" 'mcp==2.4.1' 'mcpo==0.0.20' > "$resolver_log" 2>&1; then
    cat "$resolver_log"
    echo "The wheel unexpectedly accepts MCP SDK 2.4.1" >&2
    exit 1
fi
cat "$resolver_log"
grep -Fq 'ResolutionImpossible' "$resolver_log"
grep -Eq '^[[:space:]]+proxmox-mcp-plus .* depends on mcp<2([., ]|$)' "$resolver_log"
