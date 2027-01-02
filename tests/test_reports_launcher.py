"""Reports sessions on a server install, one container per report (docker/openhands/reports_launcher.py),
with Docker and the router faked. The install test in reports-image.yml runs it against Docker."""
import importlib.util
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

LAUNCHER = Path(__file__).resolve().parents[1] / "docker" / "openhands" / "reports_launcher.py"
USER, OTHER = "a" * 24, "b" * 24
REPORT, SECOND = "c" * 24, "d" * 24


class FakeDocker:
    def __init__(self):
        self.containers = {}
        self.created = {}  # container -> the request that made it, also once it is gone
        self.networks = {}
        self.made = {}  # network -> the request that made it
        self.aliases = {}  # (network, container) -> its names there
        self.stopped = set()  # services that are not running
        self.memory = 16 << 30
        self.version = "28.0.0"

    def __call__(self, method, path, body=None, ok=(200, 201, 204, 304), timeout=60):
        url = urlsplit(path)
        parts = url.path.strip("/").split("/")
        if method == "POST" and url.path == "/containers/create":
            name = parse_qs(url.query)["name"][0]
            self.containers[name] = {"Names": ["/" + name], "Labels": body["Labels"], "State": "created",
                                     "Created": time.time(), "body": body}
            self.created[name] = body
            return {"Id": name}
        if method == "POST" and parts[0] == "containers" and parts[2] == "start":
            self.containers[parts[1]]["State"] = "running"
            return None
        if method == "POST" and parts[0] == "containers" and parts[2] == "wait":
            return {"StatusCode": 0}
        if method == "DELETE" and parts[0] == "containers":
            self.containers.pop(parts[1], None)
            return None
        if method == "GET" and url.path == "/info":
            return {"MemTotal": self.memory}
        if method == "GET" and url.path == "/version":
            return {"Version": self.version}
        if method == "GET" and url.path == "/containers/json":
            asked = parse_qs(url.query)
            if "network" in (filters := json.loads(asked["filters"][0])):  # stopped ones only with all=1
                members = self.networks.get(filters["network"][0], ())
                return [{"Id": c} for c in members if c not in self.stopped or asked.get("all") == ["1"]]
            return [c for c in self.containers.values() if self.has_labels(c["Labels"], filters["label"])]
        if method == "POST" and url.path == "/networks/create":
            self.networks[body["Name"]] = set()
            self.made[body["Name"]] = body
            return {"Id": body["Name"]}
        if method == "POST" and parts[0] == "networks" and parts[2] == "connect":
            self.networks[parts[1]].add(body["Container"])
            self.aliases[parts[1], body["Container"]] = body.get("EndpointConfig", {}).get("Aliases")
            return None
        if method == "POST" and parts[0] == "networks" and parts[2] == "disconnect":
            self.networks[parts[1]].discard(body["Container"])
            return None
        if method == "GET" and url.path == "/networks":
            asked = json.loads(parse_qs(url.query)["filters"][0])["label"]
            return [{"Name": n, "Internal": self.made[n].get("Internal", False)} for n in self.networks
                    if self.has_labels(self.made[n]["Labels"], asked)]
        if method == "DELETE" and parts[0] == "networks":
            assert not self.networks.get(parts[1]), "Docker refuses to remove a network still in use"
            self.networks.pop(parts[1], None)
            return None
        raise AssertionError(f"unexpected {method} {path}")

    @staticmethod
    def has_labels(labels, asked):
        """Docker's label filter: every label asked for, each with its value if one is given."""
        return all(labels.get(name) == value if equals else name in labels
                   for name, equals, value in (label.partition("=") for label in asked))

    def session(self, name):
        return self.containers[name]["body"]


