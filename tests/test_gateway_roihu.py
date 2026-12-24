"""The OmicsBase gateway in a user's own Reports job on Roihu (OMICSBASE_GATEWAY_MODE=roihu)."""
import importlib
import sys
from pathlib import Path

import jwt
import pytest
from fastapi.testclient import TestClient

GATEWAY_PARENT = Path(__file__).resolve().parents[1] / "docker" / "openhands"
REPORT = "0123456789abcdef01234567"
OTHER = "fedcba9876543210fedcba98"


def _gateway(tmp_path, monkeypatch):
    monkeypatch.setenv("OMICSBASE_GATEWAY_MODE", "roihu")
    monkeypatch.setenv("PROJECTS_ROOT", str(tmp_path))
    monkeypatch.setenv("LOCAL_BACKEND_API_KEY", "job-key")
    monkeypatch.delenv("OMICSBASE_AUTH_SECRET", raising=False)
    monkeypatch.syspath_prepend(str(GATEWAY_PARENT))
    for name in [m for m in sys.modules if m == "gateway" or m.startswith("gateway.")]:
        del sys.modules[name]
    app = importlib.import_module("gateway.app").app
    return TestClient(app)


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.delenv("DOMAIN_CLIENT", raising=False)  # a Roihu job
    return _gateway(tmp_path, monkeypatch)


KEY = {"X-Session-API-Key": "job-key"}


def test_requests_without_the_session_key_are_refused(client):
    assert client.post(f"/api/omicsbase/projects/{REPORT}/render").status_code == 401
    assert client.get("/api/omicsbase/editor/default/tree", headers={"X-Session-API-Key": "other"}).status_code == 401
    assert client.get("/api/omicsbase/health").status_code == 200


def test_session_reads_the_report_from_an_unsigned_ticket(client):
    ticket = jwt.encode({"sub": "u1", "project_id": REPORT}, "any-secret", algorithm="HS256")
    res = client.post("/api/omicsbase/session", json={"ticket": ticket}, headers=KEY)
    assert res.status_code == 200
    assert res.json()["project_id"] == REPORT


def test_expired_ticket_is_refused(client):
    ticket = jwt.encode({"sub": "u1", "project_id": REPORT, "exp": 1}, "any-secret", algorithm="HS256")
    assert client.post("/api/omicsbase/session", json={"ticket": ticket}, headers=KEY).status_code == 403


def test_report_status_comes_from_the_report_folder(client, tmp_path):
    (tmp_path / REPORT / "_site").mkdir(parents=True)
    (tmp_path / REPORT / "_site" / "index.html").write_text("<html>")
    res = client.get(f"/api/omicsbase/report/{REPORT}/status", headers=KEY)
    assert res.status_code == 200
    assert res.json()["has_site"] is True


def test_report_ids_are_checked(client):
    assert client.post("/api/omicsbase/projects/..%2Fetc/render", headers=KEY).status_code in (400, 404)
    assert client.post("/api/omicsbase/projects/notanid/render", headers=KEY).status_code == 400


def test_editor_opens_the_most_recent_report(client, tmp_path):
    (tmp_path / REPORT).mkdir()
    (tmp_path / REPORT / "analysis.R").write_text("1")
    tree = client.get("/api/omicsbase/editor/default/tree", headers=KEY)
    assert tree.status_code == 200
    assert "analysis.R" in tree.text


def test_an_unknown_report_id_is_not_found_rather_than_another_report(client, tmp_path):
    (tmp_path / OTHER / "_site").mkdir(parents=True)
    (tmp_path / OTHER / "_site" / "index.html").write_text("<html>")
    (tmp_path / OTHER / "analysis.R").write_text("1")
    assert client.get(f"/api/omicsbase/editor/{REPORT}/tree", headers=KEY).status_code == 404
    assert client.get(f"/api/omicsbase/editor/{REPORT}/file", params={"path": "analysis.R"}, headers=KEY).status_code == 404
    res = client.post(f"/api/omicsbase/editor/{REPORT}/file", params={"path": "analysis.R"}, json={"content": "2"}, headers=KEY)
    assert res.status_code == 404
    assert (tmp_path / OTHER / "analysis.R").read_text() == "1"
    assert client.get(f"/api/omicsbase/report/{REPORT}/status", headers=KEY).status_code == 404
    assert client.get(f"/api/omicsbase/report/{REPORT}/site/index.html", headers=KEY).status_code == 404


def test_a_session_for_one_report_serves_no_other(client, tmp_path, monkeypatch):
    import gateway.core
    monkeypatch.setattr(gateway.core, "SESSION_REPORT", REPORT)
    (tmp_path / REPORT).mkdir()
    (tmp_path / OTHER).mkdir()
    assert client.get(f"/api/omicsbase/editor/{REPORT}/tree", headers=KEY).status_code == 200
    assert client.get(f"/api/omicsbase/editor/{OTHER}/tree", headers=KEY).status_code == 409
    assert client.get(f"/api/omicsbase/report/{OTHER}/status", headers=KEY).status_code == 409


