"""Original NEXUS pixel art. Pillow only; fixed seeds; no external artwork.

16 source pixels per floor cell. Objects have a transparent elevation above
their collision footprint. Generated files are runtime assets, not mockups.
"""
from pathlib import Path
import random
from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parents[1] / 'nexus/task_board_assets/pixel-world'
OUT.mkdir(parents=True, exist_ok=True)

def save(name, im):
    # Small, repeatable color clusters make materials read as pixel textures.
    if name not in ['lantern']:
        rng=random.Random(name);px=im.load()
        for y in range(1,im.height-1):
            for x in range(1,im.width-1):
                r,g,b,a=px[x,y]
                if a==255 and px[x-1,y]==px[x,y] and px[x,y-1]==px[x,y] and rng.random()<.3:
                    n=rng.choice([-12,-6,6,12]);px[x,y]=(max(0,min(255,r+n)),max(0,min(255,g+n)),max(0,min(255,b+n)),a)
    im.save(OUT / f'{name}.png')

def canvas(w, h):
    im = Image.new('RGBA', (w, h))
    return im, ImageDraw.Draw(im)

def rect(d, xy, c):
    d.rectangle(xy, fill=c)

def wood(d, box, seed=1):
    x,y,r,b=box
    rect(d,box,'#65462e');rect(d,(x+1,y+1,r-1,b-1),'#b98149')
    rng=random.Random(seed)
    for yy in range(y+2,b-1,5):
        d.line((x+1,yy,r-1,yy),fill='#805630')
        d.line((x+2,yy+1,r-2,yy+1),fill='#d5a460')
        xx=rng.randint(x+2,max(x+2,r-5))
        d.line((xx,yy+3,min(r-2,xx+3),yy+3),fill='#a06c3b')

for n in range(4):
    im,d=canvas(16,16);rect(d,(0,0,15,15),['#78b33e','#80b840','#76b13b','#84bb43'][n])
    rng=random.Random(70+n)
    for _ in range(18):
        x,y=rng.randrange(15),rng.randrange(15)
        d.line((x,y,x+1,y),fill=rng.choice(['#99cd68','#a5d578','#70a449','#77ad4b']))
    for x,y in [(3+n,5),(11,12-n)]:
        d.line((x,y,x,y-2),fill='#609b42');d.point((x+1,y-1),fill='#b3dc79')
    save(f'grass{n}',im)
im,d=canvas(16,16);rect(d,(0,0,15,15),'#c6a174')
for x,y in [(2,3),(11,8),(7,13),(14,2),(4,10)]:
    rect(d,(x,y,x+1,y),'#b68d62');d.point((x,y-1),fill='#d9bb8b')
save('path',im)
im,d=canvas(16,16);wood(d,(0,0,15,15));save('planks',im)
im,d=canvas(16,16);rect(d,(0,0,15,15),'#53664d')
for y in range(0,16,8):
    for x in range(-4 if y else 0,16,8):
        rect(d,(x+1,y+1,x+7,y+6),'#96a18a');d.line((x+1,y+1,x+7,y+1),fill='#c1c6ad')
        d.line((x+2,y+6,x+7,y+6),fill='#78856d')
for x,y in [(0,1),(2,8),(12,3),(10,13),(6,14)]:
    rect(d,(x,y,min(15,x+3),y+1),'#6b934b');d.point((x+1,min(15,y+2)),fill='#8dac59')
save('stone',im)

# Wall facade: stone blocks, moss and a sunlit cap.
im,d=canvas(16,40)
stone=Image.open(OUT/'stone.png')
for y in (5,21):im.alpha_composite(stone,(0,y))
rect(d,(0,2,15,5),'#c1c7aa');rect(d,(0,0,15,1),'#e0dfbf')
rect(d,(0,37,15,39),'#405b3b');save('wall',im)
im,d=canvas(16,48);wood(d,(3,0,12,44));rect(d,(1,0,14,4),'#dfb774');rect(d,(1,43,14,47),'#65462e');save('pillar',im)

