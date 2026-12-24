"""RB11-9: an AHT column in minutes was read as seconds with no warning (5.5 -> 1.79 FTE instead
of 23.21), and "mm:ss" AHT cells were refused."""

from __future__ import annotations

from app.calc.util import duration_seconds
from tests.test_api_db import ALICE, MON, client  # noqa: F401


def _save(c, rows, key="Retail|AhtUnits|Voice"):
    r = c.post("/api/uploads/timeseries", headers=ALICE, json={"kind": "voice_forecast", "scope_key": key, "rows": rows,
                                                               "mode": "replace"})
    assert r.status_code == 200, r.text
    return r.json()


def test_duration_seconds():
    assert duration_seconds("05:30") == 330 and duration_seconds("1:02:03") == 3723 and duration_seconds("330") == 330
    assert duration_seconds("12:75") is None and duration_seconds(300) == 300


def test_mmss_aht_is_read_as_seconds(client):  # noqa: F811
    out = _save(client, [{"date": MON, "volume": 100, "aht": "05:30"}])
    assert out["data_quality"]["status"] == "ok", out["data_quality"]
    from app import domain, dq
    raw = [{"date": MON, "volume": 100, "aht": "05:30"}]
    dq._handling_times(dq.spec_for("ts_voice_forecast"), raw)
    assert domain.normalize_timeseries("voice_forecast", raw)[0]["aht_sec"] == 330


def test_a_minutes_column_is_converted(client, monkeypatch):  # noqa: F811
    from app.routers import data
    stored, real = [], data.ds_put
    monkeypatch.setattr(data, "ds_put", lambda db, name, key, rows, *a: (stored.extend(rows), real(db, name, key, rows, *a)))
    out = _save(client, [{"date": MON, "volume": 100, "AHT (min)": 5.5}], key="Retail|AhtMin|Voice")
    assert not any(i["check"] == "aht_unit" for i in out["data_quality"]["issues"])
    assert [r["aht_sec"] for r in stored] == [330]


def test_aht_that_looks_like_minutes_warns_but_saves(client):  # noqa: F811
    out = _save(client, [{"date": MON, "volume": 100, "aht": 5.5}], key="Retail|AhtWarn|Voice")
    q = out["data_quality"]
    assert q["status"] == "warning" and any(i["check"] == "aht_unit" for i in q["issues"])
    assert out["rows"] == 1


def test_seconds_are_unchanged():
    from app import dq
    raw = [{"date": "2030-01-07", "volume": 100, "aht_sec": 330}]
    assert dq._handling_times(dq.spec_for("ts_voice_forecast"), raw) == [] and raw[0]["aht_sec"] == 330
    raw = [{"date": "2030-01-07", "volume": 100, "AHT (min)": "5.5"}]
    dq._handling_times(dq.spec_for("ts_voice_forecast"), raw)
    assert raw[0] == {"date": "2030-01-07", "volume": 100, "aht_sec": 330.0}


def test_hours_minutes_seconds_need_minutes_below_60():
    from app.calc.util import duration_seconds
    assert duration_seconds("1:75:00") is None and duration_seconds("1:15:00") == 4500 and duration_seconds("75:00") == 4500


def test_minutes_column_used_when_the_seconds_cell_is_blank():
    from app.dq import _handling_times, spec_for
    raw = [{"date": "2030-01-07", "volume": 10, "AHT (min)": "5", "aht_sec": ""}]
    _handling_times(spec_for("ts_voice_forecast"), raw)
    assert raw[0]["aht_sec"] == 300.0


def test_an_unreadable_minutes_cell_stays_under_its_own_name():
    from app.dq import _handling_times, spec_for
    raw = [{"date": "2030-01-07", "volume": 10, "AHT (min)": "five"}]
    _handling_times(spec_for("ts_voice_forecast"), raw)
    assert raw[0]["AHT (min)"] == "five" and "aht_sec" not in raw[0]


def test_the_shipped_samples_load():
    """B10-13: samples/forecast_example.csv had a `start` column no upload reads as a date."""
    from pathlib import Path

    from app import domain
    from app.fileparse import parse_table

    def rows(name):
        return parse_table((Path(__file__).resolve().parents[2] / "samples" / name).read_bytes(), "csv")

    volume = domain.normalize_timeseries("voice_forecast", rows("forecast_example.csv"))
    assert len(volume) == 10 and all(r["interval"] for r in volume)
    assert (volume[0]["volume"], volume[0]["aht_sec"]) == (42, 290)
    assert len(domain.normalize_demand(rows("fte_demand_interval_voice.csv"), "Voice")[0]) == 5
    assert len(domain.normalize_demand(rows("fte_demand_weekly.csv"), "Voice")[0]) == 4


def test_the_preview_reads_handling_times_as_the_save_does(client):  # noqa: F811
    """B17-V3, B18-X1: "05:30" and an "AHT (min)" column were saved as seconds, but the preview showed no AHT."""
    rows = [{"date": MON, "volume": 100, "aht": "05:30"}, {"date": "2030-01-08", "volume": 100, "AHT (min)": 5.5}]
    r = client.post("/api/uploads/timeseries/preview", headers=ALICE, json={"kind": "voice_forecast", "rows": rows})
    assert r.status_code == 200, r.text
    assert [x["aht_sec"] for x in r.json()["rows"]] == [330, 330]
    bo = client.post("/api/uploads/timeseries/preview", headers=ALICE,
                     json={"kind": "bo_forecast", "rows": [{"date": MON, "items": 10, "sut": "10:00"},
                                                           {"date": "2030-01-08", "items": 10, "SUT (min)": 5.5}]})
    assert [x["sut_sec"] for x in bo.json()["rows"]] == [600, 330]
    assert client.post("/api/uploads/timeseries/preview", headers=ALICE, json={"kind": "nope", "rows": rows}).status_code == 422


def test_an_excel_file_is_read_as_excel_shows_it(client):  # noqa: F811
    """B17-22: pages read .xlsx files through this endpoint. The browser's reader gave "&amp;", the
    formula instead of its result, a day fraction for a time and a serial for a date header."""
    import datetime as dt
    import io
    import re
    import zipfile

    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append(["Business Area", "Volume", "AHT", dt.date(2030, 1, 7)])
    ws.append(["Cards & Loans <x>", "=2+3", dt.time(0, 5, 30), "OFF"])
    buf, out = io.BytesIO(), io.BytesIO()
    wb.save(buf)
    # openpyxl stores no formula result; Excel does.
    with zipfile.ZipFile(buf) as src, zipfile.ZipFile(out, "w") as dst:
        for part in src.namelist():
            data = src.read(part)
            if part == "xl/worksheets/sheet1.xml":
                data, n = re.subn(rb"<f>2\+3</f><v\s*(/>|></v>)", b"<f>2+3</f><v>5</v>", data)
                assert n == 1, data
            dst.writestr(part, data)
    r = client.post("/api/forecast/ingest/original", headers=ALICE, files={"file": ("volume.xlsx", out.getvalue())})
    assert r.status_code == 200, r.text
    assert r.json()["rows"] == [{"Business Area": "Cards & Loans <x>", "Volume": 5, "AHT": "00:05:30", "2030-01-07 00:00:00": "OFF"}]
