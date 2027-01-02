"""What the Compose files hand to each service, that the two gates in front of Reports
(omicsbase.utu.fi's Caddyfile and the local install's) keep the same rules, and that the
gateway's own pages load nothing from other sites."""
import hashlib
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
LOCAL, SERVER = ROOT / "local/docker-compose.yml", ROOT / "deployment/docker-compose.override.yml"
GATEWAY = ROOT / "docker/openhands/gateway"


class Compose(yaml.SafeLoader):
    """Compose's own tags (!override, !reset) read as plain values."""


Compose.add_multi_constructor("!", lambda loader, tag, node: loader.construct_sequence(node))


def service(file, name):
    return yaml.load(file.read_text(), Compose)["services"][name]


def variables(file, name):
    return {line.partition("=")[0] for line in service(file, name)["environment"]}


@pytest.mark.parametrize("file", [LOCAL, SERVER])
def test_the_engine_holds_only_the_secret_it_shares_with_the_app(file):
    given = variables(file, "engine")
    assert "OMICSBASE_ENGINE_SECRET" in given and "OMICSBASE_AUTH_SECRET" not in given


@pytest.mark.parametrize("file", [LOCAL, SERVER])
def test_file_search_gets_its_own_settings_and_not_the_whole_env_file(file):
    # The server's Compose file is LibreChat's, which loads .env, so the override must empty the list.
    assert service(file, "rag_api").get("env_file", [] if file is LOCAL else None) == []
    given = variables(file, "rag_api")
    assert {"JWT_SECRET", "OPENAI_API_KEY", "RAG_OPENAI_API_KEY", "EMBEDDINGS_PROVIDER"} <= given
    assert not {name for name in given if name.startswith(("OMICSBASE_", "CREDS_", "MONGO", "MEILI"))}


@pytest.mark.parametrize("name, file", [("reports-gate", "reports-gate.Caddyfile"), ("proxy", "server.Caddyfile")])
def test_an_update_starts_caddy_again_when_its_rules_changed(name, file):
    """A running Caddy keeps the rules it started with, and Compose makes a new container when the
    service changes, not when a file it mounts does. After a change, put the new value in the label."""
    rules = hashlib.sha256((ROOT / "local" / file).read_bytes()).hexdigest()[:12]
    assert service(LOCAL, name).get("labels", {}).get("org.omicsbase.caddyfile") == rules


def gate(file, router):
    """The rules between taking the request and handing it to the session, without comments."""
    lines = [line.strip() for line in file.read_text().replace(router, "router:").splitlines()]
    lines = [line for line in lines if line and not line.startswith("#")]
    return lines[lines.index("request_header -X-Roihu-Port"):]


def test_both_gates_keep_the_same_rules():
    local = gate(ROOT / "local/reports-gate.Caddyfile", "reports-link:")
    server = gate(ROOT / "deployment/Caddyfile.production", "127.0.0.1:")
    end = local.index("handle_response @pdf {")
    assert local[:end] == server[:end]
    assert "header_up -Cookie" in local[:end]


def test_what_an_agent_wrote_is_sandboxed_wherever_browsers_open_it():
    """As published reports: its scripts run, with no address of their own."""
    text = (ROOT / "deployment/Caddyfile.production").read_text()
    policy = re.search(r'handle /r/\* \{.*?Content-Security-Policy ("[^"]+")', text, re.S).group(1)
    assert "allow-same-origin" not in policy
    engine = lambda file: file.read_text().split("handle /omics-engine/* {")[1].split("respond ")[0]
    for part in (text.split("{$OMICSBASE_WORKSPACE_HOST} {")[1], (ROOT / "local/reports-gate.Caddyfile").read_text(),
                 engine(ROOT / "deployment/Caddyfile.production"), engine(ROOT / "local/server.Caddyfile")):
        assert f"Content-Security-Policy {policy}" in part


@pytest.mark.parametrize("file", sorted([*GATEWAY.glob("*.html"), *GATEWAY.glob("assets/*")]), ids=lambda file: file.name)
def test_the_report_viewer_and_the_file_editor_name_no_other_site(file):
    """Their scripts, styles and fonts come from Reports itself, so both open without the internet."""
    assert re.findall(r"https?://\S+|[\"'(]//\w\S+", file.read_text()) == []


def test_browsers_reach_the_notes_engines_run_files_only():
    for file in ("deployment/Caddyfile.production", "local/server.Caddyfile"):
        [pattern] = re.findall(r"path_regexp (\^/omics-engine/\S+)", (ROOT / file).read_text())
        assert re.match(pattern, "/omics-engine/projects/n1/runs/r1/plots/plot_001.png")
        for path in ("projects/n1/_site/index.html", "projects/n1/data/x.csv", "api/projects/n1/status",
                     "api/projects/n1/render", "api/execute", "sse"):
            assert not re.match(pattern, f"/omics-engine/{path}")
