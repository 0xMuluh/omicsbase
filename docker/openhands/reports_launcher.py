"""Reports sessions on a server install: one container per open report.

The app asks this service to start or stop the session of one report of one user. Each session
is a container of this same image with

- only that report's folder (data/projects/users/<user>/<report>) at /projects/<report>, and a
  home of its own (data/report-sessions/<user>/<report>/home) that starts with the settings in
  data/report-sessions/<user>/home, as a Roihu job's report home starts with the user's shared
  home (reports.sbatch); nothing a session does is written back there;
- no OmicsBase secret: the gateway runs in the Roihu mode, and the router adds the session's
  own key to each request of the browser that opened it;
- a network of its own, which only the router (reports-link) shares; it forwards the route's
  port on the app's network to the session (roihu_router.py, "container" routes);
- no capabilities, no new privileges, and memory, processor and process limits.

The container is built from a fixed template here; a request names only a user and a report.
Sessions that no browser has used for OMICSBASE_REPORTS_IDLE_MINUTES and whose agent works on
nothing are stopped; at most OMICSBASE_REPORTS_MAX_SESSIONS run at once. This service is the only
one with the Docker socket and is on the app's network only, which sessions cannot reach.

    POST   /sessions            {"user", "report"} -> 201 {"route", "report"}, making the
                                report folder if it has none; 409 the report has a session; 503
                                with {"code": "full"} when every session is in use, without it
                                when Docker failed
    DELETE /sessions/<route>?user=                  -> 204; 404

Requests carry `Authorization: Bearer <OMICSBASE_LAUNCHER_SECRET>`. Settings, from the
environment: OMICSBASE_REPORTS_MAX_SESSIONS (10), OMICSBASE_REPORTS_IDLE_MINUTES (30),
OMICSBASE_REPORTS_SESSION_MEMORY (4g), OMICSBASE_REPORTS_SESSION_CPUS (2), GID (the install's
group, in which sessions run to write report folders), OMICSBASE_SESSION_ENV (names of variables
passed on to sessions, comma-separated) and OMICSBASE_SESSION_MOUNTS (paths this service has
mounted that sessions get read-only at the same place, colon-separated).
"""
import hmac
import http.client
import json
import os
import re
import secrets
import shutil
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

SECRET = os.environ.get("OMICSBASE_LAUNCHER_SECRET", "")
ROUTER = urlsplit(os.environ.get("OMICSBASE_ROUTER_URL", "http://reports-link:18096"))
ROUTER_SERVICE = os.environ.get("OMICSBASE_ROUTER_SERVICE", "reports-link")
LISTEN = ("0.0.0.0", 18097)
DOCKER_SOCKET = os.environ.get("OMICSBASE_DOCKER_SOCKET", "/var/run/docker.sock")
DOCKER_API = ""  # the engine's own API version: newer engines refuse old pinned ones
PROJECTS = Path(os.environ.get("OMICSBASE_LAUNCHER_PROJECTS", "/data/projects")) / "users"
HOMES = Path(os.environ.get("OMICSBASE_LAUNCHER_SESSIONS", "/data/report-sessions"))
OBJECT_ID = re.compile(r"^[a-f0-9]{24}$")
LABEL = "org.omicsbase.session"
SESSION_PREFIX = "omicsbase-session-"
AGENT_UID = 10001
GID = int(os.environ.get("GID") or 1000)
# The image's agent user, in the install's group: report files it writes stay writable for the
# app and the engine (umask 002 in entrypoint.session.sh).
USER = f"{AGENT_UID}:{GID}"
# What a new report home takes from the user's own home: settings, saved secrets and tool
# configuration, as reports.sbatch seeds a Roihu report home.
SEED = (".openhands/settings.json", ".openhands/secrets.json", ".openhands/agent-canvas/secret-key.txt",
        ".openhands/profiles", ".openhands/agent-profiles", ".openhands/meta-profiles",
        ".openhands/provider-connections", ".config")
PASS_ENV = ["OMICSBASE_ADDONS_DISABLED"] + [
    n.strip() for n in os.environ.get("OMICSBASE_SESSION_ENV", "").split(",") if n.strip()]
SHARED_MOUNTS = [p for p in os.environ.get("OMICSBASE_SESSION_MOUNTS", "").split(":") if p]
NEVER_PASSED = {"OMICSBASE_AUTH_SECRET", "OMICSBASE_LAUNCHER_SECRET", "OMICSBASE_LINK_SECRET",
                "OMICSBASE_ENGINE_SECRET", "ROIHU_ROUTER_ADMIN_SECRET"}
LOCK = threading.Lock()


def _number(name, default):
    try:
        return float(os.environ.get(name) or default)
    except ValueError:
        return float(default)


def _bytes(text):
    """4g, 512m, 1024k or plain bytes."""
    text = str(text).strip().lower()
    units = {"k": 1 << 10, "m": 1 << 20, "g": 1 << 30}
    return int(float(text[:-1]) * units[text[-1]]) if text and text[-1] in units else int(text)


MAX_SESSIONS = int(_number("OMICSBASE_REPORTS_MAX_SESSIONS", 10))
IDLE_SECONDS = _number("OMICSBASE_REPORTS_IDLE_MINUTES", 30) * 60
MEMORY = _bytes(os.environ.get("OMICSBASE_REPORTS_SESSION_MEMORY") or "4g")
CPUS = _number("OMICSBASE_REPORTS_SESSION_CPUS", 2)
PIDS = 4096


def log(message):
    print(f"[launcher] {message}", flush=True)


