"""Find "# rightsize:" markers and rewrite the numbers under them. Text only, so everything else stays byte for byte."""
import dataclasses
import re

import rules

MARKER = re.compile(r"^\s*#\s*rightsize:(.*)$")
NAME = re.compile(r"^[^/\s]+/[^/\s]+/[^/\s]+$")
KEY = re.compile(r"^( *)([^\s:#][^:]*):(?:\s+(.*?))?\s*$")
SCALAR = re.compile(r"""^\s*(?:cpu|memory):\s+(["']?)([0-9.]+[A-Za-z]*)\1(?:\s+#.*)?\s*$""")
UNITS = {"": 1, "m": 0.001, "k": 1e3, "M": 1e6, "G": 1e9, "T": 1e12, "Ki": 2**10, "Mi": 2**20, "Gi": 2**30, "Ti": 2**40}


class MarkerError(Exception):
    pass


@dataclasses.dataclass(frozen=True)
class Block:
    path: str
    name: str  # namespace/workload/container
    values: dict  # {("requests"|"limits", "cpu"|"memory"): cores or bytes}
    spans: dict  # same keys: (line index, start, end) of the number


def quantity(text):
    match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)([A-Za-z]*)", text)
    if not match or match[2] not in UNITS:
        return None
    return float(match[1]) * UNITS[match[2]]


def _is_blank(line):
    return not line.strip() or line.lstrip().startswith("#")


def _read_block(lines, start):
    """Numbers under the "resources:" line at lines[start]. A missing or unreadable one is simply absent."""
    head = KEY.match(lines[start].rstrip("\r\n")) if start < len(lines) else None
    if not head or head[2] != "resources":
        raise MarkerError("no resources: line directly below the marker")
    if head[3] and not head[3].startswith("#"):
        raise MarkerError("resources: is not a block (one line, anchor or alias)")
    values, spans, seen = {}, {}, set()
    child, section = None, None
    for index in range(start + 1, len(lines)):
        line = lines[index].rstrip("\r\n")
        if _is_blank(line):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent <= len(head[1]):
            break
        match = KEY.match(line)
        if not match:
            raise MarkerError(f"cannot read line {index + 1}")
        child = child or indent
        if indent == child:
            section = match[2]
            if section in seen:
                raise MarkerError(f"{section} appears twice")
            seen.add(section)
            if section in ("requests", "limits") and match[3] and not match[3].startswith("#"):
                raise MarkerError(f"{section} is not a block (one line, anchor or alias)")
            continue
        if section not in ("requests", "limits") or match[2] not in ("cpu", "memory"):
            continue
        key = (section, match[2])
        if key in seen:
            raise MarkerError(f"{section}.{match[2]} appears twice")
        seen.add(key)
        scalar = SCALAR.match(line)
        value = quantity(scalar[2]) if scalar else None
        if value is not None:
            values[key] = value
            spans[key] = (index, *scalar.span(2))
    return values, spans


def find(files):
    """files: {path: text}. Return ({name: Block}, {name or path:line: why it was refused})."""
    blocks, problems, seen = {}, {}, set()
    for path, text in files.items():
        lines = text.split("\n")
        for index, line in enumerate(lines):
            marker = MARKER.match(line.rstrip("\r"))
            if not marker:
                continue
            name = marker[1].strip()
            if not NAME.match(name):
                problems[f"{path}:{index + 1}"] = f"marker is not namespace/workload/container: {name!r}"
                continue
            if name in seen:
                blocks.pop(name, None)
                problems[name] = "duplicate marker"
                continue
            seen.add(name)
            try:
                blocks[name] = Block(path, name, *_read_block(lines, index + 1))
            except MarkerError as error:
                problems[name] = f"{path}:{index + 1}: {error}"
    return blocks, problems


def rewrite(text, block, changes):
    """Return text with block's numbers replaced. changes: {(section, resource): cores or bytes}."""
    lines = text.split("\n")
    for key, new in changes.items():
        label = f"{block.name}: {'.'.join(key)}"
        if key not in block.spans:
            raise MarkerError(f"{label} is missing")
        if key[0] == "limits":
            workload = block.name.split("/")[1]
            if key[1] != "memory" or workload not in rules.REPAIR_PATH or new < block.values[key]:
                raise MarkerError(f"{label} must not change")
        index, start, end = block.spans[key]
        number = f"{round(new * 1000)}m" if key[1] == "cpu" else f"{round(new / rules.MIB)}Mi"
        lines[index] = lines[index][:start] + number + lines[index][end:]
    return "\n".join(lines)
