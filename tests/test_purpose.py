"""What a loop is for decides about a repeat that its queries say nothing about.

Each source here is a file of its own, because the source is what is read. ``QUESTION``
is the same query every time, and ``SOME`` one with a short list of keys.
"""

from __future__ import annotations

import importlib.util
import itertools
import textwrap
import time
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from queryspy import AppFrame, Finding, QueryRecord, record
from queryspy._purpose import waits_for_an_answer
from queryspy._recorder import _plain_record
from queryspy._steps import TestSteps

from .conftest import User

_numbers = itertools.count()

WAITING = {
    "a list of pauses": """
        for pause in (0.001, 0.002, 0.003):
            if session.scalar(QUESTION) == stop():
                return
            sleep(pause)
    """,
    "a list of pauses by number": """
        pauses = [0.001, 0.002, 0.003]
        for number in range(len(pauses)):
            name = session.scalar(QUESTION)
            if name == stop():
                break
            sleep(pauses[number] * 2)
    """,
    "a purge by the clock": """
        while session.execute(delete(User).where(User.id < 90 + next(this.numbers))).rowcount:
            pass
    """,
    "the test of a while": """
        while session.scalar(QUESTION) != stop():
            pass
    """,
    "an answer with a name, in the test": """
        name = None
        while name != stop():
            name = session.scalar(QUESTION)
    """,
    "a way out in an if": """
        for _attempt in range(9):
            if session.scalar(QUESTION) == stop():
                break
    """,
    "a way out by a return, some lines on": """
        for _attempt in itertools.count():
            name = session.scalar(QUESTION)
            print(name)
            if name == stop():
                return
    """,
    "a way out by an error, with a type on the answer": """
        while True:
            name: str = session.scalar(QUESTION)
            if name == stop():
                raise StopIteration
    """,
    "a way out in the other branch": """
        while True:
            name = session.scalar(QUESTION)
            if name != stop():
                print(name)
            else:
                break
    """,
    "an answer kept on an object": """
        while True:
            this.name = session.scalar(QUESTION)
            if this.name == stop():
                break
    """,
    "an answer taken out of a result": """
        while True:
            result = session.execute(QUESTION)
            names = result.scalars().all()
            if stop() in names:
                break
    """,
    "a part of the answer, with a name of its own": """
        while True:
            row = session.execute(QUESTION).one()
            name = row.name
            if name == stop():
                break
    """,
    "a name for whether it is done": """
        done = False
        while not done:
            name = session.scalar(QUESTION)
            done = name == stop()
    """,
    "an answer with a name in the condition": """
        while True:
            print(name := session.scalar(QUESTION))
            if name == stop():
                break
    """,
    "one of two names": """
        while True:
            name, _bio = session.execute(QUESTION.add_columns(User.bio)).one()
            if name == stop():
                break
    """,
    "on to the next round while it is not there": """
        while True:
            name = session.scalar(QUESTION)
            if name != stop():
                print(name)
                continue
            return name
    """,
    "a match": """
        while True:
            name = session.scalar(QUESTION)
            match name == stop():
                case True:
                    return name
                case _:
                    pass
    """,
    "several lines": """
        while (
            session.scalar(
                QUESTION
            )
            != stop()
        ):
            pass
    """,
}

ASKING_AGAIN = {
    "for each item, with a pause": """
        for item in KEYS[:3]:
            name = session.scalar(QUESTION)
            if name == "nobody":
                continue
            sleep(0.001)
    """,
    "for each pause, whatever the answer": """
        for pause in (0.001, 0.002, 0.003):
            session.scalar(QUESTION)
            sleep(pause)
    """,
    "once for each item": """
        for item in range(3), range(4), range(5):
            name = session.scalar(QUESTION)
            if name == "nobody":
                break
    """,
    "in a comprehension": """
        return [session.scalar(QUESTION) for _ in range(3)]
    """,
    "a number of times, whatever the answer": """
        for _attempt in range(3):
            name = session.scalar(QUESTION)
    """,
    "with a way out that depends on something else": """
        left = [1, 2, 3]
        while left:
            name = session.scalar(QUESTION)
            left.pop()
            if len(left) > 5:
                break
    """,
    "with an if that only goes on": """
        for _attempt in range(3):
            name = session.scalar(QUESTION)
            if name:
                print(name)
    """,
    "once for each item, by its number": """
        items = [3, 4, 5]
        for number in range(len(items)):
            name = session.scalar(QUESTION)
            if name is None:
                raise LookupError(items[number])
    """,
    "once for each item that is left": """
        items = [3, 4, 5]
        while items:
            item = items.pop()
            name = session.scalar(QUESTION)
            if name is None:
                raise LookupError(item)
    """,
    "with an if that goes on, and more to do": """
        for _attempt in range(3):
            name = session.scalar(QUESTION)
            if name == "nobody":
                continue
            print(name)
    """,
    "with a match that only goes on": """
        for _attempt in range(3):
            name = session.scalar(QUESTION)
            match name:
                case "nobody":
                    print(name)
    """,
    "kept in a list, by the number that ends the loop": """
        names = {}
        for number in range(3):
            names[number] = session.scalar(QUESTION)
            if number == 5:
                break
    """,
    "kept on an object that says something else": """
        this.stopped = False
        for _attempt in range(3):
            this.name = session.scalar(QUESTION)
            if this.stopped:
                break
    """,
    "by a session that is asked something else": """
        def ask(session):
            return session.scalar(QUESTION)
        for _attempt in range(3):
            ask(session)
            if session.in_nested_transaction():
                break
    """,
    "with a function in it that leaves": """
        for _attempt in range(3):
            name = session.scalar(QUESTION)
            if name:
                def later():
                    return name
    """,
}

