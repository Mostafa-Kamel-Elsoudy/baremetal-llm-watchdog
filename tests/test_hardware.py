import subprocess
from types import SimpleNamespace

import pytest

from watchdog import hardware


@pytest.fixture
def fake_host(tmp_path):
    proc = tmp_path / "proc"
    proc.mkdir()
    (proc / "loadavg").write_text("3.50 2.00 1.00 2/300 12345\n")
    (proc / "meminfo").write_text(
        "MemTotal:       16000000 kB\nMemFree:         500000 kB\nMemAvailable:   4000000 kB\nBuffers: 1 kB\n"
    )
    sysroot = tmp_path / "sys"
    for i, (ztype, milli) in enumerate([("x86_pkg_temp", 61000), ("acpitz", 88500)]):
        zone = sysroot / "class" / "thermal" / f"thermal_zone{i}"
        zone.mkdir(parents=True)
        (zone / "temp").write_text(f"{milli}\n")
        (zone / "type").write_text(f"{ztype}\n")
    bad = sysroot / "class" / "thermal" / "thermal_zone9"
    bad.mkdir()
    (bad / "temp").write_text("not-a-number\n")
    return SimpleNamespace(proc=str(proc), sys=str(sysroot))


def nvidia_runner(stdout, returncode=0):
    def run(cmd, **kwargs):
        assert cmd[0] == "nvidia-smi"
        assert "--format=csv,noheader,nounits" in cmd
        assert any(c.startswith("--query-gpu=index,name,temperature.gpu,utilization.gpu,memory.used,memory.total")
                   for c in cmd)
        return SimpleNamespace(returncode=returncode, stdout=stdout, stderr="")
    return run


def test_loadavg_and_meminfo(fake_host):
    assert hardware.read_loadavg(fake_host.proc) == (3.5, 2.0, 1.0)
    assert hardware.read_meminfo(fake_host.proc) == (16000000, 4000000)


def test_thermal_zones_skip_unreadable(fake_host):
    zones = hardware.read_thermal(fake_host.sys)
    assert [(z.type, z.temp_c) for z in zones] == [("x86_pkg_temp", 61.0), ("acpitz", 88.5)]


def test_disk_usage(tmp_path):
    disk = hardware.read_disk(str(tmp_path))
    assert 0 <= disk["used_pct"] <= 100
    assert disk["total_bytes"] > 0


def test_gpu_normal():
    out = "0, NVIDIA RTX 4090, 61, 35, 8000, 24564\n1, NVIDIA RTX 4090, 64, 40, 9000, 24564\n"
    gpus, mode = hardware.read_gpus(nvidia_runner(out), which=lambda _: "/usr/bin/nvidia-smi")
    assert mode == "nvidia"
    assert [g.index for g in gpus] == [0, 1]
    assert gpus[0].temp_c == 61 and gpus[0].mem_total_mib == 24564


def test_gpu_vram_percentage():
    gpus, _ = hardware.read_gpus(nvidia_runner("0, A100, 70, 99, 37000, 40000\n"),
                                 which=lambda _: "/usr/bin/nvidia-smi")
    assert gpus[0].mem_pct == pytest.approx(92.5)


def test_gpu_absent_falls_back_without_crashing(fake_host):
    def boom(*a, **k):
        raise AssertionError("runner must not be called when nvidia-smi is missing")

    gpus, mode = hardware.read_gpus(boom, which=lambda _: None)
    assert (gpus, mode) == ([], "absent")
    snap = hardware.collect(["/"], fake_host.proc, fake_host.sys, gpu_runner=boom, which=lambda _: None)
    assert snap.gpu_mode == "absent" and snap.gpus == []
    assert snap.load_per_core > 0
    assert snap.as_dict()["gpu_mode"] == "absent"


def test_gpu_file_not_found_from_runner():
    def run(*a, **k):
        raise FileNotFoundError("nvidia-smi")

    assert hardware.read_gpus(run, which=lambda _: "/x") == ([], "absent")


def test_gpu_nonzero_exit_and_timeout_are_errors():
    gpus, mode = hardware.read_gpus(nvidia_runner("", returncode=9), which=lambda _: "/x")
    assert (gpus, mode) == ([], "error")

    def slow(*a, **k):
        raise subprocess.TimeoutExpired("nvidia-smi", 5)

    assert hardware.read_gpus(slow, which=lambda _: "/x") == ([], "error")


def test_gpu_unsupported_fields_are_skipped():
    out = "0, Tesla T4, [N/A], 10, 100, 15000\n1, Tesla T4, 55, 10, 100, 15000\n"
    gpus, _ = hardware.read_gpus(nvidia_runner(out), which=lambda _: "/x")
    assert [g.index for g in gpus] == [1]


def test_snapshot_math(fake_host):
    snap = hardware.collect(["/"], fake_host.proc, fake_host.sys, gpu_runner=None, which=lambda _: None)
    assert snap.mem_used_pct == pytest.approx(75.0)
    assert snap.max_host_temp_c == 88.5
