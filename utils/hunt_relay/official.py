"""Opt-in delivery to a group on the official QQ bot API."""

from io import BytesIO


def accepts_event(event):
    if event.kind != "hunt":
        return False
    # Bird sightings carry coordinates, not Sonar's current/max health pair.
    # The MQTT decoder already excludes kills and HP-only updates.
    if event.source == "bird":
        return event.map_x is not None and event.map_y is not None
    return event.source == "sonar" and event.full_health


def accepts_rank(rank):
    return rank.endswith("S") and rank[:-1].isdecimal()


def markdown(event, server_name, name, territory_name, image=None):
    source = {"sonar": "Sonar", "bird": "银山雀"}[event.source]
    instance = f" · 分线 {event.instance_id}" if event.instance_id else ""
    text = (f"**{source} · S 级狩猎**\n{server_name} · {name}\n"
            f"{territory_name} ({event.map_x:.1f}, {event.map_y:.1f}){instance}")
    return f"{text}\n\n{image}" if image else text


class OfficialSender:
    def __init__(self, push, group_id, worlds):
        self.push = push
        self.group_id = group_id
        self.worlds = frozenset(worlds)

    def accepts_event(self, event):
        return event.source == "sonar" and accepts_event(event) and event.world_id in self.worlds

    def accepts_hunt(self, hunt):
        return accepts_rank(hunt.rank)

    def send(self, hunt):
        event = hunt.event
        with BytesIO(hunt.image_bytes) as stream:
            image = self.push.image_markdown(stream)
        self.push.send(self.group_id, markdown=markdown(
            event, hunt.server_name, hunt.name, hunt.territory_name, image,
        ))
        return 1
