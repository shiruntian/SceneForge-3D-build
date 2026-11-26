from PIL import Image
import numpy as np, glob, os
for p in sorted(glob.glob(r"E:\学习资料\其他\研究\model-build\ue\SceneForge_a7iej8\lv[0-9][0-9]")):
    a = np.asarray(Image.open(p).convert("RGB")).astype(np.float32)/255.0
    lum = 0.2126*a[...,0]+0.7152*a[...,1]+0.0722*a[...,2]
    print(f"{os.path.basename(p)} mean={lum.mean():.3f} p05={np.percentile(lum,5):.3f} p95={np.percentile(lum,95):.3f} black={(lum<0.02).mean()*100:.0f}% white={(lum>0.99).mean()*100:.0f}%")

