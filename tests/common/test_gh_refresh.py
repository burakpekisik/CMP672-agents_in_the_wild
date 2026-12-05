import subprocess

import pytest

from agents_in_the_wild.common import gh


class _Proc:
    def __init__(self, stdout):
        self.stdout = stdout


def _client(monkeypatch, outputs):
    calls = iter(outputs)
    monkeypatch.setattr(gh.subprocess, "run", lambda *a, **k: _Proc(next(calls)))
    monkeypatch.setattr(gh.time, "sleep", lambda s: None)
    c = gh.RestClient.__new__(gh.RestClient)
    c.reserve, c.log, c.remaining, c.reset = 500, lambda m: None, 0, 0.0
    return c


def test_refresh_retries_on_non_json(monkeypatch):
    ok = '{"resources": {"core": {"remaining": 4321, "reset": 1800000000}}}'
    c = _client(monkeypatch, ["", "<html>502</html>", ok])
    c.refresh()
    assert (c.remaining, c.reset) == (4321, 1800000000.0)


def test_refresh_gives_up_after_retries(monkeypatch):
    c = _client(monkeypatch, [""] * 3)
    with pytest.raises(gh.GhError):
        c.refresh(retries=3)


def test_refresh_retries_on_timeout(monkeypatch):
    ok = '{"resources": {"core": {"remaining": 1, "reset": 2}}}'
    seq = iter([subprocess.TimeoutExpired("gh", 60), ok])

    def run(*a, **k):
        v = next(seq)
        if isinstance(v, Exception):
            raise v
        return _Proc(v)

    monkeypatch.setattr(gh.subprocess, "run", run)
    monkeypatch.setattr(gh.time, "sleep", lambda s: None)
    c = gh.RestClient.__new__(gh.RestClient)
    c.reserve, c.log = 500, lambda m: None
    c.refresh()
    assert c.remaining == 1
