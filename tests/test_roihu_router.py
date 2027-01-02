"""Routing cookies for Reports on Roihu (deployment/roihu/roihu_router.py)."""
import glob
import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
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


# ---- add-ons and their events ----

SECOND = "d" * 24


def wait_for(condition, seconds=10):
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "it did not happen in time"
        time.sleep(0.01)


@pytest.fixture
def events(router):
    """An add-on's sink; events() gives what it got, [(event, fields without the time)]."""
    got = []
    router.SINKS.append(lambda event, fields: got.append((event, fields)))

    def so_far():
        wait_for(lambda: not router.QUEUES)
        assert all(abs(time.time() - fields["time"]) < 60 for _, fields in got)
        return [(event, {k: v for k, v in fields.items() if k != "time"}) for event, fields in got]
    return so_far


@pytest.fixture
def admin(router, monkeypatch):
    """The private interface: admin(method, path, body, secret) -> (status, answer)."""
    import http.client
    from http.server import ThreadingHTTPServer
    monkeypatch.setenv("ROIHU_ROUTER_ADMIN_SECRET", "the-admin-secret")
    server = ThreadingHTTPServer(("127.0.0.1", 0), router.AdminHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def ask(method, path, body=None, secret="the-admin-secret"):
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port)
        conn.request(method, path, json.dumps(body or {}), {"Authorization": f"Bearer {secret}"})
        res = conn.getresponse()
        data = res.read()
        return res.status, json.loads(data) if data else None

    yield ask
    server.shutdown()


def container(router, report=REPORT, bind="127.0.0.1"):
    """USER's container session for the report: its route and cookie."""
    job = router.create_container_route(USER, report, HOST, bind)["route"]
    return job, f"__Host-roihu_route_{job}={cookie_for(router, job, USER)}"


def test_events_follow_a_session_and_hold_no_token_key_code_or_query(router, no_forward, check, admin, events):
    _, made = admin("POST", "/containers", {"user": USER, "report": RA, "host": HOST, "bind": "127.0.0.5"})
    job = made["route"]
    code = admin("POST", f"/routes/{job}/link", {"user": USER})[1]["url"].split("c=")[1]
    cookie_token = router.use_open_code(code)
    cookie = f"__Host-roihu_route_{job}={cookie_token}"
    asked = "session_api_key=key-in-query"
    page = opened(check, f"/r/{job}{SITE}a%20page.html?{asked}", cookie)
    files_token = page.split("/")[3]
    ticket = {"Authorization": "Bearer launch-ticket"}
    for uri, method, headers in (
        (page, "GET", {}),
        (f"/r/{job}/api/file/upload?{asked}&path=%2Fprojects%2Fmy%20data.csv", "POST", {}),
        (f"/r/{job}/sockets/events/{CID}?{asked}", "GET", {}),
        ("/api/omicsbase/session?ticket=launch-ticket", "POST", ticket),
        (f"/r/{job}", "GET", {}),
        # The token where no page of ours puts it.
        (f"/roihu/files/{files_token}/conversations?{asked}", "GET", {}),
        (f"/roihu%2Ffiles%2F{files_token}/x", "GET", {}),
        (f"//roihu//files/{files_token}/x", "GET", {}),
        (f"/r/{job}/roihu/files/{files_token}/x", "GET", {}),
    ):
        assert check(uri, cookie, method, **headers)[0] == 200, uri
    assert admin("POST", f"/containers/{job}/ending", {"reason": "stopped"})[0] == 204
    assert admin("DELETE", f"/routes/{job}?user={USER}&reason=stopped")[0] == 204
    about = {"route": job, "user": USER, "report": RA, "kind": "container"}

    def request(method, path, file=None):
        return "request", {**about, "method": method, "path": path, "file": file}
    got = events()
    assert 0 <= got[-1][1].pop("seconds") < 60
    assert got == [
        ("session.created", about),
        request("GET", SITE + "a page.html"),
        request("POST", "/api/file/upload", "/projects/my data.csv"),
        request("GET", f"/sockets/events/{CID}"),
        request("POST", "/api/omicsbase/session"),
        request("GET", "/"),
        request("GET", "/conversations"),
        request("GET", "/x"), request("GET", "/x"), request("GET", "/x"),
        ("session.ending", {**about, "reason": "stopped"}),
        ("session.ended", {**about, "reason": "stopped"}),
    ]
    written = json.dumps(got)
    for secret in (made["session_key"], made["relay_auth"].split(":")[1], code, cookie_token, files_token,
                   router._secret().decode(), "the-admin-secret", "key-in-query", "launch-ticket", "session_api_key"):
        assert secret not in written


