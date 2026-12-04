import json
import sqlite3
from contextlib import contextmanager
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory

from .model import BenchError, canonical, digest, identifier, require
from .workflow import RULE_VERSION, SYSTEMS, advance, initial, validate_event

VERSION = 1
TABLES = {'contact': ('contact_body', 'impulse_ledger'),
          'absorb': ('absorber', 'bus_ledger'), 'thermal': ('thermal_body', 'heat_ledger')}
DDL = [
    '''CREATE TABLE scenario(id TEXT PRIMARY KEY NOT NULL, mode TEXT NOT NULL, rule_version INTEGER NOT NULL,
         version INTEGER NOT NULL, tick INTEGER NOT NULL, status TEXT NOT NULL,
         lock_generation INTEGER NOT NULL, trial INTEGER NOT NULL, reasons TEXT NOT NULL)''',
    '''CREATE TABLE configuration(scenario TEXT PRIMARY KEY NOT NULL REFERENCES scenario(id), seed TEXT NOT NULL)''',
    '''CREATE TABLE event(scenario TEXT NOT NULL REFERENCES scenario(id), version INTEGER NOT NULL, key TEXT NOT NULL,
         payload TEXT NOT NULL, PRIMARY KEY(scenario,version), UNIQUE(scenario,key))''',
    '''CREATE TABLE receipt(scenario TEXT NOT NULL, version INTEGER NOT NULL, payload TEXT NOT NULL,
         PRIMARY KEY(scenario,version), FOREIGN KEY(scenario,version) REFERENCES event(scenario,version))''',
]
for body, ledger in TABLES.values():
    DDL.extend([
        f'CREATE TABLE {body}(scenario TEXT PRIMARY KEY NOT NULL REFERENCES scenario(id), payload TEXT NOT NULL)',
        f'''CREATE TABLE {ledger}(scenario TEXT NOT NULL, version INTEGER NOT NULL, tick INTEGER NOT NULL, payload TEXT NOT NULL,
            PRIMARY KEY(scenario,version), UNIQUE(scenario,tick),
            FOREIGN KEY(scenario,version) REFERENCES event(scenario,version))''',
    ])


def translate(exc):
    code = getattr(exc, 'sqlite_errorcode', 0) & 255
    return BenchError('DB_BUSY' if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
                      else 'EXECUTION_ERROR', str(exc))


@contextmanager
def connection(path, *, readonly=False, create=False):
    uri = Path(path).resolve().as_uri() + '?mode=' + ('ro' if readonly else 'rwc' if create else 'rw')
    try:
        conn = sqlite3.connect(uri, uri=True, isolation_level=None, timeout=0.5)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute('PRAGMA foreign_keys=ON')
            if not create or schema_version(conn) != 0:
                check_schema(conn)
            if not readonly:
                conn.execute('PRAGMA journal_mode=WAL')
            yield conn
        finally:
            conn.close()
    except sqlite3.Error as exc:
        raise translate(exc) from exc


def schema_version(conn):
    return conn.execute('PRAGMA user_version').fetchone()[0]


def check_schema(conn):
    require(schema_version(conn) == VERSION, 'UNKNOWN_SCHEMA_VERSION', schema_version(conn))


@contextmanager
def transaction(conn, *, write=True):
    conn.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
    try:
        yield
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


def init(path, seed):
    bodies = initial(seed)
    sid = seed['id']
    with connection(path, create=True) as conn, transaction(conn):
        if schema_version(conn) == 0:
            require(not conn.execute('SELECT 1 FROM sqlite_master LIMIT 1').fetchone(),
                    'UNKNOWN_SCHEMA_VERSION', 0)
            for sql in DDL:
                conn.execute(sql)
            conn.execute(f'PRAGMA user_version={VERSION}')
        check_schema(conn)
        existing = conn.execute('SELECT seed FROM configuration WHERE scenario=?', (sid,)).fetchone()
        if existing:
            head = read_head(conn, sid)
            require(existing['seed'] == canonical(seed), 'SEED_CONFLICT')
            return head
        conn.execute('INSERT INTO scenario VALUES(?,?,?,0,0,\'READY\',0,1,\'[]\')',
                     (sid, seed['mode'], RULE_VERSION))
        conn.execute('INSERT INTO configuration VALUES(?,?)', (sid, canonical(seed)))
        for system, body in bodies.items():
            conn.execute(f'INSERT INTO {TABLES[system][0]} VALUES(?,?)', (sid, canonical(body)))
        return read_head(conn, sid)


