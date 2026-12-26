"""Change a YAML file where it differs and leave the rest of its text alone.

PyYAML writes a document anew, without its comments. It does say where in the
text each value stands, though, so a value can be replaced, added or taken out
right there. `sdrbox setup` and the dashboard change the stations file this
way: the comments, the order and the layout of everything else stay.

What this cannot do (an anchor, a merge key, a key written twice, two
documents) it leaves alone: revise() returns None then, and the caller writes
the file anew. The result is read back and compared, so a wrong guess about the
layout is never written.
"""

from __future__ import annotations

import re
from typing import Any

import yaml

MAX_TEXT = 1 << 20  # characters; a stations file has some thousands
PASSES = 8  # changes next to each other need more than one

Edit = tuple[int, int, str]  # from, to, what stands there instead


class _CannotEdit(Exception):
    pass


def flow(value: Any) -> str:
    """A value on one line, as it may stand inside {..} or after a colon."""
    text = yaml.safe_dump([value], default_flow_style=True, sort_keys=False, width=10**6)
    return text.strip()[1:-1]


def entry(name: Any, value: Any, width: int = 0) -> str:
    """`name: value` on one line, the value `width` characters in when the name leaves room."""
    return f"{flow(name)}: ".ljust(width) + flow(value)


def revise(text: str, data: dict[str, Any]) -> str | None:
    """`text` changed as little as possible so that it means `data`; None when
    its layout is one this module cannot change."""
    if len(text) > MAX_TEXT:
        return None
    try:
        for _ in range(PASSES):
            old = yaml.safe_load(text)
            if old == data:
                return text
            text = _apply(text, _edits(text, old, data))
        return text if yaml.safe_load(text) == data else None
    except (_CannotEdit, yaml.YAMLError, ValueError, RecursionError):
        return None


def _apply(text: str, edits: list[Edit]) -> str:
    if not edits:
        raise _CannotEdit
    out, at = [], 0
    for start, end, new in sorted(edits, key=lambda e: e[:2]):
        if start < at:
            continue  # over an edit made already: the next pass has it
        out += [text[at:start], new]
        at = end
    return "".join([*out, text[at:]])


def _edits(text: str, old: Any, new: dict[str, Any]) -> list[Edit]:
    loader = yaml.SafeLoader(text)
    try:
        root = loader.get_single_node()
        if root is None:  # nothing, or comments alone
            return [(len(text), len(text), _sections(text, new))]
        if not isinstance(root, yaml.MappingNode) or not old or not new:
            raise _CannotEdit
        return _Editor(text, loader).mapping(root, old, new, top=not root.flow_style)
    finally:
        loader.dispose()


def _by_line(value: Any) -> bool:
    """A section such as `stations:`, which gets a line for each entry."""
    return (
        isinstance(value, dict) and bool(value) and all(isinstance(v, dict) for v in value.values())
    )


def _sections(text: str, new: dict[str, Any]) -> str:
    """Top-level keys to add at the end of the file."""
    out = "" if text.endswith("\n") or not text else "\n"
    apart = bool(text)  # an empty line in front
    for k, v in new.items():
        out += "\n" if apart or (_by_line(v) and out.strip()) else ""
        out += f"{flow(k)}:\n{_lines(v)}" if _by_line(v) else entry(k, v) + "\n"
        apart = _by_line(v)
    return out


def _lines(values: dict[Any, Any], indent: str = "  ", width: int = 0) -> str:
    return "".join(f"{indent}{entry(k, v, width)}\n" for k, v in values.items())


