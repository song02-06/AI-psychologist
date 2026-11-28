from PIL import Image
import os

d = os.path.dirname(os.path.abspath(__file__))
for f in os.listdir(d):
    if not f.endswith(".png") or f.startswith("_"): continue
    p = os.path.join(d, f)
    img = Image.open(p).convert("RGBA")
    data = list(img.getdata())
    new = []
    for r, g, b, a in data:
        if r > 235 and g > 235 and b > 235:
            new.append((r, g, b, 0))
        else:
            new.append((r, g, b, 255))
    img.putdata(new)
    img.save(p)
    print("done:", f)
