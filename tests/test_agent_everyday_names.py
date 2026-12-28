"""A place asked for by another ordinary name is found, and the building's own word comes first."""

import pytest

pytestmark = pytest.mark.unit

from orchestrator.services.agent import catalogue as cat  # noqa: E402
from orchestrator.services.agent import everyday_names  # noqa: E402


def _place(iri, kind, *names, floor=0):
    return cat.Place(iri, kind, names[0], floor=floor, names={cat.tokens(n) for n in names})


def _map(*places):
    book = cat.Catalogue.__new__(cat.Catalogue)
    book.places = {p.iri: p for p in places}
    book.silent, book.at, book.children, book.outside = {}, {}, {}, None
    return book


HALL = _place("r", "room", "Room 0.01", "Room 0.01 Main Reception")
DOOR = _place("e", "zone", "Main Building Entrance")
MEET = _place("a", "zone", "Fire Assembly Point B", "Fire Assembly Point B rear car park")
CARS = _place("p", "zone", "Ground Level Parking")
WC1 = _place("w1", "room", "Restroom 1.10", floor=1)
WC2 = _place("w2", "room", "Restroom 2.10", floor=2)


@pytest.mark.parametrize(
    "said", ["lobby", "the main lobby", "Foyer", "front desk", "the lobby area"]
)
def test_a_lobby_is_the_reception_where_nothing_is_called_a_lobby(said):
    """One question in ninety says lobby, foyer or atrium, and "nothing is named" that was told."""
    got = _map(HALL, DOOR).resolve(said)
    assert got.status == cat.FOUND and got.main is HALL
    assert "read as Room 0.01" in got.note


def test_the_buildings_own_word_comes_first():
    own = _place("l", "room", "Lobby")
    assert _map(HALL, own).resolve("lobby").main is own
    assert _map(HALL, DOOR).resolve("entrance").main is DOOR


def test_a_car_park_is_not_the_assembly_point_beside_it():
    got = _map(MEET, CARS).resolve("car park")
    assert got.main is CARS
    # With nothing else that parks cars, what was found before stays.
    assert _map(MEET).resolve("car park").main is MEET


def test_several_washrooms_are_several():
    got = _map(WC1, WC2).resolve("washrooms")
    assert got.status == cat.SEVERAL and len(got.candidates) == 2


@pytest.mark.parametrize(
    "said",
    ["Room 7.31", "lift lobby fan", "lobby temperature sensor", "library", "", "the stairs door"],
)
def test_words_that_name_more_than_the_place_have_no_other_name(said):
    assert everyday_names.others(said) == []


def test_the_floor_stays_beside_the_other_name():
    assert "kitchen on floor 2" in everyday_names.others("break room on floor 2")


@pytest.mark.parametrize(
    "question, floor",
    [
        ("Can you give me the floor plan for the lobby?", 0),
        ("show me a map of the main building entrance please", 0),
        ("floor plan of floor 3", None),
        ("a map of Room 7.31", None),
        ("a plan for the washrooms", None),  # on two floors
        ("what is the plan for the fire drill?", None),
    ],
)
def test_a_plan_of_a_named_place_is_that_of_its_floor(monkeypatch, question, floor):
    """The plan of the lobby was asked back, which floor, and then nothing at all was shown."""
    import asyncio

    from orchestrator.services.agent import first_attempt as fa

    monkeypatch.setattr(fa, "enabled", lambda: True)
    book = _map(HALL, DOOR, WC1, WC2)
    assert asyncio.run(fa.floor_of_what_is_named(question, book)) == floor
    monkeypatch.setattr(fa, "enabled", lambda: False)
    assert asyncio.run(fa.floor_of_what_is_named(question, book)) is None


def test_all_of_a_kind_are_not_read_as_the_one_whose_name_holds_the_word():
    """The power of "the lifts" was given as that of the goods lift."""
    assert "lift" not in everyday_names.others("the lifts")
    assert "the lift" not in everyday_names.others("the lifts")
    assert "the elevator" in everyday_names.others("the lifts")
