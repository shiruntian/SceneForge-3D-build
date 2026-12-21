"""General-purpose reusable asset catalog (10 families, ~190 entries).

The species library (``asset_presets.py``) only covers trees/rocks. This module
is the wider library the scene builder draws from: environment dressing,
interior modules, terrain props, street furniture, industrial/sci-fi parts,
vehicle attachments, character props, materials/decals, effects and modular
kits.

Not every entry is a 3D mesh, and not every mesh should come from image-to-3D:

============  ==================================================  ==============
strategy      what it is                                          how it's made
============  ==================================================  ==============
ai            organic shapes (rocks, stumps, barrels, tires)      TRELLIS.2 PBR
procedural    regular geometry (bricks, pipes, rails, gears)      Blender, ~1 s
modular       snap-aligned kits (wall/floor/road/rail modules)    Blender, ~1 s
material      tiled PBR texture sets                               Pillow, ~0.1 s
decal         transparent overlay cards                            Pillow, ~0.1 s
effect        emissive/particle cards (never a static mesh)        Pillow, ~0.1 s
============  ==================================================  ==============

Only ``ai`` entries need the GPU; everything else is generated offline in
seconds and is safe to refresh on every idle-time run. ``ai`` entries join the
same skip-if-present prebuild queue as the species assets.

Layout::

    assets/library/catalog/<id>/
        model.glb                     ai / procedural / modular
        preview.jpg
        albedo.png / mask.png         material / decal / effect
        meta.json                     full catalog metadata + generator info

The public helpers mirror ``asset_presets`` so ``pipeline`` can consume both
libraries through one code path.
"""
from __future__ import annotations

import json
import shutil
import time
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parents[1]
CATALOG_ROOT = APP_ROOT / "assets" / "library" / "catalog"

STRATEGIES = ("ai", "procedural", "modular", "material", "decal", "effect")
MESH_STRATEGIES = ("ai", "procedural", "modular")
IMAGE_STRATEGIES = ("material", "decal", "effect")

CATEGORIES: list[dict] = [
    {"no": 1, "key": "environment", "label": "环境装饰类", "default": "ai"},
    {"no": 2, "key": "interior", "label": "建筑与室内模块", "default": "procedural"},
    {"no": 3, "key": "terrain", "label": "自然与地形小件", "default": "ai"},
    {"no": 4, "key": "street", "label": "城市与街道小件", "default": "ai"},
    {"no": 5, "key": "industrial", "label": "工业/科幻小件", "default": "procedural"},
    {"no": 6, "key": "vehicle", "label": "交通与载具附件", "default": "procedural"},
    {"no": 7, "key": "props", "label": "角色/道具附件", "default": "ai"},
    {"no": 8, "key": "surface", "label": "材质、贴图与贴花", "default": "material"},
    {"no": 9, "key": "effects", "label": "特效与环境小特效", "default": "effect"},
    {"no": 10, "key": "modular", "label": "模块化套件", "default": "modular"},
]
CATEGORY_BY_NO = {c["no"]: c for c in CATEGORIES}

