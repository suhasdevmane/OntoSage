"""A manager's export of readings, in the shapes building systems save them in."""

from datetime import datetime

import pytest

from orchestrator.services import readings_file as rf
from orchestrator.services.agent.catalogue import Point

pytestmark = pytest.mark.unit


def sensor(name, label, uuid):
    return Point(f"http://example.net/mill#{name}", label, ("Sensor",), uuid, "readings", "", ())


SENSORS = [
    sensor("AHU1_SAT", "AHU 1 supply air temperature", "AHU-1/SAT"),
    sensor("R102_CO2", "Room 1.02 CO2", "3001"),
    sensor("R102_T", "Room 1.02 temperature [°C]", "3002"),
    sensor("Fan1", "Fan 1 status", "3003"),
]
UNITS = {"AHU-1/SAT": "°C", "3001": "ppm", "3002": "°C", "3003": ""}


def load(tmp_path, text, name="export.csv", zone="UTC", order="", given=None):
    path = tmp_path / name
    path.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
    names = rf.Names.of(SENSORS, given)
    export = rf.Export(path, names, lambda p: UNITS[p.uuid], zone, order).understand()
    return export, [(p.uuid, at, round(v, 3)) for p, at, v in export.readings()]


def test_a_column_for_each_sensor_under_a_title(tmp_path):
    export, got = load(
        tmp_path,
        "Trend export\nSite: The Mill\n\n"
        "Timestamp,AHU 1 Supply Air Temperature (°C),room_1.02_co2,Boiler 9\n"
        "2026-12-01 09:00,18.5,612,1\n2026-12-01 09:10,18.7,,2\n",
    )
    assert export.shape == rf.WIDE
    assert got == [
        ("AHU-1/SAT", datetime(2026, 12, 1, 9, 0), 18.5),
        ("3001", datetime(2026, 12, 1, 9, 0), 612.0),
        ("AHU-1/SAT", datetime(2026, 12, 1, 9, 10), 18.7),
    ]
    said = "\n".join(rf.in_words(export))
    assert "2 sensors, 3 readings" in said and "'Boiler 9': no sensor has this name" in said


def test_a_row_for_each_reading_with_its_unit_beside_it(tmp_path):
    export, got = load(
        tmp_path,
        "point,when,value,units,quality\n"
        "3002,12/13/2026 01:30:00 PM,70.7,°F,good\n"
        "3001,12/13/2026 01:30:00 PM,640,ppm,good\n",
    )
    assert export.shape == rf.LONG
    assert got == [
        ("3002", datetime(2026, 12, 13, 13, 30), 21.5),
        ("3001", datetime(2026, 12, 13, 13, 30), 640.0),
    ]
    assert "converted from °F to °C" in "\n".join(rf.in_words(export))


def test_an_export_with_decimal_commas_and_local_time(tmp_path):
    _, got = load(
        tmp_path,
        "Datum;Uhrzeit;AHU1_SAT;R102_CO2\n24.12.2026;09:00;18,5;1.012\n24.12.2026;09:10;18,75;998\n",
        zone="Europe/Berlin",
    )
    assert got == [
        ("AHU-1/SAT", datetime(2026, 12, 24, 8, 0), 18.5),
        ("3001", datetime(2026, 12, 24, 8, 0), 1012.0),
        ("AHU-1/SAT", datetime(2026, 12, 24, 8, 10), 18.75),
        ("3001", datetime(2026, 12, 24, 8, 10), 998.0),
    ]


def test_a_file_for_each_sensor(tmp_path):
    export, got = load(
        tmp_path, "time\tValue (°F)\n1796115600\t68\n", name="Room 1.02 temperature.tsv"
    )
    assert export.shape == rf.SINGLE
    assert got == [("3002", datetime(2026, 12, 1, 9, 0), 20.0)]


