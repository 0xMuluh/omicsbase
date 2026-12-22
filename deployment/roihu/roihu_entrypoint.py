"""Adapt upstream's Agent Canvas entrypoint for a per-user Reports job on Roihu.

On a shared compute node every service must listen on 127.0.0.1 only, and the page
server must ask for the session key instead of writing it into the page. Each change
is anchored on a line of upstream's script; if upstream moves one, this stops instead
of producing an entrypoint that listens on all interfaces.

The OmicsBase gateway (editor, report viewer, OmicsBase's launch API) starts as on the
VM (patch_entrypoint.py, next to this file in the build), on the job's own random port
$OMICSBASE_GATEWAY_PORT. Conversation listing stays upstream's: the job has one user.

    python3 roihu_entrypoint.py <upstream entrypoint.sh> <output> [session]

With `session`, the entrypoint of a container session on a server install (see session()).
"""
import sys

from patch_entrypoint import _insert_after, add_gateway, use_agent_venv

GATEWAY_ROUTES = ("/api/omicsbase", "/api/vscode")

CHANGES = [
    # Agent server and automation server.
    ("    --host 0.0.0.0 \\\n", "    --host 127.0.0.1 \\\n", 2),
    # Page server, IPv6 default and its IPv4 fallback.
    ('STATIC_SERVER_BIND_HOST="::"\n', 'STATIC_SERVER_BIND_HOST="127.0.0.1"\n', 1),
    ('  STATIC_SERVER_BIND_HOST="0.0.0.0"\n', '  STATIC_SERVER_BIND_HOST="127.0.0.1"\n', 1),
    ('  --port "$PORT" \\\n  --host "$STATIC_SERVER_BIND_HOST" \\\n',
     '  --port "$PORT" \\\n  --host "$STATIC_SERVER_BIND_HOST" --auth-required \\\n', 1),
]


def adapt(script: str) -> str:
    for old, new, count in CHANGES:
        found = script.count(old)
        if found != count:
            sys.exit(f"roihu entrypoint: expected {count} of {old!r}, found {found}")
        script = script.replace(old, new)
    # Any remaining wildcard address outside comments and log messages is a bind we missed.
    for line in script.splitlines():
        code = line.strip()
        if code.startswith("#") or code.startswith("log "):
            continue
        if "0.0.0.0" in code or '"::"' in code:
            sys.exit(f"roihu entrypoint: wildcard address left in: {code}")
    return script


def session(script: str) -> str:
    """A container session of a server install (reports_launcher.py): as on Roihu, but the page
    server listens on every address of the container, whose network only the router shares,
    and files stay writable for the app and the engine in the same group, as in the local
    install. The agent server, automation and gateway stay on 127.0.0.1. Of the services only the
    gateway gets the report's key for the install's model proxy (add_gateway hands it on)."""
    script = adapt(script).replace('STATIC_SERVER_BIND_HOST="127.0.0.1"\n', 'STATIC_SERVER_BIND_HOST="0.0.0.0"\n')
    return _insert_after(script, "log() { printf '[agent-canvas] %s\\n' \"$*\"; }\n",
                         "# OmicsBase: report files stay writable for the app and the engine, in the same group.\numask 002\n"
                         "export -n OMICSBASE_SESSION_MODELS_KEY\n")


if __name__ == "__main__":
    src, dst = sys.argv[1], sys.argv[2]
    variant = sys.argv[3] if len(sys.argv) > 3 else "roihu"
    with open(src) as f:
        upstream = f.read()
    adapted = session(upstream) if variant == "session" else adapt(upstream)
    with open(dst, "w") as f:
        f.write(add_gateway(use_agent_venv(adapted), "${OMICSBASE_GATEWAY_PORT}", GATEWAY_ROUTES))
