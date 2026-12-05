"""Fixed honey purchases and one-item uses, with durable one-shot hive expansion."""
import json
import time
import uuid
from pathlib import Path
from kl_atomic import write_text
from bss_progression import Decision

# Reference prices are only limits. The live shop name and honey price must match.
SLOT_PRICES=dict(enumerate([3000000,7750000,14562500,24057292,37085938,54774609,78597363,
    110474899,152902986,209117953,283309237,380891931,508855908,676212647,894566712,
    1327768458,2375844017,4554611273,9296140310,20132877003,46154052716,111775127496,
    285456003884,767503162196,2169203229760],26))
BUY={
    'Basic Egg':{'label':'기본알','shop':'EggDispenser','shop_item':'Basic Egg','aliases':['Basic Egg','Basic'],'max_honey':10000000},
    'Royal Jelly':{'label':'로열젤리','shop':'JellyDispenser','shop_item':'Royal Jelly','aliases':['Royal Jelly','RoyalJelly'],'max_honey':1000000},
    'Treat':{'label':'간식','shop':'TreatShop','shop_item':'Treat','aliases':['Treat','Treats'],'max_honey':10000},
}
USE_SELF=('Red Extract','Blue Extract','Oil','Enzymes','Glitter','Gumdrops')
USE_CELL=('Basic Egg','Royal Jelly','Star Jelly','Treat')
BUSY=('queued','executing','submitting','uncertain')


def load(data):
    try:return json.loads((Path(data)/'item_actions.json').read_text(encoding='utf-8'))
    except (OSError,ValueError):return {}


def save(data,records):
    Path(data).mkdir(parents=True,exist_ok=True)
    write_text(Path(data)/'item_actions.json',json.dumps(records,ensure_ascii=False,indent=2))


def cell_signature(cell):
    return {k:cell[k] for k in ('key','id','type','locked','gifted')}


def unlocked(cells):return {c['key'] for c in cells if not c['locked']}


def arm_expansion(data,account,cells):
    records=load(data);record=records.setdefault(account,{})
    # A completed, interrupted or uncertain request is never silently re-armed.
    if record.get('expansion'):return record['expansion']
    keys=sorted(unlocked(cells));price=SLOT_PRICES.get(len(keys)+1)
    if price is None:raise ValueError('다음 벌집 칸의 꿀 가격을 확인하지 못했습니다.')
    plan={'id':uuid.uuid4().hex,'phase':'waiting','at':time.time(),'initial_slots':keys,
          'slot_price':price,'egg_limit':BUY['Basic Egg']['max_honey'],'ops':{},
          'message':'이번 1회: 꿀 모으기 → 칸 1개 → 기본알 1개 부화 → 새 칸에 스타젤리 1개'}
    record['expansion']=plan;save(data,records);return plan


def queue(data,cfg,state,operation,item='',target=None):
    if operation not in ('buy','use'):raise ValueError('지원하지 않는 아이템 작업입니다.')
    now=time.time();inv=state.get('inventory') or {};cells=state.get('item_hive',{}).get('cells',[])
    if state.get('stale') or state.get('observation_stale') or not 0<=now-state.get('observed_at',0)<10:
        raise ValueError('현재 게임 상태를 다시 확인해주세요.')
    if not 0<=now-inv.get('observed_at',0)<=300:raise ValueError('아이템 수량 갱신을 기다려주세요.')
    records=load(data);record=records.setdefault(cfg['account'],{});old=record.get('manual',{})
    from bss_manual_gear import read_request
    if read_request(data).get('phase') in (*BUSY,'validating'):raise ValueError('장비 작업 처리·결과 확인을 먼저 마쳐주세요.')
    if old.get('phase') in BUSY:raise ValueError('이전 아이템 작업 처리·결과 확인이 필요합니다.')
    if record.get('expansion',{}).get('phase') in ('executing','submitting','uncertain'):
        raise ValueError('벌집 1회 확장 작업 처리·결과 확인이 필요합니다.')
    if operation=='buy':
        if target is not None:raise ValueError('구매에는 대상 칸이 필요 없습니다.')
        if item not in BUY:raise ValueError('구매 목록에 없는 아이템입니다.')
        if state.get('honey',0)<BUY[item]['max_honey']+cfg.get('honey_reserve',100000):raise ValueError('구매 한도와 예비금을 남길 꿀이 부족합니다.')
    else:
        if item not in (*USE_SELF,*USE_CELL):raise ValueError('사용 목록에 없는 아이템입니다.')
        if inv.get('items',{}).get(item,0)<1:raise ValueError('보유 아이템이 없습니다.')
        if item=='Star Jelly' and record.get('expansion',{}).get('phase')=='waiting' and inv['items'][item]<2:
            raise ValueError('스타젤리 1개는 이번 벌집 확장에 예약되어 있습니다.')
        if item in USE_CELL:
            if not 0<=now-state.get('item_hive',{}).get('observed_at',0)<60:raise ValueError('벌집 칸 목록 갱신 필요')
            cell=next((c for c in cells if cell_signature(c)==target),None)
            if not cell or cell['locked']:raise ValueError('선택한 내 벌집 칸 상태가 바뀌었습니다.')
            if (item=='Basic Egg')!=(cell['type']=='Empty'):raise ValueError('기본알은 빈 칸에, 젤리·간식은 벌이 있는 칸에만 사용합니다.')
        elif target is not None:raise ValueError('이 아이템은 벌집 대상이 필요 없습니다.')
    req={'id':uuid.uuid4().hex,'phase':'queued','at':now,'operation':operation,'item':item,'target':target,
         'job_id':cfg['private_server_job_id'],'message':f'{item} 1개 {"구매" if operation=="buy" else "사용"} 요청'}
    record['manual']=req;save(data,records);return req


