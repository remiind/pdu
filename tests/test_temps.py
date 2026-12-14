import time

import pytest

from app import create_app, parse_list
from app.temps import parse_xml
from tests.mock_redfish import Running
from tests.mock_tme import make_tme


@pytest.fixture(scope="module")
def tmes():
    a = Running(make_tme(23.7, "Labor Rack"))
    b = Running(make_tme(19.2, "Prestaging", mac="00204AA70001", old=True))
    yield a, b
    a.stop()
    b.stop()


@pytest.fixture()
def app(tmp_path, tmes):
    a, b = tmes
    a.app.state.update(temp=23.7, status=0, unit=0)
    conf = parse_list(f"Labor/lab-da-temp001={a.url}; Prestaging/lab-ps-temp001={b.url}; Labor/tot=http://127.0.0.1:1")
    app = create_app(str(tmp_path), pdus=[], secure_cookies=False, temps=conf)
    return app


@pytest.fixture()
def client(app):
    c = app.test_client()
    c.post("/api/auth/setup", json={"name": "daniel", "password": "geheim12345"})
    return c


def test_parse_manual_example():
    d = parse_xml('<?xml version="1.0" encoding="iso-8859-1"?><root><sns id="1" type="4" location="mySensor" status="0" hi="0" lo="0" unit="0" '
                  'val="237" min="-50" max="1000" /><status location="mySensor" mac="00204AA7EABC" /></root>')
    assert d["temp"] == 23.7 and d["min"] == -5.0 and d["max"] == 100.0 and d["valid"] and d["location"] == "mySensor"
    assert d["mac"] == "00204AA7EABC" and d["unit"] == "°C" and not d["hi"]


def test_parse_fahrenheit_and_error():
    d = parse_xml('<root><sns status="0" unit="1" val="770" min="320" max="1040" hi="0" lo="0"/></root>')
    assert d["temp"] == 25.0 and d["min"] == 0.0 and d["max"] == 40.0
    e = parse_xml('<root><sns status="4" unit="0" val="9999"/></root>')
    assert e["temp"] is None and not e["valid"] and "Fühler" in e["statusText"]


def test_requires_login(app):
    assert app.test_client().get("/api/temps").status_code == 401


def test_list(client):
    r = client.get("/api/temps").get_json()
    s = {x["key"]: x for x in r["sensors"]}
    assert list(s) == ["lab-da-temp001", "lab-ps-temp001", "tot"]
    a = s["lab-da-temp001"]
    assert a["ok"] and a["temp"] == 23.7 and a["group"] == "Labor" and a["location"] == "Labor Rack" and a["max"] == 35.0
    assert s["lab-ps-temp001"]["temp"] == 19.2          # ältere Firmware: tme.xml
    assert s["tot"]["ok"] is False and "nicht erreichbar" in s["tot"]["error"]


def test_limits_and_sensor_error(client, tmes):
    a, _ = tmes
    a.app.state["temp"] = 38.0
    x = next(s for s in client.get("/api/temps").get_json()["sensors"] if s["key"] == "lab-da-temp001")
    assert x["hi"] and x["temp"] == 38.0
    a.app.state["status"] = 4
    x = next(s for s in client.get("/api/temps").get_json()["sensors"] if s["key"] == "lab-da-temp001")
    assert x["temp"] is None and x["valid"] is False and x["statusText"]


def test_history_persisted(app, client, tmp_path):
    client.get("/api/temps")
    s = app.temps["lab-da-temp001"]
    now = time.time()
    s.sample(now - 120)
    s.sample(now)
    app.temps["tot"].sample(now)
    h = client.get("/api/temps/history?hours=1").get_json()
    assert h["series"]["lab-da-temp001"][-1][1] == 23.7 and h["series"]["tot"][-1][1] is None
    assert client.get("/api/temps").get_json()["sensors"][0]["day"]["max"] == 23.7
    app.temp_save()
    app2 = create_app(str(tmp_path), pdus=[], secure_cookies=False, temps=parse_list(f"Labor/lab-da-temp001={s.host}"))
    assert len(app2.temps["lab-da-temp001"].hist) == 2


def test_bucket_week():
    from app.temps import bucket
    pts = [[600 + i * 60, 20.0 + (i % 5)] for i in range(10)] + [[1200, None], [1260, None]]
    out = bucket(sorted(pts), 300)
    assert out[0] == [600, 22.0] and out[1] == [900, 22.0] and out[-1] == [1200, None]


def test_rename_keeps_history(app, client, tmp_path):
    s = app.temps["lab-da-temp001"]
    s.sample(time.time())
    app.temp_save()
    app2 = create_app(str(tmp_path), pdus=[], secure_cookies=False, temps=parse_list(f"Labor/Rack Temp={s.host}"))
    assert len(app2.temps["rack-temp"].hist) == 1


def test_parse_namespace_and_errors():
    d = parse_xml('<?xml version="1.0" encoding="iso-8859-1"?><root xmlns="http://www.papouch.com/xml/tme/act">'
                  '<sns id="1" type="4" status="0" unit="0" val="215" w-min="" w-max="" e-low="-550" e-hi="1250" min="0" max="300"/>'
                  '<status location="Labor" mac="00204A000001"/></root>')
    assert d["temp"] == 21.5 and d["location"] == "Labor" and d["max"] == 30.0
    from app.temps import TmeError
    with pytest.raises(TmeError, match="kein XML: <html>"):
        parse_xml("<html><body>Login<br></body></html>")
    with pytest.raises(TmeError, match="Kein Messwert"):
        parse_xml("<root><foo/></root>")


def test_parse_placeholder_and_watch_limits():
    d = parse_xml('<root xmlns="http://www.papouch.com/xml/tme/act"><sns id="1" type="1" status="0" unit="0" val="24.6" '
                  'w-min="18" w-max="27.5" e-min-val=" -999.9" e-max-val=" 999.9"/><status location="Labor" mac="x"/></root>')
    assert d["temp"] == 24.6 and d["min"] == 18.0 and d["max"] == 27.5 and not d["hi"] and not d["lo"]
    d = parse_xml('<root><sns status="0" unit="0" val="300" min="-9999" max="9999" w-max="280"/></root>')
    assert d["temp"] == 30.0 and d["min"] is None and d["max"] == 28.0 and d["hi"] is True
    d = parse_xml('<root><sns status="0" unit="0" val="215" min="-9999" max="9999" hi="0" lo="0"/></root>')
    assert d["min"] is None and d["max"] is None
