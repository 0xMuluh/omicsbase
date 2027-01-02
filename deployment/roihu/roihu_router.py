"""Route each user's browser to their own Reports session: a job on Roihu, or a machine of
their own that they attached with a one-time pairing code (a route with no expiry). In a
local install the router also dials out to a user's machine (a "linked" route): the machine
prints a pairing string, and the router keeps a tunnel client running to it.

Every job gets its own tunnel port on the VM and its own relay credential that may open
only that port (chisel reloads its authfile on change). The open link carries a one-time
code (valid once, for 10 minutes) that is swapped for a cookie with a signed token naming
the job; Caddy asks `/check` on every request, and only a valid,
unexpired token yields the job's port and session key, which Caddy adds to the request.
The cookie holds neither the port nor the key.

Each route has a cookie of its own (`__Host-roihu_route_<route>`), so reports open in several tabs
of one browser each keep their session. The open page gives the Reports page in that tab the
session as a backend at `/r/<route>` on this host, so the page's own calls name their route;
Caddy takes the prefix off after `/check`. Other requests (the page itself, its report
viewer, OmicsBase's calls with a launch ticket) go to the route of the report or conversation
they name, or that the page they come from names, else to the newest. A request only ever
reaches a route whose cookie the browser holds, and only from OmicsBase's own pages and the
Reports page (see elsewhere()).

A page the agent wrote (a report's site, an HTML or SVG file) must not act as the signed-in
user. Caddy sends it with a sandbox header, so its scripts run with no address of their own,
and a browser then sends no cookies for its styles, scripts and images. Such a page therefore
opens at `/roihu/files/<token>/<its path>`: the token lets it read the folder it is in, and
nothing else.

    roihu_router.py serve          # check service for Caddy (127.0.0.1:18095) and the
                                   # private interface for OmicsBase (Docker network, :18096)
    roihu_router.py add <user> <hours>   # new route; prints its relay settings and key
    roihu_router.py link <route>   # fresh one-time open link
    roihu_router.py remove <route>
    roihu_router.py prune          # drop expired routes

On a server install each report can also run in a container of its own (reports_launcher.py,
a "container" route): the router listens on the route's port on the app's network only and
forwards to that session's page server over the session's own network, which the launcher
connects the router to. It notes when a browser last used each such route, so the launcher can
stop idle sessions.

Add-ons are optional: installed packages with an entry point in the group omicsbase.reports-link,
a module or object whose register(ctx) `serve` calls once. None is needed, and
OMICSBASE_ADDONS_DISABLED=1 turns them off. ctx has

    add_event_sink(fn)   fn(event, fields) gets each event below
    containers()         the container sessions: route, user, report and startedAt of each
    session_get(route, path, max_bytes, seconds=10)
                         an address of a container session: (status, body)
    state_dir            the router's state folder, for a file of the add-on's own

Every event has the route, user, report (None on a machine of the user's own, which serves every
report), kind ("container", "job", "attached" or "linked") and time (Unix time):

    session.created      a container session got its route
    session.ending       reason; the session is about to be removed and still answers. Its removal
                         waits for the sinks, ENDING_SECONDS at most
    session.ended        reason, seconds; a container session's route is gone
    request              method, path, file; a browser's request that /check let through, not what
                         the session answered. The path is the one the session gets, and file the
                         one the query names (path=). The rest of the query, and the token of a
                         files address, are left out.

The reasons: stopped (by its user), idle, unsealed (its network had a way out that sessions may no
longer have), failed (it did not start), and ended (by itself, or while the launcher was stopped).

An add-on cannot hold up or fail a request: sinks run in a thread of the event's route, so they
get the events of a route in order, those of several routes at once.
"""
import base64
import http.client
import ipaddress
import hashlib
import hmac
import json
import os
import re
import secrets
import socket
import sys
import threading
import time
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.metadata import entry_points
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, quote, unquote, urlsplit

STATE = Path(os.environ.get("ROIHU_ROUTER_STATE", "/srv/omicsbase/roihu-relay"))
ROUTES = STATE / "routes.json"
PAIRINGS = STATE / "pairings.json"
AUTHFILE = STATE / "users.json"
SECRET = STATE / "router-secret"
ADMIN_SECRET = STATE / "admin-secret"
PORTS = range(18100, 18200)
LISTEN = (os.environ.get("ROIHU_ROUTER_HOST", "127.0.0.1"), 18095)
# OmicsBase backend, from its Docker network only (librechat_default gateway).
ADMIN_LISTEN = (os.environ.get("ROIHU_ROUTER_ADMIN_HOST", "172.18.0.1"), 18096)
# Where linked machines' tunnels listen. A local install sets ROIHU_ROUTER_APP_PEER instead (see
# serve), so all three listen on the app's network only and not on the session networks.
LINK_HOST = os.environ.get("ROIHU_ROUTER_LINK_HOST", "0.0.0.0")
# One cookie per route, __Host-roihu_route_<route>: browsers refuse a __Host- cookie set with a
# Domain, so a page elsewhere on the parent domain cannot plant one that hides it. A plain
# roihu_route is from before (one route per browser) and still opens its route.
COOKIE = "roihu_route"
ROUTE_COOKIE_NAME = "__Host-roihu_route_"
ROUTE_COOKIE = re.compile(r"^__Host-roihu_route_([a-f0-9]{16})$")
# The route a request names: the Reports page's own calls go to /r/<route>/...
PREFIX = re.compile(r"^/r/([a-f0-9]{16})(?=/|$)")
# The folders with pages an agent wrote, and the address their pages open at (see above).
WRITTEN = re.compile(r"^/api/(?:omicsbase/report/[^/?]+/(?:site|file)|conversations/[^/?]+/workspace)/")
FILES = re.compile(r"^/roihu/files/([^/]+)(/api/.*)$")
# What an event leaves out of a request's path: both, however often and with however many slashes
# somebody wrote them.
ROUTING = re.compile(r"^(?:/+r/[a-f0-9]{16}|/+roihu/+files/+[^/]+)+(?=/|$)")
# Sec-Fetch-Dest of a request whose answer the browser shows as a page.
PAGE_DESTS = ("document", "iframe", "frame", "embed", "object")
CONVERSATION_ID = re.compile(r"^[0-9a-f]{8}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{12}$")
# The Reports page's backend entries: one per route, and the one from before.
BACKEND = "omicsbase-roihu"
PUBLIC_URL = os.environ.get("ROIHU_PUBLIC_URL", "https://openhands.omicsbase.utu.fi")
APP_URL = os.environ.get("ROIHU_APP_URL", "https://omicsbase.utu.fi")
# Local installs: a request without a valid route cookie goes on to the local Reports
# (the check answers 204 without a port) instead of being refused.
CHECK_FALLBACK = os.environ.get("ROIHU_ROUTER_CHECK_FALLBACK") == "1"
# Pairing strings printed by `omicsbase-reports serve` on a user's machine.
MACHINE_PREFIX = "omicsbase-machine:"
OPEN_CODE_SECONDS = 600
# A large report site can take a while to zip on the compute node.
SITE_TIMEOUT = 300
PAIRING_SECONDS = 600
# Browser access to an attached machine, whose route itself does not expire.
ATTACHED_COOKIE_SECONDS = 12 * 3600
# Pairing codes: no easily confused characters; 10 of 31 symbols is about 50 bits.
PAIRING_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
PAIRING_LENGTH = 10
# The page runs in auth-required mode (the key stays out of the HTML, since other users on
# the compute node can reach the job's port), so the browser needs a registered backend
# carrying some key. It gets a placeholder; Caddy replaces it with the job's real key.
# Opened in a hidden frame by the OmicsBase workspace, the page reports back instead of
# loading the agent. The backend is the route's own (`/r/<route>` on this host), and it is
# selected in this tab only (sessionStorage; localStorage is the default for new tabs), so a
# report opened in another tab leaves this one alone. Entries of routes this browser no longer
# holds, and the single entry from before, are dropped.
OPEN_PAGE = """<!doctype html><meta charset="utf-8"><title>Opening Reports</title>
<script>
const id = %(id)s, drop = %(drop)s;
let list = [];
try { list = JSON.parse(localStorage.getItem("openhands-backends") || "[]").filter(b => b.id !== id && !drop.includes(b.id)); } catch (e) {}
list.unshift({id, name: "Reports", host: location.origin + %(prefix)s, apiKey: "set-by-omicsbase", kind: "local"});
localStorage.setItem("openhands-backends", JSON.stringify(list));
const sel = JSON.stringify({backendId: id});
localStorage.setItem("openhands-active-backend", sel);
sessionStorage.setItem("openhands-active-backend", sel);
if (window.parent !== window) {
  window.parent.postMessage({type: "omicsbase:roihu-open"}, %(app)s);
} else {
  location.replace("/");
}
</script>"""
# Undoes the open page for routes that have ended (a stopped session, a disconnected
# machine): their backends, and a tab's selection of one, are dropped; live ones stay.
CLOSE_PAGE = """<!doctype html><meta charset="utf-8"><title>Closing Reports</title>
<script>
const drop = %(drop)s;
try {
  const list = JSON.parse(localStorage.getItem("openhands-backends") || "[]").filter(b => !drop.includes(b.id));
  localStorage.setItem("openhands-backends", JSON.stringify(list));
} catch (e) {}
for (const store of [localStorage, sessionStorage]) {
  try {
    if (drop.includes((JSON.parse(store.getItem("openhands-active-backend") || "null") || {}).backendId)) {
      store.removeItem("openhands-active-backend");
    }
  } catch (e) {}
}
if (window.parent !== window) {
  window.parent.postMessage({type: "omicsbase:roihu-closed"}, %(app)s);
} else {
  location.replace(%(home)s);
}
</script>"""


