"""37 original 64x64 classic-width UV skins and 32x32 SD sprite frames.

SD frames use each skin's palette and design, independently of its UV layout.
Drawings are original; HQ uses only the
user's supplied black / cyan / amber panda-hood concept, not copied pixels.
No external network, model, font, or artwork required.
"""
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont
import json, hashlib

ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/'nexus/task_board_assets/characters'
OUT.mkdir(parents=True,exist_ok=True)
# ID, design name, head shape, outfit structure, accessory, garment, accent
DESIGNS=[
('HQ-0','황혼의 판다 총괄','panda','circuit','dual','#20282b','#15d7d8'),
('T1-1','여우 탐험 리포터','fox','vest','camera','#bd7544','#f4d785'),
('T1-2','베레모 이야기꾼','beret','scarf','roundglasses','#794e75','#efbb77'),
('T1-3','토끼 사운드 엔지니어','bunny','hoodie','headset','#98b7ad','#efcec4'),
('T1-4','고글 편집 비행사','spiky','bomber','goggles','#4a817c','#e7bb62'),
('T1-5','별모자 채널 항해사','cap','sailor','star','#567da1','#ecdc9c'),
('T1-L','사자 감독','lion','jacket','headset','#b88a4b','#fbdf9c'),
('T2-1','밤고양이 설계사','cat','hoodie','glasses','#3c526d','#9bd8cd'),
('T2-2','구리 로봇 메이커','robot','robot','antenna','#a56d49','#9cd6b6'),
('T2-3','민트 리본 UI 장인','bob','overalls','bow','#72a796','#f1ce8e'),
('T2-4','용 후드 통합 기사','dragon','armor','horns','#677e83','#c8dc97'),
('T2-5','비니 빌드 정비사','beanie','utility','goggles','#9e744f','#dbad66'),
('T2-L','은빛 코드 마법사','wizard','robe','glasses','#676895','#d6d1a4'),
('T3-1','다람쥐 키워드 수집가','squirrel','vest','satchel','#bb8b62','#e7cda5'),
('T3-2','안경 숲의 사서','braid','cardigan','glasses','#657e57','#dfc88f'),
('T3-3','구름 원고 작가','curly','scarf','quill','#a5b9bb','#e8bd85'),
('T3-4','올빼미 교정자','owl','coat','roundglasses','#80715f','#efdba1'),
('T3-5','멜빵 기록 관리자','bun','overalls','pencil','#7b8d9c','#e6b47a'),
('T3-L','초록 망토 편집장','long','cape','brooch','#507a65','#e6c46e'),
('T4-1','탐정 역질문가','detective','trench','magnifier','#a28e6f','#e6d5aa'),
('T4-2','펭귄 품질 감정사','penguin','suit','badge','#354e5c','#e8c36c'),
('T4-3','방패 결함 추적자','helmet','armor','visor','#89958b','#c6dce2'),
('T4-4','까마귀 보안 수호자','raven','cape','mask','#414a64','#b3a6d0'),
('T4-5','체크 인수 검수관','ponytail','uniform','clipboard','#657a8f','#e2bd80'),
('T4-L','백호 QA 대장','tiger','jacket','badge','#b2b8aa','#d3a060'),
('T5-1','우주 실험 실행자','astronaut','spacesuit','visor','#c0ccc1','#6cb6b1'),
('T5-2','개구리 통합 연구원','frog','labcoat','goggles','#a5bc88','#e6d394'),
('T5-3','안테나 도구 연구봇','droid','robot','antenna','#7e9e9c','#dccb85'),
('T5-4','번개 성능 측정자','mohawk','utility','headset','#8b797c','#ead279'),
('T5-5','버섯 실험 마법사','mushroom','apron','vial','#b47e70','#e5d4b2'),
('T5-L','흰머리 수석 연구원','swept','labcoat','glasses','#a6b4ae','#83b5bc'),
('T6-1','황금 곰 분석가','bear','suit','tie','#9c855a','#e8cc87'),
('T6-2','네온 도마뱀 분석가','lizard','hoodie','visor','#5f8c7c','#c0d97e'),
('T6-3','모노클 거시 관측자','tophat','waistcoat','monocle','#6a6677','#e8c88b'),
('T6-4','체스 퀀트 설계자','split','checkered','glasses','#6d7b91','#e4d9b8'),
('T6-5','거북 리스크 수호자','turtle','vest','shield','#73835c','#d8bc7c'),
('T6-L','왕관 전략 조율자','crown','suit','brooch','#595d71','#dfbc6c')]
DIRS=['front','back','left','right']
ACTIONS=['idle','walk','sit','work','deliver','meeting','rest']
SKIN=['#e9bd96','#c58f70','#f2d0ac','#ad785c','#dba57e']
HAIR=['#292633','#86513c','#d7ad63','#b73851','#7472ad','#4f98bd','#82a853','#bd7daa','#d1d4d4','#47314d','#d17b43','#44567b']

