"""Activate only the user's requested field comparison after 35 actual bees."""
import json
from kl_atomic import write_text


def apply_routes(settings,state,path):
    if not settings.get('compare_35_fields_enabled') or settings.get('compare_35_fields_applied') or state.get('hive',{}).get('bees',0)<35:return False
    updates={'Red':['Rose Field','Pepper Patch'],'White':['Pumpkin Patch','Coconut Field']}
    def change(cfg):
        cfg.setdefault('color_field_candidates',{}).update(updates)
        cfg['excluded_fields']=[f for f in cfg.get('excluded_fields',[]) if f not in ('Coconut Field','Pepper Patch')]
        cfg['color_routing_mode']='adaptive';cfg['compare_35_fields_applied']=True
        cfg.setdefault('minimum_bees',{}).update({'Coconut Field':35,'Pepper Patch':35})
    cfg=json.loads(path.read_text(encoding='utf-8'));change(cfg);write_text(path,json.dumps(cfg,ensure_ascii=False,indent=2)+'\n')
    change(settings);return True
