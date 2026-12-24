"""Routing cookies for Reports on Roihu (deployment/roihu/roihu_router.py)."""
import importlib.util
from pathlib import Path

import pytest

ROUTER = Path(__file__).resolve().parents[1] / "deployment" / "roihu" / "roihu_router.py"


@pytest.fixture
def router(tmp_path, monkeypatch):
    monkeypatch.setenv("ROIHU_ROUTER_STATE", str(tmp_path))
    spec = importlib.util.spec_from_file_location("roihu_router", ROUTER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def cookie_for(router, job, user):
    code = router.open_link(job, user).split("c=")[1]
    return router.use_open_code(code)


def test_open_code_works_once(router):
    job = router.create_route("u1", 1)["route"]
    code = router.open_link(job, "u1").split("c=")[1]
    assert router.verify(router.use_open_code(code))["user"] == "u1"
    assert router.use_open_code(code) is None


def test_sign_out_ends_older_cookies_only_for_that_user(router):
    mine = router.create_route("u1", 1)["route"]
    theirs = router.create_route("u2", 1)["route"]
    my_cookie, their_cookie = cookie_for(router, mine, "u1"), cookie_for(router, theirs, "u2")
    router.sign_out("u1")
    assert router.verify(my_cookie) is None
    assert router.verify(their_cookie) is not None
    assert router.verify(cookie_for(router, mine, "u1"))["user"] == "u1"


def test_cookies_from_before_generations_still_work(router):
    job = router.create_route("u1", 1)["route"]
    route = router._load(router.ROUTES, {})[job]
    legacy_body = router.base64.urlsafe_b64encode(
        router.json.dumps({"j": job, "e": route["expires"]}).encode()
    ).decode().rstrip("=")
    mac = router.hmac.new(router._secret(), legacy_body.encode(), router.hashlib.sha256).hexdigest()
    assert router.verify(f"{legacy_body}.{mac}") is not None


def test_a_pairing_code_attaches_one_machine_once(router):
    code = router.create_pairing("u1")["code"]
    route = router.claim_pairing(code.lower().replace("-", " "), "lab-pc\x07")
    assert route["user"] == "u1" and route["expires"] is None
    assert route["relay_auth"].startswith(f"job-{route['route']}:")
    assert router.claim_pairing(code, "again") is None
    [live] = router.user_routes("u1")
    assert live["meta"] == {"kind": "attached", "name": "lab-pc"}


def test_an_attached_machine_stays_until_removed_and_its_cookies_expire(router, monkeypatch):
    route = router.claim_pairing(router.create_pairing("u1")["code"], "pc")["route"]
    cookie = cookie_for(router, route, "u1")
    later = router.time.time() + router.ATTACHED_COOKIE_SECONDS + 60
    monkeypatch.setattr(router.time, "time", lambda: later)
    assert router.verify(cookie) is None
    assert router._prune(router._load(router.ROUTES, {}))
    assert router.verify(cookie_for(router, route, "u1"))["user"] == "u1"
    assert router.remove(route, "u1") and router.user_routes("u1") == []


def test_pairing_codes_expire_and_a_newer_code_replaces_the_older(router, monkeypatch):
    first = router.create_pairing("u1")["code"]
    second = router.create_pairing("u1")["code"]
    assert router.claim_pairing(first, "pc") is None
    now = router.time.time()
    monkeypatch.setattr(router.time, "time", lambda: now + router.PAIRING_SECONDS + 1)
    assert router.claim_pairing(second, "pc") is None


def test_roihu_jobs_leave_room_for_a_machine_but_a_machine_does_not(router):
    router.create_route("u1", 1, {"project": "project_1234567", "report": "a" * 24})
    router.create_route("u1", 1, {"project": "project_1234567", "report": "b" * 24})
    assert len(router.user_routes("u1")) == 2
    assert router.claim_pairing(router.create_pairing("u1")["code"], "pc")["user"] == "u1"
    assert router.claim_pairing(router.create_pairing("u1")["code"], "pc2") == "busy"
    assert router.claim_pairing("not-a-code", "pc") is None


def test_a_port_still_bound_by_an_old_tunnel_is_not_handed_out(router, monkeypatch):
    import socket
    with socket.socket() as squatter:
        squatter.bind(("127.0.0.1", 0))
        squatter.listen()
        held = squatter.getsockname()[1]
        monkeypatch.setattr(router, "PORTS", range(held, held + 2))
        route = router.create_route("u1", 1)["route"]
        assert router._load(router.ROUTES, {})[route]["port"] == held + 1


def pairing_string(router, **changes):
    data = {"address": "lab.example.org", "port": 8443, "fingerprint": "fp", "auth": "machine:pw",
            "sessionKey": "machine-key", "target": 3000, **changes}
    body = router.base64.urlsafe_b64encode(router.json.dumps(data).encode()).decode().rstrip("=")
    return router.MACHINE_PREFIX + body


def test_a_pairing_string_links_the_users_machine_with_its_own_key(router, monkeypatch):
    started, stopped = [], []
    monkeypatch.setattr(router, "_start_link", lambda job, r: started.append((job, r["link"])))
    monkeypatch.setattr(router, "_stop_link", lambda job: stopped.append(job))
    route = router.link_machine("u1", " " + pairing_string(router) + "\n")["route"]
    saved = router._load(router.ROUTES, {})[route]
    assert saved["session_key"] == "machine-key" and saved["expires"] is None
    assert started == [(route, {"address": "lab.example.org", "port": 8443, "fingerprint": "fp",
                                "auth": "machine:pw", "target": 3000})]
    [live] = router.user_routes("u1")
    assert live["meta"] == {"kind": "linked", "name": "lab.example.org"} and "link" not in live
    assert router.link_machine("u1", pairing_string(router)) == "busy"
    assert router.remove(route, "u1") and stopped == [route]


def test_only_well_formed_pairing_strings_are_accepted(router):
    assert router.parse_pairing("not a pairing string") is None
    assert router.parse_pairing(router.MACHINE_PREFIX + "%%%") is None
    assert router.parse_pairing(pairing_string(router, port="8443")) is None
    assert router.parse_pairing(pairing_string(router, address="evil.org/x; rm")) is None
    assert router.parse_pairing(pairing_string(router, address="[2001:db8::1]"))["address"] == "[2001:db8::1]"


def test_local_check_falls_through_to_local_reports_without_a_route(router, monkeypatch):
    import http.client
    import threading
    from http.server import ThreadingHTTPServer
    for fallback, expected in ((False, 401), (True, 204)):
        monkeypatch.setattr(router, "CHECK_FALLBACK", fallback)
        server = ThreadingHTTPServer(("127.0.0.1", 0), router.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port)
        conn.request("GET", "/check", headers={"Cookie": "roihu_route=forged.token"})
        assert conn.getresponse().status == expected
        server.shutdown()


def test_a_route_can_be_moved_to_its_jobs_real_end(router, monkeypatch):
    import http.client
    import json
    import threading
    from http.server import ThreadingHTTPServer
    monkeypatch.setenv("ROIHU_ROUTER_ADMIN_SECRET", "s")
    job = router.create_route("u1", 36)["route"]
    server = ThreadingHTTPServer(("127.0.0.1", 0), router.AdminHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def put(user, expires):
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port)
        conn.request("PUT", f"/routes/{job}/expires", json.dumps({"user": user, "expires": expires}),
                     {"Authorization": "Bearer s"})
        return conn.getresponse().status

    end = int(router.time.time()) + 4 * 3600
    assert put("u2", end) == 404
    assert put("u1", end + 37 * 3600) == 400
    assert put("u1", end) == 204
    [live] = router.user_routes("u1")
    assert live["expires"] == end
    server.shutdown()


def test_a_report_gets_one_job_route_even_when_two_launches_race(router, monkeypatch):
    import http.client
    import json
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from http.server import ThreadingHTTPServer
    monkeypatch.setenv("ROIHU_ROUTER_ADMIN_SECRET", "s")
    server = ThreadingHTTPServer(("127.0.0.1", 0), router.AdminHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def post(user, meta):
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port)
        conn.request("POST", "/routes", json.dumps({"user": user, "hours": 36, "meta": meta}),
                     {"Authorization": "Bearer s"})
        return conn.getresponse().status

    report = {"project": "project_1234567", "report": "a" * 24}
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(lambda _: post("u1", report), range(2))) == [201, 409]
    assert post("u2", report) == 201
    assert post("u1", {**report, "report": "b" * 24}) == 201
    assert router.claim_pairing(router.create_pairing("u1")["code"], "pc")["user"] == "u1"
    later = router.time.time() + 37 * 3600
    monkeypatch.setattr(router.time, "time", lambda: later)
    assert post("u1", report) == 201
    server.shutdown()


