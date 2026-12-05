"""One explicit phone equipment purchase; durable intent before the single click."""
import json
import time
import uuid
from pathlib import Path
from bss_gear_catalog import CATALOG,catalog_view,quote_key,requirements
from bss_progression import Decision,has_equipment,honey_price
from bss_reader import ObservationError,TransientObservation
from kl_atomic import write_text

BUSY=('queued','validating','submitting','uncertain')


def read_request(data):
    try:return json.loads((Path(data)/'equipment_request.json').read_text(encoding='utf-8'))
    except (OSError,ValueError):return {}


def save_request(data,request):
    Path(data).mkdir(parents=True,exist_ok=True)
    write_text(Path(data)/'equipment_request.json',json.dumps(request,ensure_ascii=False,indent=2))


def pending_for(data,account,job):
    r=read_request(data)
    return r if r.get('account')==account and r.get('job_id')==job else {}


def queue(data,cfg,state,item,quote,now=None):
    now=time.time() if now is None else now
    if item not in CATALOG or quote!=quote_key(item):raise ValueError('장비 또는 비용 안내가 바뀌었습니다. 목록을 새로고침하세요.')
    old=read_request(data)
    if old.get('phase') in BUSY:
        if old.get('item')==item and old.get('phase') in ('queued','validating'):return old
        raise ValueError('이전 제작 요청을 처리 중이거나 결제 결과 확인이 필요합니다.')
    completed=((state.get('equipment_goals') or {}).get('completed') or [])
    choices=catalog_view(state,state.get('inventory'),completed,now)
    view=next((v for v in choices if v['item']==item),None)
    if not view:raise ValueError('이미 보유가 확인된 장비입니다.')
    if not view['ready']:raise ValueError(view['blocked_reason'] or '꿀과 재료를 확인해주세요.')
    req={'id':uuid.uuid4().hex,'account':cfg['account'],'job_id':cfg['private_server_job_id'],
         'item':item,'quote':quote,'at':now,'phase':'queued','message':'선택한 장비 제작 요청 · 현재 작업을 마친 뒤 진행'}
    save_request(data,req);return req


