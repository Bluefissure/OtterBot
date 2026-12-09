"""Special world FATEs forwarded by the Bird and Sonar relays."""

FATE_GROUPS = (
    ("奥丁", "上古斗神——奥丁", range(196, 208)),
    ("贝希摩斯", "传说的魔兽——贝希摩斯", (505,)),
    ("贝希摩斯", "受伤的魔兽贝希摩斯", (506,)),
    ("夜光花", "太古威胁 夜光花歼灭战", (877, 878, 879)),
    ("长须豹女王", "雷兽女王——长须豹女王", (902,)),
    ("长须豹女王", "逆袭女王——长须豹女王", (903, 904)),
    ("长须豹女王", "幻影女王——长须豹女王", (905, 906, 907)),
    ("雷马", "传说中的雷马——伊克西翁", (1103, 1104, 1105)),
    ("玉藻御前", "九尾妖狐玉藻御前", (1106, 1107, 1108)),
    ("海呱", "灾厄的古塔尼亚之深海讨伐战", (1432,)),
    ("地呱", "激斗畏惧装甲之秘密武器", (1464,)),
    ("大象", "兽道诸神信仰：伪神降临", (1763,)),
    ("小电视", "侵略兵器召回指令：破坏侵略兵器希", (1855,)),
    ("蛇蛇", "蛇王得酷热涅：荒野的死斗", (1871,)),
    ("松鼠", "亩鼠米卡：盛装巡游皆大欢喜", (1922,)),
)

SPECIAL_FATES = {fate_id: (category, name) for category, name, ids in FATE_GROUPS for fate_id in ids}
FATE_NAMES = {fate_id: name for fate_id, (_, name) in SPECIAL_FATES.items()}
FATE_TOPICS = tuple((f"f/+/+/{fate_id}", 0) for fate_id in SPECIAL_FATES)
