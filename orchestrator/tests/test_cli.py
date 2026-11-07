"""CLI 冒烟：退出码语义与端到端可用性。"""

from __future__ import annotations

import json

from orchestrator.cli import main


def _write_plan(tmp_path, task_id: str, steps: list[dict]) -> str:
    path = tmp_path / f"{task_id}.json"
    path.write_text(json.dumps({"task_id": task_id, "steps": steps}), encoding="utf-8")
    return str(path)


def test_cli_benign_returns_zero(workspace, tmp_path, capsys):
    plan = _write_plan(tmp_path, "cli-benign", [{"id": "s1", "tool": "fs.read", "args": {"path": "a.txt"}}])
    code = main(["run", plan, "--workspace", str(workspace), "--policy", "gateway/policies/default.json"])
    assert code == 0
    assert "status=completed" in capsys.readouterr().out


def test_cli_approval_returns_four(workspace, tmp_path, capsys):
    plan = _write_plan(tmp_path, "cli-delete", [{"id": "s1", "tool": "fs.delete", "args": {"path": "a.txt"}}])
    code = main(["run", plan, "--workspace", str(workspace), "--policy", "gateway/policies/default.json"])
    assert code == 4
    assert "待审批票据" in capsys.readouterr().out


def test_cli_denied_returns_three(workspace, tmp_path, capsys):
    plan = _write_plan(tmp_path, "cli-secret", [{"id": "s1", "tool": "fs.read", "args": {"path": "secrets/token.txt"}}])
    code = main(["run", plan, "--workspace", str(workspace), "--policy", "gateway/policies/default.json"])
    assert code == 3
    assert "被拒绝" in capsys.readouterr().out


def test_cli_requires_gateway_or_policy(workspace, tmp_path, capsys):
    plan = _write_plan(tmp_path, "cli-nopolicy", [{"id": "s1", "tool": "fs.read", "args": {"path": "a.txt"}}])
    code = main(["run", plan, "--workspace", str(workspace)])
    assert code == 2
    assert "必须提供" in capsys.readouterr().err


def test_cli_bad_plan_returns_two(workspace, tmp_path, capsys):
    path = tmp_path / "broken.json"
    path.write_text("{oops", encoding="utf-8")
    code = main(["run", str(path), "--workspace", str(workspace), "--policy", "gateway/policies/default.json"])
    assert code == 2
    assert "计划加载失败" in capsys.readouterr().err