@pytest.fixture
def gateway():
    """A stand-in for a job's gateway: records each request and answers like publish.py."""
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    seen = []

    class Gateway(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _answer(self, body, kind):
            seen.append({"method": self.command, "path": self.path,
                         "key": self.headers.get("X-Session-API-Key"),
                         "body": self.rfile.read(int(self.headers.get("Content-Length") or 0))})
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            self._answer(json.dumps({"files": [], "rendered_at": 1}).encode(), "application/json")

        def do_POST(self):
            self._answer(b"PK zip", "application/zip")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Gateway)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_address[1], seen
    server.shutdown()


def on_port(router, job, port):
    routes = router._load(router.ROUTES, {})
    routes[job]["port"] = port
    router._save(router.ROUTES, routes)


def test_a_report_job_site_is_fetched_from_its_own_report_only(router, gateway):
    port, seen = gateway
    route = router.create_route("u1", 1, {"report": "abc", "jobId": "7"})
    on_port(router, route["route"], port)

    assert router.site_request(route["route"], "u2") is None
    assert router.site_request(route["route"], "u1").read() == b'{"files": [], "rendered_at": 1}'
    assert router.site_request(route["route"], "u1", archive=True, exclude=["t.csv"]).read() == b"PK zip"

    listing, archive = seen
    assert listing["method"] == "GET" and listing["path"] == "/api/omicsbase/report/abc/publish-files"
    assert archive["method"] == "POST" and archive["path"] == "/api/omicsbase/report/abc/archive"
    assert archive["body"] == b'{"exclude": ["t.csv"]}'
    assert {listing["key"], archive["key"]} == {route["session_key"]}