def _html(template, **values):
    return (template % {k: json.dumps(v) for k, v in {"app": APP_URL, "home": f"{APP_URL}/", **values}.items()}).encode()


LOCK = threading.Lock()
# Container sessions (reports_launcher.py): names the launcher gives, ids of users and reports,
# and the port their page server listens on in the container.
SESSION_HOST = re.compile(r"^omicsbase-session-[a-f0-9]{16}$")
OBJECT_ID = re.compile(r"^[a-f0-9]{24}$")
SESSION_PORT = 8000
STARTED = time.time()
# When a browser last passed /check for each route, in memory only.
LAST_SEEN = {}


def _load(path, default):
    return json.loads(path.read_text()) if path.exists() else default


def _save(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    tmp.chmod(0o600)
    tmp.replace(path)


def _admin_secret():
    """Shared with OmicsBase's backend: from the environment in a local install, else a file."""
    return os.environ.get("ROIHU_ROUTER_ADMIN_SECRET") or ADMIN_SECRET.read_text().strip()


def _secret():
    if not SECRET.exists():
        SECRET.write_text(secrets.token_hex(32))
        SECRET.chmod(0o600)
    return SECRET.read_text().strip().encode()


# Add-ons (see above): their sinks, and whether all are registered; only `serve` loads any.
ADDONS = "omicsbase.reports-link"
SINKS = []
LOADED = threading.Event()
LOADED.set()
# The events each route's thread has still to pass on. Only requests are left out when QUEUE_MAX
# are waiting, and counted; what happens to a session itself always gets a place.
QUEUES = {}
QUEUES_LOCK = threading.Lock()
QUEUE_MAX = 1000
LEFT_OUT = Counter()
# Why a container session is about to be removed, until its route is gone.
ENDING = {}
ENDING_SECONDS = 5


def _say(message):
    print(f"roihu_router: {message}", file=sys.stderr, flush=True)


def _event(name, job, r, **fields):
    """Queue an event of a route for the add-ons and return at once: what is set when they have
    had it, or None without add-ons."""
    if LOADED.is_set() and not SINKS:
        return None
    fields = {"route": job, "user": r["user"], "report": r["meta"].get("report"),
              "kind": r["meta"].get("kind") or "job", "time": time.time(), **fields}
    passed = threading.Event()
    with QUEUES_LOCK:
        if job not in QUEUES:
            QUEUES[job] = deque()
            threading.Thread(target=_pass_on, args=(job,), daemon=True).start()
        if name != "request" or len(QUEUES[job]) < QUEUE_MAX:
            QUEUES[job].append((name, fields, passed))
            return passed
        LEFT_OUT[job] += 1
        if LEFT_OUT[job] == 1:
            _say(f"route {job}: the add-ons are {QUEUE_MAX} events behind; requests are left out until they catch up")
    return None


def _pass_on(job):
    """Give a route's events to every sink, until none is waiting."""
    LOADED.wait()
    while True:
        with QUEUES_LOCK:
            if not QUEUES[job]:
                del QUEUES[job]
                left_out = LEFT_OUT.pop(job, 0)
                break
            name, fields, passed = QUEUES[job].popleft()
        for sink in SINKS:
            try:
                sink(name, dict(fields))
            except (Exception, SystemExit) as e:
                _say(f"an add-on failed on {name} ({sink!r}): {e!r}")
        passed.set()
    if left_out:
        _say(f"route {job}: {left_out} requests were left out of the add-ons' events")


def _register_addons():
    try:
        for point in sorted(entry_points(group=ADDONS), key=lambda point: point.name):
            try:
                point.load().register(SimpleNamespace(add_event_sink=SINKS.append, containers=containers,
                                                      session_get=session_get, state_dir=STATE))
            except (Exception, SystemExit) as e:
                _say(f"add-on {point.name} did not load: {e!r}")
    except Exception as e:
        _say(f"the add-ons could not be listed: {e!r}")
    finally:
        LOADED.set()


def load_addons():
    """Register the installed add-ons, in the order of their names, without waiting for them:
    browsers get their answers meanwhile, and events keep until all are registered."""
    if os.environ.get("OMICSBASE_ADDONS_DISABLED") != "1":
        LOADED.clear()
        threading.Thread(target=_register_addons, daemon=True).start()


def _live(r):
    """A route is live until it expires; an attached machine's route never does."""
    return r["expires"] is None or r["expires"] >= time.time()


def _signed(claims, use=""):
    """A token with these claims. `use` tells the tokens of files addresses from cookies, so
    neither opens what the other does."""
    body = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    mac = hmac.new(_secret(), f"{use}{body}".encode(), hashlib.sha256).hexdigest()
    return f"{body}.{mac}"


def sign(job, expires, generation=0):
    # "i", when the cookie was made: with several routes, a request that names none goes to the
    # newest.
    return _signed({"j": job, "e": expires, "g": generation, "i": int(time.time())})


def _token(token, routes=None, use=""):
    """The claims and route of a valid, unexpired token, else None."""
    try:
        body, mac = token.split(".")
        good = hmac.new(_secret(), f"{use}{body}".encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(mac, good):
            return None
        claims = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        route = (_load(ROUTES, {}) if routes is None else routes).get(claims.get("j"))
    except Exception:
        return None
    if not route or claims.get("e", 0) < time.time() or not _live(route):
        return None
    # Signing out raises the route's cookie generation, which ends every older cookie.
    if claims.get("g", 0) != route.get("cookie_generation", 0):
        return None
    return claims, route


def verify(token):
    """Return the route for a valid, unexpired token, else None."""
    found = _token(token)
    if found is None:
        return None
    LAST_SEEN[found[0]["j"]] = time.time()
    return found[1]


def _cookies(header):
    """Cookie names and values; the first of a name wins, as the browser sends the most
    specific first."""
    out = {}
    for part in (header or "").split(";"):
        name, sep, value = part.strip().partition("=")
        if sep:
            out.setdefault(name, value)
    return out


def held(header):
    """The routes this browser holds a valid cookie for, {route: (route data, the cookie's
    claims)}, and the names of its route cookies that open nothing any more."""
    routes = _load(ROUTES, {})
    found, dead = {}, []
    for name, value in _cookies(header).items():
        named = ROUTE_COOKIE.match(name)
        if not named and name != COOKIE:
            continue
        claims = _token(value, routes)
        # A route's cookie opens that route only.
        if claims and (not named or named.group(1) == claims[0]["j"]):
            found[claims[0]["j"]] = (claims[1], claims[0])
        else:
            dead.append(name)
    return found, dead


def _newest_first(routes, jobs):
    return sorted(jobs, key=lambda j: (routes[j][1].get("i", 0), j), reverse=True)


def _newest(routes, jobs):
    return next(iter(_newest_first(routes, jobs)), None)


def _for_report(routes, report):
    """The route of the report's own session, else a machine of the user's (it serves every
    report)."""
    own = [j for j, (r, _) in routes.items() if r["meta"].get("report") == report]
    machines = [j for j, (r, _) in routes.items() if r["meta"].get("kind") in ("attached", "linked")]
    return _newest(routes, own or machines)


# The route each conversation was found on, so a session is asked once, and when one was last
# found nowhere, so an unknown id is asked about again only after MISS_SECONDS; in memory only.
CONVERSATIONS = {}
MISSES = {}
MISS_SECONDS = 10


def _has_conversation(r, conversation):
    conn = http.client.HTTPConnection(_bind(r), r["port"], timeout=2)
    try:
        conn.request("GET", f"/api/conversations/{conversation}", headers={"X-Session-API-Key": r["session_key"]})
        return conn.getresponse().status == 200
    except OSError:
        return False
    finally:
        conn.close()


def _for_conversation(routes, conversation):
    """The route whose session has the conversation. The sessions are asked at once (2 s at
    most), and an id none has is not asked about again for MISS_SECONDS."""
    job = CONVERSATIONS.get(conversation)
    if job in routes:
        return job
    if time.time() - MISSES.get(conversation, 0) < MISS_SECONDS:
        return None
    order = _newest_first(routes, routes)
    with ThreadPoolExecutor(len(order)) as pool:
        found = list(pool.map(lambda j: _has_conversation(routes[j][0], conversation), order))
    job = next((j for j, has in zip(order, found) if has), None)
    cache = CONVERSATIONS if job else MISSES
    if len(cache) >= 10000:
        cache.clear()
    cache[conversation] = job or time.time()
    return job


def _by_ids(routes, path):
    """A route for the first report or conversation id in the path that one of them has."""
    for part in path.split("/"):
        if OBJECT_ID.match(part):
            job = _for_report(routes, part)
        elif CONVERSATION_ID.match(part):
            job = _for_conversation(routes, part)
        else:
            continue
        if job:
            return job
    return None


def _ticket_report(authorization):
    """The report named by an OmicsBase launch ticket (Authorization: Bearer <ticket>). Its
    signature is not checked here: it only picks among routes this browser already holds."""
    token = (authorization or "").removeprefix("Bearer ").strip()
    try:
        body = token.split(".")[1]
        report = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))).get("project_id")
    except Exception:
        return None
    return report if isinstance(report, str) and OBJECT_ID.match(report) else None