SPLITTING = {
    "a long list with a key twice": """
        keys = [*range(1, 100), 1]
        for start in range(0, len(keys), 50):
            session.scalars(SOME(keys[start : start + 50])).all()
    """,
    "a range with a step": """
        for start in range(0, 6, 2):
            session.scalars(SOME(KEYS[start : start + 2])).all()
    """,
    "a range with a step, in a comprehension": """
        return [session.scalars(SOME(KEYS[start : start + 2])).all() for start in range(0, 6, 2)]
    """,
    "pieces made before": """
        pieces = [KEYS[start : start + 2] for start in range(0, 6, 2)]
        for piece in pieces:
            session.scalars(SOME(piece)).all()
    """,
    "pieces made before, one by one": """
        starts = range(0, 6, 2)
        pieces = [KEYS[start : start + 2] for start in starts]
        for piece in pieces:
            session.scalars(SOME(piece)).all()
    """,
    "pieces made before, counted": """
        pieces = _chunks(KEYS, 2)
        for number, piece in enumerate(pieces):
            session.scalars(SOME(piece)).all()
    """,
    "a function with a name for it": """
        for piece in _chunks(KEYS, 2):
            session.scalars(SOME(piece)).all()
    """,
    "a method, counted": """
        for number, piece in enumerate(this.batched(KEYS, 2)):
            session.scalars(SOME(piece)).all()
    """,
    "a function that says so in its name": """
        iter_chunks = in_batches = _chunks
        for pieces in iter_chunks(KEYS, 2), in_batches(KEYS[:4], 2):
            pass
        for piece in iter_chunks(KEYS, 2):
            session.scalars(SOME(piece)).all()
    """,
}

LISTS = {
    "a long list for each item, with a key in both": """
        for piece in [range(1, 51), range(50, 100)]:
            session.scalars(SOME(piece)).all()
    """,
    "a list for each item": """
        for piece in [[1, 2], [3, 4], [5, 6]]:
            session.scalars(SOME(piece)).all()
    """,
    "a list for each item, of one batch": """
        def load_batch(number):
            return [[1, 2], [3, 4], [5, 6]]
        for piece in load_batch(1):
            session.scalars(SOME(piece)).all()
    """,
    "a list for each item that is called a batch": """
        def open_batches():
            return [[1, 2], [3, 4], [5, 6]]
        for piece in open_batches():
            session.scalars(SOME(piece)).all()
    """,
    "a list for each item, by a name": """
        pieces = [[1, 2], [3, 4], [5, 6]]
        others = range(0, 6, 2)
        for piece in pieces:
            session.scalars(SOME(piece)).all()
    """,
    "a list for each item, handed on": """
        pieces = [[1, 2], [3, 4], [5, 6]]
        same = pieces
        for piece in same:
            session.scalars(SOME(piece)).all()
    """,
    "a list for each item, after a loop with a step": """
        for piece in [[1, 2], [3, 4], [5, 6]]:
            for start in range(0, 6, 2):
                print(start)
            session.scalars(SOME(piece)).all()
    """,
    "a list for each number": """
        for number in range(1, 4):
            session.scalars(SOME([number * 2 - 1, number * 2])).all()
    """,
    "a list until there is none": """
        pieces = [[1, 2], [3, 4], [5, 6]]
        while pieces:
            session.scalars(SOME(pieces.pop(0))).all()
    """,
    "one key at a time": """
        for start in range(0, 6, 1):
            session.scalars(SOME(KEYS[start : start + 1])).all()
    """,
    "pieces that share a key": """
        for start in range(0, 3, 1):
            session.scalars(SOME(KEYS[start : start + 2])).all()
    """,
    "pieces of any length": """
        for start in range(0, 6, 2):
            session.scalars(SOME(KEYS[start : 6 - start // 2])).all()
    """,
}

