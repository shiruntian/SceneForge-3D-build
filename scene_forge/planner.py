"""Scene planning: massing layout, prop list and placement.

Each step can point at a different model. If the chosen LLM is unreachable or
returns something unusable we fall back to a deterministic, description-driven
heuristic so the pipeline never dead-ends on a provider.
"""
from __future__ import annotations

import json
import math
import os
import random
import re
from typing import Any

from . import components, png as pngmod, scatter
from .providers import llm

PRIMS = {
    "box", "cylinder", "cone", "sphere", "arch", "wall", "blob", "plane",
    "rock", "foliage", "stairs", "rail", "pole", "terrain", "plateau", "ridge", "slope",
}
MATERIALS = {
    "stone", "moss", "wood", "metal", "plaster", "sand", "foliage", "tile", "glass",
    "brick", "marble", "bronze", "gold", "lacquer", "glazed_tile", "terracotta",
    "concrete", "fabric", "water", "emissive",
}

LAYOUT_SYSTEM = (
    "你是 3D 场景的空间结构规划师。根据场景描述给出可搭建的块面布局（massing）。"
    "只输出 JSON，不要解释，不要 markdown。坐标单位为米，Z 轴向上，相机在 -Y 方向朝 +Y 看。"
    "把场景拆成 6-14 个独立对象，包含地形、建筑、植被和主要道具；"
    "物体尺寸要符合真实比例（人高约 1.7 米），位置落在相机可见范围内（x 约 -14..14，y 约 2..30）。"
)

LAYOUT_SCHEMA = """输出 JSON 结构：
{
  "title": "一句话场景标题",
  "palette": ["#rrggbb", 4 个由暗到亮的配色],
  "camera": {"position": [0, -14, 3.4], "look_at": [0, 8, 2.2], "fov": 48},
  "ground": {"width": 46, "depth": 46, "material": "moss"},
  "metrology": {"horizon": 0.58, "camera_height_m": 1.6},
  "style": "townhouse|rustic|industrial|classical_cn|modern",
  "objects": [
    {"id": "o01", "label": "断裂石墙", "category": "architecture|terrain|foliage|prop|structure",
     "prim": "box|cylinder|cone|sphere|arch|wall|rock|foliage|plane|stairs|rail|pole|terrain|plateau|ridge|slope",
     "pos": [x, y, z], "size": [宽, 厚, 高], "rot": [0, 0, 偏航角], "material": "stone|moss|wood|metal|plaster|sand|foliage|tile|glass|brick|marble|bronze|gold|lacquer|glazed_tile|terracotta|concrete|fabric|water|emissive",
     "detail": "这个物体的外观/材质/破损细节描述，20 字内", "white_block": true}
其中 pos 是物体中心点坐标（米），地面上的物体 z 应等于 size 高度的一半；尺寸不要超过 25 米。
  ]
}"""

PARTS_SYSTEM = (
    "你是 3D 场景的细节道具规划师。根据场景描述和已有块面布局，列出用来丰富细节的零件清单。"
    "除了墙面、室内的陈设，也要规划建筑周边件：栅栏、柴堆、水井、踏脚石、晾衣绳、木桶、"
    "台阶、门廊、招牌、花箱这类能说明「这是有人住的房子」的物件。"
    "只输出 JSON，不要解释。每个零件都要说明放在哪里、怎么用，并绑定到最合适的已有对象。"
)

PARTS_SCHEMA = """输出 JSON 结构：
{
  "parts": [
    {"id": "p01", "name": "铁艺壁灯", "category": "prop",
     "size": [0.3, 0.3, 0.55], "material": "metal",
     "prompt": "生成这个零件用的图像描述，突出形状和材质，20 字内",
     "placement": "挂在正门右侧的石墙上，离地约 2.1 米",
     "anchor": "o02", "offset": [1.2, 0.2, 2.1]}
  ]
}"""


# ------------------------------------------------------------------ utilities
def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def _num(value: Any, default: float) -> float:
    try:
        return float(value)
    except Exception:
        return default


def _vec3(value: Any, default: list[float], lo: float = -80, hi: float = 80) -> list[float]:
    if isinstance(value, (list, tuple)) and len(value) >= 3:
        return [round(_clamp(_num(value[i], default[i]), lo, hi), 3) for i in range(3)]
    return list(default)


def _clean_hex(palette: Any, fallback: list[str]) -> list[str]:
    out = []
    for item in palette or []:
        if isinstance(item, str):
            try:
                pngmod.hex_rgb(item)
                out.append(item if item.startswith("#") else "#" + item)
            except Exception:
                continue
    return (out or fallback)[:6]


# --------------------------------------------------------------- heuristic core
CATEGORY_WORDS: list[tuple[str, list[tuple[str, str, str]]]] = [
    (
        "architecture",
        [
            ("塔", "tower", "box"),
            ("城堡", "城堡主楼", "box"),
            ("教堂", "教堂", "box"),
            ("庙", "庙宇", "box"),
            ("神殿", "神殿", "box"),
            ("宫殿", "宫殿", "box"),
            ("遗迹", "遗迹断墙", "wall"),
            ("废墟", "废墟墙体", "wall"),
            ("断墙", "断墙", "wall"),
            ("石墙", "石墙", "wall"),
            ("围墙", "围墙", "wall"),
            ("城墙", "城墙", "wall"),
            ("门", "拱门", "arch"),
            ("拱", "拱门", "arch"),
            ("桥", "石桥", "arch"),
            ("屋", "木屋", "box"),
            ("房", "房屋", "box"),
            ("楼", "楼体", "box"),
            ("车站", "站台建筑", "box"),
            ("招牌", "招牌", "box"),
            ("平台", "平台", "box"),
            ("台阶", "台阶", "box"),
            ("楼梯", "楼梯", "box"),
        ],
    ),
    (
        "foliage",
        [
            ("树", "树", "foliage"),
            ("林", "树林", "foliage"),
            ("森林", "森林群树", "foliage"),
            ("灌木", "灌木丛", "foliage"),
            ("藤", "藤蔓", "foliage"),
            ("草", "草地", "foliage"),
            ("苔", "苔藓块", "foliage"),
            ("花", "花丛", "foliage"),
            ("蘑菇", "蘑菇群", "foliage"),
        ],
    ),
    (
        "terrain",
        [
            ("山", "山体", "rock"),
            ("岩", "岩石", "rock"),
            ("石", "碎石堆", "rock"),
            ("丘", "土丘", "rock"),
            ("崖", "崖壁", "rock"),
            ("洞", "洞口", "arch"),
            ("瀑布", "瀑布", "plane"),
            ("河", "河道", "plane"),
            ("湖", "湖面", "plane"),
            ("水", "水面", "plane"),
            ("池", "水池", "plane"),
            ("地", "地面起伏", "rock"),
        ],
    ),
    (
        "prop",
        [
            ("桌", "木桌", "box"),
            ("椅", "木椅", "box"),
            ("箱", "木箱", "box"),
            ("桶", "木桶", "cylinder"),
            ("灯", "提灯", "cylinder"),
            ("火", "篝火", "cone"),
            ("旗", "旗帜", "plane"),
            ("车", "车辆", "box"),
            ("船", "小船", "box"),
            ("雕像", "雕像", "cylinder"),
            ("柱", "立柱", "cylinder"),
            ("碑", "石碑", "box"),
            ("货物", "货箱堆", "box"),
            ("集装箱", "集装箱", "box"),
            ("油桶", "油桶", "cylinder"),
            ("管线", "管线", "cylinder"),
            ("线缆", "线缆", "cylinder"),
            ("床", "床铺", "box"),
            ("架", "木架", "box"),
            ("摊", "摊位", "box"),
            ("车架", "车架", "box"),
        ],
    ),
]

DEFAULT_BY_CATEGORY = {
    "architecture": ("遗迹断墙", "wall", "stone"),
    "foliage": ("树丛", "foliage", "foliage"),
    "terrain": ("岩石", "rock", "stone"),
    "prop": ("散落木箱", "box", "wood"),
    "structure": ("框架结构", "box", "metal"),
}

CATEGORY_MATERIAL = {
    "architecture": "stone",
    "foliage": "foliage",
    "terrain": "stone",
    "prop": "wood",
    "structure": "metal",
}

SCENE_KIND_RULES = [
    ("ruins", ("遗迹", "废墟", "荒废", "断墙", "神庙", "古老", "ruin", "abandoned")),
    # an explicit building in the brief wins over "there are trees in the shot"
    ("house", ("房子", "木屋", "小屋", "住宅", "别墅", "民居", "house", "cabin", "cottage", "两层", "双层")),
    ("interior", ("室内", "房间", "大厅", "洞穴内部", "indoor", "room", "hall")),
    ("forest", ("森林", "林", "树", "苔", "jungle", "forest", "苔藓")),
    ("snow", ("雪", "冰", "冬", "snow", "ice", "frost")),
    ("desert", ("沙漠", "荒漠", "沙", "desert", "dune", "废土")),
    ("water", ("湖", "海", "河", "港", "水", "ocean", "harbor", "river", "瀑布")),
    ("urban", ("赛博", "城市", "街道", "霓虹", "工业", "工厂", "站台", "集市", "cyber", "street", "market")),
    ("sky", ("天空", "浮空", "云", "悬崖", "sky", "floating")),
]

# (name, prim, material, size, height band, placement note hint)
PROP_POOLS: dict[str, list[tuple[str, str, str, tuple[float, float, float], str]]] = {
    "ruins": [
        ("碎石堆", "rock", "stone", (1.6, 1.2, 0.5), "散落在断墙根部和道路两侧"),
        ("倾倒石柱", "cylinder", "stone", (0.7, 0.7, 3.2), "倒在主路一侧，一端插入地面"),
        ("破损柱础", "cylinder", "stone", (1.1, 1.1, 0.4), "立在入口道路旁作为路标"),
        ("铁艺壁灯", "cylinder", "metal", (0.3, 0.3, 0.55), "挂在遗迹门侧墙面，离地约 2 米"),
        ("藤蔓覆盖", "foliage", "foliage", (0.9, 0.2, 2.4), "攀附在断墙与拱门上"),
        ("木箱", "box", "wood", (0.8, 0.65, 0.6), "堆在墙角，部分敞开"),
        ("铁栅栏", "plane", "metal", (2.2, 0.1, 1.7), "挡在侧门通道口"),
        ("石阶碎片", "box", "stone", (1.2, 0.8, 0.25), "散在通往主殿的台阶上"),
        ("提灯", "cylinder", "metal", (0.28, 0.28, 0.5), "悬在门洞内侧上方"),
        ("苔藓地毯", "foliage", "moss", (1.8, 1.6, 0.06), "铺在地面低洼处与台阶缝隙"),
    ],
    "forest": [
        ("倒木", "cylinder", "wood", (0.6, 0.6, 4.2), "横在林地小径中间"),
        ("蘑菇群", "foliage", "foliage", (0.5, 0.5, 0.35), "长在树根与倒木背阴面"),
        ("树根盘结", "foliage", "wood", (1.4, 1.4, 0.5), "盘在最大树基部周围"),
        ("苔石", "rock", "moss", (0.9, 0.8, 0.6), "半埋在林地草丛中"),
        ("萤火灯串", "sphere", "metal", (0.12, 0.12, 0.12), "挂在小径两侧树杈之间，约 1.8 米高"),
        ("木桩栅栏", "wall", "wood", (2.6, 0.1, 1.1), "围在小径转折处"),
        ("鸟巢", "sphere", "wood", (0.35, 0.35, 0.3), "卡在低矮树杈上"),
        ("悬挂藤帘", "foliage", "foliage", (1.6, 0.15, 2.2), "垂在画面右侧树冠下"),
        ("碎石小径", "plane", "sand", (2.4, 3.4, 0.02), "从画面前方延伸向林地深处"),
        ("断木架", "box", "wood", (1.3, 0.9, 1.2), "立在树下当作采集架"),
    ],
    "snow": [
        ("积雪堆", "rock", "plaster", (1.8, 1.4, 0.45), "堆在岩石背风面"),
        ("冰凌", "cone", "plaster", (0.25, 0.25, 1.2), "悬在岩壁与屋檐下缘"),
        ("木柴堆", "box", "wood", (0.9, 0.6, 0.55), "靠在外墙墙角"),
        ("暖光灯", "cylinder", "metal", (0.25, 0.25, 0.45), "挂在窗边，离地 2 米"),
        ("雪橇", "box", "wood", (1.4, 0.5, 0.4), "停在门口雪地上"),
        ("雪松", "foliage", "foliage", (1.1, 1.1, 3.4), "立在画面左侧前景"),
        ("石灶", "cylinder", "stone", (0.8, 0.8, 0.5), "在屋外空地上"),
        ("木牌", "plane", "wood", (0.7, 0.06, 0.5), "插在通向主屋的路口"),
    ],
    "desert": [
        ("枯木", "cylinder", "wood", (0.35, 0.35, 2.3), "立在沙丘背脊"),
        ("岩块", "rock", "stone", (1.4, 1.2, 0.9), "半埋在沙中"),
        ("风化石柱", "cylinder", "stone", (0.8, 0.8, 2.6), "立在峡谷入口两侧"),
        ("木棚", "box", "wood", (2.2, 1.6, 0.1), "斜搭在沙丘凹陷处"),
        ("油桶", "cylinder", "metal", (0.55, 0.55, 0.9), "散落在营地边缘"),
        ("货箱", "box", "wood", (0.9, 0.7, 0.6), "堆在棚下"),
        ("绳桩", "cylinder", "wood", (0.18, 0.18, 0.9), "沿道路两侧等距排布"),
        ("沙尘帘", "plane", "sand", (3.0, 0.1, 1.6), "挂在棚架前"),
    ],
    "water": [
        ("木栈道", "box", "wood", (3.4, 1.2, 0.15), "从岸边伸向水面"),
        ("系船桩", "cylinder", "wood", (0.22, 0.22, 1.1), "立在栈道末端"),
        ("浮标", "sphere", "metal", (0.3, 0.3, 0.3), "漂在近岸水面"),
        ("渔网", "plane", "plaster", (1.6, 1.4, 0.08), "晾在栈道栏杆上"),
        ("石块驳岸", "rock", "stone", (2.2, 1.0, 0.6), "沿岸线堆砌"),
        ("芦苇丛", "foliage", "foliage", (1.1, 1.1, 1.5), "长在水岸交界处"),
        ("旧木船", "box", "wood", (2.4, 0.9, 0.6), "半拖上浅滩"),
        ("水桶", "cylinder", "wood", (0.4, 0.4, 0.5), "放在栈道入口"),
    ],
    "urban": [
        ("霓虹招牌", "box", "metal", (0.6, 0.15, 1.8), "挂在入口上方，离地 3 米"),
        ("空调外机", "box", "metal", (0.8, 0.5, 0.6), "挂在侧墙约 2.6 米高"),
        ("线缆束", "cylinder", "metal", (0.06, 0.06, 6.0), "横跨街道连接两侧建筑"),
        ("油桶", "cylinder", "metal", (0.55, 0.55, 0.9), "堆在巷口墙边"),
        ("集装箱", "box", "metal", (2.4, 1.1, 1.2), "靠在建筑侧墙"),
        ("铁皮广告牌", "plane", "metal", (1.6, 0.1, 1.1), "立在街角"),
        ("地面积水", "plane", "tile", (1.8, 1.4, 0.01), "铺在路面凹陷处"),
        ("塑料凳", "box", "plaster", (0.4, 0.4, 0.45), "摆在店门口"),
        ("天线", "cylinder", "metal", (0.05, 0.05, 1.6), "装在屋顶边缘"),
        ("旧轮胎", "cylinder", "stone", (0.35, 0.35, 0.2), "靠墙堆叠"),
    ],
    "interior": [
        ("木桌", "box", "wood", (1.4, 0.8, 0.75), "摆在房间中央"),
        ("木椅", "box", "wood", (0.5, 0.5, 0.9), "靠桌摆放"),
        ("烛台", "cylinder", "metal", (0.12, 0.12, 0.35), "放在桌面与窗台"),
        ("地毯", "plane", "plaster", (2.0, 1.4, 0.01), "铺在桌子下方"),
        ("书架", "box", "wood", (1.2, 0.35, 2.0), "靠在左侧墙面"),
        ("壁炉", "box", "stone", (1.6, 0.5, 1.3), "嵌在正对门的墙里"),
        ("木箱", "box", "wood", (0.7, 0.5, 0.5), "放在墙角"),
        ("吊灯", "sphere", "metal", (0.3, 0.3, 0.3), "悬在桌子上方 2.4 米"),
    ],
    "sky": [
        ("浮空岩", "rock", "stone", (3.0, 2.4, 1.6), "悬在场景上方，下缘长满藤蔓"),
        ("断裂栈桥", "box", "wood", (4.0, 1.1, 0.2), "从崖边探出"),
        ("风向标", "cylinder", "metal", (0.15, 0.15, 1.4), "立在最高处"),
        ("鸟群环", "sphere", "metal", (0.08, 0.08, 0.08), "环绕浮空岩"),
        ("云雾片", "plane", "plaster", (5.0, 3.0, 0.05), "横在岩体下方"),
        ("断绳梯", "plane", "wood", (0.4, 0.1, 2.6), "垂在栈桥末端"),
    ],
}

