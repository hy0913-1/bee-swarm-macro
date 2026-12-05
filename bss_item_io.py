"""Guarded ordinary UI adapters. No remote events or writes to item/bee data."""
import math
import re
import time
from bss_item_actions import BUY,cell_signature,unlocked
from bss_progression import honey_price
from bss_reader import ObservationError


def project(point,camera):
    r=camera['rotation'];d=[point[i]-camera['position'][i] for i in range(3)]
    x=sum(r[i*3]*d[i] for i in range(3));y=sum(r[i*3+1]*d[i] for i in range(3));z=sum(r[i*3+2]*d[i] for i in range(3))
    if z>=-.1:return None
    fov=camera['fov'];fov=math.radians(fov) if fov>math.pi else fov
    if not .1<fov<math.pi-.1:return None
    w,h=camera['viewport'];f=h/(2*math.tan(fov/2))
    return (w/2+x*f/-z,h/2-y*f/-z)


def safe_cell_point(cells,target,camera):
    cell=next((c for c in cells if cell_signature(c)==target),None)
    if not cell or cell['locked'] or not cell.get('position'):return None
    p=project(cell['position'],camera);w,h=camera['viewport']
    if not p or not (w*.34<p[0]<w*.94 and h*.13<p[1]<h*.85):return None
    for other in cells:
        if other['key']==cell['key'] or other['locked'] or not other.get('position'):continue
        q=project(other['position'],camera)
        if q and math.hypot(p[0]-q[0],p[1]-q[1])<12:return None
    return p


def prompt_allows(prompt,item,target=None):
    if not prompt or not prompt.get('yes') or not prompt.get('no'):return False
    text=prompt.get('text','').casefold()
    if re.search(r'robux|r\$|buy|purchase|ticket|all|maximum|전부|모두|구매',text):return False
    if item.casefold() not in text:
        normalized=re.sub('[^a-z]','',text)
        bee=re.sub('[^a-z]','',(target or {}).get('type','').casefold())
        if item not in ('Royal Jelly','Star Jelly') or not bee or 'transform'+bee not in normalized:return False
    quantities=prompt.get('quantities',[])
    return all(v.strip()=='1' for v in quantities)