def choose(cookie, uri, authorization="", referer=""):
    """The route a request is for and the claims of its cookie, among those this browser holds
    a valid cookie for; None when there is none, or the route the request names is not one of
    them.

    One route: that one, as with one cookie per browser. Several (reports open in several
    tabs): the route in a /r/<route> prefix; else the first report or conversation id in the
    path that a route has, the report in OmicsBase's launch ticket, the route, report or
    conversation of the page that made the request (Referer); else the newest."""
    routes, _ = held(cookie)
    path = urlsplit(uri or "").path
    named = PREFIX.match(path)
    if named:
        job = named.group(1) if named.group(1) in routes else None
    elif len(routes) <= 1:
        job = next(iter(routes), None)
    else:
        report = _ticket_report(authorization)
        page = urlsplit(referer or "").path
        page_named = PREFIX.match(page)
        job = (_by_ids(routes, path)
               or (report and _for_report(routes, report))
               or (page_named and page_named.group(1) in routes and page_named.group(1))
               or _by_ids(routes, page)
               or _newest(routes, routes))
    if not job:
        return None
    LAST_SEEN[job] = time.time()
    return routes[job]


def _origin(url):
    """Scheme, host and port, written as browsers write an Origin."""
    parts = urlsplit(url)
    own_port = {"https": ":443", "http": ":80"}.get(parts.scheme, "")
    return f"{parts.scheme}://{parts.netloc.lower().removesuffix(own_port)}"


