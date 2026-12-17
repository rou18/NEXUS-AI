"""Pack the approved-source high-detail artwork into the existing runtime contract.

Source turnarounds: built-in image generation, original NEXUS designs; HQ is based
on the user's own skin. Pillow performs deterministic nearest-neighbour packing
and local cutout animation, not AI calls. Retains the original 64x64 skin files.
Run after build_pixel_characters.py to replace its legacy 32px runtime frames.
"""
from pathlib import Path
from PIL import Image, ImageDraw
import json, hashlib

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / 'art-source/highres'
OUT = ROOT / 'nexus/task_board_assets/characters'
W, H = 128, 160
manifest = json.loads((OUT / 'manifest.json').read_text(encoding='utf-8'))

def extract(path, rows):
    atlas = Image.open(path).convert('RGBA')
    mask=atlas.getchannel('A').point(lambda v: 255 if v>=160 else 0)
    # Generated turnarounds have real transparent gutters, not exact grid seams.
    # Locate those gutters so a taller hat/antenna cannot be cut by a nominal row.
    cuts=[0]
    for i in range(1,rows):
        expected=round(atlas.height*i/rows)
        candidates=range(expected-40,expected+41)
        cut=min(candidates,key=lambda y:(mask.crop((0,y,atlas.width,y+1)).histogram()[255],abs(y-expected)))
        assert mask.crop((0,cut,atlas.width,cut+1)).histogram()[255]<12,(path,'No safe transparent row gutter',i)
        cuts.append(cut)
    cuts.append(atlas.height)
    result = []
    for row in range(rows):
        views = []
        for col in range(4):
            cell = atlas.crop((round(col*atlas.width/4), cuts[row],
                               round((col+1)*atlas.width/4), cuts[row+1]))
            alpha = cell.getchannel('A').point(lambda v: 255 if v >= 160 else 0)
            cell.putalpha(alpha)
            bbox = alpha.getbbox()
            assert bbox, (path, row, col)
            views.append(cell.crop(bbox))
        # One scale per character prevents directional height/width popping.
        scale = min(144/max(im.height for im in views), 116/max(im.width for im in views))
        normalized = []
        for view in views:
            size = (max(1, round(view.width*scale)), max(1, round(view.height*scale)))
            view = view.resize(size, Image.Resampling.NEAREST)
            alpha = view.getchannel('A')
            view = view.convert('RGB').quantize(colors=64, method=Image.Quantize.MEDIANCUT).convert('RGBA')
            view.putalpha(alpha)
            frame = Image.new('RGBA', (W,H))
            frame.alpha_composite(view, ((W-view.width)//2, 156-view.height))
            normalized.append(frame)
        result.append(normalized)
    return result

def animate(base, action, step, direction):
    out = Image.new('RGBA', (W,H))
    bob = (0,-1,0,1)[step]
    bbox = base.getbbox()
    if action == 'walk':
        # Separate feet move in opposing phases; upper-body bob stays anchored.
        split = 124
        out.alpha_composite(base.crop((0,0,W,split)), (0,bob))
        for x0,x1,phase in [(0,64,step),(64,W,(step+2)%4)]:
            leg = base.crop((x0,split,x1,H))
            out.alpha_composite(leg, (x0,(0,-3,0,2)[phase]+split-2))
    elif action in ('sit','work'):
        split = 122
        out.alpha_composite(base.crop((0,0,W,split)), (0,12+bob))
        legs = base.crop((0,split,W,H)).resize((W,20),Image.Resampling.NEAREST)
        out.alpha_composite(legs,(0,136))
    else:
        out.alpha_composite(base,(0,bob))
    d = ImageDraw.Draw(out)
    if action == 'work' and direction != 'back':
        d.rectangle((36,123,94,137),fill='#172632',outline='#899ca0',width=2)
        for y in (127,131):
            for x in range(41,91,6): d.rectangle((x,y,x+3,y+1),fill='#b9d2d4')
        d.rectangle((47+step%2*3,119,57+step%2*3,124),fill='#e9c2a5',outline='#392f38')
        d.rectangle((77-step%2*3,119,87-step%2*3,124),fill='#e9c2a5',outline='#392f38')
    elif action == 'deliver':
        y=103+bob
        d.rectangle((79,y,103,y+29),fill='#faf3dd',outline='#343441',width=2)
        for yy in (y+7,y+12,y+17): d.line((84,yy,98,yy),fill='#8a9aa6',width=2)
        d.rectangle((94,y+22,99,y+26),fill='#db875b')
    elif action == 'meeting':
        # Speech animation is visual only; the real bubble is owned by scene.mjs.
        x=bbox[2]+2
        if x+6<W: d.rectangle((x,63+bob,x+3,66+bob),fill='#fff4c0',outline='#414550')
    elif action == 'rest':
        y=113+bob
        d.rectangle((83,y,99,y+16),fill='#e8e4d1',outline='#37454b',width=2)
        d.rectangle((99,y+3,104,y+11),outline='#b2c4c1',width=2)
        d.line((88,y-4,90+step%2,y-10),fill='#d4e0df',width=2)
    return out

sources = {'HQ': ['HQ-0']}
sources.update({f'T{t}':[f'T{t}-{n}' for n in (1,2,3,4,5,'L')] for t in range(1,7)})
for key, ids in sources.items():
    views = extract(SOURCE/f'{key}.png',len(ids))
    for ident, directions in zip(ids,views):
        art=manifest[ident]
        folder=OUT/ident
        sheet=Image.new('RGBA',(W*4,H*28))
        for di,direction in enumerate(art['directions']):
            directions[di].save(folder/f'{direction}-source.png')
            for ai,action in enumerate(art['actions']):
                for step in range(4):
                    frame=animate(directions[di],action,step,direction)
                    frame.save(folder/f'{direction}-{action}-{step}.png',optimize=True)
                    sheet.alpha_composite(frame,(step*W,(di*7+ai)*H))
        sheet.save(folder/'sheet.png',optimize=True)
        art.update(frameWidth=W,frameHeight=H,artVersion='highres-v1',
                   source=f'art-source/highres/{key}.png',
                   spriteSha256=hashlib.sha256((folder/'sheet.png').read_bytes()).hexdigest())
        if ident=='HQ-0': art['name']='청염·화염 가면 총괄'
        print(ident,flush=True)
(OUT/'manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding='utf-8')
(OUT/'catalog.mjs').write_text('export const CATALOG = '+json.dumps(manifest,ensure_ascii=False)+';\n',encoding='utf-8')
print('37 high-resolution sheets; 4 directions; 7 actions; 4144 frames; 128x160 each')
