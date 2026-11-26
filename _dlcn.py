from huggingface_hub import hf_hub_download
import os, shutil, sys
dst_dir = r"D:\aimodel\ComfyUI\models\controlnet"
os.makedirs(dst_dir, exist_ok=True)
try:
    p = hf_hub_download(repo_id="xinsir/controlnet-canny-sdxl-1.0",
                        filename="diffusion_pytorch_model.safetensors",
                        cache_dir=r"D:\aimodel\hf-cache")
    target = os.path.join(dst_dir, "controlnet-canny-sdxl.safetensors")
    shutil.copyfile(p, target)
    print("OK", target, round(os.path.getsize(target)/1024/1024), "MB", flush=True)
except Exception as exc:
    print("FAIL", type(exc).__name__, str(exc)[:300], flush=True)
