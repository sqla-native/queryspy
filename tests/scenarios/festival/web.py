"""Pages and endpoints: FastAPI, Flask, Pydantic, Jinja and plain serializers."""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Callable
from typing import Annotated, Any

from fastapi import Depends, FastAPI
from flask import Flask, jsonify
from jinja2 import DictLoader, Environment
from pydantic import BaseModel, ConfigDict, TypeAdapter, computed_field
from sqlalchemy import func, select
from sqlalchemy.orm import Session, defer, joinedload, load_only, selectinload
from starlette.testclient import TestClient

from .catalogue import found, silent
from .market import Order, OrderLine, Product, Stall
from .models import UPCOMING, Interview, Show, Ticket, Troupe

# ---------------------------------------------------------------- response models


class Out(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class TicketOut(Out):
    code: str


class TroupeOut(Out):
    name: str


class ShowOut(Out):
    title: str
    tickets: list[TicketOut]


class ShowWithTroupe(Out):
    title: str
    troupe: TroupeOut


class TitleOut(Out):
    id: int
    title: str


class InterviewOut(Out):
    headline: str


class ProductOut(Out):
    name: str


class LineOut(Out):
    quantity: int
    product: ProductOut


class OrderOut(Out):
    id: int
    lines: list[LineOut]


def _get(session: Session, model: Any, endpoint: Callable[..., Any], calls: int = 1) -> Any:
    """Ask a FastAPI application for what ``endpoint`` returns, ``calls`` times."""
    app = FastAPI()

    def current() -> Session:
        return session

    def route(own: Any) -> Any:
        return endpoint(own)

    # Not a string, which FastAPI could not resolve from in here.
    route.__annotations__["own"] = Annotated[Session, Depends(current)]

    app.get("/", response_model=model)(route)
    with TestClient(app) as client:
        answers = [client.get("/").raise_for_status().json() for _ in range(calls)]
    return answers[-1]


@found(lazy_load="Show.tickets")
def fastapi_response_model(session: Session) -> Any:
    return _get(session, list[ShowOut], lambda own: own.scalars(UPCOMING).all())


@silent
def fastapi_response_model_loaded(session: Session) -> Any:
    shows = UPCOMING.options(selectinload(Show.tickets))
    return _get(session, list[ShowOut], lambda own: own.scalars(shows).all())


@found(lazy_load="Show.troupe")
def fastapi_parent_in_the_response(session: Session) -> Any:
    session.expunge_all()
    return _get(session, list[ShowWithTroupe], lambda own: own.scalars(UPCOMING).all())


@silent
def fastapi_response_without_the_relationship(session: Session) -> Any:
    return _get(session, list[TitleOut], lambda own: own.scalars(UPCOMING).all())


@silent
def fastapi_objects_as_they_are(session: Session) -> Any:
    """No response model, so everything that was loaded is in the answer."""
    shows = UPCOMING.options(selectinload(Show.interviews))
    return _get(session, None, lambda own: own.scalars(shows).all())


@found(unused_eager_load="Show.tickets")
def fastapi_loads_what_the_response_leaves_out(session: Session) -> Any:
    shows = UPCOMING.options(selectinload(Show.tickets))
    return _get(session, list[TitleOut], lambda own: own.scalars(shows).all())


@found(unused_column="Interview.transcript")
def fastapi_reads_a_whole_row_for_a_line(session: Session) -> Any:
    return _get(session, list[InterviewOut], lambda own: own.scalars(select(Interview)).all())


@silent
def fastapi_reads_only_the_line(session: Session) -> Any:
    light = select(Interview).options(defer(Interview.transcript))
    return _get(session, list[InterviewOut], lambda own: own.scalars(light).all())


@found(lazy_load="Order.lines and OrderLine.product")
def fastapi_two_levels_of_models(session: Session) -> Any:
    session.scalars(select(Product)).all()
    return _get(session, list[OrderOut], lambda own: own.scalars(select(Order)).all())


@silent
def fastapi_two_levels_of_models_loaded(session: Session) -> Any:
    lines = selectinload(Order.lines).joinedload(OrderLine.product)
    orders = select(Order).options(lines)
    return _get(session, list[OrderOut], lambda own: own.scalars(orders).all())


@found(repeated_statement="FROM ticket")
def fastapi_list_of_dictionaries(session: Session) -> Any:
    def shows(own: Session) -> list[dict[str, Any]]:
        sold = select(func.count(Ticket.id))
        return [
            {"title": show.title, "sold": own.scalar(sold.where(Ticket.show_id == show.id))}
            for show in own.scalars(UPCOMING).all()
        ]

    return _get(session, None, shows)


@silent
def fastapi_list_of_dictionaries_from_one_query(session: Session) -> Any:
    def shows(own: Session) -> list[dict[str, Any]]:
        sold = select(Show.title, func.count(Ticket.id)).join(Show.tickets).group_by(Show.id)
        return [{"title": title, "sold": count} for title, count in own.execute(sold)]

    return _get(session, None, shows)


# -------------------------------------------------------------------------- pydantic


@found(lazy_load="Show.tickets")
def pydantic_validates_objects(session: Session) -> Any:
    return [ShowOut.model_validate(show).model_dump() for show in session.scalars(UPCOMING)]


@silent
def pydantic_validates_loaded_objects(session: Session) -> Any:
    shows = session.scalars(UPCOMING.options(selectinload(Show.tickets))).all()
    return TypeAdapter(list[ShowOut]).validate_python(shows, from_attributes=True)


class SoldOut(Out):
    title: str
    sold: int
    """A hybrid, which counts the tickets in Python."""


@found(lazy_load="Show.tickets")
def pydantic_reads_a_hybrid(session: Session) -> Any:
    return [SoldOut.model_validate(show) for show in session.scalars(UPCOMING)]


class Computed(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)
    show: Show

    @computed_field  # type: ignore[prop-decorator]
    @property
    def troupe(self) -> str:
        return self.show.troupe.name


@found(lazy_load="Show.troupe")
def pydantic_computes_a_field(session: Session) -> Any:
    return [Computed(show=show).troupe for show in session.scalars(UPCOMING)]


# ------------------------------------------------------------------------------ flask


def _flask(view: Callable[[], Any]) -> Any:
    app = Flask(__name__)
    app.add_url_rule("/", view_func=view, endpoint="page")
    answer = app.test_client().get("/")
    assert answer.status_code == 200, answer.text
    return answer.text


@found(lazy_load="Show.tickets")
def flask_view(session: Session) -> Any:
    def view() -> Any:
        return jsonify({show.title: len(show.tickets) for show in session.scalars(UPCOMING)})

    return _flask(view)


@silent
def flask_view_loaded(session: Session) -> Any:
    def view() -> Any:
        shows = session.scalars(UPCOMING.options(selectinload(Show.tickets)))
        return jsonify({show.title: len(show.tickets) for show in shows})

    return _flask(view)


@found(repeated_statement="FROM show WHERE show.id = :")
def flask_view_with_a_basket(session: Session) -> Any:
    return _flask(lambda: jsonify([session.get(Show, n).title for n in (1, 2, 3)]))  # type: ignore[union-attr]


@silent
def flask_view_with_a_basket_at_once(session: Session) -> Any:
    def view() -> Any:
        return jsonify(list(session.scalars(select(Show.title).where(Show.id.in_([1, 2, 3])))))

    return _flask(view)


# -------------------------------------------------------------------------- templates


PAGES = Environment(
    autoescape=True,
    loader=DictLoader(
        {
            "shows": "{% for show in shows %}{{ show.title }}: "
            "{% for ticket in show.tickets %}{{ ticket.code }} {% endfor %}{% endfor %}",
            "titles": "{% for show in shows %}{{ show.title }}{% endfor %}",
            "troupes": "{% for show in shows %}{% include 'troupe' %}{% endfor %}",
            "troupe": "{{ show.troupe.name }}",
            "sold": "{% for show in shows %}{{ show.tickets | length }}{% endfor %}",
            "maybe": "{% for show in shows %}{% if show.id > 2 %}{{ show.troupe.name }}"
            "{% endif %}{% endfor %}",
        }
    ),
)


def _page(name: str, shows: Any) -> str:
    return PAGES.get_template(name).render(shows=shows)


@found(lazy_load="Show.tickets")
def template_with_a_loop(session: Session) -> Any:
    return _page("shows", session.scalars(UPCOMING).all())


@silent
def template_with_a_loop_loaded(session: Session) -> Any:
    return _page("shows", session.scalars(UPCOMING.options(selectinload(Show.tickets))).all())


@silent
def template_of_titles(session: Session) -> Any:
    return _page("titles", session.scalars(UPCOMING.options(load_only(Show.title))).all())


@found(lazy_load="Show.troupe")
def template_that_includes_another(session: Session) -> Any:
    return _page("troupes", session.scalars(UPCOMING).all())


@silent
def template_that_includes_another_loaded(session: Session) -> Any:
    return _page("troupes", session.scalars(UPCOMING.options(joinedload(Show.troupe))).all())


@found(lazy_load="Show.tickets")
def template_with_a_filter(session: Session) -> Any:
    return _page("sold", session.scalars(UPCOMING).all())


@found(lazy_load="Show.troupe")
def template_with_a_condition(session: Session) -> Any:
    return _page("maybe", session.scalars(UPCOMING).all())


@silent
def template_with_a_condition_loaded(session: Session) -> Any:
    return _page("maybe", session.scalars(UPCOMING.options(joinedload(Show.troupe))).all())


# -------------------------------------------------------------------- other serializers


@dataclasses.dataclass
class Row:
    title: str
    troupe: str

    @classmethod
    def of(cls, show: Show) -> Row:
        return cls(show.title, show.troupe.name)


@found(lazy_load="Show.troupe")
def dataclass_made_of_each(session: Session) -> Any:
    return [dataclasses.asdict(Row.of(show)) for show in session.scalars(UPCOMING)]


@silent
def dataclass_made_of_each_loaded(session: Session) -> Any:
    shows = session.scalars(UPCOMING.options(joinedload(Show.troupe)))
    return [dataclasses.asdict(Row.of(show)) for show in shows]


class Encoder(json.JSONEncoder):
    def default(self, o: Any) -> Any:
        if isinstance(o, Troupe):
            return {"name": o.name, "shows": [show.title for show in o.shows]}
        return super().default(o)


@found(lazy_load="Troupe.shows")
def json_encoder_that_knows_the_models(session: Session) -> Any:
    return json.dumps(session.scalars(select(Troupe)).all(), cls=Encoder)


@silent
def json_encoder_given_loaded_models(session: Session) -> Any:
    troupes = session.scalars(select(Troupe).options(selectinload(Troupe.shows)))
    return json.dumps(troupes.all(), cls=Encoder)


@found(lazy_load="Stall.products")
def sorted_by_what_is_inside(session: Session) -> Any:
    return sorted(session.scalars(select(Stall)), key=lambda stall: len(stall.products))


@found(lazy_load="Show.tickets")
def csv_of_everything(session: Session) -> Any:
    lines = (
        f"{show.title};{ticket.code}"
        for show in session.scalars(UPCOMING)
        for ticket in show.tickets
    )
    return "\n".join(lines)