GENERIC_PARTS = [
    ("散落碎石", "rock", "stone", (0.7, 0.6, 0.3), "沿建筑根部与道路两侧散布"),
    ("木箱", "box", "wood", (0.75, 0.6, 0.55), "靠墙堆放"),
    ("提灯", "cylinder", "metal", (0.25, 0.25, 0.45), "挂在入口内侧，离地 2 米"),
    ("苔藓块", "foliage", "moss", (1.2, 1.0, 0.08), "铺在阴面地面"),
    ("木桶", "cylinder", "wood", (0.45, 0.45, 0.65), "立在角落"),
    ("旗帜", "plane", "plaster", (0.9, 0.06, 0.6), "挂在立面高处"),
]


def scene_kind(description: str) -> str:
    text = (description or "").lower()
    for kind, words in SCENE_KIND_RULES:
        if any(w in text for w in words):
            return kind
    return "ruins"


def describe_keywords(description: str) -> list[str]:
    """Pull the concrete nouns that appear in the brief (longest first)."""
    found: list[str] = []
    for _cat, words in CATEGORY_WORDS:
        for zh, _label, _prim in words:
            if zh in (description or "") and zh not in found:
                found.append(zh)
    return found


# ------------------------------------------------------------------ heuristic

def _corridor_plan(rng) -> list[tuple]:
    """A street reads as a corridor: buildings on both sides, road between, a
    backdrop closing the far end, props hugging the walls. Scattered props on a
    big plane never read as a street."""
    items: list[tuple] = []
    half, depth = 4.4, 5.4
    heights = [10.5, 7.5, 13.0, 8.5]
    widths = [6.5, 5.0, 7.5, 4.5]
    y = 2.2
    for i in range(4):
        w, h = widths[i], heights[i]
        for side in (-1, 1):
            hh = h * (1.0 if side < 0 else rng.uniform(0.78, 0.95))
            items.append((
                "临街建筑" if side < 0 else "店铺楼体",
                "box",
                "plaster" if i % 2 == 0 else "tile",
                (side * (half + depth / 2 + rng.uniform(0.0, 0.35)), y + w / 2, hh / 2),
                (depth, w * rng.uniform(0.92, 1.06), hh),
                round(rng.uniform(-2, 2), 1),
                "沿街立面，窗户与招牌，屋顶有设备",
            ))
        y += w + rng.uniform(0.4, 1.2)

    items.append(("巷尾楼体", "box", "plaster", (0.0, 25.0, 8.0), (16.0, 5.0, 16.0), 0.0, "封住街道尽头"))
    items.append(("街道地面", "plane", "tile", (0.0, 13.0, 0.02), (half * 2.0, 24.0, 0.05), 0.0, "湿沥青路面"))
    for side in (-1, 1):
        items.append(("人行道", "plane", "sand", (side * (half + 0.9), 13.0, 0.12), (1.7, 24.0, 0.14), 0.0, "抬高的人行道"))
    for k, yy in enumerate((5.5, 10.0, 15.5)):
        side = -1 if k % 2 == 0 else 1
        items.append(("悬挑招牌", "box", "metal",
                      (side * (half - 0.55), yy, rng.uniform(4.4, 5.6)),
                      (1.9, 0.16, 0.8), 0.0, "挂在立面外侧的霓虹招牌"))
    for z in (5.8, 6.4):
        items.append(("线缆束", "box", "metal", (0.0, rng.uniform(8.0, 16.0), z),
                      (half * 2.05, 0.06, 0.06), 0.0, "横穿街道的线缆"))

    props = [
        ("木箱", "box", "wood", (0.8, 0.65, 0.6)),
        ("油桶", "cylinder", "metal", (0.55, 0.55, 0.9)),
        ("空调外机", "box", "metal", (0.8, 0.5, 0.6)),
        ("集装箱", "box", "metal", (2.4, 1.1, 1.2)),
        ("提灯", "cylinder", "metal", (0.3, 0.3, 0.5)),
        ("杂物堆", "rock", "stone", (1.0, 0.8, 0.5)),
    ]
    n = 0
    for side in (-1, 1):
        for k in range(3):
            label, prim, mat, size = props[(n + k) % len(props)]
            items.append((
                label, prim, mat,
                (side * (half - size[0] / 2 - 0.2), 5.0 + k * 4.4 + rng.uniform(-0.7, 0.7), size[2] / 2),
                size,
                round(rng.uniform(-22, 22), 1),
                "沿墙堆放",
            ))
            n += 1
    return items


def _house_plan(rng) -> list[tuple]:
    """A two-storey timber cottage as a pile of blocks: plinth, body, upper
    floor setback, gable roof, chimney, door, windows, stairs and furniture."""
    w, d = 5.4, 4.6
    h1, h2 = 2.6, 2.4
    items: list[tuple] = [
        ("石基座", "box", "stone", (0.0, 0.0, 0.18), (w + 0.5, d + 0.5, 0.36), 0.0, "抬高一层地面，防潮"),
        ("一层墙体", "box", "wood", (0.0, 0.0, 0.36 + h1 / 2), (w, d, h1), 0.0, "原木墙体，门窗开洞"),
        ("二层墙体", "box", "wood", (0.0, 0.0, 0.36 + h1 + h2 / 2), (w - 0.3, d - 0.3, h2), 0.0, "略微内收的二层"),
        ("一层屋檐", "box", "wood", (0.0, 0.0, 0.36 + h1 + 0.08), (w + 1.0, d + 1.0, 0.16), 0.0, "挑出的腰檐"),
        ("屋脊", "box", "wood", (0.0, 0.0, 0.36 + h1 + h2 + 0.55), (w - 0.1, 0.25, 1.3), 0.0, "屋脊梁"),
        ("烟囱", "box", "stone", (1.1, -0.9, 0.36 + h1 + h2 + 1.1), (0.55, 0.55, 1.6), 0.0, "砖砌烟囱"),
        ("木门", "box", "wood", (0.0, -d / 2 - 0.06, 0.36 + 1.05), (1.0, 0.12, 2.1), 0.0, "正门，带门框"),
        ("门廊台", "box", "wood", (0.0, -d / 2 - 0.6, 0.36), (1.8, 1.2, 0.2), 0.0, "门前平台"),
        ("楼梯", "box", "wood", (1.4, -d / 2 - 0.7, 0.55), (0.9, 1.6, 0.18), 0.0, "通往二层的外部楼梯"),
        ("窗A", "box", "wood", (-1.4, -d / 2 - 0.05, 0.36 + 1.5), (0.9, 0.1, 0.9), 0.0, "一层前窗"),
        ("窗B", "box", "wood", (1.4, -d / 2 - 0.05, 0.36 + 1.5), (0.9, 0.1, 0.9), 0.0, "一层前窗"),
        ("窗C", "box", "wood", (-1.2, -d / 2 - 0.2, 0.36 + h1 + 1.2), (0.8, 0.1, 0.8), 0.0, "二层前窗"),
        ("窗D", "box", "wood", (1.2, -d / 2 - 0.2, 0.36 + h1 + 1.2), (0.8, 0.1, 0.8), 0.0, "二层前窗"),
        ("室内长桌", "box", "wood", (0.0, 0.3, 0.36 + 0.35), (1.6, 0.9, 0.1), 0.0, "剖面可见的室内家具"),
        ("室内长凳", "box", "wood", (-1.1, 0.3, 0.36 + 0.22), (0.35, 1.5, 0.08), 0.0, "沿墙长凳"),
        ("木箱堆", "box", "wood", (1.5, 1.3, 0.36 + 0.35), (0.7, 0.6, 0.7), 0.0, "墙角木箱"),
    ]
    return items


def _interior_plan(rng) -> list[tuple]:
    """A room is a box you stand inside: floor, back wall, side walls, furniture."""
    room_w, room_d, room_h = 9.0, 8.0, 3.4
    return [
        ("房间地面", "plane", "wood", (0.0, room_d / 2, 0.03), (room_w, room_d, 0.06), 0.0, "室内地板"),
        ("后墙", "wall", "plaster", (0.0, room_d, room_h / 2), (room_w, 0.3, room_h), 0.0, "正对门的主墙"),
        ("左墙", "wall", "plaster", (-room_w / 2, room_d / 2, room_h / 2), (0.3, room_d, room_h), 0.0, "带窗的侧墙"),
        ("右墙", "wall", "plaster", (room_w / 2, room_d / 2, room_h / 2), (0.3, room_d, room_h), 0.0, "靠柜的侧墙"),
        ("天花", "plane", "plaster", (0.0, room_d / 2, room_h), (room_w, room_d, 0.06), 0.0, "裸露横梁的天花"),
        ("木桌", "box", "wood", (0.0, room_d * 0.55, 0.4), (2.2, 1.0, 0.8), 0.0, "房间中央的长桌"),
        ("书架", "box", "wood", (-room_w / 2 + 0.55, room_d / 2, 1.1), (0.5, 2.8, 2.2), 0.0, "靠墙的整排书架"),
        ("壁炉", "box", "stone", (0.0, room_d - 0.35, 0.75), (1.9, 0.6, 1.5), 0.0, "嵌在后墙里的壁炉"),
        ("木箱", "box", "wood", (room_w / 2 - 0.7, room_d - 1.2, 0.35), (0.8, 0.6, 0.7), 12.0, "墙角堆放"),
    ]


