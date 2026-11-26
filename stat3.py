from PIL import Image
import numpy as np
im = Image.open(r"E:\学习资料\其他\研究\model-build\ue\SceneForge_a7iej8\vp_ev0.png").convert("RGB")
w, h = im.size
crop = im.crop((int(w*0.37), int(h*0.20), w, int(h*0.96)))
a = np.asarray(crop).astype(np.float32)/255.0
lum = 0.2126*a[...,0]+0.7152*a[...,1]+0.0722*a[...,2]
print("crop", crop.size, "mean", round(float(lum.mean()),3), "p95", round(float(np.percentile(lum,95)),3), "black%", round(float((lum<0.02).mean()*100)), "white%", round(float((lum>0.99).mean()*100)))