MODULE = """
import itertools
from contextlib import contextmanager, suppress
from threading import Event
from time import sleep
from types import SimpleNamespace

from datetime import datetime

from sqlalchemy import String, bindparam, delete, func, literal, not_, or_, select, text
from sqlalchemy import tuple_, update
from tests.conftest import Team, User

QUESTION = select(User.name).where(User.id == 1)
KEYS = [1, 2, 3, 4, 5, 6]


def _chunks(keys, size):
    return [keys[at : at + size] for at in range(0, len(keys), size)]


def SOME(keys):
    return select(User).where(User.id.in_(keys))


AFTER = select(User.name).order_by(User.name).limit(2)
BEFORE = select(User.name).order_by(User.name.desc()).limit(2)
NAMES = ["u0", "u2", "u4"]
TEXT = "SELECT name FROM user WHERE name > :name ORDER BY name LIMIT 2"
PAIR = "SELECT name FROM user WHERE (name, id) > (:name, :id) ORDER BY name, id LIMIT 2"


def up_to(session, name, size=2):
    return session.scalars(BEFORE.where(User.name <= name).limit(size)).all()


def before(session, name):
    return session.scalars(BEFORE.where(not_(or_(User.name >= name, User.id < 0)))).all()


def rename(session, name):
    some = "SELECT id FROM user WHERE name <= :name ORDER BY name DESC LIMIT 60"
    session.execute(text(f"UPDATE user SET bio = 'x' WHERE id IN ({some})"), {"name": name})


def rename_one(session, number):
    return session.execute(update(User).where(User.id == number).values(name="x")).rowcount


def before_id(number):
    return select(User.id).where(User.id <= number).order_by(User.id.desc()).limit(4)


def in_text(session, rest, name):
    return session.execute(text(f"SELECT name FROM user WHERE {rest}"), {"name": name}).all()


asyncio = SimpleNamespace(wait=lambda tasks: None)


def wait_for(result, seconds):
    return result


@contextmanager
def move_on_after(seconds):
    yield


class Lost(Exception):
    pass


_tries = itertools.count(1)


def works_the_third_time():
    if next(_tries) < 3:
        raise Lost


def again(function):
    def run(*args):
        for _attempt in range(5):
            try:
                return function(*args)
            except Lost:
                pass
    return run


def name_of(session, number):
    return session.scalar(select(User.name).where(User.id == number))


def _until(times):
    asked = itertools.count(1)
    return lambda: "u0" if next(asked) == times else "somebody else"


def work(session, this):
    stop = _until(3)
{body}
"""

AFTER_EACH = {
    "against the order, with the name first": """
        for name in reversed(NAMES):
            session.scalars(AFTER.where(literal(name) < User.name).limit(60)).all()
    """,
    "of two numbers": """
        by_number = select(User.id).order_by(User.id).limit(10)
        for read_up_to in (3, 5):
            session.scalars(by_number.where(User.id > read_up_to)).all()
    """,
    "of two numbers, going down": """
        by_number = select(User.id).order_by(User.id).limit(10)
        for read_up_to in (5, 3):
            session.scalars(by_number.where(User.id > read_up_to)).all()
    """,
    "in a list": """
        [session.execute(AFTER.where(User.name > name)).all() for name in NAMES]
    """,
    "before each": """
        for name in reversed(NAMES):
            session.execute(BEFORE.where(User.name < name)).all()
    """,
    "with a statement of its own": """
        for name in NAMES:
            after = AFTER.where(User.name > name)
            session.execute(after).all()
    """,
    "of an object": """
        for user in map(lambda name: SimpleNamespace(name=name), NAMES):
            session.execute(AFTER.where(User.name >= user.name)).all()
    """,
    "of a pair": """
        for _number, (name, _other) in enumerate(zip(NAMES, NAMES)):
            session.execute(AFTER.where(name < User.name)).all()
    """,
    "by two columns": """
        for name in NAMES:
            session.execute(AFTER.where(tuple_(User.name, User.id) > (name, 0))).all()
    """,
    "by two columns that end alike": """
        for number in (1, 2, 3):
            session.execute(AFTER.where(tuple_(User.id, User.name) > (number, "u"))).all()
    """,
    "by two columns that change": """
        for number, name in enumerate(NAMES):
            session.execute(AFTER.where(tuple_(User.name, User.id) > (name, number))).all()
    """,
}

