"""Progression gear recipes and cost/stock views. Reference data is not payment authority."""
import hashlib
import json
import time
from urllib.parse import quote
from bss_progression import has_equipment


def gear(ko,price,materials,shop,bees=0,note=''):
    return dict(label=ko,price=price,materials=materials,shop=shop,minimum_bees=bees,note=note)


CATALOG={
    "Beekeeper's Mask":gear('양봉가 마스크',20_000_000,{'Enzymes':5,'Glue':3,'Glitter':1},'Mountaintop',25),
    "Beekeeper's Boots":gear('양봉가 부츠',15_000_000,{'Oil':5,'Red Extract':3,'Blue Extract':3},'Mountaintop',25),
    'Porcelain Dipper':gear('도자기 꿀뜨개',150_000_000,{},'Mountaintop',25),
    'Porcelain Port-O-Hive':gear('도자기 벌집 가방',250_000_000,{'Glitter':3,'Soft Wax':3,'Moon Charm':10},'Mountaintop',25),
    'Honeycomb Belt':gear('벌집 벨트',75_000_000,{'Enzymes':50,'Glue':50,'Oil':25},'MasterRoomShop',note='에이스 배지 상점 입장 필요'),
    'Honey Mask':gear('꿀 마스크',100_000_000,{'Treat':9999,'Oil':50,'Enzymes':25,'Gold Egg':5},'MasterRoomShop',note='에이스 배지 상점 입장 필요'),
    'Riley Guard':gear('라일리 가드',30_000_000,{'Red Extract':10,'Strawberry':100,'Glue':5,'Stinger':25},'RedHQ',note='빨간 벌 종류 4종 입장 조건'),
    'Bucko Guard':gear('벅코 가드',30_000_000,{'Blue Extract':10,'Blueberry':100,'Glue':5,'Moon Charm':75},'BlueHQ',note='파란 벌 종류 4종 입장 조건'),
    'Cobalt Guard':gear('코발트 가드',200_000_000,{'Blue Extract':100,'Stinger':100,'Enzymes':50,'Glitter':25},'MasterRoomShop',note='에이스 배지 상점 입장 필요'),
    'Crimson Guard':gear('크림슨 가드',200_000_000,{'Red Extract':100,'Stinger':100,'Oil':50,'Glitter':25},'MasterRoomShop',note='에이스 배지 상점 입장 필요'),
    'Bubble Mask':gear('버블 마스크',100_000_000,{'Blueberry':500,'Blue Extract':50,'Oil':25,'Glitter':15},'BlueHQ'),
    'Fire Mask':gear('불 마스크',100_000_000,{'Strawberry':500,'Red Extract':50,'Enzymes':25,'Glue':15},'RedHQ'),
    'Petal Wand':gear('꽃잎 지팡이',1_500_000_000,{'Spirit Petal':1,'Star Jelly':10,'Glitter':25,'Enzymes':75},'Petal Shop',35),
    'Petal Belt':gear('꽃잎 벨트',15_000_000_000,{'Spirit Petal':1,'Star Jelly':25,'Glitter':50,'Glue':100},'Petal Shop',35),
    'Gummy Mask':gear('구미 마스크',5_000_000_000,{'Glue':250,'Enzymes':100,'Oil':100,'Glitter':100,'Satisfying Vial':1},'GummyBearShop',note='구미곰 방 입장 조건 필요'),
    'Demon Mask':gear('악마 마스크',5_000_000_000,{'Stinger':500,'Red Extract':250,'Enzymes':150,'Glue':100,'Invigorating Vial':1},'LavaShop'),
    'Diamond Mask':gear('다이아몬드 마스크',5_000_000_000,{'Blue Extract':250,'Oil':150,'Glitter':100,'Diamond Egg':5,'Comforting Vial':1},'DiamondMaskShop'),
    'Coconut Clogs':gear('코코넛 나막신',10_000_000_000,{'Coconut':150,'Tropical Drink':50,'Glue':100,'Oil':100,'Refreshing Vial':1},'CoconutShop',35,'코코넛 크랩 처치·동굴 입장 필요'),
    'Coconut Canister':gear('코코넛 가방',25_000_000_000,{'Tropical Drink':150,'Coconut':250,'Red Extract':150,'Blue Extract':150,'Refreshing Vial':2},'CoconutShop',35,'코코넛 크랩 처치·동굴 입장 필요'),
    'Gummy Boots':gear('구미 부츠',100_000_000_000,{'Glue':500,'Glitter':250,'Red Extract':250,'Blue Extract':250,'Motivating Vial':1,'Satisfying Vial':1},'GummyBearShop',note='구미곰 방 입장 조건 필요'),
}
for _item,_gear in CATALOG.items():
    _gear['source']='https://bee-swarm-simulator.fandom.com/wiki/'+quote(_item.replace(' ','_'))


def quote_key(item):
    return hashlib.sha256(json.dumps(CATALOG[item],sort_keys=True).encode()).hexdigest()[:24]


def requirements(item,counts,honey,reserve=100000):
    recipe=CATALOG[item]
    rows=[dict(item=n,need=v,have=(counts or {}).get(n),missing=max(0,v-counts[n]) if counts is not None and n in counts else None)
          for n,v in recipe['materials'].items()]
    short=max(0,recipe['price']+reserve-honey) if honey is not None else None
    return rows,short,bool(short==0 and all(r['missing']==0 for r in rows))


def catalog_view(state,inventory,completed=(),now=None):
    now=time.time() if now is None else now
    equipment=state.get('equipment',[]);counts=(inventory or {}).get('items')
    inv_fresh=bool(inventory and 0<=now-inventory.get('observed_at',0)<=300)
    fresh=not state.get('stale',False) and not state.get('observation_stale',False) and 0<=now-state.get('observed_at',0)<10
    honey=state.get('honey') if fresh else None
    reserve=state.get('honey_reserve',100000)
    result=[]
    for item,g in CATALOG.items():
        if item in completed or has_equipment(equipment,item):continue
        rows,short,ready=requirements(item,counts,honey,reserve)
        problems=[]
        if not fresh:problems.append('게임 상태 갱신 필요')
        if not inv_fresh:problems.append('아이템 수량 갱신 필요')
        if short is None:pass
        elif short:problems.append('꿀 부족')
        if any(r['missing'] is None for r in rows):problems.append('재료 수량 미확인')
        elif any(r['missing'] for r in rows):problems.append('재료 부족')
        if state.get('hive',{}).get('bees',0)<g['minimum_bees']:problems.append(f'{g["minimum_bees"]}마리 구역 필요')
        if g['shop'] not in state.get('shop_entries',{}):problems.append('상점 이동 위치 확인 필요')
        if not any(x['name']==item for x in state.get('shops',{}).get(g['shop'],[])):problems.append('현재 상점 목록 미확인')
        result.append(dict(item=item,**g,requirements=rows,honey_have=honey,honey_missing=short,
                           reserve=reserve,ready=ready and not problems,blocked_reason=' · '.join(problems),quote=quote_key(item)))
    return result
