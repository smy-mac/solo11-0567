import argparse
import sys

from . import demo, store
from .model import BenchError, canonical, load


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise BenchError('INVALID_ARGUMENTS', message)


def main(argv=None):
    parser = Parser(prog='rollbench')
    parser.add_argument('--db', required=True)
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('init').add_argument('--fixture', required=True)
    commands.add_parser('demo')
    for name in ('contact', 'absorb', 'thermal', 'step', 'inspect', 'audit'):
        command = commands.add_parser(name)
        command.add_argument('--scenario', required=True)
        if name not in ('inspect', 'audit'):
            command.add_argument('--event', required=True)
    try:
        args = parser.parse_args(argv)
        match args.command:
            case 'init':
                result = store.init(args.db, load(args.fixture))
            case 'inspect':
                result = store.inspect(args.db, args.scenario)
            case 'audit':
                result = store.audit(args.db, args.scenario)
            case 'demo':
                result = demo.run(args.db)
            case _:
                result = store.submit(args.db, args.scenario, args.command, load(args.event))
        print(canonical(result))
        return 0
    except BenchError as exc:
        print(canonical(dict(error=exc.code, detail=exc.detail)))
        return 1
    except Exception as exc:
        print(canonical(dict(error='EXECUTION_ERROR', detail=str(exc))))
        return 1


if __name__ == '__main__':
    sys.exit(main())
