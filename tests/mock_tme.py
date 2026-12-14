"""Simuliertes Papouch-TME-Thermometer (fresh.xml wie im Handbuch v2.x).

CLI: python tests/mock_tme.py 9201 23.7 [Name]   → http://127.0.0.1:9201/fresh.xml
"""
import math
import sys
import time

from flask import Flask, Response


def make_tme(temp=23.7, name="Labor Rack", mac="00204AA7EABC", lo=-5.0, hi=35.0, old=False):
    app = Flask(__name__)
    app.state = {"temp": temp, "status": 0, "unit": 0, "wave": False}
    st = app.state

    def xml():
        t = st["temp"]
        if st["wave"]:
            t += 1.5 * math.sin(time.time() / 600)
        v = round(t * 10) if st["unit"] == 0 else round((t * 9 / 5 + 32) * 10)
        mn, mx = (lo, hi) if st["unit"] == 0 else (lo * 9 / 5 + 32, hi * 9 / 5 + 32)
        body = (f'<?xml version="1.0" encoding="iso-8859-1"?>\n<root>\n'
                f'<sns id="1" type="4" location="{name}" status="{st["status"]}" hi="{int(t > hi)}" lo="{int(t <= lo)}" '
                f'unit="{st["unit"]}" val="{v if st["status"] == 0 else 9999}" min="{round(mn * 10)}" max="{round(mx * 10)}" />\n'
                f'<status location="{name}" mac="{mac}" />\n</root>\n')
        return Response(body.encode("iso-8859-1"), mimetype="text/xml")

    app.add_url_rule("/tme.xml" if old else "/fresh.xml", "xml", xml)
    return app


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 9201
    a = make_tme(float(sys.argv[2]) if len(sys.argv) > 2 else 23.7, sys.argv[3] if len(sys.argv) > 3 else "Labor Rack")
    a.state["wave"] = True
    a.run(port=port, threaded=True)
