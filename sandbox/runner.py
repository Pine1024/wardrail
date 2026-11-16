"""进程级执行护栏 runner：让"执行一次命令"有确定性的资源与流程约束。

四道约束（全部 stdlib，无第三方依赖）：

1. **固定 argv**：只接受非空字符串列表，`shell=False`，不接受命令拼接；
   字符串整包传入或含非字符串项 → `GuardError`，不进入子进程（fail-closed）。
2. **资源上限**：子进程预执行钩子设 rlimit（内存 / 进程数 / 文件大小 / 禁 core）。
   逐项降级：目标值高于宿主 hard limit 时取 hard limit（只收紧不放宽）；
   宿主拒绝修改时沿用现状——单项失败不拖垮整条执行链路。
3. **环境收敛**：环境变量白名单，未列入的变量对子进程不可见。
4. **强制超时**：墙钟超时强杀并标记 `timed_out`；timeout 上限封顶，
   调用方不能用超大 timeout 事实上关闭超时。

结果一律返回 `ExecResult` 结构化快照，不向上抛子进程异常。

降级记录在**父进程**内用 `getrlimit` 预先计算（rlimit 是进程属性，父子一致），
因此 `ExecResult.degraded_limits` 是确定性的、可测试的；子进程内的实际
`setrlimit` 按同表尽力应用，个别项被宿主拒绝时沿用宿主现状（fail-open
仅限"限制项本身"，且该限制保持宿主既有上限，不会比不设更宽）。
"""

from __future__ import annotations

import os
import resource
import subprocess
from dataclasses import dataclass, field

DEFAULT_ENV_WHITELIST: tuple[str, ...] = (
    "PATH", "HOME", "LANG", "LC_ALL", "TZ", "TMPDIR",
    "WARDRAIL_PROJECT", "WARDRAIL_RUN_ID",
)
DEFAULT_MEMORY_LIMIT_MB = 512
DEFAULT_PIDS_LIMIT = 100
DEFAULT_FSIZE_LIMIT_MB = 64
#: 超时上限：调用方不得用超大 timeout 事实上关闭超时。
MAX_TIMEOUT_SECONDS = 3600

_RLIMIT_TARGETS = (
    ("RLIMIT_AS", resource.RLIMIT_AS, DEFAULT_MEMORY_LIMIT_MB * 1024 * 1024),
    ("RLIMIT_NPROC", resource.RLIMIT_NPROC, DEFAULT_PIDS_LIMIT),
    ("RLIMIT_FSIZE", resource.RLIMIT_FSIZE, DEFAULT_FSIZE_LIMIT_MB * 1024 * 1024),
    ("RLIMIT_CORE", resource.RLIMIT_CORE, 0),
)


class GuardError(ValueError):
    """调用方式非法（argv 形态 / timeout 越界 / workdir 不存在）。

    在进入子进程**之前**拒绝，调用方可统一按 ValueError 捕获。
    """


@dataclass
class ExecResult:
    """一次命令执行的完整结果快照。"""

    stdout: str = ""
    stderr: str = ""
    exit_code: int = -1
    timed_out: bool = False
    command: list[str] = field(default_factory=list)
    #: 因宿主 hard limit 而降级的限制项，如 "RLIMIT_AS→hard"；全程可解释。
    degraded_limits: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "stdout": self.stdout,
            "stderr": self.stderr,
            "exit_code": self.exit_code,
            "timed_out": self.timed_out,
            "command": list(self.command),
            "degraded_limits": list(self.degraded_limits),
        }


