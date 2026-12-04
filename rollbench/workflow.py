from fractions import Fraction

from . import absorb, contact, thermal
from .model import balance, fields, identifier, integer, require

RULE_VERSION = 1
SYSTEMS = {'step': ('contact', 'absorb', 'thermal'), 'contact': ('contact',),
           'absorb': ('absorb',), 'thermal': ('thermal',)}
SEED_FIELDS = {'contact': {'w': (0, 20), 'r': (0, 20)}, 'absorb': {'E': (0, 3)},
               'thermal': {'Tm': (20, 41), 'Td': (20, 41)}}
WORK_FIELDS = {'contact': {'N', 'load_source'}, 'absorb': {'A', 'S'},
               'thermal': {'T', 'B', 'cool'}}
BASE_EVENT = {'key', 'op', 'expected_version', 'expected_tick'}


def initial(seed):
    require(isinstance(seed, dict))
    mode = seed.get('mode')
    require(isinstance(mode, str) and mode in SYSTEMS)
    limits = {key: limit for system in SYSTEMS[mode] for key, limit in SEED_FIELDS[system].items()}
    fields(seed, {'id', 'kind', 'mode', 'rule_version'} | limits.keys())
    identifier(seed['id'])
    require(seed['kind'] == 'rail_wheel')
    require(type(seed['rule_version']) is int)
    require(seed['rule_version'] == RULE_VERSION, 'UNKNOWN_RULE_VERSION')
    for key, (low, high) in limits.items():
        integer(seed[key], low, high)
    bodies = {system: {key: seed[key] for key in SEED_FIELDS[system]} for system in SYSTEMS[mode]}
    if 'contact' in bodies:
        bodies['contact']['mode'] = 'IDLE'
    if 'absorb' in bodies:
        bodies['absorb'].update(work_ticks=0, absorbed=0, exported=0)
    return bodies


def validate_event(mode, event):
    require(isinstance(event, dict))
    op = event.get('op')
    systems = SYSTEMS[mode]
    if op == 'work':
        extra = set.union(*(WORK_FIELDS[system] for system in systems))
        extra |= {'contact': {'v', 'z'}, 'absorb': {'r'}, 'thermal': {'w'}, 'step': set()}[mode]
    elif op == 'hold':
        extra = ({'S'} if 'absorb' in systems else set()) | ({'cool'} if 'thermal' in systems else set())
    else:
        require(op == 'reset')
        extra = {'lock_generation'} | (WORK_FIELDS['contact'] if 'contact' in systems else set())
    fields(event, BASE_EVENT | extra)
    identifier(event['key'])
    for key in ('expected_version', 'expected_tick'):
        require(type(event[key]) is int and event[key] >= 0)
    for key in extra:
        value = event[key]
        if key == 'load_source':
            require(value in ('rig', 'tire'))
        elif key == 'cool':
            require(type(value) is bool)
        elif key == 'lock_generation':
            require(type(value) is int and value >= 0)
        else:
            integer(value, 0, {'v': 20, 'z': 20, 'r': 20, 'w': 20, 'N': 8, 'S': 8}.get(key, 4))


def total(bodies):
    return contact.energy(bodies['contact']) + bodies['absorb']['E'] + thermal.energy(bodies['thermal'])


def work(mode, bodies, event):
    if 'contact' in bodies:
        contact.admit(event['load_source'])
    c, a, h = (bodies.get(system) for system in ('contact', 'absorb', 'thermal'))
    drive = thermal.drive(h, c['w'] if c else Fraction(event['w']), event['T'], event['B']) if h else None
    load = absorb.load_roller(c['r'] if c else Fraction(event['r']), event['A']) if a else None
    updated, pages, reasons = {}, {}, []
    if c:
        v, z = (drive['v'], load['z']) if mode == 'step' else (Fraction(event['v']), Fraction(event['z']))
        updated['contact'], pages['contact'], reasons = contact.couple(
            c, v, z, Fraction(event['N']), external=mode == 'contact')
    if a:
        updated['absorb'], pages['absorb'], faults = absorb.settle(a, event['S'], load)
        reasons.extend(faults)
    if h:
        updated['thermal'], pages['thermal'], faults = thermal.settle(h, event['cool'], drive)
        reasons.extend(faults)
    return updated, pages, reasons


def hold(bodies, event):
    updated, pages = {}, {}
    if 'contact' in bodies:
        updated['contact'], pages['contact'] = contact.hold(bodies['contact'])
    if 'absorb' in bodies:
        updated['absorb'], pages['absorb'], _ = absorb.settle(bodies['absorb'], event['S'])
    if 'thermal' in bodies:
        updated['thermal'], pages['thermal'], _ = thermal.settle(bodies['thermal'], event['cool'])
    return updated, pages


def reset(head, bodies, event, last_hold):
    require(event['lock_generation'] == head['lock_generation'], 'LOCK_GENERATION_CONFLICT')
    require(last_hold is not None, 'RESET_BLOCKED', 'HOLD_REQUIRED')
    if 'contact' in bodies:
        contact.admit(event['load_source'])
        require(event['N'] > 0, 'RESET_BLOCKED', 'NORMAL_FORCE')
        require(contact.energy(bodies['contact']) == 0, 'RESET_BLOCKED', 'AXES_MOVING')
    if 'absorb' in bodies:
        require(bodies['absorb']['E'] == 0, 'RESET_BLOCKED', 'BUS_ENERGY')
    if 'thermal' in bodies:
        require(last_hold['cool'] and max(bodies['thermal'].values()) <= 22,
                'RESET_BLOCKED', 'THERMAL_CONDITIONS')


def advance(head, bodies, event, last_hold):
    mode, op = head['mode'], event['op']
    new = dict(head, version=head['version'] + 1)
    require(head['status'] == ('READY' if op == 'work' else 'LOCKED'), 'INVALID_STATE')
    if op == 'reset':
        reset(head, bodies, event, last_hold)
        return dict(new, status='READY', reasons=[], trial=head['trial'] + 1), bodies, {}, None
    new['tick'] += 1
    if op == 'work':
        updated, pages, reasons = work(mode, bodies, event)
        if reasons:
            new.update(status='LOCKED', reasons=reasons, lock_generation=head['lock_generation'] + 1)
    else:
        updated, pages = hold(bodies, event)
    energy = None
    if mode == 'step':
        c, a, h = (pages[system] for system in SYSTEMS[mode])
        energy = balance(total(bodies) + h['Wm'] + h['Gm'],
                         total(updated) + c['L'] + c['isolation'] + a['q'] + h['Cm'] + h['Cd'])
    return new, updated, pages, energy