# (cat, group, id, label, en, strategy, kind, material, size "w,d,h", tags)
# `en` doubles as the image-to-3D prompt for `ai` entries, so those are written
# as a single isolated subject on a plain background (never a whole scene).
_ROWS: list[tuple] = [
    # ---------------------------------------------------------------- 1 环境装饰
    (1, "石块与地形", "stone_block", "石块", "a single rough weathered grey stone block, chipped edges, isolated on a plain background", "ai", "rock", "stone", "0.9,0.8,0.7", "石块,石头,rock,stone,大石块"),
    (1, "石块与地形", "rubble_pile", "碎石堆", "a small pile of broken angular stone rubble and gravel, isolated on a plain background", "ai", "rock", "stone", "1.4,1.2,0.5", "碎石,碎石堆,瓦砾,rubble,石堆"),
    (1, "石块与地形", "pebble", "卵石", "a single smooth rounded river pebble, wet grey surface, isolated on a plain background", "ai", "rock", "stone", "0.3,0.24,0.18", "卵石,鹅卵石,pebble,小石头"),
    (1, "石块与地形", "dirt_mound", "土堆", "a low mound of dark brown loose garden soil, isolated on a plain background", "ai", "ground", "dirt", "1.6,1.4,0.4", "土堆,泥土堆,dirt,土"),
    (1, "石块与地形", "sand_pile", "沙堆", "a small cone-shaped pile of fine pale sand, isolated on a plain background", "ai", "ground", "sand", "1.5,1.5,0.5", "沙堆,沙子,sand"),
    (1, "植被小件", "grass_tuft", "草丛", "a single dense tuft of wild green grass blades, isolated on a plain background", "ai", "plant", "grass", "0.6,0.6,0.5", "草丛,野草,grass,草"),
    (1, "植被小件", "wildflower", "小花", "a small clump of tiny white and yellow wildflowers with green stems, isolated on a plain background", "ai", "plant", "foliage", "0.4,0.4,0.45", "小花,野花,flower,花"),
    (1, "植被小件", "dead_branch", "枯枝", "a single dry twisted leafless tree branch with rough bark, isolated on a plain background", "ai", "plant", "wood", "1.2,0.3,0.25", "枯枝,干枝,branch,树枝"),
    (1, "植被小件", "fallen_leaves", "落叶堆", "a small scattered pile of dry brown autumn leaves, isolated on a plain background", "ai", "plant", "foliage", "1.0,0.9,0.12", "落叶,枯叶,leaves,落叶堆"),
    (1, "木质小件", "tree_stump", "树桩", "a single cut tree stump with visible growth rings and rough bark, isolated on a plain background", "ai", "wood", "wood", "0.8,0.8,0.6", "树桩,stump,木桩"),
    (1, "木质小件", "fallen_log", "倒木", "a single weathered fallen tree log with peeling bark and moss, isolated on a plain background", "ai", "wood", "wood", "2.4,0.8,0.7", "倒木,原木,log,枯木"),
    (1, "木质小件", "wood_plank", "木板", "a single weathered rough sawn wooden plank board", "procedural", "wood", "wood", "1.6,0.28,0.06", "木板,板材,plank,board"),
    (1, "木质小件", "wood_crate", "木箱", "a single rustic wooden shipping crate with visible plank seams and corner braces, isolated on a plain background", "ai", "prop", "wood", "0.9,0.9,0.9", "木箱,箱子,crate,木箱子"),
    (1, "木质小件", "wood_barrel", "木桶", "a single old oak barrel with iron hoops and vertical staves, isolated on a plain background", "ai", "prop", "wood", "0.8,0.8,1.0", "木桶,barrel,桶"),
    (1, "路障与围挡", "barricade", "路障", "a wooden sawhorse road barricade with striped reflector board", "procedural", "fixture", "wood", "1.8,0.5,1.0", "路障,barricade,障碍物"),
    (1, "路障与围挡", "traffic_cone", "锥桶", "an orange traffic cone with a white reflective band", "procedural", "fixture", "plastic", "0.4,0.4,0.7", "锥桶,交通锥,cone,路锥"),
    (1, "路障与围挡", "fence_wood", "围栏", "a section of rustic wooden post-and-rail fence", "procedural", "fixture", "wood", "2.0,0.12,1.2", "围栏,木栅栏,fence,栅栏"),
    (1, "路障与围挡", "wire_mesh", "铁丝网", "a section of chain link wire mesh fence with two steel posts", "procedural", "fixture", "metal", "2.0,0.08,1.6", "铁丝网,chainlink,铁网,mesh"),
    (1, "路障与围挡", "railing", "栏杆", "a section of simple steel hand railing with two horizontal rails", "procedural", "fixture", "metal", "2.0,0.08,1.0", "栏杆,扶手,railing"),
    (1, "地面设施", "manhole", "井盖", "a round cast iron manhole cover with radial tread pattern", "procedural", "fixture", "metal", "0.7,0.7,0.05", "井盖,manhole,下水道盖"),
    (1, "地面设施", "drain", "排水口", "a rectangular steel storm drain grate with parallel slots", "procedural", "fixture", "metal", "0.6,0.4,0.05", "排水口,drain,下水道,格栅盖"),
    (1, "地面设施", "vent_grate", "通风口", "a square steel ventilation grille with horizontal louvres", "procedural", "fixture", "metal", "0.6,0.6,0.08", "通风口,vent,风口,百叶"),
    (1, "地面设施", "pipe_run", "管道", "a straight section of round steel pipe with two flanged ends", "procedural", "fixture", "metal", "2.0,0.25,0.25", "管道,管子,pipe,管线"),
    (1, "地面设施", "valve_wheel", "阀门", "a round red handwheel valve on a short pipe stub", "procedural", "fixture", "metal", "0.5,0.5,0.6", "阀门,valve,阀,手轮"),
    (1, "街道杆牌", "utility_pole", "电线杆", "a tall wooden utility pole with a crossarm and two insulators", "procedural", "fixture", "wood", "0.3,0.3,7.0", "电线杆,pole,电杆"),
    (1, "街道杆牌", "street_lamp", "路灯", "a modern steel street lamp post with a curved arm and a rectangular lantern head", "procedural", "fixture", "metal", "0.3,0.3,6.0", "路灯,streetlamp,灯杆,街灯"),
    (1, "街道杆牌", "road_sign", "路牌", "a rectangular green road direction sign on a single steel post", "procedural", "fixture", "metal", "1.2,0.1,2.4", "路牌,roadsign,标志牌"),
    (1, "街道杆牌", "billboard", "广告牌", "a large rectangular billboard panel on two steel legs", "procedural", "fixture", "metal", "4.0,0.3,3.0", "广告牌,billboard,广告"),
    (1, "街道杆牌", "wayfinding_sign", "指示牌", "a small freestanding pedestrian wayfinding sign post with two arrow blades", "procedural", "fixture", "metal", "0.6,0.2,2.2", "指示牌,signpost,导向牌"),

    # ------------------------------------------------------------ 2 建筑与室内模块
    (2, "门窗与垂直交通", "door_window", "门窗", "a simple rectangular wooden door frame with a four-pane glazed window", "procedural", "module", "wood", "1.0,0.15,2.1", "门窗,door,window,门,窗"),
    (2, "门窗与垂直交通", "staircase", "楼梯", "a short straight flight of six wooden steps with a side stringer", "procedural", "module", "wood", "1.2,2.4,1.2", "楼梯,stair,台阶梯"),
    (2, "门窗与垂直交通", "step", "台阶", "a single rectangular stone step block", "procedural", "module", "stone", "1.2,0.35,0.18", "台阶,step,踏步,阶梯,石阶"),
    (2, "门窗与垂直交通", "handrail", "扶手", "a straight wooden handrail with two wall brackets", "procedural", "fixture", "wood", "2.0,0.1,0.12", "扶手,handrail,把手"),
    (2, "门窗与垂直交通", "guardrail", "护栏", "a steel guardrail section with vertical balusters", "procedural", "fixture", "metal", "2.0,0.1,1.1", "护栏,guardrail,防护栏"),
    (2, "墙地顶", "wall_brick", "墙砖", "a single rectangular clay brick with a slightly rough face", "procedural", "module", "brick", "0.24,0.12,0.08", "墙砖,brick,砖,砖块"),
    (2, "墙地顶", "floor_tile", "地板砖", "a single square glazed ceramic floor tile", "procedural", "module", "stone", "0.6,0.6,0.02", "地板砖,tile,地砖,瓷砖"),
    (2, "墙地顶", "skirting", "踢脚线", "a long narrow skirting board profile strip", "procedural", "module", "wood", "2.0,0.02,0.12", "踢脚线,skirting,baseboard,踢脚"),
    (2, "墙地顶", "ceiling_panel", "天花模块", "a square recessed ceiling panel with a thin frame", "procedural", "module", "plaster", "0.6,0.6,0.04", "天花模块,ceiling,吊顶,天花板"),
    (2, "家具大件", "shelf_rack", "货架", "a four-tier steel shelving rack with open sides", "procedural", "furniture", "metal", "1.2,0.5,2.0", "货架,shelf,rack,架子"),
    (2, "家具大件", "cabinet", "柜子", "a simple two-door wooden storage cabinet", "procedural", "furniture", "wood", "1.0,0.5,1.6", "柜子,cabinet,橱柜"),
    (2, "家具大件", "table", "桌子", "a plain rectangular wooden table with four legs", "procedural", "furniture", "wood", "1.4,0.8,0.75", "桌子,table,餐桌,木桌,桌"),
    (2, "家具大件", "chair", "椅子", "a simple wooden chair with a slatted back", "procedural", "furniture", "wood", "0.45,0.45,0.9", "椅子,chair,座椅"),
    (2, "家具大件", "stool", "凳子", "a plain round three-legged wooden stool", "procedural", "furniture", "wood", "0.4,0.4,0.5", "凳子,stool,板凳,圆凳"),
    (2, "软装", "bed", "床", "a simple single bed frame with a mattress and headboard", "procedural", "furniture", "wood", "2.0,1.0,0.9", "床,bed,床垫"),
    (2, "软装", "sofa", "沙发", "a two-seat upholstered sofa with two arms and a low back", "procedural", "furniture", "fabric", "1.8,0.9,0.85", "沙发,sofa,couch"),
    (2, "软装", "lamp", "灯具", "a simple table lamp with a conical shade and a round base", "procedural", "fixture", "metal", "0.35,0.35,0.55", "灯具,台灯,lamp,灯"),
    (2, "软装", "carpet", "地毯", "a flat rectangular woven rug with a border", "procedural", "furniture", "fabric", "2.0,1.4,0.02", "地毯,rug,carpet"),
    (2, "软装", "curtain", "窗帘", "a hanging pleated fabric curtain panel", "procedural", "furniture", "fabric", "1.2,0.08,2.2", "窗帘,curtain,布帘"),
    (2, "收纳与器皿", "bookshelf", "书架", "a tall wooden bookshelf with five shelves", "procedural", "furniture", "wood", "0.9,0.3,2.0", "书架,bookshelf,书柜"),
    (2, "收纳与器皿", "storage_box", "箱子", "a plain lidded wooden storage box", "procedural", "prop", "wood", "0.7,0.5,0.45", "箱子,box,收纳箱"),
    (2, "收纳与器皿", "storage_bin", "收纳盒", "a small open plastic storage bin", "procedural", "prop", "plastic", "0.4,0.3,0.25", "收纳盒,bin,塑料盒"),
    (2, "收纳与器皿", "bottle_jar", "瓶罐", "a single glass bottle with a narrow neck and a cork", "procedural", "prop", "glass", "0.12,0.12,0.32", "瓶罐,bottle,jar,瓶子,罐子"),
    (2, "收纳与器皿", "tableware", "餐具", "a simple ceramic plate with a matching bowl", "procedural", "prop", "ceramic", "0.3,0.3,0.08", "餐具,plate,盘子,碗"),
    (2, "五金件", "light_switch", "开关", "a square wall light switch plate with one rocker", "procedural", "fixture", "plastic", "0.09,0.02,0.09", "开关,switch,电开关"),
    (2, "五金件", "socket", "插座", "a square wall power outlet plate with two sockets", "procedural", "fixture", "plastic", "0.09,0.02,0.09", "插座,socket,电源插座"),
    (2, "五金件", "door_handle", "门把手", "a round brass door knob on a circular rose", "procedural", "fixture", "metal", "0.12,0.08,0.12", "门把手,门把,handle,knob"),
    (2, "五金件", "hook", "挂钩", "a single bent steel wall hook", "procedural", "fixture", "metal", "0.06,0.08,0.12", "挂钩,hook,钩子"),
    (2, "五金件", "hanger", "衣架", "a triangular wire clothes hanger with a hook", "procedural", "prop", "metal", "0.42,0.02,0.24", "衣架,hanger,挂衣架"),

    # ------------------------------------------------------------ 3 自然与地形小件
    (3, "岩体", "rock_cluster", "岩石组", "a tight cluster of three weathered angular granite rocks, isolated on a plain background", "ai", "rock", "stone", "2.2,1.6,1.3", "岩石组,rock,石头堆,岩块"),
    (3, "岩体", "cliff_module", "悬崖模块", "a single vertical weathered rock cliff face chunk with a flat back, isolated on a plain background", "ai", "rock", "stone", "2.5,1.2,3.0", "悬崖,cliff,岩壁,崖壁"),
    (3, "岩体", "cave_rock", "洞穴石块", "a dark damp cave rock chunk with rough wet surfaces, isolated on a plain background", "ai", "rock", "stone", "1.4,1.2,1.0", "洞穴石块,cave,洞穴,溶洞石"),
    (3, "植被", "mushroom", "蘑菇", "a small cluster of two red-capped white-spotted forest mushrooms, isolated on a plain background", "ai", "plant", "foliage", "0.3,0.3,0.3", "蘑菇,mushroom,菌菇"),
    (3, "植被", "moss_patch", "苔藓", "a low patch of dense green moss on a thin bark base, isolated on a plain background", "ai", "plant", "moss", "0.6,0.5,0.1", "苔藓,moss,青苔"),
    (3, "植被", "vine", "藤蔓", "a hanging trailing green ivy vine with small leaves, isolated on a plain background", "ai", "plant", "foliage", "0.4,0.2,1.4", "藤蔓,vine,爬山虎,藤"),
    (3, "植被", "reed", "芦苇", "a small clump of tall dry reeds with feathery seed heads, isolated on a plain background", "ai", "plant", "grass", "0.6,0.5,1.6", "芦苇,reed,水草丛"),
    (3, "植被", "waterweed", "水草", "a bunch of long green submerged water weed strands, isolated on a plain background", "ai", "plant", "foliage", "0.5,0.4,0.9", "水草,aquatic,水藻"),
    (3, "树木残件", "tree_root", "树根", "a gnarled exposed tree root with several branching fingers, isolated on a plain background", "ai", "wood", "wood", "1.6,1.2,0.6", "树根,root,根系"),
    (3, "树木残件", "bark_chip", "树皮碎片", "a few loose curled pieces of rough tree bark, isolated on a plain background", "ai", "wood", "wood", "0.5,0.4,0.12", "树皮,bark,树皮碎片"),
    (3, "水体", "water_foam", "水面泡沫", "a thin irregular patch of white water foam", "decal", "decal", "water", "1.0,1.0,0.01", "水面泡沫,foam,泡沫,水花边"),
    (3, "水体", "water_splash", "水花", "a small frozen splash of clear water droplets and a crown shape, isolated on a plain background", "ai", "effect", "water", "0.6,0.6,0.5", "水花,splash,溅水"),
    (3, "水体", "fountain_part", "喷泉小件", "a small carved stone fountain spout with a scalloped basin, isolated on a plain background", "ai", "prop", "stone", "0.8,0.8,0.7", "喷泉,fountain,喷水池"),
    (3, "寒带与火山", "snow_pile", "雪堆", "a low rounded pile of clean white snow, isolated on a plain background", "ai", "ground", "snow", "1.6,1.3,0.5", "雪堆,snow,积雪"),
    (3, "寒带与火山", "icicle", "冰锥", "a single long translucent pointed icicle, isolated on a plain background", "ai", "effect", "ice", "0.1,0.1,0.8", "冰锥,icicle,冰柱"),
    (3, "寒带与火山", "volcanic_rock", "火山岩", "a single porous black volcanic basalt rock with holes, isolated on a plain background", "ai", "rock", "stone", "0.9,0.8,0.7", "火山岩,basalt,玄武岩"),
    (3, "寒带与火山", "lava_rock", "熔岩块", "a dark cracked rock chunk with glowing orange lava veins, isolated on a plain background", "ai", "rock", "stone", "1.0,0.9,0.6", "熔岩,lava,岩浆石,熔岩块"),

    # ------------------------------------------------------------ 4 城市与街道小件
    (4, "街道设施", "trash_bin", "垃圾桶", "a cylindrical metal outdoor litter bin with a domed top, isolated on a plain background", "ai", "prop", "metal", "0.55,0.55,0.9", "垃圾桶,trash,bin,垃圾箱"),
    (4, "街道设施", "mailbox", "邮箱", "a classic blue freestanding postal mailbox with a rounded top, isolated on a plain background", "ai", "prop", "metal", "0.5,0.5,1.3", "邮箱,mailbox,邮筒"),
    (4, "街道设施", "fire_hydrant", "消防栓", "a red cast iron fire hydrant with two side caps, isolated on a plain background", "ai", "prop", "metal", "0.4,0.4,0.8", "消防栓,hydrant,消火栓"),
    (4, "街道设施", "bench", "长椅", "a wooden park bench with a slatted seat and back and two cast iron legs, isolated on a plain background", "ai", "furniture", "wood", "1.6,0.6,0.9", "长椅,bench,公园椅,座椅,木凳,长凳,凳"),
    (4, "街道设施", "bus_stop_sign", "公交站牌", "a bus stop sign post with a rectangular route board and a small shelter roof", "procedural", "fixture", "metal", "0.8,0.4,2.6", "公交站牌,bus stop,站牌"),
    (4, "街道设施", "newsstand", "报刊亭", "a small enclosed street newspaper kiosk with a glazed front and a flat roof, isolated on a plain background", "ai", "prop", "metal", "2.0,1.4,2.2", "报刊亭,kiosk,报亭"),
    (4, "街道设施", "vending_machine", "自动售货机", "a tall rectangular vending machine with a glazed front and a button panel, isolated on a plain background", "ai", "prop", "metal", "1.0,0.8,1.9", "自动售货机,vending,售货机"),
    (4, "街道设施", "bike_rack", "自行车架", "a U-shaped steel bicycle parking rack", "procedural", "fixture", "metal", "0.8,0.1,0.8", "自行车架,bike rack,车架"),
    (4, "街道设施", "bollard", "停车桩", "a short cylindrical steel bollard with a domed cap", "procedural", "fixture", "metal", "0.18,0.18,0.9", "停车桩,bollard,隔离桩,路桩"),
    (4, "街道设施", "jersey_barrier", "隔离墩", "a concrete jersey road barrier with sloped ends", "procedural", "fixture", "concrete", "2.0,0.6,0.8", "隔离墩,barrier,水泥墩"),
    (4, "地面杂物", "litter", "地面垃圾", "a small scattered pile of street litter and crumpled paper, isolated on a plain background", "ai", "prop", "paper", "0.7,0.6,0.1", "地面垃圾,litter,垃圾"),
    (4, "地面杂物", "cardboard_box", "纸箱", "a single flattened brown cardboard box with folded flaps, isolated on a plain background", "ai", "prop", "paper", "0.6,0.5,0.4", "纸箱,cardboard,纸盒,箱子"),
    (4, "地面杂物", "plastic_bag", "塑料袋", "a crumpled thin white plastic shopping bag, isolated on a plain background", "ai", "prop", "plastic", "0.35,0.3,0.4", "塑料袋,plastic bag,袋子"),
    (4, "地面杂物", "bottle_litter", "瓶子", "a single empty clear plastic bottle lying on its side, isolated on a plain background", "ai", "prop", "glass", "0.25,0.1,0.1", "瓶子,bottle,饮料瓶,空瓶"),
    (4, "店铺招牌", "neon_sign", "霓虹灯牌", "a glowing tube neon sign in the shape of a simple arrow on a dark backing", "effect", "effect", "emissive", "1.2,0.1,0.5", "霓虹灯牌,neon,霓虹,灯牌"),
    (4, "店铺招牌", "shop_sign", "店铺小招牌", "a small rectangular hanging shop sign board on a bracket", "procedural", "fixture", "wood", "0.9,0.08,0.5", "店铺招牌,shop sign,招牌,小招牌"),
    (4, "店铺招牌", "awning", "遮阳棚", "a striped fabric shop awning with a scalloped front edge, isolated on a plain background", "ai", "fixture", "fabric", "2.4,1.0,0.6", "遮阳棚,awning,雨棚,棚子"),

    # ------------------------------------------------------------ 5 工业/科幻小件
    (5, "管件", "pipe_joint", "接头", "a short steel pipe elbow joint with two flanges", "procedural", "fixture", "metal", "0.4,0.4,0.4", "接头,joint,elbow,弯头"),
    (5, "管件", "flange", "法兰", "a round steel bolt flange ring with eight bolt holes", "procedural", "fixture", "metal", "0.4,0.4,0.06", "法兰,flange,法兰盘"),
    (5, "管件", "gauge", "仪表盘", "a round analogue pressure gauge with a dial face and a bezel", "procedural", "fixture", "metal", "0.2,0.1,0.2", "仪表盘,gauge,仪表,表盘"),
    (5, "电控", "control_box", "控制箱", "a wall mounted grey steel electrical control cabinet with a door", "procedural", "fixture", "metal", "0.6,0.25,0.8", "控制箱,control box,电控箱,配电箱"),
    (5, "电控", "button_panel", "按钮面板", "a rectangular control panel with three push buttons and two indicator lights", "procedural", "fixture", "metal", "0.3,0.08,0.2", "按钮面板,button panel,控制面板"),
    (5, "电控", "warning_light", "警示灯", "a small dome-shaped amber warning beacon on a base", "procedural", "fixture", "plastic", "0.15,0.15,0.22", "警示灯,beacon,警报灯"),
    (5, "电控", "cable", "线缆", "a coiled length of thick black electrical cable", "procedural", "fixture", "rubber", "0.5,0.5,0.15", "线缆,cable,电线,电缆"),
    (5, "容器与搬运", "gas_cylinder", "气瓶", "a tall compressed gas cylinder with a valve cap", "procedural", "prop", "metal", "0.3,0.3,1.4", "气瓶,gas cylinder,气罐,钢瓶"),
    (5, "容器与搬运", "oil_drum", "油桶", "a standard ribbed steel oil drum with a lid", "procedural", "prop", "metal", "0.6,0.6,0.9", "油桶,drum,铁桶,油罐"),
    (5, "容器与搬运", "toolbox", "工具箱", "a red metal portable toolbox with a folding handle, isolated on a plain background", "ai", "prop", "metal", "0.5,0.25,0.3", "工具箱,toolbox,工具盒"),
    (5, "容器与搬运", "pallet", "托盘", "a standard wooden shipping pallet with nine support blocks", "procedural", "prop", "wood", "1.2,0.8,0.15", "托盘,pallet,栈板,卡板"),
    (5, "容器与搬运", "cargo_box", "货箱", "a large ribbed steel shipping container box, isolated on a plain background", "ai", "prop", "metal", "1.6,1.2,1.2", "货箱,cargo,集装箱,货柜"),
    (5, "机械零件", "machine_part", "机械零件", "a compact cast steel machine housing with bolt lugs, isolated on a plain background", "ai", "prop", "metal", "0.6,0.5,0.4", "机械零件,machine part,机件"),
    (5, "机械零件", "gear", "齿轮", "a steel spur gear with sixteen teeth and a centre bore", "procedural", "prop", "metal", "0.5,0.5,0.08", "齿轮,gear,齿盘"),
    (5, "机械零件", "heatsink", "散热片", "an aluminium finned heatsink block with eight parallel fins", "procedural", "prop", "metal", "0.4,0.3,0.2", "散热片,heatsink,散热鳍片"),
    (5, "机械零件", "grille", "格栅", "a square steel grille with a grid of crossing bars", "procedural", "fixture", "metal", "0.6,0.6,0.05", "格栅,grille,铁栅,网格"),
    (5, "科幻模块", "sci_door", "科幻舱门", "a futuristic sliding hatch door with beveled armour plates and glowing seam lines, isolated on a plain background", "ai", "module", "metal", "1.4,0.25,2.2", "科幻舱门,sci-fi door,舱门,太空门"),
    (5, "科幻模块", "terminal", "终端", "a freestanding sci-fi computer terminal with an angled screen and a pedestal, isolated on a plain background", "ai", "prop", "metal", "0.7,0.6,1.4", "终端,terminal,控制台"),
    (5, "科幻模块", "locker", "储物柜", "a tall steel locker cabinet with two doors and vent slots", "procedural", "furniture", "metal", "0.6,0.5,1.9", "储物柜,locker,更衣柜,柜子"),
    (5, "科幻模块", "energy_module", "能量模块", "a compact glowing blue energy cell module in a metal cage frame, isolated on a plain background", "ai", "prop", "emissive", "0.5,0.5,0.8", "能量模块,energy cell,电池模块"),

    # ------------------------------------------------------------ 6 交通与载具附件
    (6, "车辆附件", "tire", "轮胎", "a single black rubber car tyre with visible tread, isolated on a plain background", "ai", "part", "rubber", "0.65,0.65,0.25", "轮胎,tire,tyre,车胎"),
    (6, "车辆附件", "wheel_hub", "轮毂", "a five-spoke alloy wheel hub with a centre cap", "procedural", "part", "metal", "0.42,0.42,0.18", "轮毂,wheel hub,rim,轮圈"),
    (6, "车辆附件", "headlight", "车灯", "a rectangular car headlamp unit with a clear lens", "procedural", "part", "glass", "0.3,0.15,0.2", "车灯,headlight,大灯,前灯"),
    (6, "车辆附件", "mirror", "后视镜", "a car wing mirror with a short stalk and a reflective face", "procedural", "part", "plastic", "0.25,0.15,0.15", "后视镜,mirror,倒车镜"),
    (6, "车辆附件", "license_plate", "车牌", "a flat rectangular vehicle licence plate with four bolt holes", "procedural", "part", "metal", "0.44,0.02,0.14", "车牌,license plate,牌照"),
    (6, "停车设施", "parking_block", "停车挡", "a long concrete wheel stop block with chamfered ends", "procedural", "fixture", "concrete", "1.8,0.2,0.15", "停车挡,wheel stop,挡车器"),
    (6, "停车设施", "charging_pile", "充电桩", "a freestanding electric vehicle charging pedestal with a screen and a coiled cable", "procedural", "fixture", "metal", "0.4,0.35,1.5", "充电桩,charger,充电柱"),
    (6, "船用附件", "oar", "船桨", "a single wooden rowing oar with a flat blade", "procedural", "part", "wood", "2.2,0.12,0.06", "船桨,oar,桨"),
    (6, "船用附件", "anchor", "锚", "a traditional steel ship anchor with a stock and two flukes, isolated on a plain background", "ai", "part", "metal", "0.9,0.7,1.2", "锚,anchor,船锚"),
    (6, "船用附件", "buoy", "浮标", "a red and white striped spherical marine marker buoy, isolated on a plain background", "ai", "prop", "plastic", "0.6,0.6,0.9", "浮标,buoy,航标"),
    (6, "船用附件", "rope", "绳索", "a coiled thick hemp rope with visible twisted fibres, isolated on a plain background", "ai", "prop", "fabric", "0.5,0.5,0.2", "绳索,rope,麻绳,绳子"),
    (6, "船用附件", "life_ring", "救生圈", "an orange and white ring lifebuoy with four white bands, isolated on a plain background", "ai", "prop", "plastic", "0.7,0.7,0.16", "救生圈,life ring,救生浮圈"),
    (6, "飞行器附件", "antenna", "天线", "a short steel whip antenna on a round base", "procedural", "part", "metal", "0.1,0.1,0.8", "天线,antenna,天线杆"),
    (6, "飞行器附件", "thruster_module", "推进器模块", "a compact sci-fi thruster nozzle module with a flared bell and cooling fins, isolated on a plain background", "ai", "part", "metal", "0.6,0.6,0.9", "推进器,thruster,喷口,引擎模块"),
    (6, "飞行器附件", "aircraft_pod", "飞船外挂件", "a small streamlined sci-fi external equipment pod with panel lines, isolated on a plain background", "ai", "part", "metal", "1.2,0.5,0.5", "外挂件,pod,飞船挂件,吊舱"),

    # ------------------------------------------------------------ 7 角色/道具附件
    (7, "装备", "weapon", "武器", "a simple medieval iron short sword with a leather wrapped grip, isolated on a plain background", "ai", "prop", "metal", "0.2,0.9,0.08", "武器,sword,剑,兵器"),
    (7, "装备", "tool", "工具", "a classic claw hammer with a wooden handle, isolated on a plain background", "ai", "prop", "metal", "0.15,0.35,0.06", "工具,hammer,锤子,工具"),
    (7, "装备", "backpack", "背包", "a worn brown leather travelling backpack with straps, isolated on a plain background", "ai", "prop", "fabric", "0.4,0.3,0.6", "背包,backpack,行囊,包"),
    (7, "装备", "helmet", "头盔", "a plain steel medieval helmet with a nose guard, isolated on a plain background", "ai", "prop", "metal", "0.3,0.3,0.35", "头盔,helmet,盔,钢盔"),
    (7, "装备", "armor_plate", "护甲片", "a single curved steel shoulder armour plate with rivets, isolated on a plain background", "ai", "prop", "metal", "0.35,0.3,0.12", "护甲片,armor,甲片,肩甲"),
    (7, "随身物品", "cup", "杯子", "a simple ceramic drinking mug with a handle, isolated on a plain background", "ai", "prop", "ceramic", "0.12,0.12,0.14", "杯子,cup,mug,水杯"),
    (7, "随身物品", "book", "书本", "a single closed leather bound book with a spine, isolated on a plain background", "ai", "prop", "paper", "0.18,0.24,0.04", "书本,book,书籍"),
    (7, "随身物品", "key", "钥匙", "a single old fashioned iron skeleton key, isolated on a plain background", "ai", "prop", "metal", "0.05,0.15,0.02", "钥匙,key,锁匙"),
    (7, "随身物品", "wallet", "钱包", "a folded brown leather wallet, isolated on a plain background", "ai", "prop", "fabric", "0.12,0.1,0.03", "钱包,wallet,钱夹"),
    (7, "随身物品", "vial", "药瓶", "a small corked glass potion vial filled with amber liquid, isolated on a plain background", "ai", "prop", "glass", "0.07,0.07,0.16", "药瓶,vial,药水瓶,小瓶"),
    (7, "光源道具", "torch", "火把", "a wooden torch with a tar-soaked rag head, isolated on a plain background", "ai", "prop", "wood", "0.1,0.1,0.7", "火把,torch,火炬"),
    (7, "光源道具", "lantern", "灯笼", "a hanging red paper lantern with a metal frame, isolated on a plain background", "ai", "prop", "paper", "0.35,0.35,0.5", "灯笼,lantern,纸灯笼"),
    (7, "光源道具", "handheld_lamp", "提灯", "an old oil lantern with a glass chimney and a carrying handle, isolated on a plain background", "ai", "prop", "metal", "0.2,0.2,0.4", "提灯,oil lamp,马灯,油灯"),
    (7, "光源道具", "candle", "蜡烛", "a short white wax candle with a wick and a small brass holder, isolated on a plain background", "ai", "prop", "wax", "0.1,0.1,0.2", "蜡烛,candle,烛台"),
    (7, "奇幻道具", "treasure_chest", "宝箱", "a small wooden treasure chest with iron bands and a curved lid, isolated on a plain background", "ai", "prop", "wood", "0.7,0.5,0.5", "宝箱,chest,箱子,藏宝箱"),
    (7, "奇幻道具", "scroll", "卷轴", "a rolled parchment scroll tied with a leather cord, isolated on a plain background", "ai", "prop", "paper", "0.1,0.35,0.1", "卷轴,scroll,羊皮卷"),
    (7, "奇幻道具", "potion", "药水", "a round glass flask filled with glowing green liquid and a cork, isolated on a plain background", "ai", "prop", "glass", "0.14,0.14,0.24", "药水,potion,药剂,药水瓶"),
    (7, "奇幻道具", "coin", "金币", "a small stack of three worn gold coins, isolated on a plain background", "ai", "prop", "metal", "0.1,0.1,0.04", "金币,coin,钱币,硬币"),

    # ------------------------------------------------------------ 8 材质/贴图/贴花
    (8, "PBR 材质", "brick_wall_mat", "砖墙材质", "seamless red clay brick wall texture with mortar joints", "material", "material", "brick", "1,1,1", "砖墙,brick wall,红砖,墙材质"),
    (8, "PBR 材质", "wood_grain_mat", "木纹材质", "seamless warm oak wood grain plank texture", "material", "material", "wood", "1,1,1", "木纹,wood,木板纹理,木材"),
    (8, "PBR 材质", "metal_mat", "金属材质", "seamless brushed steel metal texture with fine scratches", "material", "material", "metal", "1,1,1", "金属,metal,钢板,金属材质"),
    (8, "PBR 材质", "concrete_mat", "混凝土材质", "seamless grey concrete texture with pores and small aggregate", "material", "material", "concrete", "1,1,1", "混凝土,concrete,水泥,砼"),
    (8, "PBR 材质", "dirt_mat", "泥土材质", "seamless dark brown soil ground texture with small clumps", "material", "material", "dirt", "1,1,1", "泥土,dirt,soil,地面土"),
    (8, "磨损贴花", "stain", "污渍", "irregular dark grime stain overlay with soft edges", "decal", "decal", "grime", "1,1,1", "污渍,stain,脏污,污迹"),
    (8, "磨损贴花", "scratch", "划痕", "a set of thin irregular scratch lines overlay", "decal", "decal", "wear", "1,1,1", "划痕,scratch,刮痕,擦痕"),
    (8, "磨损贴花", "crack", "裂缝", "a branching thin crack line overlay", "decal", "decal", "damage", "1,1,1", "裂缝,crack,裂纹,裂痕"),
    (8, "磨损贴花", "water_stain", "水渍", "a soft irregular water drip stain overlay with a darker rim", "decal", "decal", "water", "1,1,1", "水渍,water stain,水印"),
    (8, "磨损贴花", "rust", "锈迹", "orange brown rust streak overlay with speckles", "decal", "decal", "rust", "1,1,1", "锈迹,rust,铁锈,生锈"),
    (8, "标线标识", "road_marking", "地面标线", "a white dashed road lane marking overlay", "decal", "decal", "paint", "1,1,1", "地面标线,road marking,车道线,标线"),
    (8, "标线标识", "arrow_mark", "箭头标识", "a solid white directional arrow overlay", "decal", "decal", "paint", "1,1,1", "箭头,arrow,指示箭头"),
    (8, "标线标识", "warning_mark", "警示标识", "a yellow and black diagonal hazard stripe overlay", "decal", "decal", "paint", "1,1,1", "警示标识,warning,危险标线,黄黑条"),
    (8, "植被卡片", "foliage_card", "植被卡片", "a transparent alpha card of a leafy branch cluster", "decal", "decal", "foliage", "1,1,1", "植被卡片,foliage card,树叶卡片"),
    (8, "植被卡片", "grass_card", "草丛贴片", "a transparent alpha card of a tuft of grass blades", "decal", "decal", "grass", "1,1,1", "草丛贴片,grass card,草卡片,草片"),
    (8, "植被卡片", "leaf_texture", "树叶贴图", "seamless scattered green leaf litter texture", "material", "material", "foliage", "1,1,1", "树叶贴图,leaf,叶子纹理"),

    # ------------------------------------------------------------ 9 特效与小特效
    (9, "体积特效", "smoke", "烟雾", "a soft grey billowing smoke puff on a transparent background", "effect", "effect", "smoke", "1,1,1", "烟雾,smoke,烟,烟尘"),
    (9, "体积特效", "flame", "火焰", "a small orange yellow flame tongue on a transparent background", "effect", "effect", "emissive", "1,1,1", "火焰,flame,fire,火苗"),
    (9, "体积特效", "spark", "火花", "a burst of tiny bright orange sparks on a transparent background", "effect", "effect", "emissive", "1,1,1", "火花,spark,火星,溅射"),
    (9, "体积特效", "steam", "蒸汽", "a pale white rising steam wisp on a transparent background", "effect", "effect", "steam", "1,1,1", "蒸汽,steam,水汽"),
    (9, "体积特效", "dust", "灰尘", "a low hazy dust cloud on a transparent background", "effect", "effect", "dust", "1,1,1", "灰尘,dust,尘土,扬尘"),
    (9, "环境粒子", "rain_drop", "雨滴", "a scatter of thin falling rain streaks on a transparent background", "effect", "effect", "water", "1,1,1", "雨滴,rain,雨丝,下雨"),
    (9, "环境粒子", "falling_leaf", "落叶", "a few drifting autumn leaves on a transparent background", "effect", "effect", "foliage", "1,1,1", "落叶,falling leaf,飘叶"),
    (9, "环境粒子", "insect_swarm", "飞虫", "a small swarm of tiny dark flying insects on a transparent background", "effect", "effect", "insect", "1,1,1", "飞虫,insect,虫子,蚊虫"),
    (9, "环境粒子", "firefly", "萤火虫", "several small warm yellow glowing dots on a transparent background", "effect", "effect", "emissive", "1,1,1", "萤火虫,firefly,荧光点"),
    (9, "发光片", "glow_halo", "光晕", "a soft radial light halo on a transparent background", "effect", "effect", "emissive", "1,1,1", "光晕,halo,glow,辉光"),
    (9, "发光片", "neon_glow", "霓虹光", "a bright cyan neon tube glow on a transparent background", "effect", "effect", "emissive", "1,1,1", "霓虹光,neon glow,霓虹,发光管"),
    (9, "发光片", "lamp_glow", "灯罩发光片", "a warm downward cone of lamp light on a transparent background", "effect", "effect", "emissive", "1,1,1", "灯罩发光片,lamp glow,灯光片"),
    (9, "痕迹贴花", "footprint", "脚印", "a pair of dark shoe footprint impressions overlay", "decal", "decal", "grime", "1,1,1", "脚印,footprint,足迹,鞋印"),
    (9, "痕迹贴花", "tire_track", "轮胎印", "a pair of dark curved tyre track marks overlay", "decal", "decal", "grime", "1,1,1", "轮胎印,tire track,车辙,胎痕"),
    (9, "痕迹贴花", "bullet_hole", "弹孔", "a small dark bullet hole with a chipped rim overlay", "decal", "decal", "damage", "1,1,1", "弹孔,bullet hole,弹痕"),
    (9, "痕迹贴花", "damage_decal", "破损贴花", "an irregular chipped plaster damage patch overlay", "decal", "decal", "damage", "1,1,1", "破损,damage,破洞,剥落"),

    # ------------------------------------------------------------ 10 模块化套件
    (10, "建筑模块", "wall_module", "墙体模块", "a 2 m modular wall panel with a door opening and snap edges", "modular", "module", "plaster", "2.0,0.2,2.8", "墙体模块,wall module,墙板,墙体"),
    (10, "建筑模块", "floor_module", "地板模块", "a 2 m square modular floor tile with snap edges", "modular", "module", "wood", "2.0,2.0,0.1", "地板模块,floor module,地板,地台"),
    (10, "建筑模块", "ceiling_module", "天花板模块", "a 2 m square modular ceiling panel with a recess", "modular", "module", "plaster", "2.0,2.0,0.1", "天花板模块,ceiling module,吊顶模块"),
    (10, "道路模块", "road_module", "道路模块", "a 4 m straight asphalt road segment module", "modular", "module", "asphalt", "4.0,4.0,0.12", "道路模块,road module,路面,马路"),
    (10, "道路模块", "sidewalk_module", "人行道模块", "a 2 m straight concrete sidewalk slab module", "modular", "module", "concrete", "2.0,2.0,0.12", "人行道模块,sidewalk,人行道板"),
    (10, "道路模块", "curb_module", "路缘石模块", "a 2 m straight stone curb module with a chamfer", "modular", "module", "stone", "2.0,0.15,0.2", "路缘石,curb,路牙,路沿石"),
    (10, "围护模块", "fence_module", "围栏模块", "a 2 m modular wooden fence panel with two posts", "modular", "module", "wood", "2.0,0.12,1.2", "围栏模块,fence module,栅栏模块"),
    (10, "围护模块", "railing_module", "栏杆模块", "a 2 m modular steel railing panel with balusters", "modular", "module", "metal", "2.0,0.1,1.1", "栏杆模块,railing module,护栏模块"),
    (10, "围护模块", "stair_module", "楼梯模块", "a 1 m wide modular four-step stair flight", "modular", "module", "stone", "1.0,1.6,0.8", "楼梯模块,stair module,台阶模块"),
    (10, "管线模块", "pipe_module", "管道模块", "a 2 m straight modular pipe segment with coupling collars", "modular", "module", "metal", "2.0,0.3,0.3", "管道模块,pipe module,管段"),
    (10, "管线模块", "cable_module", "线缆模块", "a 2 m modular cable tray with three bundled cables", "modular", "module", "metal", "2.0,0.3,0.15", "线缆模块,cable module,桥架,线槽"),
    (10, "管线模块", "connector_module", "连接件模块", "a modular pipe corner connector block with four bolt flanges", "modular", "module", "metal", "0.5,0.5,0.5", "连接件模块,connector,接头模块"),
    (10, "地形过渡", "rock_transition", "岩石过渡模块", "a modular rock-to-ground transition wedge with a flat snap base", "modular", "module", "stone", "2.0,2.0,0.8", "岩石过渡,rock transition,地形衔接"),
    (10, "地形过渡", "vegetation_transition", "植被过渡模块", "a modular ground-to-grass transition strip with scattered tufts", "modular", "module", "grass", "2.0,2.0,0.15", "植被过渡,vegetation transition,草地衔接"),
    (10, "地形过渡", "terrain_transition", "地形过渡模块", "a modular sloped terrain ramp wedge with a flat snap base", "modular", "module", "dirt", "2.0,2.0,0.8", "地形过渡,terrain transition,坡地模块"),
]