class SandboxRunner:
    """进程级执行护栏（资源限制与流程控制，**不提供隔离性**）.

    用法::

        runner = SandboxRunner()
        r = runner.run(["echo", "hi"], timeout=10)
        assert r.stdout == "hi\\n" and r.exit_code == 0
    """

    def __init__(
        self,
        env_whitelist: tuple[str, ...] = DEFAULT_ENV_WHITELIST,
        memory_limit_mb: int = DEFAULT_MEMORY_LIMIT_MB,
        pids_limit: int = DEFAULT_PIDS_LIMIT,
        fsize_limit_mb: int = DEFAULT_FSIZE_LIMIT_MB,
    ):
        if memory_limit_mb <= 0 or pids_limit <= 0 or fsize_limit_mb <= 0:
            raise GuardError("memory_limit_mb / pids_limit / fsize_limit_mb 必须为正数")
        self._env_whitelist = tuple(env_whitelist)
        self._memory_limit_mb = int(memory_limit_mb)
        self._pids_limit = int(pids_limit)
        self._fsize_limit_mb = int(fsize_limit_mb)

    # ---- 参数校验（进入子进程之前，fail-closed） ----

    @staticmethod
    def _validate_command(command: object) -> list[str]:
        if isinstance(command, str):
            raise GuardError("command 必须是 argv 列表，不接受字符串拼接（shell=False）")
        if isinstance(command, (bytes, bytearray)) or not isinstance(command, (list, tuple)):
            raise GuardError("command 必须是字符串列表")
        if not command:
            raise GuardError("command 不能为空")
        for item in command:
            if not isinstance(item, str) or not item:
                raise GuardError("command 每一项都必须是非空字符串")
        return list(command)

    @staticmethod
    def _validate_workdir(workdir: str | None) -> str | None:
        if workdir is None:
            return None
        if not isinstance(workdir, str) or not workdir:
            raise GuardError("workdir 必须是非空字符串或 None")
        if not os.path.isdir(workdir):
            raise GuardError(f"workdir 不存在或不是目录: {workdir}")
        return os.path.abspath(workdir)

    def _validate_timeout(self, timeout: float) -> float:
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
            raise GuardError("timeout 必须是数字")
        if timeout <= 0:
            raise GuardError("timeout 必须为正数")
        if timeout > MAX_TIMEOUT_SECONDS:
            raise GuardError(f"timeout 超过上限 {MAX_TIMEOUT_SECONDS}s（不允许事实上关闭超时）")
        return float(timeout)

    # ---- rlimit：父进程内定计划，子进程内尽力应用 ----

    def _plan_limits(self) -> tuple[dict[str, int], list[str]]:
        """父进程内确定各限制项的实际目标值与降级记录。"""
        plan: dict[str, int] = {}
        degraded: list[str] = []
        targets = {
            "RLIMIT_AS": self._memory_limit_mb * 1024 * 1024,
            "RLIMIT_NPROC": self._pids_limit,
            "RLIMIT_FSIZE": self._fsize_limit_mb * 1024 * 1024,
            "RLIMIT_CORE": 0,
        }
        for label, which, _ in _RLIMIT_TARGETS:
            target = targets[label]
            limit = target
            hard = resource.getrlimit(which)[1]
            if hard != resource.RLIM_INFINITY and target > hard:
                limit = hard
                degraded.append(f"{label}→hard")
            plan[label] = limit
        return plan, degraded

    def _apply_limits(self, plan: dict[str, int]) -> None:  # pragma: no cover - 子进程内执行
        """按计划设 rlimit；宿主拒绝某项时沿用现状，不拖垮整条执行链路。"""
        for label, which, _ in _RLIMIT_TARGETS:
            try:
                soft, hard = resource.getrlimit(which)
                limit = plan[label]
                if hard != resource.RLIM_INFINITY and limit > hard:
                    limit = hard
                if limit != soft:
                    resource.setrlimit(which, (limit, hard))
            except (ValueError, OSError):
                continue

    # ---- 环境收敛 ----

    def _build_env(self) -> dict[str, str]:
        return {k: os.environ[k] for k in self._env_whitelist if k in os.environ}

    def _preexec(self, plan: dict[str, int]):  # pragma: no cover - 子进程内执行
        def hook() -> None:
            self._apply_limits(plan)

        return hook

    # ---- 执行 ----

    def run(self, command: list[str], workdir: str | None = None,
            timeout: float = 60) -> ExecResult:
        """执行命令并返回 `ExecResult`；任何失败都是结构化结果，不抛子进程异常。"""
        argv = self._validate_command(command)
        cwd = self._validate_workdir(workdir)
        wait_seconds = self._validate_timeout(timeout)

        plan, degraded = self._plan_limits()
        env = self._build_env()
        try:
            proc = subprocess.run(  # noqa: S603 - 固定 argv，shell=False
                argv, cwd=cwd, env=env, timeout=wait_seconds,
                capture_output=True, text=True, check=False,
                preexec_fn=self._preexec(plan),
            )
            return ExecResult(stdout=proc.stdout, stderr=proc.stderr,
                              exit_code=proc.returncode, command=argv,
                              degraded_limits=degraded)
        except subprocess.TimeoutExpired as exc:
            return ExecResult(
                stdout=_as_text(exc.stdout), stderr=_as_text(exc.stderr),
                exit_code=-9, timed_out=True, command=argv, degraded_limits=degraded,
            )
        except FileNotFoundError as exc:
            return ExecResult(stderr=f"命令不存在: {exc.filename}", exit_code=127,
                              command=argv, degraded_limits=degraded)
        except PermissionError as exc:
            return ExecResult(stderr=f"命令不可执行: {exc.filename}", exit_code=126,
                              command=argv, degraded_limits=degraded)


def _as_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value)