im,d=canvas(48,40);wood(d,(0,0,47,37));rect(d,(4,4,43,30),'#b9e0d5')
rect(d,(4,4,43,16),'#a2d7df');rect(d,(7,7,16,9),'#eef6db');rect(d,(27,10,39,12),'#eef6db')
d.polygon([(4,27),(17,13),(28,26),(37,17),(43,24),(43,30),(4,30)],fill='#86b78d')
d.polygon([(4,28),(16,22),(28,27),(37,22),(43,26),(43,31),(4,31)],fill='#5b9568')
rect(d,(22,3,25,32),'#a97742');rect(d,(3,16,44,18),'#bb8d52');wood(d,(0,32,47,38));save('window',im)
im,d=canvas(16,24);rect(d,(7,0,8,5),'#493f30');rect(d,(4,5,11,7),'#4c503d')
rect(d,(3,8,12,18),'#80552f');rect(d,(5,8,10,17),'#ffd776');rect(d,(6,10,9,15),'#fff1b0')
rect(d,(3,19,12,20),'#4c503d');save('lantern',im)

def desk(name='desk', monitors=True):
    im,d=canvas(48,48)
    rect(d,(5,43,46,47),(39,53,30,65))
    for x in [4,39]:wood(d,(x,30,x+4,44))
    wood(d,(1,16,46,35));rect(d,(2,16,45,18),'#e2b772')
    if monitors:
        for x in (4,24):
            rect(d,(x+7,17,x+9,23),'#4d5751');rect(d,(x+4,23,x+13,24),'#48524a')
            rect(d,(x,3,x+18,18),'#333e3a');rect(d,(x+2,5,x+16,15),'#244d57')
            for yy in (7,10,13):
                d.line((x+4,yy,x+9+(yy%3),yy),fill='#8bcaba')
            d.point((x+15,17),fill='#d4cba0')
        rect(d,(13,27,32,31),'#454e49')
        for yy in (28,30):
            for xx in range(15,31,3):d.point((xx,yy),fill='#bcc3a7')
        rect(d,(36,27,39,30),'#e2d7b4')
    save(name,im)
desk()
im,d=canvas(32,56);rect(d,(2,50,31,55),(30,43,35,75));rect(d,(1,1,27,50),'#34483f');rect(d,(27,5,31,51),'#25382f')
rect(d,(3,3,25,7),'#83937c')
for y in (10,19,28,37):
    rect(d,(3,y,25,y+7),'#1e302e');d.line((5,y+2,19,y+2),fill='#667c6a')
    for x in (6,9,12):d.point((x,y+5),fill='#71deaa')
    rect(d,(21,y+2,23,y+4),'#d8bb62')
save('rack',im)
im,d=canvas(48,48);wood(d,(1,1,46,38));rect(d,(4,4,43,34),'#325950')
for y in (8,14,20,26):
    d.line((8,y,20+(y%7),y),fill='#c0d6af');d.line((11,y+2,29,y+2),fill='#7fa78d')
for x,y in [(33,8),(34,20)]:rect(d,(x,y,x+6,y+7),'#efcd7b')
wood(d,(5,39,9,46));wood(d,(38,39,42,46));save('board',im)
im,d=canvas(32,48);wood(d,(0,0,30,45));rect(d,(4,4,26,39),'#59422b')
colors=['#779a73','#ca8b64','#e0bb75','#749eaa','#b3aa78']
for row,y in enumerate((5,19,32)):
    for i,x in enumerate(range(5,26,4)):
        h=9-(i+row)%3;rect(d,(x,y+10-h,x+2,y+10),colors[(i+row)%5]);d.point((x+1,y+12-h),fill='#ecdbb2')
    wood(d,(2,y+11,28,y+13))
save('shelf',im)
im,d=canvas(32,24);wood(d,(2,3,28,21));rect(d,(2,11,28,13),'#62432d')
for x in (4,25):rect(d,(x,4,x+1,20),'#4d594b')
rect(d,(14,10,17,15),'#e8cb72');save('chest',im)
im,d=canvas(16,32);rect(d,(4,21,12,29),'#a65f3c');rect(d,(3,20,13,23),'#d5965c')
rect(d,(7,10,8,20),'#4a783b')
for x,y in [(2,11),(8,6),(5,3),(0,6),(10,13)]:
    rect(d,(x,y,min(15,x+5),y+5),'#528d46');d.line((x,y,min(15,x+4),y),fill='#94bc62')
