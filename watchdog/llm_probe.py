"""Availability and latency probes for local Ollama and vLLM servers."""

import time
from dataclasses import dataclass
from typing import Optional

import requests

OOM_MARKERS = ("out of memory", "cuda error", "oom", "cannot allocate memory")


@dataclass
class ProbeResult:
    name: str
    kind: str
    ok: bool
    latency_ms: Optional[float] = None
    symptom: Optional[str] = None
    detail: str = ""

    def as_dict(self) -> dict:
        return {
            "name": self.name,
            "kind": self.kind,
            "ok": self.ok,
            "latency_ms": None if self.latency_ms is None else round(self.latency_ms, 1),
            "symptom": self.symptom,
            "detail": self.detail,
        }


def _classify_response(resp) -> Optional[str]:
    """Return a symptom string for a bad HTTP response, or None if it is fine."""
    if resp.status_code < 400:
        return None
    body = ""
    try:
        body = resp.text[:500].lower()
    except Exception:
        pass
    if any(marker in body for marker in OOM_MARKERS):
        return "oom"
    if resp.status_code == 503:
        return "unavailable"
    return f"http_{resp.status_code}"


def _timed(call):
    start = time.monotonic()
    resp = call()
    return resp, (time.monotonic() - start) * 1000.0


def _failure(name, kind, exc, latency_ms=None) -> ProbeResult:
    if isinstance(exc, requests.Timeout):
        symptom = "timeout"
    elif isinstance(exc, requests.ConnectionError):
        symptom = "connection_failed"
    else:
        symptom = "error"
    return ProbeResult(name, kind, False, latency_ms, symptom, str(exc)[:200])


def probe_ollama(name, base_url, model, timeout=10.0, session=None) -> ProbeResult:
    http = session or requests
    base = base_url.rstrip("/")
    try:
        resp, ms = _timed(lambda: http.get(f"{base}/api/tags", timeout=timeout))
        symptom = _classify_response(resp)
        if symptom:
            return ProbeResult(name, "ollama", False, ms, symptom, "GET /api/tags")
        payload = {"model": model, "prompt": "ping", "stream": False, "options": {"num_predict": 1}}
        resp, gen_ms = _timed(lambda: http.post(f"{base}/api/generate", json=payload, timeout=timeout))
    except requests.RequestException as exc:
        return _failure(name, "ollama", exc)
    symptom = _classify_response(resp)
    if symptom:
        return ProbeResult(name, "ollama", False, gen_ms, symptom, "POST /api/generate")
    return ProbeResult(name, "ollama", True, gen_ms, None, "generate ok")


def probe_vllm(name, base_url, model=None, timeout=10.0, api_key=None, session=None) -> ProbeResult:
    http = session or requests
    base = base_url.rstrip("/")
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    try:
        resp, ms = _timed(lambda: http.get(f"{base}/v1/models", headers=headers, timeout=timeout))
        symptom = _classify_response(resp)
        if symptom:
            return ProbeResult(name, "vllm", False, ms, symptom, "GET /v1/models")
        served = model
        if not served:
            data = resp.json().get("data", [])
            if not data:
                return ProbeResult(name, "vllm", False, ms, "no_models", "GET /v1/models returned no models")
            served = data[0]["id"]
        payload = {"model": served, "prompt": "ping", "max_tokens": 1}
        resp, gen_ms = _timed(
            lambda: http.post(f"{base}/v1/completions", json=payload, headers=headers, timeout=timeout)
        )
    except requests.RequestException as exc:
        return _failure(name, "vllm", exc)
    except (ValueError, KeyError, TypeError) as exc:
        return ProbeResult(name, "vllm", False, None, "bad_response", str(exc)[:200])
    symptom = _classify_response(resp)
    if symptom:
        return ProbeResult(name, "vllm", False, gen_ms, symptom, "POST /v1/completions")
    return ProbeResult(name, "vllm", True, gen_ms, None, "completion ok")


def run_probe(spec: dict, default_timeout: float = 10.0, session=None) -> ProbeResult:
    kind = spec.get("kind")
    timeout = float(spec.get("timeout_s", default_timeout))
    if kind == "ollama":
        return probe_ollama(spec["name"], spec["url"], spec["model"], timeout, session)
    if kind == "vllm":
        return probe_vllm(spec["name"], spec["url"], spec.get("model"), timeout,
                          spec.get("api_key"), session)
    return ProbeResult(spec.get("name", "unknown"), str(kind), False, None, "bad_config",
                       "kind must be ollama or vllm")
