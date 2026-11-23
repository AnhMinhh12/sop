"""Exercise TFF4058 entry counting and simultaneous button detection."""
import importlib
from pathlib import Path
import sys

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
config = yaml.safe_load(Path('projects/sop_monitoring/config/TFF4058.yaml').read_text(encoding='utf-8'))
engine_class = importlib.import_module('projects.sop_monitoring.core.engines.TFF4058_engine').ProductEngine
engine = engine_class.__new__(engine_class)
engine.zones, engine.config, engine.hit_count = config['zones'], config['config'], 0
engine._entry_armed = {'left': False, 'right': False}
engine._entry_since = {'left': None, 'right': None}
engine._outside_since = {'left': None, 'right': None}
engine._buttons_since = None

def hand(side, x, y):
    return {'label': side, 'centroid': [x, y], 'bbox': [x*640-1, y*480-1, x*640+1, y*480+1]}

step = config['steps'][1]
for i in range(4):
    t = 1.0 + i
    engine.last_hands = [hand('left', .3, .5)]
    engine._check_step_logic(step, t)
    engine._check_step_logic(step, t + .31)
    engine.last_hands = [hand('left', .6, .5)]
    engine._check_step_logic(step, t + .4)
    done = engine._check_step_logic(step, t + .56)
    assert done == (i == 3)
assert engine.hit_count == 4

step = config['steps'][2]
engine.last_hands = [hand('left', .15, .8)]
assert not engine._check_step_logic(step, 6.0)
engine.last_hands = [hand('right', .85, .8)]
assert not engine._check_step_logic(step, 6.3)
engine.last_hands = [hand('left', .15, .8), hand('right', .85, .8)]
assert not engine._check_step_logic(step, 6.4)
assert engine._check_step_logic(step, 6.7)
print('TFF4058 checks passed')
