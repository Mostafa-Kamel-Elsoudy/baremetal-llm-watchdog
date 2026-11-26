import json
import logging

from watchdog.alerter import Alert, Alerter, AlertState, slack_payload, syslog_record, Event

A = Alert("gpu.temp:0", "critical", "GPU 0 thermal throttle risk", "RTX 88C")
W = Alert("gpu.temp:0", "warning", "GPU 0 thermal throttle risk", "RTX 84C")


def kinds(events):
    return [e.kind for e in events]


def test_fire_once_then_cooldown_suppresses_repeats():
    st = AlertState(cooldown_s=900)
    assert kinds(st.update([A], 0)) == ["fire"]
    assert st.update([A], 30) == []
    assert st.update([A], 899) == []
    assert kinds(st.update([A], 900)) == ["repeat"]
    assert st.update([A], 1000) == []


def test_resolve_needs_consecutive_clean_cycles():
    st = AlertState(cooldown_s=900, clear_after=2)
    st.update([A], 0)
    assert st.update([], 30) == []          # one clean cycle: still held
    assert kinds(st.update([A], 60)) == []  # flap back: no new fire, no resolve
    assert st.update([], 90) == []
    assert kinds(st.update([], 120)) == ["resolve"]
    assert st.active_keys == []
    assert kinds(st.update([A], 150)) == ["fire"]


def test_severity_escalation_bypasses_cooldown():
    st = AlertState(cooldown_s=900)
    st.update([W], 0)
    assert kinds(st.update([A], 10)) == ["fire"]
    assert st.update([W], 20) == []   # downgrade is quiet


def test_slack_block_kit_shape():
    p = slack_payload(Event("fire", A), "gpu-node-01")
    assert p["blocks"][0]["type"] == "header"
    assert "FIRING" in p["blocks"][0]["text"]["text"]
    assert p["blocks"][1]["fields"][0]["text"].endswith("gpu-node-01")
    assert p["blocks"][2]["text"]["text"].startswith("```RTX 88C")
    assert slack_payload(Event("resolve", A), "h")["blocks"][0]["text"]["text"].startswith("RESOLVED")
    json.dumps(p)


def test_syslog_record_fields():
    rec = syslog_record(Event("resolve", A), "h")
    assert rec["status"] == "resolved" and rec["key"] == "gpu.temp:0" and rec["component"] == "baremetal-llm-watchdog"


class Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records = []

    def emit(self, record):
        self.records.append(record)


def test_alerter_posts_and_logs_once_per_event():
    posts = []

    def post(url, json=None, timeout=None):
        posts.append((url, json))
        return type("R", (), {"status_code": 200})()

    logger = logging.getLogger("test.alerter.ok")
    logger.propagate = False
    cap = Capture()
    logger.addHandler(cap)
    al = Alerter("h", AlertState(900), slack_url="https://hooks.example/x", logger=logger, post=post)
    al.process([A], 0)
    al.process([A], 30)
    assert len(posts) == 1 and posts[0][0] == "https://hooks.example/x"
    assert len(cap.records) == 1
    assert json.loads(cap.records[0].getMessage())["event"] == "fire"
    assert cap.records[0].levelno == logging.CRITICAL


def test_alerter_survives_slack_failure():
    def post(url, json=None, timeout=None):
        raise ConnectionError("down")

    logger = logging.getLogger("test.alerter.fail")
    logger.propagate = False
    cap = Capture()
    logger.addHandler(cap)
    al = Alerter("h", AlertState(900), slack_url="https://hooks.example/x", logger=logger, post=post)
    events = al.process([A], 0)
    assert kinds(events) == ["fire"]
    assert any("slack_post_failed" in r.getMessage() for r in cap.records)


def test_no_slack_url_means_syslog_only():
    logger = logging.getLogger("test.alerter.nosl")
    logger.propagate = False
    cap = Capture()
    logger.addHandler(cap)
    al = Alerter("h", AlertState(900), slack_url=None, logger=logger,
                 post=lambda *a, **k: (_ for _ in ()).throw(AssertionError("no post expected")))
    al.process([A], 0)
    assert len(cap.records) == 1