class Refused(Exception):
    """A request refused: the status, a message, and for the app a stable code where it needs one
    ("full": every session of the server is in use)."""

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


def router(method, path, body=None):
    conn = http.client.HTTPConnection(ROUTER.hostname, ROUTER.port or 80, timeout=30)
    headers = {"Authorization": f"Bearer {SECRET}"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    conn.request(method, path, body=None if body is None else json.dumps(body), headers=headers)
    res = conn.getresponse()
    data = res.read()
    return res.status, (json.loads(data) if data else None)


# The template: this container's own image, project and mounts.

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
        """Read-only mounts for sessions, as this container has them."""
        out = []
        for path in SHARED_MOUNTS:
            m = next((m for m in self.mounts if m["Destination"].rstrip("/") == path.rstrip("/")), None)
            if m is None:
                log(f"OMICSBASE_SESSION_MOUNTS names {path}, which is not mounted into the launcher; left out")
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


def _seed_home(user, home):
    """A new report home with the user's settings; owned by the agent's user, private."""
    base = HOMES / user / "home"
    new = home.with_name(home.name + ".new")
    shutil.rmtree(new, ignore_errors=True)
    new.mkdir(parents=True)
    for keep in SEED:
        src = base / keep
        if src.is_symlink() or not src.exists():
            continue
        (new / keep).parent.mkdir(parents=True, exist_ok=True)
        if src.is_dir():
            shutil.copytree(src, new / keep, symlinks=True)
        else:
            shutil.copy2(src, new / keep, follow_symlinks=False)
    for root, dirs, files in os.walk(new):
        os.lchown(root, AGENT_UID, GID)
        for name in dirs + files:
            os.lchown(os.path.join(root, name), AGENT_UID, GID)
    new.chmod(0o700)
    new.rename(home)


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
    group-writable) when the report has none yet, as reports.sbatch makes it on Roihu."""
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
    with LOCK:
        folder = _report_folder(user, report)
        # Before the cap: on a full server, the user's own open session is the answer, not "full".
        status, data = router("GET", f"/routes?user={quote(str(user))}")
        if status == 200 and any(r["meta"].get("kind") == "container" and r["meta"].get("report") == report
                                 for r in data.get("routes", [])):
            raise Refused(409, "this report already has a session")
        running =[c for c in _session_containers() if c["Labels"].get(LABEL) != "prep" and c["State"] == "running"]
        if len(running) >= MAX_SESSIONS:
            raise Refused(503, f"all {MAX_SESSIONS} Reports sessions of this server are in use; "
                               "stop one of yours, or try again later", code="full")
        name = SESSION_PREFIX + secrets.token_hex(8)
        home = HOMES / user / report / "home"
        if not home.is_dir():
            home.parent.mkdir(parents=True, exist_ok=True)
            _seed_home(user, home)
        router_info = template.router_container()
        status, route = router("POST", "/containers", {"user": user, "report": report, "host": name,
                                                        "bind": template.router_address(router_info)})
        if status == 409:
            raise Refused(409, "this report already has a session")
        if status != 201:
            raise Refused(503, f"the router answered {status}")
        try:
            _create(template, router_info, name, route, user, report, folder, home)
        except Exception:
            _remove(name, route["route"], user)
            raise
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
    """Container, network and route of a session, whichever of them exists."""
    docker("DELETE", f"/containers/{name}?force=1", ok=(204, 404))
    network = docker("GET", f"/networks/{name}", ok=(200, 404)) or {}
    for container in network.get("Containers") or {}:  # the router
        docker("POST", f"/networks/{name}/disconnect", {"Container": container, "Force": True}, ok=(200, 404))
    docker("DELETE", f"/networks/{name}", ok=(204, 404))
    if route:
        router("DELETE", f"/routes/{route}?user={quote(str(user))}")


def stop(route, user):
    status, data = router("GET", f"/routes?user={quote(str(user))}")
    mine = [r for r in (data or {}).get("routes", []) if r["route"] == route and r["meta"].get("kind") == "container"]
    if status != 200 or not mine:
        raise Refused(404, "no such session")
    _remove(mine[0]["meta"]["host"], route, user)
    log(f"stopped {mine[0]['meta']['host']} of user {user}")


def tidy(template):
    """Stop idle sessions, remove what is left of ended ones, and keep the router on each
    session's network at its current address. Holds the lock: a session being started has its
    route before its container."""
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
        c = containers.get(r["host"])
        if c is None or c["State"] != "running":
            log(f"{r['host']} has ended; its route is removed")
            _remove(r["host"], route, r["user"])
        elif r["idle"] > IDLE_SECONDS and not r["running"]:
            log(f"{r['host']} was idle for {r['idle'] // 60} minutes; stopped")
            _remove(r["host"], route, r["user"])
        else:
            if r["host"] not in joined:  # the router was recreated
                docker("POST", f"/networks/{r['host']}/connect", {"Container": router_info["Id"]}, ok=(200, 403))
            if r["bind"] != address:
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


def main():
    if not SECRET:
        sys.exit("OMICSBASE_LAUNCHER_SECRET is not set")
    Handler.template = Template()
    try:
        tidy(Handler.template)
    except Exception as e:
        log(f"first tidying failed: {e!r}")
    threading.Thread(target=_tidy_loop, args=(Handler.template,), daemon=True).start()
    log(f"up to {MAX_SESSIONS} sessions, stopped after {IDLE_SECONDS / 60:g} idle minutes")
    ThreadingHTTPServer(LISTEN, Handler).serve_forever()


if __name__ == "__main__":
    main()
