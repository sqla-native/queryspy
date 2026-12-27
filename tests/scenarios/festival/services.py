"""Code in layers: repositories, units of work, jobs, caches, signals, resolvers."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from functools import cached_property, lru_cache
from typing import Any, Generic, TypeVar

from sqlalchemy import event, func, select
from sqlalchemy.orm import Session, joinedload, selectinload

from .catalogue import found, silent
from .market import Area, Buyer, Order, OrderLine, Product, Stall

T = TypeVar("T")

# -------------------------------------------------------------------- repositories


class Repository(Generic[T]):
    """One for every entity, with the methods everybody writes."""

    entity: type[T]

    def __init__(self, session: Session) -> None:
        self.session = session

    def get(self, number: int) -> T | None:
        return self.session.get(self.entity, number)

    def all(self, *options: Any) -> list[T]:
        return list(self.session.scalars(select(self.entity).options(*options)))

    def by_name(self, name: str) -> T | None:
        query = select(self.entity).filter_by(name=name)
        return self.session.scalars(query).one_or_none()

    def by_names(self, names: Iterable[str]) -> dict[str, T]:
        column: Any = self.entity.name  # type: ignore[attr-defined]
        rows: Any = self.session.scalars(select(self.entity).where(column.in_(list(names))))
        return {row.name: row for row in rows}

    def exists(self, name: str) -> bool:
        return self.by_name(name) is not None


class Stalls(Repository[Stall]):
    entity = Stall

    def with_products(self) -> list[Stall]:
        return self.all(selectinload(Stall.products))


class Products(Repository[Product]):
    entity = Product


NAMES = [f"Food {number}" for number in range(1, 5)]


@found(repeated_statement="WHERE stall.name = :")
def generic_repository_asked_for_each(session: Session) -> Any:
    stalls = Stalls(session)
    return [stalls.by_name(name) for name in NAMES]


@silent
def generic_repository_asked_for_all(session: Session) -> Any:
    return Stalls(session).by_names(NAMES)


@found(repeated_statement="WHERE stall.name = :")
def checked_for_existence_one_by_one(session: Session) -> Any:
    stalls = Stalls(session)
    return [name for name in [*NAMES, "Food 9"] if not stalls.exists(name)]


@found(lazy_load="Stall.products")
def service_loops_over_what_the_repository_gave(session: Session) -> Any:
    return {stall.name: len(stall.products) for stall in Stalls(session).all()}


@silent
def repository_loads_what_the_service_reads(session: Session) -> Any:
    return {stall.name: len(stall.products) for stall in Stalls(session).with_products()}


@silent
def repository_asked_about_different_things(session: Session) -> Any:
    stalls, products = Stalls(session), Products(session)
    return stalls.by_name("Food 1"), products.by_name("Food 1, size 1"), stalls.get(3)


@found(repeated_statement="WHERE stall.name = :", lazy_load="Stall.products")
def each_looked_up_and_then_opened(session: Session) -> Any:
    stalls = Stalls(session)
    found_ = [stall for name in NAMES if (stall := stalls.by_name(name))]
    return [len(stall.products) for stall in found_]


@silent
def map_built_once_and_used_for_each(session: Session) -> Any:
    areas = {area.id: area for area in session.scalars(select(Area))}
    return [areas[stall.area_id].name for stall in session.scalars(select(Stall))]


# ------------------------------------------------------------------- unit of work


class Work:
    """Opens a session for each piece of work, as many a project does."""

    def __init__(self, session: Session) -> None:
        self.bind = session.get_bind()

    @contextmanager
    def __call__(self) -> Iterator[Session]:
        with Session(self.bind) as session, session.begin():
            yield session


@found(repeated_statement="FROM product WHERE")
def unit_of_work_per_item(session: Session) -> Any:
    work = Work(session)

    def name_of(number: int) -> str | None:
        with work() as own:
            product = own.get(Product, number)
            return product and product.name

    return [name_of(number) for number in range(1, 6)]


@silent
def one_unit_of_work_for_all(session: Session) -> Any:
    with Work(session)() as own:
        names = own.scalars(select(Product.name).where(Product.id.in_(range(1, 6))))
        return list(names)


@found(repeated_statement='FROM "order" WHERE')
def job_per_id(session: Session) -> Any:
    work = Work(session)

    def remind(number: int) -> str | None:
        with work() as own:
            order = own.get(Order, number)
            return order and order.state

    return [remind(number) for number in session.scalars(select(Order.id)).all()]


@silent
def job_per_batch(session: Session) -> Any:
    numbers = range(1, 201)
    states = []
    for start in range(0, len(numbers), 50):
        batch = select(Order).where(Order.id.in_(numbers[start : start + 50]))
        states += [order.state for order in session.scalars(batch)]
    return states


# --------------------------------------------------------------------------- caches


@silent
def cache_asked_for_the_same(session: Session) -> Any:
    @lru_cache
    def area(number: int) -> Area | None:
        return session.scalars(select(Area).where(Area.id == number)).one_or_none()

    return [area(1) for _ in range(5)]


@found(repeated_statement="FROM area")
def cache_asked_for_something_else_each_time(session: Session) -> Any:
    @lru_cache
    def area(number: int) -> Area | None:
        return session.scalars(select(Area).where(Area.id == number)).one_or_none()

    return [area(number) for number in range(1, 6)]


@silent
def cache_filled_before_it_is_asked(session: Session) -> Any:
    known = {product.id: product for product in session.scalars(select(Product))}
    return [known[number].name for number in range(1, 6)]


class Report:
    def __init__(self, session: Session, stall: Stall) -> None:
        self.session, self.stall = session, stall

    @cached_property
    def turnover(self) -> int:
        lines = select(func.sum(OrderLine.quantity)).join(Order)
        return self.session.scalar(lines.where(Order.stall_id == self.stall.id)) or 0


@found(repeated_statement="SELECT sum(order_line.quantity)")
def property_remembered_per_object(session: Session) -> Any:
    reports = [Report(session, stall) for stall in session.scalars(select(Stall)).all()]
    return [report.turnover + report.turnover for report in reports]


@silent
def property_remembered_and_read_often(session: Session) -> Any:
    report = Report(session, session.scalars(select(Stall).limit(1)).one())
    return [report.turnover for _ in range(5)]


@silent
def turnover_of_every_stall(session: Session) -> Any:
    lines = select(Order.stall_id, func.sum(OrderLine.quantity)).join(OrderLine)
    turnover = session.execute(lines.group_by(Order.stall_id))
    return {stall: quantity for stall, quantity in turnover}


# --------------------------------------------------------------- resolvers of a graph


class Loader:
    """Collects keys and asks for all of them the first time one is needed."""

    def __init__(self, batch: Callable[[list[int]], dict[int, Any]]) -> None:
        self.batch, self.waiting = batch, dict.fromkeys(range(0))
        self.known: dict[int, Any] = {}

    def later(self, key: int) -> Callable[[], Any]:
        self.waiting[key] = None
        return lambda: self._now(key)

    def _now(self, key: int) -> Any:
        if self.waiting:
            self.known |= self.batch(list(self.waiting))
            self.waiting.clear()
        return self.known.get(key)


def _products_by_stall(session: Session, stalls: list[int]) -> dict[int, list[Product]]:
    groups: dict[int, list[Product]] = defaultdict(list)
    for product in session.scalars(select(Product).where(Product.stall_id.in_(stalls))):
        groups[product.stall_id].append(product)
    return groups


@found(lazy_load="Stall.products")
def field_resolved_on_each_parent(session: Session) -> Any:
    resolvers = {"name": lambda stall: stall.name, "products": lambda stall: len(stall.products)}
    stalls = session.scalars(select(Stall))
    return [{field: resolve(stall) for field, resolve in resolvers.items()} for stall in stalls]


@silent
def field_resolved_by_a_loader(session: Session) -> Any:
    loader = Loader(lambda stalls: _products_by_stall(session, stalls))
    later = [loader.later(stall.id) for stall in session.scalars(select(Stall))]
    return [len(products()) for products in later]


@found(repeated_statement="FROM product WHERE product.stall_id IN")
def loader_that_never_waits(session: Session) -> Any:
    loader = Loader(lambda stalls: _products_by_stall(session, stalls))
    return [loader.later(stall.id)() for stall in session.scalars(select(Stall)).all()]


@silent
def loader_with_a_largest_batch(session: Session) -> Any:
    numbers = [stall.id for stall in session.scalars(select(Stall))]
    parts = [numbers[start : start + 2] for start in range(0, len(numbers), 2)]
    return [_products_by_stall(session, part) for part in parts]


@found(repeated_statement="FROM product WHERE product.stall_id IN")
def a_short_list_for_each_area(session: Session) -> Any:
    """As short as the pieces above, and one query could take all of them."""
    areas: dict[int, list[int]] = defaultdict(list)
    for stall in session.scalars(select(Stall)):
        areas[stall.area_id].append(stall.id)
    return [_products_by_stall(session, stalls) for stalls in areas.values()]


@found(repeated_statement="FROM area")
def the_same_area_for_each_stall(session: Session) -> Any:
    """One answer would do for all of them, and it does not decide when to stop."""
    return [
        (stall.name, session.scalar(select(Area.name).where(Area.id == 1)))
        for stall in session.scalars(select(Stall)).all()
    ]


# --------------------------------------------------------------- listeners and rules


@found(repeated_statement="FROM area")
def lookup_in_a_listener_per_object(session: Session) -> None:
    def check(mapper: Any, connection: Any, stall: Stall) -> None:
        connection.execute(select(Area.name).where(Area.id == stall.area_id)).one()

    event.listen(Stall, "before_insert", check)
    try:
        session.add_all(Stall(name=f"New {number}", area_id=number) for number in range(1, 5))
        session.flush()
    finally:
        event.remove(Stall, "before_insert", check)


RULES: list[Callable[[Session, str], bool]] = [
    lambda session, name: Stalls(session).exists(name),
    lambda session, name: Products(session).exists(name),
    lambda session, name: session.scalar(select(Buyer.id).filter_by(name=name)) is not None,
]


@silent
def one_name_and_a_few_rules(session: Session) -> Any:
    return any(rule(session, "Nobody") for rule in RULES)


@found(repeated_statement="WHERE stall.name = :")
def every_name_and_a_rule(session: Session) -> Any:
    return [name for name in NAMES if RULES[0](session, name)]


@silent
def dashboard_of_unrelated_numbers(session: Session) -> Any:
    return {
        "stalls": session.scalar(select(func.count(Stall.id))),
        "new": session.scalar(select(func.count(Order.id)).where(Order.state == "new")),
        "largest": session.scalar(select(func.max(OrderLine.quantity))),
        "buyers": session.scalar(select(func.count()).select_from(Buyer)),
    }


@found(repeated_statement='FROM "order"')
def dashboard_of_the_same_number_by_state(session: Session) -> Any:
    count = select(func.count(Order.id))
    return {
        state: session.scalar(count.where(Order.state == state))
        for state in ("new", "paid", "sent", "lost")
    }


@silent
def dashboard_grouped_by_state(session: Session) -> Any:
    states = select(Order.state, func.count(Order.id)).group_by(Order.state)
    return {state: count for state, count in session.execute(states)}


@found(lazy_load="Order.buyer")
def letters_to_the_buyers(session: Session) -> Any:
    def letter(order: Order) -> str:
        return f"Dear {order.buyer.name}"

    session.expunge_all()
    return "\n".join(letter(order) for order in session.scalars(select(Order)))


@silent
def letters_to_the_buyers_at_once(session: Session) -> Any:
    orders = session.scalars(select(Order).options(joinedload(Order.buyer)))
    return "\n".join(f"Dear {order.buyer.name}" for order in orders)


@found(repeated_statement="FROM stall")
def recursive_function_with_a_query_in_it(session: Session) -> Any:
    def inside(area: int) -> list[str]:
        names = list(session.scalars(select(Stall.name).where(Stall.area_id == area)))
        for inner in areas.get(area, ()):
            names += inside(inner)
        return names

    areas: dict[int, list[int]] = defaultdict(list)
    for number, around in session.execute(select(Area.id, Area.around_id)):
        if around is not None:
            areas[around].append(number)
    return inside(1)