def test_an_excel_file(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    book = openpyxl.Workbook()
    book.active.append(["Time", "R102_CO2"])
    book.active.append([datetime(2026, 12, 1, 9, 0), 612])
    book.save(tmp_path / "x.xlsx")
    _, got = load(tmp_path, (tmp_path / "x.xlsx").read_bytes(), name="y.xlsx")
    assert got == [("3001", datetime(2026, 12, 1, 9, 0), 612.0)]


def test_states_are_one_and_nought_and_other_words_are_left_out(tmp_path):
    export, got = load(
        tmp_path,
        "time,Fan 1 status\n2026-12-01 09:00,On\n2026-12-01 09:10,off\n2026-12-01 09:20,tripped\n"
        "2026-12-01 09:30,n/a\n",
    )
    assert [v for _, _, v in got] == [1.0, 0.0]
    said = "\n".join(rf.in_words(export))
    assert "'tripped' (1)" in said and "1 cells are empty" in said


@pytest.mark.parametrize("backwards", [False, True])
def test_the_hour_that_comes_twice_in_autumn_is_two_hours(tmp_path, backwards):
    rows = ["00:00", "00:30", "01:00", "01:30", "01:00", "01:30", "02:00"]
    lines = [f"25/10/2026 {t},{i}" for i, t in enumerate(rows)]
    lines = lines[::-1] if backwards else lines
    _, got = load(tmp_path, "\n".join(["time,R102_CO2", *lines]), zone="Europe/London")
    at = {v: t for _, t, v in got}
    assert [at[float(i)].strftime("%d %H:%M") for i in range(7)] == [
        "24 23:00", "24 23:30", "25 00:00", "25 00:30", "25 01:00", "25 01:30", "25 02:00",
    ]  # fmt: skip


@pytest.mark.parametrize(
    "said, order, settled",
    [
        (["13/12/2026"], rf.DAY_FIRST, True),
        (["12/13/2026"], rf.MONTH_FIRST, True),
        (["01/12/2026", "02/12/2026", "03/12/2026"], rf.DAY_FIRST, True),  # days, not months, on
        (["12/01/2026", "12/02/2026", "12/03/2026"], rf.MONTH_FIRST, True),
        (["05/11/2026 09:00", "05/11/2026 10:00"], rf.DAY_FIRST, False),  # nobody can know
        (["11/02/2027"], rf.DAY_FIRST, True),  # the other one has not happened yet
        (["2026-02-03"], rf.DAY_FIRST, True),
    ],
)
def test_which_number_is_the_month(said, order, settled):
    now = datetime(2027, 3, 1) if "2027" in said[0] else datetime(2026, 12, 27)
    assert rf.order_of_dates(said, now) == (order, settled)


def test_a_unit_of_something_else_is_not_loaded(tmp_path):
    export, got = load(tmp_path, "time,R102_CO2 (kWh),AHU1_SAT\n2026-12-01 09:00,612,18\n")
    assert [u for u, _, _ in got] == ["AHU-1/SAT"]
    assert "it is in kWh and the sensor reads in ppm" in "\n".join(rf.in_words(export))


def test_a_list_of_names_places_what_the_model_calls_otherwise(tmp_path):
    (tmp_path / "names.csv").write_text("file,sensor\nTrend 17,AHU1_SAT\n", encoding="utf-8")
    given = rf.names_in(tmp_path / "names.csv")
    _, got = load(tmp_path, "time,Trend 17\n2026-12-01 09:00,18\n", given=given)
    assert got == [("AHU-1/SAT", datetime(2026, 12, 1, 9, 0), 18.0)]
    with pytest.raises(rf.NotUnderstood, match="no sensor here"):
        rf.Names.of(SENSORS, {"Trend 17": "no such thing"})


@pytest.mark.parametrize(
    "text, said",
    [
        ("a,b\n1,2\n", "no column of dates"),
        ("2026-12-01 09:00,18\n2026-12-01 09:10,19\n", "no line of column names"),
        ("time,Trend 17\n2026-12-01 09:00,18\n", "none of its columns ('Trend 17')"),
        ("time,point,x,y\n2026-12-01 09:00,3001,1,2\n", "which column holds the reading"),
    ],
)
def test_a_file_that_cannot_be_read_says_what_is_missing(tmp_path, text, said):
    with pytest.raises(rf.NotUnderstood) as why:
        load(tmp_path, text)
    assert said in str(why.value)


@pytest.mark.parametrize(
    "text, value",
    [("1,234.5", 1234.5), ("-3", -3.0), ("21.3 °C", 21.3), ("1e3", 1000.0), ("21,5", 21.5),
     ("abc", None), ("", None), ("12:30", None)],
)  # fmt: skip
def test_a_number_as_people_write_it(text, value):
    got = rf.number(text)
    assert (got[0] if got else None) == value


# ---------------------------------------------------------------- as building systems write them
#: Each is the layout of a system in use, with made-up points: what the file holds, and the
#: readings that have to come out of it (sensor, UTC hour and minute, value).
EXPORTS = {
    # Tridium Niagara: a title, the zone's short name in each time, and a status beside the value.
    "Zone101_Temp.csv": (
        "history:/Station/Zone101_Temp\n26-Dec-26 12:00 AM EST to 27-Dec-26 12:00 AM EST\n"
        "Timestamp,Trend Flags,Status,Value (°F)\n26-Dec-26 12:00:00 AM EST,{ },{ok},68.2\n"
        "26-Dec-26 12:15:00 AM EST,{ },{down},0.0\n26-Dec-26 12:30:00 AM EST,{ },{ok},68.4\n",
        [("z101", "05:00", 68.2), ("z101", "05:30", 68.4)],
    ),
    # Johnson Controls Metasys: a row for each reading, the unit after the figure, states in words.
    "metasys.csv": (
        "Date / Time,Name Path Reference,Object Name,Object Value\n"
        "12/26/2026 12:00:00 AM,ADX:NAE1/FC-1.AHU1.SAT,AHU1.SAT,55.2 deg F\n"
        "12/26/2026 12:15:00 AM,ADX:NAE1/FC-1.AHU1.SFS,AHU1_SFS,On\n",
        [("AHU1.SAT", "05:00", 55.2), ("fan1", "05:15", 1.0)],
    ),
    # SkySpark: the distance from UTC and the city.
    "sky.csv": (
        "ts,AHU 1 supply air temperature,Zone 101 Temp\n"
        "2026-12-26T00:00:00-05:00 New_York,55.2°F,68.1°F\n"
        "2026-12-26T00:15:00-05:00 New_York,,68.3°F\n",
        [("AHU1.SAT", "05:00", 55.2), ("z101", "05:00", 68.1), ("z101", "05:15", 68.3)],
    ),
    # Siemens Insight: which point is Point_1 is said above the table.
    "insight.csv": (
        '"Key   Name:Suffix"\n"Point_1:","AHU1.SAT","","15 minutes"\n'
        '"Point_2:","Zone101_Temp","","15 minutes"\n"Time Interval:","15 Minutes"\n""\n'
        '"<>Date","Time","Point_1","Point_2"\n"12/26/2026","00:00:00","55.2","68.1"\n'
        '"12/26/2026","00:15:00","55.3","No Data"\n',
        [("AHU1.SAT", "05:00", 55.2), ("z101", "05:00", 68.1), ("AHU1.SAT", "05:15", 55.3)],
    ),
    # Schneider EBO: the point's path as its name, decimal commas.
    "ebo.csv": (
        "Timestamp;/Server 1/AHU1/AHU1.SAT\n26/12/2026 00:00:00,000;55,2\n"
        "26/12/2026 00:15:00,000;55,3\n",
        [("AHU1.SAT", "05:00", 55.2), ("AHU1.SAT", "05:15", 55.3)],
    ),
    # InfluxDB: the bounds of the query stand in every row before the time of the reading.
    "influx.csv": (
        ",result,table,_start,_stop,_time,_value,sensor\n"
        ",,0,2026-12-26T00:00:00Z,2026-12-27T00:00:00Z,2026-12-26T00:00:00Z,55.2,AHU1.SAT\n"
        ",,0,2026-12-26T00:00:00Z,2026-12-27T00:00:00Z,2026-12-26T00:15:00Z,55.4,AHU1.SAT\n",
        [("AHU1.SAT", "00:00", 55.2), ("AHU1.SAT", "00:15", 55.4)],
    ),
    # Home Assistant: a word where the sensor was away.
    "ha.csv": (
        "entity_id,state,last_changed\nz101,68.1,2026-12-26T05:00:00.000Z\n"
        "z101,unavailable,2026-12-26T05:10:00.000Z\nz101,68.4,2026-12-26T05:20:00.000Z\n",
        [("z101", "05:00", 68.1), ("z101", "05:20", 68.4)],
    ),
    # A utility's Green Button file: the account above, the day and the clock apart.
    "Main meter.csv": (
        "Name,A CUSTOMER\nService,Electric\n\nTYPE,DATE,START TIME,END TIME,USAGE,UNITS,COST\n"
        "Electric usage,2026-12-26,00:00,00:14,1.25,kWh,$0.31\n"
        "Electric usage,2026-12-26,00:15,00:29,1.10,kWh,$0.28\n",
        [("MTR-1", "05:00", 1.25), ("MTR-1", "05:15", 1.10)],
    ),
}


@pytest.mark.parametrize("name", EXPORTS)
def test_an_export_as_a_building_system_writes_it(tmp_path, name):
    from types import SimpleNamespace

    text, expected = EXPORTS[name]
    points = [
        SimpleNamespace(uuid=u, local=n, label=t, unit=x)
        for u, n, t, x in (
            ("AHU1.SAT", "AHU1_SAT", "AHU 1 supply air temperature", "°F"),
            ("z101", "Zone101_Temp", "Zone 101 Temp", "°F"),
            ("MTR-1", "MTR1", "Main meter", "kWh"),
            ("fan1", "AHU1_SFS", "AHU 1 supply fan status", ""),
        )
    ]
    (tmp_path / name).write_text(text, encoding="utf-8")
    names = rf.Names.of(points)
    export = rf.Export(tmp_path / name, names, lambda p: p.unit, "America/New_York").understand()
    got = [(p.uuid, f"{at:%H:%M}", value) for p, at, value in export.readings()]
    assert got == expected and export.settled


def test_the_short_name_of_a_zone_says_which_of_two_hours_is_meant():
    clock = rf.Clock("America/New_York", rf.MONTH_FIRST)
    assert clock.utc("11/01/2026 01:30:00 AM EST").hour == 6
    assert clock.utc("11/01/2026 01:30:00 AM EDT").hour == 5
    assert clock.utc("12/26/2026 01:30:00 AM PST") is None  # another zone's clock is not ours
    assert clock.utc("Saturday, December 26, 2026 1:30 AM").hour == 6


def test_the_names_that_were_not_placed_are_written_to_fill_in(tmp_path):
    from types import SimpleNamespace

    names = rf.Names.of([SimpleNamespace(uuid="z1", local="z1", label="Zone 1 Temp")])
    (tmp_path / "bms.csv").write_text("Time,Trend 17,Zone 1 Tmp\n2026-12-26 00:00,1,2\n", "utf-8")
    with pytest.raises(rf.NotUnderstood) as wrong:
        rf.Export(tmp_path / "bms.csv", names, lambda p: "", "UTC").understand()
    sheet = tmp_path / "names.csv"
    assert rf.list_to_fill_in(sheet, wrong.value.unplaced, names) == 2
    said = sheet.read_text("utf-8-sig")
    assert "Zone 1 Tmp,,Zone 1 Temp" in said
    assert rf.names_in(sheet) == {}  # nothing is filled in yet
    sheet.write_text(said.replace("Trend 17,,", "Trend 17,z1,"), "utf-8")
    assert rf.names_in(sheet) == {"Trend 17": "z1"}