def box(d,xy,c):d.rectangle(xy,fill=c)
def darker(c,n=0.76):
    return '#'+''.join(f'{max(0,min(255,int(int(c[i:i+2],16)*n))):02x}' for i in (1,3,5))

def make_skin(index,row):
    ident,name,head,outfit,acc,cloth,accent=row
    skin=Image.new('RGBA',(64,64));d=ImageDraw.Draw(skin)
    tone=SKIN[index%len(SKIN)];hair=HAIR[index%len(HAIR)]
    # Classic 64x64 UV: head(0,0), torso(16,16), right arm(40,16),
    # right leg(0,16), left arm(32,48), left leg(16,48). Outer layer transparent.
    def cuboid(x,y,w,h,depth,color):
        for xx,yy,ww,hh,c in [(x+depth,y,w,depth,color),(x+depth+w,y,w,depth,darker(color)),
          (x,y+depth,depth,h,darker(color)),(x+depth,y+depth,w,h,color),
          (x+depth+w,y+depth,depth,h,darker(color)),(x+2*depth+w,y+depth,w,h,darker(color))]:
            box(d,(xx,yy,xx+ww-1,yy+hh-1),c)
    cuboid(0,0,8,8,8,hair);cuboid(16,16,8,12,4,cloth)
    for x,y in [(40,16),(32,48)]:cuboid(x,y,4,12,4,cloth)
    for x,y in [(0,16),(16,48)]:cuboid(x,y,4,12,4,darker(cloth,0.58))
    # The front face is authored in an 8x8 source-pixel grid.
    f=Image.new('RGBA',(8,8),tone);q=ImageDraw.Draw(f)
    box(q,(0,0,7,1),hair)
    hood=head in ['panda','fox','bunny','cat','dragon','lion','squirrel','owl','penguin','raven','tiger','frog','bear','lizard','turtle']
    headcolor=accent if head in ['frog','lizard','turtle','dragon'] else cloth
    if hood:
        box(q,(0,0,7,7),headcolor);box(q,(1,2,6,6),tone)
        if head in ['panda','penguin','owl','tiger']:
            box(q,(1,1,6,6),'#e7e6cf');box(q,(1,3,2,4),'#283c3d');box(q,(5,3,6,4),'#283c3d')
        if head in ['fox','lion','squirrel','bear']:box(q,(2,5,5,6),'#e6cdab')
    elif head in ['robot','droid','astronaut','helmet']:
        box(q,(0,0,7,7),cloth);box(q,(1,2,6,5),'#2c4349');box(q,(2,3,2,3),accent);box(q,(5,3,5,3),accent)
    elif head in ['beret','cap','beanie','detective','tophat','wizard','mushroom','crown']:
        box(q,(0,0,7,2),accent);box(q,(1,0,6,0),cloth)
    else:
        lengths={'bob':5,'braid':6,'long':7,'curly':4,'bun':3,'ponytail':4,'swept':3,'spiky':2,'mohawk':1,'split':4}
        box(q,(0,0,0,lengths.get(head,3)),hair)
        box(q,(7,0,7,lengths.get(head,3)),hair)
        for x in range(1,7):
            if (x+index)%3==0:box(q,(x,1,x,2),hair)
    if head not in ['robot','droid','astronaut','helmet']:
        q.point((2,4),fill='#273f42');q.point((5,4),fill='#273f42');q.point((3,6),fill='#ad7463')
    if acc in ['glasses','roundglasses','goggles','monocle']:
        for x in ([4] if acc=='monocle' else [0,4]):q.rectangle((x,3,x+3,5),outline='#463f3c')
        q.point((3,4),fill='#8e937c')
    if acc in ['visor','mask']:box(q,(1,3,6,4),accent);q.point((2,3),fill='#f2efc8')
    if ident=='HQ-0':
        box(q,(0,0,7,7),'#18252a');box(q,(1,1,6,6),'#e4e5d9')
        box(q,(1,3,2,4),'#183d43');box(q,(5,3,6,4),'#422e23')
        q.point((2,3),fill='#25e0d6');q.point((5,3),fill='#ffb444');box(q,(3,5,4,5),'#233238')
    skin.alpha_composite(f,(8,8))
    # Side profiles/back are independently textured, with front-edge eyes.
    for xx in [0,16,24]:
        box(d,(xx,8,xx+7,15),headcolor if hood else hair)
        if xx!=24 and not hood:box(d,(xx+4,11,xx+7,14),tone)
        if xx!=24:d.point((xx+6,12),fill=accent if hood else '#273f42')
        if hood:box(d,(xx+1,9,xx+3,10),darker(headcolor))
    # Clothing topology, not just palette: lapels, suspenders, circuitry, armour.
    x,y=20,20
    if outfit in ['suit','waistcoat','trench','jacket','bomber','coat']:
        box(d,(x+3,y,x+4,y+7),'#e8ddbd');d.line((x,y,x+3,y+5),fill=accent);d.line((x+7,y,x+4,y+5),fill=accent)
        if outfit=='suit':box(d,(x+3,y+2,x+4,y+6),accent)
    elif outfit in ['overalls','apron','vest','utility']:
        for xx in [x+1,x+6]:box(d,(xx,y,xx,y+9),accent)
        box(d,(x+2,y+4,x+5,y+9),darker(cloth));box(d,(x+3,y+6,x+4,y+7),accent)
    elif outfit in ['labcoat','spacesuit','uniform']:
        box(d,(x,y,x+7,y+10),'#d9ded0');box(d,(x+3,y,x+4,y+9),cloth)
        box(d,(x+5,y+4,x+6,y+6),accent);box(d,(x+1,y+5,x+2,y+6),darker(cloth))
    elif outfit in ['robot','circuit','armor']:
        box(d,(x+1,y+2,x+6,y+7),darker(cloth));box(d,(x+3,y+3,x+4,y+5),accent)
        for xx in [x,x+7]:box(d,(xx,y+1,xx,y+9),accent)
        d.line((x+1,y+10,x+6,y+10),fill=accent)
    elif outfit in ['robe','cape','scarf','sailor']:
        box(d,(x,y,x+7,y+2),accent);box(d,(x+5,y+2,x+6,y+8),accent)
    elif outfit=='checkered':
        for yy in range(0,12,2):
            for xx in range(0,8,2):
                if (xx+yy)%4==0:box(d,(x+xx,y+yy,x+xx+1,y+yy+1),accent)
    else:
        d.line((x+2,y,x+2,y+4),fill=accent);d.line((x+5,y,x+5,y+4),fill=accent);box(d,(x+2,y+7,x+5,y+9),darker(cloth))
    for ox,oy in [(44,20),(36,52)]:
        box(d,(ox,oy+9,ox+3,oy+11),tone);box(d,(ox,oy+8,ox+3,oy+8),accent)
    for ox,oy in [(4,20),(20,52)]:
        box(d,(ox,oy+10,ox+3,oy+11),'#34403a');d.line((ox,oy+10,ox+3,oy+10),fill=accent)
    # Back emblem and belt; skin remains fully usable in a UV skin viewer.
    box(d,(33,24,36,27),accent);box(d,(20,30,27,31),darker(cloth))
    if ident=='HQ-0':
        for ox,oy,col in [(44,20,'#19d0cd'),(36,52,'#ef8e28')]:
            for yy in range(4,12):box(d,(ox+(yy%2),oy+yy,ox+3,oy+yy),col)
        box(d,(20,28,27,29),'#cfa44d')
    return skin

