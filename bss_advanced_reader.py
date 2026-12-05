"""Bounded read-only observations for progression jobs; no guessed writable offsets."""
import math
import re
import struct
import time
from bss_progression import amount

TOYS=('Ant Challenge','Free Ant Pass Dispenser','Blue Field Booster','Red Field Booster','Field Booster',
      'Treat Dispenser','Blueberry Dispenser','Strawberry Dispenser','Free Royal Jelly Dispenser','Glue Dispenser')
PARTS={'Part','MeshPart','UnionOperation','WedgePart','CornerWedgePart','TrussPart'}


def flat(a,b):return math.hypot(a[0]-b[0],a[2]-b[2])


def boolean(r,obj):
    if obj is None or r.tree.class_name(obj)!='BoolValue':return None
    value=r.proc.read(obj+r.off('IntValue','Value'),1)[0]
    return bool(value) if value in (0,1) else None


def text_labels(r,root,depth=5,limit=180):
    if not root:return []
    return [r.text(o).strip() for o,_ in r.walk(root,depth,limit)
            if r.tree.class_name(o) in ('TextLabel','TextButton') and r.text(o).strip()]


def named_value(r,root,names):
    for name in names:
        obj=r.child(root,name,True)
        if obj is not None and r.tree.class_name(obj) in ('StringValue','IntValue','NumberValue'):return r.value(obj)
    return None


class AssetCatalog:
    """Discover an asset-string field only when independent named decals agree.

    Restrict reads to object headers and immediate pointers, requiring a complete
    URL at the START of a null-terminated value. Adjacent heap strings never count.
    Recalibrate per reader/process, using two distinct reference assets.
    """
    def __init__(self,r):self.r=r;self.offsets={};self.names={};self.ready=False;self.token_cache={};self.at=0

    def at_offset(self,obj,offset):
        try:
            pointer=self.r.proc.ptr(obj+offset)
            if not 0x10000000<pointer<0x7fffffffffff:return None
            raw=self.r.proc.read(pointer,96).split(b'\0',1)[0]
            match=re.fullmatch(rb'(?:rbxassetid://|https?://(?:www\.)?roblox\.com/asset/\?id=)([0-9]{5,20})',raw)
            return match[1].decode() if match else None
        except Exception:return None

    def candidates(self,obj,start=0x100,end=0x500):
        return {off:value for off in range(start,end,8) if (value:=self.at_offset(obj,off))}

    def prepare(self):
        if self.ready:return
        r=self.r;rs=r.roots.get('ReplicatedStorage')
        root=r.child(rs,'Buffs',True) if rs else None
        refs=[r.child(root,name,True) if root else None for name in ('Focus Icon','Inspire Icon')]
        if not all(refs):return
        candidates=[self.candidates(o) for o in refs]
        expected=('1629649299','2000457501')
        common=[k for k in candidates[0] if candidates[0][k]==expected[0] and candidates[1].get(k)==expected[1]]
        if len(common)!=1:return
        self.offsets['Decal']=common[0]
        for rootname in ('Buffs','EggTypes','BeeAbilityDefs','SmallFieldIcons'):
            parent=r.child(rs,rootname,True)
            if not parent:continue
            for obj in r.tree.children(parent):
                if r.tree.class_name(obj)!='Decal':continue
                value=self.at_offset(obj,common[0])
                if value:
                    name=re.sub(r'(?:\s*Icon(?:Square)?|\s*Decal)$','',r.tree.name(obj),flags=re.I)
                    self.names.setdefault(value,name)
        # UI image classes differ from Decal; verify against the named catalogue.
        observations={}
        for grid in [o for o in r.tree.children(r.sg) if r.tree.name(o)=='TileGrid']:
            for tile in r.tree.children(grid)[:12]:
                icon=r.path(tile,'BG','Icon',optional=True)
                if not icon:continue
                for off,value in self.candidates(icon,0x400,0xc00).items():
                    if value in self.names:observations.setdefault(off,set()).add(value)
        choices=[off for off,ids in observations.items() if len(ids)>=2]
        if choices:self.offsets['ImageButton']=tuple(choices)
        self.ready=True

    def image(self,obj):
        if not self.ready:self.prepare()
        off=self.offsets.get(self.r.tree.class_name(obj))
        if isinstance(off,tuple):
            values={self.at_offset(obj,p) for p in off};values.discard(None)
            return next(iter(values)) if len(values)==1 else None
        return self.at_offset(obj,off) if off is not None else None

    def token(self,obj):
        r=self.r;front=r.child(obj,'FrontDecal',True);back=r.child(obj,'BackDecal',True)
        if not front:return {}
        # Match both sides when present. Reused instance addresses are re-read.
        a=self.image(front);b=self.image(back) if back else a
        if not a or a!=b:return {}
        prior=self.token_cache.get(obj);now=time.monotonic()
        if not prior or prior[0]!=a:self.token_cache[obj]=(a,now)
        if len(self.token_cache)>3500:self.token_cache={k:v for k,v in self.token_cache.items() if now-v[1]<180}
        return {'asset_id':a,'type':self.names.get(a,'Unknown'),'seen_age':round(now-self.token_cache[obj][1],1)}

    def buffs(self):
        self.prepare();r=self.r;result={}
        for grid in [o for o in r.tree.children(r.sg) if r.tree.name(o)=='TileGrid']:
            for tile in r.tree.children(grid):
                icon=r.path(tile,'BG','Icon',optional=True)
                if not icon or not r.visible(icon):continue
                identity=self.image(icon);name=self.names.get(identity)
                if not name:continue
                label=r.path(tile,'BG','Text',optional=True)
                result[name]={'text':r.text(label).strip() if label else '', 'observed_at':time.time()}
        return {'verified':bool(self.offsets.get('ImageButton')),'values':result}


