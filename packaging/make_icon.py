"""Optional. Rebuild the original MimiCue artwork with Pillow."""
from pathlib import Path
from PIL import Image, ImageDraw

root=Path(__file__).resolve().parents[1]
out=root/"extension/icons"
out.mkdir(exist_ok=True)
scale=32
image=Image.new("RGBA",(32*scale,32*scale))
canvas=ImageDraw.Draw(image)
def rect(a,b,c,d,r,fill):
    canvas.rounded_rectangle(tuple(round(t*scale) for t in (a,b,c,d)),radius=round(r*scale),fill=fill)
rect(0,0,32,32,8.5,"#046d63")
for x,y,length in [(6.8,12,5),(11.4,7.5,12),(16,10,7),(20.6,6,14),(25.2,12,5)]:
    rect(x-1.32,y,x+1.32,y+length,1.32,"#f3fffa")
rect(5.6,23.2,15.6,25.7,1.25,"#93f5ce")
rect(17.8,23.2,26.4,25.7,1.25,"#93f5ce")
for n in (16,32,48,128):
    image.resize((n,n),Image.Resampling.LANCZOS).save(out/f"icon{n}.png")
image.save(root/"packaging/mimicue.ico",sizes=[(s,s) for s in (16,24,32,48,64,128,256)])