class _Editor:
    def __init__(self, text: str, loader: yaml.SafeLoader):
        self.text = text
        self.loader = loader

    # -- where things stand ----------------------------------------------
    def end(self, node: yaml.Node) -> int:
        """Behind the last character of a value. PyYAML ends a block at the next
        key, behind the comments that belong to that one."""
        if isinstance(node, yaml.CollectionNode) and not node.flow_style and node.value:
            last = node.value[-1]
            key, value = last if isinstance(last, tuple) else (node, last)
            self.no_alias(key, value)
            return self.end(value)
        start, stop = node.start_mark.index, node.end_mark.index
        return start + len(self.text[start:stop].rstrip())

    @staticmethod
    def no_alias(before: yaml.Node, node: yaml.Node) -> None:
        """An alias (`*name`) has the place of what it stands for, further up."""
        if node.start_mark.index < before.start_mark.index:
            raise _CannotEdit

    def line_end(self, at: int) -> int:
        """Behind the line break of the line `at` is on (or the end of the text)."""
        found = self.text.find("\n", at)
        return len(self.text) if found < 0 else found + 1

    def line_start(self, at: int) -> int:
        """The start of a line on which nothing stands before `at`."""
        start = self.text.rfind("\n", 0, at) + 1
        if self.text[start:at].strip(" "):
            raise _CannotEdit
        return start

    def colon(self, key: yaml.Node) -> int:
        """Behind the colon that follows a key."""
        found = re.compile(r"\s*:").match(self.text, key.end_mark.index)
        if not found:
            raise _CannotEdit
        return found.end()

    # -- changes -----------------------------------------------------------
    def mapping(
        self, node: yaml.MappingNode, old: dict[Any, Any], new: dict[Any, Any], top: bool = False
    ) -> list[Edit]:
        nodes = {self.loader.construct_object(k, deep=True): (k, v) for k, v in node.value}
        if len(nodes) != len(node.value) or set(nodes) != set(old):
            raise _CannotEdit  # a key twice, or `<<: *defaults`
        gone = [k for k in nodes if k not in new]
        more = {k: v for k, v in new.items() if k not in nodes}
        edits: list[Edit] = []
        if len(gone) == len(more) == 1:
            [was], [now] = gone, more
            if list(old).index(was) == list(new).index(now):  # another name, same place
                key, value = nodes[was]
                edits.append((key.start_mark.index, key.end_mark.index, flow(now)))
                edits += self.value(key, value, old[was], more[now], top)
                gone, more = [], {}
        for k in nodes:
            if k in new:
                edits += self.value(*nodes[k], old[k], new[k], top)
        for k in gone:
            edits.append(self.without(node, list(nodes).index(k)))
        if more:
            edits.append(self.added(node, more, top))
        return edits

    def value(
        self, key: yaml.Node, node: yaml.Node, old: Any, new: Any, top: bool = False
    ) -> list[Edit]:
        if old == new:
            return []
        self.no_alias(key, node)
        if isinstance(node, yaml.MappingNode) and node.value and isinstance(new, dict):
            stays = any(k in new for k in old)
            if stays or (new and not node.flow_style):
                return self.mapping(node, old, new)
        start, end = node.start_mark.index, self.end(node)
        if top and not old and _by_line(new):  # `stations:` or `stations: {}` so far
            at = self.line_end(end)
            return [(self.colon(key), end, ""), (at, at, self.fresh_line(end) + _lines(new))]
        if isinstance(node, yaml.CollectionNode) and not node.flow_style:
            start = self.colon(key)
        return [(start, end, ("" if self.text[start - 1].isspace() else " ") + flow(new))]

    def fresh_line(self, at: int) -> str:
        """A line break, when the line `at` is on is the last one and has none."""
        end = self.line_end(at)
        return "" if self.text[end - 1 : end] == "\n" else "\n"

    def without(self, node: yaml.MappingNode, i: int) -> Edit:
        key, value = node.value[i]
        self.no_alias(key, value)
        if not node.flow_style:
            return self.line_start(key.start_mark.index), self.line_end(self.end(value)), ""
        if i + 1 < len(node.value):
            return key.start_mark.index, node.value[i + 1][0].start_mark.index, ""
        return self.end(node.value[i - 1][1]), self.end(value), ""

    def added(self, node: yaml.MappingNode, more: dict[Any, Any], top: bool) -> Edit:
        first, (key, value) = node.value[0][0], node.value[-1]
        self.no_alias(key, value)
        end = self.end(value)
        if node.flow_style:
            return end, end, "".join(f", {entry(k, v)}" for k, v in more.items())
        if top:
            return len(self.text), len(self.text), _sections(self.text, more)
        column = first.start_mark.column
        width = 0  # values in one column, when the last one-line entry has it so
        for k, v in node.value:
            if v.start_mark.line == k.start_mark.line:
                width = v.start_mark.column - column
        at = self.line_end(end)
        return at, at, self.fresh_line(end) + _lines(more, " " * column, width)
