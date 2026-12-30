"""CN names and territories: garlandtools.cn/silv/{fates,territories}.json.

Approximate windows from the corresponding FFXIV Community Wiki Respawn
sections (Behold Now Behemoth, Prey Online, A Horse Outside, Omicron Recall:
Killing Order, The Serpentlord Seethes, Mascot Murder). Omit disputed ranges.
"""

from utils.hunt_relay.special_fates import FATE_GROUPS

_RULES = {
    '奥丁': (2, '黑衣森林', '森林出现特殊天气时寻找奥丁。', None),
    '贝希摩斯': (2, '库尔札斯中央高地', '完成第一阶段后追击受伤的贝希摩斯。', (36, 72)),
    '夜光花': (3, '魔大陆阿济兹拉', '超电磁天气出现后寻找夜光花。', (34, 48)),
    '长须豹女王': (3, '龙堡参天高地', '分三阶段出现，留意特殊天气及上一阶段进展。', None),
    '雷马': (4, '基拉巴尼亚湖区', '特殊雷电天气时寻找伊克西翁。', (36, 72)),
    '玉藻御前': (4, '延夏', '完成狐狸系列前置危命后有机会出现。', None),
    '海呱': (5, '黑风海', '推进古塔尼亚系列六场前置危命，中途可能重置。', None),
    '地呱': (5, '珂露西亚岛', '推进工匠与畏惧装甲系列危命。', None),
    '大象': (6, '萨维奈岛', '完成兽道诸神信仰系列两场前置危命。', None),
    '小电视': (6, '天外天垓', '完成与 N-6205 有关的两场前置危命。', (36, 72)),
    '蛇蛇': (7, '夏劳尼荒野', '完成蛇王系列四场前置危命。', (36, 72)),
    '松鼠': (7, '活着的记忆', '完成亩鼠米卡系列两场前置危命。', (36, 72)),
}


def _catalog() -> dict[int, dict]:
    result = {}
    targets: dict[str, int] = {}
    for nickname, name, ids in FATE_GROUPS:
        version, zone, trigger, hours = _RULES[nickname]
        target_id = targets.setdefault(nickname, ids[0])
        for fate_id in ids:
            final = fate_id not in (505, 902, 903, 904)
            if target_id == 196:
                zone = '黑衣森林' + ('中央' if fate_id < 198 else '东部' if fate_id < 201 else
                                 '南部' if fate_id < 205 else '北部') + '林区'
            result[fate_id] = dict(fate_id=fate_id, target_id=target_id, nickname=nickname, name=name,
                                   version=f'{version}.0', final=final, zone=zone, trigger=trigger,
                                   window_min=hours[0] * 3600 if hours and final else None,
                                   window_max=hours[1] * 3600 if hours and final else None)
    return result


CATALOG = _catalog()
