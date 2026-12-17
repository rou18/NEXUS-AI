"""Original per-seat tabletop objects. No downloaded artwork."""
from pathlib import Path
from PIL import Image,ImageDraw
OUT=Path(__file__).resolve().parents[1]/'nexus/task_board_assets/pixel-world'
INK='#263b32'
for floor in range(1,8):
    for seat in range(6 if floor<7 else 1):
        im=Image.new('RGBA',(48,48));d=ImageDraw.Draw(im)
        # Different silhouettes: a desk lamp, stacked books, terrarium, mug,
        # instrument, pinboard, pet figure. Positions alternate by seat.
        x=2 if seat%2==0 else 39;y=18
        kind=(seat+floor)%7
        if kind==0:
            d.rectangle((x,y,x+5,y+1),fill='#e3c45e');d.line((x+3,y+1,x+3,y+9),fill=INK);d.rectangle((x,y+9,x+6,y+10),fill=INK)
        elif kind==1:
            for n,col in enumerate(['#b16b54','#718db5','#d1b463']):
                d.rectangle((x,y+n*3,x+6,y+n*3+2),fill=col);d.line((x+2,y+n*3+1,x+5,y+n*3+1),fill='#f1e3c0')
        elif kind==2:
            d.rectangle((x,y,x+6,y+9),fill='#516e5c');d.rectangle((x+1,y+1,x+5,y+7),fill='#acd6c3');d.line((x+3,y+7,x+3,y+3),fill='#547b38');d.point((x+2,y+4),fill='#d4a867')
        elif kind==3:
            d.rectangle((x,y+4,x+4,y+9),fill='#ede0b5');d.rectangle((x+4,y+5,x+6,y+7),outline=INK);d.line((x+2,y+2,x+2,y),fill='#eee9d5')
        elif kind==4:
            d.rectangle((x,y+2,x+6,y+10),fill=INK);d.rectangle((x+1,y+3,x+5,y+5),fill='#88c1ac');d.line((x+3,y,x+3,y-3),fill=INK);d.point((x+2,y+8),fill='#e8ba62')
        elif kind==5:
            d.rectangle((x,y,x+6,y+9),fill='#a6855b');d.rectangle((x+1,y+1,x+5,y+7),fill='#eddaa4');d.point((x+3,y+2),fill='#b05e54');d.line((x+2,y+4,x+4,y+4),fill=INK)
        else:
            d.rectangle((x,y+3,x+6,y+8),fill='#aebf91');d.point((x,y+2),fill=INK);d.point((x+6,y+2),fill=INK);d.point((x+2,y+5),fill=INK);d.point((x+4,y+5),fill=INK)
        # Team-specific working tools on the desk's front ledge.
        if floor==1:  # filmstrip and camera slate
            d.rectangle((8,34,20,38),fill=INK)
            for xx in range(9,20,3):d.rectangle((xx,35,xx+1,37),fill='#dcd5b2')
        elif floor==2:  # cable routing and a circuit board
            d.line([(7,36),(12+seat,36),(12+seat,40),(29,40)],fill='#69abc4');d.rectangle((34,33,40,38),fill='#527c45')
            for xx in [35,38]:d.line((xx,34,xx,37),fill='#d6bd69')
        elif floor==3:  # open manuscript
            d.rectangle((9,30,23,36),fill='#f2e2b8');d.line((16,30,16,36),fill='#a38c62');d.line((10,32,14,32),fill='#6f7f68')
        elif floor==4:  # check cards
            for j in range(3):
                d.rectangle((8+j*7,34,12+j*7,39),fill='#ecdfb1');d.line((9+j*7,36,10+j*7,37,12+j*7,35),fill='#4b7c4e')
        elif floor==5:  # tubes and readings
            for j in range(3):d.rectangle((8+j*6,32,10+j*6,39),fill=['#80c8b0','#b8a0cb','#cfb86c'][j]);d.point((9+j*6,31),fill=INK)
        elif floor==6:  # tiny chart strips
            d.rectangle((8,32,27,39),fill='#e4dfb9')
            for j in range(6):d.line((10+j*3,37,10+j*3,34+(j+seat)%3),fill='#517a63')
        else:
            d.rectangle((7,32,25,37),fill='#ebe0bc');d.line((9,34,20,34),fill='#8f7961');d.rectangle((30,33,36,38),fill='#b99c56')
        im.save(OUT/f'personal-F{floor}-{seat}.png')
print('37 distinct personal desk overlays generated')
