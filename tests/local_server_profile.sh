#!/bin/sh
# The local install's server profile: with a domain in .env, every public address is https,
# the HTTPS container is in the configuration, services get only the secrets they need, and
# both Caddyfiles are valid; the server's sends only notes' run files to the engine. Uses only
# the caddy image. Run from the repository root.
set -eu
ROOT=$(pwd)
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
cp local/docker-compose.yml local/server.Caddyfile local/reports-gate.Caddyfile "$WORK/"
cd "$WORK"
cat > .env <<ENV
OMICSBASE_AUTH_SECRET=x
OMICSBASE_ENGINE_SECRET=x
OMICSBASE_LINK_SECRET=x
OMICSBASE_LAUNCHER_SECRET=x
MEILI_MASTER_KEY=x
MONGO_PASSWORD=x
RAG_DB_PASSWORD=x
OMICSBASE_DOMAIN=omics.example.org
OMICSBASE_URL=https://omics.example.org
OMICSBASE_REPORTS_URL=https://omics.example.org:8443
OMICSBASE_ENGINE_PUBLIC_URL=https://omics.example.org/omics-engine
TRUST_PROXY=1
COMPOSE_PROFILES=server,files
RAG_OPENAI_API_KEY=k
ALLOW_REGISTRATION=false
ENV
docker compose config --format json | python3 -c '
import json, sys
services = json.load(sys.stdin)["services"]
env = {name: s.get("environment") or {} for name, s in services.items()}
checks = {
    "the HTTPS container is configured": "proxy" in services,
    "the app knows its https address": env["api"].get("DOMAIN_SERVER") == "https://omics.example.org",
    "the app trusts one proxy": env["api"].get("TRUST_PROXY") == "1",
    "registration follows .env": env["api"].get("ALLOW_REGISTRATION") == "false",
    "Reports is announced on 8443": env["api"].get("OMICSBASE_OPENHANDS_PUBLIC_URL") == "https://omics.example.org:8443",
    "the engine hands out https plot addresses": env["engine"].get("BASE_URL") == "https://omics.example.org/omics-engine",
    "the engine is not given the Reports secret": "OMICSBASE_AUTH_SECRET" not in env["engine"],
    "file search gets its key": env["rag_api"].get("RAG_OPENAI_API_KEY") == "k",
    "file search gets none of the other secrets in .env": not [k for k in env["rag_api"] if k.startswith(("OMICSBASE_", "M"))],
    "Reports sessions answer the https app": env["reports-launcher"].get("DOMAIN_CLIENT") == "https://omics.example.org",
}
failed = [name for name, ok in checks.items() if not ok]
for name in checks:
    print(("FAIL: " if name in failed else "ok: ") + name)
sys.exit(1 if failed else 0)'
docker run --rm -e OMICSBASE_DOMAIN=omics.example.org -v "$PWD/server.Caddyfile:/etc/caddy/Caddyfile:ro" \
  caddy:2.10-alpine caddy adapt --config /etc/caddy/Caddyfile --pretty > caddy.json
for file in server.Caddyfile reports-gate.Caddyfile; do
  docker run --rm -e OMICSBASE_DOMAIN=omics.example.org -v "$PWD/$file:/etc/caddy/Caddyfile:ro" \
    caddy:2.10-alpine caddy validate --config /etc/caddy/Caddyfile >/dev/null
done
python3 - caddy.json <<'PY'
import json, re, sys
text = open(sys.argv[1]).read()
pattern = re.search(r'"path_regexp":\s*\{[^}]*"pattern":\s*"([^"]+)"', text).group(1).encode().decode("unicode_escape")
allowed = ["/omics-engine/projects/n1/runs/r1/plot.png"]
refused = ["/omics-engine/projects/n1/_site/index.html", "/omics-engine/api/projects/n1/status",
           "/omics-engine/api/projects/n1/render", "/omics-engine/api/execute", "/omics-engine/sse", "/omics-engine/api/knowledge/search",
           "/omics-engine/api/projects/n1/data/x.csv", "/omics-engine/projects/n1/data/x.csv"]
bad = [p for p in allowed if not re.match(pattern, p)] + [p for p in refused if re.match(pattern, p)]
print("FAIL: engine paths " + ", ".join(bad) if bad else "ok: only notes' run files reach the engine")
sys.exit(1 if bad else 0)
PY
echo "ok: the Caddyfiles are valid"
