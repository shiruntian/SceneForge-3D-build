"""Isolate the subject, fit it to a square white canvas and print base64 PNG.
The child process may lack write permission, so the caller writes the file."""
import base64
import io
import sys
from pathlib import Path

from PIL import Image
from rembg import remove

src = Path(sys.argv[1])
img = Image.open(src).convert("RGB")
cut = remove(img)
if cut.mode != "RGBA":
    cut = cut.convert("RGBA")
bbox = cut.getbbox()
if bbox:
    cut = cut.crop(bbox)
side = max(cut.size)
# object occupies ~92% of the frame, which is what image-to-3D models expect
canvas_side = int(side / 0.92)
canvas = Image.new("RGBA", (canvas_side, canvas_side), (255, 255, 255, 255))
canvas.alpha_composite(cut, ((canvas_side - cut.width) // 2, (canvas_side - cut.height) // 2))
flat = Image.new("RGB", canvas.size, (255, 255, 255))
flat.paste(canvas, (0, 0), canvas)
buf = io.BytesIO()
flat.save(buf, "PNG")
sys.stdout.write("MATTE_B64:" + base64.b64encode(buf.getvalue()).decode() + "\n")
