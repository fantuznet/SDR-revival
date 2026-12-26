"""Read the cells of an Excel file (.xlsx) as text, row by row.

Regulators publish tables that way. An .xlsx is a zip of XML files: one per
sheet, and one with the texts that the sheets share. Formats, formulas and
dates are of no interest here. The file comes from outside, so its size is
bounded at every step and it may not define XML entities.
"""

from __future__ import annotations

import io
import re
import zipfile
import zlib
from collections.abc import Iterator
from xml.parsers import expat

CHUNK = 1 << 16
MAX_UNPACKED = 64 << 20
MAX_SHEETS = 16
MAX_ROWS = 50_000  # of all sheets
MAX_COLUMNS = 128
MAX_TEXTS = 200_000
MAX_TEXT = 256  # characters kept of a cell


class _Reader:
    """The rows of a sheet, or the shared texts as rows of one cell."""

    def __init__(self, texts: list[str]):
        self.texts, self.rows = texts, []
        self.cell, self.kind, self.column = "", "", 0
        self.keep = 0  # inside a value
        self.hidden = 0  # inside a pronunciation guide
        self.parser = expat.ParserCreate()
        self.parser.buffer_text = True
        self.parser.StartDoctypeDeclHandler = self._refuse
        self.parser.StartElementHandler = self._start
        self.parser.EndElementHandler = self._end
        self.parser.CharacterDataHandler = self._text

    def _refuse(self, *_):
        raise ValueError("this is not a plain Excel file")

    def _start(self, name: str, attrs: dict):
        name = name.rpartition(":")[2]
        if name == "row":
            self.rows.append([])
        elif name == "si":
            self.cell = ""
        elif name == "c":
            self.cell, self.kind = "", attrs.get("t", "")
            place = re.match(r"[A-Z]{1,3}", attrs.get("r", ""))
            row = self.rows[-1] if self.rows else []
            self.column = len(row)
            if place:
                self.column = -1
                for letter in place[0]:
                    self.column = 26 * (self.column + 1) + ord(letter) - 65
        elif name == "rPh":
            self.hidden += 1
        elif name in ("v", "t"):
            self.keep += 1

    def _text(self, text: str):
        if self.keep and not self.hidden and len(self.cell) < MAX_TEXT:
            self.cell += text[: MAX_TEXT - len(self.cell)]

    def _end(self, name: str):
        name = name.rpartition(":")[2]
        if name == "si":
            self.rows.append([self.cell])
        elif name == "c" and self.rows and self.column < MAX_COLUMNS:
            if self.kind == "s":
                at = int(self.cell) if self.cell.isdecimal() else -1
                self.cell = self.texts[at] if 0 <= at < len(self.texts) else ""
            row = self.rows[-1]
            row.extend([""] * (self.column + 1 - len(row)))
            row[self.column] = self.cell
        elif name == "rPh":
            self.hidden -= 1
        elif name in ("v", "t"):
            self.keep -= 1


def _rows(archive: zipfile.ZipFile, name: str, texts: list[str]) -> Iterator[list[str]]:
    reader = _Reader(texts)
    with archive.open(name) as part:
        while True:
            data = part.read(CHUNK)
            reader.parser.Parse(data, not data)
            # The last row may go on in the next chunk.
            done = len(reader.rows) - (1 if data else 0)
            yield from reader.rows[:done]
            del reader.rows[:done]
            if not data:
                return


def sheets(data: bytes) -> Iterator[list[list[str]]]:
    """Every sheet as a list of rows. Raises ValueError for anything but an .xlsx."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = archive.namelist()
            found = [n for n in names if re.fullmatch(r"xl/worksheets/sheet[0-9]{1,4}\.xml", n)]
            # zipfile gives no more of a file than the size that is added up here.
            unpacked = sum(i.file_size for i in archive.infolist())
            if not found or len(found) > MAX_SHEETS or unpacked > MAX_UNPACKED:
                raise ValueError("this is not an Excel file of a usual size")
            texts: list[str] = []
            if "xl/sharedStrings.xml" in names:
                for (text,) in _rows(archive, "xl/sharedStrings.xml", []):
                    texts.append(text)
                    if len(texts) > MAX_TEXTS:
                        raise ValueError("this Excel file holds too many texts")
            left = MAX_ROWS
            for name in sorted(found, key=lambda n: int(re.sub("[^0-9]", "", n))):
                sheet = []
                for row in _rows(archive, name, texts):
                    left -= 1
                    if left < 0:
                        raise ValueError(f"this Excel file has more than {MAX_ROWS} rows")
                    sheet.append(row)
                yield sheet
    except (zipfile.BadZipFile, zlib.error, EOFError, expat.ExpatError, NotImplementedError,
            RuntimeError, OSError):  # fmt: skip
        raise ValueError("this Excel file is damaged or not an .xlsx") from None
