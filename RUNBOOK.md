# Runbook

Service: `baremetal-llm-watchdog`. Config: `/etc/llm-watchdog/config.yaml`. Secrets: `/etc/default/llm-watchdog`. Alerts also land in syslog as JSON with the `llm-watchdog:` prefix.

## Triage

```bash
systemctl status baremetal-llm-watchdog --no-pager
journalctl -u baremetal-llm-watchdog --since '30 min ago' --no-pager
grep 'llm-watchdog:' /var/log/syslog | tail -20
sudo -u llm-watchdog /opt/baremetal-llm-watchdog/venv/bin/python -m watchdog --config /etc/llm-watchdog/config.yaml --once
```

`--once` prints the live snapshot and the alerts that would fire. Use it to confirm a fix without waiting for the next cycle.

## No Slack messages

1. `grep -c SLACK_WEBHOOK_URL /etc/default/llm-watchdog` and make sure the line is not commented. The service logs a warning at start if the variable is empty.
2. Alerts are deduplicated. A still-firing alert repeats only every `cooldown_s`. Check syslog for the `fire` record.
3. `slack_post_failed` in syslog means the POST failed. Test the webhook from the host with `curl -s -X POST -H 'Content-type: application/json' --data '{"text":"test"}' "$SLACK_WEBHOOK_URL"`.

## GPU thermal throttling (gpu.temp)

The alert fires above 83 C, in the range where NVIDIA GPUs begin to reduce clocks.

```bash
nvidia-smi --query-gpu=index,temperature.gpu,utilization.gpu,power.draw,clocks.sm,clocks.max.sm --format=csv
nvidia-smi -q -d PERFORMANCE | grep -A12 'Clocks Event Reasons'
sensors 2>/dev/null | head -30
ipmitool sdr type Fan 2>/dev/null
```

- `Clocks Event Reasons` showing `HW Thermal Slowdown` or `SW Thermal Slowdown` as Active confirms throttling. `clocks.sm` well below `clocks.max.sm` under load shows the cost.
- Check fans and airflow first (fan RPM, blocked filters, rack temperature), then dust and the chassis.
- Reduce load now: lower the server's concurrent requests (vLLM `--max-num-seqs`, Ollama `OLLAMA_NUM_PARALLEL`), or move traffic to another node.
- If a power cap is acceptable, `sudo nvidia-smi -i <index> -pl <watts>` lowers heat at some cost to throughput. It resets on reboot.
- The alert resolves after two clean cycles below 83 C.

## Hung or failing LLM endpoint (llm.down)

The symptom in the alert detail points to the cause.

| Symptom | Meaning | First action |
| --- | --- | --- |
| `connection_failed` | Nothing is listening | `systemctl status ollama` or the vLLM unit/container; `ss -ltnp | grep -E '11434|8000'` |
| `timeout` | Port open, request not answered | Worker hung or stuck loading a model |
| `oom` | Error body mentions out of memory | Check VRAM and host RAM, below |
| `unavailable` | HTTP 503 | vLLM engine dead or model loading |
| `http_NNN` | Other error status | Read the service log |

```bash
journalctl -u ollama --since '15 min ago' --no-pager | tail -50
docker logs --since 15m vllm 2>&1 | tail -50
curl -s -m 5 http://127.0.0.1:11434/api/tags
curl -s -m 5 http://127.0.0.1:8000/v1/models
nvidia-smi --query-compute-apps=pid,process_name,used_memory --format=csv
```

Restart a hung worker:

```bash
sudo systemctl restart ollama
# vLLM under systemd:
sudo systemctl restart vllm
# vLLM in Docker:
docker restart vllm
```

After a restart a large model can take minutes to load, so probes may time out until then. Confirm with `--once`. If a restart does not clear it, check for a leftover process still holding VRAM (`nvidia-smi` compute apps list) and stop it before starting again.

## VRAM pressure and fragmentation (gpu.vram)

The alert fires above 92 percent VRAM used.

```bash
nvidia-smi --query-gpu=index,memory.used,memory.total --format=csv
nvidia-smi --query-compute-apps=pid,process_name,used_memory --format=csv
ollama ps
```

- More than one model resident is the common cause on Ollama. `ollama ps` lists loaded models. Unload with `ollama stop <model>`, or lower `OLLAMA_KEEP_ALIVE` and `OLLAMA_MAX_LOADED_MODELS`.
- vLLM reserves a fixed share of VRAM at start (`--gpu-memory-utilization`). Steady high usage is expected there. If new requests fail with out-of-memory errors, lower `--gpu-memory-utilization`, `--max-model-len` or `--max-num-seqs` and restart.
- VRAM that stays high after the serving process is gone, or fails to fit a model that fit before, points to a leftover process or fragmentation. List compute apps, stop the stale PID, and restart the server so it allocates a fresh contiguous pool. If the GPU is idle and still shows used memory, `sudo nvidia-smi --gpu-reset -i <index>` works only with no processes attached; otherwise reboot.

## Host alerts

- `host.load`: `uptime`, `ps -eo pid,pcpu,pmem,comm --sort=-pcpu | head`.
- `host.memory`: `free -h`, `ps -eo pid,pmem,rss,comm --sort=-rss | head`. Check for a model server loaded twice.
- `host.disk:<path>`: `df -h <path>`, `sudo du -xh <path> --max-depth=2 | sort -h | tail`. Model caches under `/var/lib/ollama` and `~/.cache/huggingface` are the usual cause.
- `host.thermal:<zone>`: `cat /sys/class/thermal/<zone>/type`, then the airflow checks above.
- `gpu.query`: run `nvidia-smi` by hand. A driver/kernel mismatch after an update needs a reboot or driver reinstall.

## Changing thresholds

Edit `/etc/llm-watchdog/config.yaml`, then `sudo systemctl restart baremetal-llm-watchdog`. The service does not reload on its own.
