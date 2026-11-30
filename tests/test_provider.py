import io
import json
import subprocess
import time
import urllib.error
from types import SimpleNamespace

import pytest

from codefoundry import transport
from codefoundry.io import Blocked, dump, read
from codefoundry.models import Plan
from codefoundry.provider import Compatible, FixtureAdapter, Session


def test_compatible_request_and_cache_integrity(config, scripted, tmp_path, monkeypatch):
    config.provider.kind = "openai-compatible"
    config.provider.endpoint = "https://provider.invalid/v1"
    config.provider.model = "unit-model"
    config.provider.output_limit_field = "max_tokens"
    monkeypatch.setenv(config.provider.credential_env, "unit-key-keep-private")
    def response(args, **kw):
        data = json.loads(kw["input"])
        assert data["url"] == "https://provider.invalid/v1/chat/completions"
        assert set(data["body"]) == {"model", "messages", "max_tokens"}
        assert data["body"]["max_tokens"] == config.provider.output_tokens
        assert kw["env"]["CF_REQUEST_KEY"] == "unit-key-keep-private"
        assert config.provider.credential_env not in kw["env"]
        return subprocess.CompletedProcess(args, 0, json.dumps(FixtureAdapter(scripted).complete("plan", [], 1)).encode(), b"")
    monkeypatch.setattr(subprocess, "run", response)
    s = Session(tmp_path, config, time.time()+10, Compatible(config))
    s.ask("plan", "spec", {}, Plan)
    cf, = (tmp_path / "responses").glob("*.json")
    data = read(cf)
    data["candidates"][0]["title"] = "Changed after review"
    dump(cf, data)
    with pytest.raises(Blocked, match="provenance"):
        s.ask("plan", "spec", {}, Plan)


def test_worker_hides_provider_error_body(monkeypatch, capsys):
    secret = "placeholder-auth-secret"
    monkeypatch.setenv("CF_REQUEST_KEY", secret)
    req = {"url": "https://provider.invalid/v1/chat/completions", "body": {"model": "unit"}, "timeout": 1}
    monkeypatch.setattr(transport.sys, "stdin", SimpleNamespace(buffer=io.BytesIO(json.dumps(req).encode())))
    def fail(request, timeout):
        assert request.headers["Authorization"] == "Bearer " + secret
        assert json.loads(request.data)["model"] == "unit"
        raise urllib.error.HTTPError(req["url"], 401, secret, {}, None)
    monkeypatch.setattr(transport.urllib.request, "build_opener", lambda *args: SimpleNamespace(open=fail))
    assert transport.main() == 1
    output = capsys.readouterr().err
    assert secret not in output and "HTTP 401" in output


def test_model_echo_of_key_never_reaches_artifacts(tmp_path, config, scripted, monkeypatch):
    secret = "placeholder-value-not-for-logs"
    monkeypatch.setenv(config.provider.credential_env, secret)
    scripted["plan"]["candidates"][0]["behavior"] = secret
    s = Session(tmp_path, config, time.time()+10, FixtureAdapter(scripted))
    with pytest.raises(Blocked, match="credential"):
        s.ask("plan", "spec", {}, Plan)
    assert all(secret not in p.read_text() for p in tmp_path.rglob("*.json"))


@pytest.mark.parametrize("bad", [None, [], {"usage": [1]}, {"choices": [{"message": {"content": 12}}]}])
def test_malformed_envelope_retries_within_budget(tmp_path, config, scripted, bad):
    sequence = iter([bad, FixtureAdapter(scripted).complete("plan", [], 1)])
    adapter = SimpleNamespace(complete=lambda *args: next(sequence))
    session = Session(tmp_path, config, time.time()+10, adapter)
    assert session.ask("plan", "test schema", {}, Plan).candidates
    assert [e["state"] for e in read(tmp_path / "usage.json")] == ["invalid", "complete"]


def test_missing_successful_response_does_not_trigger_another_call(tmp_path, config, scripted):
    s = Session(tmp_path, config, time.time()+10, FixtureAdapter(scripted))
    s.ask("plan", "fixture", {}, Plan)
    next((tmp_path / "responses").glob("*.json")).unlink()
    with pytest.raises(Blocked, match="completed response"):
        Session(tmp_path, config, time.time()+10, FixtureAdapter({})).ask("plan", "fixture", {}, Plan)
    assert len(read(tmp_path / "usage.json")) == 1


def test_incomplete_usage_overrun_freezes_new_requests(tmp_path, config, scripted):
    config.limits.input_price, config.limits.output_price = 1., 2.
    response = FixtureAdapter(scripted).complete("plan", [], 1)
    response["usage"] = {"total_tokens": 9_000_000}
    session = Session(tmp_path, config, time.time()+10, SimpleNamespace(complete=lambda *args: response))
    with pytest.raises(Blocked, match="exceeded"):
        session.ask("plan", "fixture", {}, Plan)
    event, = read(tmp_path / "usage.json")
    assert event["overrun"] and event["charged_tokens"] == 9_000_000
    assert event["reported_usage"] == {"total_tokens": 9_000_000} and event["reserved_or_estimated_usd"] == 18.
    with pytest.raises(Blocked, match="previous call"):
        session.ask("plan", "another request", {}, Plan)


def test_compatible_transport_uses_repo_context(tmp_path, scripted, config, tiny, monkeypatch):
    """Real HTTP and worker process against a loopback-only, unbilled test responder."""
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from codefoundry.models import plan_schema

    observed = []
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            observed.append((self.path, body["model"], body["max_completion_tokens"]))
            payload = json.loads(body["messages"][1]["content"].split("\n", 1)[1])
            symbol = payload["public_api"]["src/click/__init__.py"][-1]
            candidates = [{**c, "title": f"Fixture {symbol} proposal {i}"} for i, c in enumerate(scripted["plan"]["candidates"])]
            envelope = {"id": "loopback-fixture", "choices": [{"message": {"content": json.dumps({"candidates": candidates})}}]}
            data = json.dumps(envelope).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    monkeypatch.setenv(config.provider.credential_env, "local-fixture-only")
    repo, first = tiny
    with (repo.path / "src/click/__init__.py").open("a", encoding="utf-8") as f:
        f.write("\ndef distinct_api():\n    pass\n")
    repo.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qam", "Second fixture revision")
    second = repo.inspect("HEAD", "HEAD", True)
    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        config.provider.kind = "openai-compatible"
        config.provider.endpoint = f"http://127.0.0.1:{server.server_port}/v1"
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            session = Session(tmp_path, config, time.time()+30, Compatible(config))
            config.limits.calls = 0
            with pytest.raises(Blocked, match="limit"):
                session.ask("plan", "Plan", first, plan_schema(2))
            assert not observed
            config.limits.calls = 2
            outputs = [session.ask("plan", "Plan", info, plan_schema(2)) for info in (first, second, first)]
        finally:
            server.shutdown()
            thread.join()
    assert [output.candidates[0].title for output in outputs] == [
        "Fixture render proposal 0", "Fixture distinct_api proposal 0", "Fixture render proposal 0"]
    assert observed == [("/v1/chat/completions", config.provider.model, config.provider.output_tokens)] * 2
