"""Configuration loading and thresholds."""

import copy

import yaml

DEFAULTS = {
    "interval_s": 30,
    "host": None,
    "disk_paths": ["/"],
    "cooldown_s": 900,
    "clear_after": 2,
    "thresholds": {
        "load_per_core": 1.5,
        "mem_used_pct": 90,
        "disk_used_pct": 90,
        "host_temp_c": 85,
        "gpu_temp_c": 83,
        "gpu_mem_pct": 92,
        "llm_latency_ms": 5000,
    },
    "slack": {"webhook_env": "SLACK_WEBHOOK_URL"},
    "syslog": {"address": "/dev/log", "facility": "local3"},
    "probes": [],
}


def _merge(base, override):
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def load_config(path):
    with open(path) as fh:
        raw = yaml.safe_load(fh) or {}
    if not isinstance(raw, dict):
        raise ValueError("config root must be a mapping")
    cfg = _merge(DEFAULTS, raw)
    if cfg["interval_s"] < 5:
        raise ValueError("interval_s must be at least 5")
    for probe in cfg["probes"]:
        if probe.get("kind") not in ("ollama", "vllm"):
            raise ValueError(f"probe {probe.get('name')!r}: kind must be ollama or vllm")
        for need in ("name", "url"):
            if need not in probe:
                raise ValueError(f"probe missing {need!r}")
        if probe["kind"] == "ollama" and "model" not in probe:
            raise ValueError(f"probe {probe['name']!r}: ollama probes need a model")
    return cfg
