from pathlib import Path
from tempfile import TemporaryDirectory

from . import store
from .model import BenchError, load, require

FIXTURES = Path(__file__).resolve().parent.parent / 'fixtures'


def fixture(name, suffix):
    return load(FIXTURES / f'{name}-{suffix}.json')


def check(receipt, result=None, reasons=None, **pages):
    if result is not None:
        require(receipt['result'] == result, 'DEMO_MISMATCH', receipt)
    if reasons is not None:
        require(receipt['reasons'] == reasons, 'DEMO_MISMATCH', receipt)
    for system, values in pages.items():
        page = receipt['pages'][system]
        require(all(page[key] == value for key, value in values.items()), 'DEMO_MISMATCH', receipt)
    accounts = [page['energy'] for page in receipt['pages'].values()]
    if 'energy' in receipt:
        accounts.append(receipt['energy'])
    require(all(account['input'] == account['output'] for account in accounts), 'DEMO_MISMATCH', receipt)


def begin(path, name):
    seed = fixture(name, 'seed')
    store.init(path, seed)
    return store.submit(path, name, seed['mode'], fixture(name, 'work'))


def recovery(path, scratch, name, first, supplies):
    receipts, rejected = [first], []
    version = tick = 1

    def event(key, op, **values):
        return dict(key=key, op=op, expected_version=version, expected_tick=tick, **values)

    def submit(key, op, **values):
        payload = event(key, op, **values)
        reference = store.submit(scratch, name, 'step', payload)
        actual = store.submit(path, name, 'step', payload)
        require(actual == reference, 'DEMO_MISMATCH', actual)
        return actual

    def reject(code, key, op, **values):
        try:
            store.submit(scratch, name, 'step', event(key, op, **values))
        except BenchError as exc:
            require(exc.code == code, 'DEMO_MISMATCH', str(exc))
            rejected.append(dict(key=key, code=exc.code, detail=exc.detail))
        else:
            raise BenchError('DEMO_MISMATCH', key)

    work = {k: v for k, v in fixture(name, 'work').items()
            if k not in ('key', 'op', 'expected_version', 'expected_tick')}
    work.update(N=8, A=2, S=5, cool=True)
    reject('INVALID_STATE', 'blocked-work', 'work', **work)
    for index, S in enumerate(supplies, 1):
        item = submit(f'hold-{index}', 'hold', S=S, cool=True)
        check(item, 'LOCKED', first['reasons'])
        receipts.append(item)
        version += 1
        tick += 1
        if name == 'alpha-failure':
            check(item, contact={'isolation': 29}, absorb={'E_end': 0}, thermal={'Tm_end': 22, 'Td_end': 20})
            reject('LOCK_GENERATION_CONFLICT', 'wrong-generation', 'reset', lock_generation=0, N=8, load_source='rig')
        if name == 'beta-failure':
            check(item, contact={'isolation': 25 if index == 1 else 0},
                  absorb={'E_end': 4 if index == 1 else 0, 'q': 0 if index == 1 else 4})
            if index == 1:
                reject('RESET_BLOCKED', 'bus-blocked', 'reset', lock_generation=1, N=8, load_source='rig')
        if name == 'gamma-failure':
            check(item, contact={'isolation': 16 if index == 1 else 0}, absorb={'E_end': 0},
                  thermal={'Tm_end': max(20, 26 - 2*index), 'Td_end': max(20, 44 - 5*index)})
            if index == 4:
                reject('RESET_BLOCKED', 'heat-blocked', 'reset', lock_generation=1, N=8, load_source='rig')
    reset = submit('reset', 'reset', lock_generation=1, N=8, load_source='rig')
    check(reset, 'READY', [])
    require(reset['tick'] == tick and reset['trial'] == 2, 'DEMO_MISMATCH', reset)
    receipts.append(reset)
    version += 1
    item = submit('retest', 'work', **work)
    check(item, 'READY', [])
    receipts.append(item)
    return dict(receipts=receipts, rejected=rejected)


def run(path):
    runs = {}
    for case, supplies, reasons in [('alpha', [5], ['SLIP_LIMIT']), ('beta', [0, 5], ['BUS_OVERVOLTAGE']),
                                    ('gamma', [5]*5, ['COOLING_LOSS', 'DISC_HOT'])]:
        normal, failure = case + '-normal', case + '-failure'
        good, bad = begin(path, normal), begin(path, failure)
        check(good, 'READY', [], contact={'w': 4, 'r': 4} if case == 'gamma' else {'w': 5, 'r': 5, 'j': 3, 'L': 9, 'z': 2},
              absorb={'Wa': 6, 'q': 5, 'E_end': 1}, thermal={'u': 8, **({'b': 2, 'Gd': 14, 'Tm_end': 24, 'Td_end': 39} if case == 'gamma' else {})})
        check(bad, 'LOCKED', reasons)
        if case == 'alpha':
            check(bad, contact={'j': 1, 'w': 7, 'r': 3, 'delta': 4, 'L': 5}, absorb={'E_end': 1})
        elif case == 'beta':
            check(bad, contact={'w': 5, 'r': 5}, absorb={'a': 2, 'Wa': 6, 'q': 2, 'E_end': 4})
        else:
            check(bad, contact={'w': 4, 'r': 4}, absorb={'E_end': 1},
                  thermal={'b': 2, 'Gd': 14, 'Tm_end': 26, 'Td_end': 44})
        # A progressed scenario rejects old new keys as stale. Verify historical rejections in a fresh prefix.
        with TemporaryDirectory() as temp:
            scratch = Path(temp) / 'demo.sqlite'
            begin(scratch, failure)
            reference = recovery(path, scratch, failure, bad, supplies)
        runs[normal] = dict(receipts=[good], audit=store.audit(path, normal))
        runs[failure] = dict(reference, audit=store.audit(path, failure))
    checks = {
        'contact': ({'j': 3, 'w': 5, 'r': 5, 'L': 9}, {'delta': 4, 'L': 5}, ['SLIP_LIMIT']),
        'absorb': ({'a': 2, 'Wa': 6, 'q': 5, 'E_end': 1}, {'a': 2, 'E_end': 4}, ['BUS_OVERVOLTAGE']),
        'thermal': ({'b': 2, 'Gd': 14, 'Td_end': 39}, {'Tm_end': 26, 'Td_end': 44}, ['COOLING_LOSS', 'DISC_HOT']),
    }
    for mode, (good, bad, reasons) in checks.items():
        for variant in ('normal', 'failure'):
            name = mode + '-' + variant
            receipt = begin(path, name)
            if variant == 'normal':
                check(receipt, 'READY', [], **{mode: good})
            else:
                check(receipt, 'LOCKED', reasons, **{mode: bad})
            runs[name] = dict(receipts=[receipt], audit=store.audit(path, name))
    return runs

