"""Opt-in delivery to a group on the official QQ bot API."""

from io import BytesIO


class OfficialSender:
    def __init__(self, push, group_id, worlds):
        self.push = push
        self.group_id = group_id
        self.worlds = frozenset(worlds)

    def accepts_event(self, event):
        return (event.source == "sonar" and event.kind == "hunt" and event.full_health
                and event.world_id in self.worlds)

    def accepts_hunt(self, hunt):
        return hunt.rank.endswith("S") and hunt.rank[:-1].isdecimal()

    def send(self, hunt):
        event = hunt.event
        with BytesIO(hunt.image_bytes) as stream:
            image = self.push.image_markdown(stream, hunt.image_url)
        instance = f" · 分线 {event.instance_id}" if event.instance_id else ""
        markdown = (f"**Sonar · S 级狩猎**\n{hunt.server_name} · {hunt.name}\n"
                    f"{hunt.territory_name} ({event.map_x:.1f}, {event.map_y:.1f}){instance}\n\n{image}")
        self.push.send(self.group_id, markdown=markdown)
        return 1