def test_the_default_editor_of_a_report_session_opens_that_report(client, tmp_path, monkeypatch):
    import gateway.core
    monkeypatch.setattr(gateway.core, "SESSION_REPORT", REPORT)
    (tmp_path / REPORT).mkdir()
    (tmp_path / REPORT / "analysis.R").write_text("1")
    (tmp_path / OTHER).mkdir()
    (tmp_path / OTHER / "other.R").write_text("1")  # modified last
    tree = client.get("/api/omicsbase/editor/default/tree", headers=KEY)
    assert tree.status_code == 200
    assert "analysis.R" in tree.text and "other.R" not in tree.text
    client.post("/api/omicsbase/editor/default/file", params={"path": "notes.R"}, json={"content": "x"}, headers=KEY)
    assert (tmp_path / REPORT / "notes.R").exists() and not (tmp_path / OTHER / "notes.R").exists()


def test_agent_hears_of_csc_modules_only_when_the_job_binds_them(client, monkeypatch):
    from gateway.sessions import build_omicsbase_system_prompt as prompt

    monkeypatch.delenv("OMICSBASE_CSC_MODULES", raising=False)
    assert "module load" not in prompt(REPORT, "/projects", "openhands")
    assert "No command-line tools" in prompt(REPORT, "/projects", "openhands")
    monkeypatch.setenv("OMICSBASE_CSC_MODULES", "1")
    assert "module load bio-apps/v202603" in prompt(REPORT, "/projects", "openhands")
    assert "/dataset/project_2020345" in prompt(REPORT, "/projects", "openhands")


def _site(tmp_path):
    site = tmp_path / REPORT / "_site"
    (site / "site_libs" / "quarto").mkdir(parents=True)
    (site / "index.html").write_text("<html>")
    (site / "search.json").write_text("[]")
    (site / "site_libs" / "quarto" / "quarto.js").write_text("1")
    (site / "table.csv").write_text("a,b\n1,2\n")
    (site / "linked.html").symlink_to("/etc/hostname")
    return site


def test_publish_lists_the_rendered_site_with_data_files_marked(client, tmp_path):
    assert client.get(f"/api/omicsbase/report/{REPORT}/publish-files", headers=KEY).status_code == 404
    _site(tmp_path)
    res = client.get(f"/api/omicsbase/report/{REPORT}/publish-files", headers=KEY)
    assert res.status_code == 200
    kinds = {f["path"]: f["kind"] for f in res.json()["files"]}
    assert kinds == {"index.html": "web", "search.json": "web", "site_libs/quarto/quarto.js": "web",
                     "table.csv": "data"}


def test_publish_archive_leaves_out_the_files_the_author_unticked(client, tmp_path):
    import io
    import zipfile

    _site(tmp_path)
    url = f"/api/omicsbase/report/{REPORT}/archive"
    assert client.post(url, json={"exclude": []}).status_code == 401
    res = client.post(url, json={"exclude": ["table.csv"]}, headers=KEY)
    assert res.status_code == 200
    names = sorted(zipfile.ZipFile(io.BytesIO(res.content)).namelist())
    assert names == ["index.html", "search.json", "site_libs/quarto/quarto.js"]


def test_a_session_container_answers_only_the_app_cross_origin(tmp_path, monkeypatch):
    """A server install's launcher gives its sessions the app's address (reports_launcher.py);
    a Roihu job, without it, keeps answering any origin behind its session key."""
    monkeypatch.setenv("DOMAIN_CLIENT", "https://omics.example.org")
    client = _gateway(tmp_path, monkeypatch)
    preflight = {"Access-Control-Request-Method": "POST"}
    ok = client.options("/api/omicsbase/session", headers={"Origin": "https://omics.example.org", **preflight})
    assert ok.headers.get("access-control-allow-origin") == "https://omics.example.org"
    other = client.options("/api/omicsbase/session", headers={"Origin": "https://evil.utu.fi", **preflight})
    assert "access-control-allow-origin" not in other.headers


def test_a_report_page_gets_a_stand_in_for_the_storage_a_browser_refuses_it(client, tmp_path):
    """Its pages open with no address of their own, where reading localStorage is an error."""
    site = tmp_path / REPORT / "_site"
    site.mkdir(parents=True)
    page = b'<!doctype html><html><head lang="en"><title>t\xe4\xff</title></head><body><header>x</header></body></html>'
    (site / "index.html").write_bytes(page)
    (site / "bare.htm").write_text("<p>no head</p>")
    (site / "short.html").write_text("<!DOCTYPE html><title>t</title><p>x</p>")
    (site / "quarto.js").write_text("'<head>'")
    get = lambda path: client.get(f"/api/omicsbase/report/{REPORT}/{path}", headers=KEY)
    res = get("site/index.html")
    assert res.headers["content-type"] == "text/html; charset=utf-8"
    top, rest = res.content.split(b"</script>")
    assert top.startswith(b'<!doctype html><html><head lang="en"><script>') and b"localStorage" in top
    assert rest == page.split(b'<head lang="en">')[1]
    assert get("file/bare.htm").text.endswith("</script><p>no head</p>")
    # A script before the doctype would switch the browser to its old layout rules.
    assert get("file/short.html").text.startswith("<!DOCTYPE html><script>")
    assert get("site/quarto.js").text == "'<head>'"
    assert (site / "index.html").read_bytes() == page  # publishing adds its own