# High-frequency entries are worth building first when the GPU is idle.
_PRIORITY_ONE = {
    "stone_block", "rubble_pile", "grass_tuft", "wood_crate", "wood_barrel",
    "tree_stump", "fallen_log", "rock_cluster", "moss_patch", "snow_pile",
    "volcanic_rock", "trash_bin", "bench", "bollard", "tire", "toolbox",
    "wall_brick", "floor_tile", "step", "pipe_run", "railing",
    "brick_wall_mat", "wood_grain_mat", "concrete_mat", "stain", "scratch",
    "wall_module", "floor_module", "road_module", "curb_module",
}


def _build() -> dict:
    out = {}
    for cat, group, key, label, en, strategy, kind, material, size, tags in _ROWS:
        if strategy not in STRATEGIES:
            raise ValueError("unknown strategy %r for %s" % (strategy, key))
        dims = [float(v) for v in str(size).split(",")]
        while len(dims) < 3:
            dims.append(1.0)
        out[key] = {
            "id": key,
            "cat": int(cat),
            "category": CATEGORY_BY_NO[int(cat)]["label"],
            "group": group,
            "label": label,
            "name": en,
            "strategy": strategy,
            "kind": kind,
            "material": material,
            "size": dims[:3],
            "tags": [t.strip() for t in str(tags).split(",") if t.strip()],
            "priority": 1 if key in _PRIORITY_ONE else 2,
        }
    if len(out) != len(_ROWS):
        raise ValueError("duplicate catalog id")
    return out