class ItemActions:
    def __init__(self,runner,data):
        self.r=runner;self.data=Path(data);self.account=runner.settings['account'];self.scan_at=0

    def records(self):return load(self.data)

    def store(self,which,req):
        records=self.records();records.setdefault(self.account,{})[which]=req;save(self.data,records)

    def refresh_cells(self):
        cells=self.r.reader.hive_cells();view={'observed_at':time.time(),'cells':cells,'slots':len(unlocked(cells))}
        self.r.activity.record['item_hive']=view;self.r.activity.save();self.scan_at=time.monotonic()+30
        return cells

    def resume_expansion(self):
        req=self.records().get(self.account,{}).get('expansion',{})
        if req.get('phase')!='blocked' or any(o.get('phase')=='submitting' for o in req.get('ops',{}).values()):
            raise ValueError('확인된 구매 이후의 미사용 단계만 이어갈 수 있습니다.')
        if not all(req.get('ops',{}).get(k,{}).get('phase')=='done' for k in ('slot','egg')):
            raise ValueError('칸·알 구매 완료 기록이 없습니다.')
        cells=self.refresh_cells();new=req.get('new_cell',{})
        if unlocked(cells)-set(req['initial_slots'])!={new.get('key')}:raise ValueError('구매한 새 칸이 일치하지 않습니다.')
        target=req.get('hatched_cell') or new
        if not any(cell_signature(c)==target for c in cells):raise ValueError('후속 작업 대상 칸 상태가 바뀌었습니다.')
        req.update(phase='resume',purchases_closed=True,message='구매 완료 기록 유지 · 새 칸 부화·스타젤리만 후속 진행')
        self.store('expansion',req)
        return req

    def choose(self,base,state):
        if base.kind not in ('gather','wait') or state.get('dialogue') or state.get('shop') or state.get('blender'):return base
        if time.monotonic()>=self.scan_at:self.refresh_cells()
        record=self.records().get(self.account,{})
        # Do not resume an action which may have already consumed currency/items.
        for which in ('manual','expansion'):
            req=record.get(which,{})
            if req.get('phase') in ('executing','submitting'):
                req.update(phase='uncertain',message='이전 실행이 중단되어 결과 확인 필요 · 같은 구매·사용을 반복하지 않습니다.')
                self.store(which,req)
        if any(record.get(which,{}).get('phase')=='uncertain' for which in ('manual','expansion')):return base
        manual=record.get('manual',{})
        if manual.get('phase')=='queued':
            if manual.get('job_id')!=self.r.settings['private_server_job_id'] or not 0<=time.time()-manual['at']<=300:
                manual.update(phase='expired',message='계정 서버 변경 또는 5분 대기 초과 · 요청 만료');self.store('manual',manual)
            else:return Decision('item_action','manual',manual['message'])
        plan=record.get('expansion',{})
        if plan.get('phase')=='waiting':
            cells=self.r.activity.record.get('item_hive',{}).get('cells',[])
            if unlocked(cells)!=set(plan['initial_slots']):
                plan.update(phase='blocked',message='요청 후 벌집 칸 수가 달라졌습니다. 추가 칸 구매 없이 확인 대기');self.store('expansion',plan);return base
            stock=(self.r.activity.record.get('inventory') or {}).get('items',{})
            needed=plan['slot_price']+plan['egg_limit']+self.r.settings.get('honey_reserve',100000)
            if state['honey']>=needed and stock.get('Star Jelly',0)>=1:
                return Decision('item_action','expansion','이번 1회 벌집 확장 · 기본알 부화 · 새 칸에 스타젤리 1개')
        return base

    def execute(self,which):
        from bss_item_io import ItemIO
        r=self.r;req=self.records().get(self.account,{}).get(which,{})
        if req.get('phase') not in ('waiting','queued','resume'):return
        io=ItemIO(r)
        req.update(phase='executing',message='아이템 작업 상태 확인 중');self.store(which,req)
        def checkpoint(op,before):
            req.setdefault('ops',{})[op]={'phase':'submitting','before':before,'at':time.time()}
            req.update(phase='submitting',message=op+' 1회 입력 · 결과 확인 중');self.store(which,req)
        def verified(op,after):
            req['ops'][op].update(phase='done',after=after);req['phase']='executing';self.store(which,req)
        try:
            if which=='manual':
                if req['operation']=='buy':io.buy(req['item'],BUY[req['item']]['max_honey'],checkpoint,verified,'buy')
                else:io.use(req['item'],req.get('target'),checkpoint,verified,'use')
            else:
                stock=io.inventory()
                if stock.get('Star Jelly',0)<1:raise ValueError('예약한 스타젤리 1개가 없어 칸 구매 보류')
                before=io.cells();initial=set(req['initial_slots'])
                if req.get('ops',{}).get('slot',{}).get('phase')!='done':
                    if req.get('purchases_closed'):raise ValueError('구매 재실행 금지')
                    needed=req['slot_price']+req['egg_limit']+r.settings.get('honey_reserve',100000)
                    if r.state()['honey']<needed:raise ValueError('칸과 기본알을 함께 살 꿀 부족')
                    if unlocked(before)!=initial:raise ValueError('기존 벌집 칸 수가 바뀌어 추가 구매를 차단했습니다.')
                    io.buy('Hive Slot',req['slot_price'],checkpoint,verified,'slot',exact_price=req['slot_price'])
                    after=io.cells();added=[c for c in after if c['key'] not in initial and not c['locked']]
                    if len(added)!=1 or added[0]['type']!='Empty' or len(unlocked(after))!=len(initial)+1:
                        raise ValueError('새로 열린 빈 칸 1개를 확인하지 못했습니다.')
                    req['new_cell']=cell_signature(added[0]);self.store(which,req)
                elif unlocked(before)-initial!={req['new_cell']['key']} or len(unlocked(before))!=len(initial)+1:
                    raise ValueError('구매 완료된 새 칸 검증 실패')
                if req.get('ops',{}).get('egg',{}).get('phase')!='done':
                    if req.get('purchases_closed'):raise ValueError('기본알 재구매 금지')
                    io.buy('Basic Egg',req['egg_limit'],checkpoint,verified,'egg')
                if req.get('ops',{}).get('hatch',{}).get('phase')!='done':
                    io.use('Basic Egg',req['new_cell'],checkpoint,verified,'hatch')
                target=next(c for c in io.cells() if c['key']==req['new_cell']['key'])
                if target['type']=='Empty' or target['locked']:raise ValueError('새 칸 부화 결과를 확인하지 못했습니다.')
                req['hatched_cell']=cell_signature(target);self.store(which,req)
                io.use('Star Jelly',req['hatched_cell'],checkpoint,verified,'star')
            req.update(phase='done',completed_at=time.time(),message='벌집 1회 확장·기본알·스타젤리 완료 · 추가 칸 자동 구매 없음' if which=='expansion' else '선택한 아이템 1개 작업 완료')
            self.store(which,req);r.notify(req['message'])
        except BaseException as exc:
            uncertain=any(o.get('phase')=='submitting' for o in req.get('ops',{}).values())
            req.update(phase='uncertain' if uncertain else 'blocked',message=str(exc)+' · 추가 결제·아이템 사용 없이 확인 대기')
            self.store(which,req)
            from bss_macro import Stopped
            from bss_reconnect import Disconnected,ReconnectRequested
            if isinstance(exc,(Stopped,Disconnected,ReconnectRequested,KeyboardInterrupt,SystemExit)):raise
            r.check();io.cancel_prompt();r.close_shop();r.open_quests();r.notify(req['message'])
        finally:r.controls.release();r.walker.reset();r.inventory_scan_at=0;self.scan_at=0
