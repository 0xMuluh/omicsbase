"""Reports sessions on a server install: one container per open report.

The app asks this service to start or stop the session of one report of one user. Each session
is a container of this same image with

- only that report's folder (data/projects/users/<user>/<report>) at /projects/<report>, and a
  home of its own (data/report-sessions/<user>/<report>/home), kept between the report's
  sessions; a new report's home starts empty, so settings such as the model's key are entered
  in each report, and nothing goes from one report's home to another's;
- no OmicsBase secret: the gateway runs in the Roihu mode, and the router adds the session's
  own key to each request of the browser that opened it;
- a network of its own, which only the router (reports-link) shares; it forwards the route's
  port on the app's network to the session (roihu_router.py, "container" routes);
- no capabilities, no new privileges, and memory, processor and process limits.

The container is built from a fixed template here; a request names only a user and a report.
Sessions that no browser has used for OMICSBASE_REPORTS_IDLE_MINUTES and whose agent works on
nothing are stopped; at most OMICSBASE_REPORTS_MAX_SESSIONS run at once, and at most
OMICSBASE_REPORTS_SESSIONS_PER_USER of one user. This service is the only one with the Docker
socket and is on the app's network only, which sessions cannot reach.

    POST   /sessions            {"user", "report"} -> 201 {"route", "report"}, making the
                                report folder if it has none; 409 the report has a session;
                                429 with {"code": "user_full"} when the user has as many as
                                allowed; 503 with {"code": "full"} when every session of the
                                server is in use, without a code when Docker or the router failed
    DELETE /sessions/<route>?user=                  -> 204; 404

Requests carry `Authorization: Bearer <OMICSBASE_LAUNCHER_SECRET>`; this service calls the
router with OMICSBASE_ROUTER_SECRET. Settings, from the environment:
OMICSBASE_REPORTS_MAX_SESSIONS (unset: one per 2 GiB of the machine's memory above 3 GiB, at
least 1 and at most 28), OMICSBASE_REPORTS_SESSIONS_PER_USER (3),
OMICSBASE_REPORTS_IDLE_MINUTES (30), OMICSBASE_REPORTS_SESSION_MEMORY (4g),
OMICSBASE_REPORTS_SESSION_CPUS (2), GID (the install's group, in which sessions run to write
report folders), DOMAIN_CLIENT (the app's address, the only origin sessions answer
cross-origin), OMICSBASE_SESSION_ENV (names of variables passed on to sessions,
comma-separated) and OMICSBASE_SESSION_MOUNTS (paths this service has mounted that sessions get
read-only at the same place, colon-separated; never the Docker socket, system folders or the
report and home folders).
"""
import hmac
import http.client
import json
import os
import re
import secrets
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

SECRET = os.environ.get("OMICSBASE_LAUNCHER_SECRET", "")
ROUTER_SECRET = os.environ.get("OMICSBASE_ROUTER_SECRET", "")
ROUTER = urlsplit(os.environ.get("OMICSBASE_ROUTER_URL", "http://reports-link:18096"))
ROUTER_SERVICE = os.environ.get("OMICSBASE_ROUTER_SERVICE", "reports-link")
LISTEN = ("0.0.0.0", 18097)
DOCKER_SOCKET = os.environ.get("OMICSBASE_DOCKER_SOCKET", "/var/run/docker.sock")
DOCKER_API = ""  # the engine's own API version: newer engines refuse old pinned ones
DATA = Path(os.environ.get("OMICSBASE_LAUNCHER_PROJECTS", "/data/projects"))
PROJECTS = DATA / "users"
HOMES = Path(os.environ.get("OMICSBASE_LAUNCHER_SESSIONS", "/data/report-sessions"))
OBJECT_ID = re.compile(r"^[a-f0-9]{24}$")
LABEL = "org.omicsbase.session"
SESSION_PREFIX = "omicsbase-session-"
SESSION_NAME = re.compile(r"^omicsbase-session-[a-f0-9]{16}$")
AGENT_UID = 10001
PASS_ENV = ["OMICSBASE_ADDONS_DISABLED"] + [
    n.strip() for n in os.environ.get("OMICSBASE_SESSION_ENV", "").split(",") if n.strip()]