def frame(skin,row,direction,action,step):
    ident,name,head,outfit,acc,cloth,accent=row
    index=[r[0] for r in DESIGNS].index(ident)
    tone=SKIN[index%len(SKIN)];hair=HAIR[index%len(HAIR)]
    ink='#2b363b'; light='#f3dfbf'; shadow=darker(tone,.81)
    im=Image.new('RGBA',(32,32));d=ImageDraw.Draw(im)
    # Ground shadow is a separate scene layer so lifting never lifts the shadow.
    bob=step%2 if action in ['walk','idle','sit','rest'] else 0
    seated=action in ['sit','work','rest'];stride=[0,1,0,-1][step] if action=='walk' else 0
    # Short body, broad angular head: source skin supplies palette, never block UV anatomy.
    bx=11 if direction in ['front','back'] else 12
    bw=10 if direction in ['front','back'] else 8
    by=20+bob
    d.rectangle((bx-1,by,bx+bw,28),fill=ink);d.rectangle((bx,by,bx+bw-1,27),fill=cloth)
    d.line((bx+1,by+1,bx+1,26),fill=accent)
    if outfit in ['suit','jacket','bomber','trench','waistcoat','coat']:
        d.polygon([(bx+2,by),(bx+5,by+4),(bx+7,by),(bx+5,by+6)],fill=light)
        d.line((bx+5,by+1,bx+5,by+5),fill=accent)
    elif outfit in ['overalls','apron','vest','utility']:
        for x in [bx+2,bx+bw-3]:d.line((x,by,x,27),fill=accent)
        d.rectangle((bx+3,by+4,bx+6,26),fill=darker(cloth));d.point((bx+3,by+3),fill=light)
    elif outfit in ['robot','armor','circuit']:
        d.rectangle((bx+2,by+2,bx+7,by+5),fill=ink);d.rectangle((bx+4,by+3,bx+5,by+4),fill=accent)
        d.line((bx,27,bx+bw-1,27),fill=accent)
    elif outfit in ['labcoat','spacesuit','uniform']:
        d.rectangle((bx,by,bx+2,27),fill='#e2e5d5');d.rectangle((bx+7,by,bx+9,27),fill='#e2e5d5')
        d.point((bx+7,by+3),fill=accent)
    elif outfit=='checkered':
        for y in range(by,28,2):
            for x in range(bx,bx+bw,2):
                if (x+y)%4==0:d.rectangle((x,y,x+1,y+1),fill=light)
    elif outfit in ['scarf','cape','robe','sailor']:
        d.rectangle((bx,by,bx+bw-1,by+1),fill=accent);d.rectangle((bx+6,by+2,bx+7,26),fill=accent)
    else:
        d.point((bx+3,by+2),fill=light);d.point((bx+6,by+2),fill=light);d.line((bx+3,26,bx+6,26),fill=darker(cloth))
    if direction=='back':
        d.rectangle((bx+1,by+1,bx+bw-2,26),fill=cloth);d.rectangle((bx+3,by+3,bx+6,by+4),fill=accent)
    # Boots and articulated arms occupy discrete source pixels.
    for x,delta in [(11,stride),(18,-stride)]:
        yy=28+max(0,delta)
        d.rectangle((x,yy,x+3,30),fill=ink);d.line((x,yy,x+2,yy),fill=accent)
        if seated:d.rectangle((x,28,x+4,29),fill=ink)
    for x,delta,c in [(7,-stride,accent if ident=='HQ-0' else cloth),(22,stride,'#ef9a35' if ident=='HQ-0' else cloth)]:
        yy=21+bob+max(0,delta)
        d.rectangle((x,yy,x+3,27),fill=ink);d.rectangle((x+1,yy,x+2,25),fill=c);d.rectangle((x+1,26,x+2,27),fill=tone)
    # Pixel-stepped silhouette, deliberate angular corners instead of smooth circles.
    outline=[(9,1+bob),(22,1+bob),(22,3+bob),(24,3+bob),(24,5+bob),(26,5+bob),(26,16+bob),(24,16+bob),(24,19+bob),(8,19+bob),(8,17+bob),(6,17+bob),(6,5+bob),(8,5+bob),(8,3+bob),(9,3+bob)]
    d.polygon(outline,fill=ink)
    hood=head in ['panda','fox','cat','bunny','lion','squirrel','owl','penguin','dragon','raven','tiger','frog','bear','lizard','turtle']
    hc=cloth if hood else hair
    d.rectangle((9,3+bob,22,17+bob),fill=hc);d.rectangle((8,6+bob,24,15+bob),fill=hc)
    d.line((10,3+bob,21,3+bob),fill=accent if hood else darker(hair,1.16))
    d.line((24,7+bob,24,14+bob),fill=darker(hc))
    # Stepped highlights and locks give each silhouette material and volume.
    for x,y in [(10,4),(11,4),(12,5),(18,4),(19,5),(22,6)]:
        d.point((x,y+bob),fill=darker(hc,1.23))
    d.line((8,8+bob,8,13+bob),fill=darker(hc,.7))
    d.line((10,18+bob,22,18+bob),fill=darker(hc,.72))
    if direction=='back':
        d.rectangle((10,7+bob,22,16+bob),fill=hc)
        for x in [11,15,20]:d.line((x,8+bob,x-1,15+bob),fill=darker(hc))
    else:
        fx=10 if direction=='front' else (12 if direction=='right' else 9)
        fw=12 if direction=='front' else 10
        d.rectangle((fx,8+bob,fx+fw-1,17+bob),fill=tone)
        d.line((fx,17+bob,fx+fw-1,17+bob),fill=shadow)
        d.line((fx+1,9+bob,fx+1,14+bob),fill=darker(tone,1.08))
        if hood and head in ['panda','owl','penguin','tiger']:
            d.rectangle((fx,7+bob,fx+fw-1,17+bob),fill='#e4e4d2')
        if head in ['robot','droid','astronaut','helmet']:
            d.rectangle((fx,8+bob,fx+fw-1,16+bob),fill='#375159')
        eyes=[11,19] if direction=='front' else ([19] if direction=='right' else [10])
        for ex in eyes:
            if action=='idle' and step==3:d.line((ex,12+bob,ex+2,12+bob),fill=ink)
            else:
                d.rectangle((ex,10+bob,ex+2,13+bob),fill=ink)
                d.point((ex,10+bob),fill='#f6f3d7');d.point((ex+1,13+bob),fill=accent)
            d.point((ex,15+bob),fill='#d68b78')
        d.line((15,16+bob,17,16+bob),fill='#8c6058')
        if head in ['fox','bear','lion','squirrel']:d.rectangle((14,14+bob,18,16+bob),fill='#e7c99f');d.point((16,14+bob),fill=ink)
        if not hood and head not in ['robot','droid','astronaut','helmet']:
            for x,h in [(9,5),(12,3),(15,4),(18,2),(22,5)]:
                d.rectangle((x,5+bob,x+2,5+h+bob),fill=hair);d.point((x,5+bob),fill=darker(hair,1.2))
                d.line((x+2,6+bob,x+2,5+h+bob),fill=darker(hair,.74))
            d.line((9,4+bob,14,4+bob),fill=darker(hair,1.35))
        if acc in ['glasses','roundglasses','goggles','monocle']:
            for ex in eyes[-1:] if acc=='monocle' else eyes:d.rectangle((ex-1,10+bob,ex+3,14+bob),outline='#554635')
            if direction=='front':d.line((15,12+bob,18,12+bob),fill='#554635')
        if acc in ['visor','mask']:d.line((fx,11+bob,fx+fw-1,11+bob),fill=accent);d.point((fx+1,10+bob),fill=light)
    # All headgear is hand-designed from the individual's description.
    if hood:
        for x in [7,22]:
            d.rectangle((x,1+bob,x+3,5+bob),fill=ink);d.rectangle((x+1,2+bob,x+2,4+bob),fill=accent)
        if head=='bunny':
            for x in [9,20]:d.rectangle((x,0,x+2,6),fill=accent)
        if head=='lion':d.rectangle((5,9,7,18),fill=accent);d.rectangle((24,9,26,18),fill=accent)
        if head in ['dragon','lizard']:d.rectangle((14,0,17,3),fill=accent)
    if head in ['beret','cap','beanie','detective','tophat','wizard','mushroom','crown']:
        d.rectangle((7,4+bob,25,6+bob),fill=ink);d.rectangle((8,4+bob,24,5+bob),fill=accent)
        d.rectangle((11,0,22,3+bob),fill=cloth)
        if head=='wizard':d.polygon([(11,3),(16,0),(21,3)],fill=accent)
        if head=='crown':
            for x in [10,16,22]:d.rectangle((x,0,x+1,4),fill=accent)
        if head=='mushroom':d.rectangle((10,1,12,2),fill=light);d.point((20,3),fill=light)
    if head in ['long','braid','ponytail','bob']:
        d.rectangle((6,11+bob,8,22),fill=hair);d.rectangle((24,11+bob,26,22),fill=hair)
        if head=='braid':
            for y in [15,18,21]:d.point((25,y),fill=accent)
    if head=='bun':d.rectangle((23,0,27,4),fill=hair)
    if head in ['spiky','curly','mohawk']:
        for x in ([15] if head=='mohawk' else [8,14,20]):d.rectangle((x,0,x+2,3),fill=hair)
    if head in ['robot','droid']:d.line((16,0,16,3),fill=accent);d.rectangle((15,0,17,1),fill=accent)
    if acc=='headset':d.rectangle((5,10,7,15),fill=accent);d.rectangle((25,10,27,15),fill=accent);d.line((25,15,22,17),fill=ink)
    if acc=='bow':d.rectangle((22,6,27,8),fill=accent);d.rectangle((24,5,25,10),fill=accent)
    if ident=='HQ-0':
        if direction!='back':
            d.rectangle((10,7+bob,22,17+bob),fill='#eeeee1')
            for ex,col in [(11,'#16d2d2'),(19,'#f1a446')]:
                d.rectangle((ex,10+bob,ex+2,13+bob),fill=ink)
                d.point((ex+1,11+bob),fill=col)
            d.rectangle((15,15+bob,17,16+bob),fill=ink)
            if action=='idle' and step==3:
                for ex in [11,19]:
                    d.rectangle((ex,10+bob,ex+2,13+bob),fill='#eeeee1')
                    d.line((ex,12+bob,ex+2,12+bob),fill=ink)
            if action=='meeting':
                d.line((11,8+bob,13,8+bob),fill=ink)
                d.point((19,8+bob),fill=ink)
                d.rectangle((14,15+bob,18,16+bob),fill='#eeeee1')
                d.line((14,15+bob,15,16+bob,17,16+bob,18,15+bob),fill=ink)
        d.line((8,5,8,14),fill='#1bd6d3');d.line((11,27,21,27),fill='#d4b060')
        for x,y,col in [(5,22,'#24e1dc'),(25,21,'#ffb44a'),(26,25,'#ef7530')]:d.rectangle((x,y,x+1,y+2),fill=col)
    if ident.endswith('-L'):d.rectangle((20,22,22,24),fill='#e8ca6b');d.point((21,23),fill=light)
    if action=='work':
        d.rectangle((7,27,25,29),fill='#3b514c');d.line((9,28,23,28),fill='#9cab9b')
        d.rectangle((10+step%2,26,12+step%2,27),fill=tone);d.rectangle((20-step%2,26,22-step%2,27),fill=tone)
    if action=='deliver':
        d.rectangle((17,24+step%2,29,30),fill='#6c684b');d.rectangle((18,24+step%2,28,28),fill='#eee0b2');d.line((20,26+step%2,25,26+step%2),fill='#76937d')
    if action=='meeting':d.rectangle((25,21-step%2,27,24-step%2),fill=tone)
    if action=='rest':d.rectangle((21,25-step%2,25,28-step%2),fill=light);d.point((26,26-step%2),fill=light)
    return im


