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
from difflib import SequenceMatcher
from pathlib import Path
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


def newline_of(path: Path) -> str | None:
    """How the lines of a file end, for open(..., newline=): a file from Windows keeps its
    line ends. None, the system's own, where the file does not say."""
    raw = path.read_bytes() if path.exists() else b""
    windows = raw.count(b"\r\n")
    if windows:
        return "\r\n" if windows == raw.count(b"\n") else None
    return "\n" if b"\n" in raw else None


def revise(text: str, data: dict[str, Any]) -> str | None:
    """`text` changed as little as possible so that it means `data`; None when
    its layout is one this module cannot change."""
    if len(text) > MAX_TEXT:
        return None
    if text.startswith("\ufeff"):  # a byte order mark is before the first line, not on it
        out = revise(text[1:], data)
        return None if out is None else text[0] + out
    # Where a list cannot be changed item by item, it is written anew as a whole.
    for by_item in (True, False):
        try:
            return _revised(text, data, by_item)
        except (_CannotEdit, yaml.YAMLError, ValueError, RecursionError):
            pass
    return None


def _revised(text: str, data: dict[str, Any], by_item: bool) -> str:
    for _ in range(PASSES):
        old = yaml.safe_load(text)
        if old == data:
            return text
        text = _apply(text, _edits(text, old, data, by_item))
    if yaml.safe_load(text) != data:
        raise _CannotEdit
    return text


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


