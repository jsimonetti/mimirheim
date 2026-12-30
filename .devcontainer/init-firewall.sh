#!/usr/bin/env bash
#
# Egress allowlist for the mimirheim development container.
#
# Applies a default-deny nftables policy to the container's own network
# namespace and allows outbound traffic only to the hosts that Claude Code,
# uv, npm and git need. Host names are resolved once, when the script runs;
# restart the container if an allowed service moves to new addresses.
#
# This script does not affect the host's firewall. It requires the
# NET_ADMIN and NET_RAW capabilities, granted in devcontainer.json.

set -euo pipefail

ALLOWED_DOMAINS=(
    # Claude Code: API, login, telemetry, error reporting
    api.anthropic.com
    claude.ai
    console.anthropic.com
    platform.claude.com
    statsig.anthropic.com
    statsig.com
    sentry.io
    # Python packages (uv sync)
    pypi.org
    files.pythonhosted.org
    # Claude Code updates (native build) and npm packages
    downloads.claude.ai
    registry.npmjs.org
    # GitHub content served outside the ranges in api.github.com/meta
    raw.githubusercontent.com
    objects.githubusercontent.com
    codeload.github.com
)

TABLE=devfw

# Resolve every allowed address before touching the ruleset. On a restart the
# previous table is still active, so it is removed first; on first start
# there is nothing to remove. Resolution happens with egress open, and the
# new ruleset is then applied in a single atomic nft transaction.
nft delete table inet "${TABLE}" 2>/dev/null || true

allowed=()

# GitHub publishes its address ranges; only IPv4 ranges are used.
echo "Fetching GitHub address ranges"
gh_ranges=$(curl -fsS --max-time 15 https://api.github.com/meta \
    | jq -r '(.web + .api + .git)[] | select(contains(":") | not)')
if [[ -z "${gh_ranges}" ]]; then
    echo "ERROR: no GitHub ranges received" >&2
    exit 1
fi
while read -r cidr; do
    allowed+=("${cidr}")
done <<< "${gh_ranges}"

for domain in "${ALLOWED_DOMAINS[@]}"; do
    ips=$(dig +short A "${domain}" | grep -E '^[0-9]+(\.[0-9]+){3}$' || true)
    if [[ -z "${ips}" ]]; then
        echo "ERROR: could not resolve ${domain}" >&2
        exit 1
    fi
    while read -r ip; do
        allowed+=("${ip}")
    done <<< "${ips}"
done

# Allow the default gateway, which also serves as the DNS forwarder under podman.
gateway_ip=$(ip -4 route show default | awk '{print $3; exit}')
if [[ -n "${gateway_ip}" ]]; then
    allowed+=("${gateway_ip}")
fi

elements=$(IFS=,; echo "${allowed[*]}")

echo "Applying ruleset with ${#allowed[@]} allowed entries"
nft -f - <<EOF
table inet ${TABLE} {
    set allowed4 {
        type ipv4_addr
        flags interval
        auto-merge
        elements = { ${elements} }
    }

    chain input {
        type filter hook input priority 0; policy drop;
        iif lo accept
        ct state established,related accept
    }

    chain output {
        type filter hook output priority 0; policy drop;
        oif lo accept
        ct state established,related accept
        udp dport 53 accept
        tcp dport 53 accept
        ip daddr @allowed4 accept
        # Reject rather than drop so blocked connections fail immediately.
        reject with icmpx type admin-prohibited
    }
}
EOF

echo "Verifying firewall"
if curl -fsS --max-time 5 https://example.com >/dev/null 2>&1; then
    echo "ERROR: example.com is reachable; firewall is not effective" >&2
    exit 1
fi
if ! curl -sS --max-time 10 -o /dev/null https://api.anthropic.com; then
    echo "ERROR: api.anthropic.com is not reachable" >&2
    exit 1
fi
echo "Firewall active"