def elsewhere(headers):
    """Whether the request comes from a page that is neither OmicsBase's nor the Reports page.

    Browsers send the page's address in Origin with calls, WebSockets and forms that post.
    With links, frames, images and scripts they send none, and Sec-Fetch-Site says where the
    page is: from another site only a link or a frame passes, which shows the page to the user
    and tells the other site nothing."""
    origin = headers.get("Origin")
    if origin is not None:
        return origin not in (_origin(APP_URL), _origin(PUBLIC_URL))
    return (headers.get("Sec-Fetch-Site") in ("same-site", "cross-site")
            and headers.get("Sec-Fetch-Mode") != "navigate")


def files_address(claims, uri):
    """Where a page the agent wrote opens, from the claims of the route's cookie; None for
    every other address. The token ends with the cookie."""
    path = PREFIX.sub("", uri)
    folder = WRITTEN.match(path)
    return folder and f"/roihu/files/{_signed({**claims, 'p': folder[0]}, 'files:')}{path}"


def files_route(token, path):
    """The route whose files a files address reads, as choose() gives it; None when its token
    is no longer valid or names another folder."""
    found = _token(token, use="files:")
    if found is None or not path.startswith(found[0]["p"]):
        return None
    LAST_SEEN[found[0]["j"]] = time.time()
    return found[1], found[0]


def _request_event(found, method, uri):
    """A request that goes on to a session, for the add-ons (see above for what is left out)."""
    address, _, query = uri.partition("?")
    _event("request", found[1]["j"], found[0], method=method, path=ROUTING.sub("", unquote(address)) or "/",
           file=parse_qs(query).get("path", [None])[0])


def _sync_authfile(routes):
    """Relay credentials: keep entries not made here, replace ours with the live routes."""
    users = {k: v for k, v in _load(AUTHFILE, {}).items() if not k.startswith("job-")}
    for job, r in routes.items():
        users[f"job-{job}:{r['relay_password']}"] = [f"^R:127\\.0\\.0\\.1:{r['port']}$"]
    _save(AUTHFILE, users)


def create_route(user, hours, meta=None, session_key=None, link=None, forward=None):
    """New route for one job of `user`: tunnel port, relay credential, session key.

    `hours` None makes a route that does not expire (an attached machine). `meta` is kept
    with the route for OmicsBase (job ids, settings, encrypted token, machine name). A linked
    machine brings its own session key and the `link` the router dials out with; a container
    session the `forward` target ({"host", "bind"}). "busy" when the user already has a live
    route for the report named in `meta`."""
    report = (meta or {}).get("report")
    with LOCK:
        routes = _prune(_load(ROUTES, {}))
        if report and any(r["user"] == str(user) and r["meta"].get("report") == report for r in routes.values()):
            return "busy"
        # A port can still be bound by a tunnel whose route is gone: chisel keeps an open
        # connection after its credential is removed (a disconnected machine left running).
        # Such a port is never handed out again, so that tunnel cannot receive another
        # session's traffic.
        used = {r["port"] for r in routes.values()}
        port = next((p for p in PORTS if p not in used and not _listening(p)), None)
        if port is None:
            raise RuntimeError("no free tunnel port")
        job = secrets.token_hex(8)
        routes[job] = {
            "user": str(user),
            "port": port,
            "expires": None if hours is None else int(time.time() + float(hours) * 3600),
            "session_key": session_key or secrets.token_hex(24),
            "relay_password": secrets.token_hex(24),
            "meta": meta or {},
        }
        if link:
            routes[job]["link"] = link
        if forward:
            routes[job]["forward"] = forward
        _save(ROUTES, routes)
        _sync_authfile(routes)
        r = routes[job]
    if link:
        _start_link(job, r)
    if forward:
        _start_forward(job, r)
    return {
        "route": job,
        "expires": r["expires"],
        "relay_remote": f"R:127.0.0.1:{port}",
        "relay_auth": f"job-{job}:{r['relay_password']}",
        "session_key": r["session_key"],
    }


def _has_machine(user):
    """Whether the user already has a machine of their own attached or linked. Roihu jobs do
    not count: each report can have a job of its own."""
    return any(r["meta"].get("kind") in ("attached", "linked") for r in user_routes(user))


def _owned(routes, job, user):
    r = routes.get(job)
    if r is None or not _live(r) or (user is not None and r["user"] != str(user)):
        return None
    return r


def open_link(job, user=None):
    """A fresh one-time open link for a live route, or None."""
    with LOCK:
        routes = _load(ROUTES, {})
        r = _owned(routes, job, user)
        if r is None:
            return None
        r["open_code"] = secrets.token_urlsafe(24)
        r["open_code_expires"] = int(time.time() + OPEN_CODE_SECONDS)
        _save(ROUTES, routes)
    return f"{PUBLIC_URL}/roihu/open?c={r['open_code']}"


def set_meta(job, user, meta):
    with LOCK:
        routes = _load(ROUTES, {})
        r = _owned(routes, job, user)
        if r is None:
            return False
        r["meta"] = meta
        _save(ROUTES, routes)
        return True


def set_expires(job, user, expires):
    """A job's route made before it queued lasts, once the job starts, as long as the job."""
    with LOCK:
        routes = _load(ROUTES, {})
        r = _owned(routes, job, user)
        if r is None:
            return False
        r["expires"] = int(expires)
        _save(ROUTES, routes)
        return True


def user_routes(user):
    """The user's live routes, newest first, with meta and tunnel state."""
    routes = _load(ROUTES, {})
    mine = [(j, r) for j, r in routes.items() if r["user"] == str(user) and _live(r)]
    mine.sort(key=lambda jr: jr[1]["expires"] or float("inf"), reverse=True)
    return [{"route": j, "expires": r["expires"], "meta": r.get("meta", {}), "connected": connected(j)} for j, r in mine]


def _report_job(r):
    """The report a Roihu job serves, or None: attached and linked machines serve every report."""
    if r["meta"].get("kind") in ("attached", "linked"):
        return None
    return r["meta"].get("report")


def report_routes():
    """Every live Roihu job that serves one report, for OmicsBase to keep a copy of its site."""
    routes = _load(ROUTES, {})
    return [{"route": j, "user": r["user"], "report": _report_job(r)}
            for j, r in routes.items() if _live(r) and _report_job(r) and _listening(r["port"], _bind(r))]


def site_request(job, user, archive=False, exclude=()):
    """Ask a job's gateway for its report's rendered site: the file list, or with `archive` a
    zip without `exclude`. Returns the open response, or None when the route is not a live
    report job of `user`. Only the job's own report is asked for."""
    r = _owned(_load(ROUTES, {}), job, user)
    report = r and _report_job(r)
    if not report:
        return None
    path = f"/api/omicsbase/report/{quote(report, safe='')}/{'archive' if archive else 'publish-files'}"
    headers = {"X-Session-API-Key": r["session_key"]}
    body = None
    if archive:
        body = json.dumps({"exclude": [str(p) for p in exclude]}).encode()
        headers["Content-Type"] = "application/json"
    conn = http.client.HTTPConnection(_bind(r), r["port"], timeout=SITE_TIMEOUT)
    conn.request("POST" if archive else "GET", path, body=body, headers=headers)
    return conn.getresponse()


