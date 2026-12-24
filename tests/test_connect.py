"""Pairing a machine of the user's own (deployment/roihu/connect.py)."""
import importlib.util
import io
import urllib.error
from pathlib import Path

import pytest

CONNECT = Path(__file__).resolve().parents[1] / "deployment" / "roihu" / "connect.py"


class Slept(Exception):
    """Raised in place of the first sleep, to end a wait that would not end."""


@pytest.fixture
def connect(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("connect", CONNECT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "STATE", tmp_path / "attach.json")
    monkeypatch.setattr(module.signal, "signal", lambda *_: None)

    def sleep(_):
        raise Slept

    monkeypatch.setattr(module.time, "sleep", sleep)
    return module


def answer(connect, monkeypatch, status):
    def urlopen(request, timeout=None):
        raise urllib.error.HTTPError(request.full_url, status, "", {}, io.BytesIO())

    monkeypatch.setattr(connect.urllib.request, "urlopen", urlopen)


@pytest.mark.parametrize("status, text", [(404, "unknown, used or expired"), (409, "another computer of yours is already connected")])
def test_a_code_that_cannot_work_is_reported_once_without_exiting(connect, monkeypatch, capsys, status, text):
    """Exiting would let `--restart unless-stopped` start the container into the same error."""
    answer(connect, monkeypatch, status)
    with pytest.raises(Slept):
        connect.settings("https://omicsbase.example", "ABCDE-FGHJK", "lab-pc")
    out = capsys.readouterr().out
    assert out.startswith("OmicsBase Reports: ") and text in out
    assert "docker rm -f omicsbase-reports" in out
    assert not connect.STATE.exists()


def test_an_error_that_may_pass_exits_so_the_container_tries_again(connect, monkeypatch):
    answer(connect, monkeypatch, 502)
    with pytest.raises(SystemExit) as stopped:
        connect.settings("https://omicsbase.example", "ABCDE-FGHJK", "lab-pc")
    assert "answered 502" in str(stopped.value)

    def unreachable(request, timeout=None):
        raise urllib.error.URLError("no route")

    monkeypatch.setattr(connect.urllib.request, "urlopen", unreachable)
    with pytest.raises(SystemExit) as stopped:
        connect.settings("https://omicsbase.example", "ABCDE-FGHJK", "lab-pc")
    assert "could not reach https://omicsbase.example" in str(stopped.value)


class Started(Exception):
    """Raised in place of exec, which would replace the test process with the agent."""


@pytest.mark.parametrize("status", [0, 1])
def test_the_home_gets_the_image_plugins_before_the_agent_starts(connect, monkeypatch, capsys, status):
    """Own-computer starts skip reports.sbatch, so they run report_home.sh themselves; the
    agent starts even when the step fails."""
    steps = []

    def run(argv, **kw):
        steps.append(argv)
        return connect.subprocess.CompletedProcess(argv, status)

    def execvpe(path, argv, env):
        steps.append(argv)
        raise Started

    monkeypatch.setattr(connect.subprocess, "run", run)
    monkeypatch.setattr(connect.os, "execvpe", execvpe)
    with pytest.raises(Started):
        connect.start_agent("job-key", 4000)
    assert steps == [[connect.REPORT_HOME, str(Path.home()), "/home/openhands"], [connect.ENTRYPOINT]]
    assert ("could not be brought up to date" in capsys.readouterr().out) == bool(status)


@pytest.mark.parametrize("given, expected", [
    (None, "omicsbase.example.org,reports.example.org"), ("lab.example.org", "lab.example.org")])
def test_the_page_server_answers_to_the_addresses_browsers_use(connect, monkeypatch, given, expected):
    """It refuses a host name it was not given, so a paired computer would answer no browser."""
    if given:
        monkeypatch.setenv("OH_ALLOWED_HOSTS", given)
    else:
        monkeypatch.delenv("OH_ALLOWED_HOSTS", raising=False)
    connect.STATE.write_text(connect.json.dumps({
        "app": "https://omicsbase.example.org", "code": None, "sessionKey": "key", "relayFingerprint": "fp",
        "relayUrl": "https://Reports.example.org:8443", "relayRemote": "R:127.0.0.1:18100", "relayAuth": "job-1:pw"}))
    started = {}

    def execvpe(path, argv, env):
        started.update(env)
        raise Started

    monkeypatch.setattr(connect.sys, "argv", ["omicsbase-reports", "https://omicsbase.example.org/"])
    monkeypatch.setattr(connect.subprocess, "Popen", lambda *a, **kw: None)
    monkeypatch.setattr(connect.subprocess, "run", lambda argv, **kw: connect.subprocess.CompletedProcess(argv, 0))
    monkeypatch.setattr(connect.os, "execvpe", execvpe)
    with pytest.raises(Started):
        connect.main()
    assert started["OH_ALLOWED_HOSTS"] == expected