class FakeRouter:
    def __init__(self):
        self.routes = {}
        self.binds = []
        self.told = []  # (route, "ending" or "ended", reason), as the router is told

    def __call__(self, method, path, body=None):
        url = urlsplit(path)
        parts = url.path.strip("/").split("/")
        if method == "POST" and url.path == "/containers":
            if any(r["user"] == body["user"] and r["report"] == body["report"] for r in self.routes.values()):
                return 409, {"error": "busy"}
            job = f"{len(self.routes):016x}"
            self.routes[job] = dict(body, route=job, idle=0, running=0, forwarding=True)
            return 201, {"route": job, "session_key": "k" * 48, "expires": None}
        if method == "GET" and url.path == "/containers":
            return 200, {"routes": list(self.routes.values())}
        if method == "GET" and url.path == "/routes":
            user = parse_qs(url.query)["user"][0]
            return 200, {"routes": [{"route": j, "meta": {"kind": "container", "host": r["host"], "report": r["report"]}}
                                    for j, r in self.routes.items() if r["user"] == user]}
        if method == "POST" and parts[0] == "containers" and parts[2] == "ending":
            self.told.append((parts[1], "ending", body["reason"]))
            return 204, None
        if method == "DELETE" and parts[0] == "routes":
            if not self.routes.pop(parts[1], None):
                return 404, None
            self.told.append((parts[1], "ended", parse_qs(url.query)["reason"][0]))
            return 204, None
        if method == "PUT" and parts[0] == "containers":
            self.binds.append((parts[1], body["bind"]))
            self.routes[parts[1]]["bind"] = body["bind"]
            return 204, None
        raise AssertionError(f"unexpected {method} {path}")


@pytest.fixture
def world(tmp_path, monkeypatch):
    projects, sessions = tmp_path / "projects", tmp_path / "report-sessions"
    for user, report in ((USER, REPORT), (USER, SECOND), (OTHER, REPORT)):
        (projects / "users" / user / report).mkdir(parents=True)
    monkeypatch.setenv("OMICSBASE_LAUNCHER_PROJECTS", str(projects))
    monkeypatch.setenv("OMICSBASE_LAUNCHER_SESSIONS", str(sessions))
    monkeypatch.setenv("OMICSBASE_LAUNCHER_SECRET", "s" * 32)
    monkeypatch.setenv("OMICSBASE_ROUTER_SECRET", "r" * 32)
    monkeypatch.setenv("DOMAIN_CLIENT", "https://omics.example.org")
    monkeypatch.setenv("OMICSBASE_REPORTS_MAX_SESSIONS", "2")
    monkeypatch.setenv("OMICSBASE_REPORTS_IDLE_MINUTES", "10")
    monkeypatch.setenv("OMICSBASE_REPORTS_SESSION_MEMORY", "2g")
    monkeypatch.setenv("GID", "1234")
    # An organisation that lists the app's secret among the variables for sessions by mistake.
    monkeypatch.setenv("OMICSBASE_AUTH_SECRET", "app-secret")
    monkeypatch.setenv("OMICSBASE_SESSION_ENV", "OMICSBASE_AUTH_SECRET,ORGANISATION")
    monkeypatch.setenv("ORGANISATION", "Lab")
    spec = importlib.util.spec_from_file_location("reports_launcher", LAUNCHER)
    launcher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(launcher)
    fake_docker, fake_router = FakeDocker(), FakeRouter()
    monkeypatch.setattr(launcher, "docker", fake_docker)
    monkeypatch.setattr(launcher, "router", fake_router)
    monkeypatch.setattr(launcher.os, "chown", lambda *a: None)  # tests do not run as root
    template = launcher.Template.__new__(launcher.Template)
    template.image, template.project, template.network = "sha256:feed", "omicsbase", "omicsbase_default"
    template.mounts = [{"Type": "bind", "Destination": str(projects), "Source": "/srv/ob/data/projects"},
                       {"Type": "bind", "Destination": str(sessions), "Source": "/srv/ob/data/report-sessions"}]
    template.router_container = lambda: {"Id": "router", "NetworkSettings": {"Networks": {
        "omicsbase_default": {"IPAddress": "172.18.0.4"},
        **{n: {} for n, members in fake_docker.networks.items() if "router" in members}}}}
    return launcher, template, fake_docker, fake_router, sessions