def _address(host):
    """An address to listen on; a name is looked up, and must have one address only."""
    try:
        socket.inet_aton(host)
        return host
    except OSError:
        pass
    found = sorted({a[4][0] for a in socket.getaddrinfo(host, None, socket.AF_INET)})
    if len(found) != 1:
        raise SystemExit(f"roihu_router: {host} has {len(found)} addresses ({', '.join(found)}); name one")
    return found[0]


def _address_toward(peers):
    """This machine's own address on the network it shares with the first of `peers` whose name
    resolves: the source address the kernel picks to reach it (a UDP connect sends nothing, so
    the peer need not answer). On a local install the peers are services on the app's network
    only, so the answer is the router's address there, however many session networks the
    launcher has connected it to (they stay connected across restarts). Waits as long as it
    takes: on a first start the peers' images may still be downloading."""
    waiting = False
    while True:
        for peer in peers:
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                    s.connect((_address(peer), 9))
                    return s.getsockname()[0]
            except OSError:  # its name does not resolve yet
                pass
        if not waiting:
            print(f"roihu_router: waiting for {' or '.join(peers)}", file=sys.stderr, flush=True)
            waiting = True
        time.sleep(1)


def _bind(r):
    """Where the route's port listens: a container session's forwarder on the app's network,
    a linked machine's tunnel at LINK_HOST, every other route on this machine's loopback."""
    if r.get("forward"):
        return r["forward"]["bind"]
    if r.get("link") and LINK_HOST != "0.0.0.0":
        return _address(LINK_HOST)
    return "127.0.0.1"


def _forward_address(bind):
    """Whether a forwarder may listen here: one IPv4 address, not every address of the router
    (which would include the session networks) and not a multicast or broadcast one."""
    try:
        socket.inet_aton(str(bind))
        address = ipaddress.IPv4Address(str(bind))
    except (OSError, ValueError):
        return False
    return not (address.is_unspecified or address.is_multicast or address == ipaddress.IPv4Address("255.255.255.255"))


def _listening(port, host="127.0.0.1"):
    """Whether a tunnel is bound to this port on the VM."""
    try:
        with socket.create_connection((host, port), timeout=1):
            return True
    except OSError:
        return False


def _answers(port, host="127.0.0.1"):
    """Whether the machine behind a linked route answers. Its tunnel client keeps listening
    here while the machine is down, so a listening port alone proves nothing."""
    try:
        with socket.create_connection((host, port), timeout=2) as conn:
            conn.settimeout(3)
            conn.sendall(b"HEAD / HTTP/1.0\r\n\r\n")
            return conn.recv(1).startswith(b"H")
    except OSError:
        return False


def connected(job, user=None):
    """Whether the job's tunnel is up (its port listens on the VM; for a linked machine, the
    machine answers through it); None if no such route."""
    r = _owned(_load(ROUTES, {}), job, user)
    if r is None:
        return None
    if r.get("link") or r.get("forward"):
        return _answers(r["port"], _bind(r))
    return _listening(r["port"])


def _prune(routes):
    return {j: r for j, r in routes.items() if _live(r)}


def use_open_code(code):
    """Swap a one-time open code for the job's cookie token."""
    with LOCK:
        routes = _load(ROUTES, {})
        for job, r in routes.items():
            if r.get("open_code") and hmac.compare_digest(r["open_code"], code):
                r.pop("open_code")
                valid = r.pop("open_code_expires") >= time.time() and _live(r)
                _save(ROUTES, routes)
                expires = r["expires"] or int(time.time() + ATTACHED_COOKIE_SECONDS)
                return sign(job, expires, r.get("cookie_generation", 0)) if valid else None
    return None


def sign_out(user):
    """End every browser's access to the user's jobs (OmicsBase logout). The jobs keep
    running; the user reconnects with a new open link."""
    with LOCK:
        routes = _load(ROUTES, {})
        for r in routes.values():
            if r["user"] == str(user):
                r["cookie_generation"] = r.get("cookie_generation", 0) + 1
                r.pop("open_code", None)
                r.pop("open_code_expires", None)
        _save(ROUTES, routes)


def _pairing_key(code):
    """Codes are stored hashed and compared without dashes, spaces or case."""
    normal = "".join(c for c in str(code).upper() if c in PAIRING_ALPHABET)
    return hashlib.sha256(normal.encode()).hexdigest() if len(normal) == PAIRING_LENGTH else None


def create_pairing(user):
    """A one-time code with which `user` attaches a machine of their own. A newer code
    replaces the user's earlier one."""
    code = "".join(secrets.choice(PAIRING_ALPHABET) for _ in range(PAIRING_LENGTH))
    expires = int(time.time() + PAIRING_SECONDS)
    with LOCK:
        pairings = {k: p for k, p in _load(PAIRINGS, {}).items()
                    if p["expires"] >= time.time() and p["user"] != str(user)}
        pairings[_pairing_key(code)] = {"user": str(user), "expires": expires}
        _save(PAIRINGS, pairings)
    return {"code": f"{code[:5]}-{code[5:]}", "expires": expires}


def claim_pairing(code, name):
    """Use a pairing code: a route with no expiry for the code's user, named after the
    machine. None for an unknown or expired code; "busy" when the user already has a machine."""
    key = _pairing_key(code)
    with LOCK:
        pairings = _load(PAIRINGS, {})
        pairing = pairings.pop(key, None) if key else None
        _save(PAIRINGS, {k: p for k, p in pairings.items() if p["expires"] >= time.time()})
    if pairing is None or pairing["expires"] < time.time():
        return None
    if _has_machine(pairing["user"]):
        return "busy"
    clean = "".join(c for c in str(name or "") if c.isprintable()).strip()[:64]
    route = create_route(pairing["user"], None, {"kind": "attached", "name": clean or "Your computer"})
    return {**route, "user": pairing["user"]}


# Tunnel clients to linked machines, by route.
LINKS = {}


def parse_pairing(text):
    """The machine's pairing string, or None when it is not one."""
    text = str(text or "").strip()
    if not text.startswith(MACHINE_PREFIX):
        return None
    try:
        body = text[len(MACHINE_PREFIX):]
        data = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        link = {k: data[k] for k in ("address", "port", "fingerprint", "auth", "sessionKey", "target")}
    except (ValueError, KeyError, TypeError):
        return None
    if not (isinstance(link["port"], int) and isinstance(link["target"], int)
            and all(isinstance(link[k], str) and link[k] for k in ("address", "fingerprint", "auth", "sessionKey"))
            and all(c.isalnum() or c in ".-:[]" for c in link["address"])):
        return None
    return link