def heuristic_layout(description: str, limit: int = 14, seed: int | None = None) -> dict:
    text = description or "雾中山间遗迹"
    kind = scene_kind(text)
    palette = pngmod.palette_from(text)
    rng = random.Random(seed if seed is not None else pngmod.seed_of(text))
    objects: list[dict] = []

    def add(label: str, prim: str, material: str, pos, size, yaw: float = 0.0, detail: str = "") -> None:
        idx = len(objects) + 1
        objects.append(
            {
                "id": f"o{idx:02d}",
                "label": label,
                "category": "structure" if prim in ("wall", "arch", "box") else "prop",
                "prim": prim if prim in PRIMS else "box",
                "pos": [round(float(p), 2) for p in pos],
                "size": [round(max(0.12, float(s)), 2) for s in size],
                "rot": [0.0, 0.0, round(float(yaw), 1)],
                "material": material if material in MATERIALS else "stone",
                "detail": detail,
                "white_block": True,
            }
        )

    # main landmark from the brief
    kind_specs = {
        "ruins": [
            ("遗迹主墙", "wall", "stone", (0, 9, 3.0), (11, 0.7, 6.0), "宽阔的断墙，顶部参差"),
            ("拱门", "arch", "stone", (0, 7.2, 2.6), (3.4, 0.8, 5.2), "半圆拱，砖石砌筑"),
            ("立柱", "cylinder", "stone", (-4.6, 7.6, 2.6), (0.9, 0.9, 5.2), "残存石柱，柱头缺损"),
            ("立柱", "cylinder", "stone", (4.4, 7.4, 2.2), (0.9, 0.9, 4.4), "残存石柱，柱身有裂纹"),
        ],
        "forest": [
            ("巨树", "foliage", "foliage", (-3.2, 9.5, 4.5), (2.6, 2.6, 9.0), "粗壮树干，树冠茂密"),
            ("巨树", "foliage", "foliage", (4.2, 11.0, 4.0), (2.2, 2.2, 8.0), "略细的树干，枝叶垂下"),
            ("倒木", "cylinder", "wood", (0.4, 6.0, 0.4), (0.7, 0.7, 5.5), "横卧在林地小径上"),
            ("苔石", "rock", "moss", (-1.6, 5.2, 0.5), (1.8, 1.5, 1.0), "半埋的苔藓巨石"),
        ],
        "snow": [
            ("木屋", "box", "wood", (0, 10.0, 2.0), (6.0, 4.0, 4.0), "原木小屋，屋顶积雪"),
            ("雪松", "foliage", "foliage", (-5.0, 8.0, 3.0), (1.6, 1.6, 6.0), "覆雪的针叶树"),
            ("冰瀑", "plane", "plaster", (5.6, 12.0, 3.0), (3.0, 0.2, 6.0), "冻结的瀑布"),
            ("雪丘", "rock", "plaster", (-2.4, 6.0, 0.4), (3.6, 2.8, 0.8), "被风塑形的积雪堆"),
        ],
        "desert": [
            ("峡谷岩壁", "rock", "stone", (-6.0, 12.0, 4.0), (4.0, 8.0, 8.0), "层理分明的砂岩"),
            ("峡谷岩壁", "rock", "stone", (6.0, 12.0, 4.0), (4.0, 8.0, 8.0), "背光的阴影面"),
            ("枯树", "cylinder", "wood", (-1.2, 7.0, 1.4), (0.4, 0.4, 2.8), "干枯的树干与枝条"),
            ("沙丘", "rock", "sand", (2.0, 15.0, 0.5), (8.0, 6.0, 1.0), "沙丘起伏的背脊"),
        ],
        "water": [
            ("水面", "plane", "tile", (0, 14.0, -0.05), (40, 20, 0.05), "平静的浅水"),
            ("木栈道", "box", "wood", (0, 7.0, 0.5), (3.0, 9.0, 0.3), "通向水面的栈道"),
            ("岸边礁石", "rock", "stone", (-5.0, 9.0, 0.6), (3.0, 2.4, 1.2), "潮水冲刷的礁石"),
            ("芦苇丛", "foliage", "foliage", (5.0, 8.5, 0.9), (2.2, 1.8, 1.8), "沿水岸生长"),
        ],
        "urban": [
            ("临街建筑", "box", "plaster", (-5.0, 12.0, 4.5), (6.0, 6.0, 9.0), "多层楼体，窗户密集"),
            ("临街建筑", "box", "plaster", (5.5, 13.0, 3.5), (6.0, 6.0, 7.0), "较低的建筑，屋顶有设备"),
            ("路面", "plane", "tile", (0, 10.0, 0.0), (26, 26, 0.05), "沥青路面与排水沟"),
            ("巷口招牌", "box", "metal", (-2.4, 6.6, 3.2), (1.6, 0.15, 1.6), "悬挑的霓虹招牌"),
        ],
        "interior": [
            ("房间", "box", "plaster", (0, 8.0, 2.2), (9.0, 8.0, 4.4), "四面围合的房间体量"),
            ("壁炉", "box", "stone", (0, 11.8, 0.7), (1.8, 0.6, 1.4), "嵌在墙内的壁炉"),
            ("长桌", "box", "wood", (0, 8.0, 0.4), (2.4, 1.1, 0.8), "房间中央的长桌"),
            ("书架", "box", "wood", (-4.3, 8.0, 1.0), (0.4, 3.0, 2.0), "靠墙的整排书架"),
        ],
        "sky": [
            ("浮空岩", "rock", "stone", (0, 12.0, 6.0), (10.0, 8.0, 3.0), "悬浮的巨型岩体"),
            ("栈桥", "box", "wood", (-4.0, 8.0, 1.2), (6.0, 1.2, 0.2), "从岩体延伸出的木桥"),
            ("崖壁", "rock", "stone", (6.0, 16.0, 4.0), (6.0, 6.0, 8.0), "远处的崖壁"),
            ("云海", "plane", "plaster", (0, 20.0, 1.0), (50, 30, 0.1), "翻涌的云层"),
        ],
    }
    if kind == "urban":
        for item in _corridor_plan(rng):
            if len(objects) >= limit:
                break
            add(*item)
    elif kind == "interior":
        for item in _interior_plan(rng):
            if len(objects) >= limit:
                break
            add(*item)
    elif kind == "house":
        for item in _house_plan(rng):
            if len(objects) >= limit:
                break
            add(*item)
    else:
        for label, prim, material, pos, size, detail in kind_specs.get(kind, kind_specs["ruins"]):
            add(label, prim, material, pos, size, detail=detail)

    # keyword-driven objects from the brief (street/room plans are already complete)
    for zh in ([] if kind in ("urban", "interior") else describe_keywords(text)):
        if len(objects) >= limit:
            break
        for cat, words in CATEGORY_WORDS:
            match = next((w for w in words if w[0] == zh), None)
            if not match:
                continue
            _zh, label, prim = match
            if prim == "foliage":
                size = (round(rng.uniform(1.2, 2.6), 2),) * 2 + (round(rng.uniform(2.6, 6.5), 2),)
                pos = (round(rng.uniform(-8, 8), 2), round(rng.uniform(5, 18), 2), round(size[2] / 2, 2))
            elif cat == "architecture" and prim in ("box", "wall", "arch"):
                # a building mentioned in the brief must be building-sized, not a
                # 0.7 m crate: this is what made "木屋" a shoebox
                size = (round(rng.uniform(4.5, 8.0), 2), round(rng.uniform(3.6, 6.5), 2),
                        round(rng.uniform(3.0, 8.0), 2))
                pos = (round(rng.uniform(-6, 6), 2), round(rng.uniform(6, 14), 2), round(size[2] / 2, 2))
            elif cat == "terrain":
                size = (round(rng.uniform(2.4, 5.0), 2), round(rng.uniform(2.0, 4.4), 2), round(rng.uniform(0.8, 2.4), 2))
                pos = (round(rng.uniform(-9, 9), 2), round(rng.uniform(8, 22), 2), round(size[2] / 2, 2))
            else:
                size = (round(rng.uniform(0.6, 2.2), 2), round(rng.uniform(0.4, 1.6), 2), round(rng.uniform(0.5, 2.0), 2))
                pos = (round(rng.uniform(-7, 7), 2), round(rng.uniform(3, 14), 2), round(size[2] / 2, 2))
            add(label, prim, CATEGORY_MATERIAL.get(cat, "stone"), pos, size,
                yaw=round(rng.uniform(-25, 25), 1), detail=f"由描述中的「{zh}」推导")
            break

    # loose scenes get a couple of foreground fillers; street/room plans are already complete
    if kind not in ("urban", "interior", "house"):
        for fill in [
            ("前景岩石", "rock", "stone", (-3.4, 3.2, 0.3), (1.6, 1.2, 0.6)),
            ("小路", "plane", "sand", (0.6, 6.0, 0.02), (2.6, 14.0, 0.04)),
            ("散落碎片", "rock", "stone", (2.6, 4.4, 0.15), (0.8, 0.7, 0.3)),
        ]:
            if len(objects) < limit:
                add(*fill, detail="填充前景体量，增强纵深")

    # ground and camera follow the actual content instead of a fixed 46 m plane
    xs, ys = [], []
    for o in objects:
        hw, hd = o["size"][0] / 2.0, o["size"][1] / 2.0
        xs += [o["pos"][0] - hw, o["pos"][0] + hw]
        ys += [o["pos"][1] - hd, o["pos"][1] + hd]
    cx = (min(xs) + max(xs)) / 2.0 if xs else 0.0
    cy = (min(ys) + max(ys)) / 2.0 if ys else 9.0
    span_x = (max(xs) - min(xs)) if xs else 20.0
    span_y = (max(ys) - min(ys)) if ys else 20.0

    if kind == "urban":
        camera = {"position": [1.5, -7.0, 2.6], "look_at": [0.3, 15.0, 2.5], "fov": 52}
        ground = {"width": max(26.0, span_x + 10.0), "depth": max(34.0, span_y + 12.0),
                  "material": "tile", "center": [round(cx, 1), round(cy, 1)]}
    elif kind == "house":
        camera = {"position": [6.2, -7.4, 3.1], "look_at": [0.0, 0.0, 2.3], "fov": 46}
        ground = {"width": max(16.0, span_x + 6.0), "depth": max(16.0, span_y + 6.0),
                  "material": "sand", "center": [0.0, 0.0]}
    elif kind == "interior":
        camera = {"position": [0.0, -2.4, 1.7], "look_at": [0.0, 5.5, 1.5], "fov": 62}
        ground = {"width": max(14.0, span_x + 4.0), "depth": max(14.0, span_y + 4.0),
                  "material": "wood", "center": [round(cx, 1), round(cy, 1)]}
    else:
        camera = {"position": [round(cx + span_x * 0.12, 2), round(cy - span_y * 0.72, 2), 3.2],
                  "look_at": [round(cx, 2), round(cy, 2), 2.2], "fov": 50}
        ground = {"width": max(34.0, span_x + 18.0), "depth": max(34.0, span_y + 18.0),
                  "material": "moss" if kind in ("ruins", "forest") else "sand",
                  "center": [round(cx, 1), round(cy, 1)]}

    kept = objects[: max(1, limit)]
    # the heuristic path used to return no shells at all, so every offline run
    # skipped the parametric architecture that makes a scene read as buildings
    shells = _extract_shells(kept)
    style = components.style_for(text)
    for shell in shells:
        shell["style"] = style
    for obj in kept:
        if str(obj.get("prim")) == "foliage":
            obj["species"] = scatter.primary_species(str(obj.get("label") or ""), "tree")
            # Keep 0 when unspecified so scatter.plan() computes area-based grove density
            if obj.get("count") is not None:
                obj["count"] = max(0, int(obj.get("count") or 0))
    return {
        "style": style,
        "metrology": _clean_metrology(None),
        "title": (text[:24] or "未命名场景"),
        "palette": palette,
        "camera": camera,
        "ground": ground,
        "objects": kept,
        "details": [],
        "shells": shells,
        "shell": shells[0] if len(shells) == 1 else None,
        "source": "heuristic",
        "note": "未使用大模型（规划器为启发式），可在设置中启用 Ollama 或云端模型后重新生成",
    }


PRIM_BY_LABEL = [
    (("树", "藤", "苔", "林", "草", "花", "叶", "灌木", "蘑菇"), "foliage"),
    (("石", "岩", "山", "丘", "崖", "矿"), "rock"),
    (("门", "拱", "桥", "洞"), "arch"),
    (("柱", "桶", "灯", "管", "罐", "烛", "杆"), "cylinder"),
    (("旗", "布", "路", "水面", "地", "板", "面", "网"), "plane"),
    (("箱", "桌", "椅", "屋", "房", "楼", "墙", "碑", "架", "台", "车", "船", "柜", "床"), "box"),
]


def _sane_prim(label: str, prim: str) -> str:
    if prim in PRIMS and prim not in ("blob",):
        # keep declared primitive unless the label clearly contradicts it
        for words, forced in PRIM_BY_LABEL:
            if any(w in label for w in words) and forced != prim:
                if forced == "cylinder" and prim in ("box", "plane", "wall", "cone"):
                    return "cylinder"
        return prim
    for words, forced in PRIM_BY_LABEL:
        if any(w in label for w in words):
            return forced
    return "box"