def _edits(text: str, old: Any, new: dict[str, Any], by_item: bool) -> list[Edit]:
    loader = yaml.SafeLoader(text)
    try:
        root = loader.get_single_node()
        if root is None:  # nothing, or comments alone
            return [(len(text), len(text), _sections(text, new))]
        if not isinstance(root, yaml.MappingNode) or not old or not new:
            raise _CannotEdit
        return _Editor(text, loader, by_item).mapping(root, old, new, top=not root.flow_style)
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
    def __init__(self, text: str, loader: yaml.SafeLoader, by_item: bool):
        self.text = text
        self.loader = loader
        self.by_item = by_item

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

    def remarks(self, start: int, end: int) -> bool:
        """Whether there may be a comment between two places."""
        return "#" in self.text[start:end]

    def comma(self, at: int) -> list[Edit]:
        """Take out the comma that follows, behind comments too."""
        found = re.compile(r"(?:\s|#[^\n]*\n)*,").match(self.text, at)
        return [(found.end() - 1, found.end(), "")] if found else []

    def item_start(self, item: yaml.Node) -> int:
        """The start of the line with the `- ` of an item."""
        found = re.compile(r" *- +").match(
            self.text, self.text.rfind("\n", 0, item.start_mark.index) + 1
        )
        if not found or found.end() != item.start_mark.index:
            raise _CannotEdit
        return found.start()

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
            a, b = old[was], more[now]
            alike = a == b or (isinstance(a, dict) and isinstance(b, dict) and a.keys() & b.keys())
            if alike and list(old).index(was) == list(new).index(now):  # another name, same place
                key, value = nodes[was]
                edits.append((key.start_mark.index, key.end_mark.index, flow(now)))
                edits += self.value(key, value, old[was], more[now], top)
                gone, more = [], {}
        for k in nodes:
            if k in new:
                edits += self.value(*nodes[k], old[k], new[k], top)
        for k in gone:
            edits += self.without(node, list(nodes).index(k), top)
        if more:
            stay = [i for i, k in enumerate(nodes) if k not in gone]
            edits.append(self.added(node, more, top, stay[-1] if stay else -1))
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
        if self.by_item and isinstance(node, yaml.CollectionNode) and node.value:
            stay = isinstance(new, list) and isinstance(old, list) and any(v in old for v in new)
            if stay and (not node.flow_style or self.remarks(key.end_mark.index, self.end(node))):
                return self.items(node, old, new)
            if not node.flow_style:
                return self.instead(key, node, new)
        start, end = node.start_mark.index, self.end(node)
        if top and not old and _by_line(new):  # `stations:` or `stations: {}` so far
            at = self.line_end(end)
            return [(self.colon(key), end, ""), (at, at, self.fresh_line(end) + _lines(new))]
        if isinstance(node, yaml.CollectionNode) and not node.flow_style:
            start = self.colon(key)
        return [(start, end, ("" if self.text[start - 1].isspace() else " ") + flow(new))]

    def instead(self, key: yaml.Node, node: yaml.CollectionNode, new: Any) -> list[Edit]:
        """A value over several lines goes with its lines, and the new one comes behind
        the key. A comment behind the key, or on a line of its own, is not part of it."""
        at = self.colon(key)
        rest = self.text[at : self.line_end(at)].strip()
        if rest and not rest.startswith("#"):  # an anchor or a tag
            raise _CannotEdit
        return [(at, at, f" {flow(new)}"), *self.lines_of(node)]

    def lines_of(self, node: yaml.CollectionNode) -> list[Edit]:
        """Take out the entries of a block, and leave the comments between them."""
        edits = []
        for part in node.value:
            first, last = part if isinstance(part, tuple) else (part, part)
            self.no_alias(first, last)
            start = (
                self.line_start(first.start_mark.index) if first is not last
                else self.item_start(first)
            )  # fmt: skip
            edits.append((start, self.line_end(self.end(last)), ""))
        return edits

    def items(self, node: yaml.SequenceNode, old: list, new: list) -> list[Edit]:
        """Items of a list come and go; those that stay keep their place and comments."""
        parts = node.value
        for before, part in zip([node, *parts], parts, strict=False):
            self.no_alias(before, part)
        edits: list[Edit] = []
        same = SequenceMatcher(None, [flow(v) for v in old], [flow(v) for v in new], False)
        for what, i, i_end, j, j_end in same.get_opcodes():
            pairs = list(zip(old[i:i_end], new[j:j_end], strict=False))
            if what == "equal":
                continue
            if i_end - i == j_end - j and all(
                isinstance(a, dict) and isinstance(b, dict) and a.keys() & b.keys()
                for a, b in pairs
            ):  # entries of `channels:` with another value
                for part, (a, b) in zip(parts[i:i_end], pairs, strict=True):
                    edits += self.mapping(part, a, b)
                continue
            more = [flow(v) for v in new[j:j_end]]
            if node.flow_style:
                for part in parts[i:i_end]:
                    end = self.end(part)
                    edits += [(part.start_mark.index, end, ""), *self.comma(end)]
                at = self.end(parts[i - 1]) if i else parts[0].start_mark.index
                text = "".join(f", {v}" if i else f"{v}, " for v in more)
            else:
                for part in parts[i:i_end]:
                    edits.append((self.item_start(part), self.line_end(self.end(part)), ""))
                first = self.item_start(parts[0])
                indent = self.text[first : self.text.index("-", first)]
                at = self.line_end(self.end(parts[i - 1])) if i else first
                text = "".join(f"{indent}- {v}\n" for v in more)
                text = (self.fresh_line(self.end(parts[i - 1])) if i and more else "") + text
            if more:
                edits.append((at, at, text))
        return edits

    def fresh_line(self, at: int) -> str:
        """A line break, when the line `at` is on is the last one and has none."""
        end = self.line_end(at)
        return "" if self.text[end - 1 : end] == "\n" else "\n"

    def without(self, node: yaml.MappingNode, i: int, top: bool) -> list[Edit]:
        key, value = node.value[i]
        self.no_alias(key, value)
        start, end = key.start_mark.index, self.end(value)
        if not node.flow_style:
            block = isinstance(value, yaml.CollectionNode) and value.value and not value.flow_style
            if top and self.by_item and block:  # a section may have entries commented out
                name = self.line_start(start), self.line_end(self.colon(key)), ""
                return [name, *self.lines_of(value)]
            return [(self.line_start(start), self.line_end(end), "")]
        last = i + 1 == len(node.value)
        before = self.end(node.value[i - 1][1]) if last else start
        after = end if last else node.value[i + 1][0].start_mark.index
        if self.by_item and (self.remarks(before, start) or self.remarks(end, after)):
            return [(start, end, ""), *self.comma(end)]  # comments between two lines stay
        return [(before, after, "")]

    def added(self, node: yaml.MappingNode, more: dict[Any, Any], top: bool, stays: int) -> Edit:
        first, (key, value) = node.value[0][0], node.value[-1]
        self.no_alias(key, value)
        end = self.end(value)
        if node.flow_style:
            if self.by_item and stays >= 0:
                end = self.end(node.value[stays][1])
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