def test_report_routes_lists_running_report_jobs_but_not_machines(router, gateway):
    port, _ = gateway
    running = router.create_route("u1", 1, {"report": "abc"})
    on_port(router, running["route"], port)
    router.create_route("u2", 1, {"report": "def"})  # queued: its tunnel is not up yet
    machine = router.claim_pairing(router.create_pairing("u3")["code"], "lab-pc")
    on_port(router, machine["route"], port)

    assert router.report_routes() == [{"route": running["route"], "user": "u1", "report": "abc"}]
    assert router.site_request(machine["route"], "u3") is None


USER, OTHER, REPORT = "a" * 24, "b" * 24, "c" * 24
HOST = "omicsbase-session-0123456789abcdef"


@pytest.fixture
def no_forward(router, monkeypatch):
    started = []
    monkeypatch.setattr(router, "_start_forward", lambda job, r: started.append((job, dict(r["forward"]))))
    return started


def test_a_container_route_forwards_to_the_session_and_does_not_expire(router, no_forward):
    route = router.create_container_route(USER, REPORT, HOST, "127.0.0.5")
    assert route["expires"] is None
    assert no_forward == [(route["route"], {"host": HOST, "bind": "127.0.0.5"})]
    [live] = router.user_routes(USER)
    assert live["meta"]["kind"] == "container" and live["meta"]["report"] == REPORT
    assert router.create_container_route(USER, REPORT, HOST, "127.0.0.5") == "busy"
    assert router.user_routes(OTHER) == []


def test_a_closed_forwarder_frees_its_port_for_the_next_session(router):
    import socket
    import time

    with socket.create_server(("127.0.0.1", 0)) as probe:
        port = probe.getsockname()[1]
    forwarder = router.Forwarder("127.0.0.1", port, "nowhere")
    time.sleep(0.2)  # until its thread waits in accept()
    forwarder.close()
    socket.create_server(("127.0.0.1", port)).close()


@pytest.mark.parametrize("user, report, host, bind", [
    ("u1", REPORT, HOST, "127.0.0.5"),
    (USER, "../x", HOST, "127.0.0.5"),
    (USER, REPORT, "mongodb", "127.0.0.5"),
    (USER, REPORT, HOST, "reports-link"),
    (USER, REPORT, HOST, "0.0.0.0"),  # every address of the router, the session networks too
    (USER, REPORT, HOST, "224.0.0.1"),
])
def test_a_container_route_takes_only_what_the_launcher_makes(router, no_forward, user, report, host, bind):
    assert router.create_container_route(user, report, host, bind) is None
    assert no_forward == []