def _start_link(job, r):
    """Dial out to a linked machine: its agent appears on this route's port."""
    import subprocess
    link = r["link"]
    host = link["address"] if ":" not in link["address"] or link["address"].startswith("[") else f"[{link['address']}]"
    LINKS[job] = subprocess.Popen(
        ["chisel", "client", "--fingerprint", link["fingerprint"], f"http://{host}:{link['port']}",
         f"{_address(LINK_HOST)}:{r['port']}:127.0.0.1:{link['target']}"],
        env={"PATH": os.environ.get("PATH", ""), "AUTH": link["auth"]},
    )


def _stop_link(job):
    client = LINKS.pop(job, None)
    if client is not None:
        client.terminate()


# Forwarders to container sessions, by route.
FORWARDS = {}


def _shut(s):
    """End a connection, also while another thread reads from it."""
    try:
        s.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


def _pipe(src, dst):
    """Copy one direction until it ends, then end both sockets."""
    try:
        while data := src.recv(1 << 16):
            dst.sendall(data)
    except OSError:
        pass
    for s in (src, dst):
        _shut(s)
        s.close()


class Forwarder:
    """Accept on (bind, port) and pipe each connection to the session's page server."""

    def __init__(self, bind, port, host):
        self.host = host
        self.server = socket.create_server((bind, port))
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                client, _ = self.server.accept()
            except OSError:  # closed
                return
            threading.Thread(target=self._connect, args=(client,), daemon=True).start()

    def _connect(self, client):
        try:
            upstream = socket.create_connection((self.host, SESSION_PORT), timeout=10)
            upstream.settimeout(None)
        except OSError:
            client.close()
            return
        threading.Thread(target=_pipe, args=(client, upstream), daemon=True).start()
        _pipe(upstream, client)

    def close(self):
        # On Linux close() alone leaves the port listening while _accept waits in accept().
        _shut(self.server)
        self.server.close()


def _start_forward(job, r):
    _stop_forward(job)
    try:
        FORWARDS[job] = Forwarder(r["forward"]["bind"], r["port"], r["forward"]["host"])
    except OSError as e:  # the address is gone, until the launcher gives the new one
        print(f"route {job}: cannot listen on {r['forward']['bind']}:{r['port']}: {e}", file=sys.stderr, flush=True)


def _stop_forward(job):
    forwarder = FORWARDS.pop(job, None)
    if forwarder is not None:
        forwarder.close()


def create_container_route(user, report, host, bind):
    """A route to a container session of one report (reports_launcher.py). It does not expire:
    the launcher stops idle sessions. None for ids or a host the launcher never makes."""
    if not (OBJECT_ID.match(str(user)) and OBJECT_ID.match(str(report)) and SESSION_HOST.match(str(host))):
        return None
    if not _forward_address(bind):
        return None
    meta = {"kind": "container", "report": report, "host": host, "startedAt": int(time.time())}
    route = create_route(user, None, meta, forward={"host": host, "bind": bind})
    if route != "busy":
        _event("session.created", route["route"], {"user": user, "meta": meta})
    return route


def rebind(job, bind):
    """Listen for a container route on the router's new address on the app's network, or try
    again at the same one when the forwarder could not listen."""
    if not _forward_address(bind):
        return False
    with LOCK:
        routes = _load(ROUTES, {})
        r = routes.get(job)
        if r is None or not r.get("forward"):
            return False
        r["forward"]["bind"] = bind
        _save(ROUTES, routes)
    _start_forward(job, r)
    return True


def _running(r):
    """How many conversations the session's agent is working on; None when it does not say."""
    try:
        conn = http.client.HTTPConnection(_bind(r), r["port"], timeout=5)
        conn.request("GET", "/api/conversations/count?status=running",
                     headers={"X-Session-API-Key": r["session_key"]})
        res = conn.getresponse()
        return int(res.read()) if res.status == 200 else None
    except (OSError, ValueError):
        return None


def container_routes():
    """Every container route, with seconds since a browser last used it and whether its agent
    is working, for the launcher."""
    now = time.time()
    out = []
    for job, r in _load(ROUTES, {}).items():
        if r["meta"].get("kind") != "container":
            continue
        seen = max(LAST_SEEN.get(job, 0), r["meta"].get("startedAt", 0), STARTED)
        out.append({"route": job, "user": r["user"], "report": r["meta"].get("report"),
                    "host": r["meta"].get("host"), "bind": _bind(r), "idle": int(now - seen),
                    "running": _running(r), "forwarding": job in FORWARDS})
    return out


def containers():
    """Every container session, for add-ons. Asks none of them, so none can hold this up."""
    return [{"route": job, "user": r["user"], "report": r["meta"]["report"], "startedAt": r["meta"]["startedAt"]}
            for job, r in _load(ROUTES, {}).items() if r["meta"].get("kind") == "container"]


def session_get(job, path, max_bytes, seconds=10):
    """Read an address of a container session, for add-ons: (status, body), or None when there is
    no such session. Raises OSError when the whole answer has not come within `seconds`, and
    ValueError when it is larger than `max_bytes`. Does not count as use of the session."""
    r = _load(ROUTES, {}).get(job)
    if r is None or r["meta"].get("kind") != "container":
        return None
    deadline = time.monotonic() + seconds
    conn = http.client.HTTPConnection(_bind(r), r["port"], timeout=seconds)
    try:
        conn.connect()
        # `seconds` is for the whole answer; the connection's own limit is for each read.
        limit = threading.Timer(seconds, _shut, (conn.sock,))
        limit.start()
        try:
            conn.request("GET", path, headers={"X-Session-API-Key": r["session_key"]})
            res = conn.getresponse()
            body = res.read(max_bytes + 1)
        finally:
            limit.cancel()
    except http.client.HTTPException as e:
        raise OSError(f"not an answer: {e!r}") from e
    finally:
        conn.close()
    if len(body) > max_bytes:
        raise ValueError(f"the answer is larger than {max_bytes} bytes")
    if time.monotonic() >= deadline or res.length:  # cut off: http.client returns what it has
        raise TimeoutError("the answer did not come whole")
    return res.status, body


def link_machine(user, pairing):
    """A route to the user's machine from its pairing string. None for a string that is not
    one; "busy" when the user already has a machine."""
    link = parse_pairing(pairing)
    if link is None:
        return None
    if _has_machine(user):
        return "busy"
    route = create_route(user, None, {"kind": "linked", "name": link["address"]},
                         session_key=link.pop("sessionKey"), link=link)
    return {"route": route["route"], "expires": None}


def _prune_loop():
    while True:
        time.sleep(300)
        with LOCK:
            routes = _load(ROUTES, {})
            live = _prune(routes)
            if live != routes:
                _save(ROUTES, live)
                _sync_authfile(live)


def end_soon(job, reason):
    """Tell the add-ons that a container session is about to be removed, and give them
    ENDING_SECONDS at most to read it. False when there is no such session."""
    with LOCK:
        r = _load(ROUTES, {}).get(job)
        if r is None or r["meta"].get("kind") != "container":
            return False
        ENDING[job] = reason
    passed = _event("session.ending", job, r, reason=reason)
    if passed:
        passed.wait(ENDING_SECONDS)
    return True