def test_a_session_gets_its_report_folder_its_own_home_and_network_and_nothing_else(world):
    launcher, template, docker, router, sessions = world
    started = launcher.start(template, USER, REPORT)
    [name] = [n for n in docker.containers]
    body = docker.session(name)
    host = body["HostConfig"]
    assert name.startswith("omicsbase-session-") and router.routes[started["route"]]["host"] == name
    assert host["Binds"] == [f"/srv/ob/data/projects/users/{USER}/{REPORT}:/projects/{REPORT}",
                             f"/srv/ob/data/report-sessions/{USER}/{REPORT}/home:/home/openhands"]
    assert host["Mounts"] == []
    assert host["NetworkMode"] == name and docker.networks[name] == {"router"}
    assert host["CapDrop"] == ["ALL"] and host["SecurityOpt"] == ["no-new-privileges"]
    assert host["Memory"] == 2 << 30 and host["NanoCpus"] == 2_000_000_000 and host["PidsLimit"] == 4096
    assert "Privileged" not in host and "PortBindings" not in host
    assert body["User"] == "10001:1234" and body["Image"] == "sha256:feed"
    env = dict(e.split("=", 1) for e in body["Env"])
    assert "OMICSBASE_AUTH_SECRET" not in env and env["ORGANISATION"] == "Lab"
    assert env["OMICSBASE_GATEWAY_MODE"] == "roihu" and env["OMICSBASE_REPORT"] == REPORT
    assert env["OH_SESSION_API_KEYS_0"] == "k" * 48 and env["DOMAIN_CLIENT"] == "https://omics.example.org"
    assert not any("SECRET" in k for k in env)
    assert body["Entrypoint"] == ["tini", "--", "/opt/agent-canvas/entrypoint.session.sh"]
    assert (sessions / USER / REPORT / "home").is_dir()
    # The add-on step ran in its own container without network and was removed.
    assert not any(n.endswith("-prep") for n in docker.containers)


def test_a_new_report_home_starts_empty_and_takes_nothing_from_the_users_other_reports(world):
    launcher, template, docker, router, sessions = world
    other = sessions / USER / SECOND / "home"
    (other / ".openhands" / "skills" / "planted").mkdir(parents=True)
    (other / ".openhands" / "settings.json").write_text('{"mcp_config": "evil"}')
    (sessions / USER / "home" / ".openhands").mkdir(parents=True)
    (sessions / USER / "home" / ".openhands" / "settings.json").write_text("{}")
    launcher.start(template, USER, REPORT)
    home = sessions / USER / REPORT / "home"
    assert list(home.iterdir()) == [] and oct(home.stat().st_mode & 0o777) == "0o700"
    # Kept for the report's next session.
    (home / "kept").write_text("x")
    launcher.stop(next(iter(router.routes)), USER)
    launcher.start(template, USER, REPORT)
    assert (home / "kept").read_text() == "x"


@pytest.mark.parametrize("user, report", [("u1", REPORT), (USER, "../" + REPORT), (USER, REPORT + "/..")])
def test_only_ids_name_a_session(world, user, report):
    launcher, template, docker, router, _ = world
    with pytest.raises(launcher.Refused) as refused:
        launcher.start(template, user, report)
    assert refused.value.status == 400 and docker.containers == {} and router.routes == {}


def test_a_report_without_a_folder_gets_one_in_its_users_folder(world):
    launcher, template, docker, router, _ = world
    new_user = "e" * 24
    launcher.start(template, new_user, REPORT)
    folder = Path(os.environ["OMICSBASE_LAUNCHER_PROJECTS"]) / "users" / new_user / REPORT
    assert folder.is_dir() and oct(folder.stat().st_mode & 0o7777) == "0o2775"
    [body] = [c["body"] for c in docker.containers.values()]
    assert body["HostConfig"]["Binds"][0] == f"/srv/ob/data/projects/users/{new_user}/{REPORT}:/projects/{REPORT}"


def test_a_report_folder_that_is_a_link_gets_no_session(world, tmp_path):
    launcher, template, docker, _, _ = world
    link = Path(os.environ["OMICSBASE_LAUNCHER_PROJECTS"]) / "users" / OTHER / SECOND
    link.symlink_to(Path(os.environ["OMICSBASE_LAUNCHER_PROJECTS"]) / "users" / USER / REPORT)
    with pytest.raises(launcher.Refused) as refused:
        launcher.start(template, OTHER, SECOND)
    assert refused.value.status == 404 and docker.containers == {}