class AdvancedReader:
    def __init__(self,r):self.r=r;self.assets=AssetCatalog(r)

    def balloons(self,hive):
        r=self.r;root=r.path(r.ws,'Balloons','HiveBalloons',optional=True)
        if root is None:return {'verified':False,'rows':[],'pollen':None}
        rows=[];unreadable=False
        for obj in r.tree.children(root):
            part=r.child(obj,'BalloonRoot',True)
            if not part:continue
            pos=r.part(part)['position']
            # Hive balloons may have no owner value. Require a unique closest
            # actual hive pad and a small horizontal offset, never folder order.
            parent=r.child(r.ws,'Honeycombs');pads=[]
            for h in r.tree.children(parent):
                if r.tree.name(h)==hive['name']:continue
                pads.append(r.hive_platform(h)['position'])
            distance=flat(pos,hive['position'])
            if distance>22 or any(flat(pos,p)<=distance+2 for p in pads):continue
            label=r.path(obj,'BalloonBody','GuiAttach','Gui','Bar','TextLabel',optional=True)
            if not label:unreadable=True;continue
            try:value=amount(r.text(label))
            except ValueError:unreadable=True;continue
            rows.append({'id':obj,'pollen':value,'position':pos})
        return {'verified':not unreadable,'rows':rows,'pollen':sum(x['pollen'] for x in rows) if not unreadable else None}

    def toys(self):
        r=self.r;root=r.child(r.ws,'Toys',True);result={}
        if not root:return result
        for name in TOYS:
            obj=r.child(root,name,True)
            if not obj:continue
            pad=r.child(obj,'Platform',True)
            if not pad or r.tree.class_name(pad) not in PARTS:continue
            circle=r.child(pad,'Circle',True)
            part=r.part(circle) if circle and r.tree.class_name(circle) in PARTS else r.part(pad)
            p=part['position'];top=p[1]+sum(abs(part['rotation'][3+i])*part['size'][i]/2 for i in range(3))
            result[name]={'id':obj,'position':(p[0],top+3,p[2]),
                          'cost_type':named_value(r,obj,('CostType',)), 'cost_amount':named_value(r,obj,('CostAmount',)),
                          'cooldown':named_value(r,obj,('Cooldown',)), 'busy':boolean(r,r.child(obj,'Busy',True))}
        return result

    def planters(self,fields):
        r=self.r;root=r.child(r.ws,'Planters',True)
        if root is None:return {'verified':False,'rows':[]}
        account=r.tree.name(r.player());rows=[];unbound=[]
        from bss_gathering import contains
        for obj in r.tree.children(root):
            owner=named_value(r,obj,('PlayerName','OwnerName','Owner'))
            if owner not in (None,account):continue
            typ=named_value(r,obj,('PlanterType','Type')) or r.tree.name(obj)
            # Current game represents a planting by a PlanterBulb mesh and a
            # separate decorative pot model. Only the bulb is a growth record.
            if owner is None and r.tree.name(obj)!='PlanterBulb':continue
            pot=obj if r.tree.class_name(obj) in PARTS else r.child(obj,'PotSoil',True) or r.child(obj,'Root',True)
            if not pot or r.tree.class_name(pot) not in PARTS:
                pot=next((o for o,_ in r.walk(obj,3,120) if r.tree.class_name(o) in PARTS),None)
            if not pot:continue
            pos=r.part(pot)['position'];field=next((f for f,v in fields.items() if contains(v,pos,margin=0,height=30)),None)
            labels=text_labels(r,obj,5,220);growth=None
            raw_growth=named_value(r,obj,('GrowthPercent',))
            if isinstance(raw_growth,(int,float)) and 0<=raw_growth<=1:growth=raw_growth*100
            for text in labels:
                match=re.search(r'(?<!\d)(100|\d{1,2})(?:\.(\d+))?\s*%',text)
                if match and growth is None:growth=float(match[1]+('.'+match[2] if match[2] else ''))
                if 'Planter' in text:typ=text.split('(')[0].strip()
            entry={'id':obj,'type':str(typ),'field':field,'position':pos,'growth':growth,'labels':labels}
            (rows if owner==account else unbound).append(entry)
        return {'verified':True,'rows':rows,'unbound':unbound}

    def sprouts(self,fields):
        r=self.r;root=r.child(r.ws,'Sprouts',True);rows=[]
        if root is None:return rows
        from bss_gathering import contains
        for obj in r.tree.children(root):
            part=obj if r.tree.class_name(obj) in PARTS else next((o for o,_ in r.walk(obj,2,60) if r.tree.class_name(o) in PARTS),None)
            if not part:continue
            pos=r.part(part)['position'];field=next((f for f,v in fields.items() if contains(v,pos,margin=0,height=35)),None)
            if field and field!='Ant Field':rows.append({'id':obj,'field':field,'position':pos,'labels':text_labels(r,obj,4,120)})
        return rows

    def ant(self):
        r=self.r;root=r.path(r.ws,'Toys','Ant Challenge',optional=True)
        if not root:return {'verified':False}
        labels=[]
        for name in ('TimeBoard','ScoreBoard','HoneyBoard','RoundBoard'):
            board=r.child(root,name,True)
            labels.extend(text_labels(r,board,3,45))
        obstacles=[];folder=r.child(root,'Obstacles',True)
        if folder:
            for obj,_ in r.walk(folder,2,150):
                if r.tree.class_name(obj) not in PARTS:continue
                part=r.part(obj)
                if max(part['size'][0],part['size'][2])<3:continue
                primitive=r.proc.ptr(obj+r.off('BasePart','Primitive'))
                velocity=r.read(primitive+r.off('Primitive','AssemblyLinearVelocity'),'<3f')
                if not all(math.isfinite(x) for x in velocity):continue
                obstacles.append({'id':obj,'name':'Ant obstacle','position':part['position'],'velocity':velocity,
                                  'health':None,'radius':min(10,max(2,max(part['size'][0],part['size'][2])/2))})
        return {'verified':True,'busy':boolean(r,r.child(root,'Busy',True)),'labels':labels,'obstacles':obstacles}

    def snapshot(self,state):
        return {'observed_at':time.time(),'balloons':self.balloons(state['hive']),
                'toys':self.toys(),'planters':self.planters(state['fields']),
                'sprouts':self.sprouts(state['fields']),'buffs':self.assets.buffs(),'ant':self.ant()}