def read_head(conn, sid):
    identifier(sid)
    row = conn.execute('SELECT * FROM scenario WHERE id=?', (sid,)).fetchone()
    require(row is not None, 'SCENARIO_NOT_FOUND')
    head = dict(row)
    require(head['rule_version'] == RULE_VERSION, 'UNKNOWN_RULE_VERSION', head['rule_version'])
    head['reasons'] = json.loads(head['reasons'])
    return head


def read_bodies(conn, sid, systems):
    return {system: json.loads(conn.execute(f'SELECT payload FROM {TABLES[system][0]} WHERE scenario=?',
                                           (sid,)).fetchone()[0]) for system in systems}


def physical(bodies):
    return {system: {key: Fraction(value) if key != 'mode' else value for key, value in body.items()}
            for system, body in bodies.items()}


def last_hold(conn, head):
    row = conn.execute('SELECT payload FROM event WHERE scenario=? AND version=?',
                       (head['id'], head['version'])).fetchone()
    if row:
        event = json.loads(row[0])
        if event['op'] == 'hold':
            return event
    return None


def submit(path, sid, mode, event, *, before_commit=None):
    require(isinstance(event, dict), detail='event object required')
    identifier(event.get('key'))
    try:
        payload = canonical(event)
    except (TypeError, ValueError, RecursionError) as exc:
        raise BenchError('INVALID_FORMAT') from exc
    try:
        with connection(path) as conn, transaction(conn):
            return commit_event(conn, sid, mode, event, payload, before_commit)
    except BenchError:
        raise
    except Exception as exc:
        raise BenchError('EXECUTION_ERROR', str(exc)) from exc


def commit_event(conn, sid, mode, event, payload, before_commit):
    head = read_head(conn, sid)
    previous = conn.execute('''SELECT e.payload AS event, r.payload AS receipt FROM event e JOIN receipt r
                            USING(scenario,version) WHERE e.scenario=? AND e.key=?''',
                            (sid, event['key'])).fetchone()
    if previous:
        require(previous['event'] == payload, 'EVENT_CONFLICT')
        require(head['mode'] == mode, 'MODE_MISMATCH')
        return json.loads(previous['receipt'])
    require(head['mode'] == mode, 'MODE_MISMATCH')
    validate_event(mode, event)
    require(event['expected_version'] == head['version'], 'VERSION_CONFLICT')
    require(event['expected_tick'] == head['tick'], 'TICK_CONFLICT')
    require(head['version'] < 100, 'EVENT_LIMIT')
    bodies = physical(read_bodies(conn, sid, SYSTEMS[mode]))
    new, bodies, pages, energy = advance(head, bodies, event, last_hold(conn, head))
    version, tick = new['version'], new['tick']
    conn.execute('UPDATE scenario SET version=?,tick=?,status=?,lock_generation=?,trial=?,reasons=? WHERE id=?',
                 (version, tick, new['status'], new['lock_generation'], new['trial'], canonical(new['reasons']), sid))
    conn.execute('INSERT INTO event VALUES(?,?,?,?)', (sid, version, event['key'], payload))
    for system, body in bodies.items():
        conn.execute(f'UPDATE {TABLES[system][0]} SET payload=? WHERE scenario=?', (canonical(body), sid))
    refs = {}
    for system, page in pages.items():
        table = TABLES[system][1]
        conn.execute(f'INSERT INTO {table} VALUES(?,?,?,?)', (sid, version, tick, canonical(page)))
        refs[system] = dict(entity=table, scenario=sid, version=version, tick=tick)
    receipt = dict(scenario=sid, key=event['key'], event_digest=digest(payload), op=event['op'], mode=mode,
                   version_before=head['version'], version=version, tick_before=head['tick'], tick=tick,
                   lock_generation=new['lock_generation'], trial=new['trial'], result=new['status'],
                   reasons=new['reasons'], pages=pages, ledger_refs=refs)
    if energy is not None:
        receipt['energy'] = energy
    text = canonical(receipt)
    conn.execute('INSERT INTO receipt VALUES(?,?,?)', (sid, version, text))
    if before_commit is not None:
        before_commit()
    return json.loads(text)


def ledger_rows(conn, sid, table, version=None):
    sql = f'SELECT version,tick,payload FROM {table} WHERE scenario=?'
    args = (sid,)
    if version is not None:
        sql += ' AND version=?'
        args += (version,)
    return [dict(version=row['version'], tick=row['tick'], page=json.loads(row['payload']))
            for row in conn.execute(sql + ' ORDER BY version', args)]


