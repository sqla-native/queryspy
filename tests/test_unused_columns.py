"""Large columns that a query loads and nothing reads."""

from __future__ import annotations

import argparse
import inspect as inspect_module
import pickle
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, ClassVar

import pytest
from sqlalchemy import (
    ARRAY,
    JSON,
    Engine,
    ForeignKey,
    Integer,
    LargeBinary,
    PickleType,
    String,
    Text,
    TypeDecorator,
    create_engine,
    func,
    inspect,
    select,
)
from sqlalchemy.dialects import mysql, postgresql
from sqlalchemy.orm import (
    DeclarativeBase,
    InstrumentedAttribute,
    Mapped,
    Session,
    column_property,
    composite,
    defer,
    joinedload,
    load_only,
    mapped_column,
    relationship,
    selectinload,
    subqueryload,
)
from sqlalchemy.pool import StaticPool
from sqlalchemy.types import UserDefinedType

from queryspy import _columns, ignore, record
from queryspy._loads import uses
from queryspy._recorder import listeners_installed
from queryspy._report import render_finding
from queryspy._sql import render

from .conftest import SUBQUERIES_FOLLOWED


class Base(DeclarativeBase):
    pass


class Author(Base):
    __tablename__ = "author"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(50))
    articles: Mapped[list[Article]] = relationship(back_populates="author")


class Article(Base):
    __tablename__ = "article"
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(20))
    title: Mapped[str] = mapped_column(String(100))
    views: Mapped[int] = mapped_column(default=0)
    body: Mapped[str] = mapped_column(Text)
    author_id: Mapped[int] = mapped_column(ForeignKey("author.id"))
    author: Mapped[Author] = relationship(back_populates="articles")
    __mapper_args__: ClassVar[dict[str, Any]] = {
        "polymorphic_on": "kind",
        "polymorphic_identity": "article",
    }


class Review(Article):
    __tablename__ = "review"
    id: Mapped[int] = mapped_column(ForeignKey("article.id"), primary_key=True)
    verdict: Mapped[str] = mapped_column(Text)
    __mapper_args__: ClassVar[dict[str, Any]] = {
        "polymorphic_identity": "review",
        "polymorphic_load": "inline",
    }


