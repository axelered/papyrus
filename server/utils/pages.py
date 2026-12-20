import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Self

_ITEM = re.compile(r'([0-9]+)(?:-([0-9]+))?')
MAX_PAGE = 100_000


@dataclass(frozen=True)
class PageRange:
    """Pages selected by `options.pageRange` (specs/liteparse.md, Page Range), from 1

    Kept as sorted, merged spans and never expanded: only the pages of the document are ever listed (`numbers`).
    Page numbers are bounded by `MAX_PAGE`.
    """

    spans: tuple[tuple[int, int], ...]

    @classmethod
    def parse(cls, value: str) -> Self:
        """`1-5,8,10-12`: items `N` or `N-M`, pages from 1, spaces allowed around items"""
        spans = []
        for item in value.split(','):
            match = _ITEM.fullmatch(item.strip())
            if match is None:
                raise ValueError(f'invalid page range item {item.strip()!r}, expected N or N-M')
            if any(len(number.lstrip('0')) > len(str(MAX_PAGE)) for number in match.groups() if number):
                raise ValueError(f'invalid page range item {item.strip()!r}, pages go up to {MAX_PAGE}')
            start = int(match[1])
            end = int(match[2]) if match[2] else start
            if start < 1 or end < start:
                raise ValueError(f'invalid page range item {item.strip()!r}, pages start at 1 and ranges ascend')
            if end > MAX_PAGE:
                raise ValueError(f'invalid page range item {item.strip()!r}, pages go up to {MAX_PAGE}')
            spans.append((start, end))
        merged: list[tuple[int, int]] = []
        for start, end in sorted(spans):
            if merged and start <= merged[-1][1] + 1:
                merged[-1] = (merged[-1][0], max(merged[-1][1], end))
            else:
                merged.append((start, end))
        return cls(tuple(merged))

    def __str__(self) -> str:
        return ','.join(str(start) if start == end else f'{start}-{end}' for start, end in self.spans)

    @property
    def last(self) -> int:
        return self.spans[-1][1]

    def count(self, total: int) -> int:
        """How many pages of a document of `total` pages are selected"""
        return sum(1 for _ in self.numbers(total))

    def numbers(self, count: int) -> Iterator[int]:
        """Selected pages of a document of `count` pages, in order"""
        for start, end in self.spans:
            yield from range(start, min(end, count) + 1)