def test_only_requests_that_go_on_to_a_session_are_events(router, check, events):
    job, _, cookie = one_route(router)
    for status, uri, given, method, headers in (
        (401, f"/r/{job}/api/x", "", "POST", {}),
        (401, "/r/0123456789abcdef/api/x", cookie, "POST", {}),
        (403, f"/r/{job}/api/x", cookie, "POST", {"Origin": "https://other.utu.fi"}),
        (400, f"/r/{job}/api/..%2Fx", cookie, "POST", {}),
        (302, SITE + "index.html", cookie, "GET", {"Sec_Fetch_Dest": "iframe"}),
        (200, f"/r/{job}/api/x", cookie, "OPTIONS", {}),
    ):
        assert check(uri, given, method, **headers)[0] == status
    assert events() == []
    assert check(f"/r/{job}/api/x", cookie, "DELETE")[0] == 200
    assert events() == [("request", {"route": job, "user": "u1", "report": RA, "kind": "job", "method": "DELETE",
                                     "path": "/api/x", "file": None})]


def test_an_add_on_that_fails_changes_nothing_for_the_browser_or_for_other_add_ons(router, check, monkeypatch, capsys):
    got = []

    def broken(event, fields):
        fields.clear()
        raise SystemExit("full disk") if got else RuntimeError("full disk")
    router.SINKS.extend([broken, lambda event, fields: got.append(fields["path"])])
    job, port, cookie = one_route(router)
    for path in ("/api/a", "/api/b", "/api/c"):
        assert check(f"/r/{job}{path}", cookie) == (200, port, None)
    wait_for(lambda: not router.QUEUES)
    assert got == ["/api/a", "/api/b", "/api/c"]
    assert capsys.readouterr().err.count("full disk") == 3


def test_a_slow_add_on_holds_up_neither_requests_nor_other_sessions(router, no_forward, check, monkeypatch, capsys):
    monkeypatch.setattr(router, "QUEUE_MAX", 2)
    go_on, busy, got = threading.Event(), threading.Event(), []

    def slow(event, fields):
        if fields["route"] == stuck:
            busy.set()
            go_on.wait(30)
        got.append((fields["route"], fields.get("path", event)))
    (stuck, cookie), (other, other_cookie) = container(router), container(router, SECOND)
    router.SINKS.append(slow)
    try:
        assert check(f"/r/{stuck}/0", cookie)[0] == 200
        assert busy.wait(10)
        for n in range(1, 5):  # two find a place, two do not
            assert check(f"/r/{stuck}/{n}", cookie)[0] == 200
        assert router.remove(stuck, USER)
        assert check(f"/r/{other}/x", other_cookie)[0] == 200
        wait_for(lambda: got == [(other, "/x")])  # while the first session's are still waiting
    finally:
        go_on.set()
    wait_for(lambda: not router.QUEUES)
    assert got[1:] == [(stuck, "/0"), (stuck, "/1"), (stuck, "/2"), (stuck, "session.ended")]
    wait_for(lambda: f"route {stuck}: 2 requests were left out" in capsys.readouterr().err)


def test_a_session_that_is_to_end_waits_for_the_add_ons_but_not_for_long(router, no_forward, admin, monkeypatch):
    read = []

    def reader(event, fields):
        if event == "session.ending":
            time.sleep(0.3)
            read.append(router.containers())
    router.SINKS.append(reader)
    job, _ = container(router)
    assert admin("POST", f"/containers/{job}/ending", {"reason": "idle"})[0] == 204
    [[session]] = read  # before the answer, with the session still there
    assert session == {"route": job, "user": USER, "report": REPORT, "startedAt": session["startedAt"]}
    assert abs(time.time() - session["startedAt"]) < 60
    never = threading.Event()
    monkeypatch.setattr(router, "SINKS", [lambda event, fields: never.wait(30)])
    monkeypatch.setattr(router, "ENDING_SECONDS", 0.2)
    started = time.monotonic()
    assert admin("POST", f"/containers/{job}/ending", {"reason": "idle"})[0] == 204
    assert time.monotonic() - started < 5
    never.set()


def test_only_the_launcher_ends_a_session_and_only_a_container_session(router, no_forward, admin, events):
    job, _ = container(router)
    at_csc = router.create_route(USER, 1, {"report": SECOND})["route"]
    assert admin("POST", f"/containers/{job}/ending", {"reason": "idle"}, secret="wrong")[0] == 401
    assert admin("POST", f"/containers/{at_csc}/ending", {"reason": "idle"})[0] == 404
    assert admin("POST", "/containers/0123456789abcdef/ending", {"reason": "idle"})[0] == 404
    assert admin("DELETE", f"/routes/{job}?user={OTHER}&reason=stopped")[0] == 404
    assert admin("DELETE", f"/routes/{at_csc}?user={USER}&reason=stopped")[0] == 204
    assert [event for event, _ in events()] == ["session.created"]


