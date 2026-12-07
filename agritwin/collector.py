"""Subscriber MQTT -> SQLite.
Jalankan : python collector.py
Ekspor   : python collector.py export      (membuat data_harian.csv + catatan.csv untuk training ulang)
Env opsional: MQTT_HOST (default localhost), MQTT_PORT (default 1883)"""
import json, os, sqlite3, sys, time, datetime as dt
import numpy as np, pandas as pd
import paho.mqtt.client as mqtt
import agritwin_core as core

DB_PATH = "agritwin.db"
MQTT_HOST = os.environ.get("MQTT_HOST", "192.168.137.1"); MQTT_PORT = int(os.environ.get("MQTT_PORT", "1883"))
T_SENSOR, T_STATUS, T_ALERT = "agritwin/sensor", "agritwin/status", "agritwin/alert"
LIMITS = {"temp": (-10, 60), "rh": (0, 100), "lux": (0, 130000), "soil": (0, 100)}
ALERT_COOLDOWN_S = 300; _last_alert = {}
OBS_KINDS = {"height_cm": "Tinggi tanaman (cm)", "yield_g": "Hasil panen (g)", "note": "Catatan"}

def connect(path=DB_PATH):
    c = sqlite3.connect(path, check_same_thread=False)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("""CREATE TABLE IF NOT EXISTS readings(ts TEXT, date TEXT, hour INTEGER, device TEXT,
                 temp REAL, rh REAL, lux REAL, soil REAL, soil_raw REAL)""")
    c.execute("CREATE INDEX IF NOT EXISTS idx_readings_date ON readings(date)")
    c.execute("CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT)")
    c.execute("CREATE TABLE IF NOT EXISTS observations(ts TEXT, date TEXT, kind TEXT, value REAL, note TEXT)")
    c.commit(); return c

def get_meta(c, k, default=None):
    r = c.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone(); return r[0] if r else default
def set_meta(c, k, v):
    c.execute("INSERT INTO meta(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, str(v))); c.commit()

def validate(p):
    out = {}
    for k, (lo, hi) in LIMITS.items():
        x = p.get(k)
        if isinstance(x, (int, float)) and not isinstance(x, bool) and not np.isnan(x) and lo <= x <= hi: out[k] = float(x)
    return out

def insert_reading(c, payload, now=None):
    now = now or dt.datetime.now(); v = validate(payload)
    if not v: return None
    c.execute("INSERT INTO readings VALUES(?,?,?,?,?,?,?,?,?)",
              (now.isoformat(timespec="seconds"), now.date().isoformat(), now.hour, str(payload.get("id", "esp32")),
               v.get("temp"), v.get("rh"), v.get("lux"), v.get("soil"), payload.get("soil_raw")))
    c.commit(); return v

def add_observation(c, kind, value=None, note="", when=None):
    when = when or dt.datetime.now()
    c.execute("INSERT INTO observations VALUES(?,?,?,?,?)",
              (when.isoformat(timespec="seconds"), when.date().isoformat(), kind, value, note)); c.commit()

def daily_history(c, plant_date, today=None):
    """Riwayat harian hari 0..hari_ini. Hari kosong diisi interpolasi. Return (df, jumlah_hari_ada_data)."""
    today = today or dt.date.today(); n = (today - plant_date).days
    if n < 0: return None, 0
    n = min(n, core.CYCLE_DAYS - 1)
    df = pd.read_sql_query("SELECT * FROM readings WHERE date>=?", c, params=(plant_date.isoformat(),))
    if df.empty: return None, 0
    df["day"] = (pd.to_datetime(df["date"]).dt.date - plant_date).map(lambda x: x.days)
    df = df[(df["day"] >= 0) & (df["day"] <= n)]
    if df.empty: return None, 0
    g = df.groupby("day")
    daily = pd.DataFrame({"temp": g["temp"].mean(), "tmax": g["temp"].max(), "tmin": g["temp"].min(),
                          "rh": g["rh"].mean(), "soil": g["soil"].mean()})
    dl = df[(df["hour"] >= 6) & (df["hour"] <= 17)].groupby("day")["lux"].mean()
    daily["lux"] = dl.reindex(daily.index).fillna(g["lux"].mean())
    n_real = int(daily.dropna(how="all").shape[0])
    daily = daily.reindex(range(n + 1)).interpolate(limit_direction="both")
    daily.insert(0, "day", range(n + 1))
    return daily.reset_index(drop=True), n_real

def export_csv(c, plant_date, out_daily="data_harian.csv", out_obs="catatan.csv"):
    """Ekspor data harian (tanpa dipotong ke hari ini + tidak diperpanjang) & catatan manual untuk training ulang."""
    hist, n_real = daily_history(c, plant_date)
    if hist is not None: hist.to_csv(out_daily, index=False)
    pd.read_sql_query("SELECT * FROM observations ORDER BY ts", c).to_csv(out_obs, index=False)
    return hist, n_real

def maybe_alert(client, c):
    r = c.execute("SELECT temp,rh,lux,soil,hour FROM readings ORDER BY rowid DESC LIMIT 1").fetchone()
    if not r: return
    st = core.status(dict(zip(core.VARS, r[:4])), daytime=6 <= r[4] <= 17)
    for v, (s, x) in st.items():
        if s.startswith("critical") and time.time() - _last_alert.get(v, 0) > ALERT_COOLDOWN_S:
            _last_alert[v] = time.time()
            direction = "low" if s.endswith("low") else "high"
            msg = core.ADVICE[(v, direction)].split(":")[0]
            client.publish(T_ALERT, json.dumps({"level": "critical", "var": v, "msg": msg}), qos=1)
            print("ALERT", v, msg)

def main():
    c = connect(); core.load_artifact("agritwin_best.joblib")
    if len(sys.argv) > 1 and sys.argv[1] == "export":
        pd_ = dt.date.fromisoformat(get_meta(c, "plant_date", dt.date.today().isoformat()))
        h, n = export_csv(c, pd_)
        print(f"Tanggal tanam {pd_} | hari berdata: {n} | data_harian.csv {'OK' if h is not None else 'KOSONG'} | catatan.csv OK"); return
    cl = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="agritwin-collector")
    cl.reconnect_delay_set(min_delay=1, max_delay=30)
    def on_connect(client, ud, flags, rc, props=None):
        print("MQTT connected:", rc); client.subscribe([(T_SENSOR, 0), (T_STATUS, 0)])   # subscribe ulang tiap (re)connect
    def on_message(client, ud, msg):
        if msg.topic == T_STATUS: set_meta(c, "esp_status", msg.payload.decode(errors="replace")); return
        try: p = json.loads(msg.payload)
        except Exception: print("payload tidak valid"); return
        if not isinstance(p, dict): print("payload bukan objek JSON"); return
        v = insert_reading(c, p)
        print(dt.datetime.now().strftime("%H:%M:%S"), p, "-> disimpan" if v else "-> DITOLAK")
        if v: maybe_alert(client, c)
    cl.on_connect, cl.on_message = on_connect, on_message
    print(f"Menghubungkan ke {MQTT_HOST}:{MQTT_PORT} ...")
    cl.connect(MQTT_HOST, MQTT_PORT, 60); cl.loop_forever(retry_first_connection=True)

if __name__ == "__main__": main()