class ManualGear:
    def __init__(self,runner,data):self.r=runner;self.data=Path(data)

    def request(self):
        return pending_for(self.data,self.r.settings['account'],self.r.settings.get('private_server_job_id'))

    def update(self,req,phase,message):
        req.update(phase=phase,message=message,updated_at=time.time());save_request(self.data,req)

    def choose(self,base,state):
        req=self.request()
        if req.get('phase') in ('submitting','uncertain') and req.get('item') in CATALOG and has_equipment(state.get('equipment',[]),req['item']):
            self.confirm(req);return base
        if req.get('phase') not in ('queued','validating'):return base
        if req.get('phase')=='validating':
            # A worker restart after validation never replays it without a new click.
            self.update(req,'cancelled','이전 장비 확인 작업 중단 · 다시 요청해주세요.');return base
        if not 0<=time.time()-req.get('at',0)<=300:
            self.update(req,'expired','5분 동안 실행되지 않아 요청 만료');return base
        if base.kind not in ('gather','wait') or state.get('shop') or state.get('dialogue') or state.get('blender'):return base
        return Decision('manual_equipment',req['item'],'폰에서 요청한 장비 구매·제작 · 한 번만 실행')

    def confirm(self,req):
        r=self.r;item=req['item'];g=CATALOG[item]
        if r.gear_goals:
            journal=r.gear_goals.record;completed=journal.setdefault('manual_completed_requests',[])
            journal.setdefault('completed',{})[item]={'verified_at':time.time(),'equipped':True,'source':'phone'}
            if req['id'] not in completed:
                journal['manual_spent']=journal.get('manual_spent',0)+g['price']
                journal['manual_completed_requests']=(completed+[req['id']])[-100:]
            if journal.get('purchase',{}).get('request_id')==req['id']:journal.pop('purchase',None)
            r.gear_goals.save()
        r.activity.record.setdefault('owned_equipment',[])
        if item not in r.activity.record['owned_equipment']:r.activity.record['owned_equipment'].append(item)
        r.activity.save();self.update(req,'done',g['label']+' 구매·장착 확인 · 퀘스트 복귀')

    def execute(self):
        r=self.r;req=self.request()
        if req.get('phase')!='queued':return
        try:
            self._execute(req)
        except BaseException as exc:
            uncertain=req.get('phase')=='submitting'
            self.update(req,'uncertain' if uncertain else 'failed',
                        ('결제 결과 미확인 · 재시도 차단 · ' if uncertain else '제작 보류 · ')+str(exc))
            # Manual/session/connection stops must retain their control-flow meaning.
            from bss_macro import Stopped
            from bss_reconnect import Disconnected,ReconnectRequested
            if isinstance(exc,(Stopped,Disconnected,ReconnectRequested,KeyboardInterrupt,SystemExit)):raise
            r.controls.release();r.check();r.close_shop()
            r.notify(req['message']+' · 퀘스트로 복귀')
        finally:
            r.inventory_scan_at=0;r.walker.reset()

    def _execute(self,req):
        r=self.r;item=req['item'];g=CATALOG.get(item)
        if not g or req['quote']!=quote_key(item):raise ObservationError('장비 비용 정보가 바뀌었습니다.')
        r.check();self.update(req,'validating','실제 아이템 수량과 장비 상점 확인 중')
        if r.gear_goals and r.gear_goals.record.get('purchase'):raise ObservationError('이전 장비 결제 결과 미확인')
        counts=r.capture_inventory()
        if not counts:raise ObservationError('아이템 수량 확인 실패')
        r.reader.world=None;s=r.state()
        if has_equipment(s['equipment'],item):
            self.update(req,'done','이미 장착한 장비입니다.');return
        if s['hive']['bees']<g['minimum_bees']:raise ObservationError('상점 입장 벌 수 부족')
        _,_,ready=requirements(item,counts,s['honey'],r.settings.get('honey_reserve',100000))
        if not ready:raise ObservationError('요청 이후 꿀 또는 재료 수량이 부족해졌습니다.')
        entry=s.get('shop_entries',{}).get(g['shop'])
        if not entry:raise ObservationError('상점 이동 위치 미확인')
        if not any(v['name']==item for v in s['shops'].get(g['shop'],[])):raise ObservationError('지정 장비가 상점에 없습니다.')
        r.stop_walking();r.teleport(entry);r.wait(.4);s=r.state()
        if not s['shop']:
            if 'shop' not in s.get('activation','').lower():raise ObservationError('상점 입장 조건 또는 상호작용 표시 미확인')
            r.tap('e');r.wait(.4)
        seen=set()
        for _ in range(64):
            s=r.state();shop=s['shop']
            if not shop or shop['name'] in seen:raise ObservationError('장비 선택 화면을 확인하지 못했습니다.')
            if shop['name']==item:break
            seen.add(shop['name']);r.click(shop['next']);r.wait(.15)
        else:raise ObservationError('상점 선택 횟수 제한')
        amounts=r.reader.shop_ingredient_counts()
        if (shop['name']!=item or honey_price(shop['cost'])!=g['price'] or not shop.get('can_buy')
                or sorted(amounts)!=sorted(g['materials'].values())
                or not requirements(item,counts,s['honey'],r.settings.get('honey_reserve',100000))[2]):
            raise ObservationError('실제 장비·가격·필요 재료·구매 버튼이 안내와 일치하지 않습니다.')
        # Persist in both manual and existing automatic ledgers BEFORE the commit.
        if r.gear_goals:
            r.gear_goals.record['purchase']={'item':item,'price':g['price'],'before_honey':s['honey'],
                                            'at':time.time(),'source':'phone','request_id':req['id']}
            r.gear_goals.save()
        self.update(req,'submitting','한 번 결제 입력 · 결과 확인 중')
        r.click(shop['buy'])
        for _ in range(24):
            r.wait(.25);after=r.state()
            if has_equipment(after['equipment'],item):break
        else:raise ObservationError('구매·장착을 확인하지 못했습니다. 중복 결제하지 않습니다.')
        self.confirm(req)
        r.close_shop();r.notify(req['message'])
