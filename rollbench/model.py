import hashlib
import json
import re
from fractions import Fraction


class BenchError(Exception):
    def __init__(self, code, detail=None):
        super().__init__(code)
        self.code = code
        self.detail = detail


def require(condition, code='INVALID_FORMAT', detail=None):
    if not condition:
        raise BenchError(code, detail)


def integer(value, low, high):
    require(type(value) is int and low <= value <= high)


def identifier(value):
    require(isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9_-]{1,64}', value))


def fields(obj, keys):
    require(isinstance(obj, dict) and obj.keys() == set(keys), detail=sorted(keys))


def load(path):
    def unique(pairs):
        obj = dict(pairs)
        require(len(obj) == len(pairs), detail='duplicate JSON key')
        return obj

    def invalid(token):
        raise BenchError('INVALID_FORMAT', token)

    try:
        with open(path, encoding='utf-8') as stream:
            return json.load(stream, object_pairs_hook=unique, parse_constant=invalid)
    except (ValueError, OSError, RecursionError) as exc:
        raise BenchError('INVALID_FORMAT', str(exc)) from exc


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(',', ':'), allow_nan=False,
                      default=encode)


def encode(value):
    if isinstance(value, Fraction):
        return value.numerator if value.denominator == 1 else str(value)
    raise TypeError(type(value).__name__)


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def K(speed):
    return Fraction(speed) ** 2 / 2


def balance(left, right):
    require(left == right, 'CONSERVATION_ERROR')
    return {'input': left, 'output': right}
