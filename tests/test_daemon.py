import json
import os
import signal
import subprocess
import sys
import time

import pytest

from watchdog import daemon
from watchdog.config import load_config
from watchdog.hardware import HostSnapshot

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def write_cfg(tmp_path, text):
    p = tmp_path / "config.yaml"
    p.write_text(text)
    return str(p)


def test_example_config_loads():
    cfg = load_config(os.path.join(ROOT, "config.example.yaml"))
    assert cfg["thresholds"]["gpu_temp_c"] == 83 and cfg["thresholds"]["gpu_mem_pct"] == 92
    assert {p["kind"] for p in cfg["probes"]} == {"ollama", "vllm"}


def test_config_validation(tmp_path):
    with pytest.raises(ValueError):
        load_config(write_cfg(tmp_path, "interval_s: 1\n"))
    with pytest.raises(ValueError):
        load_config(write_cfg(tmp_path, "probes:\n  - {name: a, kind: tgi, url: http://x}\n"))
    with pytest.raises(ValueError):
        load_config(write_cfg(tmp_path, "probes:\n  - {name: a, kind: ollama, url: http://x}\n"))


def fake_snapshot(*a, **k):
    return HostSnapshot(0.1, 0.1, 0.1, 4, 1000, 900, {})


def test_run_cycle_without_probes_is_quiet(tmp_path):
    cfg = load_config(write_cfg(tmp_path, "probes: []\n"))
    _, probes, alerts, events = daemon.run_cycle(cfg, collect_fn=fake_snapshot)
    assert probes == [] and alerts == [] and events == []


def test_once_exit_codes(tmp_path, capsys, monkeypatch):
    path = write_cfg(tmp_path, "probes: []\n")
    monkeypatch.setattr(daemon, "collect", fake_snapshot)
    monkeypatch.setattr(daemon, "run_cycle",
                        lambda cfg, alerter=None, **k: (fake_snapshot(), [], [], []))
    assert daemon.main(["--config", path, "--once"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["alerts"] == [] and out["snapshot"]["gpu_mode"] == "absent"
    assert daemon.main(["--config", str(tmp_path / "missing.yaml"), "--once"]) == 2


def test_daemon_exits_cleanly_on_sigterm(tmp_path):
    path = write_cfg(tmp_path, "interval_s: 5\nsyslog: {address: /nonexistent}\nprobes: []\n")
    proc = subprocess.Popen([sys.executable, "-m", "watchdog", "--config", path], cwd=ROOT,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    time.sleep(1.5)
    assert proc.poll() is None
    proc.send_signal(signal.SIGTERM)
    _, err = proc.communicate(timeout=10)
    assert proc.returncode == 0
    assert "shutting down" in err and "stopped" in err


def test_daemon_exits_cleanly_on_sigint(tmp_path):
    path = write_cfg(tmp_path, "interval_s: 5\nsyslog: {address: /nonexistent}\nprobes: []\n")
    proc = subprocess.Popen([sys.executable, "-m", "watchdog", "--config", path], cwd=ROOT,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    time.sleep(1.5)
    proc.send_signal(signal.SIGINT)
    proc.communicate(timeout=10)
    assert proc.returncode == 0


def test_once_returns_1_when_probe_fails(tmp_path, capsys):
    path = write_cfg(tmp_path, "probes:\n  - {name: dead, kind: vllm, url: 'http://127.0.0.1:9', timeout_s: 1}\n")
    assert daemon.main(["--config", path, "--once"]) == 1
    out = json.loads(capsys.readouterr().out)
    assert [a["key"] for a in out["alerts"]] == ["llm.down:dead"]
