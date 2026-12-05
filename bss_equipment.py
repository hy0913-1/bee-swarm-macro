"""Explicit equipment goals with a separate, user-selected savings priority."""
import json
import re
import time
from collections import Counter

from bss_progression import Decision,has_equipment,honey_price
from bss_strategy import GrowthPlanner
from bss_reader import TransientObservation
from bss_input import Retryable
from bss_color_fields import adaptive
from kl_atomic import write_text


GEAR = {
    "Beekeeper's Mask":{'price':20000000,'materials':{'Enzymes':5,'Glue':3,'Glitter':1}},
    "Beekeeper's Boots":{'price':15000000,'materials':{'Oil':5,'Red Extract':3,'Blue Extract':3}},
}
PRIMARY_ITEM = 'Porcelain Dipper'
PRIMARY_GEAR = {PRIMARY_ITEM:{'price':150000000,'materials':{}}}
AUTHORIZED_GEAR = dict(GEAR,**PRIMARY_GEAR)


class PurchaseDeferred(RuntimeError):
    """An optional equipment task can be parked without replaying payment."""

RECIPES = {
    'Enzymes':{'Pineapple':50,'Royal Jelly':10},
    'Glue':{'Gumdrops':50,'Royal Jelly':10},
    'Glitter':{'Moon Charm':25,'Magic Bean':1},
    'Oil':{'Sunflower Seed':50,'Royal Jelly':10},
    'Red Extract':{'Strawberry':50,'Royal Jelly':10},
    'Blue Extract':{'Blueberry':50,'Royal Jelly':10},
    'Gumdrops':{'Pineapple':3,'Strawberry':3,'Blueberry':3},
}
REQUIRED = set(RECIPES)|{x for recipe in RECIPES.values() for x in recipe}
FIELDS = {'Enzymes':['Pineapple Patch','Spider Field'],'Pineapple':['Pineapple Patch'],
          'Glue':['Spider Field','Pineapple Patch'],'Gumdrops':['Pineapple Patch','Clover Field'],
          'Glitter':['Pineapple Patch','Spider Field'],'Magic Bean':['Pineapple Patch','Spider Field'],
          'Moon Charm':['Pineapple Patch','Clover Field'],'Royal Jelly':['Pineapple Patch','Pine Tree Forest','Clover Field'],
          'Oil':['Sunflower Field','Pine Tree Forest'],'Sunflower Seed':['Sunflower Field'],
          'Red Extract':['Strawberry Field','Mushroom Field'],'Strawberry':['Strawberry Field'],
          'Blue Extract':['Bamboo Field','Pine Tree Forest'],'Blueberry':['Pine Tree Forest','Bamboo Field']}


def deficits(equipment,inventory,completed=()):
    needed=Counter()
    for item,goal in GEAR.items():
        if item in completed or has_equipment(equipment,item):continue
        needed.update(goal['materials'])
    return {name:max(0,count-inventory[name]) for name,count in needed.items() if inventory[name]<count}


def craftable(missing,inventory):
    for item in list(missing)+(['Gumdrops'] if missing.get('Glue') and inventory['Gumdrops']<50 and inventory['Royal Jelly']>=10 else []):
        recipe=RECIPES.get(item)
        if recipe and all(inventory.get(x,-1)>=count for x,count in recipe.items()):return item
    return None


def blender_delay(job):
    text=job.get('timer','').strip()
    if re.fullmatch(r'\d+(?::\d{2}){1,2}',text):
        seconds=0
        for value in text.split(':'):seconds=seconds*60+int(value)
    elif match:=re.fullmatch(r'(\d+)s',text):seconds=int(match[1])
    else:return 45
    return max(15,min(600,seconds+3))


def valid_recipe(observation,item):
    return (item in RECIPES and observation and observation['name']==item
            and sorted(observation['ingredients'])==sorted(RECIPES[item].values()))


