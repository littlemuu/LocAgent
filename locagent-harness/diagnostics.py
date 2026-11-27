"""Shared diagnostic matching and decoding of visible tool output."""
import json
import re


DIAGNOSTIC = re.compile(
    r'^(?P<trace>Traceback \(most recent call last\))|^File "[^"]+", line \d+|'
    r'^(?P<exception>[\w.]*?(?:Error|Exception)|StopIteration|KeyboardInterrupt)(?=:|$)|'
    r'^(?:ERROR|FAILED|FAIL|FATAL)\b|^E\s{2,}\S|^(?:fatal|error):\s|'
    r"^[\w./:-]+: (?:error:|command not found|No such file or directory|Permission denied)"
)
VALUE_START = re.compile(r'(?:^|[,{])\s*"(?:stdout|stderr|error|source|content|arguments)"\s*:\s*"')
VALUE_END = re.compile(r'"\s*(?=[,}\]])')


def strings(value, *, scalars=False):
    if isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from strings(item, scalars=scalars)
    elif isinstance(value, list):
        for item in value:
            yield from strings(item, scalars=scalars)
    elif isinstance(value, str):
        if value.lstrip().startswith(("{", "[")):
            try:
                parsed = json.loads(value)
            except ValueError:
                # Clipped tool output can be a fragment of the original JSON.
                if scalars and not VALUE_START.search(value):
                    yield value
                    return
                value = VALUE_END.sub("\n", VALUE_START.sub("\n", value))
                value = value.replace(r'\n', '\n').replace(r'\"', '"')
            else:
                yield from strings(parsed, scalars=scalars)
                return
        yield value
    elif scalars:
        yield json.dumps(value)
