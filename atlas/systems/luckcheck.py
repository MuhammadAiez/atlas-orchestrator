"""Was it skill or luck? ``luckcheck`` tests a trading idea on old prices, and
says whether it would have beaten simply holding, after fees, and how often
trades that know nothing do as well.

    luckcheck check prices.csv --hold "price > average(200)"
    luckcheck check prices.csv --buy "rsi(14) < 30" --sell "rsi(14) > 70"
    luckcheck check prices.csv --hold "price > average(n)" --vary n=20,50,200
    luckcheck trades prices.csv trades.csv   what somebody says they traded
    luckcheck rules                          what a rule can say
    luckcheck setup                          let Claude Code and others use it
    luckcheck sample                         made-up prices to try it on

It needs a CSV file with a date and a closing price, from your broker, your
exchange or a website. It sends nothing anywhere, places no orders and knows no
prices of its own. It is no advice: it can say that an idea was not better than
luck, and never that one will earn money.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import shlex
import sys
from pathlib import Path
from typing import Any, Sequence

from ..console import GONE, done, reader_left, use_utf8_stdout
from ..errors import AtlasError
from ..mcp import McpServer
from . import luckcheck_prices as files
from . import luckcheck_rules as rules
from .luckcheck_show import about_fills, as_data, fill, page, words
from .luckcheck_show import write_sample
from .luckcheck_test import Fills, Order, Result, Terms, check, replay

MODULE = "atlas.systems.luckcheck"
_SIDES = ("side", "type", "action", "direction", "buy/sell", "transaction",
          "order", "operation")
_PRICES = ("price", "fill price", "avg price", "average price", "exec price",
           "execution price", "trade price")
_KINDS = ("symbol", "ticker", "pair", "instrument", "market", "product")
_DAYS = ("date", "time", "datetime", "timestamp", "trade date", "filled at",
         "created at", "day", "date(utc)", "opened")


def orders(text: str, symbol: str = "", day_first: bool | None = None,
           ) -> list[Order]:
    """The trades in a list from a broker or a program. Several of one kind on
    one day are one."""
    head, rows, between = files.table(text)
    when, side = files._named(head, _DAYS), files._named(head, _SIDES)
    price, kind = files._named(head, _PRICES), files._named(head, _KINDS)
    if when is None or side is None:
        raise AtlasError("a list of trades needs a column Date and a column "
                         f"Side with buy and sell. Here are: "
                         f"{', '.join(h.strip() for h in head[:12])}")
    rows = [r for r in rows if len(r) > max(when, side)]
    if kind is not None:
        there = sorted({r[kind].strip() for r in rows if len(r) > kind})
        if symbol:
            rows = [r for r in rows if len(r) > kind
                    and r[kind].strip().lower() == symbol.lower()]
        elif len(there) > 1:
            raise AtlasError(f"there are trades of {', '.join(there[:8])} in "
                             "this list. Say which with --symbol")
    texts = [r[when].strip() for r in rows]
    form = next((f for t in texts if (f := files._when(t))), None)
    if form is None:
        raise AtlasError("no dates of trades were found")
    if form == "parts" and day_first is None:
        day_first = files._day_first(texts)
    out: list[Order] = []
    for row in rows:
        said = row[side].strip().lower()
        if re.match(r"b(uy|ought|ot)?\b|long|open|entry|kauf", said):
            buy = True
        elif re.match(r"s(ell|old|ld)?\b|close|exit|verkauf", said):
            buy = False
        else:
            continue                        # a dividend, a fee, a deposit
        day = files._day(row[when].strip(), form, bool(day_first))
        if day is None:
            raise AtlasError(f"the date {row[when].strip()!r} is not one")
        paid = files.number(row[price], between == ";") \
            if price is not None and len(row) > price else float("nan")
        out.append(Order(day, buy, paid if paid > 0 else None))
    out.sort(key=lambda o: o.day)
    joined: list[Order] = []
    for order in out:
        if joined and (joined[-1].day, joined[-1].buy) == (order.day,
                                                           order.buy):
            continue
        joined.append(order)
    if not joined:
        raise AtlasError("no buying and selling was found in this list")
    return joined


def varied(said: Sequence[str]) -> dict[str, list[float]]:
    """``n=10,20,50`` or ``n=10..200/10``."""
    out: dict[str, list[float]] = {}
    for text in said:
        name, _, values = text.partition("=")
        if not re.fullmatch(r"[a-z]", name):
            raise AtlasError(f"--vary {text}: say one letter and its values, "
                             "as in n=10,20,50 or n=10..200/10")
        try:
            if found := re.fullmatch(r"([\d.]+)\.\.([\d.]+)/([\d.]+)", values):
                low, high, step = map(float, found.groups())
                if step <= 0 or (high - low) / step > 1000:
                    raise ValueError
                row = [round(low + n * step, 10)
                       for n in range(int((high - low) / step + 1e-9) + 1)]
            else:
                row = [float(v) for v in values.split(",")]
        except ValueError:
            raise AtlasError(f"--vary {text}: these are no values") from None
        if not row:
            raise AtlasError(f"--vary {text}: there are no values")
        out[name] = row
    return out


# -- for an AI app -------------------------------------------------------------

def server(folder: Path) -> McpServer:
    """It reads price files in one folder, and counts the ideas that are tried
    on each. Whoever asks until something wins has to beat that many lucky
    ones."""
    root = folder.resolve()
    tried: dict[str, set[str]] = {}
    mcp = McpServer("luckcheck", instructions=(
        "Tests trading ideas on old prices: against simply holding, after "
        "fees, and against luck. Use it before you say that any rule works. "
        "It counts how many ideas were tried on a file, and demands more of "
        "each further one, so do not search for a winner by trying many. Tell "
        "the user the verdict and the chance of luck as they are. Never "
        "present a result as advice or as a promise."))

    def path(file: str) -> Path:
        found = (root / file).resolve()
        if not found.is_relative_to(root) or found.suffix.lower() not in (
                ".csv", ".txt", ".tsv") or not found.is_file():
            raise AtlasError("there is no such file of prices. Ask for "
                             "price_files")
        return found

    @mcp.tool(description="The price files that can be tested on.")
    def price_files() -> list[str]:
        return sorted(p.relative_to(root).as_posix()
                      for p in root.rglob("*")
                      if p.suffix.lower() in (".csv", ".txt", ".tsv")
                      and p.is_file())[:500]

    @mcp.tool(description=(
        "Test a rule on a price file. Give hold (in the market while it is "
        "true), or both buy and sell. A rule compares price, average(n), "
        "ema(n), highest(n), lowest(n), change(n), rsi(n), volatility(n), "
        "weekday or month, with and, or, not. fee is a part of each trade."))
    def test_rule(file: str, hold: str = "", buy: str = "", sell: str = "",
                  fee: float = .001) -> dict[str, Any]:
        said = [" ".join(t.lower().split()) for t in (hold, buy, sell)]
        prices = files.load(path(file))
        read = [rules.rule(t) if t else None for t in said]
        seen = tried.setdefault(str(path(file)), set())
        seen.add("|".join(said))
        terms = Terms(fee=fee, tried=len(seen))
        return as_data(check(prices, terms, *read, drawn=False), terms)
    return mcp


def setup(folder: Path, program: Sequence[str]) -> str:
    said = [*program, "serve", str(folder.resolve())]
    entry = {"mcpServers": {"luckcheck": {"command": said[0],
                                          "args": said[1:]}}}
    add = shlex.join(["claude", "mcp", "add", "--scope", "user", "luckcheck",
                      "--", *said])
    return (f"For Claude Code:\n\n  {add}\n\n"
            f"For Claude Desktop or Cursor, in the file of their servers:\n\n"
            f"{json.dumps(entry, indent=2)}\n\n"
            f"Then ask the app: does this rule beat holding, or is it luck?\n"
            f"It can read the price files in {folder.resolve()}, and no "
            "others.\n")


# -- the command ---------------------------------------------------------------

def _terms(args: argparse.Namespace) -> Terms:
    return Terms(args.money, args.fee / 100, args.cash / 100, args.tried)


def _shown(args: argparse.Namespace, result: Result, terms: Terms,
           fills: Fills | None = None) -> int:
    if args.picture:
        args.picture.write_text(page(result), encoding="utf-8", newline="\n")
    if args.json:
        data = as_data(result, terms)
        if fills:
            data["fills"] = {
                "impossible": len(fills.outside),
                "a_day_later": round(fills.a_day_later, 2),
                "share_of_the_way_to_the_worst_price": round(fills.place, 3)}
        print(json.dumps(data, indent=2))
        return 0
    print(words(result, terms))
    if fills and (more := about_fills(result, fills, terms)):
        print("\n" + more)
    if args.picture:
        print(f"\nThe picture is {args.picture}.")
    return 0


def _check(args: argparse.Namespace) -> int:
    prices = files.load(args.prices, args.first, args.column)
    terms = _terms(args)
    read = [rules.rule(t) if t else None for t in (args.hold, args.buy,
                                                   args.sell)]
    return _shown(args, check(prices, terms, *read, vary=varied(args.vary)),
                  terms)


def _trades(args: argparse.Namespace) -> int:
    prices = files.load(args.prices, args.first, args.column)
    terms = _terms(args)
    found = orders(args.trades.read_text(encoding="utf-8-sig"), args.symbol,
                   args.first)
    result, fills = replay(prices, found, terms)
    return _shown(args, result, terms, fills)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="luckcheck", description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    verbs = parser.add_subparsers(dest="verb", required=True)

    def verb(name: str, about: str) -> argparse.ArgumentParser:
        return verbs.add_parser(name, help=about, description=about)

    def common(one: argparse.ArgumentParser) -> None:
        one.add_argument("--fee", type=float, default=.1, metavar="PERCENT",
                         help="of each buying and selling, with what the "
                         "spread costs (%(default)s)")
        one.add_argument("--money", type=float, default=10_000)
        one.add_argument("--cash", type=float, default=0, metavar="PERCENT",
                         help="interest a year on money not in the market")
        one.add_argument("--tried", type=int, default=1, metavar="N",
                         help="how many ideas you tried before this one")
        one.add_argument("--column", default="", help="the column of prices")
        first = one.add_mutually_exclusive_group()
        first.add_argument("--day-first", dest="first", action="store_true",
                           default=None, help="03/04 is in April")
        first.add_argument("--month-first", dest="first",
                           action="store_false", help="03/04 is in March")
        one.add_argument("--picture", type=Path, metavar="FILE.svg")
        one.add_argument("--json", action="store_true", help="for a program")
    one = verb("check", "Test a rule on old prices.")
    one.add_argument("prices", type=Path)
    one.add_argument("--hold", metavar="RULE", help="be in the market while "
                     "this is true")
    one.add_argument("--buy", metavar="RULE")
    one.add_argument("--sell", metavar="RULE")
    one.add_argument("--vary", action="append", default=[], metavar="n=10,20",
                     help="try several values for a letter in the rule")
    common(one)
    one = verb("trades", "Test a list of trades that somebody made.")
    one.add_argument("prices", type=Path)
    one.add_argument("trades", type=Path)
    one.add_argument("--symbol", default="")
    common(one)
    verb("rules", "Say what a rule can say.")
    one = verb("sample", "Write made-up prices to try this on.")
    one.add_argument("to", type=Path, nargs="?",
                     default=Path("luckcheck-sample"))
    one = verb("setup", "Say how to add this to an AI app.")
    one.add_argument("folder", type=Path, nargs="?", default=Path("."),
                     help="the folder with price files that it may read")
    one = verb("serve", "Answer an AI app, on standard input and output.")
    one.add_argument("folder", type=Path)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.verb != "serve":
        use_utf8_stdout()
    try:
        if args.verb == "check":
            return done(_check(args))
        if args.verb == "trades":
            return done(_trades(args))
        if args.verb == "rules":
            text = (rules.__doc__ or "").partition("What there is::\n\n")[2]
            print("Each is worked out from the prices up to that day.\n\n"
                  + text.rstrip("\n"))
        elif args.verb == "sample":
            write_sample(args.to)
            print(f"Made-up prices are in {args.to}. Try:\n\n"
                  f"    luckcheck check {args.to / 'harbour.csv'} "
                  '--hold "price > average(200)"\n'
                  f"    luckcheck trades {args.to / 'harbour.csv'} "
                  f"{args.to / 'guru.csv'}")
        elif args.verb == "setup":
            from .agentgate_setup import launcher
            print(setup(args.folder, launcher("luckcheck", MODULE)), end="")
        else:
            if not args.folder.is_dir():
                raise AtlasError(f"{args.folder} is not a folder")
            server(args.folder).run()
        return done(0)
    except KeyboardInterrupt:
        return 130
    except (AtlasError, OSError, UnicodeDecodeError, csv.Error) as error:
        if reader_left(error):
            return GONE
        print(fill(f"luckcheck: {error}"), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