def remove(job, user=None, reason="ended"):
    with LOCK:
        routes = _load(ROUTES, {})
        if job in routes and (user is None or routes[job]["user"] == str(user)):
            r = routes.pop(job)
            _save(ROUTES, routes)
            _sync_authfile(routes)
            _stop_link(job)
            _stop_forward(job)
            LAST_SEEN.pop(job, None)
            if r["meta"].get("kind") == "container":
                # The reason announced first: while a session is being stopped, the launcher's
                # round can already find its container gone.
                _event("session.ended", job, r, reason=ENDING.pop(job, reason),
                       seconds=int(time.time() - r["meta"]["startedAt"]))
            return True
    return False


def _backends(dead, header):
    """The Reports page's backend entries to drop: those of these ended route cookies, and the
    single entry from before (at the host's root) unless its cookie still opens a route."""
    legacy_live = COOKIE in _cookies(header) and COOKIE not in dead
    return [BACKEND] * (not legacy_live) + [f"{BACKEND}-{m.group(1)}" for m in map(ROUTE_COOKIE.match, dead) if m]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _page(self, body, cookies):
        self.send_response(200)
        for cookie in cookies:
            self.send_header("Set-Cookie", f"{cookie}; Path=/; Secure; HttpOnly; SameSite=Lax")
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _answer(self, status, headers=None):
        self.send_response(status)
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()

    def _check(self):
        """Whether Caddy passes a request on, and to which port with which key. Its forward_auth
        gives the request's own address and method in X-Forwarded-Uri and X-Forwarded-Method."""
        uri, cookie = self.headers.get("X-Forwarded-Uri", ""), self.headers.get("Cookie", "")
        dest = self.headers.get("Sec-Fetch-Dest")
        # Browsers resolve ".." themselves; written as %2F.. it would be one path to Caddy's
        # rules and another to the session.
        if ".." in unquote(uri.partition("?")[0]).split("/"):
            return self._answer(400)
        files = FILES.match(uri)
        if files:
            token, path = files.groups()
            found = files_route(token, path) if self.headers.get("X-Forwarded-Method") in ("GET", "HEAD") else None
            # In a tab of its own the address also needs the browser's cookie, so a copied link
            # opens nothing in somebody else's; the plain address then gives a new one or refuses.
            # Safari before 16.4 does not say what it opens, and opens such a link while it lasts.
            if dest == "document" and not (found and found[1]["j"] in held(cookie)[0]):
                return self._answer(302, {"Location": path})
        elif elsewhere(self.headers):
            return self._answer(403)
        else:
            found = choose(cookie, uri, self.headers.get("Authorization", ""), self.headers.get("Referer", ""))
            # Safari before 16.4 does not say what it opens.
            opens = dest in PAGE_DESTS or (dest is None and self.headers.get("Accept", "").startswith("text/html"))
            page = found and opens and files_address(found[1], uri)
            if page:
                return self._answer(302, {"Location": page})
        if found is None:
            return self._answer(204 if CHECK_FALLBACK and not files else 401)
        method = self.headers.get("X-Forwarded-Method", "")
        if method != "OPTIONS":
            _request_event(found, method, uri)
        self._answer(200, {"X-Roihu-Port": str(found[0]["port"]), "X-Session-API-Key": found[0]["session_key"]})

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path == "/check":
            self._check()
        elif url.path == "/roihu/open":
            token = use_open_code(parse_qs(url.query).get("c", [""])[0])
            found = token and _token(token)
            if not found:
                self.send_response(403)
                self.end_headers()
                return
            job = found[0]["j"]
            # The browser's cookies of ended routes go, with their backends in the page.
            cookie = self.headers.get("Cookie", "")
            dead = [name for name in held(cookie)[1] if name != f"{ROUTE_COOKIE_NAME}{job}"]
            page = _html(OPEN_PAGE, id=f"{BACKEND}-{job}", prefix=f"/r/{job}", drop=_backends(dead, cookie))
            self._page(page, [f"{ROUTE_COOKIE_NAME}{job}={token}"] + [f"{name}=; Max-Age=0" for name in dead])
        elif url.path == "/roihu/close":
            # Only routes that have ended are closed: the app calls this after a stop, and
            # reports open in other tabs keep their sessions.
            cookie = self.headers.get("Cookie", "")
            dead = held(cookie)[1]
            self._page(_html(CLOSE_PAGE, drop=_backends(dead, cookie)), [f"{name}=; Max-Age=0" for name in dead])
        else:
            self.send_response(404)
            self.end_headers()


