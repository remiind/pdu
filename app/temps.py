"""Temperatur: Papouch-TME-Thermometer (Ethernet) über ihre XML-Datei `fresh.xml` auslesen.

TME liefert (Handbuch v2.x):
  <root><sns id="1" type="4" status="0" hi="0" lo="0" unit="0" val="237" min="-50" max="1000" location="…"/>
        <status location="…" mac="00204AA7EABC"/></root>
  val/min/max = Wert × 10 in der eingestellten Einheit (unit 0 = °C, 1 = °F), status 0 = gültig,
  1 = wartet auf erste Messung, 4 = Fühler-/Kabelfehler; hi/lo = 1 → obere/untere Grenze überschritten.
Ältere Firmware heißt die Datei `tme.xml`. Die App rechnet alles in °C um.
"""
import json
import os
import threading
import time
import xml.etree.ElementTree as ET

import requests

HIST_STEP = 60             # ein Verlaufspunkt pro Minute
HIST_DAYS = 7              # so lange wird der Verlauf aufbewahrt
SAVE_EVERY = 300           # Verlauf alle 5 min auf die Platte
MAX_XML = 64 * 1024
STATUS_TEXT = {1: "Wartet auf erste Messung", 4: "Fühler- oder Kabelfehler"}


class TmeError(Exception):
    pass


def _num(v, div=10.0):
    """„237“ (× 10, Handbuch) oder „23.7“ (Dezimalzahl, neuere Firmware) → 23.7; leer → None."""
    s = str(v).strip().replace(",", ".") if v is not None else ""
    if not s:
        return None
    try:
        return float(s) if "." in s else int(s) / div
    except ValueError:
        return None


def _limit(a, *names, div=10.0):
    """Erster gesetzter Grenzwert; ±999,9 / 9999 sind Platzhalter der TME für „nicht gesetzt“."""
    for n in names:
        v = _num(a.get(n), div)
        if v is not None and abs(v) < 999:
            return v
    return None


def to_c(v, unit):
    if v is None:
        return None
    return round((v - 32) * 5 / 9, 1) if unit == 1 else round(v, 1)


def _local(tag):
    return tag.rsplit("}", 1)[-1].lower() if isinstance(tag, str) else ""


def _preview(text):
    s = text.decode("utf-8", "replace") if isinstance(text, bytes) else str(text)
    s = " ".join(s.split())
    return s[:160] + ("…" if len(s) > 160 else "")


def parse_xml(text):
    """fresh.xml → dict (Werte in °C). Namensräume (neuere Firmware: xmlns="http://www.papouch.com/…") werden ignoriert."""
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        raise TmeError(f"Antwort ist kein XML: {_preview(text)}") from None
    els = list(root.iter())
    sns = next((e for e in els if _local(e.tag) == "sns"), None)
    if sns is None:   # Fallback: erstes Element mit einem Messwert-Attribut
        sns = next((e for e in els if "val" in {k.lower() for k in e.attrib}), None)
    if sns is None:
        raise TmeError(f"Kein Messwert im XML gefunden: {_preview(text)}")
    st = next((e for e in els if _local(e.tag) == "status"), None)
    a = {k.rsplit("}", 1)[-1].lower(): v for k, v in sns.attrib.items()}
    unit = int(a.get("unit", "0") or 0)
    status = int(a.get("status", "0") or 0)
    dec = "." in str(a.get("val", "")) or "," in str(a.get("val", ""))   # Dezimalformat → Grenzen auch nicht × 10
    div = 1.0 if dec else 10.0
    val = _num(a.get("val"), div)
    ok = status == 0 and val is not None and abs(val) < 999
    temp = to_c(val, unit) if ok else None
    lo_lim = to_c(_limit(a, "w-min", "min", "lo-limit", "limit-lo", div=div), unit)
    hi_lim = to_c(_limit(a, "w-max", "max", "hi-limit", "limit-hi", div=div), unit)
    # hi/lo meldet die TME selbst; fehlen die Attribute, aus Wert und Grenzen bestimmen
    hi = a["hi"] == "1" if "hi" in a else (temp is not None and hi_lim is not None and temp > hi_lim)
    lo = a["lo"] == "1" if "lo" in a else (temp is not None and lo_lim is not None and temp <= lo_lim)
    return {
        "status": status,
        "valid": ok,
        "statusText": None if ok else STATUS_TEXT.get(status, f"Status {status}"),
        "temp": temp,
        "unit": "°F" if unit == 1 else "°C",
        "min": lo_lim,
        "max": hi_lim,
        "hi": hi,
        "lo": lo,
        "attrs": a,                    # Rohattribute (Diagnose)
        "location": ((st.get("location") if st is not None else None) or a.get("location") or "").strip(),
        "mac": (st.get("mac") if st is not None else None) or "",
    }