def _sane_size(label: str, category: str, size: list[float]) -> list[float]:
    w, d, h = [max(0.1, float(v)) for v in size]
    tall = any(k in label for k in ("塔", "树", "柱", "楼", "墙", "拱", "门", "山", "崖"))
    if category in ("architecture", "structure"):
        w, d, h = min(w, 24), min(d, 18), min(h, 26)
        if h < 1.2:
            h = 3.0
    elif category == "terrain":
        w, d, h = min(w, 30), min(d, 30), min(h, 16)
    elif category == "foliage":
        w, d = min(w, 8), min(d, 8)
        h = max(h, 1.6)
        h = min(h, 22)
    else:
        w, d, h = min(w, 4), min(d, 4), min(h, 4.5)
    if h < 0.15:
        h = 0.15
    return [round(w, 2), round(d, 2), round(h, 2)]


def _matches_head_noun(label: str, keywords: tuple[str, ...]) -> bool:
    """True when a structural keyword names the object itself rather than a
    locational prefix such as '屋檐下长木凳' or '门前石灯笼'."""
    loc_markers = ("下", "上", "前", "后", "旁", "侧", "边", "角", "里", "内", "外", "中", "的")
    for k in keywords:
        idx = label.find(k)
        if idx < 0:
            continue
        tail = label[idx + len(k):]
        # Followed by a locational marker plus another noun -> modifier, not the object
        if len(tail) >= 2 and tail[0] in loc_markers:
            continue
        return True
    return False


def _sane_slab_sizes(objects: list[dict]) -> None:
    """The vision model returns 3 m thick roofs and 3 m tall "platforms".
    Clamp flat/vertical structural parts by what their label actually is,
    without flattening furniture/props that merely mention a location."""
    horizontal = ("屋顶", "挑檐", "屋檐", "地板", "楼板", "层板", "平台", "露台", "地台", "天花", "坡屋顶")
    vertical = ("墙", "幕墙", "玻璃", "窗", "隔断", "格栅", "门")
    rail = ("栏杆", "护栏", "扶手")
    col = ("立柱", "柱子", "支撑柱", "杆")
    non_structural_cats = {"prop", "furniture", "foliage", "natural", "vegetation", "character", "vehicle"}
    for o in objects:
        if str(o.get("category") or "").strip().lower() in non_structural_cats:
            continue
        label = str(o.get("label") or "")
        size = [float(v) for v in (o.get("size") or [1, 1, 1])]
        pos = [float(v) for v in (o.get("pos") or [0, 0, 0])]
        if _matches_head_noun(label, horizontal):
            # a floor/roof/terrace is flat: thickness lives on Z
            size[2] = min(size[2], 0.4)
            if size[2] < 0.12:
                size[2] = 0.12
        elif _matches_head_noun(label, rail):
            size[1] = min(size[1], 0.12)
            size[2] = min(max(size[2], 0.9), 1.2)
        elif _matches_head_noun(label, col):
            size[0] = min(max(size[0], 0.2), 0.45)
            size[1] = min(max(size[1], 0.2), 0.45)
        elif _matches_head_noun(label, vertical):
            # a wall/glass panel is thin horizontally, tall vertically
            thin_axis = 0 if size[0] <= size[1] else 1
            size[thin_axis] = min(size[thin_axis], 0.2)
        o["size"] = [round(v, 2) for v in size]
        o["pos"] = [round(v, 2) for v in pos]


def _stack_objects(objects: list[dict]) -> None:
    """Snap stacked parts (upper floor, roof, terrace) onto the piece below so
    the massing reads as one building instead of floating slabs."""
    arch = [o for o in objects if o.get("prim") in ("box", "wall", "arch")]
    for o in arch:
        size = o.get("size") or [1, 1, 1]
        pos = o.get("pos") or [0, 0, 0]
        bottom = float(pos[2]) - float(size[2]) / 2.0
        if bottom <= 0.25:
            continue
        best_top = None
        for b in arch:
            if b is o:
                continue
            bs = b.get("size") or [1, 1, 1]
            bp = b.get("pos") or [0, 0, 0]
            top = float(bp[2]) + float(bs[2]) / 2.0
            if abs(float(pos[0]) - float(bp[0])) >= (float(size[0]) + float(bs[0])) * 0.5:
                continue
            if abs(float(pos[1]) - float(bp[1])) >= (float(size[1]) + float(bs[1])) * 0.5:
                continue
            if top > bottom + 0.05:
                continue
            if best_top is None or top > best_top:
                best_top = top
        if best_top is not None and bottom - best_top < 1.5:
            pos[2] = round(best_top + float(size[2]) / 2.0, 2)
            o["pos"] = [round(v, 2) for v in pos]


def _align_floors(objects: list[dict]) -> None:
    """An upper floor that is wider than the one below reads as a mistake, not as
    architecture: clamp it to the lower footprint."""
    arch = [o for o in objects if o.get("prim") in ("box", "wall", "arch")]
    for o in arch:
        size = [float(v) for v in (o.get("size") or [1, 1, 1])]
        pos = [float(v) for v in (o.get("pos") or [0, 0, 0])]
        bottom = pos[2] - size[2] / 2.0
        below = None
        for b in arch:
            if b is o:
                continue
            bs = [float(v) for v in (b.get("size") or [1, 1, 1])]
            bp = [float(v) for v in (b.get("pos") or [0, 0, 0])]
            top = bp[2] + bs[2] / 2.0
            if abs(top - bottom) > 0.35:
                continue
            if abs(pos[0] - bp[0]) > (size[0] + bs[0]) * 0.35:
                continue
            if abs(pos[1] - bp[1]) > (size[1] + bs[1]) * 0.35:
                continue
            below = (bs, bp)
        if not below:
            continue
        bs, bp = below
        if size[0] > bs[0] * 1.05:
            size[0] = round(bs[0], 2)
            pos[0] = bp[0]
        if size[1] > bs[1] * 1.05:
            size[1] = round(bs[1], 2)
            pos[1] = bp[1]
        o["size"] = [round(v, 2) for v in size]
        o["pos"] = [round(v, 2) for v in pos]


STRUCT_WORDS = ("墙", "楼板", "屋顶", "基座", "地面", "栏杆", "梁", "柱", "平台", "托板", "踏")
SLAB_WORDS = ("楼板", "屋顶", "平台", "基座", "地面", "托板")
WALL_WORDS = ("墙", "格栅", "幕墙")


def _storey_bands(bottoms_tops: list[tuple[float, float]]) -> list[list[float]]:
    """Cluster wall vertical extents into storeys by overlap, not by top gaps:
    a two-storey house must produce two bands, never three."""
    bands: list[list[float]] = []
    for bottom, top in sorted(bottoms_tops):
        placed = False
        for band in bands:
            overlap = min(band[1], top) - max(band[0], bottom)
            shortest = max(0.1, min(band[1] - band[0], top - bottom))
            if overlap > shortest * 0.5:
                band[0] = min(band[0], bottom)
                band[1] = max(band[1], top)
                placed = True
                break
        if not placed:
            bands.append([bottom, top])
    return bands


def _reconcile_structure(objects: list[dict]) -> None:
    """Assembly pass: independent vision boxes never line up on their own.
    Group the structural parts into storeys, give the shell one footprint, one
    wall thickness and coherent storey heights, then rebuild walls and slabs."""
    struct = [o for o in objects if any(k in str(o.get("label") or "") for k in STRUCT_WORDS)]
    if len(struct) < 3:
        return
    walls = [o for o in struct if any(k in str(o.get("label") or "") for k in WALL_WORDS)]
    slabs = [o for o in struct if any(k in str(o.get("label") or "") for k in SLAB_WORDS)]
    if len(walls) < 2:
        return

    left = min(o["pos"][0] - o["size"][0] / 2 for o in walls)
    right = max(o["pos"][0] + o["size"][0] / 2 for o in walls)
    back = min(o["pos"][1] - o["size"][1] / 2 for o in walls)
    front = max(o["pos"][1] + o["size"][1] / 2 for o in walls)
    width = max(3.0, right - left)
    depth = max(3.0, front - back)
    cx, cy = (left + right) / 2.0, (back + front) / 2.0
    thick = 0.22

    bands = _storey_bands([
        (round(o["pos"][2] - o["size"][2] / 2, 2), round(o["pos"][2] + o["size"][2] / 2, 2))
        for o in walls
    ])
    if not bands:
        return
    base, roof = bands[0][0], bands[-1][1]

    # snap every wall onto one of the four sides with a common thickness
    for w in walls:
        px, py = w["pos"][0], w["pos"][1]
        sx, sy = w["size"][0], w["size"][1]
        if sx >= sy:
            near_back = abs(py - back) < abs(py - front)
            w["pos"] = [round(cx, 2), round(back if near_back else front, 2), w["pos"][2]]
            w["size"] = [round(width, 2), thick, round(min(max(w["size"][2], 2.2), 4.2), 2)]
        else:
            near_left = abs(px - left) < abs(px - right)
            w["pos"] = [round(left if near_left else right, 2), round(cy, 2), w["pos"][2]]
            w["size"] = [thick, round(depth, 2), round(min(max(w["size"][2], 2.2), 4.2), 2)]

    def _slab(z_center: float, tag: str, over: float = 0.0) -> dict:
        return {
            "label": tag, "prim": "box", "category": "architecture",
            "size": [round(width + over, 2), round(depth + over, 2), 0.24],
            "pos": [round(cx, 2), round(cy, 2), round(z_center, 2)],
            "rot": [0, 0, 0], "material": "wood", "detail": "装配阶段补齐的结构板",
            "white_block": True,
        }

    # Preserve non-wall/non-slab structural parts (columns, beams, railings, steps)
    reconciled_ids = {id(o) for o in walls} | {id(o) for o in slabs}
    keep = [o for o in objects if id(o) not in reconciled_ids]
    new_parts: list[dict] = []

    def _has_slab_near(z: float, tol: float = 0.45) -> bool:
        return any(abs(float(o.get("pos", [0, 0, 0])[2]) - z) < tol for o in slabs)

    if not _has_slab_near(base - 0.12, 0.6):
        new_parts.append(_slab(base - 0.12, "基座板"))
    for i, band in enumerate(bands[:-1]):
        if not _has_slab_near(band[1]):
            new_parts.append(_slab(band[1], f"{i + 1} 层楼板"))
    if not _has_slab_near(roof + 0.12, 0.8):
        new_parts.append(_slab(roof + 0.12, "屋面板", over=0.7))

    sides = set()
    for w in walls:
        if w["size"][0] > w["size"][1]:
            sides.add("back" if abs(w["pos"][1] - back) < 0.4 else "front")
        else:
            sides.add("left" if abs(w["pos"][0] - left) < 0.4 else "right")
    for i, band in enumerate(bands):
        z0, z1 = band[0], band[1]
        h = max(1.6, min(4.2, z1 - z0))
        zc = z0 + h / 2
        for side in ("back", "front", "left", "right"):
            if side in sides:
                continue
            if side in ("back", "front"):
                new_parts.append({
                    "label": f"{i + 1} 层{'后' if side == 'back' else '前'}墙",
                    "prim": "wall", "category": "architecture",
                    "size": [round(width, 2), thick, round(h, 2)],
                    "pos": [round(cx, 2), round(back if side == "back" else front, 2), round(zc, 2)],
                    "rot": [0, 0, 0], "material": "wood", "white_block": True,
                })
            else:
                new_parts.append({
                    "label": f"{i + 1} 层{'左' if side == 'left' else '右'}墙",
                    "prim": "wall", "category": "architecture",
                    "size": [thick, round(depth, 2), round(h, 2)],
                    "pos": [round(left if side == "left" else right, 2), round(cy, 2), round(zc, 2)],
                    "rot": [0, 0, 0], "material": "wood", "white_block": True,
                })
    objects[:] = keep + walls + slabs + new_parts


def _wall_rect(o: dict) -> tuple[float, float, float, float]:
    sx, sy = float(o["size"][0]), float(o["size"][1])
    px, py = float(o["pos"][0]), float(o["pos"][1])
    return (px - sx / 2, px + sx / 2, py - sy / 2, py + sy / 2)


def _rect_gap(a, b) -> float:
    dx = max(0.0, max(a[0], b[0]) - min(a[1], b[1]))
    dy = max(0.0, max(a[2], b[2]) - min(a[3], b[3]))
    return math.hypot(dx, dy)


def _cluster_walls(walls: list[dict], gap: float = 1.6) -> list[list[dict]]:
    """Group walls that belong to the same building, so a street with three
    houses becomes three shells instead of one nonsense box."""
    rects = {id(w): _wall_rect(w) for w in walls}
    parent = {id(w): id(w) for w in walls}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for i, a in enumerate(walls):
        for b in walls[i + 1:]:
            if _rect_gap(rects[id(a)], rects[id(b)]) <= gap:
                ra, rb = find(id(a)), find(id(b))
                if ra != rb:
                    parent[rb] = ra
    groups: dict[int, list[dict]] = {}
    for w in walls:
        groups.setdefault(find(id(w)), []).append(w)
    return list(groups.values())


BODY_WORDS = ("楼", "建筑", "屋", "房", "塔", "仓", "殿", "厅", "馆", "厂", "教堂", "庙")


