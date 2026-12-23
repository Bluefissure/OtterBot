"""Best-effort, local handoff from an authenticated QQ dispatch (Python 3.9+)."""

import os
import re
import socket


def offer_group_event(app_id: str, event: dict) -> None:
    path = os.getenv('OTTERBOT_GROUP_SOCKET')
    if not path or not os.path.isabs(path):
        return
    kind = event.get('t')
    if kind not in ('GROUP_AT_MESSAGE_CREATE', 'GROUP_ADD_ROBOT', 'GROUP_DEL_ROBOT'):
        return
    data = event.get('d')
    group = data.get('group_openid') if isinstance(data, dict) else None
    if not isinstance(group, str) or not re.fullmatch(r'[a-fA-F0-9]{32}', group):
        return
    # No message, author, claimed owner or credentials leave the bot.
    action = '-' if kind == 'GROUP_DEL_ROBOT' else '+'
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.setblocking(False)
            sock.sendto(f'{action}{app_id}:{group}'.encode('ascii'), path)
    except (OSError, ValueError):
        # A missing worker or full kernel queue must not block a chat reply.
        return