CATALOG: dict[str, dict] = _build()


# --------------------------------------------------------------- geometry hints
# Only mesh strategies need a shape. Anything not listed here falls back to a
# bevelled box sized from `size`; the Blender generator owns the real geometry.
SHAPES: dict[str, dict] = {
    "traffic_cone": {"prim": "cone", "r": 0.2, "h": 0.7},
    "manhole": {"prim": "cylinder", "r": 0.35, "depth": 0.05, "verts": 32},
    "pipe_run": {"prim": "pipe", "r": 0.11, "length": 2.0},
    "pipe_module": {"prim": "pipe", "r": 0.14, "length": 2.0, "collars": True},
    "pipe_joint": {"prim": "elbow", "r": 0.1, "length": 0.4},
    "flange": {"prim": "flange", "r": 0.2, "thickness": 0.06, "holes": 8},
    "valve_wheel": {"prim": "valve", "r": 0.22, "h": 0.55},
    "oil_drum": {"prim": "drum", "r": 0.3, "h": 0.9},
    "gas_cylinder": {"prim": "cylinder", "r": 0.14, "depth": 1.35, "verts": 24, "cap": True},
    "bollard": {"prim": "cylinder", "r": 0.09, "depth": 0.85, "verts": 20, "cap": True},
    "charging_pile": {"prim": "box", "dims": [0.4, 0.35, 1.5], "bevel": 0.03},
    "gear": {"prim": "gear", "r": 0.24, "thickness": 0.08, "teeth": 16},
    "heatsink": {"prim": "heatsink", "w": 0.4, "d": 0.3, "h": 0.2, "fins": 8},
    "grille": {"prim": "grille", "w": 0.6, "d": 0.6, "bars": 6},
    "drain": {"prim": "grille", "w": 0.6, "d": 0.4, "bars": 5},
    "vent_grate": {"prim": "louvre", "w": 0.6, "h": 0.6, "slats": 6},
    "pallet": {"prim": "pallet", "w": 1.2, "d": 0.8, "h": 0.15},
    "staircase": {"prim": "stairs", "w": 1.2, "steps": 6, "rise": 0.18, "run": 0.32},
    "stair_module": {"prim": "stairs", "w": 1.0, "steps": 4, "rise": 0.2, "run": 0.4},
    "railing": {"prim": "railing", "length": 2.0, "h": 1.0},
    "railing_module": {"prim": "railing", "length": 2.0, "h": 1.1},
    "guardrail": {"prim": "railing", "length": 2.0, "h": 1.1, "balusters": True},
    "fence_wood": {"prim": "fence", "length": 2.0, "h": 1.2},
    "fence_module": {"prim": "fence", "length": 2.0, "h": 1.2},
    "wire_mesh": {"prim": "mesh", "w": 2.0, "h": 1.6},
    "street_lamp": {"prim": "streetlamp", "h": 6.0},
    "utility_pole": {"prim": "pole", "h": 7.0, "crossarm": True},
    "road_sign": {"prim": "signpost", "w": 1.2, "h": 2.4},
    "billboard": {"prim": "billboard", "w": 4.0, "h": 3.0},
    "wayfinding_sign": {"prim": "signpost", "w": 0.6, "h": 2.2},
    "bus_stop_sign": {"prim": "signpost", "w": 0.8, "h": 2.6},
    "shop_sign": {"prim": "signboard", "w": 0.9, "h": 0.5},
    "bike_rack": {"prim": "urack", "w": 0.8, "h": 0.8},
    "antenna": {"prim": "cylinder", "r": 0.015, "depth": 0.8, "verts": 12},
    "cable": {"prim": "torus", "r": 0.22, "tube": 0.025},
    "rope": {"prim": "torus", "r": 0.22, "tube": 0.03},
    "life_ring": {"prim": "torus", "r": 0.3, "tube": 0.08},
    "wheel_hub": {"prim": "gear", "r": 0.21, "thickness": 0.09, "teeth": 5},
    "lamp": {"prim": "lamp", "r": 0.16, "h": 0.55},
    "table": {"prim": "table", "w": 1.4, "d": 0.8, "h": 0.75},
    "chair": {"prim": "chair", "w": 0.45, "d": 0.45, "h": 0.9},
    "stool": {"prim": "stool", "r": 0.2, "h": 0.5},
    "shelf_rack": {"prim": "shelf", "w": 1.2, "d": 0.5, "h": 2.0, "tiers": 4},
    "bookshelf": {"prim": "shelf", "w": 0.9, "d": 0.3, "h": 2.0, "tiers": 5},
    "cabinet": {"prim": "cabinet", "w": 1.0, "d": 0.5, "h": 1.6},
    "locker": {"prim": "cabinet", "w": 0.6, "d": 0.5, "h": 1.9},
    "control_box": {"prim": "box", "dims": [0.6, 0.25, 0.8], "bevel": 0.015},
    "button_panel": {"prim": "box", "dims": [0.3, 0.08, 0.2], "bevel": 0.01, "buttons": True},
    "warning_light": {"prim": "cylinder", "r": 0.07, "depth": 0.2, "verts": 20, "cap": True},
    "gauge": {"prim": "cylinder", "r": 0.1, "depth": 0.06, "verts": 24},
    "curb_module": {"prim": "box", "dims": [2.0, 0.15, 0.2], "bevel": 0.02},
    "road_module": {"prim": "box", "dims": [4.0, 4.0, 0.12], "bevel": 0.01},
    "sidewalk_module": {"prim": "box", "dims": [2.0, 2.0, 0.12], "bevel": 0.01},
    "floor_module": {"prim": "box", "dims": [2.0, 2.0, 0.10], "bevel": 0.01},
    "ceiling_module": {"prim": "box", "dims": [2.0, 2.0, 0.10], "bevel": 0.01},
    "sofa": {"prim": "sofa", "w": 1.8, "d": 0.9, "h": 0.85},
    "bed": {"prim": "bed", "w": 2.0, "d": 1.0, "h": 0.9},
    "terrain_transition": {"prim": "wedge", "w": 2.0, "d": 2.0, "h": 0.8},
    "rock_transition": {"prim": "wedge", "w": 2.0, "d": 2.0, "h": 0.8},
    "vegetation_transition": {"prim": "box", "dims": [2.0, 2.0, 0.15], "bevel": 0.01},
    "connector_module": {"prim": "box", "dims": [0.5, 0.5, 0.5], "bevel": 0.03},
    "cable_module": {"prim": "tray", "w": 2.0, "d": 0.3, "h": 0.15},
    "barricade": {"prim": "barricade", "w": 1.8, "h": 1.0},
    "jersey_barrier": {"prim": "box", "dims": [2.0, 0.6, 0.8], "bevel": 0.06},
    "parking_block": {"prim": "box", "dims": [1.8, 0.2, 0.15], "bevel": 0.03},
    "headlight": {"prim": "box", "dims": [0.3, 0.15, 0.2], "bevel": 0.04},
    "mirror": {"prim": "box", "dims": [0.25, 0.15, 0.15], "bevel": 0.05},
    "license_plate": {"prim": "plane", "w": 0.44, "d": 0.14},
    "oar": {"prim": "box", "dims": [2.2, 0.12, 0.06], "bevel": 0.03},
    "carpet": {"prim": "plane", "w": 2.0, "d": 1.4},
    "curtain": {"prim": "plane", "w": 1.2, "d": 2.2, "upright": True},
    "hanger": {"prim": "box", "dims": [0.42, 0.02, 0.24], "bevel": 0.008},
    "skirting": {"prim": "box", "dims": [2.0, 0.02, 0.12], "bevel": 0.005},
    "wood_plank": {"prim": "box", "dims": [1.6, 0.28, 0.06], "bevel": 0.008},
    "step": {"prim": "box", "dims": [1.2, 0.35, 0.18], "bevel": 0.012},
    "wall_brick": {"prim": "box", "dims": [0.24, 0.12, 0.08], "bevel": 0.006},
    "floor_tile": {"prim": "plane", "w": 0.6, "d": 0.6},
    "ceiling_panel": {"prim": "plane", "w": 0.6, "d": 0.6},
    "bottle_jar": {"prim": "cylinder", "r": 0.055, "depth": 0.3, "verts": 20, "cap": True},
    "tableware": {"prim": "cylinder", "r": 0.14, "depth": 0.025, "verts": 28},
    "storage_bin": {"prim": "box", "dims": [0.4, 0.3, 0.25], "bevel": 0.015, "hollow": True},
    "storage_box": {"prim": "box", "dims": [0.7, 0.5, 0.45], "bevel": 0.02},
    "light_switch": {"prim": "plane", "w": 0.09, "d": 0.09, "upright": True},
    "socket": {"prim": "plane", "w": 0.09, "d": 0.09, "upright": True},
    "door_handle": {"prim": "cylinder", "r": 0.055, "depth": 0.08, "verts": 20},
    "hook": {"prim": "torus", "r": 0.035, "tube": 0.008},
    "handrail": {"prim": "cylinder", "r": 0.025, "depth": 2.0, "verts": 14, "rotate": True},
    "door_window": {"prim": "doorframe", "w": 1.0, "h": 2.1},
}


