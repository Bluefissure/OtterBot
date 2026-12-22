"""Opt-in delivery to a group on the official QQ bot API."""

from io import BytesIO


def accepts_event(event):
    return event.source == "sonar" and event.kind == "hunt" and event.full_health


def accepts_rank(rank):
    return rank.endswith("S") and rank[:-1].isdecimal()


def markdown(event, server_name, name, territory_name, image):
    instance = f" · 分线 {event.instance_id}" if event.instance_id else ""
    return (f"**Sonar · S 级狩猎**\n{server_name} · {name}\n"
            f"{territory_name} ({event.map_x:.1f}, {event.map_y:.1f}){instance}\n\n{image}")


class OfficialSender:
    def __init__(self, push, group_id, worlds):
        self.push = push
        self.group_id = group_id
        self.worlds = frozenset(worlds)

    def accepts_event(self, event):
        return accepts_event(event) and event.world_id in self.worlds

    def accepts_hunt(self, hunt):
        return accepts_rank(hunt.rank)

    def send(self, hunt):
        event = hunt.event
        with BytesIO(hunt.image_bytes) as stream:
            image = self.push.image_markdown(stream, hunt.image_url)
        self.push.send(self.group_id, markdown=markdown(
            event, hunt.server_name, hunt.name, hunt.territory_name, image,
        ))
        return 1