save('plant',im)
im,d=canvas(16,20)
for x,y,c in [(3,5,'#f3da79'),(9,2,'#f1b0a0'),(11,10,'#fff0bd')]:
    d.line((x,y+3,x,18),fill='#4e8c40');rect(d,(x-2,y,x+2,y+2),c);rect(d,(x,y-1,x,y+3),c);d.point((x,y+1),fill='#c98a44')
save('flowers',im)
im,d=canvas(48,32);rect(d,(3,28,47,31),(30,43,35,65));wood(d,(2,20,45,29))
rect(d,(3,4,44,21),'#476b57');rect(d,(5,5,42,17),'#8aaf78')
for x in (5,18,31):rect(d,(x,19,x+11,25),'#a7bf88');d.line((x,25,x+11,25),fill='#64845e')
rect(d,(0,13,4,27),'#628764');rect(d,(43,13,47,27),'#628764');save('sofa',im)
im,d=canvas(48,40);wood(d,(2,17,45,29));wood(d,(5,30,9,38));wood(d,(38,30,42,38))
rect(d,(16,10,30,20),'#e8dbb3');d.line((18,13,27,13),fill='#70917b');rect(d,(35,12,39,16),'#eeead4');save('table',im)
im,d=canvas(16,24);wood(d,(3,3,12,15));wood(d,(2,16,13,20));rect(d,(3,21,5,23),'#62432d');rect(d,(11,21,13,23),'#62432d');save('chair',im)
im,d=canvas(32,40);wood(d,(1,19,30,36));rect(d,(4,4,22,23),'#45564b');rect(d,(7,7,19,15),'#a8b5a0');rect(d,(10,16,17,21),'#25362b');rect(d,(12,20,16,23),'#f7e4b9');save('coffee',im)
im,d=canvas(48,64);wood(d,(0,0,47,60));rect(d,(5,7,42,54),'#52675a')
for x in (7,25):
    rect(d,(x,10,x+15,52),'#b0bba3');rect(d,(x+2,13,x+13,48),'#8a9e88');d.line((x+12,15,x+12,46),fill='#ccd1b3')
rect(d,(21,8,24,53),'#40564b');rect(d,(18,1,30,6),'#344c3f');rect(d,(22,2,26,4),'#e6d48e');wood(d,(1,55,46,63));save('elevator',im)
# Additional floors: instruments are distinct drawings, never a desk recolour.
for name,a,b in [('lab','#d6d9bc','#b6c5ad'),('studio','#839b8e','#70877c'),('rug','#b4a77b','#c7bc91'),('darkwood','#90613f','#704d36')]:
    im,d=canvas(16,16);rect(d,(0,0,15,15),a)
    d.line((0,15,15,15),fill=b);d.line((15,0,15,15),fill=b)
    if name=='rug':
        for x,y in [(3,3),(11,11),(3,11),(11,3)]:d.point((x,y),fill='#e1d4a2')
    if name=='darkwood':
        for y in [3,7,11]:d.line((1,y,13,y),fill=b)
    save(name,im)