# ``TEXT`` asks for the two names after one, and ``PAIR`` for the two rows after a pair.
IN_TEXT_AFTER_EACH = {
    "by a dict": """
        for name in NAMES:
            session.execute(text(TEXT), {"name": name}).all()
    """,
    "with a type": """
        typed = text(TEXT.replace(":name", "CAST(:name AS text)"))
        for name in NAMES:
            session.execute(typed, {"name": name}).all()
    """,
    "by a dict with a name": """
        for name in NAMES:
            given = {"name": name}
            session.execute(text(TEXT), given).all()
    """,
    "by a dict with a name and a type": """
        for name in NAMES:
            given: dict[str, object] = {"name": name}
            session.execute(text(TEXT), given).all()
    """,
    "by a dict that is filled": """
        given = {}
        for name in NAMES:
            given["name"] = name
            session.execute(text(TEXT), given).all()
    """,
    "by a dict that is added to another": """
        for name in NAMES:
            session.execute(text(TEXT), {} | {"name": name}).all()
    """,
    "by a dict that gets a name on the way": """
        for name in NAMES:
            session.execute(text(TEXT), (given := {"name": name})).all()
            assert given
    """,
    "by a parameter with a value": """
        for name in NAMES:
            session.execute(text(TEXT).bindparams(bindparam("name", name, type_=String))).all()
    """,
    "by a parameter with a value by name": """
        for name in NAMES:
            session.execute(text(TEXT).bindparams(bindparam("name", value=name))).all()
    """,
    "by a dict for a keyword": """
        for name in NAMES:
            session.execute(text(TEXT), params={"name": name}).all()
    """,
    "by dict()": """
        for user in map(lambda name: SimpleNamespace(name=name), NAMES):
            session.execute(text(TEXT), dict(name=user.name)).all()
    """,
    "by bindparams()": """
        for name in NAMES:
            session.execute(text(TEXT).bindparams(name=name)).all()
    """,
    "in a list": """
        [session.execute(text(TEXT), {"name": name}).all() for name in NAMES]
    """,
    "by two columns": """
        for number, name in enumerate(NAMES):
            session.execute(text(PAIR), {"name": name, "id": number}).all()
    """,
    "with an expression that has a parameter": """
        for name in NAMES:
            session.execute(AFTER.where(User.name > bindparam("name")), {"name": name}).all()
    """,
}

AGAINST_THE_ORDER = {
    "in a helper, against the order": """
        for name in NAMES:
            up_to(session, name)
    """,
    "in a helper, against the order, as many as a page": """
        for name in NAMES:
            up_to(session, name, 50)
    """,
    "in a helper, by numbers far apart": """
        for second in (100, 5_000, 90_000):
            session.scalars(before_id(second)).all()
    """,
    "against the order, in text": """
        for name in NAMES:
            in_text(session, "name <= :name ORDER BY name DESC LIMIT 60", name)
    """,
}

