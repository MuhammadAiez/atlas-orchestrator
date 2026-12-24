"""The program that runs the code a model wrote about a table.

``scalable_economy_ai_agent`` starts this file as a process of its own, with
``python -I -S``, for each piece of generated code. It reads one line of JSON
from standard input, holding the code and the table, and writes one line
back, holding the answer or the reason there is none. The code runs after
``atlas.confine`` has taken away files, connections, processes and native
code, with a short list of builtins and nothing to import but ``pandas`` and
``numpy``.

Those two are small stand-ins, because this package has no dependencies.
``Frame`` and ``Series`` cover filtering, arithmetic, grouping, sorting, dates
and text, with pandas' names, argument order and results. What they do not
cover raises an error that says so. The tests run the same code on both this
and pandas itself, where pandas is installed.
"""

from __future__ import annotations

import builtins
import contextlib
import datetime
import importlib.util
import io
import json
import math
import os
import sys
import types
from typing import Any, Callable, Iterable, Mapping, Sequence

NAN = float("nan")


def missing(value: Any) -> bool:
    return value is None or (isinstance(value, float) and math.isnan(value))


def _present(values: Iterable[Any]) -> list[Any]:
    return [v for v in values if not missing(v)]


def _quantile(values: Sequence[float], q: float) -> float:
    ranked = sorted(values)
    if not ranked:
        return NAN
    place = (len(ranked) - 1) * q
    low = math.floor(place)
    high = min(low + 1, len(ranked) - 1)
    return ranked[low] + (ranked[high] - ranked[low]) * (place - low)


def _std(values: Sequence[float]) -> float:
    if len(values) < 2:
        return NAN
    mean = math.fsum(values) / len(values)
    return math.sqrt(math.fsum((v - mean) ** 2 for v in values)
                     / (len(values) - 1))


def _total(values: Sequence[Any]) -> Any:
    if any(isinstance(v, float) for v in values):
        return math.fsum(values)
    return sum(values)


#: What ``agg`` and the methods of the same names compute, over present values.
REDUCTIONS: dict[str, Callable[[list[Any]], Any]] = {
    "sum": _total,
    "mean": lambda v: math.fsum(v) / len(v) if v else NAN,
    "median": lambda v: _quantile(v, 0.5),
    "min": lambda v: min(v) if v else NAN,
    "max": lambda v: max(v) if v else NAN,
    "count": len,
    "std": _std,
    "nunique": lambda v: len(set(v)),
    "first": lambda v: v[0] if v else None,
    "last": lambda v: v[-1] if v else None,
}


def _reduction(name: Any) -> Callable[[list[Any]], Any]:
    if name not in REDUCTIONS:
        raise ValueError(f"no aggregation called {name!r}")
    return REDUCTIONS[name]


def _date(text: Any) -> datetime.datetime:
    if isinstance(text, datetime.datetime):
        return text
    try:
        return datetime.datetime.fromisoformat(str(text))
    except ValueError:
        raise ValueError(f"Unknown datetime string format, unable to parse: "
                         f"{text}") from None


def _key(value: Any) -> tuple[int, Any]:
    """Missing values sort last."""
    return (1, 0) if missing(value) else (0, value)


class _Text:
    """``series.str``."""

    def __init__(self, series: Series):
        self._series = series

    def _each(self, fn: Callable[[str], Any]) -> Series:
        return self._series.map(lambda v: v if missing(v) else fn(v))

    def lower(self) -> Series:
        return self._each(str.lower)

    def upper(self) -> Series:
        return self._each(str.upper)

    def strip(self) -> Series:
        return self._each(str.strip)

    def len(self) -> Series:
        return self._each(len)

    def contains(self, part: str, case: bool = True) -> Series:
        return self._each(lambda v: (part in v if case
                                     else part.lower() in v.lower()))

    def startswith(self, part: str) -> Series:
        return self._each(lambda v: v.startswith(part))

    def slice(self, start: int | None = None,
              stop: int | None = None) -> Series:
        return self._each(lambda v: v[start:stop])