def test_container_routes_report_idle_time_and_rebind(router, no_forward, monkeypatch):
    monkeypatch.setattr(router, "_running", lambda r: 0)
    job = router.create_container_route(USER, REPORT, HOST, "127.0.0.5")["route"]
    router.create_route(OTHER, 1)  # a Roihu job: not the launcher's
    [r] = router.container_routes()
    assert (r["route"], r["user"], r["report"], r["host"], r["running"]) == (job, USER, REPORT, HOST, 0)
    assert r["forwarding"] is False  # its forwarder is not listening (faked here): the launcher retries
    assert r["idle"] >= 0
    assert router.rebind(job, "127.0.0.9")
    assert router.container_routes()[0]["bind"] == "127.0.0.9"
    assert not router.rebind("nope", "127.0.0.9")
    assert not router.rebind(job, "0.0.0.0") and router.container_routes()[0]["bind"] == "127.0.0.9"
    assert router.remove(job, USER) and router.container_routes() == []


def test_linked_machines_listen_where_the_install_says(router, monkeypatch):
    linked = {"link": {"target": 18000}, "port": 18150}
    assert router._bind(linked) == "127.0.0.1"  # 0.0.0.0, as on the Roihu relay: checked on loopback
    monkeypatch.setattr(router, "LINK_HOST", "127.0.0.7")  # a local install: the router's own name
    assert router._bind(linked) == "127.0.0.7" and router._bind({"port": 18151}) == "127.0.0.1"
    monkeypatch.setattr(router, "LINK_HOST", "localhost")
    assert router._bind(linked) == "127.0.0.1"


# Reports open in several tabs of one browser: one cookie per route.
RA, RB, CID = "a" * 24, "b" * 24, "0123456789abcdef0123456789abcdef"