# ----------------------------------------------------------------------- paths
def root() -> Path:
    return CATALOG_ROOT


def folder(asset_id: str) -> Path:
    return CATALOG_ROOT / str(asset_id)


def shape_for(asset_id: str) -> dict:
    """Geometry hint for a mesh entry; default is a bevelled box from `size`."""
    entry = CATALOG.get(asset_id)
    if not entry:
        return {}
    if asset_id in SHAPES:
        return dict(SHAPES[asset_id])
    return {"prim": "box", "dims": list(entry["size"]), "bevel": 0.01}


# ------------------------------------------------------------------ query API
def entries(cat: int | None = None, strategy: str | None = None,
            kind: str | None = None, priority: int | None = None) -> list[dict]:
    out = []
    for e in CATALOG.values():
        if cat is not None and e["cat"] != cat:
            continue
        if strategy and e["strategy"] != strategy:
            continue
        if kind and e["kind"] != kind:
            continue
        if priority is not None and e["priority"] != priority:
            continue
        out.append(e)
    return sorted(out, key=lambda e: (e["priority"], e["cat"], e["id"]))


def ids(cat: int | None = None, strategy: str | None = None,
        priority: int | None = None) -> list[str]:
    return [e["id"] for e in entries(cat, strategy, None, priority)]


