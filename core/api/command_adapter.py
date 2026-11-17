"""JSON values and controlled adapter commands, without eval or shell execution."""
import json


COMMANDS = frozenset(("inspect", "get", "set", "update", "create", "call", "clone"))


def split_command(raw):
    """Split outside JSON objects/arrays/strings; keep paths and Windows slashes."""
    parts, start, depth, quote, escaped = [], None, 0, None, False
    for index, char in enumerate(raw):
        if start is None:
            if char.isspace():
                continue
            start = index
        if quote:
            if escaped:
                escaped = False
            elif char == "\\" and quote == '"':
                escaped = True
            elif char == quote:
                quote = None
        elif char in ('"', "'"):
            quote = char
        elif char in "[{":
            depth += 1
        elif char in "]}":
            depth -= 1
            if depth < 0:
                raise ValueError("Unbalanced JSON brackets")
        elif char.isspace() and depth == 0:
            parts.append(raw[start:index])
            start = None
    if quote or depth:
        raise ValueError("Unclosed quoted value or JSON brackets")
    if start is not None:
        parts.append(raw[start:])
    return parts


def value(text):
    try:
        return json.loads(text)
    except ValueError:
        if text.startswith(("{", "[", '"')):
            raise ValueError("Invalid JSON value; use JSON strings, booleans, arrays and objects")
        if len(text) >= 2 and text[0] == text[-1] == "'":
            return text[1:-1]
        return text


def _kwargs(tokens):
    if len(tokens) == 1 and tokens[0].startswith("{"):
        result = value(tokens[0])
        if not isinstance(result, dict):
            raise ValueError("Provide an input object")
        return result
    result = {}
    for token in tokens:
        key, separator, raw = token.partition("=")
        if not separator or not key or key in result:
            raise ValueError("Use unique field=value arguments or one JSON object")
        result[key] = value(raw)
    return result


def execute(adapter, raw):
    tokens = split_command(raw)
    action, args = tokens[0].lower(), tokens[1:]
    if action == "inspect":
        if len(args) > 1:
            raise ValueError("Usage: inspect [path|operation]")
        result = adapter.inspect(value(args[0]) if args else None)
    elif action == "get":
        if len(args) != 1:
            raise ValueError("Usage: get <path>")
        result = adapter.get(value(args[0]))
    elif action == "set":
        if len(args) != 2:
            raise ValueError("Usage: set <path> <JSON value>")
        result = adapter.set(value(args[0]), value(args[1]))
    elif action == "update":
        if len(args) < 2:
            raise ValueError("Usage: update <object path> <field=value ...|JSON object>")
        result = adapter.update(value(args[0]), _kwargs(args[1:]))
    elif action == "create":
        if not args:
            raise ValueError("Usage: create <family> [constructor] <field=value ...|JSON object>")
        family = args.pop(0)
        type_name = args.pop(0) if args and "=" not in args[0] and not args[0].startswith("{") else None
        result = adapter.create(family, type_name, **_kwargs(args))
    elif action == "call":
        if not args:
            raise ValueError("Usage: call <registered operation> <field=value ...|JSON object>")
        result = adapter.call(args[0], **_kwargs(args[1:]))
    elif action == "clone":
        if len(args) < 2:
            raise ValueError("Usage: clone <definition path> name=<name> [source_file=<.mf>] [updates={...}]")
        result = adapter.clone(value(args[0]), **_kwargs(args[1:]))
    else:
        raise ValueError("Unsupported adapter command")
    print(json.dumps(result, indent=2, ensure_ascii=True, allow_nan=False))
    return "modified" if action not in ("inspect", "get") else None
