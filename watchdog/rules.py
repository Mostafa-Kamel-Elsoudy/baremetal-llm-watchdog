"""Turn a host snapshot and probe results into alerts."""

from typing import List

from .alerter import Alert
from .hardware import HostSnapshot
from .llm_probe import ProbeResult


def evaluate(snapshot: HostSnapshot, probes: List[ProbeResult], th: dict) -> List[Alert]:
    alerts: List[Alert] = []

    if snapshot.load_per_core > th["load_per_core"]:
        alerts.append(Alert("host.load", "warning", "High CPU load",
                            f"load1={snapshot.load1:.2f} cores={snapshot.cpu_count} "
                            f"per_core={snapshot.load_per_core:.2f} limit={th['load_per_core']}"))

    if snapshot.mem_used_pct > th["mem_used_pct"]:
        alerts.append(Alert("host.memory", "critical", "High memory use",
                            f"used={snapshot.mem_used_pct:.1f}% limit={th['mem_used_pct']}% "
                            f"available_kib={snapshot.mem_available_kib}"))

    for path, disk in snapshot.disks.items():
        if disk["used_pct"] > th["disk_used_pct"]:
            alerts.append(Alert(f"host.disk:{path}", "warning", f"Disk nearly full: {path}",
                                f"used={disk['used_pct']}% limit={th['disk_used_pct']}%"))

    for zone in snapshot.thermal:
        if zone.temp_c >= th["host_temp_c"]:
            alerts.append(Alert(f"host.thermal:{zone.zone}", "critical", f"Host temperature high: {zone.type}",
                                f"{zone.zone} {zone.temp_c:.1f}C limit={th['host_temp_c']}C"))

    for gpu in snapshot.gpus:
        if gpu.temp_c > th["gpu_temp_c"]:
            alerts.append(Alert(f"gpu.temp:{gpu.index}", "critical", f"GPU {gpu.index} thermal throttle risk",
                                f"{gpu.name} {gpu.temp_c:.0f}C limit={th['gpu_temp_c']}C util={gpu.util_pct:.0f}%"))
        if gpu.mem_pct > th["gpu_mem_pct"]:
            alerts.append(Alert(f"gpu.vram:{gpu.index}", "warning", f"GPU {gpu.index} VRAM nearly full",
                                f"{gpu.name} {gpu.mem_used_mib:.0f}/{gpu.mem_total_mib:.0f} MiB "
                                f"({gpu.mem_pct:.1f}%) limit={th['gpu_mem_pct']}%"))

    if snapshot.gpu_mode == "error":
        alerts.append(Alert("gpu.query", "warning", "nvidia-smi failed",
                            "nvidia-smi is installed but returned an error or timed out"))

    for probe in probes:
        if not probe.ok:
            alerts.append(Alert(f"llm.down:{probe.name}", "critical", f"LLM endpoint failing: {probe.name}",
                                f"kind={probe.kind} symptom={probe.symptom} detail={probe.detail}"))
        elif probe.latency_ms is not None and probe.latency_ms > th["llm_latency_ms"]:
            alerts.append(Alert(f"llm.slow:{probe.name}", "warning", f"LLM endpoint slow: {probe.name}",
                                f"kind={probe.kind} latency_ms={probe.latency_ms:.0f} "
                                f"limit={th['llm_latency_ms']}"))
    return alerts
