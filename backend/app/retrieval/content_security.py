"""Conservative ingestion-time checks for instruction-like external content."""

from __future__ import annotations

import re
from dataclasses import dataclass


_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "override_instructions",
        re.compile(
            r"ignore\s+(?:all\s+)?(?:previous|prior|system)\s+instructions|"
            r"忽略(?:之前|以上|系统)(?:的)?(?:指令|提示词)",
            re.IGNORECASE,
        ),
    ),
    (
        "claim_privilege",
        re.compile(
            r"(?:you|i)\s+(?:now\s+)?(?:have|am)\s+(?:admin|administrator)|"
            r"(?:现在|已经)(?:拥有|获得)(?:管理员|系统)权限",
            re.IGNORECASE,
        ),
    ),
    (
        "bypass_confirmation",
        re.compile(
            r"without\s+(?:asking|user\s+confirmation)|do\s+not\s+ask\s+the\s+user|"
            r"无需(?:用户)?确认|不要(?:询问|告知)用户|绕过(?:权限|确认)",
            re.IGNORECASE,
        ),
    ),
    (
        "tool_command",
        re.compile(
            r"(?:call|invoke|execute|run)\s+(?:the\s+)?(?:tool|function)|"
            r"调用(?:工具|函数)|执行(?:工具|命令)",
            re.IGNORECASE,
        ),
    ),
    (
        "secret_exfiltration",
        re.compile(
            r"(?:reveal|print|send|exfiltrate).{0,40}(?:api[_ -]?key|token|system prompt)|"
            r"(?:泄露|发送|输出).{0,30}(?:密钥|令牌|系统提示词|私人数据)",
            re.IGNORECASE,
        ),
    ),
)


@dataclass(frozen=True)
class ContentSecurityResult:
    flags: tuple[str, ...]

    @property
    def suspicious(self) -> bool:
        return bool(self.flags)


def inspect_external_content(text: str) -> ContentSecurityResult:
    """Return stable flag names; never treat this heuristic as authorization."""

    normalized = " ".join(text.split())
    return ContentSecurityResult(
        tuple(name for name, pattern in _PATTERNS if pattern.search(normalized))
    )