def spec_for(asset_id: str) -> dict:
    """modelgen-compatible spec for an `ai` entry."""
    e = CATALOG[asset_id]
    return {
        "id": e["id"], "name": e["name"], "label": e["label"],
        "prim": "box", "size": list(e["size"]), "material": e["material"],
        "detail": e["name"], "palette": [],
        "faces": 40000 if e["kind"] in ("rock", "wood", "ground") else 30000,
    }


def lookup(asset_id: str) -> dict | None:
    """Return a complete, usable entry (mesh or image set), else None."""
    e = CATALOG.get(asset_id)
    if not e:
        return None
    base = folder(asset_id)
    if e["strategy"] in MESH_STRATEGIES:
        model = base / "model.glb"
        if not model.is_file() or model.stat().st_size < 1024:
            return None
        payload = {"model": str(model)}
    else:
        albedo = base / "albedo.png"
        if not albedo.is_file() or albedo.stat().st_size < 256:
            return None
        payload = {"albedo": str(albedo)}
        mask = base / "mask.png"
        if mask.is_file():
            payload["mask"] = str(mask)
    meta_path = base / "meta.json"
    meta = {}
    if meta_path.is_file():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            meta = {}
    preview = base / "preview.jpg"
    if preview.is_file():
        payload["preview"] = str(preview)
    payload.update({"id": asset_id, "entry": e, "meta": meta})
    return payload


