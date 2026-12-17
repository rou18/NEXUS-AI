"""Original 16x16 office pets. No Minecraft textures or copied characters."""
from pathlib import Path
from PIL import Image,ImageDraw
OUT=Path(__file__).resolve().parents[1]/'nexus/task_board_assets/pets'
OUT.mkdir(exist_ok=True)
for kind,color in [('cat','#b5b4aa'),('dog','#bc9367'),('fox','#d98c4e'),('rabbit','#ddd6c0')]:
    sheet=Image.new('RGBA',(64,64))
    for action in range(4):
        for step in range(4):
            im=Image.new('RGBA',(16,16));d=ImageDraw.Draw(im);ink='#35413d';bob=step%2 if action==1 else 0
            d.rectangle((3,14,13,15),fill=(42,56,40,60))
            if action==2:
                d.rectangle((3,9,13,13),fill=ink);d.rectangle((4,8,12,12),fill=color);d.line((5,11,7,11),fill=ink);d.line((10,11,12,11),fill=ink)
                if step%2:d.point((13,4),fill='#71978f');d.point((14,3),fill='#71978f')
            else:
                d.rectangle((4,7+bob,12,12+bob),fill=ink);d.rectangle((5,7+bob,11,11+bob),fill=color)
                for x,y in [(4,12+step%2),(10,12+(step+1)%2)]:d.rectangle((x,y,x+2,14),fill=ink)
                d.rectangle((3,3+bob,13,9+bob),fill=ink);d.rectangle((4,3+bob,12,8+bob),fill=color)
                for x in [3,11]:d.rectangle((x,1+bob,x+2,4+bob),fill=ink);d.point((x+1,2+bob),fill='#e4c2ac')
                if kind=='rabbit':
                    for x in [4,10]:d.rectangle((x,0,x+1,4),fill=color)
                if kind=='dog':d.rectangle((2,4,4,8),fill='#7d6149');d.rectangle((12,4,14,8),fill='#7d6149')
                if kind=='fox':d.rectangle((5,7+bob,11,9+bob),fill='#f1dfb7');d.rectangle((13,9,15,10+step%2),fill=color);d.point((15,9),fill='#f1dfb7')
                for x in [5,10]:d.point((x,5+bob),fill=ink);d.point((x,4+bob),fill='#f9f2ce')
                d.point((8,7+bob),fill='#695346')
                if action==3:d.rectangle((13,5,14,7-step%2),fill=color)
            sheet.alpha_composite(im,(step*16,action*16));im.save(OUT/f'{kind}-{action}-{step}.png')
    sheet.save(OUT/f'{kind}.png')
print('4 original mascot atlases and 64 frames')
