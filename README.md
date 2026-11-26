# baremetal-llm-watchdog

Lightweight Linux systemd daemon in Python/Bash for bare-metal CPU/RAM/disk, host/GPU thermal monitoring, and local LLM (Ollama/vLLM) inference health probing with Slack webhook alerting.

Requires Python 3.10+, `pyyaml` and `requests`. Targets Ubuntu 22.04/24.04 (systemd, rsyslog, `/dev/log`). The test suite runs on any Linux host with Python 3.10+.

## What it does

Each cycle (default 30 s) the daemon:

1. Reads `/proc/loadavg`, `/proc/meminfo`, disk usage for configured paths, and `/sys/class/thermal/thermal_zone*/temp`.
2. Runs `nvidia-smi --query-gpu=index,name,temperature.gpu,utilization.gpu,memory.used,memory.total --format=csv,noheader,nounits`. If `nvidia-smi` is not on `PATH` it runs in host-only mode and does not alert on it. If it is installed but fails or times out, it raises a `gpu.query` warning.
3. Probes each configured endpoint and records HTTP availability, latency in ms, and symptoms (`timeout`, `connection_failed`, `oom`, `unavailable`, `http_NNN`).
   - Ollama: `GET /api/tags`, then `POST /api/generate` with `num_predict: 1`.
   - vLLM (OpenAI-compatible): `GET /v1/models`, then `POST /v1/completions` with `max_tokens: 1`. Uses the first served model unless `model` is set. An optional `api_key` is sent as a Bearer token.
4. Evaluates thresholds and passes alerts through a dedup and cooldown state machine.
5. Sends Slack Block Kit messages (if `SLACK_WEBHOOK_URL` is set) and emits one structured JSON line per event to syslog (facility `local3`) for rsyslog forwarding.

## Layout

```
watchdog/hardware.py     /proc, sysfs, nvidia-smi readers
watchdog/llm_probe.py    Ollama and vLLM probes
watchdog/rules.py        thresholds -> alerts
watchdog/alerter.py      dedup/cooldown, Slack payloads, syslog JSON
watchdog/config.py       YAML loading and validation
watchdog/daemon.py       --once and the SIGTERM/SIGINT-aware loop
config.example.yaml
systemd/baremetal-llm-watchdog.service
scripts/install.sh
tests/
RUNBOOK.md
```

## Install

```bash
sudo apt install -y python3-venv
sudo scripts/install.sh            # use --no-start to review config first
sudoedit /etc/llm-watchdog/config.yaml     # set probes
sudoedit /etc/default/llm-watchdog         # SLACK_WEBHOOK_URL=https://hooks.slack.com/services/...
sudo systemctl restart baremetal-llm-watchdog
journalctl -u baremetal-llm-watchdog -f
```

The unit runs as the `llm-watchdog` user with `MemoryMax=128M`, `Restart=always` and `EnvironmentFile=-/etc/default/llm-watchdog`. `PrivateDevices` is not set so `nvidia-smi` can reach `/dev/nvidia*`.

## Verify with --once

`--once` runs one cycle, prints JSON, sends nothing to Slack or syslog, and exits 0 when nothing is firing or 1 when any alert is firing. Exit code 2 is a config error.

```bash
python3 -m watchdog --config /etc/llm-watchdog/config.yaml --once
```

Output from a 1-core VM with no GPU and `probes: []` (so `gpu_mode` is `absent`):

```json
{
  "alerts": [],
  "host": "lab-node",
  "probes": [],
  "snapshot": {
    "cpu_count": 1,
    "disks": {
      "/": {
        "total_bytes": 541125697536,
        "used_bytes": 8313044992,
        "used_pct": 1.5
      }
    },
    "gpu_mode": "absent",
    "gpus": [],
    "load": [
      0.07,
      0.04,
      0.0
    ],
    "load_per_core": 0.07,
    "mem_available_kib": 1767572,
    "mem_total_kib": 2041292,
    "mem_used_pct": 13.4,
    "thermal": []
  }
}
```

## Thresholds

| Key | Default | Alert fires when | Severity |
| --- | --- | --- | --- |
| `load_per_core` | 1.5 | load1 / CPU count is above | warning |
| `mem_used_pct` | 90 | (MemTotal - MemAvailable) / MemTotal is above | critical |
| `disk_used_pct` | 90 | used share of any `disk_paths` entry is above | warning |
| `host_temp_c` | 85 | any thermal zone is at or above | critical |
| `gpu_temp_c` | 83 | GPU temperature is above | critical |
| `gpu_mem_pct` | 92 | VRAM used / total is above | warning |
| `llm_latency_ms` | 5000 | a successful probe took longer than | warning |
| probe failure | n/a | any probe step fails or times out | critical |

Alert keys are stable (`gpu.temp:0`, `llm.down:ollama-local`, `host.disk:/`). `cooldown_s` (900) limits how often a still-firing alert repeats. A severity increase fires immediately. An alert resolves after `clear_after` (2) consecutive clean cycles, which stops flapping.

## Tests

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
python -m pytest -q
python -m py_compile watchdog/*.py
bash -n scripts/install.sh
```

The suite fakes `/proc`, `/sys/class/thermal` and `nvidia-smi` (normal, above 83 C, above 92 percent VRAM, missing, failing), scripts the Ollama and vLLM HTTP responses including timeouts and OOM bodies, and covers cooldowns, resolve behavior, Slack failures and SIGTERM/SIGINT shutdown.

## Limits

- Probes send a one-token request. This confirms the server can run inference, but not output quality or throughput under load.
- Thermal readings come from sysfs. Servers that expose temperatures only through IPMI need an exporter that writes thermal zones or a new reader.
- Slack delivery is best effort. A failed post is logged to syslog and not retried.
