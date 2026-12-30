"""Where things are downloaded from, and the checksum each download must have.

They are in the YAML files beside this one. A file of the same name in /etc/cosmostro changes
only what it names, and is kept when cosmostro is updated.

The installer and the build scripts read them too:
    python3 cosmostro/config.py stack.sha256.arm64

The appliance has no YAML library, so this reads the plain part of YAML the files need: maps,
lists, text, numbers and comments.
"""

import json
import logging
import os
import re
import sys

log = logging.getLogger("cosmostro")
SHIPPED = os.path.dirname(os.path.abspath(__file__))
OWN = "/etc/cosmostro"
KEY = re.compile(r'("(?:[^"\\]|\\.)*"|[^\s"\'#\[{-][^:]*?|-[^\s:][^:]*?)\s*:(?:\s+|$)(.*)$')


def _scalar(text: str):
    if text[:1] in ('"', "'"):
        if text[0] == '"':
            value, end = json.JSONDecoder().raw_decode(text)
        else:
            end = text.index("'", 1) + 1
            value = text[1:end - 1]
        rest = text[end:].strip()
        if rest and not rest.startswith("#"):
            raise ValueError("text after the closing quote")
        return value
    text = re.split(r"\s+#", text)[0].strip()
    if text[:1] in "[{&*|>!%@`" or ": " in text:
        raise ValueError("this kind of YAML is not read here; put the value in quotes")
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    if re.fullmatch(r"-?\d+\.\d+", text):
        return float(text)
    return {"true": True, "false": False, "null": None, "~": None}.get(text, text)


def parse(text: str):
    lines = []  # [indent, content, number]
    for number, line in enumerate(text.splitlines(), 1):
        content = line.strip()
        if content and not content.startswith("#"):
            indent = len(line) - len(line.lstrip(" "))
            if line[indent] == "\t":
                raise ValueError("line %d: indent with spaces, not tabs" % number)
            lines.append([indent, content, number])
    at = 0

    def block(indent: int):
        nonlocal at
        listing = lines[at][1].startswith("- ")
        found = [] if listing else {}
        while at < len(lines) and lines[at][0] >= indent:
            depth, content, number = lines[at]
            if depth != indent or content.startswith("- ") != listing:
                raise ValueError("line %d: check the indentation" % number)
            try:
                if listing:
                    item = content[2:].strip()
                    if KEY.match(item):  # a map that starts on the line of the dash
                        lines[at] = [indent + 2, item, number]
                        found.append(block(indent + 2))
                    else:
                        found.append(_scalar(item))
                        at += 1
                    continue
                pair = KEY.match(content)
                if not pair:
                    raise ValueError("expected a name, a colon and a value")
                name, value = _scalar(pair.group(1)), pair.group(2)
                if name in found:
                    raise ValueError("%s is there twice" % name)
                at += 1
                if value and not value.startswith("#"):
                    found[name] = _scalar(value)
                elif at < len(lines) and lines[at][0] > indent:
                    found[name] = block(lines[at][0])
                else:
                    found[name] = None
            except ValueError as e:
                if str(e).startswith("line "):
                    raise
                raise ValueError("line %d: %s" % (number, e))
        return found

    if not lines:
        return {}
    found = block(lines[0][0])
    if at < len(lines):
        raise ValueError("line %d: check the indentation" % lines[at][2])
    return found


def merge(shipped: dict, own: dict, where: str = "") -> dict:
    """shipped, changed by own. A name that is not in shipped is a mistake; a list is replaced."""
    found = dict(shipped)
    for name, value in own.items():
        path = where + str(name)
        if name not in shipped:
            raise ValueError("there is no setting called %s" % path)
        if isinstance(shipped[name], dict) != isinstance(value, dict) \
                or isinstance(shipped[name], list) != isinstance(value, list) or value is None:
            raise ValueError("%s is not the kind of value expected" % path)
        found[name] = merge(shipped[name], value, path + ".") if isinstance(value, dict) else value
    return found


def _read(path: str):
    with open(path, encoding="utf-8") as f:
        return parse(f.read())


def load(name: str, strict: bool = False) -> dict:
    """name.yaml, with the owner's changes. A mistake in those is reported and the shipped values
    are used, so that the page still starts; strict (the installer) stops instead."""
    shipped = _read(os.path.join(SHIPPED, name + ".yaml"))
    own = os.path.join(OWN, name + ".yaml")
    if not os.path.exists(own):
        return shipped
    try:
        return merge(shipped, _read(own))
    except (OSError, ValueError) as e:
        if strict:
            raise ValueError("%s: %s" % (own, e))
        log.error("ignoring %s: %s", own, e)
        return shipped


def main(argv: list) -> int:
    try:
        value = load("downloads", strict=True)
        for part in argv[0].split("."):
            value = value[part]
    except (OSError, ValueError, KeyError, TypeError) as e:
        print("downloads.yaml: %s: %s" % (argv[0], e), file=sys.stderr)
        return 1
    sys.stdout.buffer.write(("%s\n" % value).encode())  # no carriage return, for Git Bash
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
