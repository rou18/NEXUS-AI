"""Original low-resolution office HUD icons and foliage. Pillow, no network."""
from pathlib import Path
from PIL import Image,ImageDraw
import random
OUT=Path(__file__).resolve().parents[1]/'nexus/task_board_assets/pixel-world'
def icon(name,paint):
 im=Image.new('RGBA',(24,24));d=ImageDraw.Draw(im);paint(d);im.save(OUT/f'icon-{name}.png')
ink='#202936'
def plate(d,color):d.rectangle((2,3,21,21),fill=ink);d.rectangle((3,4,20,20),fill=color);d.line((4,5,19,5),fill='#edf7df')
def crown(d):
 d.polygon([(2,8),(7,12),(11,5),(15,12),(21,8),(19,19),(4,19)],fill=ink);d.polygon([(4,10),(8,14),(11,8),(15,14),(19,10),(18,17),(5,17)],fill='#f5c73e');d.line((5,18,18,18),fill='#b9852c')
def chart(d):
 for i in range(4):d.rectangle((3+i*5,18-i*4,6+i*5,21),fill='#6bc95b')
 d.line([(2,13),(8,9),(12,10),(20,2)],fill='#b9ec7e',width=2)
def vial(d):
 d.polygon([(9,3),(15,3),(15,10),(21,19),(21,22),(3,22),(3,19),(9,10)],fill=ink);d.polygon([(10,6),(14,6),(14,11),(19,19),(19,20),(5,20),(5,19),(10,11)],fill='#ad8dda');d.rectangle((9,14,16,18),fill='#d8bbf1');d.line((9,2,15,2),fill='#c9d4e1')
def shield(d):
 d.polygon([(3,5),(12,2),(21,5),(20,16),(12,22),(4,16)],fill='#d5e9f6');d.polygon([(5,7),(12,4),(19,7),(18,15),(12,19),(6,15)],fill='#499aca');d.line((9,8,9,14),fill='#99e1f0')
def book(d):
 plate(d,'#b79b68');d.rectangle((4,6,10,19),fill='#f0e4bd');d.rectangle((13,6,19,19),fill='#d5e7ba');d.line((12,4,12,21),fill='#4d6847')
 for y in [9,12,15]:d.line((5,y,9,y),fill='#8c956d');d.line((14,y,18,y),fill='#86a071')
def code(d):
 plate(d,'#4594b6');d.line([(9,9),(6,12),(9,15)],fill='#f1f2db',width=2);d.line((14,7,11,18),fill='#ecf2da',width=2);d.line([(17,9),(20,12),(17,15)],fill='#f1f2db',width=2)
def play(d):
 plate(d,'#d45d67');d.polygon([(9,8),(9,18),(17,13)],fill='#fff0de')
for n,draw in zip(['F7','F6','F5','F4','F3','F2','F1'],[crown,chart,vial,shield,book,code,play]):icon(n,draw)
def office(d):
 d.rectangle((7,1,18,22),fill=ink);d.rectangle((8,2,17,21),fill='#3bb5cb');d.rectangle((1,15,5,22),fill='#63bd42');d.rectangle((20,11,23,22),fill='#7fd14f')
 for x in [10,14]:
  for y in [4,9,14]:d.rectangle((x,y,x+1,y+2),fill='#e3f3c8')
 d.line((0,23,23,23),fill='#9ed668')
icon('office',office)
for variant in range(3):
 im=Image.new('RGBA',(32,48));d=ImageDraw.Draw(im);rng=random.Random(330+variant)
 for y in range(0,12):
  for x in range(32):
   if y<6 or rng.random()<.65:d.point((x,y),fill=rng.choice(['#234a20','#356923','#4d922d','#70af35','#99c444']))
 for x in [3+variant*2,15-variant,26]:
  end=rng.randint(18,44);d.line((x,5,x-2,end),fill='#3a6b24')
  for y in range(8,end,4):d.rectangle((x-3,y,x-1,y+2),fill='#78af35');d.point((x,y+1),fill='#b1ce4d')
 im.save(OUT/f'canopy{variant}.png')
print('8 HUD icons and 3 original foliage strips')