class TmeClient:
    def __init__(self, key, name, group, host, user="", password="", timeout=4.0):
        self.key, self.name, self.group, self.host = key, name, group, host
        self.base = (host if host.startswith(("http://", "https://")) else f"http://{host}").rstrip("/")
        self.auth = (user, password) if user else None
        self.timeout = timeout
        self.path = "/fresh.xml"
        self.last = None          # letzter gültiger Abruf (dict)
        self.last_error = None
        self.err_t = 0.0
        self.hist = []            # [[ts, °C|None], …] je Minute
        self.lock = threading.Lock()
        self.http = requests.Session()

    def _get(self, path):
        try:
            r = self.http.get(self.base + path, timeout=self.timeout, auth=self.auth, stream=True)
            body = r.raw.read(MAX_XML + 1, decode_content=True)
            r.close()
        except requests.RequestException as e:
            raise TmeError(f"nicht erreichbar ({type(e).__name__})") from None
        if r.status_code == 401:
            raise TmeError("Anmeldung verlangt (401) – TEMP_USER/TEMP_PASSWORD in der .env setzen")
        return r.status_code, body

    def read(self):
        code, body = self._get(self.path)
        if code == 404 and self.path == "/fresh.xml":     # ältere Firmware
            code2, body2 = self._get("/tme.xml")
            if code2 == 200:
                self.path, code, body = "/tme.xml", code2, body2
        if code != 200:
            raise TmeError(f"HTTP {code} auf {self.path}")
        if len(body) > MAX_XML:
            raise TmeError("Antwort zu groß")
        d = parse_xml(body)
        d["ts"] = time.time()
        with self.lock:
            self.last = d
            self.last_error = None
            self.err_t = 0.0
        return d

    def poll(self):
        try:
            return self.read()
        except Exception as e:  # noqa: BLE001
            with self.lock:
                self.last_error = str(e)
                self.err_t = time.time()
            return None

    # ---------- Verlauf ----------
    def sample(self, now):
        """Einen Minutenpunkt anhängen (None = keine gültige Messung → Lücke)."""
        t = int(now // HIST_STEP * HIST_STEP)
        with self.lock:
            d = self.last
            fresh = d and not self.last_error and now - d["ts"] < 3 * HIST_STEP
            v = d["temp"] if fresh else None
            if self.hist and self.hist[-1][0] == t:
                self.hist[-1][1] = v
            else:
                self.hist.append([t, v])
            cut = now - HIST_DAYS * 86400
            while self.hist and self.hist[0][0] < cut:
                self.hist.pop(0)

    def history(self, hours):
        cut = time.time() - hours * 3600
        with self.lock:
            return [p for p in self.hist if p[0] >= cut]

    def stats(self, hours=24):
        vals = [v for _, v in self.history(hours) if v is not None]
        if not vals:
            return None
        return {"min": min(vals), "max": max(vals), "avg": round(sum(vals) / len(vals), 1)}

    def state(self):
        with self.lock:
            d = dict(self.last) if self.last else None
            err = self.last_error
        out = {"key": self.key, "name": self.name, "group": self.group, "host": self.host.replace("http://", "")}
        if d:
            out.update(d)
            out["age"] = round(time.time() - d["ts"], 1)
        out["ok"] = bool(d) and not err
        out["error"] = err
        out["day"] = self.stats(24)
        return out


def bucket(points, step):
    """Punkte auf `step` Sekunden zusammenfassen (Mittelwert; nur Lücken bleiben None)."""
    if step <= HIST_STEP:
        return points
    out, cur, vals = [], None, []
    for t, v in points + [[None, None]]:
        b = None if t is None else t // step * step
        if b != cur and cur is not None:
            out.append([cur, round(sum(vals) / len(vals), 1) if vals else None])
            vals = []
        cur = b
        if v is not None:
            vals.append(v)
    return out


def init_temps(app, data_dir, conf, background=True):
    """Routen + Hintergrund-Abruf für die Thermometer (conf = parse_list(TEMP_LIST))."""
    user = os.environ.get("TEMP_USER", "")
    password = os.environ.get("TEMP_PASSWORD", "")
    every = max(2.0, float(os.environ.get("TEMP_REFRESH", "10")))
    hist_dir = os.path.join(data_dir, "temps")
    os.makedirs(hist_dir, exist_ok=True)
    sensors = {c["key"]: TmeClient(c["key"], c["name"], c.get("group", ""), c["host"], user, password) for c in conf}
    app.temps = sensors

    def read_file(fn):
        try:
            with open(os.path.join(hist_dir, fn), encoding="utf-8") as fh:
                return json.load(fh)
        except (OSError, ValueError):
            return None

    def load(s):
        raw = read_file(s.key + ".json")
        if not raw or raw.get("host") != s.host:      # umbenannt? Verlauf über die Adresse übernehmen
            for fn in sorted(os.listdir(hist_dir)):
                other = fn[:-5]
                if fn.endswith(".json") and other not in sensors:
                    r2 = read_file(fn)
                    if r2 and r2.get("host") == s.host:
                        raw = r2
                        os.replace(os.path.join(hist_dir, fn), os.path.join(hist_dir, s.key + ".json"))
                        break
        if raw and raw.get("host") == s.host:          # anderer Fühler unter gleichem Namen → nicht übernehmen
            try:
                s.hist = [[int(t), v] for t, v in raw.get("points", []) if isinstance(t, (int, float))]
            except (TypeError, ValueError, AttributeError):
                s.hist = []

    def save(s):
        try:
            tmp = os.path.join(hist_dir, s.key + ".tmp")
            with s.lock:
                data = {"host": s.host, "points": list(s.hist)}
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh, separators=(",", ":"))
            os.replace(tmp, os.path.join(hist_dir, s.key + ".json"))
        except OSError:
            pass

    for s in sensors.values():
        load(s)

    def loop():
        last_sample, last_save = 0, time.time()
        while True:
            now = time.time()
            for s in sensors.values():
                if s.last_error and now - s.err_t < 30:   # nicht erreichbar → 30 s Pause
                    continue
                s.poll()
            now = time.time()
            if int(now // HIST_STEP) != last_sample:
                last_sample = int(now // HIST_STEP)
                for s in sensors.values():
                    s.sample(now)
            if now - last_save >= SAVE_EVERY:
                last_save = now
                for s in sensors.values():
                    save(s)
            time.sleep(every)

    if background and sensors:
        threading.Thread(target=loop, name="temp-refresher", daemon=True).start()
    app.temp_save = lambda: [save(s) for s in sensors.values()]

    from flask import abort, jsonify, request

    @app.get("/api/temps")
    def temps_list():
        out = []
        for s in sensors.values():
            if not background or (s.last is None and s.last_error is None):   # noch nie gelesen → jetzt
                s.poll()
            out.append(s.state())
        return jsonify(sensors=out, refresh=every)

    @app.get("/api/temps/history")
    def temps_history():
        try:
            hours = min(HIST_DAYS * 24, max(1, float(request.args.get("hours", "24"))))
        except ValueError:
            abort(400, "hours ungültig")
        step = HIST_STEP if hours <= 24 else 5 * HIST_STEP       # 7 Tage: 5-Minuten-Mittel (weniger Daten)
        return jsonify(hours=hours, step=step, series={k: bucket(s.history(hours), step) for k, s in sensors.items()})

    return sensors
