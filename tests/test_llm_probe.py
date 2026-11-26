import requests

from watchdog import llm_probe


class Resp:
    def __init__(self, status=200, body=None, text=""):
        self.status_code = status
        self._body = body if body is not None else {}
        self.text = text

    def json(self):
        return self._body


class Session:
    """Scripted session: maps (method, path-suffix) to a response or exception."""

    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def _handle(self, method, url, **kw):
        self.calls.append((method, url, kw))
        for (m, suffix), result in self.routes.items():
            if m == method and url.endswith(suffix):
                if isinstance(result, Exception):
                    raise result
                return result
        raise AssertionError(f"unexpected {method} {url}")

    def get(self, url, **kw):
        return self._handle("GET", url, **kw)

    def post(self, url, **kw):
        return self._handle("POST", url, **kw)


def test_ollama_ok_uses_tags_then_generate():
    s = Session({("GET", "/api/tags"): Resp(), ("POST", "/api/generate"): Resp(body={"response": "p"})})
    r = llm_probe.probe_ollama("o", "http://h:11434/", "llama3.2:1b", session=s)
    assert r.ok and r.latency_ms is not None
    assert [c[0] + c[1] for c in s.calls] == ["GEThttp://h:11434/api/tags", "POSThttp://h:11434/api/generate"]
    assert s.calls[1][2]["json"]["options"] == {"num_predict": 1}


def test_ollama_generate_timeout():
    s = Session({("GET", "/api/tags"): Resp(), ("POST", "/api/generate"): requests.Timeout("slow")})
    r = llm_probe.probe_ollama("o", "http://h", "m", session=s)
    assert not r.ok and r.symptom == "timeout"


def test_ollama_connection_refused():
    s = Session({("GET", "/api/tags"): requests.ConnectionError("refused")})
    r = llm_probe.probe_ollama("o", "http://h", "m", session=s)
    assert not r.ok and r.symptom == "connection_failed"


def test_ollama_oom_symptom_from_500_body():
    s = Session({("GET", "/api/tags"): Resp(),
                 ("POST", "/api/generate"): Resp(500, text="CUDA error: out of memory")})
    r = llm_probe.probe_ollama("o", "http://h", "m", session=s)
    assert not r.ok and r.symptom == "oom"


def test_vllm_ok_picks_first_served_model():
    s = Session({("GET", "/v1/models"): Resp(body={"data": [{"id": "qwen2.5-7b"}]}),
                 ("POST", "/v1/completions"): Resp(body={"choices": []})})
    r = llm_probe.probe_vllm("v", "http://h:8000", api_key="k", session=s)
    assert r.ok
    assert s.calls[1][2]["json"]["model"] == "qwen2.5-7b"
    assert s.calls[1][2]["json"]["max_tokens"] == 1
    assert s.calls[0][2]["headers"] == {"Authorization": "Bearer k"}


def test_vllm_timeout_and_503():
    s = Session({("GET", "/v1/models"): Resp(body={"data": [{"id": "m"}]}),
                 ("POST", "/v1/completions"): requests.Timeout("t")})
    assert llm_probe.probe_vllm("v", "http://h", session=s).symptom == "timeout"
    s2 = Session({("GET", "/v1/models"): Resp(503, text="engine dead")})
    assert llm_probe.probe_vllm("v", "http://h", session=s2).symptom == "unavailable"


def test_vllm_no_models_and_bad_json():
    s = Session({("GET", "/v1/models"): Resp(body={"data": []})})
    assert llm_probe.probe_vllm("v", "http://h", session=s).symptom == "no_models"


def test_run_probe_rejects_unknown_kind():
    r = llm_probe.run_probe({"name": "x", "kind": "tgi", "url": "http://h"})
    assert not r.ok and r.symptom == "bad_config"
