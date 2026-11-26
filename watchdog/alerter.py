"""Alert state machine, Slack Block Kit formatting and syslog JSON output."""

import json
import logging
import logging.handlers
import os
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional

SEVERITY_ORDER = {"warning": 1, "critical": 2}


@dataclass(frozen=True)
class Alert:
    key: str
    severity: str
    title: str
    detail: str


@dataclass
class Event:
    kind: str  # "fire", "repeat" or "resolve"
    alert: Alert


class AlertState:
    """Track firing alerts. Emits an event when an alert starts, when its cooldown has
    passed and it is still firing, when severity rises, and when it clears."""

    def __init__(self, cooldown_s: float = 900.0, clear_after: int = 2):
        self.cooldown_s = cooldown_s
        self.clear_after = clear_after
        self._active: Dict[str, dict] = {}

    def update(self, current: List[Alert], now: float) -> List[Event]:
        events: List[Event] = []
        seen = set()
        for alert in current:
            seen.add(alert.key)
            entry = self._active.get(alert.key)
            if entry is None:
                self._active[alert.key] = {"alert": alert, "last_sent": now, "misses": 0}
                events.append(Event("fire", alert))
                continue
            entry["misses"] = 0
            escalated = SEVERITY_ORDER.get(alert.severity, 0) > SEVERITY_ORDER.get(entry["alert"].severity, 0)
            entry["alert"] = alert
            if escalated:
                entry["last_sent"] = now
                events.append(Event("fire", alert))
            elif now - entry["last_sent"] >= self.cooldown_s:
                entry["last_sent"] = now
                events.append(Event("repeat", alert))
        for key in list(self._active):
            if key in seen:
                continue
            entry = self._active[key]
            entry["misses"] += 1
            if entry["misses"] >= self.clear_after:
                events.append(Event("resolve", entry["alert"]))
                del self._active[key]
        return events

    @property
    def active_keys(self):
        return sorted(self._active)


def slack_payload(event: Event, host: str) -> dict:
    labels = {"fire": "FIRING", "repeat": "STILL FIRING", "resolve": "RESOLVED"}
    status = labels[event.kind]
    alert = event.alert
    return {
        "text": f"[{status}] {alert.title} on {host}",
        "blocks": [
            {"type": "header", "text": {"type": "plain_text", "text": f"{status}: {alert.title}"[:150]}},
            {
                "type": "section",
                "fields": [
                    {"type": "mrkdwn", "text": f"*Host*\n{host}"},
                    {"type": "mrkdwn", "text": f"*Severity*\n{alert.severity}"},
                ],
            },
            {"type": "section", "text": {"type": "mrkdwn", "text": f"```{alert.detail[:2800]}```"}},
            {"type": "context", "elements": [{"type": "mrkdwn", "text": f"key: {alert.key}"}]},
        ],
    }


def syslog_record(event: Event, host: str) -> dict:
    return {
        "component": "baremetal-llm-watchdog",
        "status": {"fire": "firing", "repeat": "firing", "resolve": "resolved"}[event.kind],
        "event": event.kind,
        "host": host,
        "key": event.alert.key,
        "severity": event.alert.severity,
        "title": event.alert.title,
        "detail": event.alert.detail,
    }


def build_syslog_logger(address: str = "/dev/log", facility: str = "local3") -> logging.Logger:
    logger = logging.getLogger("llm-watchdog.alerts")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    if logger.handlers:
        return logger
    if os.path.exists(address):
        handler = logging.handlers.SysLogHandler(
            address=address, facility=logging.handlers.SysLogHandler.facility_names[facility]
        )
        handler.setFormatter(logging.Formatter("llm-watchdog: %(message)s"))
    else:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("llm-watchdog: %(message)s"))
    logger.addHandler(handler)
    return logger


class Alerter:
    def __init__(self, host: str, state: AlertState, slack_url: Optional[str] = None,
                 logger: Optional[logging.Logger] = None, post: Optional[Callable] = None,
                 timeout: float = 5.0):
        self.host = host
        self.state = state
        self.slack_url = slack_url
        self.logger = logger
        self.timeout = timeout
        if post is None:
            import requests
            post = requests.post
        self._post = post

    def process(self, alerts: List[Alert], now: float) -> List[Event]:
        events = self.state.update(alerts, now)
        for event in events:
            if self.logger is not None:
                level = logging.INFO if event.kind == "resolve" else (
                    logging.CRITICAL if event.alert.severity == "critical" else logging.WARNING)
                self.logger.log(level, json.dumps(syslog_record(event, self.host), sort_keys=True))
            if self.slack_url:
                self._send_slack(event)
        return events

    def _send_slack(self, event: Event) -> bool:
        try:
            resp = self._post(self.slack_url, json=slack_payload(event, self.host), timeout=self.timeout)
            return 200 <= resp.status_code < 300
        except Exception as exc:
            if self.logger is not None:
                self.logger.error(json.dumps({"component": "baremetal-llm-watchdog",
                                              "event": "slack_post_failed", "error": str(exc)[:200]}))
            return False
