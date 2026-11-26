import json, sys
sys.path.insert(0, r"E:\学习资料\其他\研究\model-build")
from scene_forge import plans
layout = json.loads(r'''{"objects":[{"id":"o01","label":"城堡主楼","category":"architecture","pos":[0,0,6],"size":[18,14,12],"rot":[0,0,0]},{"id":"o02","label":"侧塔","category":"architecture","pos":[13,4,8],"size":[7,7,16],"rot":[0,0,0]},{"id":"o03","label":"城墙","category":"architecture","pos":[-12,2,3],"size":[14,2,6],"rot":[0,0,0]},{"id":"o04","label":"前庭","category":"site","pos":[2,-12,0.2],"size":[16,10,0.4],"rot":[0,0,0]},{"id":"o05","label":"石阶小径","category":"site","pos":[2,-22,0.1],"size":[4,14,0.2],"rot":[0,0,8]},{"id":"o06","label":"松林","category":"vegetation","pos":[-16,-10,5],"size":[10,10,10],"rot":[0,0,0]},{"id":"o07","label":"岩石群","category":"prop","pos":[14,-10,1.5],"size":[6,5,3],"rot":[0,0,0]},{"id":"o08","label":"枯树","category":"vegetation","pos":[-4,10,4],"size":[3,3,8],"rot":[0,0,0]}],"shells":[{"cx":0,"cy":0,"width":20,"depth":16,"storeys":[6,6]}]}''')
info = plans.render_layout_map(layout, "示例 · 布局示意图", __import__("pathlib").Path(r"E:\学习资料\其他\研究\model-build\\layout_map_sample.png"))
print("OK", info)