class _Dates:
    """``series.dt``."""

    def __init__(self, series: Series):
        if not all(isinstance(v, datetime.datetime)
                   for v in _present(series.values)):
            raise AttributeError("Can only use .dt accessor with datetimelike "
                                 "values")
        self._series = series

    @property
    def year(self) -> Series:
        return self._series.map(lambda v: v.year)

    @property
    def month(self) -> Series:
        return self._series.map(lambda v: v.month)

    @property
    def day(self) -> Series:
        return self._series.map(lambda v: v.day)

    @property
    def dayofweek(self) -> Series:
        return self._series.map(lambda v: v.weekday())

    @property
    def quarter(self) -> Series:
        return self._series.map(lambda v: (v.month + 2) // 3)

    def strftime(self, form: str) -> Series:
        return self._series.map(lambda v: v.strftime(form))

    def month_name(self) -> Series:
        return self.strftime("%B")

    def day_name(self) -> Series:
        return self.strftime("%A")


class _ByPlace:
    """``iloc``."""

    def __init__(self, owner: Any):
        self._owner = owner

    def __getitem__(self, place: Any) -> Any:
        owner = self._owner
        if isinstance(owner, Frame):
            if isinstance(place, int):
                rows = len(owner)
                if not -rows <= place < rows:
                    raise IndexError("single positional indexer is "
                                     "out-of-bounds")
                return Series([owner.data[c][place] for c in owner.data],
                              list(owner.data), owner.index[place])
            return owner.take(list(range(len(owner)))[place])
        if isinstance(place, int):
            return owner.values[place]
        return Series(owner.values[place], owner.index[place], owner.name)


class _ByLabel:
    """``loc``."""

    def __init__(self, owner: Any):
        self._owner = owner

    def __getitem__(self, label: Any) -> Any:
        owner = self._owner
        if isinstance(owner, Series):
            return owner[label]
        columns: Any = slice(None)
        if isinstance(label, tuple):
            label, columns = label
        if isinstance(label, Series):
            found: Any = owner[label]
        elif isinstance(label, slice):
            if label != slice(None):
                raise NotImplementedError("loc with a slice of labels")
            found = owner
        else:
            if label not in owner.index:
                raise KeyError(label)
            found = owner.iloc[owner.index.index(label)]
        return found if columns == slice(None) else found[columns]


class Series:
    """A column: values, their labels, and a name."""

    def __init__(self, data: Any = (), index: Iterable[Any] | None = None,
                 name: Any = None):
        if isinstance(data, Mapping):
            index, data = list(data), list(data.values())
        self.values = list(data)
        self.index = (list(index) if index is not None
                      else list(range(len(self.values))))
        self.name = name

    # -- looking ----------------------------------------------------------

    def __len__(self) -> int:
        return len(self.values)

    def __iter__(self) -> Any:
        return iter(self.values)

    def __bool__(self) -> bool:
        raise ValueError("The truth value of a Series is ambiguous. Use "
                         "a.empty, a.bool(), a.item(), a.any() or a.all().")

    def __getitem__(self, key: Any) -> Any:
        if isinstance(key, Series):
            return self._where(key)
        if isinstance(key, slice):
            return Series(self.values[key], self.index[key], self.name)
        if isinstance(key, list):
            return Series([self[k] for k in key], key, self.name)
        if key not in self.index:
            raise KeyError(key)
        return self.values[self.index.index(key)]

    def _where(self, mask: Series) -> Series:
        keep = [n for n, yes in enumerate(mask.values) if yes is True]
        return Series([self.values[n] for n in keep],
                      [self.index[n] for n in keep], self.name)

    @property
    def iloc(self) -> _ByPlace:
        return _ByPlace(self)

    @property
    def loc(self) -> _ByLabel:
        return _ByLabel(self)

    @property
    def str(self) -> _Text:
        return _Text(self)

    @property
    def dt(self) -> _Dates:
        return _Dates(self)

    @property
    def empty(self) -> bool:
        return not self.values

    @property
    def size(self) -> int:
        return len(self.values)

    @property
    def shape(self) -> tuple[int]:
        return (len(self.values),)

    # -- arithmetic, comparison and logic ---------------------------------

    def _with(self, other: Any, fn: Callable[[Any, Any], Any],
              gap: Any = NAN) -> Series:
        if isinstance(other, Series):
            if other.index != self.index:
                table = dict(zip(other.index, other.values))
                index = self.index + [k for k in other.index
                                      if k not in set(self.index)]
                mine = dict(zip(self.index, self.values))
                pairs = [(mine.get(k), table.get(k)) for k in index]
            else:
                index = list(self.index)
                pairs = list(zip(self.values, other.values))
        else:
            index = list(self.index)
            if isinstance(other, builtins.str) and any(
                    isinstance(v, datetime.datetime) for v in self.values):
                other = _date(other)
            pairs = [(v, other) for v in self.values]
        return Series([gap if missing(a) or missing(b) else fn(a, b)
                       for a, b in pairs], index, self.name)

    def __add__(self, other: Any) -> Series:
        return self._with(other, lambda a, b: a + b)

    def __radd__(self, other: Any) -> Series:
        return self._with(other, lambda a, b: b + a)

    def __sub__(self, other: Any) -> Series:
        return self._with(other, lambda a, b: a - b)

    def __rsub__(self, other: Any) -> Series:
        return self._with(other, lambda a, b: b - a)

    def __mul__(self, other: Any) -> Series:
        return self._with(other, lambda a, b: a * b)

    __rmul__ = __mul__

    def __truediv__(self, other: Any) -> Series:
        return self._with(other, _divide)

    def __rtruediv__(self, other: Any) -> Series:
        return self._with(other, lambda a, b: _divide(b, a))

    def __floordiv__(self, other: Any) -> Series:
        return self._with(other, lambda a, b: a // b)

    def __mod__(self, other: Any) -> Series:
        return self._with(other, lambda a, b: a % b)

    def __pow__(self, other: Any) -> Series:
        return self._with(other, lambda a, b: a ** b)

    def __neg__(self) -> Series:
        return self.map(lambda v: -v)

    def __eq__(self, other: Any) -> Series:  # type: ignore[override]
        return self._with(other, lambda a, b: a == b, False)

    def __ne__(self, other: Any) -> Series:  # type: ignore[override]
        return self._with(other, lambda a, b: a != b, True)

    __hash__ = None  # type: ignore[assignment]

    def __lt__(self, other: Any) -> Series:
        return self._with(other, lambda a, b: a < b, False)

    def __le__(self, other: Any) -> Series:
        return self._with(other, lambda a, b: a <= b, False)

    def __gt__(self, other: Any) -> Series:
        return self._with(other, lambda a, b: a > b, False)

    def __ge__(self, other: Any) -> Series:
        return self._with(other, lambda a, b: a >= b, False)

    def __and__(self, other: Any) -> Series:
        return self._with(other, lambda a, b: a and b, False)

    def __or__(self, other: Any) -> Series:
        return self._with(other, lambda a, b: a or b, False)

    def __invert__(self) -> Series:
        return Series([not v for v in self.values], self.index, self.name)

    # -- one value --------------------------------------------------------

    def agg(self, how: Any) -> Any:
        if isinstance(how, list):
            return Series([self.agg(h) for h in how], how, self.name)
        return _reduction(how)(_present(self.values))

    def sum(self) -> Any:
        return self.agg("sum")

    def mean(self) -> float:
        return self.agg("mean")

    def median(self) -> float:
        return self.agg("median")

    def min(self) -> Any:
        return self.agg("min")

    def max(self) -> Any:
        return self.agg("max")

    def std(self) -> float:
        return self.agg("std")

    def count(self) -> int:
        return self.agg("count")

    def nunique(self) -> int:
        return self.agg("nunique")

    def any(self) -> bool:
        return builtins.any(v is True or (v and not missing(v))
                            for v in self.values)

    def all(self) -> bool:
        return builtins.all(self.values)

    def item(self) -> Any:
        if len(self.values) != 1:
            raise ValueError("can only convert an array of size 1 to a Python "
                             "scalar")
        return self.values[0]

    def quantile(self, q: float = 0.5) -> float:
        return _quantile(_present(self.values), q)

    def idxmax(self) -> Any:
        return self.index[self.values.index(self.max())]

    def idxmin(self) -> Any:
        return self.index[self.values.index(self.min())]

    def corr(self, other: Series) -> float:
        pairs = [(a, b) for a, b in zip(self.values, other.values)
                 if not missing(a) and not missing(b)]
        xs, ys = [a for a, _ in pairs], [b for _, b in pairs]
        mx, my = math.fsum(xs) / len(xs), math.fsum(ys) / len(ys)
        top = math.fsum((a - mx) * (b - my) for a, b in pairs)
        return _divide(top, math.sqrt(math.fsum((a - mx) ** 2 for a in xs)
                                      * math.fsum((b - my) ** 2 for b in ys)))

    # -- another column ---------------------------------------------------

    def map(self, how: Any) -> Series:
        if isinstance(how, Mapping):
            table = how
            return Series([table.get(v, NAN) for v in self.values],
                          self.index, self.name)
        return Series([how(v) for v in self.values], self.index, self.name)

    def apply(self, fn: Callable[[Any], Any]) -> Series:
        return self.map(fn)

    def abs(self) -> Series:
        return self.map(builtins.abs)

    def round(self, digits: int = 0) -> Series:
        return self.map(lambda v: v if missing(v) or isinstance(v, int)
                        else builtins.round(v, digits))

    def astype(self, kind: Any) -> Series:
        kinds = {"int": int, "float": float, "str": builtins.str,
                 "bool": bool, "int64": int, "float64": float}
        turn = kinds.get(kind, kind) if isinstance(kind, builtins.str) \
            else kind
        if not callable(turn):
            raise TypeError(f"data type {kind!r} not understood")
        return self.map(turn)

    def isna(self) -> Series:
        return self.map(missing)

    def notna(self) -> Series:
        return self.map(lambda v: not missing(v))

    def fillna(self, value: Any) -> Series:
        return self.map(lambda v: value if missing(v) else v)

    def dropna(self) -> Series:
        return self._where(self.notna())

    def isin(self, values: Iterable[Any]) -> Series:
        wanted = list(values)
        return self.map(lambda v: v in wanted)

    def between(self, low: Any, high: Any) -> Series:
        return (self >= low) & (self <= high)

    def cumsum(self) -> Series:
        total: Any = 0
        out = []
        for value in self.values:
            total = total if missing(value) else total + value
            out.append(NAN if missing(value) else total)
        return Series(out, self.index, self.name)

    def diff(self) -> Series:
        return self - self.shift()

    def shift(self, by: int = 1) -> Series:
        if by < 0:
            raise NotImplementedError("shift by a negative number")
        moved = [NAN] * by + self.values
        return Series(moved[:len(self.values)], self.index, self.name)

    def pct_change(self) -> Series:
        return self / self.shift() - 1

    def unique(self) -> list[Any]:
        return list(dict.fromkeys(self.values))

    def value_counts(self, normalize: bool = False) -> Series:
        counts: dict[Any, int] = {}
        for value in _present(self.values):
            counts[value] = counts.get(value, 0) + 1
        ranked = sorted(counts.items(), key=lambda pair: -pair[1])
        total = builtins.sum(counts.values())
        return Series([n / total if normalize else n for _, n in ranked],
                      [k for k, _ in ranked],
                      "proportion" if normalize else "count")

    def sort_values(self, ascending: bool = True) -> Series:
        order = _order([self.values], [ascending])
        return Series([self.values[n] for n in order],
                      [self.index[n] for n in order], self.name)

    def sort_index(self, ascending: bool = True) -> Series:
        order = _order([self.index], [ascending])
        return Series([self.values[n] for n in order],
                      [self.index[n] for n in order], self.name)

    def nlargest(self, n: int = 5) -> Series:
        return self.dropna().sort_values(ascending=False).head(n)

    def nsmallest(self, n: int = 5) -> Series:
        return self.dropna().sort_values().head(n)

    def head(self, n: int = 5) -> Series:
        return self[:n]

    def tail(self, n: int = 5) -> Series:
        return self[len(self.values) - n:] if n < len(self.values) else self

    def tolist(self) -> list[Any]:
        return list(self.values)

    to_list = tolist

    def to_dict(self) -> dict[Any, Any]:
        return dict(zip(self.index, self.values))

    def to_frame(self, name: Any = None) -> Frame:
        return Frame({name or self.name: self.values}, self.index)

    def reset_index(self, name: Any = None) -> Frame:
        keys = _index_columns(self)
        return Frame({**keys, name or self.name: self.values})

    def groupby(self, by: Series) -> _Groups:
        frame = Frame({"key": by.values, "value": self.values}, self.index)
        return _Groups(frame, ["key"], "value", [by.name], self.name)


def _divide(a: Any, b: Any) -> float:
    """Division as numpy does it: no error for zero."""
    if b == 0:
        return NAN if a == 0 or missing(a) else math.copysign(math.inf, a)
    return a / b


def _order(columns: list[list[Any]], ascending: list[bool]) -> list[int]:
    """Row numbers sorted by the columns, stably, missing values last."""
    order = list(range(len(columns[0])))
    for column, up in reversed(list(zip(columns, ascending))):
        present = [n for n in order if not missing(column[n])]
        absent = [n for n in order if missing(column[n])]
        present.sort(key=lambda n, c=column: c[n], reverse=not up)
        order = present + absent
    return order


def _index_columns(owner: Any) -> dict[Any, list[Any]]:
    """The index as columns, named as the grouping named them."""
    names = getattr(owner, "index_names", None) or ["index"]
    if len(names) > 1:
        return {name: [key[n] for key in owner.index]
                for n, name in enumerate(names)}
    return {names[0]: list(owner.index)}


class Frame:
    """A table: columns of equal length over one index."""

    def __init__(self, data: Mapping[Any, Any] | None = None,
                 index: Iterable[Any] | None = None):
        self.data: dict[Any, list[Any]] = {}
        for name, column in (data or {}).items():
            if isinstance(column, Series) and index is None:
                index = column.index
            self.data[name] = list(column)
        lengths = {len(c) for c in self.data.values()}
        if len(lengths) > 1:
            raise ValueError("All arrays must be of the same length")
        rows = lengths.pop() if lengths else 0
        self.index = list(index) if index is not None else list(range(rows))
        self.index_names: list[Any] | None = None

    # -- looking ----------------------------------------------------------

    def __len__(self) -> int:
        return len(self.index)

    @property
    def columns(self) -> list[Any]:
        return list(self.data)

    @property
    def shape(self) -> tuple[int, int]:
        return (len(self.index), len(self.data))

    @property
    def empty(self) -> bool:
        return not self.index or not self.data

    @property
    def iloc(self) -> _ByPlace:
        return _ByPlace(self)

    @property
    def loc(self) -> _ByLabel:
        return _ByLabel(self)

    def __contains__(self, name: Any) -> bool:
        return name in self.data

    def __iter__(self) -> Any:
        return iter(self.data)

    def __getitem__(self, key: Any) -> Any:
        if isinstance(key, Series):
            return self.take([n for n, yes in enumerate(key.values)
                              if yes is True])
        if isinstance(key, list):
            unknown = [k for k in key if k not in self.data]
            if unknown:
                raise KeyError(f"{unknown} not in index")
            return self._like({k: self.data[k] for k in key})
        if key not in self.data:
            raise KeyError(key)
        return Series(self.data[key], self.index, key)

    def __getattr__(self, name: str) -> Any:
        if not name.startswith("_") and name in self.__dict__.get("data", {}):
            return self[name]
        raise AttributeError(f"'DataFrame' object has no attribute {name!r}")

    def __setitem__(self, name: Any, column: Any) -> None:
        if isinstance(column, Series):
            if column.index != self.index:
                table = dict(zip(column.index, column.values))
                column = [table.get(k, NAN) for k in self.index]
            self.data[name] = list(column)
        elif isinstance(column, (list, tuple)):
            if len(column) != len(self.index):
                raise ValueError("Length of values does not match length of "
                                 "index")
            self.data[name] = list(column)
        else:
            self.data[name] = [column] * len(self.index)

    def _like(self, data: Mapping[Any, Any]) -> Frame:
        out = Frame(data, self.index)
        out.index_names = self.index_names
        return out

    def take(self, places: list[int]) -> Frame:
        out = Frame({c: [v[n] for n in places] for c, v in self.data.items()},
                    [self.index[n] for n in places])
        out.index_names = self.index_names
        return out

    def copy(self) -> Frame:
        return self._like(self.data)

    def head(self, n: int = 5) -> Frame:
        return self.take(list(range(len(self)))[:n])

    def tail(self, n: int = 5) -> Frame:
        return self.take(list(range(len(self)))[-n:] if n else [])

    # -- another table ----------------------------------------------------

    def assign(self, **columns: Any) -> Frame:
        out = self.copy()
        for name, column in columns.items():
            out[name] = column(out) if callable(column) else column
        return out

    def rename(self, columns: Mapping[Any, Any]) -> Frame:
        return self._like({columns.get(c, c): v
                           for c, v in self.data.items()})

    def drop(self, columns: Any) -> Frame:
        gone = columns if isinstance(columns, list) else [columns]
        return self._like({c: v for c, v in self.data.items()
                           if c not in gone})

    def dropna(self, subset: list[Any] | None = None) -> Frame:
        looked = [self.data[c] for c in (subset or self.data)]
        return self.take([n for n in range(len(self))
                          if not any(missing(c[n]) for c in looked)])

    def sort_values(self, by: Any, ascending: Any = True) -> Frame:
        names = by if isinstance(by, list) else [by]
        ways = ascending if isinstance(ascending, list) \
            else [ascending] * len(names)
        return self.take(_order([self[name].values for name in names], ways))

    def nlargest(self, n: int, columns: Any) -> Frame:
        return self.sort_values(columns, ascending=False).head(n)

    def nsmallest(self, n: int, columns: Any) -> Frame:
        return self.sort_values(columns).head(n)

    def reset_index(self, drop: bool = False) -> Frame:
        return Frame({**({} if drop else _index_columns(self)), **self.data})

    def set_index(self, name: Any) -> Frame:
        out = Frame({c: v for c, v in self.data.items() if c != name},
                    self.data[name])
        out.index_names = [name]
        return out

    def groupby(self, by: Any, as_index: bool = True) -> _Groups:
        names = by if isinstance(by, list) else [by]
        for name in names:
            if name not in self.data:
                raise KeyError(name)
        return _Groups(self, names, None, names, None, as_index)

    def _each(self, how: str) -> Series:
        kept = {c: v for c, v in self.data.items()
                if how in ("count", "nunique") or all(
                    isinstance(x, (int, float)) for x in _present(v))}
        return Series([_reduction(how)(_present(v)) for v in kept.values()],
                      list(kept))

    def sum(self, numeric_only: bool = False) -> Series:
        return self._each("sum")

    def mean(self, numeric_only: bool = False) -> Series:
        return self._each("mean")

    def count(self) -> Series:
        return self._each("count")

    def nunique(self) -> Series:
        return self._each("nunique")

    def to_dict(self, orient: str = "dict") -> Any:
        if orient == "records":
            return [{c: v[n] for c, v in self.data.items()}
                    for n in range(len(self))]
        if orient == "list":
            return {c: list(v) for c, v in self.data.items()}
        return {c: dict(zip(self.index, v)) for c, v in self.data.items()}


class _Groups:
    """``frame.groupby(...)``, with or without a column chosen."""

    def __init__(self, frame: Frame, by: list[Any], column: Any,
                 names: list[Any], label: Any = None, as_index: bool = True):
        self._frame, self._by, self._column = frame, by, column
        self._names, self._label = names, label
        self._as_index = as_index
        places: dict[Any, list[int]] = {}
        keys = [frame.data[name] for name in by]
        for n in range(len(frame)):
            parts = tuple(k[n] for k in keys)
            if not any(missing(p) for p in parts):
                places.setdefault(parts if len(by) > 1 else parts[0],
                                  []).append(n)
        self._places = {k: places[k] for k in sorted(places)}

    def __getitem__(self, column: Any) -> _Groups:
        for name in column if isinstance(column, list) else [column]:
            if name not in self._frame.data:
                raise KeyError(f"Column not found: {name}")
        return _Groups(self._frame, self._by, column, self._names, column,
                       self._as_index)

    def __iter__(self) -> Any:
        return iter((key, self._frame.take(places))
                    for key, places in self._places.items())

    def _reduce(self, column: Any, how: Any) -> list[Any]:
        values = self._frame.data[column]
        fn = how if callable(how) else None
        return [fn(Series([values[n] for n in places])) if fn
                else _reduction(how)(_present(values[n] for n in places))
                for places in self._places.values()]

    def _finish(self, out: Any) -> Any:
        out.index_names = list(self._names)
        return out if self._as_index else out.reset_index()

    def agg(self, how: Any = None, **named: tuple[Any, Any]) -> Any:
        keys = list(self._places)
        if named:
            return self._finish(Frame(
                {name: self._reduce(c, h) for name, (c, h) in named.items()}
                if self._column is None else
                {name: self._reduce(self._column, h)
                 for name, h in named.items()}, keys))
        if isinstance(how, Mapping):
            return self._finish(Frame({c: self._reduce(c, h)
                                       for c, h in how.items()}, keys))
        if isinstance(how, list):
            if self._column is None or isinstance(self._column, list):
                raise NotImplementedError("a list of aggregations over "
                                          "several columns")
            return self._finish(Frame({h: self._reduce(self._column, h)
                                       for h in how}, keys))
        if self._column is None or isinstance(self._column, list):
            chosen = self._column or [c for c in self._frame.data
                                      if c not in self._by]
            return self._finish(Frame({c: self._reduce(c, how)
                                       for c in chosen}, keys))
        return self._finish(Series(self._reduce(self._column, how), keys,
                                   self._label))

    def sum(self, numeric_only: bool = False) -> Any:
        return self.agg("sum")

    def mean(self, numeric_only: bool = False) -> Any:
        return self.agg("mean")

    def median(self) -> Any:
        return self.agg("median")

    def min(self) -> Any:
        return self.agg("min")

    def max(self) -> Any:
        return self.agg("max")

    def std(self) -> Any:
        return self.agg("std")

    def count(self) -> Any:
        return self.agg("count")

    def nunique(self) -> Any:
        return self.agg("nunique")

    def size(self) -> Any:
        return self._finish(Series([len(p) for p in self._places.values()],
                                   list(self._places), "size"
                                   if not self._as_index else None))

    def apply(self, fn: Callable[[Any], Any]) -> Any:
        if self._column is None:
            pieces = [self._frame.take(p) for p in self._places.values()]
        else:
            column = self._frame.data[self._column]
            pieces = [Series([column[n] for n in p], p, self._column)
                      for p in self._places.values()]
        return self._finish(Series([fn(piece) for piece in pieces],
                                   list(self._places), self._label))


# ---------------------------------------------------------------------------
# The two modules generated code may import
# ---------------------------------------------------------------------------

def to_datetime(values: Any) -> Any:
    if isinstance(values, Series):
        return values.map(lambda v: v if missing(v) else _date(v))
    return _date(values)


def _elementwise(fn: Callable[[float], Any]) -> Callable[[Any], Any]:
    def apply(values: Any) -> Any:
        if isinstance(values, Series):
            return values.map(lambda v: v if missing(v) else fn(v))
        if isinstance(values, (list, tuple)):
            return [fn(v) for v in values]
        return fn(values)
    return apply


def _reducing(name: str) -> Callable[[Any], Any]:
    def reduce(values: Any) -> Any:
        return _reduction(name)(_present(values))
    return reduce


def where(condition: Series, yes: Any, no: Any) -> Series:
    def at(side: Any, n: int) -> Any:
        return side.values[n] if isinstance(side, Series) else side
    return Series([at(yes, n) if flag is True else at(no, n)
                   for n, flag in enumerate(condition.values)],
                  condition.index)


def modules() -> dict[str, types.ModuleType]:
    """``pandas`` and ``numpy``, as generated code may import them."""
    pandas = types.ModuleType("pandas")
    vars(pandas).update(
        DataFrame=Frame, Series=Series, to_datetime=to_datetime,
        Timestamp=_date, isna=lambda v: v.isna() if isinstance(v, Series)
        else missing(v), notna=lambda v: v.notna() if isinstance(v, Series)
        else not missing(v), NA=None)
    numpy = types.ModuleType("numpy")
    vars(numpy).update(
        nan=NAN, inf=math.inf, pi=math.pi, where=where,
        abs=_elementwise(abs), sqrt=_elementwise(math.sqrt),
        log=_elementwise(math.log), exp=_elementwise(math.exp),
        floor=_elementwise(math.floor), ceil=_elementwise(math.ceil),
        sum=_reducing("sum"), mean=_reducing("mean"),
        median=_reducing("median"), min=_reducing("min"),
        max=_reducing("max"),
        round=lambda v, digits=0: (v.round(digits) if isinstance(v, Series)
                                   else round(v, digits)),
        percentile=lambda v, q: _quantile(_present(v), q / 100),
        quantile=lambda v, q: _quantile(_present(v), q),
        isnan=lambda v: v.isna() if isinstance(v, Series) else missing(v))
    return {"pandas": pandas, "numpy": numpy}


# ---------------------------------------------------------------------------
# Running code
# ---------------------------------------------------------------------------

#: The builtins generated code gets. There is no ``open``, ``eval``,
#: ``getattr``, ``input`` or ``print``.
BUILTINS = ("abs", "all", "any", "bool", "dict", "enumerate", "filter",
            "float", "int", "isinstance", "len", "list", "map", "max", "min",
            "range", "reversed", "round", "set", "sorted", "str", "sum",
            "tuple", "zip", "True", "False", "None", "ValueError",
            "KeyError", "Exception")
MAX_ROWS = 500


def plain(value: Any) -> Any:
    """A value as JSON has it: dates as text, missing values as null."""
    if missing(value):
        return None
    if isinstance(value, bool) or isinstance(value, (int, str)):
        return value
    if isinstance(value, float):
        if math.isinf(value):
            raise ValueError("the answer holds an infinite number")
        return value
    if isinstance(value, datetime.datetime):
        return (value.date().isoformat() if value.time() == datetime.time()
                else value.isoformat())
    if isinstance(value, (list, tuple, set)):
        return [plain(v) for v in value]
    if isinstance(value, dict):
        return {label(k): plain(v) for k, v in value.items()}
    raise TypeError(f"answer holds a {type(value).__name__}, which is not "
                    f"data")


def label(key: Any) -> str:
    return " / ".join(map(label, key)) if isinstance(key, tuple) \
        else str(plain(key))


def packed(answer: Any) -> dict[str, Any]:
    """An answer with its shape: one value, a column or a table."""
    if isinstance(answer, (Series, Frame)) and len(answer) > MAX_ROWS:
        raise ValueError(f"answer has {len(answer)} rows, and at most "
                         f"{MAX_ROWS} are returned; aggregate it")
    if isinstance(answer, Series):
        return {"kind": "column",
                "rows": [[label(k), plain(v)]
                         for k, v in zip(answer.index, answer.values)]}
    if isinstance(answer, Frame):
        if answer.index_names:
            answer = answer.reset_index()
        return {"kind": "table", "columns": [label(c) for c in answer.data],
                "rows": [[plain(v[n]) for v in answer.data.values()]
                         for n in range(len(answer))]}
    return {"kind": "value", "value": plain(answer)}


def run_code(code: str, table: Mapping[str, list[Any]]) -> dict[str, Any]:
    """Run code over ``df`` and return ``answer``, or why there is none."""
    allowed = modules()

    def importer(name: str, *args: Any, **kwargs: Any) -> types.ModuleType:
        if name not in allowed:
            raise ImportError(f"only pandas and numpy can be imported, not "
                              f"{name}")
        return allowed[name]

    names = {name: getattr(builtins, name) for name in BUILTINS
             if hasattr(builtins, name)}
    scope: dict[str, Any] = {
        "__builtins__": {**names, "__import__": importer},
        "df": Frame(table), "pd": allowed["pandas"], "np": allowed["numpy"]}
    printed = io.StringIO()
    try:
        with contextlib.redirect_stdout(printed):
            exec(compile(code, "<generated>", "exec"), scope)  # noqa: S102
        if printed.getvalue():
            return {"error": "the code printed something"}
        if "answer" not in scope:
            return {"error": "the code never set `answer`"}
        return {"answer": packed(scope["answer"])}
    except BaseException as exc:           # noqa: BLE001 - it is the reply
        return {"error": f"{type(exc).__name__}: {exc}"[:400]}


def limit(megabytes: int, seconds: int) -> None:
    """Cap memory and processor time, where the system has such limits.

    macOS refuses the first and Windows has neither, so the process that
    starts this one watches its memory as well.
    """
    try:
        import resource
    except ImportError:                    # Windows has none
        return
    size = megabytes * 1024 * 1024
    for kind, most in ((resource.RLIMIT_AS, size),
                       (resource.RLIMIT_CPU, seconds)):
        try:
            resource.setrlimit(kind, (most, most))
        except (OSError, ValueError):
            pass


def serve() -> int:
    """Read one request, give everything else up, and answer it."""
    request = json.loads(sys.stdin.readline())
    here = os.path.dirname(os.path.abspath(__file__))
    beside = os.path.join(os.path.dirname(here), "confine.py")
    spec = importlib.util.spec_from_file_location("confine", beside)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    limit(request["megabytes"], request["seconds"])
    module.confine(os.getcwd(), os.getcwd())
    sys.stdout.write(json.dumps(run_code(request["code"], request["table"]))
                     + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(serve())