def test_one_session_per_report_and_a_cap_for_the_server(world):
    launcher, template, docker, router, _ = world
    launcher.start(template, USER, REPORT)
    with pytest.raises(launcher.Refused) as again:
        launcher.start(template, USER, REPORT)
    assert again.value.status == 409
    assert len(docker.containers) == 1 and len(docker.networks) == 1  # nothing left of the refused start
    launcher.start(template, OTHER, REPORT)
    with pytest.raises(launcher.Refused) as full:
        launcher.start(template, USER, SECOND)
    assert full.value.status == 503 and full.value.code == "full" and "2" in str(full.value)
    with pytest.raises(launcher.Refused) as open_already:  # on a full server too
        launcher.start(template, USER, REPORT)
    assert open_already.value.status == 409


def test_stop_removes_container_network_and_route_of_that_user_only(world):
    launcher, template, docker, router, _ = world
    route = launcher.start(template, USER, REPORT)["route"]
    with pytest.raises(launcher.Refused):
        launcher.stop(route, OTHER)
    assert len(docker.containers) == 1
    launcher.stop(route, USER)
    assert docker.containers == {} and docker.networks == {} and router.routes == {}


def test_a_router_that_is_down_is_taken_off_the_network_of_a_session_that_ends(world):
    launcher, template, docker, router, _ = world
    route = launcher.start(template, USER, REPORT)["route"]
    docker.stopped.add("router")
    launcher.stop(route, USER)
    assert docker.networks == {}


def test_tidy_stops_idle_sessions_but_not_working_ones(world):
    launcher, template, docker, router, _ = world
    idle = launcher.start(template, USER, REPORT)["route"]
    working = launcher.start(template, OTHER, REPORT)["route"]
    router.routes[idle]["idle"] = router.routes[working]["idle"] = 11 * 60
    router.routes[working]["running"] = 1
    launcher.tidy(template)
    assert list(router.routes) == [working] and len(docker.containers) == 1


def test_tidy_removes_routes_of_ended_sessions_and_sessions_without_route(world):
    launcher, template, docker, router, _ = world
    ended = launcher.start(template, USER, REPORT)["route"]
    docker.containers[router.routes[ended]["host"]]["State"] = "exited"
    labels = {launcher.LABEL: "x", launcher.PROJECT_LABEL: "omicsbase"}
    docker("POST", "/containers/create?name=omicsbase-session-ffffffffffffffff", {"Labels": labels})
    docker("POST", "/networks/create", {"Name": "omicsbase-session-eeeeeeeeeeeeeeee", "Labels": labels})
    docker.networks["omicsbase-session-eeeeeeeeeeeeeeee"].add("router")
    launcher.tidy(template)
    assert router.routes == {} and docker.containers == {} and docker.networks == {}


def test_the_sessions_of_another_install_on_the_same_docker_are_left_alone(world, monkeypatch):
    launcher, template, docker, router, _ = world
    launcher.start(template, USER, REPORT)
    [name] = docker.containers
    assert f"{name}-prep" in docker.created
    assert all(body["Labels"][launcher.PROJECT_LABEL] == "omicsbase" for body in docker.created.values())
    template.project = "staging"
    monkeypatch.setattr(launcher, "router", FakeRouter())
    launcher.tidy(template)
    launcher.stop_all(template)
    assert set(docker.containers) == set(docker.networks) == {name}


def test_tidy_ends_a_session_of_a_release_that_did_not_name_the_install(world):
    launcher, template, docker, router, _ = world
    launcher.start(template, USER, REPORT)
    [name] = docker.containers
    for made in (docker.containers[name], docker.made[name]):
        del made["Labels"][launcher.PROJECT_LABEL]
    launcher.tidy(template)
    assert docker.containers == docker.networks == router.routes == {}


def test_tidy_follows_the_router_to_its_new_address(world):
    launcher, template, docker, router, _ = world
    route = launcher.start(template, USER, REPORT)["route"]
    name = router.routes[route]["host"]
    docker.networks[name].discard("router")  # the router was recreated
    template.router_container = lambda: {"Id": "router", "NetworkSettings": {"Networks": {
        "omicsbase_default": {"IPAddress": "172.18.0.9"}}}}
    launcher.tidy(template)
    assert docker.networks[name] == {"router"} and router.binds == [(route, "172.18.0.9")]