@pytest.mark.parametrize("announced, given, reason", [
    (None, "&reason=ended", "ended"), (None, "&reason=failed", "failed"), (None, "", "ended"),
    ("idle", "&reason=idle", "idle"),
    ("stopped", "&reason=ended", "stopped"),  # the launcher's round found the stopped container gone
])
def test_the_end_of_a_session_has_its_reason_and_length(router, no_forward, admin, events, monkeypatch,
                                                        announced, given, reason):
    job, _ = container(router)
    now = time.time()
    monkeypatch.setattr(router.time, "time", lambda: now + 50)
    if announced:
        assert admin("POST", f"/containers/{job}/ending", {"reason": announced})[0] == 204
    assert admin("DELETE", f"/routes/{job}?user={USER}{given}")[0] == 204
    event, fields = events()[-1]
    assert (event, fields["reason"]) == ("session.ended", reason) and 50 <= fields["seconds"] <= 52
    assert router.ENDING == {}


def test_without_add_ons_nothing_is_queued_or_waited_for(router, no_forward, check, admin, monkeypatch):
    monkeypatch.setattr(router, "_pass_on", lambda job: None)  # what is queued stays
    job, cookie = container(router)
    assert check(f"/r/{job}/api/x?path=a", cookie)[0] == 200
    started = time.monotonic()
    assert admin("POST", f"/containers/{job}/ending", {"reason": "stopped"})[0] == 204
    assert time.monotonic() - started < 2
    assert admin("DELETE", f"/routes/{job}?user={USER}&reason=stopped")[0] == 204
    assert router.QUEUES == {}


class Installed:
    """An installed add-on: an entry point, which loads to an object with register(ctx)."""

    def __init__(self, name, register=None, load=None):
        self.name = name
        self.register = register
        self.load = load or (lambda: self)


def installed(router, monkeypatch, *addons):
    def points(group):
        assert group == "omicsbase.reports-link"
        return list(addons)
    monkeypatch.setattr(router, "entry_points", points)


def test_add_ons_register_in_the_order_of_their_names_and_a_broken_one_is_left_out(router, monkeypatch, capsys):
    registered = []

    def missing():
        raise ImportError("No module named 'gone'")

    def gives_up(ctx):
        sys.exit("no settings")
    sink = lambda event, fields: None
    installed(router, monkeypatch,
              Installed("z", lambda ctx: (registered.append(ctx), ctx.add_event_sink(sink))),
              Installed("b", gives_up), Installed("a", load=missing),
              Installed("m", lambda ctx: registered.append("m")))
    router.load_addons()
    assert router.LOADED.wait(10)
    assert registered[0] == "m" and router.SINKS == [sink]
    ctx = registered[1]
    assert set(vars(ctx)) == {"add_event_sink", "containers", "session_get", "state_dir"}
    assert ctx.state_dir == router.STATE and ctx.containers() == []
    err = capsys.readouterr().err
    assert "add-on a did not load" in err and "gone" in err and "add-on b did not load" in err


def test_add_ons_can_be_turned_off(router, monkeypatch):
    monkeypatch.setenv("OMICSBASE_ADDONS_DISABLED", "1")
    monkeypatch.setattr(router, "entry_points", lambda group: pytest.fail("they are off"))
    router.load_addons()
    assert router.LOADED.is_set() and router.SINKS == []


def test_a_python_that_cannot_list_add_ons_serves_without_them(router, check, monkeypatch, capsys):
    def old():  # entry_points takes no group before Python 3.10
        return {}
    monkeypatch.setattr(router, "entry_points", old)
    router.load_addons()
    assert router.LOADED.wait(10) and "could not be listed" in capsys.readouterr().err
    job, port, cookie = one_route(router)
    assert check(f"/r/{job}/api/x", cookie) == (200, port, None) and router.QUEUES == {}


def test_browsers_do_not_wait_for_an_add_on_that_loads_and_it_misses_nothing(router, check, monkeypatch):
    ready, got = threading.Event(), []

    def slow(ctx):
        ready.wait(30)
        ctx.add_event_sink(lambda event, fields: got.append(fields["path"]))
    installed(router, monkeypatch, Installed("slow", slow))
    router.load_addons()
    job, port, cookie = one_route(router)
    try:
        for path in ("/api/a", "/api/b"):
            assert check(f"/r/{job}{path}", cookie) == (200, port, None)
        assert got == []
    finally:
        ready.set()
    wait_for(lambda: not router.QUEUES)
    assert got == ["/api/a", "/api/b"]


