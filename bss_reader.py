"""Bee Swarm read-only observations; no remote invocation or process writes."""
import json
import math
import re
from pathlib import Path
import struct
import time

import kl_coordinates as coord
from bss_progression import Quest, amount, parse_task, shop_commit_action
from bss_gathering import contains
from bss_flowers import bloom_samples
from bss_mondo import inventory_rows
from bss_compat import text_offset

PARTS = {'Part', 'MeshPart', 'UnionOperation', 'WedgePart', 'CornerWedgePart', 'TrussPart'}
GUI = {'Frame', 'ScrollingFrame', 'TextLabel', 'TextButton', 'TextBox', 'ImageLabel', 'ImageButton', 'ViewportFrame', 'CanvasGroup'}


class ObservationError(RuntimeError):
    pass


class TransientObservation(ObservationError):
    def __init__(self,message,category='read'):
        super().__init__(message);self.category=category


class Respawning(ObservationError):
    pass


class Reader:
    supports_continuous_motion = True

    def __init__(self, pid):
        self.pid = pid
        self.proc = coord.Process(pid, writable=False)
        try:
            self.tree = coord.Character(self.proc)
            self.extra = coord.load_build_offsets(self.tree.build, leveling=True)
            self.base = self.proc.base()
            self.roots = {self.tree.class_name(x): x for x in self.tree.children(self.tree.model)}
            self.ws = self.roots['Workspace']
            self.assert_place()
            self.world = None
            self.last_state = None
        except Exception:
            self.proc.__exit__(None, None, None)
            raise

    def close(self):
        self.proc.__exit__(None, None, None)

    def disconnection(self):
        core=self.roots.get('CoreGui')
        if not core:return None
        prompt=self.path(core,'RobloxPromptGui','promptOverlay','ErrorPrompt',optional=True)
        if not prompt:return None
        obj=prompt
        for _ in range(20):
            if obj==core:break
            if self.tree.class_name(obj) in GUI and self.proc.read(obj+self.off('GuiObject','Visible'),1)[0]!=1:
                return None
            obj=self.proc.ptr(obj+self.off('Instance','Parent'))
            if not obj:return None
        else:return None
        labels=[self.text(x) for x,_ in self.walk(prompt,6,200)
                if self.tree.class_name(x) in ('TextLabel','TextButton')]
        text=' '.join(labels).strip()
        return text or '연결 오류 창 · 오류 내용을 확인하지 못했습니다.'

    def off(self, group, key):
        if key in self.extra.get(group, {}):
            return self.extra[group][key]
        return self.tree.off(group, key)

    def assert_place(self):
        fake = self.proc.ptr(self.base + self.off('FakeDataModel', 'Pointer'))
        if self.proc.ptr(fake + self.off('FakeDataModel', 'RealDataModel')) != self.tree.model:
            raise ObservationError('게임 세션이 바뀌어 다시 연결해야 합니다.')
        place = self.read(self.tree.model + self.off('DataModel', 'PlaceId'), '<q')[0]
        if place != 1537690962:
            raise ObservationError('Bee Swarm Simulator가 아니어서 입력을 중지합니다.')

    def read(self, address, fmt):
        return struct.unpack(fmt, self.proc.read(address, struct.calcsize(fmt)))

    def child(self, obj, name, optional=False):
        found = next((x for x in self.tree.children(obj) if self.tree.name(x) == name), None)
        if found is None and not optional:
            raise ObservationError(f'{name} 항목을 읽지 못했습니다.')
        return found

    def path(self, obj, *names, optional=False):
        for name in names:
            obj = self.child(obj, name, optional)
            if obj is None:
                return None
        return obj

    def walk(self, root, depth=10, limit=7000):
        stack = [(root, '', 0)]
        count = 0
        while stack:
            obj, path, level = stack.pop()
            count += 1
            if count > limit:
                raise ObservationError('화면 트리가 예상보다 커서 안전하게 중지했습니다.')
            yield obj, path
            if level < depth:
                stack.extend((x, path + '/' + self.tree.name(x), level + 1) for x in self.tree.children(obj))

    def text(self, obj):
        kind = self.tree.class_name(obj)
        try:
            offset=text_offset(self.tree.build,kind,
                               self.off('TextLabel','ContentText') if kind=='TextLabel' else None)
        except (OSError,ValueError,TypeError,AttributeError) as exc:
            raise ObservationError(str(exc)) from exc
        address = obj + offset
        head = self.proc.read(address, 32)
        length, capacity = struct.unpack_from('<QQ', head, 16)
        if length > capacity or length > 8192 or capacity > 65536:
            raise TransientObservation('UI 문자열 크기를 검증하지 못했습니다.')
        raw = head[:length] if capacity < 16 else self.proc.read(struct.unpack_from('<Q', head)[0], length)
        try:return raw.decode('utf-8')
        except UnicodeDecodeError as exc:raise TransientObservation('UI 문자열이 갱신 중이라 다시 읽습니다.') from exc

    def value(self, obj):
        kind = self.tree.class_name(obj)
        address = obj + self.off('IntValue', 'Value')
        if kind == 'StringValue':
            return self.proc.string(address)
        if kind == 'NumberValue':
            value = self.read(address, '<d')[0]
            if not math.isfinite(value):
                raise ObservationError('유효하지 않은 수량입니다.')
            return value
        if kind == 'IntValue':
            return self.read(address, '<q')[0]
        raise ObservationError('지원하지 않는 값 형식입니다: ' + kind)

    def rect(self, obj):
        values = self.read(obj + self.off('GuiBase2D', 'AbsolutePosition'), '<2f') + self.read(obj + self.off('GuiBase2D', 'AbsoluteSize'), '<2f')
        if not all(math.isfinite(x) and abs(x) < 50000 for x in values):
            raise ObservationError('화면 좌표를 검증하지 못했습니다.')
        return values

    def visible(self, obj):
        # Test every ancestor: a hidden parent leaves stale child rectangles.
        for _ in range(30):
            kind = self.tree.class_name(obj)
            if kind == 'PlayerGui':
                return True
            if kind in GUI:
                flag = self.proc.read(obj + self.off('GuiObject', 'Visible'), 1)[0]
                if flag != 1:
                    return False
            obj = self.proc.ptr(obj + self.off('Instance', 'Parent'))
            if not obj:
                return False
        return False

    def button(self, *path):
        obj = self._inventory_slot_object(path[1]) if len(path)==2 and path[0]=='InventoryItem' else self.path(self.sg, *path, optional=True)
        if not obj or not self.visible(obj):
            return None
        x, y, w, h = self.rect(obj)
        vw, vh = self.camera()['viewport']
        if w <= 2 or h <= 2 or not (0 <= x + w/2 < vw and 0 <= y + h/2 < vh):
            return None
        return {'path': list(path), 'point': [x + w/2, y + h/2], 'viewport': [vw, vh], 'rect':[x,y,w,h]}

    def label(self, *path):
        obj = self.path(self.sg, *path, optional=True)
        return self.text(obj) if obj else ''

    def part(self, obj):
        if self.tree.class_name(obj) not in PARTS:
            raise ObservationError('물체 형식이 맞지 않습니다.')
        primitive = self.proc.ptr(obj + self.off('BasePart', 'Primitive'))
        pos = self.read(primitive + self.off('Primitive', 'Position'), '<3f')
        size = self.read(primitive + self.off('Primitive', 'Size'), '<3f')
        rotation = self.read(primitive + self.off('Primitive', 'Rotation'), '<9f')
        coord.validate_xyz(pos)
        if not all(math.isfinite(x) for x in (*size, *rotation)) or min(size) <= 0:
            raise ObservationError('물체 크기를 확인할 수 없습니다.')
        return {'position': pos, 'size': size, 'rotation': rotation, 'address': obj}

    def camera(self):
        cam = self.proc.ptr(self.ws + self.off('Workspace', 'CurrentCamera'))
        result = {'rotation': self.read(cam + self.off('Camera', 'Rotation'), '<9f'),
                  'viewport': self.read(cam + self.off('Camera', 'ViewportSize'), '<2f')}
        if not all(math.isfinite(v) for v in (*result['rotation'], *result['viewport'])):
            raise TransientObservation('카메라 상태를 읽지 못했습니다.')
        if min(result['viewport'])<100:
            raise TransientObservation('게임 화면 크기 변경/모니터 전환 대기','display')
        return result

    def walking_observation(self):
        """Fast walking feedback; no quest/inventory/token tree traversal."""
        health=self.health()
        if health<=0:return {'health':health,'blocked':False}
        root,position=self.tree.resolve()
        blocked=any(self.visible(self.child(self.sg,name)) for name in ('NPC','Shop'))
        return dict(root=root,position=position,health=health,blocked=blocked,camera=self.camera())

    def walking_tokens(self,tokens):
        """Refresh a small observed candidate set, without rescanning the world."""
        folder=self.child(self.ws,'Collectibles');result=[]
        live=set(self.tree.children(folder))
        for token in tokens[:24]:
            if token['id'] not in live:continue
            try:
                obj=token['id']
                if self.proc.ptr(obj+self.off('Instance','Parent'))!=folder:continue
                primitive=self.proc.ptr(obj+self.off('BasePart','Primitive'))
                position=self.read(primitive+self.off('Primitive','Position'),'<3f')
                coord.validate_xyz(position)
                result.append(dict(token,position=position))
            except coord.MemoryReadError:
                # Confirm destruction before treating a failed read as removal.
                # A process/read failure for a still-live object is not hidden.
                if token['id'] not in set(self.tree.children(folder)):continue
                raise
            except coord.CoordinateError:continue  # A collected object may disappear.
        return result

    def walking_monsters(self,monsters):
        """Refresh only previously observed nearby roots; no world traversal."""
        result=[]
        for monster in monsters[:32]:
            obj=monster['id']
            parent=self.proc.ptr(obj+self.off('Instance','Parent'))
            if not parent:continue
            human=next((x for x in self.tree.children(parent) if self.tree.class_name(x)=='Humanoid'),None)
            health=self.read(human+self.off('Humanoid','Health'),'<f')[0] if human else None
            if health is not None:
                if not math.isfinite(health):raise TransientObservation('몬스터 체력 읽기 실패')
                if health<=0:continue
            part=self.part(obj)
            primitive=self.proc.ptr(obj+self.off('BasePart','Primitive'))
            velocity=self.read(primitive+self.off('Primitive','AssemblyLinearVelocity'),'<3f')
            if not all(math.isfinite(v) for v in velocity):raise TransientObservation('몬스터 이동 읽기 실패')
            result.append(dict(monster,position=part['position'],velocity=velocity,health=health))
        return result

    def item_camera(self):
        cam=self.proc.ptr(self.ws+self.off('Workspace','CurrentCamera'))
        view=dict(self.camera(),position=self.read(cam+self.off('Camera','Position'),'<3f'),
                  fov=self.read(cam+self.off('Camera','FieldOfView'),'<f')[0])
        if not all(math.isfinite(v) for v in (*view['position'],view['fov'])):raise ObservationError('카메라 투영값 미확인')
        return view

    def hotbar_slot(self,key):
        root=self.child(self.sg,'PlayerActivesGui',True)
        if not root or key not in range(1,8):return None
        slots=[o for o in self.tree.children(root) if self.tree.name(o)=='ProtoSlot' and self.visible(o)]
        if len(slots)!=7:return None
        slots.sort(key=lambda o:self.rect(o)[0])
        result=None
        for i,slot in enumerate(slots,1):
            stage=self.path(slot,'ProtoTile','Stage',optional=True)
            label=self.child(stage,'TextHotkey',True) if stage else None
            if label and self.text(label).strip()!=f'[{i}]':return None
            x,y,w,h=self.rect(slot);vw,vh=self.camera()['viewport']
            if w<=2 or h<=2 or not (0<x+w/2<vw and 0<y+h/2<vh):return None
            if i==key:result={'point':(x+w/2,y+h/2),'viewport':(vw,vh),'occupied':bool(stage)}
        return result

    def sprinklers(self):
        root=self.child(self.ws,'Gadgets',True)
        if not root:return []
        result=[]
        for obj in self.tree.children(root):
            name=self.tree.name(obj)
            if 'sprinkler' not in name.casefold() and not any(x in name.casefold() for x in ('soaker','gusher','drencher','saturator')):continue
            part=next((p for p,_ in self.walk(obj,3,100) if self.tree.class_name(p) in PARTS),None)
            if part:result.append({'id':obj,'name':name,'position':self.part(part)['position']})
        return result

    def hive_cells(self):
        hive=self.child(self.child(self.ws,'Honeycombs'),self.own_hive(self.tree.name(self.player()))['name'])
        result=[]
        for obj in self.tree.children(self.child(hive,'Cells')):
            value=lambda n:self.value(self.child(obj,n))
            locked=self.child(obj,'CellLocked')
            if self.tree.class_name(locked)!='BoolValue':raise ObservationError('벌집 칸 잠금 표시 미확인')
            flag=self.proc.read(locked+self.off('IntValue','Value'),1)[0]
            if flag not in (0,1):raise ObservationError('벌집 칸 잠금 값 미확인')
            part=self.child(obj,'Cell',True)
            if not part and not flag:
                part=self.child(obj,'Backplate',True)
            result.append({'key':self.tree.name(obj),'id':value('CellID'),'x':value('CellX'),'y':value('CellY'),
                           'type':value('CellType'),'locked':bool(flag),'gifted':self.child(obj,'GiftedCell',True) is not None,
                           'position':self.part(part)['position'] if part else None})
        if len(result)!=50 or len({c['key'] for c in result})!=50:raise ObservationError('내 벌집 50칸 목록 검증 실패')
        return sorted(result,key=lambda c:c['id'])

    def inventory_slot(self,item):
        slot=self._inventory_slot_object(item)
        if not slot:return None
        path=('InventoryItem',item)
        return {'path':list(path),'rect':self.rect(slot),'button':self.button(*path)}

    def _inventory_slot_object(self,item):
        root=self.path(self.sg,'Menus','Children','Eggs','Content','EggRows',optional=True)
        if not root:return None
        for obj in self.tree.children(root):
            label=self.child(obj,'TypeName',True)
            if label and self.text(label).strip()==item:
                return self.child(obj,'EggSlot',True)
        return None

    def item_prompt(self):
        """Only active, on-screen yes/no popups; never NPC/shop payment controls."""
        roots=('QuestionBox','PopupStack','MiscPopUpFrame','UnderPopUpFrame','BeePopUp')
        for name in roots:
            root=self.child(self.sg,name,True)
            if not root:continue
            buttons={};texts=[];quantities=[]
            for obj,rel in self.walk(root,7,2500):
                kind=self.tree.class_name(obj);path=[name]+rel.strip('/').split('/') if rel else [name]
                if kind in ('TextLabel','TextButton','TextBox') and self.visible(obj):
                    x,y,w,h=self.rect(obj);vw,vh=self.camera()['viewport']
                    if not (w>0 and h>0 and 0<=x+w/2<vw and 0<=y+h/2<vh):continue
                    text=self.text(obj).strip()
                    if text:texts.append(text)
                    if kind=='TextBox':quantities.append(text)
                if kind not in ('TextButton','ImageButton'):continue
                button=self.button(*path)
                if not button:continue
                label=self.text(obj).strip().casefold() if kind=='TextButton' else ''
                node=self.tree.name(obj).casefold()
                if node in ('yes','yesbutton') or label in ('yes','예'):buttons['yes']=button
                if node in ('no','nobutton') or label in ('no','아니오'):buttons['no']=button
            if buttons.get('yes') and buttons.get('no'):
                return dict(buttons,text=' '.join(texts),quantities=quantities)
        return None

    def item_continue(self):
        for name,path in [('BeePopUp',('CloseButton',)),('MessageBox',('Box','YesButton'))]:
            root=self.child(self.sg,name,True)
            if root and self.visible(root):
                button=self.button(name,*path)
                if button:return button
        for name in ('BeePopUp','PopupStack','MiscPopUpFrame'):
            root=self.child(self.sg,name,True)
            if not root:continue
            for obj,rel in self.walk(root,5,1000):
                if self.tree.class_name(obj)!='TextButton' or not self.visible(obj):continue
                text=self.text(obj).strip().casefold()
                if text in ('continue','ok','okay','close','계속','닫기'):
                    button=self.button(name,*rel.strip('/').split('/'))
                    if button:return button
        return None

    def item_quantity(self):
        root=self.child(self.sg,'QuantityBox',True)
        if not root or not self.visible(root):return None
        button=self.button('QuantityBox','Box','NumberBox')
        if not button:return None
        return {'text':self.label('QuantityBox','Box','TextBox'),'value':self.label('QuantityBox','Box','NumberBox'),
                'input':button,'confirm':self.button('QuantityBox','Box','ButtonSelection'),
                'cancel':self.button('QuantityBox','Box','CancelButton')}

    def fixed_purchase_amount(self,shop,aliases):
        root=self.path(self.ws,'Shops',shop,'Items',optional=True)
        if not root:return None
        matches=[]
        for obj in self.tree.children(root):
            kind=self.child(obj,'ItemType',True)
            if kind and self.value(kind) in aliases:matches.append(obj)
        if len(matches)!=1:return None
        amount=self.child(matches[0],'ItemAmount',True)
        return self.value(amount) if amount else None

    def player(self):
        return self.proc.ptr(self.roots['Players'] + self.off('Player', 'LocalPlayer'))

    def health(self):
        character = self.proc.ptr(self.player() + self.off('Player', 'ModelInstance'))
        if not character:
            return 0
        human = next((x for x in self.tree.children(character) if self.tree.class_name(x) == 'Humanoid'), None)
        if not human:
            return 0
        health = self.read(human + self.off('Humanoid', 'Health'), '<f')[0]
        if not math.isfinite(health) or health < 0:
            raise ObservationError('캐릭터 체력을 확인하지 못했습니다.')
        return health

    def max_health(self):
        character = self.proc.ptr(self.player()+self.off('Player', 'ModelInstance'))
        human = self.tree.child_class(character, 'Humanoid')
        value = self.read(human+self.off('Humanoid', 'MaxHealth'), '<f')[0]
        if not math.isfinite(value) or value <= 0:
            raise ObservationError('최대 체력을 확인하지 못했습니다.')
        return value

    def monsters(self):
        try:
            return self._scan_monsters()
        except coord.MemoryReadError:
            # Keep WinError/access/partial-read classification and its existing budget.
            raise
        except coord.CoordinateError as exc:
            if type(exc) is not coord.CoordinateError or str(exc)!='유효하지 않은 메모리 주소 또는 크기입니다.':
                raise
            # Live instances can be destroyed between children() and class_name().
            # Discard the entire observation; never publish an empty threat list
            # or reuse the addresses from the failed scan.
            self.mondo_observation=None;self.dead_monster_ids=[]
            self.assert_place()
            raise TransientObservation('몬스터 목록 갱신 중 주소가 사라졌습니다. 새 목록을 다시 읽습니다.','read') from exc

    def _scan_monsters(self):
        result, seen = [], set()
        self.mondo_observation = None
        self.dead_monster_ids=[]
        for folder_name in ('Monsters', 'FEMonsters'):
            folder = self.child(self.ws, folder_name, True)
            if not folder:
                continue
            # Templates inspected in ReplicatedStorage are NOT live threats.
            for obj, path in self.walk(folder, 3, 8000):
                if self.tree.class_name(obj) != 'Model':
                    continue
                root = self.child(obj, 'HumanoidRootPart', True)
                if not root or root in seen:
                    continue
                human = next((x for x in self.tree.children(obj) if self.tree.class_name(x) == 'Humanoid'), None)
                health = self.read(human+self.off('Humanoid', 'Health'), '<f')[0] if human else None
                if health is not None and not math.isfinite(health):
                    raise ObservationError('몬스터 체력을 확인하지 못했습니다.')
                if 'mondo chick' in self.tree.name(obj).casefold():
                    self.mondo_observation = {'id': root, 'alive': health is None or health > 0}
                if health is not None and health <= 0:
                    self.dead_monster_ids.append(root)
                    continue
                part = self.part(root)
                primitive = self.proc.ptr(root+self.off('BasePart', 'Primitive'))
                velocity = self.read(primitive+self.off('Primitive', 'AssemblyLinearVelocity'), '<3f')
                if not all(math.isfinite(v) for v in velocity):
                    raise ObservationError('몬스터 이동 속도를 확인하지 못했습니다.')
                seen.add(root)
                result.append({'id': root, 'name': self.tree.name(obj), 'position': part['position'],
                               'velocity': velocity, 'health': health,
                               'radius': min(10, max(2, max(part['size'][0], part['size'][2])/2))})
        return result

    def own_hive(self, name):
        root = self.child(self.ws, 'Honeycombs')
        for hive in self.tree.children(root):
            display = self.child(hive, 'Display', True)
            if not display:
                continue
            labels = [self.text(x) for x, _ in self.walk(display, 4, 100) if self.tree.class_name(x) == 'TextLabel']
            if name not in labels:
                continue
            return self.hive_platform(hive)
        raise ObservationError('배정된 내 벌집을 찾지 못했습니다. 먼저 벌집을 선택하세요.')

    def hive_platform(self,hive):
        # Only a real platform Model can provide a destination.
        ref = self.child(hive, 'Platform')
        platform = self.proc.ptr(ref + self.off('IntValue', 'Value'))
        if self.tree.class_name(platform) != 'Model':
            raise ObservationError('내 벌집 발판을 검증하지 못했습니다.')
        parts = [self.part(x) for x, _ in self.walk(platform, 2, 60) if self.tree.class_name(x) in PARTS]
        if not parts:
            raise ObservationError('내 벌집 발판이 없습니다.')
        circle = self.child(platform, 'Circle', True)
        pad = self.part(circle) if circle else max(parts, key=lambda x: x['size'][0] * x['size'][2])
        cells = self.child(hive, 'Cells')
        bees = sum(self.child(cell, 'Faceplate', True) is not None for cell in self.tree.children(cells))
        pos = pad['position']
        top = pos[1] + sum(abs(pad['rotation'][3+i])*pad['size'][i]/2 for i in range(3))
        return {'name': self.tree.name(hive), 'position': (pos[0], top+3, pos[2]), 'bees': bees}

    def vacant_hives(self):
        result=[]
        for hive in self.tree.children(self.child(self.ws,'Honeycombs')):
            info=self.hive_platform(hive)
            if info['bees']==0:result.append(info)
        return result[:6]

    def activation_text(self):
        self.sg=self.path(self.player(),'PlayerGui','ScreenGui')
        obj=self.child(self.sg,'ActivateButton')
        if not self.visible(obj):return ''
        return ' '.join(self.text(x) for x,_ in self.walk(obj,2,30)
                        if self.tree.class_name(x)=='TextLabel' and self.visible(x))

    def wealth_clock(self):
        root=self.path(self.ws,'Toys','Wealth Clock',optional=True)
        if not root:return None
        platform=self.child(root,'Platform',True)
        cooldown=self.child(root,'Cooldown',True)
        if not platform or not cooldown:return None
        pad=self.part(platform);seconds=self.value(cooldown)
        if not 0<seconds<=86400:raise ObservationError('Wealth Clock 대기시간 범위가 맞지 않습니다.')
        ref=self.child(self.player(),'ActivatableTarget',True)
        target=self.proc.ptr(ref+self.off('IntValue','Value')) if ref else 0
        had_target=bool(target)
        matches=False
        for _ in range(6):
            if not target:break
            if target==root:matches=True;break
            target=self.proc.ptr(target+self.off('Instance','Parent'))
        top=pad['position'][1]+sum(abs(pad['rotation'][3+i])*pad['size'][i]/2 for i in range(3))
        activation=self.activation_text()
        # This toy uses its on-screen E prompt even when ActivatableTarget is
        # nil. Require the exact prompt AND observed proximity to its platform.
        binding='object' if matches else 'unverified'
        if not matches and not had_target and re.search(r'wealth\s*clock',activation,re.I):
            own=self.tree.resolve()[1];p=pad['position']
            if math.hypot(own[0]-p[0],own[2]-p[2])<=6 and abs(own[1]-(top+3))<=6:
                matches=True;binding='prompt_and_platform'
        return {'position':(pad['position'][0],top+3,pad['position'][2]),'cooldown':seconds,
                'target_matches':matches,'target_binding':binding,'activation':activation}

    def read_world(self):
        fields = {}
        for obj in self.tree.children(self.child(self.ws, 'FlowerZones')):
            data = self.part(obj)
            pos = data['position']
            if not (-650 <= pos[0] <= 700 and -10 <= pos[1] <= 250 and -650 <= pos[2] <= 700):
                continue  # Hub/retro/brick challenge maps use separate rules.
            data['colors'] = {color: self.value(value) if (value := self.child(obj, color, True)) else 0
                              for color in ('Red', 'Blue', 'White')}
            fields[self.tree.name(obj)] = data
        npcs = {}
        for obj in self.tree.children(self.child(self.ws, 'NPCs')):
            platform = self.child(obj, 'Platform', True)
            if platform:
                npcs[self.tree.name(obj)] = self.part(platform)['position']
        shops, shop_entries = {},{}
        for obj in self.tree.children(self.child(self.ws, 'Shops')):
            items = self.child(obj, 'Items', True)
            if not items:
                continue
            rows = []
            for item in self.tree.children(items):
                item_type = self.child(item, 'ItemType', True)
                if item_type:
                    rows.append({'name': self.value(item_type), 'position': self.part(item)['position']})
            shops[self.tree.name(obj)] = rows
            floor = self.child(obj,'FloorPart',True)
            if not floor:
                reference=self.child(obj,'Floor',True)
                if reference and self.tree.class_name(reference)=='ObjectValue':
                    candidate=self.proc.ptr(reference+self.off('IntValue','Value'))
                    if candidate and self.tree.class_name(candidate) in PARTS:floor=candidate
            if not floor:
                floor=self.child(obj,'Terrain',True)
            if floor and self.tree.class_name(floor) in PARTS:
                data = self.part(floor)
                pos = data['position']
                top = pos[1]+sum(abs(data['rotation'][3+i])*data['size'][i]/2 for i in range(3))
                if -650<=pos[0]<=700 and -10<=top+3<=250 and -650<=pos[2]<=700:
                    shop_entries[self.tree.name(obj)] = (pos[0],top+3,pos[2])
        return {'fields': fields, 'npcs': npcs, 'shops': shops,'shop_entries':shop_entries}

    def collectibles_root(self):
        root = getattr(self,'_collectibles_root',None)
        try:
            if root and self.proc.ptr(root+self.off('Instance','Parent')) == self.ws and self.tree.name(root) == 'Collectibles':
                return root
        except coord.CoordinateError:
            pass
        self._collectibles_root = self.child(self.ws,'Collectibles')
        return self._collectibles_root

    def field_token(self, field, obj, root=None):
        root = root or self.collectibles_root()
        try:
            if self.proc.ptr(obj+self.off('Instance','Parent')) != root or self.tree.class_name(obj) not in PARTS:
                return None
            position = self.part(obj)['position']
            if not contains(field,position,margin=0,height=10):return None
            token={'id':obj,'position':position}
            if getattr(self,'token_enricher',None):token.update(self.token_enricher(obj))
            return token
        except coord.CoordinateError:
            return None

    def field_tokens(self, field):
        root = self.collectibles_root()
        objects = self.tree.children(root)
        if len(objects) > 3000:
            raise ObservationError('드롭 목록이 너무 커서 수집을 보류했습니다.')
        return [token for obj in objects if (token := self.field_token(field,obj,root))]

    def field_flowers(self, field):
        """Read current rendered tile heights; cache identity, never growth."""
        root = self.child(self.ws,'Flowers',True)
        if not root:return None
        if getattr(self,'_flower_root',None) != root:
            objects = self.tree.children(root)
            if len(objects)>25000:return None
            groups = {}
            for obj in objects:
                match = re.fullmatch(r'FP(\d+)-\d+-\d+',self.tree.name(obj))
                if match:groups.setdefault(match[1],[]).append(obj)
            self._flower_root,self._flower_groups = root,groups
            self._field_flower_ids,self._flower_tops = {},{}
        key = field['address']
        if key not in self._field_flower_ids:
            matches = []
            for objects in self._flower_groups.values():
                try:
                    # Use several cells to distinguish adjacent fields. Every
                    # resulting tile is still checked against the field below.
                    probes = [self.part(obj)['position'] for obj in objects[:3]]
                    if sum(contains(field,p,margin=-2,height=6) for p in probes)>=2:
                        matches.extend(objects)
                except (coord.CoordinateError,ObservationError):
                    continue
            self._field_flower_ids[key] = matches
        objects = self._field_flower_ids[key]
        parts = []
        errors = 0
        for obj in objects:
            try:
                if self.proc.ptr(obj+self.off('Instance','Parent')) != root:
                    errors += 1;continue
                part = self.part(obj)
                sx,sy,sz = part['size']
                if (contains(field,part['position'],margin=-2,height=6)
                        and abs(sx-4)<.1 and abs(sz-4)<.1 and .1<sy<=4):
                    parts.append(part)
            except (coord.CoordinateError,ObservationError):
                errors += 1
        if errors>max(3,len(objects)//10):
            self._field_flower_ids.pop(key,None)
            return None
        samples,top = bloom_samples(parts,self._flower_tops.get(key))
        if samples is not None:self._flower_tops[key] = top
        return samples

    def evasion_geometry(self, field):
        cache=getattr(self,'_evasion_ground',{})
        key=field['address']
        if key in cache:
            return cache[key]
        mask=self.tree.o.get('PrimitiveFlags',{}).get('CanCollide')
        if mask is None and self.tree.build=='version-2c6fd5e09aaf4cfa':
            mask=8 # Exact-build archived PrimitiveFlags.CanCollide.
        if mask is None:
            return []
        ground=self.path(self.ws,'Map','Ground',optional=True)
        objects=list(self.walk(ground,8,25000)) if ground else []
        objects.extend((x,'') for x in self.tree.children(self.ws) if self.tree.class_name(x)=='Part')
        result=[]
        for obj,_ in objects:
            if self.tree.class_name(obj)!='Part':
                continue
            part=self.part(obj);x,y,z=part['position'];sx,sy,sz=part['size'];rot=part['rotation']
            # Only axis-aligned boxes: mesh/wedge bounds do not prove a floor.
            if abs(rot[0]-1)>.001 or abs(rot[4]-1)>.001 or abs(rot[8]-1)>.001:
                continue
            if (abs(x-field['position'][0])>sx/2+field['size'][0]/2+15
                    or abs(z-field['position'][2])>sz/2+field['size'][2]/2+15
                    or y+sy/2<field['position'][1]-1.5 or y-sy/2>field['position'][1]+5):
                continue
            primitive=self.proc.ptr(obj+self.off('BasePart','Primitive'))
            if self.proc.read(primitive+self.off('Primitive','Flags'),1)[0]&mask:
                result.append(part)
        cache[key]=result;self._evasion_ground=cache
        return result

    def walking_obstacles(self,field):
        cache=getattr(self,'_walking_obstacles',{})
        key=field['address']
        if key in cache:return cache[key]
        mask=self.tree.o.get('PrimitiveFlags',{}).get('CanCollide')
        if mask is None and self.tree.build=='version-2c6fd5e09aaf4cfa':mask=8
        if mask is None:return None
        objects=[]
        for name in ('Map','FieldDecos','Decorations'):
            root=self.child(self.ws,name,True)
            if root:objects.extend(x for x,_ in self.walk(root,8,25000))
        objects.extend(self.tree.children(self.ws))
        result=[];floor=field['position'][1]
        for obj in dict.fromkeys(objects):
            if self.tree.class_name(obj) not in PARTS:continue
            part=self.part(obj);p=part['position'];s=part['size'];r=part['rotation']
            # Wedges/meshes may block movement. Their bounds are deliberately
            # conservative and are never accepted as walkable floor.
            size=tuple(sum(abs(r[axis*3+j])*s[j] for j in range(3)) for axis in range(3))
            if (abs(p[0]-field['position'][0])>size[0]/2+field['size'][0]/2+3
                    or abs(p[2]-field['position'][2])>size[2]/2+field['size'][2]/2+3
                    or p[1]+size[1]/2<=floor+1.5 or p[1]-size[1]/2>=floor+5):continue
            primitive=self.proc.ptr(obj+self.off('BasePart','Primitive'))
            if self.proc.read(primitive+self.off('Primitive','Flags'),1)[0]&mask:
                result.append(dict(part,size=size,bounds_only=self.tree.class_name(obj)!='Part'
                                   or any(abs(r[i]-v)>.001 for i,v in enumerate((1,0,0,0,1,0,0,0,1)))))
        cache[key]=result;self._walking_obstacles=cache
        return result

    def field_spawn_timers(self,field):
        root=self.child(self.ws,'MonsterSpawners',True)
        if not root:return []
        result=[]
        for obj in self.tree.children(root):
            if self.tree.class_name(obj) not in PARTS:continue
            part=self.part(obj)
            if not contains(field,part['position'],margin=-8,height=22):continue
            timer=self.path(obj,'TimerAttachment','TimerGui','TimerLabel',optional=True)
            if timer is None:
                timer=self.path(obj,'Attachment','TimerGui','TimerLabel',optional=True)
            label=self.text(timer) if timer else ''
            match=re.search(r'(\d+):(\d{2})(?::(\d{2}))?',label)
            if match:
                remaining=int(match[1])*60+int(match[2]) if not match[3] else int(match[1])*3600+int(match[2])*60+int(match[3])
            else:
                match=re.search(r'(\d+)\s*s\b',label)
                remaining=int(match[1]) if match else None
            kind=self.child(obj,'MonsterType',True)
            result.append({'name':self.tree.name(obj),'monster_type':self.value(kind) if kind else None,
                           'label':label,'remaining':remaining})
        return result

    def inventory_counts(self):
        content = self.path(self.sg,'Menus','Children','Eggs','Content',optional=True)
        if not content or not self.visible(content):
            return None
        rows = []
        egg_rows=self.child(content,'EggRows',True)
        if egg_rows:
            for row in self.tree.children(egg_rows):
                name=self.child(row,'TypeName',True)
                count=self.path(row,'EggSlot','Count',optional=True)
                if name and count:rows.append({'item':self.text(name),'count':self.text(count)})
            return inventory_rows(rows) or None
        for obj,path in self.walk(content,6,4000):
            if self.tree.class_name(obj) not in ('Frame','ImageButton','TextButton'):
                continue
            labels = [(self.tree.name(x).casefold(),self.text(x)) for x in self.tree.children(obj)
                      if self.tree.class_name(x) in ('TextLabel','TextButton')]
            names = [v for k,v in labels if k in ('name','itemname','typename','title','namelabel') and v]
            counts = [v for k,v in labels if any(word in k for word in ('count','amount','quantity')) and v]
            if len(counts) != 1:
                continue
            rows.append({'item':names[0] if len(names)==1 else self.tree.name(obj),'count':counts[0]})
        parsed = inventory_rows(rows)
        return parsed or None

    def commando_arena(self):
        from bss_commando import arena_from_parts
        zone=self.path(self.ws,'Territories','CommandoChickTerrain',optional=True)
        ground=self.path(self.ws,'Map','Ground','BrownBearCorner',optional=True)
        if not zone or not ground or self.tree.class_name(zone) not in PARTS:return None
        def aligned(obj):
            part=self.part(obj)
            if any(abs(abs(part['rotation'][i])-1)>.01 for i in (0,4,8)):return None
            return part
        territory=aligned(zone)
        if not territory:return None
        floors=[p for obj in self.tree.children(ground) if self.tree.class_name(obj) in PARTS and (p:=aligned(obj))]
        wall_folder=self.child(ground,'Commando Chick Walls',True)
        walls=[p for obj in self.tree.children(wall_folder) if self.tree.class_name(obj) in PARTS and (p:=aligned(obj))] if wall_folder else []
        if not walls:return None
        return arena_from_parts(territory,floors,walls)

    def blender(self):
        obj=self.child(self.sg,'Blender',True)
        if not obj or not self.visible(obj):return None
        path=('Blender','Box')
        def label(*tail):return self.label(*path,*tail)
        progress=self.path(obj,'Box','RecipeProgress')
        job=None
        if self.visible(progress):
            fraction=re.fullmatch(r'\s*(\d+)\s*/\s*(\d+)\s*',label('RecipeProgress','Item','AmountLabel'))
            name=re.fullmatch(r'Crafting (.+?)\.\.\.',label('RecipeProgress','ActionLabel').strip())
            if not fraction or not name:raise ObservationError('블렌더 제작 진행도를 읽지 못했습니다.')
            done,total=int(fraction[1]),int(fraction[2])
            if not 0<=done<=total or total>10000:raise ObservationError('블렌더 제작 수량 범위가 맞지 않습니다.')
            job={'item':name[1],'done':done,'total':total,'timer':label('RecipeProgress','ProgressBar','TimeLabel')}
        amounts=[]
        ingredients=self.path(obj,'Box','RecipeInfo','IngredientsFrame')
        for child in self.tree.children(ingredients):
            amount=self.child(child,'AmountLabel',True)
            if amount and self.visible(child):
                match=re.fullmatch(r'x([\d,]+)',self.text(amount).strip())
                if not match:raise ObservationError('블렌더 필요 재료 수량이 맞지 않습니다.')
                amounts.append(int(match[1].replace(',','')))
        quantity=self.path(obj,'Box','QuantitySelect')
        return {'name':label('RecipeInfo','RecipeName').strip(' -'),'ingredients':amounts,
                'quantity':label('QuantitySelect','QuantityLabel') if self.visible(quantity) else None,
                'progress':job}

    def shop_ingredient_counts(self):
        root=self.path(self.sg,'Shop','ItemIngredients',optional=True)
        if not root or not self.visible(root):return []
        result=[]
        for obj,_ in self.walk(root,4,200):
            if self.tree.class_name(obj) not in ('TextLabel','TextButton') or not self.visible(obj):continue
            match=re.fullmatch(r'[x×]?\s*([\d,]+)',self.text(obj).strip())
            if match:result.append(int(match[1].replace(',','')))
        return result

    def quest_listing(self):
        """Return no usable quests while a menu is closed or being rebuilt."""
        frame=self.path(self.sg,'Menus','Children','Quests','Content','Frame',optional=True)
        opened=bool(frame and self.visible(frame))
        pending={'open':opened,'ready':False,'quests':(),
                 'reason':'목록 갱신 중' if opened else '퀘스트 창 닫힘'}
        if not opened:
            self._empty_quest_frame=None
            return pending
        try:
            boxes=[b for b in self.tree.children(frame) if self.tree.name(b)=='QuestBox']
            if not boxes:
                now=time.monotonic()
                previous=getattr(self,'_empty_quest_frame',None)
                if not previous or previous[0]!=frame:
                    self._empty_quest_frame=(frame,now);return pending
                if now-previous[1]<.5:return pending
            else:self._empty_quest_frame=None
            quests=[];structures=[]
            for box in boxes:
                title_obj=self.path(box,'TitleBarBG','TitleBar',optional=True)
                if not title_obj:return pending
                title=self.text(title_obj).strip()
                bars=[t for t in self.tree.children(box) if self.tree.name(t)=='TaskBar']
                if not title or not bars:return pending
                tasks=[];descriptions=[]
                for bar in bars:
                    description=self.child(bar,'Description',True)
                    if not description:return pending
                    text=self.text(description).strip()
                    if not text:return pending
                    tasks.append(parse_task(text,self.world['fields']));descriptions.append(description)
                quests.append(Quest(title,tuple(tasks)))
                structures.append((box,title_obj,title,bars,descriptions))
            # Menu changes must never produce a half-old, half-new quest set.
            if self.path(self.sg,'Menus','Children','Quests','Content','Frame',optional=True)!=frame or not self.visible(frame):
                return dict(pending,open=False,reason='퀘스트 창 전환 중')
            if [b for b in self.tree.children(frame) if self.tree.name(b)=='QuestBox']!=boxes:return pending
            for box,title_obj,title,bars,descriptions in structures:
                if self.path(box,'TitleBarBG','TitleBar',optional=True)!=title_obj:return pending
                if self.text(title_obj).strip()!=title:return pending
                if [t for t in self.tree.children(box) if self.tree.name(t)=='TaskBar']!=bars:return pending
                if [self.child(bar,'Description',True) for bar in bars]!=descriptions:return pending
            return {'open':True,'ready':True,'quests':tuple(quests),'reason':'완성된 퀘스트 목록 확인'}
        except coord.MemoryReadError:
            raise
        except coord.CoordinateError as exc:
            raise TransientObservation('퀘스트 화면 교체 중 읽기 실패 · 새 화면에서 다시 확인합니다.','ui') from exc

    def snapshot(self):
        self.assert_place()
        player = self.player()
        name = self.tree.name(player)
        self.sg = self.path(player, 'PlayerGui', 'ScreenGui')
        health = self.health()
        if health <= 0:
            if self.last_state is None or self.last_state['account'] != name:
                raise Respawning('캐릭터 부활 대기')
            return dict(self.last_state, health=0, dialogue=None, shop=None, observed_at=time.time())
        if self.world is None:
            self.world = self.read_world()
        position = self.tree.resolve()[1]
        character = self.proc.ptr(player + self.off('Player', 'ModelInstance'))
        equipment = [self.tree.name(x) for x in self.tree.children(character) if self.tree.class_name(x) in ('Tool', 'Accessory')]
        pollen_text = self.label('MeterHUD', 'PollenMeter', 'Bar', 'TextLabel')
        values = pollen_text.split('/')
        if len(values) != 2:
            raise TransientObservation('꽃가루 계기판을 읽지 못했습니다.')
        pollen, capacity = map(amount, values)
        honey = amount(self.label('MeterHUD', 'HoneyMeter', 'Bar', 'TextLabel'))
        listing=self.quest_listing()
        quests=listing['quests']
        dialogue_obj = self.child(self.sg, 'NPC')
        dialogue = None
        if self.visible(dialogue_obj):
            dialogue = {'name': self.label('NPC', 'NameTag'), 'text': self.label('NPC', 'TextBox'),
                        'continue': self.button('NPC', 'ButtonOverlay'),
                        'yes': self.button('NPC', 'YesButton'), 'no': self.button('NPC', 'NoButton'),
                        'options': self.button('NPC', 'OptionFrame', 'Option1')}
        shop_obj = self.child(self.sg, 'Shop')
        shop = None
        if self.visible(shop_obj):
            ingredients = self.child(shop_obj, 'ItemIngredients', True)
            buy = self.button('Shop', 'Scroller', 'BuyButton')
            buy_obj = self.path(shop_obj, 'Scroller', 'BuyButton')
            buy_text = ' '.join(self.text(x) for x, _ in self.walk(buy_obj, 2, 50)
                                if self.tree.class_name(x) in ('TextButton', 'TextLabel') and self.visible(x))
            amount_bar=self.path(shop_obj,'Scroller','AmountBar',optional=True)
            shop = {'name': self.label('Shop', 'ItemInfo', 'ItemName'), 'cost': self.label('Shop', 'ItemInfo', 'ItemCost'),
                    'quantity':self.label('Shop','Scroller','AmountBar','AmountBox') if amount_bar and self.visible(amount_bar) else None,
                    'ingredients_visible': bool(ingredients and self.visible(ingredients)),
                    'can_buy': bool(buy and shop_commit_action(buy_text)),
                    'purchase_action':shop_commit_action(buy_text),'buy_text':buy_text,
                    'buy': buy, 'next': self.button('Shop', 'Scroller', 'RightButton')}
        act_obj = self.child(self.sg, 'ActivateButton')
        activation = ''
        if self.visible(act_obj):
            activation = ' '.join(self.text(x) for x, _ in self.walk(act_obj, 2, 30) if self.tree.class_name(x) == 'TextLabel' and self.visible(x))
        result = dict(account=name, observed_at=time.time(), build=self.tree.build, health=health,
                    max_health=self.max_health(), monsters=self.monsters(), mondo=self.mondo_observation,
                    dead_monster_ids=self.dead_monster_ids,
                    position=position, honey=honey, pollen=pollen, capacity=capacity, equipment=equipment,
                    hive=self.own_hive(name), quests=quests, quest_panel_ready=listing['ready'],
                    quest_panel_open=listing['open'],quest_read_state=listing['reason'],dialogue=dialogue,
                    shop=shop, activation=activation, blender=self.blender(),
                    alerts=sorted({q.giver for q in quests if q.done and q.giver}),
                    camera=self.camera(), **self.world)
        self.last_state = result
        return result


def serializable(state):
    from dataclasses import asdict, is_dataclass
    if is_dataclass(state):
        return asdict(state)
    if isinstance(state, dict):
        return {key: serializable(value) for key, value in state.items()}
    if isinstance(state, (list, tuple)):
        return [serializable(x) for x in state]
    return state


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('--pid', type=int)
    parser.add_argument('--output', type=Path, default=Path('artifacts/bss/latest.json'))
    args = parser.parse_args()
    reader = Reader(args.pid or coord.find_pid())
    try:
        state = reader.snapshot()
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(serializable(state), ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps({k: serializable(state[k]) for k in ('account', 'honey', 'pollen', 'capacity', 'hive', 'quests', 'alerts')}, ensure_ascii=False))
    finally:
        reader.close()