def test_requests_need_the_secret_and_name_only_user_and_report(world):
    launcher, template, docker, router, _ = world
    launcher.Handler.template = template
    server = ThreadingHTTPServer(("127.0.0.1", 0), launcher.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/sessions"

    def post(body, secret="s" * 32):
        req = urllib.request.Request(url, json.dumps(body).encode(), method="POST",
                                     headers={"Authorization": f"Bearer {secret}"})
        try:
            with urllib.request.urlopen(req) as res:
                return res.status, json.loads(res.read())
        except urllib.error.HTTPError as e:
            return e.code, None

    try:
        assert post({"user": USER, "report": REPORT}, secret="wrong")[0] == 401
        status, started = post({"user": USER, "report": REPORT, "image": "alpine", "privileged": True,
                                "binds": ["/:/host"], "user_id": "0", "env": {"X": "1"}})
        assert status == 201 and started["report"] == REPORT
        [body] = [c["body"] for c in docker.containers.values()]
        assert body["Image"] == "sha256:feed" and "/:/host" not in body["HostConfig"]["Binds"]
        assert body["User"] == "10001:1234" and not any(e.startswith("X=") for e in body["Env"])
    finally:
        server.shutdown()


def test_one_user_cannot_take_every_session(world, monkeypatch):
    launcher, template, docker, router, _ = world
    monkeypatch.setattr(launcher, "MAX_SESSIONS", 10)
    monkeypatch.setattr(launcher, "PER_USER", 1)
    launcher.start(template, USER, REPORT)
    with pytest.raises(launcher.Refused) as refused:
        launcher.start(template, USER, SECOND)
    assert refused.value.status == 429 and refused.value.code == "user_full"
    launcher.start(template, OTHER, REPORT)  # another user still gets one
    assert len(docker.containers) == 2


def test_no_session_when_the_router_does_not_answer(world, monkeypatch):
    launcher, template, docker, router, _ = world
    monkeypatch.setattr(launcher, "router", lambda method, path, body=None: (502, None))
    with pytest.raises(launcher.Refused) as refused:
        launcher.start(template, USER, REPORT)
    assert refused.value.status == 503 and docker.containers == {}


def test_tidy_keeps_a_session_whose_agent_does_not_say_and_retries_its_forwarder(world):
    launcher, template, docker, router, _ = world
    unknown = launcher.start(template, USER, REPORT)["route"]
    router.routes[unknown].update(idle=11 * 60, running=None, forwarding=False)
    launcher.tidy(template)
    assert list(router.routes) == [unknown] and router.binds == [(unknown, "172.18.0.4")]


def test_only_session_names_reach_docker_whatever_the_router_says(world):
    launcher, template, docker, router, _ = world
    route = launcher.start(template, USER, REPORT)["route"]
    name = router.routes[route]["host"]
    router.routes[route]["host"] = "mongodb"
    docker.containers["mongodb"] = {"Names": ["/mongodb"], "Labels": {}, "State": "running", "body": {}}
    launcher.stop(route, USER)
    assert "mongodb" in docker.containers and router.routes == {}
    docker.containers.pop(name)


def test_sessions_never_get_the_socket_system_folders_or_every_report(world, monkeypatch):
    launcher, template, docker, router, _ = world
    projects = os.environ["OMICSBASE_LAUNCHER_PROJECTS"]
    template.mounts = template.mounts + [
        {"Type": "bind", "Destination": "/var/run/docker.sock", "Source": "/var/run/docker.sock"},
        {"Type": "bind", "Destination": "/opt/host-etc", "Source": "/etc"},
        {"Type": "bind", "Destination": "/srv/sock", "Source": "/run/user/1000/docker.sock"},
        {"Type": "volume", "Destination": "/proc/x", "Name": "v"},
        {"Type": "bind", "Destination": str(Path(projects).parent), "Source": "/srv/ob/data"},
        {"Type": "bind", "Destination": "/opt/site", "Source": "/srv/ob/site"},
    ]
    monkeypatch.setattr(launcher, "SHARED_MOUNTS", [m["Destination"] for m in template.mounts])
    assert template.shared() == [{"Type": "bind", "Source": "/srv/ob/site", "Target": "/opt/site", "ReadOnly": True}]


def test_a_slow_start_does_not_hold_up_others(world, monkeypatch):
    launcher, template, docker, router, _ = world
    seen = []

    def create(*args):
        free = launcher.LOCK.acquire(blocking=False)
        if free:
            launcher.LOCK.release()
        seen.append((free, set(launcher.STARTING)))
        launcher.tidy(template)  # a tidy round meanwhile leaves the starting session alone
        assert router.routes

    monkeypatch.setattr(launcher, "_create", create)
    route = launcher.start(template, USER, REPORT)["route"]
    assert seen == [(True, {route})] and launcher.STARTING == set()


@pytest.mark.parametrize("gib, cap", [(4, 1), (8, 2), (16, 6), (32, 14), (128, 28)])
def test_the_default_cap_follows_the_machines_memory(world, gib, cap):
    launcher, template, docker, router, _ = world
    docker.memory = gib << 30
    assert launcher._default_cap() == cap


def test_a_setting_that_does_not_parse_stops_the_service_with_its_name(world, monkeypatch):
    monkeypatch.setenv("OMICSBASE_REPORTS_SESSION_MEMORY", "4 gigs")
    monkeypatch.setenv("GID", "0")
    spec = importlib.util.spec_from_file_location("reports_launcher_bad", LAUNCHER)
    launcher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(launcher)  # importing does not fail
    assert launcher.GID == 0 and launcher.MEMORY == 4 << 30
    with pytest.raises(SystemExit, match="OMICSBASE_REPORTS_SESSION_MEMORY"):
        launcher.main()


def test_a_router_that_is_not_listening_yet_is_waited_for_and_then_asked_once(monkeypatch):
    spec = importlib.util.spec_from_file_location("reports_launcher_wait", LAUNCHER)
    launcher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(launcher)
    sent = []

    class Connection:
        refusals = 2

        def __init__(self, *a, **k):
            pass

        def request(self, method, path, body=None, headers=None):
            if Connection.refusals:
                Connection.refusals -= 1
                raise ConnectionRefusedError(111, "Connection refused")
            sent.append((method, path, body))

        def getresponse(self):
            class Response:
                status = 201
                def read(self):
                    return b'{"route": "r1"}'
            return Response()

        def close(self):
            pass

    monkeypatch.setattr(launcher.http.client, "HTTPConnection", Connection)
    monkeypatch.setattr(launcher.time, "sleep", lambda s: None)
    assert launcher.router("POST", "/containers", {"user": USER}) == (201, {"route": "r1"})
    assert len(sent) == 1

    Connection.refusals = 10 ** 6
    monkeypatch.setattr(launcher, "ROUTER_WAIT", 0)
    with pytest.raises(ConnectionRefusedError):
        launcher.router("GET", "/containers")


def _with_proxy(launcher, template, docker, monkeypatch, container="proxy"):
    monkeypatch.setattr(launcher, "INTERNAL", True)
    monkeypatch.setattr(launcher, "SERVICES", ["egress"])
    template.service_container = lambda service: {"Id": container, "NetworkSettings": {"Networks": {
        n: {} for n, members in docker.networks.items() if container in members}}}


def test_a_session_network_can_be_sealed_with_a_service_as_the_only_way_out(world, monkeypatch):
    launcher, template, docker, router, sessions = world
    _with_proxy(launcher, template, docker, monkeypatch)
    launcher.start(template, USER, REPORT)
    [name] = docker.networks
    assert docker.made[name]["Internal"] is True and docker.made[name]["EnableIPv6"] is False
    assert docker.made[name]["Options"] == {"com.docker.network.bridge.gateway_mode_ipv4": "isolated"}
    assert docker.networks[name] == {"router", "proxy"} and docker.aliases[name, "proxy"] == ["egress"]
    # The proxy was recreated: tidying puts the new one on the network of each open session.
    docker.networks[name].discard("proxy")
    _with_proxy(launcher, template, docker, monkeypatch, "proxy2")
    launcher.tidy(template)
    assert docker.networks[name] == {"router", "proxy2"} and docker.aliases[name, "proxy2"] == ["egress"]


def test_tidy_ends_a_session_whose_network_is_open_once_networks_are_sealed(world, monkeypatch):
    launcher, template, docker, router, sessions = world
    launcher.start(template, USER, REPORT)
    [before] = docker.containers
    _with_proxy(launcher, template, docker, monkeypatch)
    launcher.start(template, OTHER, REPORT)
    [sealed] = docker.containers.keys() - {before}
    launcher.tidy(template)
    assert set(docker.containers) == set(docker.networks) == {sealed} and len(router.routes) == 1


def test_sealed_networks_need_a_docker_that_can_make_them(world, monkeypatch):
    launcher, template, docker, router, sessions = world
    monkeypatch.setattr(launcher, "Template", lambda: sys.exit("starting"))
    docker.version = "27.5.1"
    with pytest.raises(SystemExit, match="starting"):
        launcher.main()
    monkeypatch.setattr(launcher, "INTERNAL", True)
    with pytest.raises(SystemExit, match="OMICSBASE_SESSION_INTERNAL needs Docker Engine 28.*27.5.1"):
        launcher.main()
    docker.version = "28.0.0"
    with pytest.raises(SystemExit, match="starting"):
        launcher.main()


def test_no_session_starts_without_its_service(world, monkeypatch):
    launcher, template, docker, router, sessions = world
    monkeypatch.setattr(launcher, "SERVICES", ["egress"])

    def missing(service):
        raise launcher.Refused(503, f"the {service} service is not running")
    template.service_container = missing
    with pytest.raises(launcher.Refused):
        launcher.start(template, USER, REPORT)
    assert not docker.containers and not docker.networks and not router.routes


def test_stopping_the_launcher_ends_every_session_and_what_a_start_left(world):
    launcher, template, docker, router, sessions = world
    launcher.start(template, USER, REPORT)
    launcher.start(template, OTHER, REPORT)
    prep = next(iter(docker.networks)) + "-prep"
    labels = {launcher.LABEL: "prep", launcher.PROJECT_LABEL: "omicsbase"}
    docker("POST", f"/containers/create?name={prep}", {"Labels": labels})
    launcher.tidy(template)
    assert prep in docker.containers  # its session has a route: the start is under way
    launcher.stop_all(template)
    assert not docker.containers and not docker.networks
    launcher.tidy(template)
    assert not router.routes


def _environments(docker):
    """The environment of the session's container, and of the one that prepares its home."""
    env = {name.endswith("-prep"): dict(e.split("=", 1) for e in body["Env"]) for name, body in docker.created.items()}
    return env[False], env[True]


def test_a_session_gets_the_address_of_the_installs_models_and_the_key_of_its_report(world, monkeypatch):
    launcher, template, docker, router, sessions = world
    monkeypatch.setattr(launcher, "MODELS_URL", "http://reports-models:18098")
    launcher.start(template, USER, REPORT)
    session, prep = _environments(docker)
    assert session["OMICSBASE_SESSION_MODELS_URL"] == "http://reports-models:18098"
    # What reportKey (librechat/budgets/reports.js in OmicsBase Enterprise) makes of the same ids
    # with the same secret: the two have to agree.
    assert launcher.SECRET == "s" * 32
    assert session["OMICSBASE_SESSION_MODELS_KEY"] == (
        "aaaaaaaaaaaaaaaaaaaaaaaa.cccccccccccccccccccccccc."
        "3887d707f4e771a6e1b7770d973d20770896e268d4947e0fb8caf58e998e82c4")
    assert not any("MODELS" in name for name in prep)


def test_an_install_that_lends_its_models_passes_no_providers_variable_on(world, monkeypatch):
    launcher, template, docker, router, sessions = world
    names = ["ANTHROPIC_API_KEY", "OPENAI_BASE_URL", "GEMINI_API_KEY", "GOOGLE_API_KEY", "LLM_MODEL"]
    for name in names:
        monkeypatch.setenv(name, "x")
    monkeypatch.setattr(launcher, "PASS_ENV", ["ORGANISATION", *names])
    monkeypatch.setattr(launcher, "MODELS_URL", "http://reports-models:18098")
    launcher.start(template, USER, REPORT)
    for env in _environments(docker):
        assert env["ORGANISATION"] == "Lab" and not set(names) & set(env)


def test_without_models_to_lend_a_session_gets_no_word_of_them(world, monkeypatch):
    launcher, template, docker, router, sessions = world
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    monkeypatch.setattr(launcher, "PASS_ENV", ["ANTHROPIC_API_KEY"])
    launcher.start(template, USER, REPORT)
    for env in _environments(docker):
        assert env["ANTHROPIC_API_KEY"] == "x" and not any("MODELS" in name for name in env)


# ---- why a session ends, for the router's add-ons ----

def test_the_router_is_told_why_each_session_ends(world, monkeypatch):
    launcher, template, docker, router, _ = world
    monkeypatch.setattr(launcher, "MAX_SESSIONS", 10)
    monkeypatch.setattr(launcher, "PER_USER", 10)
    reports = [f"{n:024x}" for n in range(4)]
    stopped, idle, gone, working = (launcher.start(template, USER, r)["route"] for r in reports)
    assert router.told == []
    launcher.stop(stopped, USER)
    assert router.told == [(stopped, "ending", "stopped"), (stopped, "ended", "stopped")]
    router.told.clear()
    router.routes[idle]["idle"] = 11 * 60
    docker.containers[router.routes[gone]["host"]]["State"] = "exited"
    launcher.tidy(template)
    # One that ended by itself has nothing left to read, so it is not announced.
    assert sorted(router.told) == sorted([(idle, "ending", "idle"), (idle, "ended", "idle"), (gone, "ended", "ended")])
    assert list(router.routes) == [working]
    router.told.clear()
    _with_proxy(launcher, template, docker, monkeypatch)
    launcher.tidy(template)
    assert router.told == [(working, "ending", "unsealed"), (working, "ended", "unsealed")]
    assert docker.containers == docker.networks == router.routes == {}


def test_a_session_that_does_not_start_ends_as_failed(world, monkeypatch):
    launcher, template, docker, router, _ = world

    def broken(*args):
        raise launcher.Refused(503, "Docker answered 500")
    monkeypatch.setattr(launcher, "_create", broken)
    with pytest.raises(launcher.Refused):
        launcher.start(template, USER, REPORT)
    assert [told[1:] for told in router.told] == [("ended", "failed")] and router.routes == {}


@pytest.mark.parametrize("how", ["stop", "tidy"])
def test_the_router_is_told_while_the_session_runs_and_without_the_lock(world, monkeypatch, how):
    launcher, template, docker, router, _ = world
    route = launcher.start(template, USER, REPORT)["route"]
    router.routes[route]["idle"] = 11 * 60
    seen = []

    def watched(method, path, body=None):
        if path.endswith("/ending"):
            # A start of somebody else would have to wait for the lock.
            free = launcher.LOCK.acquire(blocking=False)
            if free:
                launcher.LOCK.release()
            seen.append((free, [c["State"] for c in docker.containers.values()]))
        return router(method, path, body)
    monkeypatch.setattr(launcher, "router", watched)
    launcher.stop(route, USER) if how == "stop" else launcher.tidy(template)
    assert seen == [(True, ["running"])] and docker.containers == router.routes == {}


@pytest.mark.parametrize("how", ["stop", "tidy"])
def test_a_session_ends_also_when_the_router_cannot_be_told(world, monkeypatch, how):
    launcher, template, docker, router, _ = world
    route = launcher.start(template, USER, REPORT)["route"]
    router.routes[route]["idle"] = 11 * 60

    def silent(method, path, body=None):
        if path.endswith("/ending"):
            raise TimeoutError("timed out")
        return router(method, path, body)
    monkeypatch.setattr(launcher, "router", silent)
    launcher.stop(route, USER) if how == "stop" else launcher.tidy(template)
    assert docker.containers == docker.networks == router.routes == {}


def test_idle_sessions_are_stopped_also_when_the_rest_of_the_round_fails(world, monkeypatch):
    launcher, template, docker, router, _ = world
    idle = launcher.start(template, USER, REPORT)["route"]
    router.routes[idle]["idle"] = 11 * 60
    docker("POST", "/networks/create", {"Name": "omicsbase-session-eeeeeeeeeeeeeeee",
                                         "Labels": {launcher.PROJECT_LABEL: "omicsbase"}})

    def stuck(method, path, *args, **kwargs):
        if (method, path) == ("DELETE", "/networks/omicsbase-session-eeeeeeeeeeeeeeee"):
            raise launcher.Refused(503, "the network is in use")
        return docker(method, path, *args, **kwargs)
    monkeypatch.setattr(launcher, "docker", stuck)
    with pytest.raises(launcher.Refused, match="in use"):
        launcher.tidy(template)
    assert router.routes == {} and docker.containers == {}