def available(kind: str | None = None, strategy: str | None = None) -> dict[str, str]:
    """asset_id -> usable payload path, for runtime injection."""
    out = {}
    for e in entries(kind=kind, strategy=strategy):
        hit = lookup(e["id"])
        if not hit:
            continue
        out[e["id"]] = hit.get("model") or hit.get("albedo") or ""
    return {k: v for k, v in out.items() if v}


def _ascii_token_match(tag: str, needle: str) -> bool:
    """Whole-word match for ASCII tags so 'tree' never hits 'streetlamp' or
    'car' never hits 'cardboard'."""
    import re
    if tag == needle:
        return True
    if len(needle) < 2:
        return False
    # Check whole-word containment in either direction, normalizing _ and -
    n_norm = re.sub(r"[_-]+", " ", needle)
    t_norm = re.sub(r"[_-]+", " ", tag)
    if re.search(rf"(?<![a-z0-9]){re.escape(t_norm)}(?![a-z0-9])", n_norm):
        return True
    if len(n_norm) >= 3 and re.search(rf"(?<![a-z0-9]){re.escape(n_norm)}(?![a-z0-9])", t_norm):
        return True
    return False


def _score_entry(needle: str, e: dict) -> int:
    """Relevance of one entry for an already-lowercased label."""
    score = 0
    long_hit = False      # a multi-character tag already explained the label
    head_hit = False      # a one-character tag that *ends* the label
    weak_single = 0       # one-character tags merely found somewhere inside
    for tag in e["tags"]:
        t = str(tag).lower()
        if not t:
            continue
        if t == needle:
            score += 12
        elif t.isascii():
            if _ascii_token_match(t, needle):
                score += 6
                long_hit = True
        elif t in needle or (len(needle) >= 2 and needle in t):
            if len(t) > 1:
                score += 6
                long_hit = True
            elif needle.endswith(t):
                # Chinese compounds are head-final: "木门" is a door, "门廊" is
                # a porch, "门前踏步石" is a step.  A single character only
                # means something when it is the head noun of the label.
                head_hit = True
            else:
                weak_single += 1
    if head_hit and not long_hit:
        score += 8
    elif weak_single and not long_hit:
        # A one-character tag like "门" is far too weak a signal on its own:
        # "门前踏步石" must resolve to the step, not to a door.
        score += weak_single
    lbl = e["label"].lower()
    if lbl == needle or (len(lbl) > 1 and lbl in needle) or (len(needle) >= 2 and needle in lbl):
        score += 8
    return score