def test_an_add_on_reads_a_container_session_with_its_key_and_up_to_a_size(router, no_forward, gateway):
    port, seen = gateway
    job, _ = container(router)
    on_port(router, job, port)
    router.LAST_SEEN.clear()
    body = b'{"files": [], "rendered_at": 1}'
    assert router.session_get(job, "/api/conversations/search?limit=100", len(body)) == (200, body)
    with pytest.raises(ValueError, match="larger"):
        router.session_get(job, "/api/conversations/search", len(body) - 1)
    key = router._load(router.ROUTES, {})[job]["session_key"]
    assert [(r["method"], r["path"], r["key"]) for r in seen] == [
        ("GET", "/api/conversations/search?limit=100", key), ("GET", "/api/conversations/search", key)]
    assert router.LAST_SEEN == {}  # the session still goes idle
    at_csc = router.create_route(USER, 1, {"report": SECOND})["route"]
    on_port(router, at_csc, port)
    assert router.session_get(at_csc, "/", 10) is None and router.session_get("0123456789abcdef", "/", 10) is None
    assert len(seen) == 2


@pytest.mark.parametrize("sent, then", [
    (b"HTTP/1.1 200 OK\r\nX-", b"a"),  # slow in its headers, then in its body
    (b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\n", b"a"),
    (b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n", b"a"),
    (b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n", b"1\r\na\r\n"),
    (b"", b""),  # never a word
    (b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\n[1, 2", None),  # closes half-way
    (b"nonsense\r\n", None),
])
def test_a_session_that_does_not_answer_whole_and_in_time_is_given_up(router, no_forward, sent, then):
    over = threading.Event()

    def session(server):
        conn, _ = server.accept()
        with conn:
            try:
                conn.recv(1 << 16)
                conn.sendall(sent)
                while then is not None and not over.wait(0.05):
                    conn.sendall(then)
            except OSError:
                pass
    with socket.create_server(("127.0.0.1", 0)) as server:
        threading.Thread(target=session, args=(server,), daemon=True).start()
        job, _ = container(router)
        on_port(router, job, server.getsockname()[1])
        started = time.monotonic()
        try:
            with pytest.raises(OSError):
                router.session_get(job, "/api/x", 1 << 20, seconds=0.5)
            assert time.monotonic() - started < 5
        finally:
            over.set()


# On omicsbase.utu.fi the router is one copied file, run by the server's own Python.
PYTHONS = [sys.executable, *sorted(glob.glob(f"{os.environ.get('RUNNER_TOOL_CACHE', '/nowhere')}/Python/3.1?.*/x64/bin/python3"))]


@pytest.mark.parametrize("python", PYTHONS)
def test_the_router_serves_as_one_file_without_any_package(tmp_path, python):
    import http.client
    shutil.copy(ROUTER, tmp_path / "copied.py")
    env = {"ROIHU_ROUTER_STATE": str(tmp_path), "ROIHU_ROUTER_HOST": "127.0.0.1", "ROIHU_ROUTER_ADMIN_HOST": "127.0.0.1"}

    def ask(port, method, path, body=None, **headers):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        conn.request(method, path, body and json.dumps(body), headers)
        res = conn.getresponse()
        return res.status, dict(res.getheaders()), res.read()

    def listening():
        assert served.poll() is None, served.communicate()
        try:
            return ask(18095, "GET", "/check")[0] == 401
        except OSError:
            return False
    # -I and -S: no folder of packages on its path, only the standard library.
    served = subprocess.Popen([python, "-I", "-S", str(tmp_path / "copied.py"), "serve"], env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        wait_for(listening, 30)
        secret = {"Authorization": f"Bearer {(tmp_path / 'admin-secret').read_text()}"}
        status, _, route = ask(18096, "POST", "/routes", {"user": "u1", "hours": 1, "meta": {"report": RA}}, **secret)
        job = json.loads(route)["route"]
        link = json.loads(ask(18096, "POST", f"/routes/{job}/link", {"user": "u1"}, **secret)[2])["url"]
        cookie = ask(18095, "GET", "/roihu/open?" + link.split("?")[1])[1]["Set-Cookie"].split(";")[0]
        status, headers, _ = ask(18095, "GET", "/check", Cookie=cookie, **{"X-Forwarded-Uri": f"/r/{job}/api/x",
                                                                          "X-Forwarded-Method": "POST"})
        assert status == 200 and headers["X-Session-API-Key"] == json.loads(route)["session_key"]
        assert ask(18096, "DELETE", f"/routes/{job}?user=u1", **secret)[0] == 204
    finally:
        served.terminate()
        out, err = served.communicate(timeout=10)
    assert (out, err) == ("", "")
