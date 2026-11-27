"""Redact exported display text, including credential fields nested in JSON strings."""
import json
import re

from session_store import safe


FIELD = re.compile(r"(?:token|credential|authorization|password|passwd|secret|private[_-]?key|api[_-]?key|access[_-]?key)$", re.I)
TOKEN = re.compile(r"\b(?:gh[pousr]_[\w-]{16,}|github_pat_[\w-]+|AKIA[A-Z0-9]{16}|"
                   r"xox[baprs]-[\w-]+|AIza[\w-]{32,}|eyJ[\w-]+\.eyJ[\w-]+\.[\w-]+)\b")
ASSIGN = re.compile(r'''(?i)(\b[\w-]*(?:token|secret|credential|passwd|password|api[_-]?key|authorization)\b["']?\s*[:=]\s*)(?:"[^"\n]*"|'[^'\n]*'|[^\s,;}]+)''')
PRIVATE = re.compile(r"-----BEGIN [^-\n]*PRIVATE KEY-----.*?(?:-----END [^-\n]*PRIVATE KEY-----|\Z)", re.S)


def clean(value):
    if isinstance(value, dict):
        return {clean(k): "[redacted]" if FIELD.search(k) else clean(v) for k, v in value.items()}
    if isinstance(value, list):
        return [clean(v) for v in value]
    if not isinstance(value, str):
        return value
    if value.lstrip().startswith(("{", "[")):
        try:
            nested = json.loads(value)
        except (ValueError, RecursionError):
            pass
        else:
            if isinstance(nested, (list, dict)):
                cleaned = clean(nested)
                if cleaned != nested:
                    return json.dumps(cleaned, ensure_ascii=False)
    return TOKEN.sub("[redacted]", ASSIGN.sub(r"\1[redacted]", safe(PRIVATE.sub("[redacted]", value))))