class ItemIO:
    def __init__(self,runner):self.r=runner
    def cells(self):self.r.check();return self.r.reader.hive_cells()
    def inventory(self):
        self.r.stop_walking();result=self.r.capture_inventory()
        if result is None:raise ObservationError('아이템 수량을 확인하지 못했습니다.')
        return result

    def cancel_prompt(self):
        view=self.r.reader.item_prompt()
        if view:self.r.click(view['no']);self.r.wait(.2)
        quantity=self.r.reader.item_quantity()
        if quantity:self.r.click(quantity['cancel']);self.r.wait(.2)

    def buy(self,item,max_price,checkpoint,verified,op,exact_price=None):
        r=self.r;r.check()
        counts=self.inventory();before_cells=self.cells() if item=='Hive Slot' else None
        if item!='Hive Slot' and item not in counts:raise ObservationError('구매 전 아이템 수량 미확인')
        entry='Mountaintop' if item=='Hive Slot' else BUY[item]['shop']
        aliases=['Hive Slot'] if item=='Hive Slot' else BUY[item]['aliases']
        r.reader.world=None;s=r.state();destination=s.get('shop_entries',{}).get(entry)
        if not destination:raise ObservationError('아이템 상점 위치 미확인')
        r.teleport(destination);r.wait(.4);s=r.state()
        if not s['shop']:
            if 'shop' not in s.get('activation','').lower():raise ObservationError('아이템 상점 입장 표시 미확인')
            r.tap('e');r.wait(.4)
        seen=set()
        for _ in range(64):
            s=r.state();shop=s.get('shop')
            if not shop:raise ObservationError('아이템 구매 화면 미확인')
            if shop['name'] in aliases:break
            if shop['name'] in seen:raise ObservationError('상점에서 아이템을 찾지 못했습니다.')
            seen.add(shop['name']);r.click(shop['next']);r.wait(.15)
        else:raise ObservationError('상점 선택 횟수 제한')
        if item!='Hive Slot':
            if shop.get('quantity') is not None:
                r.click(r.reader.button('Shop','Scroller','AmountBar','AmountBox'));r.controls.key('ctrl',True)
                try:r.tap('a')
                finally:r.controls.key('ctrl',False)
                r.tap('1');r.click(r.reader.button('Shop','ItemInfo','ItemName'));r.wait(.3)
                s=r.state();shop=s['shop']
            fixed_one=(item=='Basic Egg' and shop and shop.get('quantity') is None
                       and r.reader.fixed_purchase_amount(entry,aliases)==1)
            if not shop or (shop.get('quantity')!='1' and not fixed_one):raise ObservationError('실제 구매 수량 1개 미확인')
        if not shop or shop['name'] not in aliases:raise ObservationError('구매 직전 선택 아이템이 달라졌습니다.')
        price=honey_price(shop['cost'])
        if price is None or not (0<price<=max_price) or (exact_price is not None and price!=exact_price) or not shop.get('can_buy'):
            raise ObservationError('실제 꿀 가격·구매 버튼이 요청 한도와 다릅니다.')
        if r.reader.shop_ingredient_counts():raise ObservationError('추가 결제 재료가 있어 구매 보류')
        if s['honey']<price+r.settings.get('honey_reserve',100000):raise ObservationError('구매 후 남길 꿀 부족')
        before={'honey':s['honey'],'price':price,'count':len(unlocked(before_cells)) if before_cells else counts[item]}
        if before_cells:before['keys']=sorted(unlocked(before_cells))
        checkpoint(op,before);r.click(shop['buy'])
        if item=='Hive Slot':
            for _ in range(20):
                r.wait(.25);after=self.cells()
                if len(unlocked(after))==before['count']+1:break
            else:raise ObservationError('칸 구매 결과 미확인 · 추가 칸을 구매하지 않습니다.')
            if len(unlocked(after)-set(before['keys']))!=1:raise ObservationError('새 칸 확인 실패')
            verified(op,{'count':len(unlocked(after)),'keys':sorted(unlocked(after))})
        r.close_shop()
        if item!='Hive Slot':
            after=self.inventory()
            if after.get(item)!=before['count']+1:raise ObservationError('아이템 1개 구매 결과 미확인 · 다시 결제하지 않습니다.')
            verified(op,{'count':after[item]})

    def open_inventory(self):
        r=self.r;r.state()
        if r.reader.inventory_counts() is None:r.click(r.reader.button('Menus','ChildTabs','Eggs Tab'))

    def source(self,item):
        r=self.r
        for _ in range(42):
            r.check();slot=r.reader.inventory_slot(item)
            if not slot:raise ObservationError('아이템 행을 찾지 못했습니다.')
            content=r.reader.path(r.reader.sg,'Menus','Children','Eggs','Content')
            x,y,w,h=r.reader.rect(content);sx,sy,sw,sh=slot['rect']
            if slot['button'] and y+20<sy+sh/2<y+h-20:return slot['button']
            steps=-4 if sy+sh/2>y+h-20 else 4
            viewport=r.reader.camera()['viewport']
            r.controls.scroll((x+w*.7,min(viewport[1]-70,y+h*.55)),viewport,steps);r.wait(.12)
        raise ObservationError('아이템 스크롤 횟수 제한')

    def face_cell(self,target):
        r=self.r
        for _ in range(5):r.tap('o')
        r.wait(.3)
        def angles(view):
            rot=view['rotation'];return math.atan2(-rot[2],-rot[8]),math.atan2(-rot[5],math.hypot(rot[2],rot[8]))
        def wrap(v):return math.atan2(math.sin(v),math.cos(v))
        rate=None
        for _ in range(12):
            cells=self.cells();cam=r.reader.item_camera();point=safe_cell_point(cells,target,cam)
            cell=next((c for c in cells if cell_signature(c)==target),None)
            if not cell or not cell.get('position'):raise ObservationError('지정한 벌집 칸 상태 변경')
            # Roblox's orbit camera keeps looking at the avatar, so aiming the
            # camera directly at the high cell never converges. Face the hive
            # from the avatar at a nearly horizontal pitch, then project it.
            pos=cell['position'];own=r.state()['position'];d=[pos[i]-own[i] for i in range(3)]
            yaw,pitch=angles(cam);wanted=(math.atan2(d[0],d[2]),-.08)
            # Side-on hive cells can overlap along the mouse ray even when
            # their projected centres differ. Face the hive before dragging.
            if point and abs(wrap(wanted[0]-yaw))<.15 and abs(wanted[1]-pitch)<.2:
                return point,cam
            vw,vh=cam['viewport'];start=(vw*.72,vh*.65)
            if rate is None:
                r.controls.drag(start,(start[0]+40,start[1]),(vw,vh),check=r.check,button='right');r.wait(.2)
                ay,ap=angles(r.reader.item_camera());rx=wrap(ay-yaw)/40
                r.controls.drag(start,(start[0],start[1]+40),(vw,vh),check=r.check,button='right');r.wait(.2)
                by,bp=angles(r.reader.item_camera());ry=(bp-ap)/40
                if abs(rx)<.0002 or abs(ry)<.0002:raise ObservationError('벌집 방향 카메라 이동 확인 실패')
                rate=(rx,ry);continue
            dx=max(-250,min(250,wrap(wanted[0]-yaw)/rate[0]));dy=max(-160,min(160,(wanted[1]-pitch)/rate[1]))
            r.controls.drag(start,(start[0]+dx,start[1]+dy),(vw,vh),check=r.check,button='right');r.wait(.2)
        raise ObservationError('벌집 칸이 충분히 크게 보이지 않아 아이템 사용 보류')

    def use(self,item,target,checkpoint,verified,op):
        r=self.r;counts=self.inventory()
        if counts.get(item,0)<1:raise ObservationError('사용할 아이템 부족')
        s=r.state();r.teleport(s['hive']['position']);r.wait(.4)
        if item in ('Royal Jelly','Star Jelly') and counts[item]>1:
            # The requested quantity is exactly one, regardless of the user's
            # previous auto-jelly rarity settings. Use observed OFF controls.
            r.click(r.reader.button('Menus','ChildTabs','System Tab'))
            for name in ('RerollUntilGifted','RerollUntilMythic','RerollUntilLegendary'):
                for _ in range(30):
                    path=('Menus','Children','System','Content',name,'ButtonOff')
                    if r.reader.button(*path):break
                    obj=r.reader.path(r.reader.sg,*path,optional=True)
                    if not obj:raise ObservationError('자동 젤리 OFF 설정 미확인')
                    x,y,w,h=r.reader.rect(r.reader.path(r.reader.sg,'Menus','Children','System','Content'))
                    bx,by,bw,bh=r.reader.rect(obj);viewport=r.reader.camera()['viewport']
                    r.controls.scroll((x+w*.65,min(viewport[1]-70,y+h*.5)),viewport,-4 if by>y+h else 4);r.wait(.12)
                else:raise ObservationError('자동 젤리 OFF 설정 스크롤 제한')
                r.click(r.reader.button('Menus','Children','System','Content',name,'ButtonOff'))
            r.open_quests()
        if target is not None:
            current=next((c for c in self.cells() if cell_signature(c)==target),None)
            if not current or current['locked']:raise ObservationError('선택한 내 벌집 칸 상태 변경')
            end,cam=self.face_cell(target)
        self.open_inventory();source=self.source(item)
        if target is not None:
            end=safe_cell_point(self.cells(),target,r.reader.item_camera())
            if not end:raise ObservationError('아이템 사용 직전 대상 칸 화면 위치 미확인')
        else:
            vw,vh=source['viewport'];end=(vw*.75,vh*.8)
        before={'count':counts[item],'target':target}
        # Some consumables activate on release; persist before any drag.
        checkpoint(op,before)
        def valid_cell():
            r.check()
            return target is None or any(cell_signature(c)==target for c in self.cells())
        def valid():
            latest=r.reader.inventory_counts()
            return bool(latest and latest.get(item)==counts[item] and valid_cell())
        r.controls.drag(source['point'],end,source['viewport'],valid=valid,check=r.check)
        r.wait(.3);prompt=r.reader.item_prompt()
        quantity=r.reader.item_quantity()
        if quantity:
            if item!='Treat' or not target or 'treat' not in quantity['text'].casefold():
                self.cancel_prompt();raise ObservationError('허용하지 않은 수량 선택창 · 사용 보류')
            r.click(quantity['input']);r.controls.key('ctrl',True)
            try:r.tap('a')
            finally:r.controls.key('ctrl',False)
            r.tap('1');r.wait(.2);quantity=r.reader.item_quantity()
            if not quantity or quantity['value']!='1' or not valid_cell():
                self.cancel_prompt();raise ObservationError('간식 수량 1·대상 확인 실패')
            r.click(quantity['confirm']);r.wait(.3);prompt=r.reader.item_prompt()
        if target is not None:
            if item=='Treat' and quantity and not prompt:pass
            elif not prompt_allows(prompt,item,target):
                self.cancel_prompt();raise ObservationError('아이템·1개 사용 확인창이 일치하지 않아 보류')
            if prompt:
                if not valid_cell():self.cancel_prompt();raise ObservationError('확인 직전 벌집 대상 변경')
                r.click(prompt['yes'])
        elif prompt:
            if not prompt_allows(prompt,item):self.cancel_prompt();raise ObservationError('아이템 사용 확인창 불일치')
            r.click(prompt['yes'])
        for _ in range(16):
            r.wait(.25)
            continuation=r.reader.item_continue()
            if continuation:r.click(continuation)
            if r.reader.item_prompt():continue
            current=next((c for c in self.cells() if target and c['key']==target['key']),None)
            if target and (current is None or current['locked']):raise ObservationError('아이템 사용 결과 대상 미확인')
            if item=='Basic Egg' and current['type']=='Empty':continue
            if item=='Star Jelly' and not current['gifted']:continue
            break
        after=self.inventory()
        if after.get(item)!=counts[item]-1:raise ObservationError('아이템 1개 감소 미확인 · 추가 사용하지 않습니다.')
        result={'count':after[item]}
        if target:
            current=next(c for c in self.cells() if c['key']==target['key'])
            if (item=='Basic Egg' and current['type']=='Empty') or (item=='Star Jelly' and not current['gifted']):
                raise ObservationError('부화·특별벌 결과 확인 실패')
            result['cell']=cell_signature(current)
        verified(op,result);r.open_quests()