def inspect(path, sid):
    with connection(path, readonly=True) as conn, transaction(conn, write=False):
        head = read_head(conn, sid)
        return dict(head=head, bodies=read_bodies(conn, sid, SYSTEMS[head['mode']]),
                    ledgers={system: ledger_rows(conn, sid, TABLES[system][1]) for system in SYSTEMS[head['mode']]},
                    receipts=[json.loads(row[0]) for row in conn.execute(
                        'SELECT payload FROM receipt WHERE scenario=? ORDER BY version', (sid,))])


def first_field(expected, actual, prefix=''):
    if isinstance(expected, dict) and isinstance(actual, dict):
        for key in sorted(expected.keys() | actual.keys()):
            field = f'{prefix}.{key}' if prefix else key
            if key not in expected or key not in actual:
                return field
            mismatch = first_field(expected[key], actual[key], field)
            if mismatch:
                return mismatch
    elif canonical(expected) != canonical(actual):
        return prefix or 'row'
    return None


def compare(version, entity, expected, actual):
    field = first_field(expected, actual)
    require(field is None, 'AUDIT_MISMATCH', dict(version=version, entity=entity, field=field))


def audit(path, sid):
    with connection(path, readonly=True) as source, transaction(source, write=False), TemporaryDirectory() as temp:
        head = read_head(source, sid)
        row = source.execute('SELECT seed FROM configuration WHERE scenario=?', (sid,)).fetchone()
        require(row is not None, 'AUDIT_MISMATCH', dict(version=0, entity='configuration', field='seed'))
        seed = audit_json(row[0], 0, 'configuration', 'seed')
        replay_path = Path(temp) / 'replay.sqlite'
        try:
            init(replay_path, seed)
        except BenchError as exc:
            if exc.code == 'UNKNOWN_RULE_VERSION':
                raise
            raise BenchError('AUDIT_MISMATCH', dict(version=0, entity='configuration', field='seed',
                                                    cause=exc.code)) from exc
        compare(0, 'configuration', {'id': sid}, {'id': seed['id']})
        mode = seed['mode']
        count = 0
        for row in source.execute('SELECT * FROM event WHERE scenario=? ORDER BY version', (sid,)):
            count += 1
            compare(count, 'event', count, row['version'])
            try:
                event = audit_json(row['payload'], count, 'event')
                require(isinstance(event, dict), 'INVALID_FORMAT')
                compare(count, 'event', event.get('key'), row['key'])
                compare(count, 'event', canonical(event), row['payload'])
                result = submit(replay_path, sid, mode, event)
            except BenchError as exc:
                if exc.code == 'AUDIT_MISMATCH':
                    raise
                raise BenchError('AUDIT_MISMATCH', dict(version=count, entity='event', field='payload',
                                                        cause=exc.code)) from exc
            stored = source.execute('SELECT payload FROM receipt WHERE scenario=? AND version=?',
                                    (sid, count)).fetchone()
            compare(count, 'receipt', result, audit_json(stored[0], count, 'receipt') if stored else None)
            with connection(replay_path, readonly=True) as replay:
                for _, ledger in TABLES.values():
                    expected = audit_ledger(replay, sid, ledger, count)
                    compare(count, ledger, expected, audit_ledger(source, sid, ledger, count))
        extra = []
        for table in ('receipt', *(ledger for _, ledger in TABLES.values())):
            row = source.execute(f'SELECT min(version) FROM {table} WHERE scenario=? '
                                 'AND (version<1 OR version>?)', (sid, count)).fetchone()
            if row[0] is not None:
                extra.append((row[0], table))
        if extra:
            version, entity = min(extra)
            compare(version, entity, None, {'version': version})
        with connection(replay_path, readonly=True) as replay:
            compare(count, 'scenario', read_head(replay, sid), head)
            for table, _ in TABLES.values():
                compare(count, table, body_row(replay, sid, table, count), body_row(source, sid, table, count))
        return dict(scenario=sid, result='MATCH', version=count, tick=head['tick'])


def audit_json(text, version, entity, field='payload'):
    try:
        value = json.loads(text)
        canonical(value)
        return value
    except (ValueError, TypeError, RecursionError) as exc:
        raise BenchError('AUDIT_MISMATCH', dict(version=version, entity=entity, field=field)) from exc


def audit_ledger(conn, sid, table, version):
    row = conn.execute(f'SELECT tick,payload FROM {table} WHERE scenario=? AND version=?', (sid, version)).fetchone()
    return dict(version=version, tick=row['tick'],
                page=audit_json(row['payload'], version, table, 'page')) if row else None


def body_row(conn, sid, table, version):
    row = conn.execute(f'SELECT payload FROM {table} WHERE scenario=?', (sid,)).fetchone()
    return audit_json(row[0], version, table) if row else None
