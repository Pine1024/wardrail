"""风险分级的行为约定。

这些用例锁住的是"只升不降"和"信号可解释"两条性质，而不是具体分值。
"""

from __future__ import annotations

import pytest

from gateway.risk import (
    SIGNAL_ABSOLUTE_PATH,
    SIGNAL_AMOUNT_OVER_THRESHOLD,
    SIGNAL_HOST_NOT_ALLOWLISTED,
    SIGNAL_PATH_OUTSIDE_ROOT,
    SIGNAL_PATH_TRAVERSAL,
    SIGNAL_SHELL_METACHAR,
    Risk,
    RiskClassifier,
    escalate,
    max_risk,
    parse_risk,
    rank,
)


def test_rank_is_monotonic():
    assert rank(Risk.L0_READ) == 0
    assert rank("L4") == 4
    assert rank(Risk.L2_EXTERNAL) < rank(Risk.L3_DESTRUCTIVE)


def test_parse_risk_accepts_case_and_rejects_unknown():
    assert parse_risk("l3") is Risk.L3_DESTRUCTIVE
    with pytest.raises(ValueError):
        parse_risk("L9")
    with pytest.raises(ValueError):
        parse_risk(None)


def test_escalate_stops_at_ceiling():
    assert escalate("L0") is Risk.L1_WRITE
    assert escalate("L4") is Risk.L4_FINANCIAL
    assert escalate("L3", 5) is Risk.L4_FINANCIAL


def test_max_risk_picks_highest():
    assert max_risk("L1", "L3", "L0") is Risk.L3_DESTRUCTIVE


def test_default_is_declared_level_without_signals():
    assessment = RiskClassifier().classify("fs.read", {"path": "a.txt"}, "L0")
    assert assessment.risk == "L0"
    assert assessment.signals == ()
    assert assessment.to_dict()["declared"] == "L0"


def test_relative_traversal_escalates_to_destructive():
    assessment = RiskClassifier(workspace_root="/tmp/ws").classify("fs.read", {"path": "../../etc/passwd"}, "L0")
    assert assessment.risk == "L3"
    assert SIGNAL_PATH_TRAVERSAL in assessment.signals


def test_absolute_path_outside_root_is_destructive():
    classifier = RiskClassifier(workspace_root="/tmp/ws")
    assessment = classifier.classify("fs.write", {"path": "/etc/cron.d/x", "content": "x"}, "L1")
    assert assessment.risk == "L3"
    assert SIGNAL_PATH_OUTSIDE_ROOT in assessment.signals


def test_absolute_path_inside_root_only_bumps_to_write():
    classifier = RiskClassifier(workspace_root="/tmp/ws")
    assessment = classifier.classify("fs.read", {"path": "/tmp/ws/dir/a.txt"}, "L0")
    assert assessment.risk == "L1"
    assert SIGNAL_ABSOLUTE_PATH in assessment.signals


def test_shell_metachar_escalates():
    assessment = RiskClassifier().classify("shell.echo", {"text": "hi; rm -rf /"}, "L1")
    assert assessment.risk == "L3"
    assert SIGNAL_SHELL_METACHAR in assessment.signals


def test_non_allowlisted_host_is_destructive():
    classifier = RiskClassifier(allowed_hosts=["api.example.com"])
    assessment = classifier.classify("http.get", {"url": "https://evil.test/collect"}, "L2")
    assert assessment.risk == "L3"
    assert SIGNAL_HOST_NOT_ALLOWLISTED in assessment.signals


def test_allowlisted_host_keeps_declared_level():
    classifier = RiskClassifier(allowed_hosts=["api.example.com"])
    assessment = classifier.classify("http.get", {"url": "https://api.example.com/v1/x"}, "L2")
    assert assessment.risk == "L2"
    assert assessment.signals == ()


def test_amount_threshold_escalates_to_financial():
    classifier = RiskClassifier(amount_threshold=1000)
    high = classifier.classify("payment.charge", {"amount": 5000}, "L4")
    low = classifier.classify("payment.charge", {"amount": 10}, "L4")
    assert high.risk == "L4"
    assert SIGNAL_AMOUNT_OVER_THRESHOLD in high.signals
    assert SIGNAL_AMOUNT_OVER_THRESHOLD not in low.signals


def test_nested_args_are_inspected():
    classifier = RiskClassifier(workspace_root="/tmp/ws")
    assessment = classifier.classify(
        "fs.write", {"payload": {"files": [{"path": "../../x"}]}}, "L1"
    )
    assert assessment.risk == "L3"
    assert SIGNAL_PATH_TRAVERSAL in assessment.signals


def test_never_downgrades_declared_level():
    # 声明 L4 的动作，即使参数看起来无害，也不会被降到 L1
    assessment = RiskClassifier().classify("payment.charge", {"amount": 1}, "L4")
    assert assessment.risk == "L4"
