"""TASK-28 D: mailbox source — stub only.

依赖邮箱连接器（IMAP/Graph/Gmail 认证与同步）尚未接入；接入前这里只声明
形状，不做任何网络访问。实现时遵守 Source 协议并产出
SourceEvent(source='email', ...)。
"""

from __future__ import annotations

from ..models import SourceEvent


class MailboxSource:
    name = "email"

    def poll(self) -> list[SourceEvent]:
        raise NotImplementedError("邮箱连接器未接入（TASK-28 D 仅写协议与空实现）")