class AdminHandler(BaseHTTPRequestHandler):
    """Private interface for OmicsBase's backend, on the Docker network only.

    POST   /routes              {"user", "hours", "meta"} -> route, relay settings, session key;
                                409 when the user has a live route for meta["report"]
    POST   /pairings            {"user"}          -> {"code", "expires"}: one-time pairing code
    POST   /pairings/claim      {"code", "name"}  -> route, relay settings, session key, user
    POST   /links               {"user", "pairing"} -> route: dial out to the user's machine
    GET    /routes?user=                          -> {"routes": [...]}: live routes with meta
    PUT    /routes/<id>/meta    {"user", "meta"}
    PUT    /routes/<id>/expires {"user", "expires"} -> new expiry (Unix time, within 36 h 15 min)
    POST   /routes/<id>/link    {"user"}          -> {"url"}: one-time open link
    GET    /routes/<id>?user=                     -> {"connected"}
    GET    /report-routes                         -> {"routes": [...]}: live Roihu jobs of every user
    GET    /routes/<id>/site?user=                -> the job's rendered site: file list
    POST   /routes/<id>/site?user= {"exclude"}    -> the site as a zip
    POST   /containers          {"user", "report", "host", "bind"} -> route and session key of a
                                container session (reports_launcher.py); 409 as above
    PUT    /containers/<id>/bind {"bind"}        -> listen on the router's new address
    POST   /containers/<id>/ending {"reason"}    -> the session is about to be removed; answers
                                when the add-ons have had that (5 s at most)
    GET    /containers                           -> {"routes": [...]}: container routes, idle
                                seconds and running conversations
    DELETE /routes/<id>?user=&reason=            (reason: of a container session's end)
    """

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
        if given and hmac.compare_digest(given, _admin_secret()):
            return True
        self._reply(401)
        return False

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        try:
            return json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            return {}

    def _site(self, job, user, archive=False, exclude=()):
        """Pass the job gateway's answer on as it comes, a large zip included."""
        try:
            res = site_request(job, user, archive, exclude)
        except OSError:
            return self._reply(502, {"error": "the session did not answer"})
        if res is None:
            return self._reply(404)
        self.send_response(res.status)
        for name in ("Content-Type", "Content-Length"):
            if res.getheader(name):
                self.send_header(name, res.getheader(name))
        self.end_headers()
        while chunk := res.read(1 << 16):
            self.wfile.write(chunk)

    def _parts(self):
        url = urlsplit(self.path)
        return url.path.strip("/").split("/"), parse_qs(url.query).get("user", [None])[0]

    def do_POST(self):
        if not self._authorised():
            return
        parts, user = self._parts()
        body = self._body()
        if parts == ["routes"]:
            hours = body.get("hours")
            if not body.get("user") or not isinstance(hours, (int, float)) or not 0 < hours <= 36:
                return self._reply(400, {"error": "user and hours (0-36) required"})
            try:
                route = create_route(body["user"], hours, body.get("meta"))
            except RuntimeError as e:
                return self._reply(503, {"error": str(e)})
            if route == "busy":
                return self._reply(409, {"error": "this report already has a session"})
            return self._reply(201, route)
        if parts == ["containers"]:
            try:
                route = create_container_route(body.get("user"), body.get("report"), body.get("host"), body.get("bind"))
            except RuntimeError as e:
                return self._reply(503, {"error": str(e)})
            if route == "busy":
                return self._reply(409, {"error": "this report already has a session"})
            return self._reply(201, route) if route else self._reply(400, {"error": "user, report, host and bind required"})
        if len(parts) == 3 and parts[0] == "containers" and parts[2] == "ending":
            return self._reply(204) if end_soon(parts[1], str(body.get("reason") or "ended")) else self._reply(404)
        if parts == ["pairings"]:
            if not body.get("user"):
                return self._reply(400, {"error": "user required"})
            return self._reply(201, create_pairing(body["user"]))
        if parts == ["links"]:
            if not body.get("user"):
                return self._reply(400, {"error": "user required"})
            try:
                route = link_machine(body["user"], body.get("pairing"))
            except RuntimeError as e:
                return self._reply(503, {"error": str(e)})
            if route == "busy":
                return self._reply(409, {"error": "a machine of this user is already attached"})
            return self._reply(201, route) if route else self._reply(400, {"error": "not a pairing string"})
        if parts == ["pairings", "claim"]:
            try:
                route = claim_pairing(body.get("code", ""), body.get("name"))
            except RuntimeError as e:
                return self._reply(503, {"error": str(e)})
            if route == "busy":
                return self._reply(409, {"error": "a machine of this user is already attached"})
            return self._reply(201, route) if route else self._reply(404)
        if len(parts) == 3 and parts[0] == "users" and parts[2] == "sign-out":
            sign_out(parts[1])
            return self._reply(204)
        if len(parts) == 3 and parts[0] == "routes" and parts[2] == "site" and user:
            return self._site(parts[1], user, archive=True, exclude=body.get("exclude") or [])
        if len(parts) == 3 and parts[0] == "routes" and parts[2] == "link":
            url = open_link(parts[1], body.get("user"))
            return self._reply(200, {"url": url}) if url else self._reply(404)
        self._reply(404)

    def do_PUT(self):
        if not self._authorised():
            return
        parts, _ = self._parts()
        body = self._body()
        if len(parts) == 3 and parts[0] == "routes" and parts[2] == "meta" and isinstance(body.get("meta"), dict):
            return self._reply(204) if set_meta(parts[1], body.get("user"), body["meta"]) else self._reply(404)
        if len(parts) == 3 and parts[0] == "containers" and parts[2] == "bind":
            try:
                socket.inet_aton(str(body.get("bind")))
            except OSError:
                return self._reply(400, {"error": "bind address required"})
            return self._reply(204) if rebind(parts[1], body["bind"]) else self._reply(404)
        if len(parts) == 3 and parts[0] == "routes" and parts[2] == "expires":
            expires = body.get("expires")
            if not isinstance(expires, (int, float)) or not 0 < expires - time.time() <= 36.25 * 3600:
                return self._reply(400, {"error": "expires (within 36 h 15 min) required"})
            return self._reply(204) if set_expires(parts[1], body.get("user"), expires) else self._reply(404)
        self._reply(404)

    def do_GET(self):
        if not self._authorised():
            return
        parts, user = self._parts()
        if parts == ["routes"] and user:
            return self._reply(200, {"routes": user_routes(user)})
        if parts == ["report-routes"]:
            return self._reply(200, {"routes": report_routes()})
        if parts == ["containers"]:
            return self._reply(200, {"routes": container_routes()})
        if len(parts) == 3 and parts[0] == "routes" and parts[2] == "site" and user:
            return self._site(parts[1], user)
        if len(parts) == 2 and parts[0] == "routes" and user:
            up = connected(parts[1], user)
            return self._reply(200, {"connected": up}) if up is not None else self._reply(404)
        self._reply(404)

    def do_DELETE(self):
        if not self._authorised():
            return
        parts, user = self._parts()
        if len(parts) == 2 and parts[0] == "routes" and user:
            reason = parse_qs(urlsplit(self.path).query).get("reason", ["ended"])[0]
            return self._reply(204) if remove(parts[1], user, reason) else self._reply(404)
        self._reply(404)


def _serve(address, handler):
    threading.Thread(target=ThreadingHTTPServer(address, handler).serve_forever, daemon=True).start()


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "serve":
        # A local install: every listener on the router's address on the app's network.
        peers = os.environ.get("ROIHU_ROUTER_APP_PEER", "").split()
        if peers:
            here = _address_toward(peers)
            LISTEN, ADMIN_LISTEN, LINK_HOST = (here, LISTEN[1]), (here, ADMIN_LISTEN[1]), here
            print(f"roihu_router: listening on {here}, the app's network", file=sys.stderr, flush=True)
        for job, r in _load(ROUTES, {}).items():
            if r.get("link") and _live(r):
                _start_link(job, r)
            if r.get("forward") and _live(r):
                _start_forward(job, r)
        if not os.environ.get("ROIHU_ROUTER_ADMIN_SECRET") and not ADMIN_SECRET.exists():
            ADMIN_SECRET.write_text(secrets.token_hex(32))
            ADMIN_SECRET.chmod(0o600)
        load_addons()
        _serve((_address(ADMIN_LISTEN[0]), ADMIN_LISTEN[1]), AdminHandler)
        threading.Thread(target=_prune_loop, daemon=True).start()
        ThreadingHTTPServer((_address(LISTEN[0]), LISTEN[1]), Handler).serve_forever()
    elif cmd == "add" and len(sys.argv) == 4:
        print(json.dumps(create_route(sys.argv[2], float(sys.argv[3])), indent=2))
    elif cmd == "link" and len(sys.argv) == 3:
        print(open_link(sys.argv[2]) or "no such live route")
    elif cmd == "remove" and len(sys.argv) == 3:
        remove(sys.argv[2])
    elif cmd == "prune":
        routes = _prune(_load(ROUTES, {}))
        _save(ROUTES, routes)
        _sync_authfile(routes)
    else:
        sys.exit(__doc__)