SHARED_MOUNTS = [p for p in os.environ.get("OMICSBASE_SESSION_MOUNTS", "").split(":") if p]
NEVER_PASSED = {"OMICSBASE_AUTH_SECRET", "OMICSBASE_LAUNCHER_SECRET", "OMICSBASE_LINK_SECRET",
                "OMICSBASE_ROUTER_SECRET", "OMICSBASE_ENGINE_SECRET", "ROIHU_ROUTER_ADMIN_SECRET"}
# Never mounted into a session, whatever OMICSBASE_SESSION_MOUNTS says: the Docker socket and
# system folders on either side, and the folders that hold every report and home.
NEVER_MOUNTED = ("/", "/etc", "/proc", "/sys", "/dev", "/run", "/var/run", "/root", "/boot", "/var/lib/docker")
LOCK = threading.Lock()
STARTING = set()  # routes whose container is being made, outside the lock
CONFIG_ERRORS = []


def _setting(name, default, parse, least=1):
    """A setting from the environment; a value that does not parse is reported at start (the
    service then stops with that message) and the default is used until then."""
    text = os.environ.get(name) or str(default)
    try:
        value = parse(text)
        if value < least:
            raise ValueError(f"below {least}")
        return value
    except (ValueError, KeyError, IndexError) as e:
        CONFIG_ERRORS.append(f"{name}={text!r} is not a valid value ({e})")
        return parse(str(default))


def _bytes(text):
    """4g, 512m, 1024k or plain bytes."""
    text = str(text).strip().lower()
    units = {"k": 1 << 10, "m": 1 << 20, "g": 1 << 30}
    return int(float(text[:-1]) * units[text[-1]]) if text and text[-1] in units else int(text)


GID = _setting("GID", 1000, int, least=0)
# The image's agent user, in the install's group: report files it writes stay writable for the
# app and the engine (umask 002 in entrypoint.session.sh).
USER = f"{AGENT_UID}:{GID}"
# Unset: from the machine's memory when the service starts (_default_cap).
MAX_SESSIONS = (_setting("OMICSBASE_REPORTS_MAX_SESSIONS", 10, int)
                if os.environ.get("OMICSBASE_REPORTS_MAX_SESSIONS") else None)
PER_USER = _setting("OMICSBASE_REPORTS_SESSIONS_PER_USER", 3, int)
IDLE_SECONDS = _setting("OMICSBASE_REPORTS_IDLE_MINUTES", 30, float) * 60
MEMORY = _setting("OMICSBASE_REPORTS_SESSION_MEMORY", "4g", _bytes)
CPUS = _setting("OMICSBASE_REPORTS_SESSION_CPUS", 2, float)
PIDS = 4096


def log(message):
    print(f"[launcher] {message}", flush=True)


class Refused(Exception):
    """A request refused: the status, a message, and for the app a stable code where it needs one
    ("full": every session of the server is in use; "user_full": the user has as many as allowed)."""

    def __init__(self, status, message, code=None):
        super().__init__(message)
        self.status = status
        self.code = code


# Docker Engine API over the socket.

class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, timeout):
        super().__init__("docker", timeout=timeout)

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(DOCKER_SOCKET)


def docker(method, path, body=None, ok=(200, 201, 204, 304), timeout=60):
    conn = _UnixConnection(timeout)
    headers = {"Content-Type": "application/json"} if body is not None else {}
    conn.request(method, DOCKER_API + path, body=None if body is None else json.dumps(body), headers=headers)
    res = conn.getresponse()
    data = res.read()
    if res.status not in ok:
        raise Refused(503, f"Docker answered {res.status} to {method} {path}: {data.decode(errors='replace')[:300]}")
    return json.loads(data) if data and "json" in (res.getheader("Content-Type") or "") else None


ROUTER_WAIT = 30  # seconds: the router listens only once it has found the app's network


