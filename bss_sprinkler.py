"""One verified permanent sprinkler hotkey per field; no consumable fallback."""
import math
import time
from bss_gathering import contains


class Sprinkler:
    def __init__(self,runner):self.r=runner;self.field=None;self.placed={};self.retry={};self.report={};self.bound=False;self.limit=1

    def reset(self):self.placed={};self.field=None

    def ensure(self,state,field):
        r=self.r;now=time.monotonic()
        if not r.settings.get('sprinkler_enabled',True) or now<self.retry.get(field,0):return
        data=state['fields'][field]
        if state.get('health',0)<state.get('max_health',100)*.85 or any(state.get(k) for k in ('dialogue','shop','blender')):return
        if not contains(data,state['position'],margin=2) or abs(state['position'][1]-data['position'][1])>6:return
        if self.field!=field:
            existing=[x for x in r.reader.sprinklers() if contains(data,x['position'],margin=0)]
            near=[x for x in existing if math.hypot(x['position'][0]-state['position'][0],x['position'][2]-state['position'][2])<8]
            if near:
                self.field=field;self.placed={field:[x['position'] for x in existing]}
                self.limit={'Silver Soakers':2,'Golden Gushers':3,'Diamond Drenchers':4}.get(near[0]['name'],1)
                self.report={'phase':'observed','field':field,'message':field+' · 현재 위치의 기존 스프링클러 확인'}
                return
        # A different field's placement evicts old sprinklers; death resets all.
        if self.field==field and field in self.placed:
            if len(self.placed[field])>=self.limit:return
            if min(math.hypot(p[0]-state['position'][0],p[2]-state['position'][2]) for p in self.placed[field])<12:return
        r.stop_walking();slot=r.reader.hotbar_slot(1)
        if not slot:
            self.report={'phase':'unavailable','message':'1번 단축칸 확인 필요'};self.retry[field]=now+120;return
        binding=getattr(getattr(r,'activity',None),'record',{}).get('sprinkler_binding',{})
        if slot.get('occupied') and binding.get('key')==1:self.bound=True
        if not self.bound:
            # Hotbar slots have no reliable item tooltip in the current UI.
            # Bind the exact permanent builder by its observed inventory label.
            from bss_item_io import ItemIO
            io=ItemIO(r);io.open_inventory()
            if not r.reader.inventory_slot('Sprinkler Builder'):
                self.report={'phase':'binding_required','message':'Sprinkler Builder 아이템 확인 필요'}
                self.retry[field]=now+120;r.open_quests();return
            for _ in range(2):
                source=io.source('Sprinkler Builder')
                r.controls.drag(source['point'],slot['point'],slot['viewport'],check=r.check,
                                valid=lambda:bool(r.reader.inventory_slot('Sprinkler Builder')))
                r.wait(.3)
                # Dropping the SAME item onto its current slot toggles it off.
                # Rebind once if that slot became empty; never press an empty slot.
                if (r.reader.hotbar_slot(1) or {}).get('occupied'):break
            else:
                self.report={'phase':'binding_failed','message':'1번 등록 확인 실패 · 키 입력 보류'}
                self.retry[field]=now+120;r.open_quests();return
            if r.reader.item_prompt():
                io.cancel_prompt();self.report={'phase':'binding_failed','message':'단축칸 등록 미확인 · 키 입력 보류'}
                self.retry[field]=now+120;r.open_quests();return
            r.open_quests();self.bound=True
        before={x['id']:x['position'] for x in r.reader.sprinklers()}
        r.check();r.tap('1');self.retry[field]=now+60
        for _ in range(16):
            r.wait(.5)
            created=[x for x in r.reader.sprinklers() if (x['id'] not in before or math.dist(before[x['id']],x['position'])>1) and contains(data,x['position'],margin=0)
                     and math.hypot(x['position'][0]-state['position'][0],x['position'][2]-state['position'][2])<8]
            if created:
                if hasattr(r,'activity'):
                    r.activity.record['sprinkler_binding']={'key':1,'verified_at':time.time(),'evidence':'builder_binding_then_sprinkler_created'}
                    r.activity.save()
                old=self.placed.get(field,[]) if self.field==field else []
                self.limit={'Silver Soakers':2,'Golden Gushers':3,'Diamond Drenchers':4}.get(created[0]['name'],1)
                self.field=field;self.placed={field:old+[x['position'] for x in created]};self.retry[field]=now+6
                self.report={'phase':'placed','field':field,'at':time.time(),'count':len(self.placed[field]),'limit':self.limit,
                             'message':field+' · 1번 스프링클러 '+str(len(self.placed[field]))+'/'+str(self.limit)+'개 생성 확인'}
                return
        self.report={'phase':'unconfirmed','field':field,'message':'스프링클러 생성 미확인 · 연타 없이 60초 후 확인'}
