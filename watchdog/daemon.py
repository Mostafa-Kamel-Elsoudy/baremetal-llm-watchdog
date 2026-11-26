"""Entry point: one-shot verification or a systemd-managed loop."""

import argparse
import json
import logging
import os
import signal
import socket
import sys
import threading
import time

from . import __version__
from .alerter import Alerter, AlertState, build_syslog_logger
from .config import load_config
from .hardware import collect
from .llm_probe import run_probe
from .rules import evaluate

log = logging.getLogger("llm-watchdog")


def run_cycle(cfg, alerter=None, now=None, collect_fn=collect, probe_fn=run_probe):
    snapshot = collect_fn(cfg["disk_paths"])
    probes = [probe_fn(spec) for spec in cfg["probes"]]
    alerts = evaluate(snapshot, probes, cfg["thresholds"])
    events = alerter.process(alerts, now if now is not None else time.time()) if alerter else []
    return snapshot, probes, alerts, events


def parse_args(argv=None):
    parser = argparse.ArgumentParser(prog="watchdog", description="Bare-metal LLM host watchdog")
    parser.add_argument("--config", required=True, help="path to YAML config")
    parser.add_argument("--once", action="store_true",
                        help="run one cycle, print JSON, send nothing, exit 1 if any alert is firing")
    parser.add_argument("--version", action="version", version=__version__)
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        cfg = load_config(args.config)
    except (OSError, ValueError) as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2
    host = cfg["host"] or socket.gethostname()

    if args.once:
        snapshot, probes, alerts, _ = run_cycle(cfg)
        report = {
            "host": host,
            "snapshot": snapshot.as_dict(),
            "probes": [p.as_dict() for p in probes],
            "alerts": [
                {"key": a.key, "severity": a.severity, "title": a.title, "detail": a.detail}
                for a in alerts
            ],
        }
        print(json.dumps(report, indent=2, sort_keys=True))
        return 1 if alerts else 0

    slack_url = os.environ.get(cfg["slack"]["webhook_env"]) or None
    if not slack_url:
        log.warning("%s is not set; alerts go to syslog only", cfg["slack"]["webhook_env"])
    alerter = Alerter(
        host,
        AlertState(cfg["cooldown_s"], cfg["clear_after"]),
        slack_url=slack_url,
        logger=build_syslog_logger(cfg["syslog"]["address"], cfg["syslog"]["facility"]),
    )

    stop = threading.Event()

    def handle(signum, _frame):
        log.info("received signal %s, shutting down", signal.Signals(signum).name)
        stop.set()

    signal.signal(signal.SIGTERM, handle)
    signal.signal(signal.SIGINT, handle)

    log.info("started version=%s host=%s interval=%ss probes=%d", __version__, host,
             cfg["interval_s"], len(cfg["probes"]))
    while not stop.is_set():
        try:
            run_cycle(cfg, alerter)
        except Exception:
            log.exception("cycle failed")
        stop.wait(cfg["interval_s"])
    log.info("stopped")
    return 0
