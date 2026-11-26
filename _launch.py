import sys, time, requests
sys.path.insert(0, r"E:\学习资料\其他\研究\model-build")
from scene_forge import config
s = config.load_settings()
print(config.launch_comfy(s))
for i in range(90):
    try:
        r = requests.get("http://127.0.0.1:8188/system_stats", timeout=2)
        if r.ok:
            print("READY after", round(i*2, 1), "s")
            break
    except Exception:
        pass
    time.sleep(2)
else:
    print("TIMEOUT waiting for comfy")
