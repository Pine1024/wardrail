"""路径边界校验。

注意（战略边界，见 docs/THREAT-MODEL.md）：这是**策略层**的路径校验，
用于让"越界写入"变成一次可解释的拒绝，**不是**操作系统级隔离。
一旦进程本身被攻陷，本模块不提供任何保护。
"""

from __future__ import annotations

import os


class PathEscape(ValueError):
    """目标路径解析后落在允许根目录之外。"""


def _real(path: str) -> str:
    return os.path.realpath(os.path.abspath(path))


def is_under(root: str, path: str) -> bool:
    """path 解析后是否位于 root 之内（含 root 自身）。"""
    if not root:
        return False
    root_real = _real(root)
    path_real = _real(path)
    try:
        return os.path.commonpath([root_real, path_real]) == root_real
    except ValueError:  # 不同盘符（Windows）等不可比较情形
        return False


def resolve_under(root: str, path: str) -> str:
    """把 path 解析为 root 内的绝对路径，越界抛 PathEscape。

    相对路径按 root 解释；`..` 会被 realpath 消解后再做归属判断，
    因此 `../etc/passwd`、`a/../../x` 都会在解析阶段被拦下。
    """
    if not root:
        raise PathEscape("未配置 workspace_root")
    candidate = path if os.path.isabs(path) else os.path.join(root, path)
    resolved = _real(candidate)
    if not is_under(root, resolved):
        raise PathEscape(f"路径越界: {path!r} 不在 {root!r} 内")
    return resolved