def router(method, path, body=None):
    headers = {"Authorization": f"Bearer {ROUTER_SECRET}"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    deadline = time.monotonic() + ROUTER_WAIT
    while True:
        conn = http.client.HTTPConnection(ROUTER.hostname, ROUTER.port or 80, timeout=30)
        try:
            conn.request(method, path, body=None if body is None else json.dumps(body), headers=headers)
            break
        except ConnectionRefusedError:  # not listening yet, and nothing was sent
            conn.close()
            if time.monotonic() >= deadline:
                raise
            time.sleep(1)
    res = conn.getresponse()
    data = res.read()
    return res.status, (json.loads(data) if data else None)


# The template: this container's own image, project and mounts.

def _inside(path, folder):
    """Whether path is folder or inside it ("/" holds only itself here)."""
    path, folder = "/" + str(path).strip("/"), "/" + str(folder).strip("/")
    return path == folder or (folder != "/" and path.startswith(folder + "/"))


def _forbidden(mount):
    """A mount no session may get: the Docker socket, a system folder on either side, or a
    folder that holds or is inside the folders of every report and home."""
    sides = [mount["Destination"]] + ([mount["Source"]] if mount["Type"] == "bind" else [])
    return (any("docker.sock" in side for side in sides)
            or any(_inside(side, p) for side in sides for p in NEVER_MOUNTED)
            or any(_inside(mount["Destination"], p) or _inside(p, mount["Destination"]) for p in (DATA, HOMES)))


class Template:
    def __init__(self):
        me = docker("GET", f"/containers/{socket.gethostname()}/json")
        self.image = me["Image"]
        self.project = me["Config"]["Labels"].get("com.docker.compose.project", "")
        self.mounts = sorted(me["Mounts"], key=lambda m: len(m["Destination"]), reverse=True)
        self.network = next(iter(me["NetworkSettings"]["Networks"]))

    def host_path(self, path):
        """The host's path for a path under one of this container's bind mounts."""
        path = str(path)
        for m in self.mounts:
            dest = m["Destination"].rstrip("/")
            if m["Type"] == "bind" and (path == dest or path.startswith(dest + "/")):
                return m["Source"].rstrip("/") + path[len(dest):]
        raise Refused(503, f"{path} is not under a folder mounted into the launcher")

    def shared(self):
        """Read-only mounts for sessions, as this container has them, without the ones a
        session must never get."""
        out = []
        for path in SHARED_MOUNTS:
            m = next((m for m in self.mounts if m["Destination"].rstrip("/") == path.rstrip("/")), None)
            if m is None:
                log(f"OMICSBASE_SESSION_MOUNTS names {path}, which is not mounted into the launcher; left out")
                continue
            if _forbidden(m):
                log(f"OMICSBASE_SESSION_MOUNTS names {path}, which sessions must not get; left out")
            elif m["Type"] == "volume":
                out.append({"Type": "volume", "Source": m["Name"], "Target": m["Destination"], "ReadOnly": True})
            else:
                out.append({"Type": "bind", "Source": m["Source"], "Target": m["Destination"], "ReadOnly": True})
        return out

    def router_container(self):
        labels = [f"com.docker.compose.service={ROUTER_SERVICE}"]
        if self.project:
            labels.append(f"com.docker.compose.project={self.project}")
        found = docker("GET", "/containers/json?filters=" + quote(json.dumps({"label": labels})))
        if not found:
            raise Refused(503, f"the {ROUTER_SERVICE} service is not running")
        return docker("GET", f"/containers/{found[0]['Id']}/json")

    def router_address(self, info=None):
        info = info or self.router_container()
        return info["NetworkSettings"]["Networks"][self.network]["IPAddress"]


def _hardening():
    return {"CapDrop": ["ALL"], "SecurityOpt": ["no-new-privileges"], "PidsLimit": PIDS}


def _env(extra):
    env = {n: os.environ[n] for n in PASS_ENV if n in os.environ and n not in NEVER_PASSED}
    env.update(extra)
    return [f"{k}={v}" for k, v in env.items()]


def _session_containers():
    filters = quote(json.dumps({"label": [LABEL]}))
    return docker("GET", f"/containers/json?all=1&filters={filters}")


def _new_home(home):
    """An empty report home, owned by the agent's user, private."""
    home.parent.mkdir(parents=True, exist_ok=True)
    home.mkdir()
    os.chown(home, AGENT_UID, GID)
    home.chmod(0o700)


def _run_once(template, name, entrypoint, binds, timeout=180):
    """A short container of the image without network, as the agent's user; its exit status."""
    body = {"Image": template.image, "User": USER, "Entrypoint": entrypoint, "Env": _env({}),
            "Labels": {LABEL: "prep"},
            "HostConfig": {"Binds": binds, "Mounts": template.shared(), "NetworkMode": "none",
                           "Memory": 1 << 30, **_hardening()}}
    docker("POST", f"/containers/create?name={name}", body)
    try:
        docker("POST", f"/containers/{name}/start")
        return docker("POST", f"/containers/{name}/wait", timeout=timeout)["StatusCode"]
    finally:
        docker("DELETE", f"/containers/{name}?force=1", ok=(204, 404))


def _report_folder(user, report):
    """The report's folder, made as the app's are (owner and group of data/projects/users,
    group-writable) when the report has none yet, as reports.sbatch makes it on Roihu. The app
    asks only for reports of the user's own."""
    folder = PROJECTS / user / report
    owner = PROJECTS.stat()
    for d in (folder.parent, folder):
        if d.is_symlink():
            raise Refused(404, "this report has no folder")
        if not d.exists():
            d.mkdir()
            os.chown(d, owner.st_uid, owner.st_gid)
            d.chmod(0o2775)
    if not folder.is_dir():
        raise Refused(404, "this report has no folder")
    return folder


def start(template, user, report):
    if not (OBJECT_ID.match(str(user)) and OBJECT_ID.match(str(report))):
        raise Refused(400, "user and report ids required")
    # Under the lock only what decides whether the session may start and reserves its route;
    # making the container can take minutes and does not hold up other users.
    with LOCK:
        status, data = router("GET", "/containers")
        if status != 200:
            raise Refused(503, f"the router answered {status}")
        routes = data.get("routes", [])
        mine = [r for r in routes if r["user"] == user]
        # Before the caps: the user's own open session is the answer, not "full".
        if any(r["report"] == report for r in mine):
            raise Refused(409, "this report already has a session")
        if len(mine) >= PER_USER:
            raise Refused(429, f"you have {len(mine)} Reports sessions open, as many as this server allows "
                               "one user; stop one to start another", code="user_full")
        if len(routes) >= MAX_SESSIONS:
            raise Refused(503, f"all {MAX_SESSIONS} Reports sessions of this server are in use; "
                               "stop one of yours, or try again later", code="full")
        folder = _report_folder(user, report)
        name = SESSION_PREFIX + secrets.token_hex(8)
        router_info = template.router_container()
        status, route = router("POST", "/containers", {"user": user, "report": report, "host": name,
                                                        "bind": template.router_address(router_info)})
        if status == 409:
            raise Refused(409, "this report already has a session")
        if status != 201:
            raise Refused(503, f"the router answered {status}")
        STARTING.add(route["route"])
    try:
        home = HOMES / user / report / "home"
        if not home.is_dir():
            _new_home(home)
        _create(template, router_info, name, route, user, report, folder, home)
    except Exception:
        _remove(name, route["route"], user)
        raise
    finally:
        with LOCK:
            STARTING.discard(route["route"])
    log(f"started {name} for report {report} of user {user}")
    return {"route": route["route"], "report": report}


def _create(template, router_info, name, route, user, report, folder, home):
    home_host = template.host_path(home)
    # The image's add-on folders into the home, with only the home mounted (reports.sbatch).
    code = _run_once(template, f"{name}-prep", ["/opt/omicsbase/report_home.sh", "/mnt", "/home/openhands"],
                     [f"{home_host}:/mnt"])
    if code != 0:
        log(f"{name}: the image's add-on folders could not be brought up to date (exit {code})")
    docker("POST", "/networks/create", {"Name": name, "Driver": "bridge", "Labels": {LABEL: route["route"]}})
    docker("POST", f"/networks/{name}/connect", {"Container": router_info["Id"]})
    env = _env({
        "OMICSBASE_GATEWAY_MODE": "roihu", "OMICSBASE_REPORT": report,
        "OH_SESSION_API_KEYS_0": route["session_key"],
        # The only origin the session answers cross-origin with credentials (gateway/app.py).
        "DOMAIN_CLIENT": os.environ.get("DOMAIN_CLIENT", ""),
        "PORT": "8000", "AGENT_SERVER_PORT": "18000", "AUTOMATION_PORT": "18001",
        "OMICSBASE_GATEWAY_PORT": "18002", "VSCODE_PORT": "18002", "OH_ENABLE_VSCODE": "false",
        "AGENT_CANVAS_BASE_PATH": "/", "HOME": "/home/openhands", "XDG_CONFIG_HOME": "/home/openhands/.config",
    })
    body = {
        "Image": template.image, "User": USER, "Hostname": "reports", "Env": env, "WorkingDir": "/home/openhands",
        "Entrypoint": ["tini", "--", "/opt/agent-canvas/entrypoint.session.sh"], "Cmd": [],
        "Labels": {LABEL: route["route"], f"{LABEL}.user": user, f"{LABEL}.report": report},
        "HostConfig": {
            "Binds": [f"{template.host_path(folder)}:/projects/{report}", f"{home_host}:/home/openhands"],
            "Mounts": template.shared(), "NetworkMode": name,
            "Memory": MEMORY, "NanoCpus": int(CPUS * 1e9), "RestartPolicy": {"Name": "no"}, **_hardening(),
        },
    }
    docker("POST", f"/containers/create?name={name}", body)
    docker("POST", f"/containers/{name}/start")


def _remove(name, route, user):
    """Container, network and route of a session, whichever of them exists. Only names this
    service makes reach Docker, whatever the router's record says."""
    if SESSION_NAME.match(str(name)):
        docker("DELETE", f"/containers/{name}?force=1", ok=(204, 404))
        network = docker("GET", f"/networks/{name}", ok=(200, 404)) or {}
        for container in network.get("Containers") or {}:  # the router
            docker("POST", f"/networks/{name}/disconnect", {"Container": container, "Force": True}, ok=(200, 404))
        docker("DELETE", f"/networks/{name}", ok=(204, 404))
    else:
        log(f"not a session's name, left alone: {name!r}")
    if route:
        router("DELETE", f"/routes/{route}?user={quote(str(user))}")


def stop(route, user):
    status, data = router("GET", f"/routes?user={quote(str(user))}")
    mine = [r for r in (data or {}).get("routes", []) if r["route"] == route and r["meta"].get("kind") == "container"]
    if status != 200 or not mine:
        raise Refused(404, "no such session")
    _remove(mine[0]["meta"].get("host"), route, user)
    log(f"stopped {mine[0]['meta'].get('host')} of user {user}")


def tidy(template):
    """Stop idle sessions, remove what is left of ended ones, and keep the router on each
    session's network, listening at its current address. Sessions being started are left
    alone: their route exists before their container."""
    with LOCK:
        _tidy(template)


def _tidy(template):
    status, data = router("GET", "/containers")
    if status != 200:
        return
    routes = {r["route"]: r for r in data["routes"]}
    containers = {c["Names"][0].lstrip("/"): c for c in _session_containers()}
    router_info = template.router_container()
    address = template.router_address(router_info)
    joined = router_info["NetworkSettings"]["Networks"]
    for route, r in routes.items():
        if route in STARTING:
            continue
        c = containers.get(r["host"])
        if c is None or c["State"] != "running":
            log(f"{r['host']} has ended; its route is removed")
            _remove(r["host"], route, r["user"])
        elif r["idle"] > IDLE_SECONDS and r["running"] == 0:
            # Only an agent that says it works on nothing; one that does not answer is kept.
            log(f"{r['host']} was idle for {r['idle'] // 60} minutes; stopped")
            _remove(r["host"], route, r["user"])
        else:
            if r["host"] not in joined:  # the router was recreated
                docker("POST", f"/networks/{r['host']}/connect", {"Container": router_info["Id"]}, ok=(200, 403))
            if r["bind"] != address or not r.get("forwarding", True):
                router("PUT", f"/containers/{route}/bind", {"bind": address})
    live = {r["host"] for r in routes.values()}
    # Left by a start that failed half-way, or by a restart. Networks too: Docker's default
    # address pools hold about 30.
    networks = docker("GET", "/networks?filters=" + quote(json.dumps({"label": [LABEL]}))) or []
    for name in (containers.keys() | {n["Name"] for n in networks}) - live:
        log(f"{name} has no route; removed")
        _remove(name, None, None)


def _tidy_loop(template):
    while True:
        time.sleep(60)
        try:
            tidy(template)
        except Exception as e:  # keep going; the next round tries again
            log(f"tidying failed: {e!r}")


class Handler(BaseHTTPRequestHandler):
    template = None

    def log_message(self, *args):
        pass

    def _reply(self, status, data=None):
        body = json.dumps(data).encode() if data is not None else b""
        self.send_response(status)
        if data is not None:
            self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _authorised(self):
        given = self.headers.get("Authorization", "").removeprefix("Bearer ").strip()
        if SECRET and given and hmac.compare_digest(given, SECRET):
            return True
        self._reply(401)
        return False

    def do_POST(self):
        if not self._authorised():
            return
        if urlsplit(self.path).path != "/sessions":
            return self._reply(404)
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            self._reply(201, start(self.template, str(body.get("user", "")), str(body.get("report", ""))))
        except Refused as e:
            self._reply(e.status, {"error": str(e), **({"code": e.code} if e.code else {})})
        except Exception as e:
            log(f"start failed: {e!r}")
            self._reply(503, {"error": "the session could not be started"})

    def do_DELETE(self):
        if not self._authorised():
            return
        url = urlsplit(self.path)
        parts = url.path.strip("/").split("/")
        user = parse_qs(url.query).get("user", [""])[0]
        if len(parts) != 2 or parts[0] != "sessions" or not OBJECT_ID.match(user):
            return self._reply(404)
        try:
            stop(parts[1], user)
            self._reply(204)
        except Refused as e:
            self._reply(e.status, {"error": str(e), **({"code": e.code} if e.code else {})})


def _default_cap():
    """One session per 2 GiB of the machine's memory above 3 GiB for the rest of OmicsBase: a
    session uses about 1.15 GiB at rest (measured in tests/report_sessions_install.sh) and more
    while its agent runs code. At least 1, and at most 28, since each session has a network of
    its own and Docker's default address pools hold about 30 next to compose's two."""
    gib = docker("GET", "/info")["MemTotal"] / (1 << 30)
    return max(1, min(28, int((gib - 3) // 2)))


def main():
    global MAX_SESSIONS
    problems = list(CONFIG_ERRORS)
    if not SECRET:
        problems.append("OMICSBASE_LAUNCHER_SECRET is not set")
    if not ROUTER_SECRET:
        problems.append("OMICSBASE_ROUTER_SECRET is not set")
    if problems:
        sys.exit("[launcher] not started: " + "; ".join(problems))
    if MAX_SESSIONS is None:
        MAX_SESSIONS = _default_cap()
    Handler.template = Template()
    try:
        tidy(Handler.template)
    except Exception as e:
        log(f"first tidying failed: {e!r}")
    threading.Thread(target=_tidy_loop, args=(Handler.template,), daemon=True).start()
    log(f"up to {MAX_SESSIONS} sessions, {PER_USER} per user, stopped after {IDLE_SECONDS / 60:g} idle minutes")
    ThreadingHTTPServer(LISTEN, Handler).serve_forever()


if __name__ == "__main__":
    main()
