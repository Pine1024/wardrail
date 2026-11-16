"""M8 进程级执行护栏单测：断言语义（拒绝 / 收敛 / 超时 / 降级），不是只断言"函数返回了"。"""

from __future__ import annotations

import os
import sys

import pytest

from sandbox.runner import GuardError, SandboxRunner

PYTHON = sys.executable or "python3"


# ---- 固定 argv：fail-closed 的形态校验 ----

def test_string_command_is_rejected():
    """字符串整包传入会走 shell 拼接歧义，必须在进入子进程前拒绝。"""
    with pytest.raises(GuardError, match="argv"):
        SandboxRunner().run("echo hi")


def test_non_string_item_is_rejected():
    with pytest.raises(GuardError, match="非空字符串"):
        SandboxRunner().run(["echo", 1])  # type: ignore[list-item]


def test_empty_command_is_rejected():
    with pytest.raises(GuardError, match="不能为空"):
        SandboxRunner().run([])


def test_bytes_command_is_rejected():
    with pytest.raises(GuardError, match="字符串列表"):
        SandboxRunner().run(b"echo hi")  # type: ignore[arg-type]


# ---- 强制超时：封顶 + 超时强杀 ----

def test_timeout_above_cap_is_rejected():
    """不允许用超大 timeout 事实上关闭超时。"""
    with pytest.raises(GuardError, match="上限"):
        SandboxRunner().run(["echo", "hi"], timeout=10**9)


def test_nonpositive_timeout_is_rejected():
    with pytest.raises(GuardError, match="正数"):
        SandboxRunner().run(["echo", "hi"], timeout=0)


def test_timeout_kills_process_and_marks_timed_out():
    """超时必须强杀进程、标记 timed_out，且不向上抛异常（fail-closed 语义）。"""
    result = SandboxRunner().run([PYTHON, "-c", "import time; time.sleep(30)"], timeout=1)
    assert result.timed_out is True
    assert result.exit_code == -9
    assert "done" not in result.stdout


def test_normal_run_not_marked_timed_out():
    result = SandboxRunner().run(["echo", "hi"], timeout=10)
    assert result.timed_out is False
    assert result.exit_code == 0
    assert result.stdout == "hi\n"


# ---- 结构化错误：命令缺失 / 不可执行不抛异常 ----

def test_command_not_found_returns_127_structured():
    result = SandboxRunner().run(["definitely-not-a-real-command-xyz"])
    assert result.exit_code == 127
    assert result.timed_out is False
    assert "definitely-not-a-real-command-xyz" in result.stderr


def test_result_to_dict_roundtrip_keys():
    result = SandboxRunner().run(["echo", "hi"]).to_dict()
    assert set(result) == {"stdout", "stderr", "exit_code", "timed_out",
                           "command", "degraded_limits"}


# ---- rlimit：逐项降级，宿主 hard limit 只收紧不放宽 ----

def _first_finite_hard_limit_label() -> str | None:
    """挑一个宿主 hard limit 有限的限制项（不同宿主可收紧的项不同）。"""
    import resource

    for label, which in (
        ("RLIMIT_AS", resource.RLIMIT_AS),
        ("RLIMIT_NPROC", resource.RLIMIT_NPROC),
        ("RLIMIT_FSIZE", resource.RLIMIT_FSIZE),
    ):
        if resource.getrlimit(which)[1] != resource.RLIM_INFINITY:
            return label
    return None


def test_oversized_limit_degrades_to_hard_and_still_runs():
    """目标值高于宿主 hard limit 时取 hard：执行不崩，且降级可解释。

    历史教训（旧版 wd_sandbox）：受限容器内 hard limit 低于目标软限值时
    setrlimit 抛 ValueError，preexec_fn 整体失败导致全部执行报错。
    这里断言降级语义：宁可收紧到 hard limit，也不让单项失败拖垮执行。
    """
    label = _first_finite_hard_limit_label()
    assert label is not None, "宿主至少应有一项有限 hard limit 供降级验证"
    if label == "RLIMIT_AS":
        runner = SandboxRunner(memory_limit_mb=10**9)
    elif label == "RLIMIT_NPROC":
        runner = SandboxRunner(pids_limit=10**9)
    else:
        runner = SandboxRunner(fsize_limit_mb=10**9)
    result = runner.run(["echo", "ok"], timeout=10)
    assert result.exit_code == 0
    assert f"{label}→hard" in result.degraded_limits


def test_child_observes_fsize_and_core_limits(tmp_path):
    """子进程内可观测到 FSIZE 收紧、CORE 归零——限制真的生效，不是摆设。"""
    script = (
        "import resource;"
        "print(resource.getrlimit(resource.RLIMIT_FSIZE));"
        "print(resource.getrlimit(resource.RLIMIT_CORE))"
    )
    result = SandboxRunner().run([PYTHON, "-c", script], timeout=15)
    assert result.exit_code == 0, result.stderr
    fsize_line, core_line = result.stdout.strip().splitlines()
    fsize_soft = int(fsize_line.strip("()").split(",")[0])
    core_soft = int(core_line.strip("()").split(",")[0])
    assert 0 < fsize_soft <= 64 * 1024 * 1024
    assert core_soft == 0


# ---- 环境收敛：白名单之外的变量对子进程不可见 ----

def test_env_whitelist_hides_non_whitelisted_variable(monkeypatch):
    monkeypatch.setenv("WARDRAIL_GUARD_SECRET", "top-secret-value")
    result = SandboxRunner().run(["env"], timeout=10)
    assert result.exit_code == 0
    assert "WARDRAIL_GUARD_SECRET" not in result.stdout
    assert "PATH=" in result.stdout  # 白名单内的变量照常传入


def test_env_whitelist_is_configurable(monkeypatch):
    monkeypatch.setenv("HOME", "/home/someone")
    runner = SandboxRunner(env_whitelist=("PATH",))
    result = runner.run(["env"], timeout=10)
    assert "HOME=" not in result.stdout
    assert "PATH=" in result.stdout


# ---- workdir：存在性校验 + 确实生效 ----

def test_missing_workdir_is_rejected_before_spawn(tmp_path):
    with pytest.raises(GuardError, match="workdir"):
        SandboxRunner().run(["echo", "hi"], workdir=str(tmp_path / "nope"))


def test_workdir_is_applied(tmp_path):
    result = SandboxRunner().run(["pwd"], workdir=str(tmp_path), timeout=10)
    assert result.exit_code == 0
    assert os.path.realpath(result.stdout.strip()) == os.path.realpath(str(tmp_path))


# ---- 与 orchestrator 工具层集成：shell.echo 走护栏，行为不变 ----

def test_orchestrator_shell_echo_routes_through_guard(tmp_path):
    from orchestrator.tools import build_default_registry

    registry = build_default_registry(str(tmp_path))
    res = registry.execute("shell.echo", {"text": "guarded"})
    assert res.ok is True
    assert res.output == "guarded"


def test_orchestrator_shell_echo_survives_huge_text_limit(tmp_path):
    """护栏集成后原有语义保留：超长文本仍被工具层拒绝。"""
    from orchestrator.tools import build_default_registry

    registry = build_default_registry(str(tmp_path))
    res = registry.execute("shell.echo", {"text": "x" * 5000})
    assert res.ok is False
    assert "过长" in (res.error or "")