@pytest.fixture
def engine() -> Iterator[Engine]:
    engine = create_engine("sqlite://", poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        for name in ("Ana", "Rui"):
            articles = [Article(title=f"{name} {n}", body="long") for n in range(3)]
            session.add(Author(name=name, articles=articles))
        session.commit()
    yield engine
    engine.dispose()


def _found(engine: Engine, work: Callable[[Session], Any]) -> list[tuple[str, int]]:
    with record(kinds="unused_column") as spy, Session(engine) as session:
        work(session)
    assert not listeners_installed()
    return [
        (finding.label, finding.count)
        for finding in spy.findings()
        if finding.kind == "unused_column"
    ]


BODY = [("Article.body", 6)]


def _titles(session: Session) -> list[str]:
    return [article.title for article in session.scalars(select(Article))]


def _through_selectinload(session: Session) -> list[str]:
    authors = session.scalars(select(Author).options(selectinload(Author.articles)))
    return [article.title for author in authors for article in author.articles]


def _through_joinedload(session: Session) -> list[str]:
    authors = session.scalars(select(Author).options(joinedload(Author.articles))).unique()
    return [article.title for author in authors for article in author.articles]


def _next_to_another(session: Session) -> list[str]:
    return [
        article.title for article, _ in session.execute(select(Article, Author.name).join(Author))
    ]


def _with_load_only(session: Session) -> list[str]:
    wanted = load_only(Article.title, Article.body)
    return [article.title for article in session.scalars(select(Article).options(wanted))]


@pytest.mark.parametrize(
    "work",
    [_titles, _through_selectinload, _through_joinedload, _next_to_another, _with_load_only],
)
def test_a_large_column_nobody_reads(engine: Engine, work: Callable[[Session], Any]) -> None:
    assert _found(engine, work) == BODY


def _bodies(session: Session) -> list[str]:
    return [article.body for article in session.scalars(select(Article))]


def _one_of_them(session: Session) -> str:
    return session.scalars(select(Article)).all()[4].body


def _through_getattr(session: Session) -> Any:
    return getattr(session.scalars(select(Article)).all()[0], "body")  # noqa: B009


def _replaced(session: Session) -> None:
    session.scalars(select(Article)).all()[0].body = "new"


def _deleted(session: Session) -> None:
    del session.scalars(select(Article)).all()[0].body


def _through_inspect(session: Session) -> Any:
    return inspect(session.scalars(select(Article)).all()[0]).attrs.body.value


def _pickled(session: Session) -> bytes:
    return pickle.dumps(session.scalars(select(Article)).all())


def _deferred(session: Session) -> list[str]:
    rows = session.scalars(select(Article).options(defer(Article.body)))
    return [article.title for article in rows]


def _left_out(session: Session) -> list[str]:
    rows = session.scalars(select(Article).options(load_only(Article.title)))
    return [article.title for article in rows]


def _one_object(session: Session) -> Any:
    session.get(Article, 1)
    return session.scalars(select(Article).where(Article.id == 2)).one().title


def _one_at_a_time(session: Session) -> None:
    for number in (1, 2, 3):
        session.scalars(select(Article).where(Article.id == number)).one()


def _only_columns(session: Session) -> Any:
    return session.execute(select(Article.title, Article.body)).all()


def _lazily(session: Session) -> Any:
    return [article.title for article in session.scalars(select(Author)).all()[0].articles]


def _ignored(session: Session) -> Any:
    with ignore():
        return _titles(session)


def _nothing_there(session: Session) -> Any:
    return session.scalars(select(Article).where(Article.id > 99)).all()


def _reloaded(session: Session) -> None:
    articles = session.scalars(select(Article).options(defer(Article.body))).all()
    for article in articles:
        session.refresh(article)


@pytest.mark.parametrize(
    "work",
    [
        _bodies,
        _one_of_them,
        _through_getattr,
        _replaced,
        _deleted,
        _through_inspect,
        _pickled,
        _deferred,
        _left_out,
        _one_object,
        _one_at_a_time,
        _only_columns,
        _lazily,
        _ignored,
        _nothing_there,
        _reloaded,
    ],
)
def test_nothing_to_report(engine: Engine, work: Callable[[Session], Any]) -> None:
    assert _found(engine, work) == []


def test_two_queries_of_one_object_are_not_one_of_two(engine: Engine) -> None:
    def work(session: Session) -> None:
        _one_at_a_time(session)
        session.expunge_all()
        _titles(session)

    assert _found(engine, work) == BODY


def test_a_column_of_a_subclass_goes_by_the_class_that_has_it(engine: Engine) -> None:
    def work(session: Session) -> None:
        author = session.get(Author, 1)
        session.add_all(
            Review(title=f"r{n}", body="b", verdict="v", author=author) for n in range(2)
        )
        session.commit()
        session.expunge_all()
        _titles(session)

    assert _found(engine, work) == [("Article.body", 8), ("Review.verdict", 2)]


def test_what_comes_with_an_unread_relationship_is_not_reported_too(engine: Engine) -> None:
    def names(session: Session) -> list[str]:
        authors = session.scalars(select(Author).options(selectinload(Author.articles)))
        return [author.name for author in authors]

    with record(kinds="unused_column,unused_eager_load") as spy, Session(engine) as session:
        names(session)
    assert [finding.label for finding in spy.findings()] == ["Author.articles"]
    with record(kinds="unused_column,unused_eager_load") as spy, Session(engine) as session:
        _through_selectinload(session)
    assert [finding.label for finding in spy.findings()] == ["Article.body"]


def test_a_column_that_was_read_somewhere_below_an_unread_relationship(engine: Engine) -> None:
    """Another function loads the same articles and reads none of them, which says nothing
    about the one that does. The rest of the suite has to know that it did."""

    def loaded_only(session: Session) -> None:
        session.scalars(select(Author).options(selectinload(Author.articles))).all()

    def read(session: Session) -> None:
        for author in session.scalars(select(Author).options(selectinload(Author.articles))):
            assert [article.body for article in author.articles]

    with record(kinds="unused_column,unused_eager_load") as spy, Session(engine) as session:
        loaded_only(session)
        session.expunge_all()
        read(session)
    known = [(use.label, use.frame and use.frame.function, use.used) for use in uses(spy.loads)]
    assert sorted(known) == [
        ("Article.body", "read", True),
        ("Author.articles", "loaded_only", False),
        ("Author.articles", "read", True),
    ]


def test_a_column_below_what_only_another_place_leaves_unread(engine: Engine) -> None:
    def names(session: Session) -> list[str]:
        authors = session.scalars(select(Author).options(selectinload(Author.articles)))
        return [author.name for author in authors]

    with record(kinds="unused_column,unused_eager_load") as spy, Session(engine) as session:
        names(session)
        session.expunge_all()
        _through_selectinload(session)
    unused = [f.label for f in spy.findings() if f.kind.startswith("unused")]
    assert sorted(unused) == ["Article.body", "Author.articles"]


@pytest.mark.parametrize("reads", [True, False])
def test_below_a_subquery(engine: Engine, reads: bool) -> None:
    def work(session: Session) -> None:
        authors = session.scalars(select(Author).options(subqueryload(Author.articles)))
        articles = [article for author in authors for article in author.articles]
        assert all(article.body if reads else article.title for article in articles)

    assert _found(engine, work) == ([] if reads or not SUBQUERIES_FOLLOWED else BODY)


def test_each_window_gets_the_kinds_it_asked_for(engine: Engine) -> None:
    with (
        record(kinds="unused_column") as columns,
        record(kinds="unused_eager_load") as eager,
        record() as neither,
        Session(engine) as session,
    ):
        session.scalars(select(Author).options(selectinload(Author.articles))).all()
    assert [finding.label for finding in columns.findings()] == ["Article.body"]
    assert [finding.label for finding in eager.findings()] == ["Author.articles"]
    assert neither.findings() == []


def test_what_the_finding_says(engine: Engine) -> None:
    with record(kinds="unused_column") as spy, Session(engine) as session:
        _titles(session)
    (finding,) = spy.findings()
    text = render_finding(finding)
    assert "unused column: Article.body came with 6 objects and nothing read it" in text
    assert "defer(Article.body) in the options of this query" in text
    assert "in _titles" in text


def test_the_fix_it_names_works_for_a_loader_too(engine: Engine) -> None:
    def fixed(session: Session) -> None:
        loader = selectinload(Author.articles).defer(Article.body)
        for author in session.scalars(select(Author).options(loader)):
            assert [article.title for article in author.articles]

    assert _found(engine, fixed) == []


# --------------------------------------------------------------------- which columns


class Money(TypeDecorator[Any]):
    impl = JSON
    cache_ok = True


class Short(TypeDecorator[Any]):
    impl = String(20)
    cache_ok = True


class VECTOR(UserDefinedType[Any]):
    """As pgvector names it."""


@pytest.mark.parametrize(
    "type_",
    [
        Text(),
        JSON(),
        LargeBinary(),
        ARRAY(Integer),
        PickleType(),
        Money(),
        VECTOR(),
        postgresql.JSONB(),
        postgresql.ARRAY(Text),
        postgresql.BYTEA(),
        postgresql.HSTORE(),
        mysql.LONGTEXT(),
        mysql.MEDIUMBLOB(),
        mysql.JSON(),
    ],
    ids=lambda type_: type(type_).__name__,
)
def test_a_type_that_can_be_large(type_: Any) -> None:
    assert _columns._is_large(type_)


@pytest.mark.parametrize(
    "type_",
    [Integer(), String(50), String(), Short(), postgresql.UUID(), postgresql.TSVECTOR()],
    ids=lambda type_: type(type_).__name__,
)
def test_a_type_that_cannot(type_: Any) -> None:
    assert not _columns._is_large(type_)


def _mapper(**members: Any) -> Any:
    class Own(DeclarativeBase):
        pass

    names = {"__tablename__": "thing", "__module__": __name__, **members}
    return inspect(type("Thing", (Own,), names))


def test_a_key_and_an_expression_and_a_part_of_a_composite_are_left_out() -> None:
    class Pair:
        def __init__(self, one: str, two: str) -> None:
            self.one, self.two = one, two

    mapper = _mapper(
        id=mapped_column(Text, primary_key=True),
        one=mapped_column(Text),
        two=mapped_column(Text),
        pair=composite(Pair, "one", "two"),
        note=mapped_column("the_note", Text),
        shout=column_property(func.upper("x", type_=Text)),
    )
    assert _columns.large_columns(mapper) == (("note", "Thing.note"),)


def test_a_pydantic_model_is_taken_as_read() -> None:
    """Its serializer reads the ``__dict__``, from Rust."""
    columns = {"id": mapped_column(Integer, primary_key=True), "note": mapped_column(Text)}
    assert _columns.large_columns(_mapper(**columns)) == (("note", "Thing.note"),)
    columns = {"id": mapped_column(Integer, primary_key=True), "note": mapped_column(Text)}
    assert _columns.large_columns(_mapper(**columns, __pydantic_serializer__=object())) == ()


DICT_READERS = {
    "vars": "def export(self):\n        return vars(self)",
    "dunder": "def export(self):\n        return self.__dict__.items()",
    "property": "@property\n    def export(self):\n        return vars(self)",
    "comprehension": "def export(self):\n        return [n for n in [1] if vars(self)]",
}


def _thing(base: type) -> Any:
    columns = {"id": mapped_column(Integer, primary_key=True), "note": mapped_column(Text)}

    class Own(DeclarativeBase):
        pass

    names = {"__tablename__": "thing", "__module__": __name__, **columns}
    return inspect(type("Thing", (base, Own), names))


@pytest.mark.parametrize("how", DICT_READERS.values(), ids=DICT_READERS)
def test_a_class_that_reads_its_dict_is_taken_as_read(how: str) -> None:
    module: dict[str, Any] = {"__name__": "exporting"}
    exec(f"class Exported:\n    {how}\n", module)
    assert _columns.large_columns(_thing(module["Exported"])) == ()


def test_a_class_whose_methods_do_not() -> None:
    class Plain:
        def export(self) -> str:
            return "vars and __dict__"

    assert _columns.large_columns(_thing(Plain)) == (("note", "Thing.note"),)


def test_what_the_standard_library_does_with_a_dict_says_nothing() -> None:
    """``Namespace`` compares itself by ``vars()``."""
    assert _columns.large_columns(_thing(argparse.Namespace)) == (("note", "Thing.note"),)


def test_a_query_sent_by_a_file_that_reads_a_dict(engine: Engine, tmp_path: Path) -> None:
    source = (
        "from sqlalchemy import select\n\n"
        "def rows(session, entity):\n"
        "    return [{}(row) for row in session.scalars(select(entity))]\n"
    )
    found = {}
    for reader in ("vars", "str"):
        path = tmp_path / f"{reader}_rows.py"
        path.write_text(source.format(reader))
        module: dict[str, Any] = {"__name__": path.stem}
        exec(compile(path.read_text(), str(path), "exec"), module)
        rows = module["rows"]
        found[reader] = _found(engine, lambda session, rows=rows: rows(session, Article))
    assert found == {"vars": [], "str": BODY}


@pytest.mark.parametrize(
    "text", ["my__dict__x = envvars(1)", "x = 'vars(row)'", "y = config.vars", "{% if x %}", ""]
)
def test_a_file_that_only_seems_to(tmp_path: Path, text: str) -> None:
    path = tmp_path / "words.py"
    path.write_text(text)
    assert not _columns.reads_a_dict(str(path))


# ------------------------------------------------------------------- what is replaced


def test_only_large_columns_are_switched(engine: Engine) -> None:
    with record(kinds="unused_column"), Session(engine) as session:
        _through_selectinload(session)
        switched = {
            f"{entity.__name__}.{name}"
            for entity in (Author, Article)
            for name, value in inspect_module.getmembers_static(entity)
            if isinstance(value, InstrumentedAttribute) and type(value) is not InstrumentedAttribute
        }
    assert switched == {"Article.body"}
    assert type(inspect_module.getattr_static(Article, "body")) is InstrumentedAttribute


def test_a_switched_column_gives_the_same_sql_and_cache_key(engine: Engine) -> None:
    def statement() -> Any:
        return select(Article.body, func.length(Article.body)).where(Article.body.like("a%"))

    before = render(statement()), statement()._generate_cache_key().key
    with record(kinds="unused_column"), Session(engine) as session:
        _titles(session)
        assert type(inspect_module.getattr_static(Article, "body")) is not InstrumentedAttribute
        during = render(statement()), statement()._generate_cache_key().key
        assert len(session.execute(select(Article.body)).all()) == 6
    assert during == before


def test_an_object_behaves_as_ever(engine: Engine) -> None:
    with record(kinds="unused_column"), Session(engine) as session:
        first, second = session.scalars(select(Article)).all()[:2]
        first.body = "changed"
        assert inspect(first).attrs.body.history.added == ["changed"]
        session.commit()
        assert first.body == "changed"
        assert second.body == "long"
        with pytest.raises(AttributeError):
            _ = Article(title="x").author.name


# ------------------------------------------------------------------- the whole suite


@pytest.fixture
def project(pytester: pytest.Pytester) -> pytest.Pytester:
    pytester.makeini(
        "[pytest]\nqueryspy_fail_on = unused_column, unused_eager_load\n"
        "asyncio_default_fixture_loop_scope = function\n"
    )
    pytester.makepyfile(
        blog="""
        from sqlalchemy import String, Text, create_engine, select
        from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

        class Base(DeclarativeBase):
            pass

        class Article(Base):
            __tablename__ = "article"
            id: Mapped[int] = mapped_column(primary_key=True)
            title: Mapped[str] = mapped_column(String(100))
            body: Mapped[str] = mapped_column(Text)

        def engine():
            engine = create_engine("sqlite://")
            Base.metadata.create_all(engine)
            with Session(engine) as session:
                session.add_all(Article(title=str(n), body="b") for n in range(3))
                session.commit()
            return engine

        def newest(session):
            return session.scalars(select(Article)).all()
        """
    )
    return pytester


TITLES = """
from blog import *

def test_titles():
    with Session(engine()) as session:
        assert [article.title for article in newest(session)] == ["0", "1", "2"]
"""


@pytest.mark.parametrize("workers", [[], ["-n", "2"]], ids=["serial", "xdist"])
def test_the_suite_decides(project: pytest.Pytester, workers: list[str]) -> None:
    project.makepyfile(test_titles=TITLES, test_more=TITLES)
    result = project.runpytest_subprocess("-p", "no:asyncio", *workers)
    result.stdout.fnmatch_lines(
        [
            "queryspy: no test reads what these queries load",
            "*unused column: Article.body came with 6 objects and nothing read it",
            "*in newest*",
        ]
    )
    assert result.ret == pytest.ExitCode.TESTS_FAILED
    project.makepyfile(
        test_bodies=TITLES.replace("title", "body").replace('"0", "1", "2"', '*"bbb"')
    )
    result = project.runpytest_subprocess("-p", "no:asyncio", *workers)
    assert result.ret == pytest.ExitCode.OK


def test_the_baseline_takes_it(project: pytest.Pytester) -> None:
    project.makepyfile(test_titles=TITLES)
    arguments = ["-p", "no:asyncio", "--queryspy-baseline=known.json"]
    result = project.runpytest_subprocess(*arguments, "--queryspy-baseline-update")
    result.stdout.fnmatch_lines(["queryspy: wrote 1 baseline entry to known.json"])
    result = project.runpytest_subprocess(*arguments)
    assert result.ret == pytest.ExitCode.OK
    result = project.runpytest_subprocess(*arguments, "-k", "titles")
    result.stdout.no_fnmatch_line("*no longer occur*")


def test_one_test_can_be_told_to_decide(project: pytest.Pytester) -> None:
    marked = TITLES.replace(
        "def test",
        """@pytest.mark.queryspy(fail_on="unused_column")
def test""",
    ).replace("from blog", "import pytest\nfrom blog")
    project.makepyfile(test_titles=marked)
    result = project.runpytest_subprocess("-p", "no:asyncio")
    result.stdout.fnmatch_lines(["*UnusedColumnError*", "*Article.body came with 3 objects*"])
    result.assert_outcomes(failed=1)