desk('writing',False)
im=Image.open(OUT/'writing.png');d=ImageDraw.Draw(im)
rect(d,(7,20,25,29),'#f0dfb2');d.line((16,21,16,29),fill='#ad9363')
for y in (23,26):d.line((9,y,14,y),fill='#8d9d7c');d.line((19,y,23,y),fill='#8d9d7c')
rect(d,(33,19,38,23),'#4a684b');d.line((35,19,39,7),fill='#ead7a0');save('writing',im)
im,d=canvas(32,48)
d.line((15,20,15,39),fill='#44574f',width=3)
for x in [3,27]:d.line((15,30,x,46),fill='#354b43',width=2)
rect(d,(4,8,23,22),'#354d47');rect(d,(2,4,13,8),'#72877a');rect(d,(23,10,30,20),'#526f62');rect(d,(25,12,30,18),'#a4d5c6');rect(d,(6,11,11,15),'#d7c37f');save('camera',im)
im,d=canvas(16,48);d.line((8,17,8,43),fill='#4b5b50',width=2)
d.line((8,37,2,47),fill='#4b5b50');d.line((8,37,14,47),fill='#4b5b50')
d.polygon([(4,0),(12,0),(15,5),(15,13),(11,17),(4,17),(0,12),(0,5)],fill='#6f7f69')
rect(d,(3,3,12,13),'#fff0bc');save('light',im)
im,d=canvas(80,64);wood(d,(0,0,4,62));wood(d,(75,0,79,62));wood(d,(0,0,79,4))
rect(d,(6,5,73,57),'#7eb69a');d.polygon([(6,45),(29,19),(49,43),(64,24),(73,35),(73,57),(6,57)],fill='#b8d3a7')
rect(d,(6,57,73,63),'#c1cfa7');rect(d,(14,49,22,59),'#bd8255');rect(d,(54,46,67,61),'#d2ae6c');save('backdrop',im)
im,d=canvas(32,48);wood(d,(0,0,31,43))
for y in range(3,40,6):
    for x in range(3,29,6):rect(d,(x,y,x+3,y+3),'#4d6057')
d.line((16,23,16,43),fill='#c2c8ac',width=2);rect(d,(12,11,19,25),'#9cae9a')
for y in range(13,23,3):d.line((13,y,18,y),fill='#3b5148')
d.line((16,42,7,46),fill='#4c6658');d.line((16,42,25,46),fill='#4c6658');save('mic',im)
im,d=canvas(48,40);wood(d,(1,13,46,26));wood(d,(4,27,8,38));wood(d,(39,27,43,38))
rect(d,(7,5,30,20),'#c3d0b8');rect(d,(10,8,27,17),'#4a756e')
for x,y in [(13,10),(21,13),(17,15)]:rect(d,(x,y,x+3,y+1),'#c7df8f')
rect(d,(34,12,41,22),'#61796b');rect(d,(35,13,40,16),'#d0b56e');save('testbed',im)
im,d=canvas(48,48);wood(d,(1,23,46,36));wood(d,(4,37,8,46));wood(d,(39,37,43,46))
rect(d,(4,5,34,27),'#c6cbb1');rect(d,(7,8,26,22),'#244e4a')
d.line([(8,16),(12,16),(14,11),(17,20),(20,14),(25,14)],fill='#a5d99e')
for y in (10,16,22):rect(d,(29,y,31,y+2),'#536f60')
rect(d,(37,16,42,29),'#8fa98c');d.line((39,16,39,6),fill='#a3aa85');save('scope',im)
for name,w in [('market',64),('dashboard',80)]:
    im,d=canvas(w,48);wood(d,(1,35,w-2,43));rect(d,(4,2,w-5,34),'#334c46')
    for x in range(7,w-12,18):
        rect(d,(x,5,x+14,29),'#244f53')
        if name=='market':
            for i in range(4):
                yy=21-i*3+(i%2)*4;d.line((x+3+i*3,yy-3,x+3+i*3,yy+4),fill='#b2d1a0');rect(d,(x+2+i*3,yy,x+4+i*3,yy+2),'#e1bd73')
        else:
            for i in range(4):rect(d,(x+2,8+i*5,x+4+i*2,9+i*5),'#9dc59b')
    save(name,im)
im,d=canvas(80,48);wood(d,(0,15,79,34));wood(d,(3,35,16,46));wood(d,(63,35,76,46));rect(d,(2,16,77,18),'#e5c58a')
rect(d,(29,0,56,19),'#344e46');rect(d,(32,3,53,15),'#6e9b89');rect(d,(40,20,44,24),'#4f6757');rect(d,(22,28,50,31),'#46584b')
rect(d,(7,23,17,29),'#eee1b8');rect(d,(61,21,70,27),'#acbb85');save('ceodesk',im)
print(f'Generated {len(list(OUT.glob("*.png")))} original PNG assets in {OUT}')