PAGES = {
    "in text, with a list of what was found": """
        last = ""
        while last is not None:
            rows = [{"name": row.name} for row in session.execute(text(TEXT), {"name": last})]
            last = rows[-1]["name"] if rows else None
    """,
    "in text, with a dict about something else": """
        last, seen = "", []
        for name in NAMES:
            last = max(session.scalars(text(TEXT), {"name": last}).all(), default="v")
            seen.append({"item": name})
            log = {"item": name}
    """,
    "in text, with a dict that is filled with the last one": """
        given, seen = {"name": ""}, {}
        for name in NAMES:
            rows = session.scalars(text(TEXT), given).all()
            given["name"] = max(rows, default="v")
            seen["item"] = name
    """,
    "in text, with a parameter that has no value yet": """
        last = ""
        for name in NAMES:
            page = text(TEXT).bindparams(bindparam("name", type_=String))
            last = max(session.scalars(page, {"name": last}).all(), default="v")
            assert name
    """,
    "in text, with the values from somewhere else": """
        last = ""
        for name in NAMES:
            given = {**{"name": last}}
            last = max(session.scalars(text(TEXT), given).all(), default="v")
    """,
    "in a helper, with the order": """
        for name in reversed(NAMES):
            up_to(session, name)
    """,
    "what is due, until none is left": """
        due = iter(NAMES)
        while up_to(session, next(due)) and stop() != "u0":
            pass
    """,
    "against the order, a number of times": """
        for number in range(3):
            up_to(session, NAMES[number])
    """,
    "against the order, for each piece of a list": """
        for name in this.batched(NAMES, 1):
            up_to(session, name[0])
    """,
    "by number, from the last page to the first": """
        by_number = select(User.id).order_by(User.id).limit(2)
        for start in (4, 2, 0):
            session.scalars(by_number.where(User.id > start)).all()
    """,
    "turned around by a NOT": """
        for name in reversed(NAMES):
            before(session, name)
    """,
    "turned around by a NOT, in text": """
        for name in reversed(NAMES):
            in_text(session, "NOT (name >= :name) ORDER BY name DESC LIMIT 2", name)
    """,
    "by number, with a short one at the end": """
        by_number = select(User.id).order_by(User.id).limit(4)
        last = 0
        while numbers := session.scalars(by_number.where(User.id > last)).all():
            last = numbers[-1]
    """,
    "by number, two of them": """
        by_number = select(User.id).order_by(User.id).limit(4)
        for start in (0, 4):
            session.scalars(by_number.where(User.id > start)).all()
    """,
    "until none is left": """
        last = ""
        while names := session.scalars(AFTER.where(User.name > last)).all():
            last = names[-1]
    """,
    "a number of times": """
        last = ""
        for number in range(2):
            last = session.scalars(AFTER.where(User.name > last)).all()[-1]
            assert number < 3
    """,
    "from every tenth": """
        for name in this.batched(NAMES, 1):
            session.scalars(AFTER.where(User.name > name[0])).all()
    """,
    "a prepared query each": """
        for statement in [AFTER.where(User.name > name) for name in NAMES]:
            session.scalars(statement).all()
    """,
    "with a comparison of something else": """
        last = ""
        for _name in NAMES[1:]:
            last = session.scalars(AFTER.where(User.name > last)).all()[-1]
    """,
    "with an item that is only looked for": """
        last = ""
        for name in NAMES[1:]:
            last = session.scalars(AFTER.where(User.name > last)).all()[-1]
            assert name != last or name in NAMES
    """,
    "by numbers that skip a page": """
        by_number = select(User.id).order_by(User.id).limit(2)
        for start in (0, 2, 4):
            session.scalars(by_number.where(User.id > start)).all()
    """,
    "as long as a chunk": """
        for name in NAMES:
            session.scalars(AFTER.where(User.name > name).limit(50)).all()
    """,
}

ROUNDS = {
    "a sleep at the end": """
        while stop() != "u0":
            session.scalar(select(User.name).where(User.id == next(this.numbers)))
            sleep(0.001)
    """,
    "a sleep where there is nothing to do": """
        while True:
            name = session.scalar(select(User.name).where(User.id == next(this.numbers)))
            if stop() == "u0":
                return
            if name:
                this.time.sleep(0.001)
                continue
    """,
    "an event that ends it": """
        event = Event()
        while not event.wait(0.001):
            session.scalar(select(User.name).where(User.id == next(this.numbers)))
            if stop() == "u0":
                event.set()
    """,
    "an event that can cut the pause short": """
        while stop() != "u0":
            session.scalar(select(User.name).where(User.id == next(this.numbers)))
            Event().wait(timeout=0.001)
    """,
    "an event of asyncio, with a limit": """
        while stop() != "u0":
            session.scalar(select(User.name).where(User.id == next(this.numbers)))
            wait_for(Event().wait(0), 0.001)
    """,
    "a limit around the wait for an event": """
        while stop() != "u0":
            session.scalar(select(User.name).where(User.id == next(this.numbers)))
            with move_on_after(0.001) as scope:
                event = Event()
                event.set()
                event.wait()
    """,
    "a limit of asyncio": """
        import asyncio

        async def run():
            stopping = asyncio.Event()
            while stop() != "u0":
                session.scalar(select(User.name).where(User.id == next(this.numbers)))
                with suppress(TimeoutError):
                    async with asyncio.timeout(0.001):
                        await stopping.wait()

        asyncio.run(run())
    """,
    "an object that is reloaded": """
        users = [session.get(User, number) for number in KEYS[:1]] * 9
        while stop() != "u0":
            session.refresh(users.pop())
            sleep(this.pause)
    """,
    "a relationship": """
        while stop() != "u0":
            session.get(User, next(this.numbers)).addresses
            sleep(this.pause)
    """,
    "a write": """
        while stop() != "u0":
            session.execute(update(User).where(User.id == next(this.numbers)).values(name="x"))
            sleep(this.pause)
    """,
}

