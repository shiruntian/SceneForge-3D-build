from PIL import Image
im = Image.open(r"E:\学习资料\其他\研究\model-build\projects\p20261125-f1xjwd\integrated\integrate.jpg")
print(im.size)
im.crop((760, 300, 1400, 900)).resize((640, 600)).save(r"E:\学习资料\其他\研究\model-build\crop_roof.png")
print("ok")