@pytest.fixture
def page_server(router):
    """The router's check service; get(path, headers) -> (status, Set-Cookie values, body)."""
    import http.client
    import threading
    from http.server import ThreadingHTTPServer
    server = ThreadingHTTPServer(("127.0.0.1", 0), router.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def get(path, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port)
        conn.request("GET", path, headers=headers or {})
        res = conn.getresponse()
        return res.status, res.msg.get_all("Set-Cookie") or [], res.read().decode()

    yield get
    server.shutdown()


def two_tabs(router, monkeypatch):
    """u1 opens report RA, then RB (a later cookie); u2 has a route of their own."""
    t0 = router.time.time()
    a = router.create_route("u1", 1, {"report": RA})["route"]
    b = router.create_route("u1", 1, {"report": RB})["route"]
    other = router.create_route("u2", 1, {"report": RA})["route"]
    ta = cookie_for(router, a, "u1")
    monkeypatch.setattr(router.time, "time", lambda: t0 + 10)
    tb = cookie_for(router, b, "u1")
    jar = f"__Host-roihu_route_{a}={ta}; theme=dark; __Host-roihu_route_{b}={tb}"
    return a, b, other, ta, tb, jar


def test_each_tab_reaches_its_own_route(router, monkeypatch):
    a, b, other, ta, tb, jar = two_tabs(router, monkeypatch)
    asked = []
    monkeypatch.setattr(router, "_has_conversation", lambda r, c: asked.append(c) or (r["meta"]["report"] == RA and c == CID))
    port = {j: r["port"] for j, r in router._load(router.ROUTES, {}).items()}

    def to(uri, **headers):
        found = router.choose(jar, uri, headers.get("authorization", ""), headers.get("referer", ""))
        return found and [j for j, p in port.items() if p == found[0]["port"]][0]

    # The Reports page names its route; opening B did not take over A's tab.
    assert to(f"/r/{a}/api/conversations?limit=20") == a and to(f"/r/{b}/sockets/events/x") == b
    # OmicsBase's calls: the report in the path or in the launch ticket.
    assert to(f"/api/omicsbase/report/{RA}/status") == a and to(f"/api/omicsbase/report/{RB}/site/index.html") == b
    ticket = "h." + router.base64.urlsafe_b64encode(router.json.dumps({"project_id": RA}).encode()).decode().rstrip("=") + ".s"
    assert to("/api/omicsbase/session", authorization=f"Bearer {ticket}") == a
    # The report viewer and the page itself, by conversation: the sessions are asked once.
    assert to(f"/api/omicsbase/report/{CID}") == a and to(f"/conversations/{CID}?embedded=true") == a
    assert asked.count(CID) <= 2
    # What the report viewer loads, by the page it comes from.
    assert to("/assets/app.js", referer=f"http://reports/api/omicsbase/report/{CID}/") == a
    assert to("/api/omicsbase/editor/default", referer=f"http://reports/r/{a}/api/omicsbase/editor/") == a
    # Nothing named: the newest.
    assert to("/") == b
    # Only routes whose cookie the browser holds.
    assert to(f"/r/{other}/api/conversations") is None
    assert to("/r/0123456789abcdef/api/conversations") is None
    assert router.choose(f"__Host-roihu_route_{b}={ta}", f"/r/{a}/x") is None  # A's token under B's name
    assert router.choose("", "/") is None and router.choose(f"__Host-roihu_route_{a}=forged.x", "/") is None


def test_one_route_works_as_before_and_an_ended_one_falls_away(router, monkeypatch):
    a, b, _, ta, _, jar = two_tabs(router, monkeypatch)
    route = lambda cookie, uri: (router.choose(cookie, uri) or [None])[0]
    # A browser with one route, also with the cookie from before: everything goes there.
    assert route(f"roihu_route={ta}", "/api/conversations/count")["meta"]["report"] == RA
    assert route(f"__Host-roihu_route_{a}={ta}", f"/api/omicsbase/report/{RB}/status")["meta"]["report"] == RA
    # B is stopped: A's tab still reaches A, reloaded too.
    router.LAST_SEEN.clear()
    assert router.remove(b, "u1")
    assert route(jar, f"/r/{b}/api/conversations") is None
    assert route(jar, f"/r/{a}/api/conversations")["meta"]["report"] == RA
    assert route(jar, "/")["meta"]["report"] == RA
    assert set(router.LAST_SEEN) == {a}  # only the route used keeps its session from idling


def test_open_sets_a_cookie_per_route_and_close_clears_only_ended_ones(router, page_server, monkeypatch):
    a, b, _, ta, tb, jar = two_tabs(router, monkeypatch)
    c = router.create_route("u1", 1, {"report": "c" * 24})["route"]
    status, cookies, page = page_server(f"/roihu/open?c={router.open_link(c, 'u1').split('c=')[1]}", {"Cookie": jar})
    assert status == 200 and len(cookies) == 1 and cookies[0].startswith(f"__Host-roihu_route_{c}=")
    assert "HttpOnly" in cookies[0] and "Secure" in cookies[0]
    assert f'"omicsbase-roihu-{c}"' in page and f'"/r/{c}"' in page and "sessionStorage" in page
    assert f"omicsbase-roihu-{a}" not in page  # A's backend stays in the page's list
    assert router.remove(b, "u1")
    status, cookies, page = page_server("/roihu/close", {"Cookie": jar})
    assert status == 200 and [x.split(";")[0] for x in cookies] == [f"__Host-roihu_route_{b}="]
    assert f'"omicsbase-roihu-{b}"' in page and f"omicsbase-roihu-{a}" not in page
    status, cookies, _ = page_server(f"/roihu/open?c={router.open_link(c, 'u1').split('c=')[1]}", {"Cookie": jar})
    assert f"__Host-roihu_route_{b}=; Max-Age=0" in [x.split("; Path")[0] for x in cookies]


def test_check_takes_the_path_caddy_passes(router, monkeypatch):
    import http.client
    import threading
    from http.server import ThreadingHTTPServer
    a, b, _, _, _, jar = two_tabs(router, monkeypatch)
    routes = router._load(router.ROUTES, {})
    server = ThreadingHTTPServer(("127.0.0.1", 0), router.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def check(uri):
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port)
        conn.request("GET", "/check", headers={"Cookie": jar, "X-Forwarded-Uri": uri})
        res = conn.getresponse()
        return res.status, res.getheader("X-Roihu-Port"), res.getheader("X-Session-API-Key")

    assert check(f"/r/{a}/api/x") == (200, str(routes[a]["port"]), routes[a]["session_key"])
    assert check(f"/r/{b}/api/x") == (200, str(routes[b]["port"]), routes[b]["session_key"])
    assert check("/r/0123456789abcdef/api/x") == (401, None, None)
    server.shutdown()


def test_a_cookie_without_the_host_prefix_opens_no_route(router, monkeypatch):
    # A page elsewhere on the parent domain can set roihu_route_<route>, but not __Host-.
    a, _, _, ta, _, _ = two_tabs(router, monkeypatch)
    assert router.choose(f"roihu_route_{a}={ta}", f"/r/{a}/x") is None
    assert router.choose(f"roihu_route_{a}=junk; __Host-roihu_route_{a}={ta}", f"/r/{a}/x") is not None


def test_the_route_prefix_wins_over_the_page_it_comes_from(router, monkeypatch):
    a, b, _, _, _, jar = two_tabs(router, monkeypatch)
    assert router.choose(jar, f"/r/{a}/x", referer=f"http://reports/r/{b}/")[0]["meta"]["report"] == RA
    assert router.choose(jar, "/x", referer=f"http://reports/r/{a}/")[0]["meta"]["report"] == RA


def test_a_conversation_nobody_has_is_not_asked_about_on_every_request(router, monkeypatch):
    _, _, _, _, _, jar = two_tabs(router, monkeypatch)
    asked = []
    monkeypatch.setattr(router, "_has_conversation", lambda r, c: asked.append(c) and False)
    for _ in range(5):
        router.choose(jar, f"/api/omicsbase/report/{CID}")
    assert len(asked) == 2  # each session once
    now = router.time.time()
    monkeypatch.setattr(router.time, "time", lambda: now + router.MISS_SECONDS + 1)
    router.choose(jar, f"/api/omicsbase/report/{CID}")
    assert len(asked) == 4


def test_close_keeps_the_entry_from_before_while_its_cookie_opens_a_route(router, page_server, monkeypatch):
    a, _, _, ta, _, _ = two_tabs(router, monkeypatch)
    _, cookies, page = page_server("/roihu/close", {"Cookie": f"roihu_route={ta}"})
    assert cookies == [] and '"omicsbase-roihu"' not in page
    router.remove(a, "u1")
    _, cookies, page = page_server("/roihu/close", {"Cookie": f"roihu_route={ta}"})
    assert [x.split(";")[0] for x in cookies] == ["roihu_route="] and '"omicsbase-roihu"' in page


def test_the_router_listens_where_it_meets_the_app_and_refuses_ambiguous_names(router, monkeypatch):
    assert router._address_toward(["127.0.0.1"]) == "127.0.0.1"
    two = [(2, 1, 6, "", ("172.20.0.2", 0)), (2, 1, 6, "", ("172.21.0.2", 0))]
    monkeypatch.setattr(router.socket, "getaddrinfo", lambda *a, **k: two)
    with pytest.raises(SystemExit, match="2 addresses"):
        router._address("reports-link")


# ---- where a request comes from, and pages the agent wrote ----

APP, REPORTS = "https://omicsbase.utu.fi", "https://openhands.omicsbase.utu.fi"
SITE = f"/api/omicsbase/report/{RA}/site/"


@pytest.fixture
def check(router):
    """What Caddy asks before it passes a request on: check(uri, cookie, method, headers) ->
    (status, port, Location)."""
    import http.client
    import threading
    from http.server import ThreadingHTTPServer
    server = ThreadingHTTPServer(("127.0.0.1", 0), router.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def ask(uri, cookie="", method="GET", **headers):
        given = {k.replace("_", "-"): v for k, v in headers.items()}
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port)
        conn.request("GET", "/check", headers={"Cookie": cookie, "X-Forwarded-Uri": uri, "X-Forwarded-Method": method, **given})
        res = conn.getresponse()
        return res.status, res.getheader("X-Roihu-Port"), res.getheader("Location")

    yield ask
    server.shutdown()


def one_route(router, hours=1, **meta):
    """u1's route for report RA: its id, its port as /check gives it, and its cookie."""
    job = router.create_route("u1", hours, {"report": RA, **meta})["route"]
    port = str(router._load(router.ROUTES, {})[job]["port"])
    return job, port, f"__Host-roihu_route_{job}={cookie_for(router, job, 'u1')}"


@pytest.mark.parametrize("kind", ["job", "attached", "linked", "container"])
def test_only_pages_of_the_app_and_of_reports_reach_a_session(router, check, kind):
    job, port, cookie = one_route(router, 1 if kind == "job" else None, **({} if kind == "job" else {"kind": kind}))
    for uri in (f"/r/{job}/api/conversations", f"/r/{job}/sockets/events/{CID}", "/api/omicsbase/session"):
        for origin in (APP, REPORTS):
            assert check(uri, cookie, Origin=origin) == (200, port, None)
        for origin in ("https://other.utu.fi", "http://omicsbase.utu.fi", "https://omicsbase.utu.fi.example.org",
                       "https://omicsbase.utu.fi:8443", "null", ""):
            assert check(uri, cookie, Origin=origin) == (403, None, None)


def test_addresses_with_a_port_are_told_apart(router, check, monkeypatch):
    monkeypatch.setattr(router, "APP_URL", "http://localhost:3080")
    monkeypatch.setattr(router, "PUBLIC_URL", "https://Omics.example.org:443/")
    _, port, cookie = one_route(router)
    assert check("/", cookie, Origin="http://localhost:3080")[0] == 200
    assert check("/", cookie, Origin="https://omics.example.org")[0] == 200
    assert check("/", cookie, Origin="http://localhost:5173")[0] == 403
    assert check("/", cookie, Origin="https://omics.example.org:8443")[0] == 403


def test_a_request_without_an_origin_is_the_pages_own_or_opens_a_page(router, check):
    job, port, cookie = one_route(router)
    uri = f"/r/{job}/api/conversations/{CID}/events/search"
    passed, refused = (200, port, None), (403, None, None)
    assert check(uri, cookie) == passed  # a browser that does not say, or curl
    assert check(uri, cookie, Sec_Fetch_Site="same-origin", Sec_Fetch_Mode="cors") == passed
    assert check("/", cookie, Sec_Fetch_Site="none", Sec_Fetch_Mode="navigate", Sec_Fetch_Dest="document") == passed
    # The app's frame, and a link from anywhere.
    for site in ("same-site", "cross-site"):
        assert check(f"/conversations/{CID}", cookie, Sec_Fetch_Site=site, Sec_Fetch_Mode="navigate", Sec_Fetch_Dest="iframe") == passed
        assert check(uri, cookie, Sec_Fetch_Site=site, Sec_Fetch_Mode="no-cors", Sec_Fetch_Dest="image") == refused
        assert check(uri, cookie, Sec_Fetch_Site=site, Sec_Fetch_Mode="no-cors", Sec_Fetch_Dest="script") == refused


def opened(check, uri, cookie, dest="iframe"):
    """Where a browser that opens `uri` as a page is sent."""
    status, port, location = check(uri, cookie, Sec_Fetch_Site="same-site", Sec_Fetch_Mode="navigate", Sec_Fetch_Dest=dest)
    assert (status, port) == (302, None)
    return location


@pytest.mark.parametrize("folder", [SITE, f"/api/omicsbase/report/{RA}/file/", f"/api/conversations/{CID}/workspace/"])
@pytest.mark.parametrize("prefix", [False, True])
def test_a_page_the_agent_wrote_opens_at_an_address_its_files_load_from(router, check, folder, prefix):
    job, port, cookie = one_route(router)
    page = opened(check, (f"/r/{job}" if prefix else "") + folder + "index.html?v=2", cookie)
    assert page.startswith("/roihu/files/") and page.endswith(folder + "index.html?v=2")
    # Its scripts, fonts and frames come without a cookie and from no origin of ours.
    base = page.removesuffix("index.html?v=2")
    assert check(base + "site_libs/quarto.js", Origin="null", Sec_Fetch_Site="cross-site", Sec_Fetch_Mode="cors",
                 Sec_Fetch_Dest="script") == (200, port, None)
    assert check(base + "widget.html", Sec_Fetch_Site="cross-site", Sec_Fetch_Mode="navigate",
                 Sec_Fetch_Dest="iframe") == (200, port, None)
    # The same address again, so the browser's cache holds.
    assert opened(check, folder + "index.html?v=2", cookie) == page
    # Safari before 16.4 only says that it takes a page.
    assert check(folder + "index.html?v=2", cookie, Accept="text/html,application/xhtml+xml,*/*;q=0.8") == (302, None, page.replace(f"/r/{job}", "", 1))
    assert check(folder + "a.png", cookie, Accept="image/webp,*/*") == (200, port, None)


def test_only_pages_the_agent_wrote_move_to_that_address(router, check):
    job, port, cookie = one_route(router)
    for uri in ("/", f"/conversations/{CID}", f"/api/omicsbase/report/{RA}", f"/api/omicsbase/report/{RA}/",
                f"/api/omicsbase/report/{RA}?from=/site/", f"/r/{job}/api/omicsbase/editor/default",
                "/api/mcp/oauth/redirect?state=x"):
        assert check(uri, cookie, Sec_Fetch_Dest="document") == (200, port, None)
    # The report viewer's figures and scripts are read where they are.
    assert check(SITE + "figures/a.png", cookie, Sec_Fetch_Dest="image") == (200, port, None)
    assert check(f"/api/omicsbase/report/{RA}/file/a.R", cookie, Sec_Fetch_Dest="empty") == (200, port, None)


def test_a_files_address_reads_its_own_folder_and_nothing_else(router, check, monkeypatch):
    job, port, cookie = one_route(router)
    page = opened(check, SITE + "index.html", cookie)
    address = page.removesuffix(SITE + "index.html")
    assert check(page, method="HEAD") == (200, port, None)
    refused = (401, None, None)
    for method in ("POST", "PUT", "DELETE", "OPTIONS"):
        assert check(page, method=method) == refused
    for uri in ("/api/conversations", f"/api/omicsbase/report/{RB}/site/index.html", f"/api/omicsbase/report/{RA}/status"):
        assert check(address + uri) == refused
    # Its token is no cookie, and a cookie's token opens no files address.
    token = address.rsplit("/", 1)[1]
    assert check("/", f"__Host-roihu_route_{job}={token}") == refused
    assert check(f"/roihu/files/{cookie.split('=', 1)[1]}{SITE}index.html") == refused
    # It ends with the cookie: at sign-out, when the cookie expires, and with the session.
    router.sign_out("u1")
    assert check(page) == refused
    page = opened(check, SITE + "index.html", f"__Host-roihu_route_{job}={cookie_for(router, job, 'u1')}")
    assert check(page)[0] == 200
    now = router.time.time()
    monkeypatch.setattr(router.time, "time", lambda: now + 3601)
    assert check(page) == refused
    monkeypatch.setattr(router.time, "time", lambda: now)
    assert router.remove(job, "u1") and check(page) == refused


def test_a_files_address_opened_in_a_tab_needs_that_browsers_cookie(router, check):
    job, port, cookie = one_route(router)
    page = opened(check, SITE + "index.html?v=2", cookie, "document")
    tab = {"Sec_Fetch_Mode": "navigate", "Sec_Fetch_Dest": "document"}
    assert check(page, cookie, **tab) == (200, port, None)
    # Copied to somebody else, or kept open past a sign-out, it leads back to the plain address.
    assert check(page, **tab) == (302, None, SITE + "index.html?v=2")
    router.sign_out("u1")
    assert check(page, cookie, **tab) == (302, None, SITE + "index.html?v=2")


def test_a_page_in_use_keeps_its_session_from_idling(router, check):
    job, _, cookie = one_route(router, None, kind="container")
    page = opened(check, SITE + "index.html", cookie)
    router.LAST_SEEN.clear()
    assert check(page)[0] == 200 and set(router.LAST_SEEN) == {job}


def test_a_path_with_dots_that_a_browser_would_have_resolved_is_refused(router, check):
    job, port, cookie = one_route(router)
    for uri in (f"/r/{job}/api/conversations/{CID}/workspace/a/..%2F..%2Fx.html", f"{SITE}%2e%2E/x", "/a/../api/x", "//%2e%2e/api/x"):
        assert check(uri, cookie) == (400, None, None)
    assert check(SITE + "a..b.html", cookie) == (200, port, None)