manifest={}
for i,row in enumerate(DESIGNS):
    ident=row[0];folder=OUT/ident;folder.mkdir(exist_ok=True)
    skin=make_skin(i,row);skin.save(folder/'skin.png')
    sheet=Image.new('RGBA',(128,32*len(DIRS)*len(ACTIONS)))
    for di,direction in enumerate(DIRS):
        for ai,action in enumerate(ACTIONS):
            for step in range(4):
                im=frame(skin,row,direction,action,step)
                im.save(folder/f'{direction}-{action}-{step}.png')
                sheet.alpha_composite(im,(step*32,(di*len(ACTIONS)+ai)*32))
    sheet.save(folder/'sheet.png')
    manifest[ident]={'name':row[1],'head':row[2],'outfit':row[3],'accessory':row[4],'skin':f'characters/{ident}/skin.png','sheet':f'characters/{ident}/sheet.png','frameWidth':32,'frameHeight':32,'directions':DIRS,'actions':ACTIONS,'steps':4,'sha256':hashlib.sha256((folder/'skin.png').read_bytes()).hexdigest()}
(OUT/'manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding='utf-8')
(OUT/'catalog.mjs').write_text('export const CATALOG = '+json.dumps(manifest,ensure_ascii=False)+';\n',encoding='utf-8')
print(f'{len(manifest)} skins; {len(manifest)*4*7*4} individual frames; {len(manifest)} sprite sheets')
if all((ROOT/'art-source/highres'/f'{key}.png').exists() for key in ['HQ','T1','T2','T3','T4','T5','T6']):
    import runpy
    runpy.run_path(str(ROOT/'tools/build_highres_characters.py'),run_name='__main__')
