import json
import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from threading import Barrier

from rollbench import absorb, contact, demo, store, thermal, workflow
from rollbench.__main__ import main
from rollbench.model import BenchError

ROOT = Path(__file__).resolve().parents[1]


class BenchTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Path(temp.name) / 'bench.sqlite'

    def code(self, expected, call, *args, **kwargs):
        with self.assertRaises(BenchError) as caught:
            call(*args, **kwargs)
        self.assertEqual(expected, caught.exception.code)
        return caught.exception.detail

    def seed(self, mode, **values):
        seed = dict(id='test', mode=mode, kind='rail_wheel', rule_version=1)
        for system in workflow.SYSTEMS[mode]:
            seed.update({key: low for key, (low, _) in workflow.SEED_FIELDS[system].items()})
        seed.update(values)
        store.init(self.db, seed)
        return seed

    def send(self, mode, key, op='work', **values):
        head = store.inspect(self.db, 'test')['head']
        return store.submit(self.db, 'test', mode,
                            dict(key=key, op=op, expected_version=head['version'], expected_tick=head['tick'], **values))

    def row(self, sql, args=()):
        with store.connection(self.db, readonly=True) as conn:
            return tuple(conn.execute(sql, args).fetchone())

    def test_imports_from_current_checkout(self):
        for module in (contact, absorb, thermal, store, workflow, demo):
            path = Path(module.__file__).resolve()
            print(f'{module.__name__}.__file__ = {path}', flush=True)
            self.assertEqual(path.parent, ROOT / 'rollbench')

    def test_three_recovery_paths_and_demo_idempotency(self):
        runs = demo.run(self.db)
        self.assertEqual(demo.run(self.db), runs)
        for case, version, tick in [('alpha', 4, 3), ('beta', 5, 4), ('gamma', 8, 7)]:
            run = runs[case + '-failure']
            self.assertEqual(run['audit'], dict(scenario=case+'-failure', result='MATCH', version=version, tick=tick))
            self.assertEqual(run['receipts'][-1]['trial'], 2)
        self.assertEqual(self.row('SELECT count(*) FROM event'), (26,))

    def test_contact_admission_signed_impulse_boundary_and_detachment(self):
        self.seed('contact', w=4, r=4)
        values = dict(v=1, z=4, N=4, load_source='tire')
        self.code('FORBIDDEN_LOAD_SOURCE', self.send, 'contact', 'correctable', **values)
        self.assertEqual(self.row('SELECT count(*) FROM event'), (0,))
        values['load_source'] = 'rig'
        item = self.send('contact', 'correctable', **values)
        page = item['pages']['contact']
        self.assertEqual((page['j'], page['w'], page['L'], page['boundary_energy']), ('-3/2', '5/2', '9/4', '-15/2'))
        self.assertEqual(page['mode'], 'STICK')
        equal = self.send('contact', 'equal', v=3, z=3, N=1, load_source='rig')
        self.assertEqual(equal['pages']['contact']['j'], 0)
        slip = self.send('contact', 'slip', v=0, z=4, N=1, load_source='rig')
        self.assertEqual((slip['result'], slip['pages']['contact']['delta']), ('READY', -3))
        item = self.send('contact', 'zero', v=3, z=3, N=0, load_source='rig')
        self.assertEqual(item['reasons'], ['DETACHED'])
        reset = dict(lock_generation=1, load_source='rig', N=1)
        self.code('RESET_BLOCKED', self.send, 'contact', 'reset', 'reset', **reset)
        self.assertEqual(self.send('contact', 'hold', 'hold')['pages']['contact']['isolation'], 9)
        self.code('RESET_BLOCKED', self.send, 'contact', 'reset', 'reset', **(reset | {'N': 0}))
        self.assertEqual(self.send('contact', 'reset', 'reset', **reset)['trial'], 2)

    def test_absorb_low_speed_and_bus_bookkeeping(self):
        self.seed('absorb', E=3)
        item = self.send('absorb', 'low', r=1, A=4, S=0)
        page = item['pages']['absorb']
        self.assertEqual((page['a'], page['z'], page['Wa'], page['E_end'], page['V2']), (1, 0, '1/2', '7/2', 7))
        item = self.send('absorb', 'lock', r=1, A=4, S=0)
        self.assertEqual(item['reasons'], ['BUS_OVERVOLTAGE'])
        item = self.send('absorb', 'hold', 'hold', S=8)
        self.assertEqual((item['pages']['absorb']['q'], item['pages']['absorb']['E_end']), (4, 0))
        self.send('absorb', 'reset', 'reset', lock_generation=1)
        saved = store.inspect(self.db, 'test')['bodies']['absorb']
        self.assertEqual(saved, dict(E=0, absorbed=1, exported=4, work_ticks=2))

    def test_thermal_equalities_and_no_reverse(self):
        self.seed('thermal', Tm=30, Td=30)
        item = self.send('thermal', 'zero', w=0, T=0, B=4, cool=True)
        self.assertEqual(item['pages']['thermal']['b'], 0)
        item = self.send('thermal', 'low', w=1, T=0, B=4, cool=True)
        self.assertEqual((item['pages']['thermal']['b'], item['pages']['thermal']['v']), (1, 0))
        store.init(self.db, dict(id='hot', kind='rail_wheel', mode='thermal', rule_version=1, Tm=30, Td=30))
        item = store.submit(self.db, 'hot', 'thermal', dict(key='hot', op='work', expected_version=0,
                            expected_tick=0, w=20, T=4, B=4, cool=False))
        page = item['pages']['thermal']
        self.assertEqual((page['t'], page['b'], page['Tm_end'], page['Gd']), (2, 2, '81/2', 42))
        self.assertEqual(item['reasons'], ['COOLING_LOSS', 'DISC_HOT'])
        store.init(self.db, dict(id='threshold', kind='rail_wheel', mode='thermal', rule_version=1, Tm=31, Td=40))
        item = store.submit(self.db, 'threshold', 'thermal', dict(key='hot', op='work', expected_version=0,
                            expected_tick=0, w=17, T=4, B=0, cool=False))
        self.assertEqual(item['pages']['thermal']['Tm_end'], 40)
        self.assertEqual(item['reasons'], ['COOLING_LOSS'])
        store.init(self.db, dict(id='exact', kind='rail_wheel', mode='thermal', rule_version=1, Tm=33, Td=40))
        item = store.submit(self.db, 'exact', 'thermal', dict(key='hot', op='work', expected_version=0,
                            expected_tick=0, w=17, T=4, B=0, cool=False))
        self.assertEqual((item['pages']['thermal']['Tm_end'], item['reasons']), (42, ['COOLING_LOSS', 'MOTOR_HOT']))

    def test_latest_hold_must_have_cooling_and_disc_threshold(self):
        self.seed('thermal', Td=40)
        item = self.send('thermal', 'hot', w=2, T=0, B=4, cool=False)
        self.assertEqual(item['pages']['thermal']['Td_end'], 42)
        self.send('thermal', 'cold1', 'hold', cool=True)
        self.send('thermal', 'cold2', 'hold', cool=True)
        self.send('thermal', 'cold3', 'hold', cool=True)
        self.send('thermal', 'cold4', 'hold', cool=True)
        self.send('thermal', 'off', 'hold', cool=False)
        self.assertEqual(self.code('RESET_BLOCKED', self.send, 'thermal', 'reset', 'reset', lock_generation=1),
                         'THERMAL_CONDITIONS')
        self.send('thermal', 'cold5', 'hold', cool=True)
        self.assertEqual(self.send('thermal', 'reset', 'reset', lock_generation=1)['result'], 'READY')

    def test_failed_hold_rollback_reopen_and_retry(self):
        demo.begin(self.db, 'beta-failure')
        event = dict(key='hold', op='hold', expected_version=1, expected_tick=1, cool=True, S=0)
        before = store.inspect(self.db, 'beta-failure')
        def interrupt():
            raise RuntimeError('injected after receipt')
        self.code('EXECUTION_ERROR', store.submit, self.db, 'beta-failure', 'step', event, before_commit=interrupt)
        self.assertEqual(store.inspect(self.db, 'beta-failure'), before)
        self.assertEqual(self.row('SELECT count(*) FROM event WHERE key=?', ('hold',)), (0,))
        self.assertEqual(before['bodies']['absorb']['E'], 4)
        self.assertEqual(before['bodies']['contact']['w'], 5)
        item = store.submit(self.db, 'beta-failure', 'step', event)
        self.assertEqual(item['pages']['contact']['isolation'], 25)
        self.assertEqual(store.submit(self.db, 'beta-failure', 'step', event), item)
        self.assertEqual(self.row('SELECT count(*) FROM impulse_ledger'), (2,))
        self.assertEqual(store.audit(self.db, 'beta-failure')['result'], 'MATCH')

    def test_concurrent_version_and_busy(self):
        self.seed('contact')
        gate = Barrier(2)
        def compete(key):
            gate.wait(timeout=5)
            try:
                return store.submit(self.db, 'test', 'contact', dict(key=key, op='work', expected_version=0,
                                    expected_tick=0, v=1, z=1, N=1, load_source='rig'))['result']
            except BenchError as exc:
                return exc.code
        with ThreadPoolExecutor(2) as pool:
            self.assertCountEqual(pool.map(compete, ('one', 'two')), ['READY', 'VERSION_CONFLICT'])
        with store.connection(self.db) as conn, store.transaction(conn):
            self.assertEqual(compete_busy(self.db), 'DB_BUSY')
        self.assertEqual(self.row('SELECT count(*) FROM receipt'), (1,))

    def test_validation_version_schema_and_event_limit(self):
        seed = self.seed('contact')
        self.assertEqual(store.init(self.db, seed)['version'], 0)
        self.code('SEED_CONFLICT', store.init, self.db, seed | dict(w=1))
        self.code('UNKNOWN_RULE_VERSION', store.init, self.db, seed | dict(rule_version=2))
        event = dict(key='once', op='work', expected_version=0, expected_tick=0, v=0, z=0, N=1, load_source='rig')
        self.code('MODE_MISMATCH', store.submit, self.db, 'test', 'step', event)
        for patch in (dict(v=True), dict(z=21), dict(unexpected=1), dict(load_source='unknown'), dict(key='é')):
            self.code('INVALID_FORMAT', store.submit, self.db, 'test', 'contact', event | patch)
        self.code('INVALID_FORMAT', store.submit, self.db, 'test', 'contact', {k:v for k,v in event.items() if k != 'N'})
        self.code('TICK_CONFLICT', store.submit, self.db, 'test', 'contact', event | dict(expected_tick=1))
        first = store.submit(self.db, 'test', 'contact', event)
        self.code('EVENT_CONFLICT', store.submit, self.db, 'test', 'contact', event | dict(N=2))
        for i in range(1, 100):
            store.submit(self.db, 'test', 'contact', event | dict(key=str(i), expected_version=i, expected_tick=i))
        self.code('EVENT_LIMIT', store.submit, self.db, 'test', 'contact', event | dict(key='overflow', expected_version=100, expected_tick=100))
        self.assertEqual(store.submit(self.db, 'test', 'contact', dict(reversed(list(event.items())))), first)
        with store.connection(self.db) as conn:
            conn.execute('PRAGMA user_version=9')
        self.code('UNKNOWN_SCHEMA_VERSION', store.inspect, self.db, 'test')

    def test_audit_first_tampered_field_and_foreign_keys(self):
        demo.begin(self.db, 'alpha-failure')
        with store.connection(self.db) as conn:
            self.assertEqual(conn.execute('PRAGMA journal_mode').fetchone()[0], 'wal')
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute("INSERT INTO receipt VALUES('missing',1,'{}')")
            page = json.loads(conn.execute('SELECT payload FROM impulse_ledger').fetchone()[0])
            page['j'] = 99
            conn.execute('UPDATE impulse_ledger SET payload=?', (json.dumps(page),))
        self.assertEqual(self.code('AUDIT_MISMATCH', store.audit, self.db, 'alpha-failure'),
                         dict(version=1, entity='impulse_ledger', field='page.j'))
        self.assertEqual(store.inspect(self.db, 'alpha-failure')['ledgers']['contact'][0]['page']['j'], 99)

    def test_combined_protection_and_conservation_rejection(self):
        self.seed('step', w=4, r=4, E=3, Tm=41, Td=41)
        values = dict(T=4, B=4, A=4, N=0, S=0, cool=False, load_source='rig')
        original = thermal.settle

        def faulty_settle(*args, **kwargs):
            body, page, reasons = original(*args, **kwargs)
            return dict(body, Tm=body['Tm'] + 1), page, reasons

        with patch.object(thermal, 'settle', faulty_settle):
            self.code('CONSERVATION_ERROR', self.send, 'step', 'all', **values)
        self.assertEqual(self.row('SELECT count(*) FROM event'), (0,))
        item = self.send('step', 'all', **values)
        self.assertEqual(item['reasons'], ['DETACHED', 'BUS_OVERVOLTAGE', 'COOLING_LOSS', 'MOTOR_HOT', 'DISC_HOT'])
        self.assertEqual(store.audit(self.db, 'test')['result'], 'MATCH')

    def test_cli_commands_and_duplicate_json_keys(self):
        def cli(*args, status=0):
            output = StringIO()
            with redirect_stdout(output):
                code = main(['--db', str(self.db), *args])
            self.assertEqual(code, status, output.getvalue())
            return json.loads(output.getvalue())
        for mode, case in [('contact', 'contact'), ('absorb', 'absorb'), ('thermal', 'thermal'), ('step', 'alpha')]:
            for variant in ('normal', 'failure'):
                name = f'{case}-{variant}'
                cli('init', '--fixture', str(demo.FIXTURES / f'{name}-seed.json'))
                item = cli(mode, '--scenario', name, '--event', str(demo.FIXTURES / f'{name}-work.json'))
                self.assertEqual(item['result'], 'READY' if variant == 'normal' else 'LOCKED')
                self.assertEqual(cli('inspect', '--scenario', name)['head']['tick'], 1)
                self.assertEqual(cli('audit', '--scenario', name)['result'], 'MATCH')
        invalid = self.db.parent / 'duplicate.json'
        invalid.write_text('{"key":"one","key":"two"}', encoding='utf-8')
        self.assertEqual(cli('contact', '--scenario', 'contact-normal', '--event', str(invalid), status=1)['error'], 'INVALID_FORMAT')


def compete_busy(db):
    try:
        store.submit(db, 'test', 'contact', dict(key='busy', op='work', expected_version=1,
                     expected_tick=1, v=1, z=1, N=1, load_source='rig'))
    except BenchError as exc:
        return exc.code
