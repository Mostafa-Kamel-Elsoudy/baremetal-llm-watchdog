from watchdog.hardware import GpuReading, HostSnapshot, ThermalReading
from watchdog.llm_probe import ProbeResult
from watchdog.config import DEFAULTS
from watchdog.rules import evaluate

TH = DEFAULTS["thresholds"]


def snap(**kw):
    base = dict(load1=0.5, load5=0.5, load15=0.5, cpu_count=8, mem_total_kib=1000, mem_available_kib=800,
                disks={"/": {"total_bytes": 1, "used_bytes": 0, "used_pct": 10.0}})
    base.update(kw)
    return HostSnapshot(**base)


def keys(alerts):
    return {a.key for a in alerts}


def test_healthy_host_has_no_alerts():
    assert evaluate(snap(), [], TH) == []


def test_gpu_thermal_threshold_is_above_83():
    hot = GpuReading(0, "RTX", 84, 90, 1000, 24000)
    edge = GpuReading(1, "RTX", 83, 90, 1000, 24000)
    assert keys(evaluate(snap(gpus=[hot, edge], gpu_mode="nvidia"), [], TH)) == {"gpu.temp:0"}


def test_vram_threshold_is_above_92_percent():
    full = GpuReading(0, "A100", 60, 90, 37000, 40000)   # 92.5
    ok = GpuReading(1, "A100", 60, 90, 36800, 40000)     # 92.0
    assert keys(evaluate(snap(gpus=[full, ok], gpu_mode="nvidia"), [], TH)) == {"gpu.vram:0"}


def test_host_thermal_load_memory_disk():
    s = snap(load1=20, mem_available_kib=50,
             disks={"/": {"total_bytes": 1, "used_bytes": 1, "used_pct": 95.0}},
             thermal=[ThermalReading("thermal_zone0", "acpitz", 90.0)])
    assert keys(evaluate(s, [], TH)) == {"host.load", "host.memory", "host.disk:/", "host.thermal:thermal_zone0"}


def test_nvidia_smi_error_alerts_but_absent_does_not():
    assert keys(evaluate(snap(gpu_mode="error"), [], TH)) == {"gpu.query"}
    assert evaluate(snap(gpu_mode="absent"), [], TH) == []


def test_probe_failure_and_latency():
    down = ProbeResult("o", "ollama", False, None, "timeout", "x")
    slow = ProbeResult("v", "vllm", True, 9000.0)
    fast = ProbeResult("w", "vllm", True, 120.0)
    assert keys(evaluate(snap(), [down, slow, fast], TH)) == {"llm.down:o", "llm.slow:v"}