def _facade_openings(shell: dict, seed: int = 0) -> list[dict]:
    """A building without openings is a blind box, so a synthesized shell gets a
    regular window grid and a front door instead of four solid walls."""
    rng = random.Random(seed or 1)
    openings: list[dict] = []
    width, depth = float(shell["width"]), float(shell["depth"])
    for storey, h in enumerate(shell.get("storeys") or [3.0]):
        wh = min(1.55, max(1.0, h * 0.45))
        sill = min(0.95, max(0.35, h - wh - 0.45))
        for side, span in (("front", width), ("back", width), ("left", depth), ("right", depth)):
            count = max(1, int((span - 1.4) / 3.2))
            step = span / (count + 1)
            for i in range(count):
                along = round(-span / 2 + step * (i + 1), 2)
                if storey == 0 and side == "front" and i == count // 2:
                    openings.append({"side": side, "along": along, "width": 1.25,
                                     "height": round(min(2.3, h - 0.5), 2), "sill": 0.0, "storey": storey})
                    continue
                openings.append({
                    "side": side, "along": along,
                    "width": round(min(1.45, max(0.7, step * 0.55)), 2),
                    "height": round(wh * rng.uniform(0.94, 1.06), 2),
                    "sill": round(sill, 2), "storey": storey,
                })
    return openings[:72]


def _shell_from_body(body: dict) -> dict | None:
    """Turn a massing block into a real building shell (storeys + window grid)."""
    size = [float(v) for v in (body.get("size") or [1, 1, 1])[:3]]
    width, depth, height = size[0], size[1], size[2]
    if min(width, depth) < 2.5 or height < 2.6:
        return None
    pos = body.get("pos") or [0, 0, 0]
    base = round(float(pos[2]) - height / 2, 2)
    storeys: list[float] = []
    left = height
    while left > 0.15 and len(storeys) < 6:
        take = min(3.4, left)
        if left - take < 2.2:
            take = left
        storeys.append(round(max(2.2, take), 2))
        left -= take
    shell = {
        "cx": round(float(pos[0]), 2),
        "cy": round(float(pos[1]), 2),
        "width": round(width, 2),
        "depth": round(depth, 2),
        "base_z": base,
        "storeys": storeys,
        "wall": 0.24,
        "roof": "gable" if depth >= 3.5 else "flat",
        "roof_rise": round(min(2.2, max(0.7, depth * 0.26)), 2),
        "from": "body",
        # which massing block this shell replaces: step 3 must not pay the GPU
        # to generate a mesh the shell already builds
        "source_id": str(body.get("id") or ""),
    }
    shell["openings"] = _facade_openings(shell, seed=pngmod.seed_of(str(body.get("id") or body.get("label"))))
    return shell


def _extract_shells(objects: list[dict], max_footprint: float = 45.0) -> list[dict]:
    """One shell spec per detached building. Walls that form a small closed
    group become parametric architecture; anything huge or shapeless (streets,
    interiors without a perimeter) is left to the per-object path, so a new
    scene type degrades instead of breaking."""
    walls = [o for o in objects if any(k in str(o.get("label") or "") for k in WALL_WORDS)]
    shells: list[dict] = []
    for cluster in (_cluster_walls(walls) if len(walls) >= 2 else []):
        if len(cluster) < 2:
            continue
        left = min(_wall_rect(o)[0] for o in cluster)
        right = max(_wall_rect(o)[1] for o in cluster)
        back = min(_wall_rect(o)[2] for o in cluster)
        front = max(_wall_rect(o)[3] for o in cluster)
        width, depth = right - left, front - back
        if max(width, depth) > max_footprint or min(width, depth) < 1.2:
            continue
        cx, cy = round((left + right) / 2.0, 2), round((back + front) / 2.0, 2)
        bands = _storey_bands([
            (round(o["pos"][2] - o["size"][2] / 2, 2), round(o["pos"][2] + o["size"][2] / 2, 2))
            for o in cluster
        ])
        if not bands:
            continue
        # a house has 1-3 storeys: collapse the tail instead of stacking slabs
        heights = [max(2.2, min(3.8, b[1] - b[0])) for b in bands]
        while len(heights) > 3:
            heights[-2] = min(3.8, heights[-2] + heights[-1])
            heights.pop()
        base = round(bands[0][0], 2)
        openings = []
        for o in objects:
            label = str(o.get("label") or "")
            if not any(k in label for k in ("玻璃", "窗", "门")):
                continue
            size = [float(v) for v in (o.get("size") or [1, 1, 1])]
            pos = [float(v) for v in (o.get("pos") or [0, 0, 0])]
            if not (left - 2 <= pos[0] <= right + 2 and back - 2 <= pos[1] <= front + 2):
                continue
            gaps = {"front": abs(pos[1] - front), "back": abs(pos[1] - back),
                    "left": abs(pos[0] - left), "right": abs(pos[0] - right)}
            side = min(gaps, key=gaps.get)
            if gaps[side] > max(0.9, size[1] * 0.5 + 0.5):
                continue
            along = round(pos[0] - cx, 2) if side in ("front", "back") else round(pos[1] - cy, 2)
            span = size[0] if side in ("front", "back") else size[1]
            h = max(0.6, min(float(size[2] or 2.0), max(heights)))
            idx = 0
            z_base = base
            for i, sh in enumerate(heights):
                if pos[2] - h / 2 >= z_base - 0.2:
                    idx = i
                z_base += sh
            idx = min(idx, len(heights) - 1)
            storey_base = base + sum(heights[:idx])
            openings.append({
                "side": side, "along": along,
                "width": round(max(0.5, min(float(span), 3.0)), 2),
                "height": round(h, 2),
                "sill": round(max(0.0, min(heights[idx] - 0.7, pos[2] - h / 2 - storey_base)), 2),
                "storey": idx,
            })
        slopes = [o for o in objects if any(k in str(o.get("label") or "") for k in ("斜面", "坡", "山墙"))]
        roof = "gable" if slopes or (depth >= 4.0 and width >= 4.0) else "flat"
        shells.append({
            "cx": cx, "cy": cy, "width": round(max(2.4, width), 2), "depth": round(max(2.4, depth), 2),
            "base_z": base, "storeys": [round(h, 2) for h in heights],
            "wall": 0.24, "roof": roof,
            "roof_rise": round(min(2.2, max(0.7, depth * 0.28)), 2),
            "openings": openings[:18],
        })
    # buildings the vision model described as plain blocks (no wall parts) still
    # deserve real architecture: derive a shell per large body, biggest first
    def _covered(x: float, y: float) -> bool:
        for s in shells:
            if (abs(x - float(s["cx"])) <= float(s["width"]) / 2 + 1.2
                    and abs(y - float(s["cy"])) <= float(s["depth"]) / 2 + 1.2):
                return True
        return False

    bodies = [
        o for o in objects
        if any(k in str(o.get("label") or "") for k in BODY_WORDS)
        and str(o.get("prim") or "box") in ("box", "wall")
        and min(float(v) for v in (o.get("size") or [1, 1, 1])[:2]) >= 2.5
    ]
    bodies.sort(key=lambda o: -float(o["size"][0]) * float(o["size"][1]) * float(o["size"][2]))
    added = 0  # cap so a dense skyline cannot triple the build time
    for body in bodies:
        if added >= 3:
            break
        if _covered(float(body["pos"][0]), float(body["pos"][1])):
            continue
        shell = _shell_from_body(body)
        if not shell:
            continue
        shells.append(shell)
        added += 1
    if shells:
        return shells
    return _shells_from_bodies(objects)