NO_ROUNDS = {
    "items, with a pause": """
        for number in KEYS[:3]:
            session.scalar(select(User.name).where(User.id == number))
            sleep(0.001)
    """,
    "items in a round": """
        while stop() != "somebody else":
            pass
        while True:
            for number in KEYS[:3]:
                session.scalar(select(User.name).where(User.id == number))
            sleep(0.001)
            return
    """,
    "waits for something else to happen": """
        event = Event()
        event.set()
        while stop() != "u0":
            session.scalar(select(User.name).where(User.id == next(this.numbers)))
            event.wait()
    """,
    "waits for its own work": """
        while stop() != "u0":
            asyncio.wait([session.scalar(select(User.name).where(User.id == next(this.numbers)))])
    """,
    "work with a limit": """
        while stop() != "u0":
            wait_for(session.scalar(select(User.name).where(User.id == next(this.numbers))), 5)
    """,
    "work with a limit around it": """
        while stop() != "u0":
            with move_on_after(5):
                session.scalar(select(User.name).where(User.id == next(this.numbers)))
    """,
    "waits for its own work, with a limit": """
        while stop() != "u0":
            with move_on_after(5):
                asyncio.wait([name_of(session, next(this.numbers))])
    """,
    "waits for something to happen, in a block that is no limit": """
        event = Event()
        event.set()
        while stop() != "u0":
            session.scalar(select(User.name).where(User.id == next(this.numbers)))
            with suppress(ValueError):
                event.wait()
    """,
    "a limit for each item": """
        for number in KEYS[:3]:
            session.scalar(select(User.name).where(User.id == number))
            with move_on_after(0.001):
                Event().wait(0)
    """,
    "a function called wait": """
        def wait(seconds):
            return None
        while stop() != "u0":
            session.scalar(select(User.name).where(User.id == next(this.numbers)))
            wait(5)
    """,
    "only lets others run": """
        while stop() != "u0":
            session.scalar(select(User.name).where(User.id == next(this.numbers)))
            sleep(0)
    """,
    "sleeps in a function of its own": """
        while stop() != "u0":
            session.scalar(select(User.name).where(User.id == next(this.numbers)))
            def later():
                sleep(1)
    """,
}

RETRIES = {
    "a number of attempts": """
        for _attempt in range(5):
            try:
                session.scalar(QUESTION)
                works_the_third_time()
                return
            except Lost:
                session.rollback()
    """,
    "until it works": """
        while True:
            try:
                session.scalar(QUESTION)
                works_the_third_time()
                break
            except Lost:
                session.rollback()
    """,
    "a decorator": """
        @again
        def ask():
            session.scalar(QUESTION)
            works_the_third_time()
        ask()
    """,
    "two items by one helper": """
        @again
        def ask():
            name_of(session, 1)
            name_of(session, 2)
            works_the_third_time()
        ask()
    """,
    "a relationship": """
        @again
        def ask():
            session.rollback()
            session.get(User, 1).addresses
            works_the_third_time()
        ask()
    """,
    "a write": """
        @again
        def ask():
            session.execute(update(User).where(User.id == 1).values(name="x"))
            works_the_third_time()
        ask()
    """,
    "a write with the time in it": """
        @again
        def ask():
            at = func.strftime("%Y", literal(datetime.now()))
            session.execute(update(User).where(User.id == 1).values(name=at))
            works_the_third_time()
        ask()
    """,
    "a flush": """
        @again
        def ask():
            session.add(Team(name="x"))
            session.flush()
            works_the_third_time()
        ask()
    """,
}

# ``map()`` is a loop that the way to a query does not show.
TRIED_FOR_EACH = {
    "a query": (
        "repeated_statement",
        """
        list(map(again(lambda number: name_of(session, number)), KEYS[:3]))
        """,
    ),
    "a query, in a loop": (
        "repeated_statement",
        """
        for _item in KEYS[:3]:
            again(lambda: session.scalar(QUESTION))()
        """,
    ),
    "a relationship": (
        "lazy_load",
        """
        list(map(again(lambda user: user.addresses), session.scalars(select(User)).all()))
        """,
    ),
    "a write": (
        "write_loop",
        """
        @again
        def rename(number):
            session.execute(update(User).where(User.id == number).values(name="x"))
        list(map(rename, KEYS[:3]))
        """,
    ),
    "a flush": (
        "write_loop",
        """
        @again
        def add(number):
            session.add(Team(name=f"team {number}"))
            session.flush()
        list(map(add, KEYS[:3]))
        """,
    ),
}

