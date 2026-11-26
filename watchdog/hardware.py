"""Host and GPU readings. Every reader takes its root path or runner so tests can fake the host."""

import glob
import os
import shutil
import subprocess
from dataclasses import dataclass, field
from typing import Callable, List, Optional

NVIDIA_QUERY = "index,name,temperature.gpu,utilization.gpu,memory.used,memory.total"


@dataclass
class GpuReading:
    index: int
    name: str
    temp_c: float
    util_pct: float
    mem_used_mib: float
    mem_total_mib: float

    @property
    def mem_pct(self) -> float:
        return 100.0 * self.mem_used_mib / self.mem_total_mib if self.mem_total_mib else 0.0


@dataclass
class ThermalReading:
    zone: str
    type: str
    temp_c: float


@dataclass
class HostSnapshot:
    load1: float
    load5: float
    load15: float
    cpu_count: int
    mem_total_kib: int
    mem_available_kib: int
    disks: dict
    thermal: List[ThermalReading] = field(default_factory=list)
    gpus: List[GpuReading] = field(default_factory=list)
    gpu_mode: str = "absent"

    @property
    def load_per_core(self) -> float:
        return self.load1 / self.cpu_count if self.cpu_count else self.load1

    @property
    def mem_used_pct(self) -> float:
        if not self.mem_total_kib:
            return 0.0
        return 100.0 * (self.mem_total_kib - self.mem_available_kib) / self.mem_total_kib

    @property
    def max_host_temp_c(self) -> Optional[float]:
        return max((t.temp_c for t in self.thermal), default=None)

    def as_dict(self) -> dict:
        return {
            "load": [self.load1, self.load5, self.load15],
            "cpu_count": self.cpu_count,
            "load_per_core": round(self.load_per_core, 2),
            "mem_used_pct": round(self.mem_used_pct, 1),
            "mem_total_kib": self.mem_total_kib,
            "mem_available_kib": self.mem_available_kib,
            "disks": self.disks,
            "thermal": [{"zone": t.zone, "type": t.type, "temp_c": t.temp_c} for t in self.thermal],
            "gpu_mode": self.gpu_mode,
            "gpus": [
                {
                    "index": g.index,
                    "name": g.name,
                    "temp_c": g.temp_c,
                    "util_pct": g.util_pct,
                    "mem_used_mib": g.mem_used_mib,
                    "mem_total_mib": g.mem_total_mib,
                    "mem_pct": round(g.mem_pct, 1),
                }
                for g in self.gpus
            ],
        }


def read_loadavg(proc: str = "/proc"):
    with open(os.path.join(proc, "loadavg")) as fh:
        parts = fh.read().split()
    return float(parts[0]), float(parts[1]), float(parts[2])


def read_meminfo(proc: str = "/proc"):
    """Return (MemTotal, MemAvailable) in KiB."""
    values = {}
    with open(os.path.join(proc, "meminfo")) as fh:
        for line in fh:
            key, _, rest = line.partition(":")
            fields = rest.split()
            if fields:
                values[key] = int(fields[0])
    total = values.get("MemTotal", 0)
    available = values.get("MemAvailable", values.get("MemFree", 0))
    return total, available


def read_disk(path: str) -> dict:
    usage = shutil.disk_usage(path)
    pct = 100.0 * usage.used / usage.total if usage.total else 0.0
    return {"total_bytes": usage.total, "used_bytes": usage.used, "used_pct": round(pct, 1)}


def read_thermal(sys_root: str = "/sys") -> List[ThermalReading]:
    readings = []
    pattern = os.path.join(sys_root, "class", "thermal", "thermal_zone*", "temp")
    for temp_file in sorted(glob.glob(pattern)):
        zone_dir = os.path.dirname(temp_file)
        try:
            with open(temp_file) as fh:
                raw = int(fh.read().strip())
        except (OSError, ValueError):
            continue
        try:
            with open(os.path.join(zone_dir, "type")) as fh:
                ztype = fh.read().strip()
        except OSError:
            ztype = "unknown"
        readings.append(ThermalReading(os.path.basename(zone_dir), ztype, raw / 1000.0))
    return readings


def _num(text: str) -> float:
    text = text.strip()
    if text in ("", "N/A", "[N/A]", "[Not Supported]"):
        raise ValueError(text)
    return float(text)


def parse_nvidia_csv(output: str) -> List[GpuReading]:
    gpus = []
    for line in output.strip().splitlines():
        cols = [c.strip() for c in line.split(",")]
        if len(cols) != 6:
            continue
        try:
            gpus.append(
                GpuReading(
                    index=int(cols[0]),
                    name=cols[1],
                    temp_c=_num(cols[2]),
                    util_pct=_num(cols[3]),
                    mem_used_mib=_num(cols[4]),
                    mem_total_mib=_num(cols[5]),
                )
            )
        except ValueError:
            continue
    return gpus


def read_gpus(runner: Callable = subprocess.run, timeout: float = 5.0, which: Callable = shutil.which):
    """Return (readings, mode). Mode is 'nvidia', 'absent' or 'error'. Never raises.

    'absent' means nvidia-smi is not on PATH: the host runs in CPU/host-only mode."""
    if which("nvidia-smi") is None:
        return [], "absent"
    cmd = [
        "nvidia-smi",
        f"--query-gpu={NVIDIA_QUERY}",
        "--format=csv,noheader,nounits",
    ]
    try:
        proc = runner(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    except FileNotFoundError:
        return [], "absent"
    except (subprocess.TimeoutExpired, OSError):
        return [], "error"
    if proc.returncode != 0:
        return [], "error"
    return parse_nvidia_csv(proc.stdout), "nvidia"


def collect(disk_paths=("/",), proc: str = "/proc", sys_root: str = "/sys",
            gpu_runner: Callable = subprocess.run, which: Callable = shutil.which) -> HostSnapshot:
    load1, load5, load15 = read_loadavg(proc)
    total, available = read_meminfo(proc)
    disks = {}
    for path in disk_paths:
        try:
            disks[path] = read_disk(path)
        except OSError:
            continue
    gpus, mode = read_gpus(gpu_runner, which=which)
    return HostSnapshot(
        load1=load1,
        load5=load5,
        load15=load15,
        cpu_count=os.cpu_count() or 1,
        mem_total_kib=total,
        mem_available_kib=available,
        disks=disks,
        thermal=read_thermal(sys_root),
        gpus=gpus,
        gpu_mode=mode,
    )