def _shells_from_bodies(objects: list[dict], max_footprint: float = 45.0) -> list[dict]:
    """Layouts often describe a building as one block plus a roof, without any
    wall parts. Turn the biggest such block into a shell so the scene still
    gets walls that close, a floor and a roof."""
    bodies = [
        o for o in objects
        if any(k in str(o.get("label") or "") for k in ("主体", "屋", "房", "楼", "建筑", "仓", "塔", "殿", "厅"))
        and str(o.get("prim") or "box") in ("box", "wall")
        and min(float(v) for v in (o.get("size") or [1, 1, 1])) > 1.2
    ]
    if not bodies:
        return []
    body = max(bodies, key=lambda o: float(o["size"][0]) * float(o["size"][1]) * float(o["size"][2]))
    width, depth, height = (float(v) for v in body["size"][:3])
    if max(width, depth) > max_footprint or min(width, depth) < 1.2:
        return []
    cx, cy = float(body["pos"][0]), float(body["pos"][1])
    base = round(float(body["pos"][2]) - height / 2, 2)
    if height > 5.0:
        storeys = [round(height / 2, 2), round(height / 2, 2)]
    else:
        storeys = [round(max(2.2, min(3.8, height)), 2)]
    left, right = cx - width / 2, cx + width / 2
    back, front = cy - depth / 2, cy + depth / 2
    openings = []
    for o in objects:
        label = str(o.get("label") or "")
        if not any(k in label for k in ("门", "窗", "玻璃")):
            continue
        size = [float(v) for v in (o.get("size") or [1, 1, 1])]
        pos = [float(v) for v in (o.get("pos") or [0, 0, 0])]
        gaps = {"front": abs(pos[1] - front), "back": abs(pos[1] - back),
                "left": abs(pos[0] - left), "right": abs(pos[0] - right)}
        side = min(gaps, key=gaps.get)
        if gaps[side] > max(1.0, size[1] * 0.5 + 0.6):
            continue
        along = round(pos[0] - cx, 2) if side in ("front", "back") else round(pos[1] - cy, 2)
        h = max(0.8, min(float(size[2]), max(storeys)))
        idx = min(len(storeys) - 1, max(0, int((pos[2] - base) // max(storeys[0], 2.2))))
        storey_base = base + sum(storeys[:idx])
        openings.append({
            "side": side, "along": along,
            "width": round(max(0.6, min(float(max(size[0], size[1])), 3.0)), 2),
            "height": round(h, 2),
            "sill": round(max(0.0, min(storeys[idx] - 0.6, pos[2] - h / 2 - storey_base)), 2),
            "storey": idx,
        })
    roof_kind = "gable" if any(("坡" in str(o.get("label") or "")) or ("斜" in str(o.get("label") or "")) for o in objects) else "flat"
    return [{
        "cx": round(cx, 2), "cy": round(cy, 2), "width": round(width, 2), "depth": round(depth, 2),
        "base_z": base, "storeys": storeys, "wall": 0.24, "roof": roof_kind,
        "roof_rise": round(min(2.2, max(0.7, depth * 0.3)), 2),
        "openings": openings[:18],
        "from": "body",
    }]


def _clean_anchor(raw: Any) -> dict | None:
    """A vertical object of known height, as a normalised box in the hero frame."""
    if not isinstance(raw, dict):
        return None
    bbox = raw.get("bbox")
    try:
        bx, by, bw, bh = [float(v) for v in (bbox or [])[:4]]
        height = float(raw.get("height_m"))
    except Exception:
        return None
    if not (0.0 <= bx <= 1.0 and 0.0 <= by <= 1.0):
        return None
    bw = _clamp(bw, 0.01, 0.9)
    bh = _clamp(bh, 0.02, 0.9)
    if bx + bw > 1.05 or by + bh > 1.05:
        return None
    if not 0.3 <= height <= 6.0:
        return None
    return {
        "label": str(raw.get("label") or "锚点")[:40],
        "bbox": [round(bx, 4), round(by, 4), round(bw, 4), round(bh, 4)],
        "height_m": round(height, 2),
    }


def _clean_metrology(raw: Any) -> dict:
    """Camera hints the vision model can read off the frame.

    horizon is the eye-level line as a fraction from the top of the image; with
    it, distances and heights in the frame agree instead of being guessed twice.
    """
    data = raw if isinstance(raw, dict) else {}
    try:
        horizon = float(data.get("horizon"))
    except Exception:
        horizon = 0.58
    try:
        height = float(data.get("camera_height_m"))
    except Exception:
        height = 1.6
    return {
        "horizon": round(_clamp(horizon, 0.2, 0.9), 3),
        "camera_height_m": round(_clamp(height, 0.8, 12.0), 2),
        "source": "vision" if isinstance(raw, dict) and raw else "default",
    }


TREE_LABELS = {
    "cedar": "雪松",
    "fir": "冷杉",
    "pine": "松树",
    "broadleaf": "阔叶树",
    "dead": "枯树",
    "shrub": "灌木",
}
GENERIC_FOREST = ("林", "树丛", "树林", "植被", "forest", "woods", "grove")


def _forest_count(obj: dict) -> int:
    try:
        area = float(obj["size"][0]) * float(obj["size"][1])
    except Exception:
        area = 0.0
    return int(_clamp(round(area / 10.0), 2, 14))


def _split_forests(objects: list[dict], limit: int) -> tuple[list[dict], int]:
    """Turn a generic "forest" block into a few species-specific groves.

    The planner used to return one 8x8 m "雪松林"; scatter then filled it with a
    deterministic mix, so the scene had trees but no *kinds* of trees and the
    user could not ask for "more birches on the left". Splitting by species is
    cheap (native geometry) and keeps the object count close to the limit.
    """
    out: list[dict] = []
    splits = 0
    for obj in objects:
        try:
            is_tree = scatter.prototype_for(obj) == "tree" and scatter.is_aggregate(obj)
        except Exception:
            is_tree = False
        label = str(obj.get("label") or "")
        if not is_tree:
            out.append(obj)
            continue
        area = float(obj["size"][0]) * float(obj["size"][1])
        declared = str(obj.get("species") or "").lower()
        generic = not declared and any(word in label for word in GENERIC_FOREST)
        if generic and area >= 24.0 and len(out) + 1 < limit:
            slots = min(4, max(2, int(round(area / 30.0))), max(1, limit - len(out)))
            species = ["cedar", "fir", "pine", "broadleaf"][:slots]
            side = math.sqrt(max(1.0, area)) / max(1.0, math.sqrt(slots))
            cols = 2 if slots > 1 else 1
            for index, sp in enumerate(species):
                col, row = index % cols, index // cols
                cx = float(obj["pos"][0]) + (col - (cols - 1) / 2.0) * side
                cy = float(obj["pos"][1]) + (row - 0.5) * side
                h = float(obj["size"][2]) * (0.82 + 0.06 * (index % 3))
                item = dict(obj)
                item.update(
                    {
                        "label": TREE_LABELS.get(sp, sp),
                        "species": sp,
                        "count": _forest_count({**obj, "size": [side, side, h]}),
                        "pos": [round(cx, 2), round(cy, 2), round(h / 2, 2)],
                        "size": [round(side, 2), round(side, 2), round(h, 2)],
                        "detail": (obj.get("detail") or "") + f"；{TREE_LABELS.get(sp, sp)}，{cols}x{row + 1} 分区",
                    }
                )
                out.append(item)
                splits += 1
            continue
        obj["species"] = declared or scatter.primary_species(label, "tree")
        obj["count"] = int(obj.get("count") or _forest_count(obj))
        out.append(obj)
    return out, splits


def _clean_details(raw: Any, objects: list[dict], limit: int = 18) -> list[dict]:
    """Normalise the small, easy-to-miss things the vision model saw.

    They go to step 4 as parts, anchored in metres to an existing object, so a
    sign or a chimney is actually built instead of living only in a prose field.
    """
    if not isinstance(raw, list):
        return []
    by_id = {str(o.get("id")): o for o in objects}
    # the parametric shell already builds these; adding them again doubles the
    # geometry and z-fights with the real opening
    shell_dupes = ("窗", "门廊立柱", "门廊栏杆", "屋檐雨棚", "屋顶", "楼板", "瓦垄")
    out: list[dict] = []
    for item in raw[:limit]:
        if not isinstance(item, dict):
            continue
        label = str(item.get("label") or "").strip()[:36]
        if not label or any(word in label for word in shell_dupes):
            continue
        anchor = ""
        anchors = item.get("anchors") if isinstance(item.get("anchors"), list) else []
        for cand in anchors:
            if str(cand) in by_id:
                anchor = str(cand)
                break
        if not anchor:
            needle = label[:2]
            anchor = next((str(o["id"]) for o in objects if needle and needle in str(o.get("label") or "")), "")
        prim = str(item.get("prim") or "box").lower()
        if prim not in PRIMS:
            prim = "box"
        material = str(item.get("material") or "wood").lower()
        if material not in MATERIALS and material != "glass":
            material = "wood"
        out.append(
            {
                "id": f"d{len(out) + 1:02d}",
                "label": label,
                "prim": prim,
                "size": _vec3(item.get("size"), [0.5, 0.5, 0.6], 0.03, 6.0),
                "offset": _vec3(item.get("offset"), [0, 0, 0], -30, 30),
                "material": material,
                "anchor": anchor,
                "evidence": str(item.get("evidence") or "")[:80],
            }
        )
    return out


def _normalize_layout(raw: dict, description: str, limit: int) -> dict:
    fallback = heuristic_layout(description, limit)
    if not isinstance(raw, dict):
        return fallback
    objects_raw = raw.get("objects") if isinstance(raw.get("objects"), list) else []
    objects = []
    for i, obj in enumerate(objects_raw[: max(1, limit)]):
        if not isinstance(obj, dict):
            continue
        label = str(obj.get("label") or f"物体{i + 1}")[:40]
        category = str(obj.get("category") or "prop")[:20]
        prim = _sane_prim(label, str(obj.get("prim") or "box").lower())
        material = str(obj.get("material") or "stone").lower()
        if material not in MATERIALS:
            material = "stone"
        size = _sane_size(label, category, _vec3(obj.get("size"), [1.4, 1.0, 1.4], 0.06, 60))
        pos = _vec3(obj.get("pos"), [0, 6, size[2] / 2], -70, 70)
        # keep massing standing on the ground instead of half-buried
        if pos[2] < size[2] * 0.75:
            pos[2] = round(size[2] / 2, 2)
        objects.append(
            {
                "id": f"o{i + 1:02d}",
                "label": label,
                "category": category,
                "prim": prim,
                "pos": pos,
                "size": size,
                "rot": _vec3(obj.get("rot"), [0, 0, 0], -180, 180),
                "material": material,
                "detail": str(obj.get("detail") or "")[:120],
                "species": str(obj.get("species") or "").lower()[:16],
                "count": int(_num(obj.get("count"), 0)),
                "white_block": bool(obj.get("white_block", True)),
            }
        )
    if not objects:
        return fallback
    camera_raw = raw.get("camera") if isinstance(raw.get("camera"), dict) else {}
    camera = {
        "position": _vec3(camera_raw.get("position"), fallback["camera"]["position"], -80, 80),
        "look_at": _vec3(camera_raw.get("look_at"), fallback["camera"]["look_at"], -80, 80),
        "fov": _clamp(_num(camera_raw.get("fov"), 48), 24, 90),
    }
    cam = camera["position"]
    if abs(cam[1] - camera["look_at"][1]) < 2.0:
        camera["position"] = [cam[0], camera["look_at"][1] - 12.0, max(1.2, cam[2])]
    if camera["position"][2] < 1.0:
        camera["position"][2] = 3.0
    ground_raw = raw.get("ground") if isinstance(raw.get("ground"), dict) else {}
    pal = _clean_hex(raw.get("palette"), fallback["palette"])
    _sane_slab_sizes(objects)
    _stack_objects(objects)
    _align_floors(objects)
    _reconcile_structure(objects)
    objects, forest_splits = _split_forests(objects, limit + 4)
    # parts added by the assembly pass need ids like everyone else
    for i, obj in enumerate(objects):
        obj["id"] = f"o{i + 1:02d}"
        obj.setdefault("category", "architecture")
        obj.setdefault("material", "wood")
        obj.setdefault("rot", [0, 0, 0])
        obj.setdefault("prim", "box")
    details = _clean_details(raw.get("details"), objects)
    shells = _extract_shells(objects)
    style = str(raw.get("style") or "").strip().lower()
    if style not in components.STYLES:
        style = components.style_for(description)
    for shell in shells:
        shell["style"] = style
    return {
        "shells": shells,
        "shell": shells[0] if len(shells) == 1 else None,
        "style": style,
        "metrology": _clean_metrology(raw.get("metrology")),
        "scale_anchor": _clean_anchor(raw.get("scale_anchor")),
        "title": str(raw.get("title") or fallback["title"])[:40],
        "palette": pal,
        "camera": camera,
        "ground": {
            "width": _clamp(_num(ground_raw.get("width"), 46), 10, 200),
            "depth": _clamp(_num(ground_raw.get("depth"), 46), 10, 200),
            "material": str(ground_raw.get("material") or "moss") if str(ground_raw.get("material")) in MATERIALS else "moss",
        },
        "objects": objects,
        "details": details,
        "forest_splits": forest_splits,
        "source": "llm",
        "note": "",
    }


def plan_layout(settings: dict, step_cfg: dict, description: str, notes: str = "", log=lambda m: None) -> dict:
    limit = int(step_cfg.get("object_limit") or 14)
    provider = step_cfg.get("provider") or "ollama"
    ready, why = llm.llm_ready(settings, provider)
    if provider in ("none", "heuristic") or not ready:
        if provider not in ("none", "heuristic"):
            log(f"大模型不可用（{why}），改用启发式规划")
        return heuristic_layout(description, limit)
    user = (
        f"场景描述：{description}\n"
        f"补充要求：{notes or '无'}\n"
        f"对象数量上限：{limit}\n\n{LAYOUT_SCHEMA}"
    )
    try:
        log("调用大模型规划空间布局…")
        raw = llm.make_client(settings, step_cfg).ask_json(LAYOUT_SYSTEM, user)
        return _normalize_layout(raw, description, limit)
    except Exception as exc:  # noqa: BLE001
        log(f"大模型规划失败（{str(exc)[:140]}），改用启发式")
        return heuristic_layout(description, limit)


def heuristic_parts(description: str, layout: dict, limit: int) -> dict:
    kind = scene_kind(description)
    rng = random.Random(pngmod.seed_of(description + "|parts"))
    pool = list(PROP_POOLS.get(kind, [])) or list(GENERIC_PARTS)
    pool += [p for p in GENERIC_PARTS if p[0] not in {x[0] for x in pool}]
    objects = layout.get("objects") or []
    anchors = [o for o in objects if o.get("category") in ("architecture", "structure", "terrain")] or objects
    parts = []
    for i, (name, prim, material, size, placement) in enumerate(pool[:limit]):
        anchor = anchors[i % len(anchors)] if anchors else None
        s = [round(v * rng.uniform(0.85, 1.15), 2) for v in size]
        offset = [round(rng.uniform(-1.6, 1.6), 2), round(rng.uniform(-1.0, 1.0), 2), round(rng.uniform(0.0, 0.6), 2)]
        if anchor:
            offset[0] = round(rng.uniform(-1.2, 1.2), 2)
            offset[1] = round(rng.uniform(0.0, 1.2), 2)
        parts.append(
            {
                "id": f"p{i + 1:02d}",
                "name": name,
                "category": "prop",
                "prim": prim if prim in PRIMS else "box",
                "size": s,
                "material": material if material in MATERIALS else "wood",
                "prompt": f"{name}，{material} 材质，简洁造型，中性背景",
                "placement": placement,
                "anchor": anchor["id"] if anchor else "",
                "offset": offset,
            }
        )
    return {"parts": parts, "source": "heuristic"}


def _normalize_parts(raw: dict, layout: dict, description: str, limit: int) -> dict:
    fallback = heuristic_parts(description, layout, limit)
    if not isinstance(raw, dict) or not isinstance(raw.get("parts"), list):
        return fallback
    ids = {o["id"] for o in layout.get("objects") or []}
    parts = []
    for i, p in enumerate(raw["parts"][: max(1, limit)]):
        if not isinstance(p, dict):
            continue
        name = str(p.get("name") or f"零件{i + 1}")[:30]
        prim = str(p.get("prim") or "box").lower()
        if prim not in PRIMS:
            prim = "box"
        material = str(p.get("material") or "wood").lower()
        if material not in MATERIALS:
            material = "wood"
        anchor = str(p.get("anchor") or "")
        if anchor and anchor not in ids:
            anchor = ""
        parts.append(
            {
                "id": f"p{i + 1:02d}",
                "name": name,
                "category": "prop",
                "prim": prim,
                "size": _vec3(p.get("size"), [0.8, 0.8, 0.8], 0.04, 8),
                "material": material,
                "prompt": str(p.get("prompt") or name)[:120],
                "placement": str(p.get("placement") or "")[:160],
                "anchor": anchor,
                "offset": _vec3(p.get("offset"), [0, 0, 0], -20, 20),
                "evidence": str(p.get("evidence") or "")[:80],
                "detail_id": str(p.get("detail_id") or "")[:12],
            }
        )
    if not parts:
        return fallback
    return {"parts": parts, "source": "llm"}


def plan_parts(settings: dict, step_cfg: dict, description: str, layout: dict, limit: int = 12, notes: str = "",
               log=lambda m: None) -> dict:
    provider = step_cfg.get("provider") or "ollama"
    ready, why = llm.llm_ready(settings, provider)
    if provider in ("none", "heuristic") or not ready:
        if provider not in ("none", "heuristic"):
            log(f"大模型不可用（{why}），改用启发式零件清单")
        return heuristic_parts(description, layout, limit)
    obj_lines = "\n".join(
        f'- {o["id"]} {o["label"]} ({o["category"]}, {o["size"]}) at {o["pos"]}' for o in layout.get("objects") or []
    )
    user = (
        f"场景描述：{description}\n补充要求：{notes or '无'}\n零件数量：{limit}\n"
        f"已有块面对象：\n{obj_lines}\n\n{PARTS_SCHEMA}\n"
        "注意：anchor 必须是上面列出的对象 id；offset 是相对该对象中心的位置偏移（米）。"
        "用不上的零件不要列。placement 用中文写清放在哪里、怎么使用。"
    )
    try:
        log("调用大模型规划零件清单…")
        raw = llm.make_client(settings, step_cfg).ask_json(PARTS_SYSTEM, user)
        return _normalize_parts(raw, layout, description, limit)
    except Exception as exc:  # noqa: BLE001
        log(f"大模型零件规划失败（{str(exc)[:140]}），改用启发式")
        return heuristic_parts(description, layout, limit)


def merge_parts(primary: list[dict], secondary: list[dict], limit: int) -> dict:
    """Image-grounded details first, generic filler second, de-duplicated by name."""
    out: list[dict] = []
    seen: set[str] = set()
    for part in list(primary or []) + list(secondary or []):
        name = str(part.get("name") or "").strip()
        key = name[:6]
        if not name or key in seen:
            continue
        if any(name[:3] == other[:3] for other in seen):
            continue
        seen.add(key)
        out.append(part)
        if len(out) >= limit:
            break
    for i, part in enumerate(out):
        part["id"] = f"p{i + 1:02d}"
    return {"parts": out, "source": "vision+llm" if primary else "llm"}


# Props a language model reliably invents when asked to "fill the budget".
# A mountain cabin with a cedar, a woodpile and a ridge behind it does not
# suddenly need a well or a clothesline; those were the two phantom parts in
# the first full run. A word is allowed back only if the brief or an existing
# layout object actually names it.
PART_HALLUCINATION_WORDS = (
    "水井", "晾衣绳", "晾衣架", "风向标", "空调外机", "邮筒", "垃圾桶",
    "自行车", "喷泉", "雕塑", "广告牌", "消防栓", "电话亭", "旗杆", "路灯",
)
_EVIDENCE_POSITION_WORDS = (
    "左", "右", "中", "上", "下", "前", "后", "旁", "侧", "角", "边", "顶", "底",
    "近", "远", "内", "外", "根", "檐", "墙", "门", "屋", "柴", "树", "地", "窗",
)


def filter_grounded_parts(parts, description: str = "", layout: dict | None = None,
                          require_evidence: bool = False) -> list[dict]:
    """Drop props that cannot be justified by the reference frame.

    `require_evidence` is used for vision-extracted parts: every kept part must
    carry a position string, never a blank. The word list catches the classic
    "generic filler" hallucinations even when the model did supply evidence.
    """
    labels = " ".join(str(o.get("label") or "")
                      for o in ((layout or {}).get("objects") or []))
    context = (str(description or "") + " " + labels).lower()
    out = []
    for part in parts or []:
        if not isinstance(part, dict):
            continue
        name = str(part.get("name") or part.get("label") or "").strip()
        hits = [w for w in PART_HALLUCINATION_WORDS if w in name]
        if hits and not any(w in context for w in hits):
            continue
        if require_evidence:
            ev = str(part.get("evidence") or "").strip()
            if not ev or not any(k in ev for k in _EVIDENCE_POSITION_WORDS):
                continue
        out.append(part)
    return out


def resolve_placement(layout: dict, parts: list[dict]) -> dict[str, dict]:
    """World transform for every part, anchored to a massing object when possible."""
    by_id = {o["id"]: o for o in layout.get("objects") or []}
    out: dict[str, dict] = {}
    for i, part in enumerate(parts):
        anchor = by_id.get(part.get("anchor") or "")
        off = part.get("offset") or [0, 0, 0]
        if anchor:
            rad = math.radians((anchor.get("rot") or [0, 0, 0])[2])
            # rotate the horizontal offset into the anchor's frame
            ox = off[0] * math.cos(rad) - off[1] * math.sin(rad)
            oy = off[0] * math.sin(rad) + off[1] * math.cos(rad)
            pos = [
                round(anchor["pos"][0] + ox, 2),
                round(anchor["pos"][1] + oy, 2),
                round(max(anchor["pos"][2] - anchor["size"][2] / 2, 0.0) + off[2], 2),
            ]
            rot = [0.0, 0.0, round((anchor.get("rot") or [0, 0, 0])[2] + (part.get("rot_y") or 0), 1)]
        else:
            pos = [round(-6 + 12 * ((i * 0.618) % 1), 2), round(3 + 9 * ((i * 0.382) % 1), 2), 0.0]
            rot = [0.0, 0.0, round((i * 47) % 360, 1)]
        out[part["id"]] = {
            "pos": pos,
            "rot": rot,
            "scale": float(part.get("scale") or 1.0),
            "anchor": part.get("anchor") or "",
        }
    return out

TRANSLATE_SYSTEM = (
    "You turn a scene brief into one English text-to-image prompt. "
    "Output only the prompt, no quotes, no explanation, max 70 words. "
    "Keep concrete nouns (ruins, arches, columns, moss, rocks), and describe "
    "environment, lighting, time of day, weather, camera and art direction."
)


def _has_cjk(text: str) -> bool:
    return any(0x4E00 <= ord(ch) <= 0x9FFF for ch in (text or ""))


def scene_prompt_digest(text: str) -> str:
    import hashlib

    return hashlib.blake2b((text or "").encode("utf-8"), digest_size=8).hexdigest()


def english_scene_prompt(settings: dict, step_cfg: dict, description: str, log=lambda m: None) -> dict:
    """Chinese brief -> English image prompt. Cached by description hash in the project.

    SDXL was trained on English captions: feeding the raw Chinese description is
    the single biggest reason generated frames look wrong, so this runs before
    the first image of every batch.
    """
    digest = scene_prompt_digest(description)
    if not _has_cjk(description or ""):
        return {"prompt": (description or "").strip(), "source": "raw", "digest": digest}
    provider = (step_cfg or {}).get("provider") or "ollama"
    if provider in ("none", "heuristic"):
        return {"prompt": (description or "").strip(), "source": "raw", "digest": digest}
    ready, why = llm.llm_ready(settings, provider)
    if not ready:
        log(f"提示词翻译不可用（{why}），这一轮用原始描述")
        return {"prompt": (description or "").strip(), "source": "raw", "digest": digest}
    try:
        log("把场景描述改写成英文出图提示词…")
        client = llm.make_client(settings, step_cfg)
        text = client.chat(TRANSLATE_SYSTEM, description, json_mode=False)
        cleaned = " ".join((text or "").split()).strip().strip('"').strip("'")
        if len(cleaned) < 12:
            raise ValueError("translation too short")
        return {"prompt": cleaned[:600], "source": "llm", "digest": digest}
    except Exception as exc:  # noqa: BLE001
        log(f"提示词改写失败（{str(exc)[:100]}），这一轮用原始描述")
        return {"prompt": (description or "").strip(), "source": "raw", "digest": digest}


def _json_blocks(text: str) -> list[dict]:
    """Pull every balanced {...} block out of model chatter and keep the ones we can parse."""
    out: list[dict] = []
    depth = 0
    start = -1
    in_str = False
    esc = False
    for i, ch in enumerate(text or ""):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}":
            if depth > 0:
                depth -= 1
                if depth == 0 and start >= 0:
                    chunk = text[start : i + 1]
                    try:
                        obj = json.loads(chunk)
                        if isinstance(obj, dict):
                            out.append(obj)
                    except Exception:
                        pass
                    start = -1
    return out


VISION_RULES = """看图重建体块布局。只输出 JSON，不要任何解释文字。
坐标：单位米，Z 向上，相机在 -Y 侧朝 +Y 看；画面近处 y 小、远处 y 大；x 对应画面左右（约 -10..10）。
按图里的真实结构排：街道要两侧成排的楼体、中间路面、尽头收口；室内要地面三面墙；开阔场景要前中远三层。
尺度：楼高 6-20 米、宽 4-12 米；人 1.7 米；箱子 0.5-1.2 米；树 4-15 米；柱子直径 0.5-1 米。
相机：眼睛高度 1.6-3 米，看向画面视觉中心，fov 40-60。

只重建从外部一眼能看到的体量：主体建筑、塔楼、城墙、台阶、栏杆、石柱、电线杆、旗杆、
地面/水面/山体、树木，以及显眼的独立物件（巨石、雕像底座、大木箱、井）。
不要列室内家具（沙发、床、衣柜、餐桌、吊灯、地毯、书架等）——室内部分由后续步骤处理。
一眼能看出形状的，用最贴近的 prim：柱状用 cylinder、树用 cone 或 foliage、拱门用 arch、
台阶用 stairs、栏杆用 rail、杆状物用 pole，不要一律用 box。

植被必须拆到"树种"这一层，绝对不要把整片林子写成一条：
- 画面里能分辨出几种树，就列几条，label 用具体树种（雪松/冷杉/松树/白桦/枯树/灌木），
  并在 species 里填 cedar|fir|pine|broadleaf|dead|shrub，count 填这一丛的棵数（1-12）。
- 同一片林最多拆成 4 条，按前景/中景/远景和左右分开；每条给独立的 size 和 pos，
  不要四条完全重叠在同一个中心。
- 只有一种树、且画面里确实是一整片同质林子时，才允许一条，但仍要写 species 和 count。
- 树干/枯枝/倒木是独立物件，不要混进"树林"这条里。

地形要单独成对象、不要用 box 糊：
- 悬崖/断崖/台地/高台 → prim=plateau，size=[宽, 深, 崖高]，建筑摆在它上面时会自动抬升
- 山脊/峡谷/远山 → prim=ridge
- 坡道/河岸/缓堤 → prim=slope
- 起伏地面/丘陵/雪原/谷地 → prim=terrain
地形对象 category 用 terrain，pos 的 z 表示地形中心高度，size 的 z 是地形高度。

地面覆盖物（路面、草地、河流、沙地、广场铺装）要按图单独列成对象，不要只写进 ground：
prim=plane，category=terrain，size=[宽, 长, 0.1]，pos 的 z 用 0.05，rot 的第三位给走向。
- 道路/街道/小径 → label 里要出现"路/街/道/径"
- 河流/湖/水塘 → 出现"河/湖/水/溪"
- 草地/绿地/苔原 → 出现"草/草地/苔"
- 广场/铺装 → 出现"铺地/广场/石板"
弯曲的路或河：拆成 2-3 段相接的 plane，每段给不同 rot，不要只给一段直的。
凡是描述里出现"悬崖上的城堡""山坡上的村落""台地""河谷"这类，必须给一块 plateau 或 ridge，
否则建筑会变成平地上摆着。

另外两件事必须给：
1) metrology.horizon：地平线在画面里的位置（0=最上，1=最下），camera_height_m：拍摄者眼睛离地高度。
2) scale_anchor：从画面里挑一个真实高度确定的竖直物体（门约 2.05 米、人 1.7 米、小汽车 1.5 米、
   单层窗约 1.4 米），给出它在画面里的归一化框 bbox=[x, y, w, h]（左上角 + 宽高，都是 0..1）
   和真实高度 height_m。这个框用来把整幅画面的米制尺度钉死，框不准则整场尺寸都会错。"""

VISION_SCHEMA = """{
  "title": "一句话标题",
  "scene_type": "street|room|landscape",
  "palette": ["#rrggbb", "#rrggbb", "#rrggbb", "#rrggbb"],
  "camera": {"position": [x, y, z], "look_at": [x, y, z], "fov": 50},
  "metrology": {"horizon": 0.58, "camera_height_m": 1.6},
  "style": "rustic|townhouse|industrial",
  "scale_anchor": {"label": "画面里最显眼、真实高度已知的竖直物体（门/人/车/窗）",
                   "bbox": [x, y, w, h], "height_m": 2.05},
  "ground": {"width": 30, "depth": 40, "material": "tile|stone|moss|sand|plaster", "center": [x, y]},
  "objects": [
    {"label": "左侧楼体", "category": "architecture|terrain|foliage|prop|structure",
     "prim": "box|cylinder|cone|sphere|arch|wall|rock|foliage|plane",
     "pos": [x, y, z], "size": [宽, 深, 高], "rot": [0, 0, 偏航角],
     "material": "stone|moss|wood|metal|plaster|sand|foliage|tile",
     "species": "仅植被：cedar|fir|pine|broadleaf|dead|shrub",
     "count": "仅植被：这一丛的棵数，1-12",
     "detail": "图里看到的一个特征", "white_block": true}
  ]
}
小细节（招牌/烟囱/花箱/自行车…）不在这一遍列，后续会单独看图补；这一遍只保证体块和树种正确。"""


DETAIL_RULES = """只输出一个 JSON 对象，不要分析、不要逐条推理、不要英文思考；第一个字符必须是 {，最后一个字符必须是 }。
你在看一张已经定稿的场景图，任务是找出"如果缺了就不像这张图"的小东西。
大体块（楼、墙、屋顶、路面、山体、树林）已经建好了，不要再列它们。

【最重要】只列你在这张图里能明确指认的物体。
禁止推测、禁止因为"这类场景通常会有"就补一个、禁止把大体块拆成小件、禁止列画面里看不见或只露出一点的东西。
每一个零件都必须写出它在画面里的具体位置（例如"左前景柴堆旁"、"右侧屋檐下"），写不出位置的一律不列。
不要列：水井、晾衣绳、风向标、空调外机、路灯、邮筒、垃圾桶、自行车、喷泉、雕塑、广告牌、消防栓——除非你确实在图里看见了它。

只列尺寸在 0.05-3 米之间的细节，例如：
- 建筑附属：烟囱、门口踏步石、窗台、雨棚、门牌、落水管
- 户外物件：长椅、木箱、木桶、柴堆、花盆、踏步石、门廊栏杆
- 植被：画面里独立的一棵树/一丛灌木/一束枯枝（不是整片林）
- 破损：缺角的瓦、翘起的木板、堆在墙根的雪

坐标：米，Z 向上。offset 是相对 anchor 对象中心的偏移；anchor 必须是布局里已有的 id。
尺寸按画面比例估：门高 2.05 米、窗台高 0.9 米、木箱 0.6 米、踏步石 0.5 米。
只输出 JSON：{"parts": [{"label","anchors":["o02"],"offset":[dx,dy,dz],"size":[宽,厚,高],
"prim":"box|cylinder|cone|sphere|plane","material":"wood|metal|stone|plaster|glass|foliage",
"evidence":"画面里的具体位置，10 字内"}]}
数量 4-12 个。宁可少列，也不要列画面里看不见的东西；不确定的一律不列。"""


def project_objects(layout: dict, width: int, height: int, pad: float = 0.06) -> dict:
    """Project every massing box into the hero frame so each object can be
    cropped out of the very image the user picked (a real reference), instead
    of re-imagining it with a text prompt."""
    cam = layout.get("camera") or {}
    pos = [float(v) for v in (cam.get("position") or [0, -12, 3])]
    look = [float(v) for v in (cam.get("look_at") or [0, 0, 2])]
    fov = float(cam.get("fov") or 50)
    W, H = max(1, int(width)), max(1, int(height))
    fwd = [look[i] - pos[i] for i in range(3)]
    n = math.sqrt(sum(v * v for v in fwd)) or 1.0
    fwd = [v / n for v in fwd]
    world_up = [0.0, 0.0, 1.0]
    right = [
        fwd[1] * world_up[2] - fwd[2] * world_up[1],
        fwd[2] * world_up[0] - fwd[0] * world_up[2],
        fwd[0] * world_up[1] - fwd[1] * world_up[0],
    ]
    rn = math.sqrt(sum(v * v for v in right)) or 1.0
    right = [v / rn for v in right]
    up = [
        right[1] * fwd[2] - right[2] * fwd[1],
        right[2] * fwd[0] - right[0] * fwd[2],
        right[0] * fwd[1] - right[1] * fwd[0],
    ]
    tan_h = math.tan(math.radians(max(20.0, min(100.0, fov))) / 2.0)
    tan_v = tan_h * H / W
    out: dict[str, dict] = {}
    for obj in layout.get("objects") or []:
        size = [float(v) for v in (obj.get("size") or [1, 1, 1])]
        center = [float(v) for v in (obj.get("pos") or [0, 0, 0])]
        xs, ys = [], []
        ok = True
        for sx in (-0.5, 0.5):
            for sy in (-0.5, 0.5):
                for sz in (-0.5, 0.5):
                    p = [center[0] + size[0] * sx, center[1] + size[1] * sy, center[2] + size[2] * sz]
                    v = [p[i] - pos[i] for i in range(3)]
                    z = sum(v[i] * fwd[i] for i in range(3))
                    if z <= 0.15:
                        ok = False
                        break
                    x = sum(v[i] * right[i] for i in range(3))
                    y = sum(v[i] * up[i] for i in range(3))
                    xs.append((x / (z * tan_h) * 0.5 + 0.5) * W)
                    ys.append((0.5 - y / (z * tan_v) * 0.5) * H)
                if not ok:
                    break
            if not ok:
                break
        if not ok or not xs:
            continue
        x0, x1 = min(xs), max(xs)
        y0, y1 = min(ys), max(ys)
        w, h = x1 - x0, y1 - y0
        if w < 90 or h < 90:
            continue
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        half = max(w, h) * (0.5 + pad)
        box = [int(max(0, cx - half)), int(max(0, cy - half)), int(min(W, cx + half)), int(min(H, cy + half))]
        if box[2] - box[0] < 24 or box[3] - box[1] < 24:
            continue
        out[str(obj.get("id"))] = {"box": box, "coverage": round((w * h) / (W * H), 3)}
    return out


REFINE_RULES = """你在校核一张俯视布局示意图和它对应的 JSON 布局。
判断标准：
1. 同一建筑内部的块面可以重叠（墙里套家具是正常的）；不同建筑或地面物件之间不应大面积重叠。
2. 任何对象都不应悬空：pos[2] - size[2]/2 必须 ≥ 0。
3. 主要建筑（category=architecture）应聚成一团，不要散布到场景另一端。
4. 示意图上若出现明显空洞（大片没有对象的地方）而描述里提到了该区域的内容，则补一个对象。
5. 不要为了"更细致"而增加超过 limit 个对象；能修就改，修不了就保持原样。
只输出修正后的完整 JSON，结构与输入完全一致（objects 每一项都要有 label/prim/size/pos/rot/category）。"""


def refine_layout(settings: dict, step_cfg: dict, map_path: str, layout: dict, description: str,
                  limit: int = 16, log=lambda m: None) -> dict | None:
    """Feed the rendered site map back to the vision model for a self-check pass."""
    import base64
    import json as _json
    import requests

    cfg = settings["providers"].get("vision") or {}
    base = (cfg.get("base_url") or "").rstrip("/")
    key = cfg.get("api_key") or ""
    model = step_cfg.get("model") or cfg.get("model") or "deepseek-flash"
    if not base or not key or not map_path or not os.path.isfile(map_path):
        return None
    with open(map_path, "rb") as fh:
        b64 = base64.b64encode(fh.read()).decode()
    current = _json.dumps({k: layout.get(k) for k in ("objects", "shell", "shells", "ground") if layout.get(k)},
                          ensure_ascii=False)
    text = (
        f"场景描述：{description}\n"
        f"对象数量上限：{limit}\n\n{REFINE_RULES}\n\n"
        f"当前布局 JSON：\n{current}"
    )
    try:
        resp = requests.post(
            base + "/chat/completions",
            headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
            json={
                "model": model,
                "messages": [{"role": "user", "content": [
                    {"type": "text", "text": text},
                    {"type": "text", "text": "图 1：由当前布局数据绘制的俯视示意图（网格 2 m，标注为对象名）"},
                    {"type": "image_url", "image_url": {"url": "data:image/png;base64," + b64}},
                ]}],
                "max_tokens": 8000,
                "temperature": 0.15,
                "response_format": {"type": "json_object"},
            },
            timeout=240,
        )
        if resp.status_code >= 400:
            log(f"布局自检接口返回 {resp.status_code}")
            return None
        msg = ((resp.json().get("choices") or [{}])[0].get("message") or {})
        raw = llm.parse_json(msg.get("content") or msg.get("reasoning_content") or "")
        if not isinstance(raw, dict) or not raw.get("objects"):
            return None
        # Preserve fields that refine_layout did not send to the VLM so camera,
        # palette, metrology, scale_anchor, style and source are never silently wiped.
        for keep_key in ("camera", "palette", "metrology", "scale_anchor", "style", "title", "source"):
            if not raw.get(keep_key) and layout.get(keep_key):
                raw[keep_key] = layout[keep_key]
        fixed = _normalize_layout(raw, description, limit)
        if layout.get("source") and fixed.get("source") in (None, "", "heuristic"):
            fixed["source"] = layout["source"]
        # the self-check only rewrites massing; the detail ledger is evidence
        # from the frame and must survive the round trip
        if not fixed.get("details") and layout.get("details"):
            fixed["details"] = layout["details"]
        before_n = len(layout.get("objects") or [])
        after_n = len(fixed.get("objects") or [])
        log(f"布局自检完成：{before_n} → {after_n} 个对象")
        return fixed
    except Exception as exc:  # noqa: BLE001
        log(f"布局自检失败：{str(exc)[:120]}")
        return None


def vision_parts(settings: dict, step_cfg: dict, image_path: str, description: str, layout: dict,
                 limit: int = 18, log=lambda m: None) -> dict | None:
    """Ask the vision model for the small details that massing always loses."""
    import base64
    import requests

    cfg = settings["providers"].get("vision") or {}
    base = (cfg.get("base_url") or "").rstrip("/")
    key = cfg.get("api_key") or ""
    model = step_cfg.get("model") or cfg.get("model") or "deepseek-flash"
    if not base or not key or not image_path or not os.path.isfile(image_path):
        return None
    objects = layout.get("objects") or []
    listing = "\n".join(
        f'- {o.get("id")} {o.get("label")} ({o.get("category")}) at {o.get("pos")} size {o.get("size")}'
        for o in objects
    )
    with open(image_path, "rb") as fh:
        b64 = base64.b64encode(fh.read()).decode()
    text = (
        f"场景描述：{description}\n对象数量上限：{limit}\n\n"
        f"已有布局对象：\n{listing}\n\n{DETAIL_RULES}"
    )
    try:
        log("视觉模型正在找画面细节…")
        resp = requests.post(
            base + "/chat/completions",
            headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
            json={
                "model": model,
                "messages": [{"role": "user", "content": [
                    {"type": "text", "text": text},
                    {"type": "text", "text": "图 1：用户选定的场景图（细节以它为准）"},
                    {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + b64}},
                    {"type": "text", "text": "现在直接输出 JSON（不要分析过程）：{\"parts\": [...]}"},
                ]}],
                "max_tokens": 3000,
                "temperature": 0.2,
                "response_format": {"type": "json_object"},
            },
            timeout=240,
        )
        if resp.status_code >= 400:
            log(f"细节接口返回 {resp.status_code}")
            return None
        msg = ((resp.json().get("choices") or [{}])[0].get("message") or {})
        text = msg.get("content") or msg.get("reasoning_content") or ""
        try:
            raw = llm.parse_json(text)
        except Exception:
            raw = None
        if not isinstance(raw, dict):
            blocks = [b for b in _json_blocks(text) if b.get("parts")]
            blocks.sort(key=lambda b: len(b.get("parts") or []), reverse=True)
            raw = blocks[0] if blocks else None
        if not isinstance(raw, dict):
            return None
        cleaned = _clean_details(raw.get("parts"), objects, limit)
        if not cleaned:
            return None
        parts = []
        for i, item in enumerate(cleaned):
            parts.append(
                {
                    "id": f"p{i + 1:02d}",
                    "name": item["label"],
                    "category": "prop",
                    "prim": item["prim"],
                    "size": item["size"],
                    "material": item["material"],
                    "prompt": f"{item['label']}，{item['material']} 材质，和画面里的造型一致",
                    "placement": item.get("evidence") or "按参考图位置摆放",
                    "anchor": item["anchor"],
                    "offset": item["offset"],
                    "evidence": item.get("evidence") or "",
                    "detail_id": item["id"],
                }
            )
        log(f"视觉细节：{len(parts)} 个（{', '.join(p['name'] for p in parts[:5])}…）")
        return {"parts": parts, "source": "vision"}
    except Exception as exc:  # noqa: BLE001
        log(f"视觉细节提取失败：{str(exc)[:120]}")
        return None


def vision_layout(settings: dict, step_cfg: dict, image_path: str, description: str, limit: int = 16,
                  log=lambda m: None, aux_views: list[tuple[str, str]] | None = None) -> dict:
    """Look at the chosen scene frame and rebuild the massing from what is visible."""
    import base64
    import requests

    cfg = settings["providers"].get("vision") or {}
    base = (cfg.get("base_url") or "").rstrip("/")
    key = cfg.get("api_key") or ""
    model = step_cfg.get("model") or cfg.get("model") or "deepseek-flash"
    if not base or not key:
        raise RuntimeError("视觉模型未配置（设置 → 视觉模型）")
    def _b64(path: str) -> str:
        with open(path, "rb") as fh:
            return base64.b64encode(fh.read()).decode()

    prompt = (
        f"场景描述：{description}\n"
        f"对象数量上限：{limit}\n\n"
        f"{VISION_RULES}\n\n只输出下面结构的 JSON：\n{VISION_SCHEMA}"
    )
    content: list[dict] = [{"type": "text", "text": prompt}]
    content.append({"type": "text", "text": "图 1：主透视图（以它为准：造型、材质、整体气氛）"})
    content.append({"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + _b64(image_path)}})
    for i, (label, vpath) in enumerate(aux_views or [], start=2):
        if not vpath or not os.path.isfile(vpath):
            continue
        if "以此为准" in label:
            note = f"图 {i}：{label}"
        else:
            note = f"图 {i}：{label}（辅助参考：只用来核对平面位置与高宽比例，造型仍以图 1 为准）"
        content.append({"type": "text", "text": note})
        content.append({"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + _b64(vpath)}})
    if aux_views:
        log(f"视觉布局输入：主图 + {len(aux_views)} 张辅助视图")
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": content}],
        "max_tokens": 8000,
        "temperature": 0.2,
        "response_format": {"type": "json_object"},
    }
    log(f"视觉模型 {model} 正在读图…")

    def _ask(msgs: list[dict], use_json_mode: bool) -> str:
        body = dict(payload)
        body["messages"] = msgs
        if not use_json_mode:
            body.pop("response_format", None)
        resp = requests.post(
            base + "/chat/completions",
            headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
            json=body, timeout=240,
        )
        if resp.status_code >= 400 and use_json_mode:
            body.pop("response_format", None)
            resp = requests.post(
                base + "/chat/completions",
                headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
                json=body, timeout=240,
            )
        if resp.status_code >= 400:
            raise RuntimeError(f"视觉接口返回 {resp.status_code}: {resp.text[:200]}")
        msg = ((resp.json().get("choices") or [{}])[0].get("message") or {})
        return msg.get("content") or msg.get("reasoning_content") or ""

    reminder = {
        "role": "user",
        "content": "上一次输出不合格。只输出一个 JSON 对象，第一个字符必须是 {，最后一个字符必须是 }。"
                   "不要解释、不要 Markdown、不要列表，objects 数组里每一项都要有 label/prim/size/pos。",
    }
    raw = None
    text = ""
    for attempt in range(2):
        msgs = [{"role": "user", "content": content}] if attempt == 0 else [
            {"role": "user", "content": content},
            reminder,
        ]
        text = _ask(msgs, attempt == 0)
        if not text.strip():
            continue
        try:
            raw = llm.parse_json(text)
        except Exception:
            raw = None
        if not isinstance(raw, dict) or not raw.get("objects"):
            blocks = [b for b in _json_blocks(text) if b.get("objects")]
            blocks.sort(key=lambda b: len(b.get("objects") or []), reverse=True)
            raw = blocks[0] if blocks else None
        if isinstance(raw, dict) and raw.get("objects"):
            break
    if not isinstance(raw, dict) or not raw.get("objects"):
        snippet = " ".join((text or "").split())[:160]
        raise RuntimeError("视觉模型没有返回可用的布局 JSON：" + snippet)
    layout = _normalize_layout(raw, description, limit)
    layout["source"] = "vision"
    layout["detailed"] = True
    layout["note"] = f"按场景图重建（{model}）"
    log(f"视觉布局：{len(layout['objects'])} 个对象 · {layout.get('title', '')[:20]}")
    return layout