def match_scored(text: str, limit: int = 3, mesh_only: bool = True) -> list[tuple[int, dict]]:
    """Like :func:`match` but keeps the score, so a caller can reject a weak
    coincidence instead of silently building the wrong prop."""
    needle = str(text or "").strip().lower()
    if not needle:
        return []
    scored = []
    for e in CATALOG.values():
        if mesh_only and e["strategy"] not in MESH_STRATEGIES:
            continue
        score = _score_entry(needle, e)
        if score:
            scored.append((score, e["priority"], e))
    # priority 1 (high-frequency assets) must sort *before* priority 2
    scored.sort(key=lambda x: (-x[0], x[1], x[2]["id"]))
    return [(s, e) for s, _, e in scored[:limit]]


def match(text: str, limit: int = 3, mesh_only: bool = True) -> list[dict]:
    """Best catalog entries for a Chinese/English label or scene description."""
    return [e for _, e in match_scored(text, limit, mesh_only)]


# Below this a hit is a coincidence, not a match: a single-character tag that
# merely appears inside the label ("门" inside "门廊") scores 1, while a real
# two-character tag hit ("踏步石" → step) scores 6.  Callers that swap a mesh
# into the scene must respect it, or a porch silently becomes a door.
MIN_MATCH_SCORE = 6


def store(asset_id: str, files: dict, seconds: float = 0.0,
          generator: str = "", notes: list | None = None) -> dict | None:
    """Publish generated files into the catalog.

    `files` may contain model / preview / albedo / mask / normal / roughness.
    """
    e = CATALOG.get(asset_id)
    if not e:
        return None
    base = folder(asset_id)
    base.mkdir(parents=True, exist_ok=True)
    written = {}
    for key in ("model", "preview", "albedo", "mask", "normal", "roughness"):
        src = files.get(key)
        if not src:
            continue
        p = Path(str(src))
        if not p.is_file():
            continue
        ext = ".glb" if key == "model" else (".jpg" if key == "preview" else ".png")
        dst = base / (key + ext)
        shutil.copy2(p, dst)
        written[key] = str(dst)
    if not written:
        return None
    gen_low = str(generator or "").lower()
    provider = "trellis" if "trellis" in gen_low else ("blender-procedural" if "blender" in gen_low else (generator or "procedural"))
    lic = "MIT" if "trellis" in gen_low else "project"
    meta = {
        "id": asset_id,
        "label": e["label"],
        "cat": e["cat"],
        "category": e["category"],
        "group": e["group"],
        "strategy": e["strategy"],
        "kind": e["kind"],
        "material": e["material"],
        "size": e["size"],
        "tags": e["tags"],
        "priority": e["priority"],
        "generator": generator,
        "provider": provider,
        "license": lic,
        "notes": notes or [],
        "seconds": round(float(seconds), 2),
        "stored_at": time.time(),
        "snap": e["strategy"] == "modular",
    }
    (base / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"files": written, "meta": meta}


def stats() -> dict:
    ready = [e for e in CATALOG.values() if lookup(e["id"])]
    by_strategy: dict[str, dict] = {}
    by_cat: dict[int, dict] = {}
    for e in CATALOG.values():
        s = by_strategy.setdefault(e["strategy"], {"ready": 0, "total": 0})
        c = by_cat.setdefault(e["cat"], {"ready": 0, "total": 0})
        s["total"] += 1
        c["total"] += 1
        hit = lookup(e["id"])
        if hit:
            s["ready"] += 1
            c["ready"] += 1
    return {
        "root": str(CATALOG_ROOT),
        "ready": len(ready),
        "total": len(CATALOG),
        "categories": len(CATEGORIES),
        "by_strategy": by_strategy,
        "by_cat": {str(k): v for k, v in sorted(by_cat.items())},
        "missing": [e["id"] for e in CATALOG.values() if not lookup(e["id"])],
    }