WRITES_FOR_EACH = {
    "until one is not there": """
        for at in range(3):
            number = KEYS[at]
            if rename_one(session, number) != 1:
                raise LookupError(number)
    """,
    "a few tries for each, by map()": """
        def save(number):
            for _ in range(5):
                if rename_one(session, number):
                    return
        list(map(save, KEYS[:3]))
    """,
    "a few tries for each, in one function": """
        for number in KEYS[:3]:
            for _ in range(5):
                if rename_one(session, number):
                    break
    """,
    "the same one": """
        for _number in KEYS[:3]:
            session.execute(update(Team).values(name=Team.name + "!"))
    """,
    "up to another value": """
        for number in KEYS[:3]:
            session.execute(delete(User).where(User.id < number))
    """,
    "up to a value of a list that gets empty": """
        limits = [3, 2, 1]
        while limits:
            if not session.execute(delete(User).where(User.id > limits.pop())).rowcount:
                break
    """,
}

Findings = Callable[[str], list[Finding]]


def _load(folder: Path, body: str) -> ModuleType:
    path = folder / f"application_{next(_numbers)}.py"
    path.write_text(MODULE.replace("{body}", textwrap.indent(textwrap.dedent(body), "    ")))
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(params=[False, True], ids=["in a window", "in a test"])
def said_about(request: pytest.FixtureRequest, tmp_path: Path, session: Session) -> Findings:
    """What is reported about the body of a function. In a window only the line that
    sent the query is known, and in a test also the way to it."""

    def run(body: str) -> list[Finding]:
        module = _load(tmp_path, body)
        this = SimpleNamespace(
            batched=module._chunks, numbers=itertools.count(1), pause=0.001, time=time
        )

        def test() -> None:
            with suppress(StopIteration):
                module.work(session, this)

        with record(kinds="write_loop") as spy:
            if request.param:
                spy.steps = TestSteps(test.__code__, lambda filename: False)
            test()
        assert spy.query_count >= 2
        return spy.findings()

    return run


@pytest.mark.parametrize("body", WAITING.values(), ids=WAITING)
def test_waiting_for_an_answer_is_left_alone(said_about: Findings, body: str) -> None:
    assert said_about(body) == []


@pytest.mark.parametrize("body", ASKING_AGAIN.values(), ids=ASKING_AGAIN)
def test_asking_again_is_reported(said_about: Findings, body: str) -> None:
    assert [finding.kind for finding in said_about(body)] == ["repeated_statement"]


@pytest.mark.parametrize("body", SPLITTING.values(), ids=SPLITTING)
def test_a_short_piece_of_a_list_is_left_alone(said_about: Findings, body: str) -> None:
    assert said_about(body) == []


@pytest.mark.parametrize("body", LISTS.values(), ids=LISTS)
def test_a_short_list_for_each_item_is_reported(said_about: Findings, body: str) -> None:
    assert [finding.kind for finding in said_about(body)] == ["repeated_statement"]


@pytest.mark.parametrize("body", AFTER_EACH.values(), ids=AFTER_EACH)
def test_the_next_few_after_each_item_are_no_pages(said_about: Findings, body: str) -> None:
    assert [finding.kind for finding in said_about(body)] == ["repeated_statement"]


@pytest.mark.parametrize("body", IN_TEXT_AFTER_EACH.values(), ids=IN_TEXT_AFTER_EACH)
def test_the_next_few_after_each_item_in_text(said_about: Findings, body: str) -> None:
    """The comparison is in the text, and the item is what it is given."""
    assert [finding.kind for finding in said_about(body)] == ["repeated_statement"]


@pytest.mark.parametrize("said_about", [True], indirect=True)
@pytest.mark.parametrize("body", AGAINST_THE_ORDER.values(), ids=AGAINST_THE_ORDER)
def test_a_helper_asked_for_what_is_up_to_each_item(said_about: Findings, body: str) -> None:
    """Pages of what comes before a name go down, and these go up. The loop is in another
    function, so it is known only where the way to the query is: in a test."""
    assert [finding.kind for finding in said_about(body)] == ["repeated_statement"]


@pytest.mark.parametrize("said_about", [True], indirect=True)
def test_a_helper_that_writes_up_to_each_item(said_about: Findings) -> None:
    body = """
        for name in NAMES:
            rename(session, name)
    """
    assert [finding.kind for finding in said_about(body)] == ["write_loop"]


@pytest.mark.parametrize("body", PAGES.values(), ids=PAGES)
def test_pages_by_a_key_that_is_no_number(said_about: Findings, body: str) -> None:
    assert said_about(body) == []


@pytest.mark.parametrize("body", ROUNDS.values(), ids=ROUNDS)
def test_a_loop_that_sleeps_between_its_rounds(said_about: Findings, body: str) -> None:
    assert said_about(body) == []


@pytest.mark.parametrize("body", NO_ROUNDS.values(), ids=NO_ROUNDS)
def test_a_pause_is_not_always_a_round(said_about: Findings, body: str) -> None:
    assert [finding.kind for finding in said_about(body)] == ["repeated_statement"]


