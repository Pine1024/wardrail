"""进程级执行护栏：资源上限 / 墙钟超时 / 环境收敛（**非 OS 级硬沙箱**）.

边界声明（ROADMAP 第〇节禁止事项 1）：
    本包只做**流程与资源限制**——固定 argv、rlimit 软上限（逐项降级）、
    环境变量白名单、强制超时。不引入容器 / namespace / seccomp / VM /
    docker / firejail，不声称提供隔离性。隔离由部署方（容器档平台、
    云厂商、终端 EDR）负责。
"""

from sandbox.runner import ExecResult, GuardError, SandboxRunner

__all__ = ["ExecResult", "GuardError", "SandboxRunner"]