def purchase_valid(shop,item,inventory,honey,spent=0):
    goal=GEAR.get(item)
    return bool(goal and shop and shop['name']==item and honey_price(shop['cost'])==goal['price']
                and shop.get('can_buy') is True and honey>=goal['price']+100000
                and spent+goal['price']<=35000000
                and sorted(shop.get('ingredient_counts',[]))==sorted(goal['materials'].values())
                and all(inventory.get(x,-1)>=count for x,count in goal['materials'].items()))


def primary_purchase_valid(shop,item,honey,spent=0,reserve=100000):
    goal=PRIMARY_GEAR.get(item)
    return bool(goal and shop and shop['name']==item
                and honey_price(shop['cost'])==goal['price']
                and shop.get('can_buy') is True and not shop.get('ingredient_counts')
                and honey>=goal['price']+reserve and spent+goal['price']<=goal['price'])


class EquipmentGoals:
    def __init__(self,runner,data):
        self.r,self.data=runner,data
        self.account=runner.settings['account']
        self.path=data/'equipment_progress.json'
        try:self.records=json.loads(self.path.read_text(encoding='utf-8'))
        except (OSError,ValueError):self.records={}
        self.record=self.records.setdefault(self.account,{'completed':{},'spent':0})
        self.inventory=None;self.inventory_at=0;self.blender_at=0;self.started=time.monotonic()
        self.job=None;self.last_error=''
        self.strategy=GrowthPlanner()

    def save(self):
        self.data.mkdir(parents=True,exist_ok=True)
        write_text(self.path,json.dumps(self.records,ensure_ascii=False,indent=2))

    def progress(self,state):
        pending=[item for item in GEAR if item not in self.record['completed'] and not has_equipment(state['equipment'],item)]
        return {'pending':pending,'inventory':self.inventory,
                'missing':deficits(state['equipment'],self.inventory,self.record['completed']) if self.inventory else None,
                'blender':self.job,'spent':self.record['spent'],'message':self.last_error,
                'purchase_pending':self.record.get('purchase'),
                'purchase_deferrals':self.record.get('purchase_deferrals',{}),
                'strategy':self.strategy.report,'primary_goal':self.primary_status(state),
                'primary_spent':self.record.get('primary_spent',0)}

    def primary_status(self,state):
        item=self.r.settings.get('primary_gear_goal')
        if item not in PRIMARY_GEAR:return None
        price=PRIMARY_GEAR[item]['price']
        pending=item not in self.record['completed'] and not has_equipment(state['equipment'],item)
        reserve=self.r.settings.get('honey_reserve',100000)
        return {'item':item,'price':price,'reserve':reserve,'pending':pending,
                'remaining_honey':max(0,price+reserve-state['honey']) if pending else 0,
                'deferred_purchases':list(GEAR) if pending else []}

    def confirm_purchase(self,item):
        # The savings purchase must never consume the separate 35M accessory cap.
        ledger='primary_spent' if item in PRIMARY_GEAR else 'spent'
        self.record[ledger]=self.record.get(ledger,0)+AUTHORIZED_GEAR[item]['price']
        self.record['completed'][item]={'verified_at':time.time(),'equipped':True}
        self.record.pop('purchase',None)
        self.record.get('purchase_deferrals',{}).pop(item,None)
        self.last_error='';self.save()

    def purchase_ready(self,item):
        record=self.record.get('purchase_deferrals',{}).get(item,{})
        return not record.get('blocked') and time.time()>=record.get('next_retry_at',0)

    def defer_purchase(self,item,message):
        entries=self.record.setdefault('purchase_deferrals',{})
        attempts=entries.get(item,{}).get('attempts',0)+1
        entries[item]={'attempts':attempts,'at':time.time(),'next_retry_at':time.time()+min(3600,300*3**(attempts-1)),
                       'blocked':attempts>=3,'reason':message,
                       'commit_uncertain':bool(self.record.get('purchase')),
                       'observation':getattr(self,'purchase_observation',None)}
        suffix='추가 결제 차단 · 장착 확인 필요' if self.record.get('purchase') else '이 장비 자동 구매 보류' if attempts>=3 else '잠시 구매 보류'
        self.last_error=f'{item}: {message} · {suffix} · 퀘스트 채집 계속'
        self.save()

    def choose(self,state,now,base,blocked):
        if not adaptive(self.r.settings):
            self.strategy.observe(state,getattr(getattr(self.r,'walker',None),'field_name',None),now)
        if base.kind not in ('gather','wait'):return base
        if state.get('hive',{}).get('bees',0)<25:
            self.strategy.report={'reason':'25마리 구역 입장 전 · 장비 준비는 기존 성장 후 진행'}
            return base
        for item in AUTHORIZED_GEAR:
            if has_equipment(state['equipment'],item) and self.record.get('purchase',{}).get('item')==item:
                if self.record['purchase'].get('source')!='phone':self.confirm_purchase(item)
        if self.record.get('purchase'):
            self.last_error='이전 장비 구매 결과 미확인 · 추가 장비 결제/제작 차단 · 퀘스트 채집 계속'
            return base
        primary=self.primary_status(state)
        saving=bool(primary and primary['pending'])
        if saving and primary['remaining_honey']==0:
            if not self.purchase_ready(primary['item']):return base
            return Decision('gear_purchase',primary['item'],'도자기 꿀뜨개 자금 준비 완료 · 우선 구매/장착')
        pending=[item for item in GEAR if item not in self.record['completed'] and not has_equipment(state['equipment'],item)]
        if not pending:
            if self.job or self.record.get('craft'):
                if now>=self.inventory_at:return Decision('gear_inventory',reason='남은 블렌더 제작 수량 확인')
                if now>=self.blender_at:return Decision('gear_blender',reason='이미 시작한 블렌더 작업 수령 확인')
            return base
        if now>=self.inventory_at:return Decision('gear_inventory',reason='양봉가 장비 재료 수량 확인')
        for item in pending:
            if not saving and self.purchase_ready(item) and all(self.inventory[x]>=n for x,n in GEAR[item]['materials'].items()) and state['honey']>=GEAR[item]['price']+100000:
                return Decision('gear_purchase',item,'재료 준비 완료 · 지정한 양봉가 장비 구매/장착')
        missing=deficits(state['equipment'],self.inventory,self.record['completed'])
        if now>=self.blender_at and (self.job or self.record.get('craft') or craftable(missing,self.inventory)):
            return Decision('gear_blender',craftable(missing,self.inventory) or '', '필요한 재료만 블렌더 제작 · 완료 수량 확인')
        work_settings=getattr(getattr(self.r,'planner',None),'work_settings',None) or self.r.settings
        if self.r.settings.get('mythic_priority_enabled',True) and base.kind=='gather':
            from bss_mythic import identify
            if any(identify(q.title) is not None and q.title in base.reason for q in state.get('quests',())):
                return base
        return self.strategy.choose(state,work_settings,missing,self.inventory,FIELDS,RECIPES,base,now,blocked,saving_goal=primary)

    def scan_inventory(self):
        r=self.r;r.stop_walking();r.state()
        if r.reader.blender():self.close_blender()
        if r.state()['shop']:r.close_shop()
        counts=r.reader.inventory_counts()
        if counts is None:r.click(r.reader.button('Menus','ChildTabs','Eggs Tab'))
        for _ in range(3):
            r.wait(.25);counts=r.reader.inventory_counts()
            if counts is not None and REQUIRED<=counts.keys():break
        else:raise TransientObservation('장비 재료 전체 수량을 읽지 못했습니다. 미확인 재료를 0으로 간주하지 않습니다.','ui')
        self.inventory=counts
        self.inventory_at=time.monotonic()+(180 if (self.primary_status(r.state()) or {}).get('pending') else 60)
        self.record['inventory']=counts;self.record['inventory_verified_at']=time.time();self.save()
        if hasattr(r,'remember_inventory'):r.remember_inventory(counts)
        r.click(r.reader.button('Menus','ChildTabs','Quests Tab'));r.wait(.2)
        if r.reader.inventory_counts() is not None:raise TransientObservation('아이템 창이 닫히지 않아 채집을 보류합니다.','ui_close')

    def close_blender(self):
        for _ in range(3):
            if not self.r.reader.blender():return
            self.r.click(self.r.reader.button('Blender','Box','CloseButton'));self.r.wait(.2)
        if self.r.reader.blender():raise TransientObservation('블렌더 창이 닫히지 않았습니다.','ui_close')

    def open_blender(self):
        r=self.r;r.stop_walking()
        if r.reader.blender():return
        platform=r.reader.path(r.reader.ws,'Toys','Blender','Platform');p=r.reader.part(platform)['position']
        r.teleport((p[0],p[1]+3,p[2]));r.wait(.4)
        if 'blender' not in r.state()['activation'].lower():raise RuntimeError('블렌더 입장 버튼 미확인')
        r.tap('e');r.wait(.3)
        if not r.reader.blender():raise RuntimeError('블렌더 화면이 열리지 않았습니다.')

    def blender(self):
        r=self.r;self.scan_inventory();self.open_blender();view=r.reader.blender()
        if view['progress']:
            self.job=view['progress'];self.blender_at=time.monotonic()+blender_delay(self.job)
            done,total=view['progress']['done'],view['progress']['total']
            if total and done==total:
                item=view['progress']['item'];before=self.inventory.get(item)
                if item not in RECIPES or before is None:raise RuntimeError('완료된 블렌더 재료를 식별하지 못했습니다.')
                r.click(r.reader.button('Blender','Box','RecipeProgress','EndButton'));r.wait(.4)
                fresh=r.reader.blender()
                if fresh and fresh.get('progress'):raise RuntimeError('완료 재료 수령을 확인하지 못했습니다.')
                self.close_blender();self.scan_inventory()
                if self.inventory[item]<before+total:raise RuntimeError('블렌더 재료 수령 후 수량이 증가하지 않았습니다.')
                self.record['last_collection']={'item':item,'count':total,'inventory_after':self.inventory[item],'verified_at':time.time()}
                r.notify(f'{item}: {total}개 제작·수령 확인 · 현재 {self.inventory[item]}개')
                self.record.pop('craft',None);self.save();self.job=None;self.blender_at=0
            else:self.close_blender()
            return
        intent=self.record.get('craft')
        if intent:
            item=intent['item'];before=intent['before']
            if self.inventory[item]>=before[item]+1:
                self.record.pop('craft');self.save()
            elif any(self.inventory[x]!=n for x,n in before.items()):
                raise RuntimeError('이전 제작 결과가 불확실해 추가 재료 사용을 멈췄습니다.')
            else:self.record.pop('craft');self.save()
        missing=deficits(r.state()['equipment'],self.inventory,self.record['completed'])
        item=craftable(missing,self.inventory)
        if not item:self.job=None;self.blender_at=time.monotonic()+60;self.close_blender();return
        seen=set()
        for _ in range(22):
            view=r.reader.blender()
            if not view or view['progress'] or view['name'] in seen:raise RuntimeError('블렌더 제작 페이지를 확인하지 못했습니다.')
            if view['name']==item:break
            seen.add(view['name']);r.click(r.reader.button('Blender','Box','ForwardButton'));r.wait(.15)
        else:raise RuntimeError('지정한 재료의 제작 페이지를 찾지 못했습니다.')
        if not valid_recipe(view,item):raise RuntimeError('블렌더 재료 이름/필요 수량이 검증한 제작법과 다릅니다.')
        r.click(r.reader.button('Blender','Box','SelectBox','SelectButton'));r.wait(.2)
        view=r.reader.blender()
        if not view or view['quantity']!='1' or view['name']!=item:raise RuntimeError('제작 수량 1개를 확인하지 못했습니다.')
        before={x:self.inventory[x] for x in set(RECIPES[item])|{item}}
        # Re-read recipe/quantity immediately before the sole commit button.
        view=r.reader.blender()
        if not valid_recipe(view,item) or view['quantity']!='1':raise RuntimeError('제작 확인 직전에 재료/수량이 바뀌었습니다.')
        self.record['craft']={'item':item,'quantity':1,'before':before,'at':time.time()};self.save()
        r.click(r.reader.button('Blender','Box','QuantitySelect','ConfirmButton'))
        for _ in range(12):
            r.wait(.25);view=r.reader.blender()
            if view and view['progress'] and view['progress']['item']==item and view['progress']['total']==1:break
        else:raise RuntimeError('제작 시작 여부가 불확실합니다. 중복 제작 없이 기록을 보존했습니다.')
        self.job=view['progress'];self.blender_at=time.monotonic()+blender_delay(self.job)
        self.close_blender();self.inventory_at=0
        r.notify(item+': 1개 제작 시작 · 티켓 가속 없이 수집 계속')

    def purchase(self,item):
        try:
            self._purchase(item)
            return True
        except (PurchaseDeferred,TransientObservation,Retryable) as exc:
            # A durable intent remains intact after any uncertain commit.
            # Close the menu and return to quests; do not replay Buy/Craft.
            self.defer_purchase(item,str(exc))
            self.r.close_shop()
            self.r.notify(self.last_error)
            return False

    def _purchase(self,item):
        if item not in AUTHORIZED_GEAR:raise RuntimeError('허용하지 않은 장비입니다.')
        if item in PRIMARY_GEAR and self.r.settings.get('primary_gear_goal')!=item:
            raise RuntimeError('지정되지 않은 우선 구매 목표입니다.')
        r=self.r;self.scan_inventory();s=r.state();entry=s.get('shop_entries',{}).get('Mountaintop')
        if item in GEAR and (self.primary_status(s) or {}).get('pending'):
            raise RuntimeError('도자기 꿀뜨개 구매 전에는 양봉가 장비 결제를 보류합니다.')
        if self.record.get('purchase'):raise RuntimeError('미확인 구매 기록이 있어 중복 결제를 막았습니다.')
        if has_equipment(s['equipment'],item):
            self.record['completed'][item]={'verified_at':time.time(),'equipped':True};self.save();return
        if not entry:raise PurchaseDeferred('산 꼭대기 상점 입장 위치 미확인')
        r.teleport(entry);r.wait(.4)
        if not r.state()['shop']:
            if 'shop' not in r.state()['activation'].lower():raise PurchaseDeferred('장비 상점 입장 버튼 미확인')
            r.tap('e');r.wait(.4)
        seen=set()
        for _ in range(30):
            s=r.state();shop=s['shop']
            if not shop or shop['name'] in seen:raise PurchaseDeferred('지정 장비를 상점에서 찾지 못했습니다.')
            if shop['name']==item:break
            seen.add(shop['name']);r.click(shop['next']);r.wait(.25)
        else:raise PurchaseDeferred('장비 상점 순회 제한에 도달했습니다.')
        shop=dict(shop,ingredient_counts=r.reader.shop_ingredient_counts())
        self.purchase_observation={key:shop.get(key) for key in ('name','cost','can_buy','purchase_action','buy_text','ingredient_counts')}
        write_text(self.data/'equipment_purchase_check.json',json.dumps(self.purchase_observation,ensure_ascii=False,indent=2))
        valid=(primary_purchase_valid(shop,item,s['honey'],self.record.get('primary_spent',0),r.settings.get('honey_reserve',100000))
               if item in PRIMARY_GEAR else purchase_valid(shop,item,self.inventory,s['honey'],self.record['spent']))
        if not valid:
            raise PurchaseDeferred('지정 장비의 가격·재료·예산·구매 버튼을 확인하지 못했습니다.')
        self.record['purchase']={'item':item,'price':AUTHORIZED_GEAR[item]['price'],'before_honey':s['honey'],'at':time.time()};self.save()
        r.click(shop['buy'])
        for _ in range(24):
            r.wait(.25);after=r.state()
            if has_equipment(after['equipment'],item):break
        else:raise PurchaseDeferred('장비 구매 후 장착 미확인 · 중복 구매 차단')
        self.confirm_purchase(item);self.inventory_at=0
        r.notify(item+': 구매·장착 확인');r.close_shop()
