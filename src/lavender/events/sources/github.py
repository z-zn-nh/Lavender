"""TASK-28 D: GitHub notifications source — stub only.

依赖 GitHub 连接器（认证、轮询、/notifications API）尚未接入；接入前这里
只声明形状，不做任何网络访问。实现时遵守 Source 协议并产出
SourceEvent(source='github', ...)。
"""

from __future__ import annotations

from ..models import SourceEvent


class GitHubNotificationsSource:
    name = "github"

    def poll(self) -> list[SourceEvent]:
        raise NotImplementedError("GitHub 连接器未接入（TASK-28 D 仅写协议与空实现）")
