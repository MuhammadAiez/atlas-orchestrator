"""Read a plan from Microsoft Project's XML or from Primavera P6, and write one
back with other links.

Three formats: the XML that Microsoft Project saves, Primavera's XER, and
Primavera's XML. Each is read as its program would schedule it: a lag counts in
the calendar that the program uses for it, and a day that ends at 16:59 in
Primavera's XML ends at five. What cannot be followed is said in the plan's
``notes`` and not guessed.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping
from xml.etree import ElementTree as ET

from .critpath_plan import (ALWAYS, CENTURY, DAY, EPOCH, STANDARD, Link, Plan,
                            PlanError, Spans, Task, Week, day_of, minutes,
                            moment, spans)

MSPDI = "http://schemas.microsoft.com/project"
BIGGEST = 256 * 1024 * 1024
#: Durations and lags that run on at night: elapsed minutes, hours, days, ...
ELAPSED = {4, 6, 8, 10, 12, 20, 36, 38, 40, 42, 44}
_PERCENT = {19, 20}
_TRADE = re.compile(r"trade|crew|subcontract|discipline|contractor", re.I)


class _Builder(ET.TreeBuilder):
    def doctype(self, name: str, pubid: str, system: str) -> None:
        raise PlanError("the file declares a document type, which no plan "
                        "needs and which can make a small file enormous")


def _parsed(data: bytes) -> ET.Element:
    parser = ET.XMLParser(target=_Builder(insert_comments=True,
                                          insert_pis=True))
    try:
        parser.feed(data)
        return parser.close()
    except ET.ParseError as exc:
        raise PlanError(f"the file is not whole XML: {exc}") from None


class PlanFile:
    """A file and the plan in it. ``write`` gives the same file with other
    links and dates; everything that is not named stays as it was."""

    kind = ""
    plan: Plan
    #: Which of several projects in the file was asked for.
    asked = ""

    def write(self, links: Mapping[str, list[Link]],
              dates: Mapping[str, tuple[int, int]]) -> bytes:
        raise NotImplementedError


def load(path: Path, project: str = "") -> PlanFile:
    """The plan in a file, whichever of the three it is."""
    try:
        size = path.stat().st_size
        if size > BIGGEST:
            raise PlanError(f"{path.name} is {size >> 20} MB, and "
                            f"{BIGGEST >> 20} MB is the most that is read")
        data = path.read_bytes()
    except OSError as exc:
        raise PlanError(f"{path} cannot be read: {exc.strerror}") from None
    return loads(data, path.name, project)


def loads(data: bytes, name: str = "the file", project: str = "") -> PlanFile:
    try:
        found = _loads(data, name, project)
    except (KeyError, ValueError, TypeError, AttributeError, IndexError,
            StopIteration, OverflowError, RecursionError) as exc:
        raise PlanError(f"{name} is damaged, or not as its program writes "
                        f"it ({type(exc).__name__}: {exc})") from None
    found.asked = project
    return found


def _loads(data: bytes, name: str, project: str) -> PlanFile:
    if data.startswith(b"ERMHDR"):
        return Xer(data, project)
    if data.startswith(b"\xd0\xcf\x11\xe0"):
        raise PlanError(f"{name} is in Microsoft Project's own format. Open "
                        f"it there, and save it as XML: File, Save As, XML "
                        f"Format")
    if data.lstrip(b"\xef\xbb\xbf \r\n\t")[:1] != b"<" \
            and data[:2] not in (b"\xff\xfe", b"\xfe\xff"):
        raise PlanError(f"{name} is not a plan that is read here. It has to "
                        f"be Microsoft Project's XML, or Primavera's XER or "
                        f"XML")
    root = _parsed(data)
    if root.tag == f"{{{MSPDI}}}Project":
        return MicrosoftXml(root)
    if root.tag.endswith("}APIBusinessObjects"):
        return PrimaveraXml(root, project)
    raise PlanError(f"{name} is XML, and not a plan: it begins with "
                    f"<{root.tag.rpartition('}')[2]}>")


# ---------------------------------------------------------------------------
# What the formats share
# ---------------------------------------------------------------------------

def _when(text: str | None) -> int | None:
    if not text or text.startswith("NA"):
        return None
    try:
        found = datetime.fromisoformat(text.strip()[:19].replace("T", " "))
    except ValueError:
        raise PlanError(f"{text!r} is not a date and time") from None
    return minutes(found) if found.year > 1984 else None


def _clock(text: str) -> int:
    hours, _, rest = text.strip().partition(":")
    try:
        return int(hours) * 60 + int(rest[:2])
    except ValueError:
        raise PlanError(f"{text!r} is not a time of day") from None


def _hours(text: str | None) -> int | None:
    try:
        return round(float(text) * 60) if text else None
    except ValueError:
        raise PlanError(f"{text!r} is not a number of hours") from None


def _open_plan(name: str, start: int | None, tasks: dict[str, Task],
               as_of: int | None, notes: list[str]) -> Plan:
    if not tasks:
        raise PlanError("there are no tasks in the plan")
    began = [t.began for t in tasks.values() if t.began is not None]
    if start is None:
        start = min(began + [t.start for t in tasks.values()
                             if t.start is not None], default=None)
    if start is None:
        raise PlanError("the plan does not say when it starts")
    if as_of is None and began:
        as_of = max(began + [t.ended for t in tasks.values()
                             if t.ended is not None])
        notes.append(f"the file has no status date, so its newest actual "
                     f"date, {moment(as_of):%Y-%m-%d}, is taken for it")
    return Plan(name, min([start, *began]), tasks, as_of, notes=notes)


def _promise(plan: Plan) -> None:
    """The finish of the baseline, or of the plan where there is none."""
    for name in ("finish", "promised"):
        found = [getattr(t, name) for t in plan.tasks.values()]
        plan.target = max((f for f in found if f is not None),
                          default=plan.target)


def _worked(week: Week, start: int, end: int) -> int:
    """The working minutes between two moments, a day at a time."""
    total = 0
    for day in range(start // DAY, end // DAY + 1):
        for a, b in week.on(day):
            total += max(0, min(end, day * DAY + b) - max(
                start, day * DAY + a))
    return total


def _measured(task: Task) -> None:
    """For a task that is done, how long it took in working minutes."""
    if task.ended is not None and task.began is not None:
        task.work = _worked(task.week, task.began, task.ended)
        task.left = 0


# ---------------------------------------------------------------------------
# Microsoft Project
# ---------------------------------------------------------------------------

_AFTER_LINKS = {"ActualWorkProtected", "ActualOvertimeWorkProtected",
                "ExtendedAttribute", "Baseline", "OutlineCode",
                "IsPublished", "StatusManager", "CommitmentStart",
                "CommitmentFinish", "CommitmentType", "TimephasedData"}
_MS_KIND = {"0": "FF", "1": "FS", "2": "SF", "3": "SS"}


class MicrosoftXml(PlanFile):
    kind = "Microsoft Project XML"

    def __init__(self, root: ET.Element):
        self.root = root
        self.notes: list[str] = []
        self.weeks: dict[str, Week] = {}
        self.calendars = {self._get(c, "UID"): c
                          for c in root.iterfind(f"{self._n('Calendars')}/"
                                                 f"{self._n('Calendar')}")}
        default = self._week(self._get(root, "CalendarUID")) or STANDARD
        self.both: dict[tuple[int, int], Week] = {}
        self.elements: dict[str, ET.Element] = {}
        crews, weeks = self._crews()
        tasks: dict[str, Task] = {}
        parents: list[tuple[int, str, str]] = []
        children: dict[str, list[str]] = {}
        links: list[tuple[str, ET.Element]] = []
        names: dict[str, str] = {}
        for item in root.iterfind(f"{self._n('Tasks')}/{self._n('Task')}"):
            uid = self._get(item, "UID")
            level = int(self._get(item, "OutlineLevel") or 0)
            if self._get(item, "IsNull") == "1" or uid == "0":
                continue
            while parents and parents[-1][0] >= level:
                parents.pop()
            name = " ".join(self._get(item, "Name").split())
            names[uid] = name
            if self._get(item, "Active") == "0":
                self.notes.append(f"{name!r} is inactive and left out")
                continue
            if self._get(item, "ExternalTask") == "1":
                self.notes.append(f"{name!r} is in another file and left out")
                continue
            for _, above, _ in parents:
                children.setdefault(above, []).append(uid)
            links += [(uid, link) for link in item.iterfind(
                self._n("PredecessorLink"))]
            if self._get(item, "Summary") == "1":
                parents.append((level, uid, name))
                children.setdefault(uid, [])
                continue
            self.elements[uid] = item
            tasks[uid] = self._task(item, uid, name, default, crews, weeks,
                                    " / ".join(p[2] for p in parents))
        for uid, link in links:
            self._link(uid, link, tasks, children, names)
        self.plan = _open_plan(
            self._get(root, "Title") or self._get(root, "Name") or "Project",
            _when(self._get(root, "StartDate")), tasks,
            _when(self._get(root, "StatusDate")), self.notes)
        self.plan.week = default
        _promise(self.plan)

    @staticmethod
    def _n(name: str) -> str:
        return f"{{{MSPDI}}}{name}"

    def _get(self, item: ET.Element, name: str) -> str:
        return (item.findtext(self._n(name)) or "").strip()

    def _duration(self, text: str) -> int | None:
        if not text:
            return None
        found = re.fullmatch(r"P(?:T(?:(\d+)H)?(?:(\d+)M)?(?:([\d.]+)S)?)",
                             text)
        if not found:
            raise PlanError(f"{text!r} is not a duration")
        hours, mins, secs = (float(p or 0) for p in found.groups())
        return round(hours * 60 + mins + secs / 60)

    # -- calendars ---------------------------------------------------------

    def _times(self, item: ET.Element) -> Spans:
        if self._get(item, "DayWorking") != "1":
            return []
        found = [(self._get(t, "FromTime"), self._get(t, "ToTime"))
                 for t in item.iter(self._n("WorkingTime"))]
        return spans((_clock(a), _clock(b)) for a, b in found if a and b)

    def _week(self, uid: str, seen: tuple[str, ...] = ()) -> Week | None:
        if uid not in self.calendars or uid in seen:
            return None
        if uid in self.weeks:
            return self.weeks[uid]
        item = self.calendars[uid]
        base = self._week(self._get(item, "BaseCalendarUID"), (*seen, uid))
        base = base or STANDARD
        week = Week(self._get(item, "Name") or base.name, list(base.days),
                    dict(base.exceptions), list(base.weeks))
        for day in item.iterfind(f"{self._n('WeekDays')}/"
                                 f"{self._n('WeekDay')}"):
            kind = int(self._get(day, "DayType") or 0)
            if kind:
                week.days[(kind - 2) % 7] = self._times(day)
            else:
                self._except(week, day)
        for one in item.iterfind(f"{self._n('Exceptions')}/"
                                 f"{self._n('Exception')}"):
            self._except(week, one)
        for other in item.iterfind(f"{self._n('WorkWeeks')}/"
                                   f"{self._n('WorkWeek')}"):
            period = self._period(other)
            if period:
                days = list(week.days)
                for day in other.iter(self._n("WeekDay")):
                    days[(int(self._get(day, "DayType") or 2) - 2) % 7] = \
                        self._times(day)
                week.weeks.append((*period, days))
        self.weeks[uid] = week
        return week

    def _period(self, item: ET.Element) -> tuple[int, int] | None:
        period = item.find(self._n("TimePeriod"))
        if period is None:
            return None
        first = _when(self._get(period, "FromDate"))
        last = _when(self._get(period, "ToDate"))
        if first is None or last is None or last < first:
            return None
        return first // DAY, last // DAY

    def _except(self, week: Week, item: ET.Element) -> None:
        period = self._period(item)
        if not period:
            return
        first, last = period[0], min(period[1], period[0] + CENTURY)
        times = self._times(item)
        kind = self._get(item, "Type") or "1"
        every = max(1, int(self._get(item, "Period") or 1))
        if kind in ("1", "7", "8", "9"):
            days: Iterable[int] = range(first, last + 1, every)
        elif kind == "6":                   # some days of some weeks
            bits = int(self._get(item, "DaysOfWeek") or 0)
            sunday = first - (first + EPOCH.weekday() + 1) % 7
            days = [d for d in range(first, last + 1)
                    if (d - sunday) // 7 % every == 0
                    and bits >> (d - sunday) % 7 & 1]
        elif kind == "2":                   # a day of each year
            month = int(self._get(item, "Month") or 0) + 1
            number = int(self._get(item, "MonthDay") or 1)
            years = {moment(d * DAY).year for d in (first, last)}
            days = []
            for year in range(min(years), max(years) + 1):
                try:
                    day = day_of(date(year, month, number))
                except ValueError:
                    continue
                if first <= day <= last:
                    days.append(day)
        else:
            self.notes.append(f"calendar {week.name!r} has the exception "
                              f"{self._get(item, 'Name')!r}, which comes "
                              f"again in a way that is not read here")
            return
        for day in days:
            week.exceptions[day] = times

    def _together(self, one: Week, two: Week) -> Week:
        if one is two:
            return one
        return self.both.setdefault((id(one), id(two)), one.both(two))

    # -- tasks -------------------------------------------------------------

    def _crews(self) -> tuple[dict[str, list[str]], dict[str, Week]]:
        """Who works on each task, and in which week they do."""
        names, weeks = {}, {}
        for item in self.root.iterfind(f"{self._n('Resources')}/"
                                       f"{self._n('Resource')}"):
            uid = self._get(item, "UID")
            if self._get(item, "Type") in ("", "1") and self._get(
                    item, "Name"):
                names[uid] = " ".join(self._get(item, "Name").split())
                found = self._week(self._get(item, "CalendarUID"))
                if found:
                    weeks[uid] = found
        crews: dict[str, list[str]] = {}
        when: dict[str, Week] = {}
        for item in self.root.iterfind(f"{self._n('Assignments')}/"
                                       f"{self._n('Assignment')}"):
            uid = self._get(item, "TaskUID")
            who = self._get(item, "ResourceUID")
            if who in names and names[who] not in crews.setdefault(uid, []):
                crews[uid].append(names[who])
                if who in weeks:
                    when.setdefault(uid, weeks[who])
        return crews, when

    def _task(self, item: ET.Element, uid: str, name: str, default: Week,
              crews: Mapping[str, list[str]], weeks: Mapping[str, Week],
              group: str) -> Task:
        def get(field: str) -> str:
            return self._get(item, field)
        own = self._week(get("CalendarUID"))
        week = own or weeks.get(uid, default)
        if own and uid in weeks and get("IgnoreResourceCalendar") != "1":
            week = self._together(own, weeks[uid])
        if int(get("DurationFormat") or 7) in ELAPSED:
            week = ALWAYS
        task = Task(uid, name, self._duration(get("Duration")) or 0, week,
                    get("ID"), trades=tuple(crews.get(uid, ())), group=group,
                    start=_when(get("Start")), finish=_when(get("Finish")),
                    began=_when(get("ActualStart")),
                    ended=_when(get("ActualFinish")))
        if task.began is not None:
            task.left = self._duration(get("RemainingDuration"))
        for baseline in item.iterfind(self._n("Baseline")):
            if self._get(baseline, "Number") in ("", "0"):
                task.planned = self._duration(self._get(baseline, "Duration"))
                task.promised = _when(self._get(baseline, "Finish"))
        _measured(task)
        when, kind = _when(get("ConstraintDate")), get("ConstraintType")
        if get("Manual") == "1":
            task.not_before = task.start
        elif when is not None and kind in ("2", "4"):
            task.not_before = when
        elif when is not None and kind in ("3", "6"):
            task.done_not_before = when
        if when is not None and kind in ("2", "5"):
            task.late_start = when
        if when is not None and kind in ("3", "7"):
            task.late_finish = when
        deadline = _when(get("Deadline"))
        if deadline is not None:
            task.late_finish = min(deadline, task.late_finish or deadline)
        return task

    def _link(self, uid: str, item: ET.Element, tasks: dict[str, Task],
              children: Mapping[str, list[str]], names: Mapping[str, str],
              ) -> None:
        before = self._get(item, "PredecessorUID")
        kind = _MS_KIND.get(self._get(item, "Type") or "1", "FS")
        lag = float(self._get(item, "LinkLag") or 0)
        unit = int(self._get(item, "LagFormat") or 7)
        if self._get(item, "CrossProject") == "1":
            self.notes.append(f"{names[uid]!r} waits for a task in another "
                              f"file, which is not followed")
            return
        firsts = [b for b in children.get(before, [before]) if b in tasks]
        thens = [t for t in children.get(uid, [uid]) if t in tasks]
        if not firsts:
            return                          # an inactive one, or an empty one
        if before in children and kind[0] == "S":
            firsts = [min(firsts, key=lambda b: tasks[b].start or 0)]
        for then in thens:
            for first in firsts:
                if first == then:
                    continue
                size = tasks[first].work * lag / 100 if unit in _PERCENT \
                    else lag / 10
                tasks[then].links.append(Link(first, kind, round(size),
                                              unit in ELAPSED))

    # -- writing -----------------------------------------------------------

    def write(self, links: Mapping[str, list[Link]],
              dates: Mapping[str, tuple[int, int]]) -> bytes:
        root = _parsed(ET.tostring(self.root))
        for item in root.iterfind(f"{self._n('Tasks')}/{self._n('Task')}"):
            uid = self._get(item, "UID")
            if uid in links:
                self._relink(item, self.plan.tasks[uid], links[uid])
            if uid in dates:
                for name, value in zip(("Start", "Finish"), dates[uid]):
                    for field in (name, "Early" + name):
                        found = item.find(self._n(field))
                        if found is not None:
                            found.text = moment(value).isoformat()
        end = root.find(self._n("FinishDate"))
        if end is not None and dates:
            end.text = moment(max(
                dates[i][1] if i in dates else t.finish or 0
                for i, t in self.plan.tasks.items())).isoformat()
        ET.register_namespace("", MSPDI)
        return ET.tostring(root, "UTF-8", xml_declaration=True)

    def _relink(self, item: ET.Element, task: Task, links: list[Link]) -> None:
        gone = [k for k in task.links if k not in links]
        for link in item.findall(self._n("PredecessorLink")):
            if self._get(link, "PredecessorUID") in {g.before for g in gone}:
                item.remove(link)
        names = [c.tag.rpartition("}")[2] if isinstance(c.tag, str) else ""
                 for c in item]
        at = next((n for n, name in enumerate(names)
                   if name in _AFTER_LINKS), len(names))
        kinds = {v: k for k, v in _MS_KIND.items()}
        for link in links:
            if link in task.links:
                continue
            new = ET.Element(self._n("PredecessorLink"))
            for name, value in (
                    ("PredecessorUID", link.before),
                    ("Type", kinds[link.kind]), ("CrossProject", "0"),
                    ("LinkLag", str(link.lag * 10)),
                    ("LagFormat", "8" if link.elapsed else "7")):
                ET.SubElement(new, self._n(name)).text = value
            item.insert(at, new)
            at += 1


# ---------------------------------------------------------------------------
# Primavera
# ---------------------------------------------------------------------------

_KINDS = {"PR_FS": "FS", "PR_SS": "SS", "PR_FF": "FF", "PR_SF": "SF",
          "Finish to Start": "FS", "Start to Start": "SS",
          "Finish to Finish": "FF", "Start to Finish": "SF"}
#: Which way a constraint pulls: the start or finish, not before or not after.
_LIMITS = {
    "CS_MSO": ("not_before", "late_start"),
    "CS_MANDSTART": ("not_before", "late_start"),
    "CS_MSOA": ("not_before",), "CS_MSOB": ("late_start",),
    "CS_MEO": ("done_not_before", "late_finish"),
    "CS_MANDFIN": ("done_not_before", "late_finish"),
    "CS_MEOA": ("done_not_before",), "CS_MEOB": ("late_finish",),
    "Start On": ("not_before", "late_start"),
    "Mandatory Start": ("not_before", "late_start"),
    "Start On or After": ("not_before",),
    "Start On or Before": ("late_start",),
    "Finish On": ("done_not_before", "late_finish"),
    "Mandatory Finish": ("done_not_before", "late_finish"),
    "Finish On or After": ("done_not_before",),
    "Finish On or Before": ("late_finish",)}
#: Activities that stretch between others and hold nothing up.
_SPANNING = {"TT_LOE", "TT_WBS", "Level of Effort", "WBS Summary"}
_LAG_BY = {"rcal_Predecessor": "before", "rcal_Successor": "after",
           "rcal_ProjDefault": "project", "rcal_24Hour": "always",
           "Predecessor Activity Calendar": "before",
           "Successor Activity Calendar": "after",
           "Project Default Calendar": "project", "24 Hour Calendar": "always"}


def _limit(task: Task, kind: str, text: str) -> None:
    when = _when(text)
    for name in _LIMITS.get(kind, ()) if when is not None else ():
        setattr(task, name, when)


def _choose(found: Mapping[str, str], wanted: str) -> str:
    """The one project in a file, or the one that was asked for."""
    if wanted:
        for ident, name in found.items():
            if name == wanted:
                return ident
        raise PlanError(f"there is no project {wanted!r} in the file, which "
                        f"has: {', '.join(sorted(found.values()))}")
    if len(found) > 1:
        raise PlanError(f"the file has {len(found)} projects. Say which with "
                        f"--project: {', '.join(sorted(found.values()))}")
    if not found:
        raise PlanError("there is no project in the file")
    return next(iter(found))


class Xer(PlanFile):
    kind = "Primavera XER"

    def __init__(self, data: bytes, project: str = ""):
        try:
            self.coding, text = "utf-8", data.decode("utf-8")
        except UnicodeDecodeError:
            self.coding, text = "cp1252", data.decode("cp1252", "replace")
        self.newline = "\r\n" if "\r\n" in text else "\n"
        self.lines = text.split(self.newline)
        self.tables: dict[str, list[dict[str, str]]] = {}
        rows, names = [], []
        for number, line in enumerate(self.lines):
            mark, _, rest = line.partition("\t")
            values = rest.split("\t")
            if mark == "%T":
                rows = self.tables.setdefault(values[0].strip(), [])
            elif mark == "%F":
                names = [v.strip() for v in values]
            elif mark == "%R":
                row = dict(zip(names, values))
                row["#"] = str(number)
                rows.append(row)
        get = self.tables.get
        projects = {r["proj_id"]: r.get("proj_short_name", "")
                    for r in get("PROJECT", [])}
        used = {r["proj_id"] for r in get("TASK", [])}
        ident = _choose({i: n for i, n in projects.items() if i in used},
                        project)
        about = next(r for r in get("PROJECT", []) if r["proj_id"] == ident)
        notes: list[str] = []
        self.weeks: dict[str, Week] = {}
        for row in get("CALENDAR", []):
            self.weeks[row["clndr_id"]] = _xer_week(
                row.get("clndr_name", ""), row.get("clndr_data", ""))
        default = self.weeks.get(about.get("clndr_id", "")) or next(
            (self.weeks[r["clndr_id"]] for r in get("CALENDAR", [])
             if r.get("default_flag") == "Y"), STANDARD)
        crews, weeks = self._crews(notes)
        groups = self._groups()
        tasks: dict[str, Task] = {}
        for row in get("TASK", []):
            if row["proj_id"] != ident:
                continue
            if row.get("task_type") in _SPANNING:
                notes.append(f"{row.get('task_code')} stretches between "
                             f"others, and is left out")
                continue
            uid = row["task_id"]
            week = self.weeks.get(row.get("clndr_id", ""), default)
            if row.get("task_type") == "TT_Rsrc":
                week = weeks.get(uid, week)
            target = _hours(row.get("target_drtn_hr_cnt")) or 0
            began = _when(row.get("act_start_date"))
            task = Task(
                uid, " ".join(row.get("task_name", "").split()), target,
                week, row.get("task_code", ""), trades=crews.get(uid, ()),
                group=groups.get(row.get("wbs_id", ""), ""), began=began,
                ended=_when(row.get("act_end_date")), planned=target,
                left=_hours(row.get("remain_drtn_hr_cnt")),
                start=_when(row.get("early_start_date")) or began,
                finish=_when(row.get("early_end_date")) or _when(
                    row.get("act_end_date")),
                promised=_when(row.get("target_end_date")))
            _measured(task)
            _limit(task, row.get("cstr_type", ""), row.get("cstr_date", ""))
            _limit(task, row.get("cstr_type2", ""), row.get("cstr_date2", ""))
            tasks[uid] = task
        for row in get("TASKPRED", []):
            _p6_link(tasks, row["task_id"], row["pred_task_id"],
                     row.get("pred_type", ""), row.get("lag_hr_cnt"), notes)
        options = next((r for r in get("SCHEDOPTIONS", [])
                        if r.get("proj_id") == ident), {})
        plan = _open_plan(
            about.get("proj_short_name") or "Project",
            _when(about.get("plan_start_date")), tasks,
            _when(about.get("last_recalc_date")), notes)
        _p6_plan(plan, default, options.get(
            "sched_calendar_on_relationship_lag", ""))
        self.project = ident
        self.plan = plan

    def _crews(self, notes: list[str]) -> tuple[dict[str, tuple[str, ...]],
                                                dict[str, Week]]:
        people = {r["rsrc_id"]: r for r in self.tables.get("RSRC", [])
                  if r.get("rsrc_type") != "RT_Mat"}
        crews: dict[str, tuple[str, ...]] = {}
        weeks: dict[str, Week] = {}
        for row in self.tables.get("TASKRSRC", []):
            who = people.get(row.get("rsrc_id", ""))
            uid = row["task_id"]
            if who and who["rsrc_name"] not in crews.get(uid, ()):
                crews[uid] = (*crews.get(uid, ()), who["rsrc_name"])
                week = self.weeks.get(who.get("clndr_id", ""))
                if week:
                    weeks.setdefault(uid, week)
        if not crews:                       # then an activity code may say
            kinds = {r["actv_code_type_id"]: r.get("actv_code_type", "")
                     for r in self.tables.get("ACTVTYPE", [])}
            codes = {r["actv_code_id"]: r.get("actv_code_name", "")
                     for r in self.tables.get("ACTVCODE", [])}
            for row in self.tables.get("TASKACTV", []):
                kind = kinds.get(row.get("actv_code_type_id", ""), "")
                name = codes.get(row.get("actv_code_id", ""))
                if name and _TRADE.search(kind):
                    crews[row["task_id"]] = (name,)
            if crews:
                notes.append("no resources are assigned, so the trades are "
                             "taken from an activity code")
        return crews, weeks

    def _groups(self) -> dict[str, str]:
        rows = {r["wbs_id"]: r for r in self.tables.get("PROJWBS", [])}
        found = {}
        for ident in rows:
            names: list[str] = []
            at, seen = ident, set()
            while at in rows and at not in seen:
                seen.add(at)
                if rows[at].get("proj_node_flag") != "Y":
                    names.append(rows[at].get("wbs_name", ""))
                at = rows[at].get("parent_wbs_id", "")
            found[ident] = " / ".join(reversed(names))
        return found

    def write(self, links: Mapping[str, list[Link]],
              dates: Mapping[str, tuple[int, int]]) -> bytes:
        lines: list[str | None] = list(self.lines)
        rows = self.tables.get("TASKPRED", [])
        number = max((int(r["task_pred_id"]) for r in rows), default=0)
        last = max((int(r["#"]) for r in rows), default=0)
        header = self._names("TASKPRED")
        kinds = {v: k for k, v in _KINDS.items() if k.startswith("PR_")}
        added = []
        for uid, new in links.items():
            old = self.plan.tasks[uid].links
            gone = {k.before for k in old if k not in new}
            for row in rows:
                if row["task_id"] == uid and row["pred_task_id"] in gone:
                    lines[int(row["#"])] = None
            for link in new:
                if link in old:
                    continue
                number += 1
                made = {"task_pred_id": str(number), "task_id": uid,
                        "pred_task_id": link.before, "proj_id": self.project,
                        "pred_proj_id": self.project,
                        "pred_type": kinds[link.kind],
                        "lag_hr_cnt": f"{link.lag / 60:g}"}
                added.append("%R\t" + "\t".join(made.get(h, "")
                                                for h in header))
        names = self._names("TASK")
        for row in self.tables["TASK"]:
            if row["task_id"] in dates:
                for name, value in zip(("early_start_date", "early_end_date"),
                                       dates[row["task_id"]]):
                    row = {**row, name: f"{moment(value):%Y-%m-%d %H:%M}"}
                lines[int(row["#"])] = "%R\t" + "\t".join(
                    row.get(n, "") for n in names)
        if added and not rows:
            raise PlanError("the file has no links at all to add to")
        text = []
        for n, line in enumerate(lines):
            if line is not None:
                text.append(line)
            if n == last:
                text += added
        return self.newline.join(text).encode(self.coding, "replace")

    def _names(self, table: str) -> list[str]:
        inside = False
        for line in self.lines:
            mark, _, rest = line.partition("\t")
            if mark == "%T":
                inside = rest.strip() == table
            elif mark == "%F" and inside:
                return [v.strip() for v in rest.split("\t")]
        return []


def _p6_link(tasks: dict[str, Task], uid: str, before: str, kind: str,
             lag: str | None, notes: list[str]) -> None:
    if uid not in tasks:
        return
    if before not in tasks:
        notes.append(f"{tasks[uid].code} waits for something that is not in "
                     f"this plan, which is not followed")
        return
    tasks[uid].links.append(Link(before, _KINDS.get(kind, "FS"),
                                 _hours(lag) or 0))


def _p6_plan(plan: Plan, week: Week, lag_by: str) -> None:
    plan.week = week
    plan.lag_by = _LAG_BY.get(lag_by, "before")
    if plan.lag_by == "always":
        for task in plan.tasks.values():
            task.links = [Link(k.before, k.kind, k.lag, True)
                          for k in task.links]
        plan.lag_by = "before"
    for task in plan.tasks.values():
        if task.began is None:
            task.left = None
    _promise(plan)


def _groups_of(text: str) -> Iterator[tuple[str, str, Any]]:
    """The nested brackets of Primavera's calendars: each a name, some
    values, and more brackets."""
    at = 0

    def take(mark: str) -> None:
        nonlocal at
        while at < len(text) and text[at] in " \r\n\t\x7f":
            at += 1
        if text[at:at + 1] != mark:
            raise PlanError(f"a calendar cannot be read at "
                            f"{text[at:at + 20]!r}")
        at += 1

    def inside() -> str:
        nonlocal at
        end = min((i for i in (text.find("(", at), text.find(")", at))
                   if i >= 0), default=len(text))
        found, at = text[at:end], end
        return found.strip()

    def group(depth: int) -> tuple[str, str, list[Any]]:
        nonlocal at
        if depth > 12:
            raise PlanError("a calendar is nested too deeply")
        take("(")
        name = inside().rpartition("|")[2]
        take("(")
        values = inside()
        take(")")
        take("(")
        found = []
        while True:
            while at < len(text) and text[at] in " \r\n\t\x7f":
                at += 1
            if text[at:at + 1] != "(":
                break
            found.append(group(depth + 1))
        take(")")
        take(")")
        return name, values, found
    if text.strip():
        yield group(0)


def _xer_week(name: str, data: str) -> Week:
    week = Week(name, [[] for _ in range(7)])

    def times(found: list[Any]) -> Spans:
        out = []
        for _, values, _ in found:
            parts = values.split("|")
            given = dict(zip(parts[::2], parts[1::2]))
            if "s" in given and "f" in given:
                end = _clock(given["f"])
                out.append((_clock(given["s"]), end + (end % 60 == 59)))
        return spans(out)
    any_ = False
    for _, _, parts in _groups_of(data):
        for part, _, days in parts:
            for number, (label, values, found) in enumerate(days):
                if part == "DaysOfWeek" and label.isdigit():
                    any_ = True
                    week.days[(int(label) - 2) % 7] = times(found)
                elif part == "Exceptions":
                    serial = values.split("|")[1] if "|" in values else ""
                    if serial.isdigit():
                        day = date(1899, 12, 30) + timedelta(int(serial))
                        week.exceptions[day_of(day)] = times(found)
    return week if any_ else Week(name, list(STANDARD.days), week.exceptions)


class PrimaveraXml(PlanFile):
    kind = "Primavera XML"
    _DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday",
             "Saturday", "Sunday")

    def __init__(self, root: ET.Element, project: str = ""):
        self.root = root
        self.space = root.tag.rpartition("}")[0] + "}"
        projects = {self._get(p, "ObjectId"): self._get(p, "Id")
                    for p in root.iterfind(self.space + "Project")}
        self.project = _choose(projects, project)
        about = next(p for p in root.iterfind(self.space + "Project")
                     if self._get(p, "ObjectId") == self.project)
        notes: list[str] = []
        self.weeks = {self._get(c, "ObjectId"): self._week(c)
                      for c in [*root.iterfind(self.space + "Calendar"),
                                *about.iterfind(self.space + "Calendar")]}
        default = self.weeks.get(
            self._get(about, "ActivityDefaultCalendarObjectId"), STANDARD)
        people = {self._get(r, "ObjectId"): r
                  for r in root.iterfind(self.space + "Resource")
                  if self._get(r, "ResourceType") != "Material"}
        crews: dict[str, tuple[str, ...]] = {}
        weeks: dict[str, Week] = {}
        for item in about.iterfind(self.space + "ResourceAssignment"):
            who = people.get(self._get(item, "ResourceObjectId"))
            uid = self._get(item, "ActivityObjectId")
            if who is not None and self._get(who, "Name") not in crews.get(
                    uid, ()):
                crews[uid] = (*crews.get(uid, ()), self._get(who, "Name"))
                week = self.weeks.get(self._get(who, "CalendarObjectId"))
                if week:
                    weeks.setdefault(uid, week)
        groups = self._groups(about)
        tasks: dict[str, Task] = {}
        for item in about.iterfind(self.space + "Activity"):
            if self._get(item, "Type") in _SPANNING:
                notes.append(f"{self._get(item, 'Id')} stretches between "
                             f"others, and is left out")
                continue
            task = self._task(item, default, crews, weeks, groups)
            tasks[task.ident] = task
        for item in about.iterfind(self.space + "Relationship"):
            _p6_link(tasks, self._get(item, "SuccessorActivityObjectId"),
                     self._get(item, "PredecessorActivityObjectId"),
                     self._get(item, "Type"), self._get(item, "Lag"), notes)
        plan = _open_plan(
            self._get(about, "Name") or self._get(about, "Id"),
            _when(self._get(about, "PlannedStartDate")), tasks,
            _when(self._get(about, "DataDate")), notes)
        _p6_plan(plan, default, self._get(about, "RelationshipLagCalendar"))
        self.plan = plan

    def _get(self, item: ET.Element, name: str) -> str:
        return (item.findtext(self.space + name) or "").strip()

    def _times(self, item: ET.Element) -> Spans:
        found = []
        for work in item.iterfind(self.space + "WorkTime"):
            start, end = self._get(work, "Start"), self._get(work, "Finish")
            if start and end:
                # "16:59" is the last minute that is worked
                last = _clock(end)
                found.append((_clock(start), last + (last % 10 == 9)))
        return spans(found)

    def _week(self, item: ET.Element) -> Week:
        week = Week(self._get(item, "Name"), [[] for _ in range(7)])
        for day in item.iter(self.space + "StandardWorkHours"):
            name = self._get(day, "DayOfWeek")
            if name in self._DAYS:
                week.days[self._DAYS.index(name)] = self._times(day)
        for one in item.iter(self.space + "HolidayOrException"):
            when = _when(self._get(one, "Date"))
            if when is not None:
                week.exceptions[when // DAY] = self._times(one)
        return week if any(week.days) else Week(
            week.name, list(STANDARD.days), week.exceptions)

    def _groups(self, about: ET.Element) -> dict[str, str]:
        rows = {self._get(w, "ObjectId"): w
                for w in about.iterfind(self.space + "WBS")}
        found = {}
        for ident in rows:
            names: list[str] = []
            at, seen = ident, set()
            while at in rows and at not in seen:
                seen.add(at)
                names.append(self._get(rows[at], "Name"))
                at = self._get(rows[at], "ParentObjectId")
            found[ident] = " / ".join(reversed(names))
        return found

    def _task(self, item: ET.Element, default: Week,
              crews: Mapping[str, tuple[str, ...]], weeks: Mapping[str, Week],
              groups: Mapping[str, str]) -> Task:
        def get(field: str) -> str:
            return self._get(item, field)
        uid = get("ObjectId")
        week = self.weeks.get(get("CalendarObjectId"), default)
        if get("Type") == "Resource Dependent":
            week = weeks.get(uid, week)
        planned = _hours(get("PlannedDuration")) or 0
        began = _when(get("ActualStartDate"))
        ended = _when(get("ActualFinishDate"))
        task = Task(uid, " ".join(get("Name").split()), planned, week,
                    get("Id"), trades=crews.get(uid, ()),
                    group=groups.get(get("WBSObjectId"), ""), began=began,
                    ended=ended, planned=planned,
                    left=_hours(get("RemainingDuration")),
                    start=_when(get("StartDate")) or began,
                    finish=_when(get("FinishDate")) or ended,
                    promised=_when(get("PlannedFinishDate")))
        _measured(task)
        for name in ("Primary", "Secondary"):
            _limit(task, get(name + "ConstraintType"),
                   get(name + "ConstraintDate"))
        return task

    def write(self, links: Mapping[str, list[Link]],
              dates: Mapping[str, tuple[int, int]]) -> bytes:
        root = _parsed(ET.tostring(self.root))
        about = next(p for p in root.iterfind(self.space + "Project")
                     if self._get(p, "ObjectId") == self.project)
        found = about.findall(self.space + "Relationship")
        number = max((int(self._get(r, "ObjectId") or 0) for r in found),
                     default=0)
        if links and not found:
            raise PlanError("the file has no links at all to add to")
        at = max((list(about).index(r) for r in found), default=0) + 1
        kinds = {v: k for k, v in _KINDS.items() if " to " in k}
        gone: list[ET.Element] = []
        for uid, new in links.items():
            old = self.plan.tasks[uid].links
            lost = {k.before for k in old if k not in new}
            gone += [r for r in found
                     if self._get(r, "SuccessorActivityObjectId") == uid
                     and self._get(r, "PredecessorActivityObjectId") in lost]
            for link in new:
                if link in old:
                    continue
                number += 1
                made = ET.Element(self.space + "Relationship")
                for name, value in (
                        ("Lag", f"{link.lag / 60:g}"),
                        ("ObjectId", str(number)),
                        ("PredecessorActivityObjectId", link.before),
                        ("PredecessorProjectObjectId", self.project),
                        ("SuccessorActivityObjectId", uid),
                        ("SuccessorProjectObjectId", self.project),
                        ("Type", kinds[link.kind])):
                    ET.SubElement(made, self.space + name).text = value
                about.insert(at, made)
                at += 1
        for item in gone:
            about.remove(item)
        for item in about.iterfind(self.space + "Activity"):
            uid = self._get(item, "ObjectId")
            if uid in dates:
                for name, value in zip(("StartDate", "FinishDate"),
                                       dates[uid]):
                    field = item.find(self.space + name)
                    if field is not None:
                        field.text = moment(value).isoformat()
        ET.register_namespace("", self.space.strip("{}"))
        return ET.tostring(root, "UTF-8", xml_declaration=True)