@pytest.mark.parametrize("said_about", [True], indirect=True)
@pytest.mark.parametrize("body", RETRIES.values(), ids=RETRIES)
def test_what_is_tried_again_after_an_error(said_about: Findings, body: str) -> None:
    assert said_about(body) == []


@pytest.mark.parametrize("said_about", [True], indirect=True)
@pytest.mark.parametrize(("kind", "body"), TRIED_FOR_EACH.values(), ids=TRIED_FOR_EACH)
def test_what_tries_again_for_each_item(said_about: Findings, kind: str, body: str) -> None:
    assert [finding.kind for finding in said_about(body)] == [kind]


@pytest.mark.parametrize("said_about", [False], indirect=True)
def test_outside_of_a_test_no_retry_is_known(said_about: Findings) -> None:
    found = said_about(RETRIES["a number of attempts"])
    assert [finding.kind for finding in found] == ["repeated_statement"]


@pytest.mark.parametrize("body", WRITES_FOR_EACH.values(), ids=WRITES_FOR_EACH)
def test_a_write_for_each_item_is_no_purge(said_about: Findings, body: str) -> None:
    assert [finding.kind for finding in said_about(body)] == ["write_loop"]


def test_pages_without_a_source_stay_pages(session: Session) -> None:
    with record(capture_stacks=False) as spy:
        for name in ("u0", "u2"):
            after = select(User.name).order_by(User.name).limit(2)
            session.scalars(after.where(User.name > name)).all()
    assert spy.findings() == []


@pytest.mark.parametrize(
    "line",
    [
        "session.scalar(QUESTION)",
        "for _pass in session.scalars(QUESTION).all(): pass",
        "for _pass in session.scalars(QUESTION).all():\n    pass",
    ],
)
def test_no_loop_explains_nothing(session: Session, tmp_path: Path, line: str) -> None:
    module = _load(tmp_path, "\n".join([line] * 3))
    with record() as spy:
        module.work(session, None)
    assert [finding.count for finding in spy.findings()] == [3]


HELPER = """
    def ask():
        return session.scalar(QUESTION)

    while ask() != stop():
        pass
"""


@pytest.mark.parametrize("said_about", [True], indirect=True)
def test_a_test_also_knows_the_way_to_the_query(said_about: Findings) -> None:
    assert said_about(HELPER) == []


REFRESHING = """
    user = session.get(User, 1)
    for _attempt in range(9):
        session.refresh(user)
        if user.name == stop():
            break
"""


def test_an_object_refreshed_until_it_changes(said_about: Findings) -> None:
    assert said_about(REFRESHING) == []


def test_another_object_each_time_is_no_waiting(said_about: Findings) -> None:
    each = REFRESHING.replace("range(9)", "[1, 2, 3]").replace(
        "session.refresh(user)", "user = session.get(User, _attempt); session.refresh(user)"
    )
    kinds = {finding.kind for finding in said_about(each)}
    assert "column_load" in kinds


def test_an_object_refreshed_for_each_item(said_about: Findings) -> None:
    each = REFRESHING.replace("range(9)", "[1, 2, 3]")
    assert [finding.kind for finding in said_about(each)] == ["column_load"]


def _sent_from(frame: AppFrame | None) -> list[QueryRecord]:
    return [_plain_record("SELECT 1", frame, None)] * 2


def test_a_source_that_cannot_be_read_explains_nothing(tmp_path: Path) -> None:
    broken = tmp_path / "broken.py"
    broken.write_text("while True:\n    ask(\n")
    assert not waits_for_an_answer(_sent_from(None))
    assert not waits_for_an_answer(_sent_from(AppFrame(str(broken), 1, "ask")))
    assert not waits_for_an_answer(_sent_from(AppFrame("nowhere.py", 1, "ask")))


def test_a_very_long_expression_is_read_like_any_other(said_about: Findings) -> None:
    """Its tree is deeper than Python lets a function call itself."""
    long = "total = " + " + ".join(["1"] * 1500)
    waiting = f"""
        while session.scalar(QUESTION) != stop():
            {long}
    """
    asking = f"""
        for _name in ("a", "b", "c", "d"):
            {long}
            session.scalar(QUESTION)
    """
    assert said_about(waiting) == []
    assert len(said_about(asking)) == 1


def test_code_without_a_function_has_loops_too(tmp_path: Path) -> None:
    script = tmp_path / "script.py"
    script.write_text("while ask():\n    pass\nask()\n")
    assert waits_for_an_answer(_sent_from(AppFrame(str(script), 1, "<module>")))
    assert not waits_for_an_answer(_sent_from(AppFrame(str(script), 3, "<module>")))
