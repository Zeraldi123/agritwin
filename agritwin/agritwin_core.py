"""AgriTwin core: fungsi bersama (collector, UI, notebook).
SEMUA angka CONFIG/WEIGHT dll = ASUMSI AWAL. CONFIG & OPTIMAL ditimpa dari agritwin_best.joblib saat load_artifact()."""
import numpy as np, pandas as pd, joblib
import plotly.graph_objects as go
from plotly.subplots import make_subplots

CYCLE_DAYS = 120
PHASES = {"veg": (0, 40), "flower": (40, 80), "fruit": (80, 120)}
CONFIG = {                      # (min_hidup, opt_low, opt_high, max_hidup)
    "temp": (12, 24, 29, 38), "rh": (35, 60, 80, 95),
    "lux": (5_000, 25_000, 60_000, 100_000), "soil": (15, 50, 70, 95)}
WEIGHT = {"temp": 0.35, "rh": 0.15, "lux": 0.20, "soil": 0.30}
HEAT_ABORT_TMAX = 34.0
FRUIT_G = 8.0
OPTIMAL = {k: (v[1] + v[2]) / 2 for k, v in CONFIG.items()}
VARS = ["temp", "rh", "lux", "soil"]
LABEL = {"temp": "Suhu (°C)", "rh": "Kelembapan udara (%)", "lux": "Cahaya (lux)", "soil": "Kelembapan tanah (%)"}
ADVICE = {  # saran umum berbasis rentang CONFIG, bukan hasil model
    ("temp", "high"): "Suhu terlalu tinggi: beri naungan/ventilasi, siram pagi/sore.",
    ("temp", "low"): "Suhu terlalu rendah: lindungi dari angin/dingin (mulsa, penutup).",
    ("rh", "high"): "Udara terlalu lembap: perbaiki sirkulasi, kurangi risiko jamur.",
    ("rh", "low"): "Udara terlalu kering: pertimbangkan penyiraman/kabut ringan.",
    ("lux", "high"): "Cahaya berlebih: pertimbangkan paranet.",
    ("lux", "low"): "Cahaya kurang: pindahkan/pangkas penghalang cahaya.",
    ("soil", "high"): "Tanah terlalu basah: kurangi penyiraman, cek drainase.",
    ("soil", "low"): "Tanah terlalu kering: lakukan penyiraman."}

def load_artifact(path):
    art = joblib.load(path)
    for k, v in art["config"].items(): CONFIG[k] = tuple(v)
    for k, v in art["optimal"].items(): OPTIMAL[k] = v
    return art

def trap(x, lo, ol, oh, hi):
    x = np.asarray(x, float)
    return np.minimum(np.clip((x - lo) / (ol - lo), 0, 1), np.clip((hi - x) / (hi - oh), 0, 1))

def growth_index(df):
    gi = np.ones(len(df))
    for v in VARS:
        gi *= np.maximum(trap(df[v], *CONFIG[v]), 1e-3) ** WEIGHT[v]
    return gi

def build_features(df):
    f = {}
    for ph, (a, b) in PHASES.items():
        seg = df.iloc[a:b]
        for v in VARS:
            f[f"{ph}_{v}_mean"] = seg[v].mean()
            lo, hi = CONFIG[v][1], CONFIG[v][2]
            f[f"{ph}_{v}_offfrac"] = ((seg[v] < lo) | (seg[v] > hi)).mean()
        f[f"{ph}_hotdays"] = (seg["tmax"] > HEAT_ABORT_TMAX).mean()
        f[f"{ph}_gi_mean"] = growth_index(seg).mean()
    return pd.Series(f)

def simulate_cycle(t, rh, lux, soil, noise=1.0, rng=None):
    rng = rng or np.random.default_rng()
    d = np.arange(CYCLE_DAYS); s = np.sin(2 * np.pi * d / 90)
    temp = t + 1.5 * s + rng.normal(0, 1.2 * noise, CYCLE_DAYS)
    return pd.DataFrame({
        "day": d, "temp": temp, "tmax": temp + rng.uniform(3, 6, CYCLE_DAYS),
        "tmin": temp - rng.uniform(3, 5, CYCLE_DAYS),
        "rh": np.clip(rh - 3 * s + rng.normal(0, 4 * noise, CYCLE_DAYS), 20, 100),
        "lux": np.clip(lux * (1 + 0.1 * s) * np.clip(rng.normal(1, 0.18 * noise, CYCLE_DAYS), .3, 1.3), 1000, 120000),
        "soil": np.clip(soil + rng.normal(0, 6 * noise, CYCLE_DAYS), 5, 100)})

DEMO_SCENARIOS = {"Panas & kering": (33, 55, 40_000, 35), "Kondisi ideal": (26, 70, 45_000, 60),
                  "Lembap & teduh": (25, 90, 12_000, 88)}

def extend(history, opt_vars=()):
    """Perpanjang riwayat sampai hari 119. Variabel di opt_vars -> nilai optimal; lainnya -> rata-rata 7 hari terakhir (no-action)."""
    h = history.copy(); d0 = int(h["day"].max()) + 1
    last = h.tail(7)[VARS + ["tmax", "tmin"]].mean(); rows = []
    for d in range(d0, CYCLE_DAYS):
        r = {"day": d}
        for v in VARS: r[v] = OPTIMAL[v] if v in opt_vars else last[v]
        hot = "temp" in opt_vars
        r["tmax"] = r["temp"] + 3 if hot else r["temp"] + (last["tmax"] - last["temp"])
        r["tmin"] = r["temp"] - 4 if hot else r["temp"] - (last["temp"] - last["tmin"])
        rows.append(r)
    return pd.concat([h, pd.DataFrame(rows)], ignore_index=True) if rows else h

def predict_full(full, art):
    x = build_features(full)[art["features"]].to_frame().T
    return float(art["model"].predict(x)[0])

def project(history, art):
    full_n, full_o = extend(history), extend(history, VARS)
    yn, yo = predict_full(full_n, art), predict_full(full_o, art)
    contrib = {v: predict_full(extend(history, (v,)), art) - yn for v in VARS}
    gi_now = float(growth_index(history.tail(3)).mean())
    return {"day_now": int(history["day"].max()), "gi_now": gi_now, "contrib": contrib, "yield_gap_g": yo - yn,
            "no_action": {"yield_g": yn, "gi": growth_index(full_n).tolist()},
            "optimal": {"yield_g": yo, "gi": growth_index(full_o).tolist()}}

def status(reading, daytime=True):
    """Lux hanya dinilai siang hari (daytime=True). reading: dict var->nilai. Return dict var-> (state, nilai). state: ok/low/high/critical_low/critical_high"""
    out = {}
    for v in VARS:
        x = reading.get(v)
        if v == "lux" and not daytime: out[v] = ("na", None); continue
        if x is None or (isinstance(x, float) and np.isnan(x)): out[v] = ("na", None); continue
        lo, ol, oh, hi = CONFIG[v]
        s = "ok" if ol <= x <= oh else ("low" if x < ol else "high")
        if x <= lo: s = "critical_low"
        if x >= hi: s = "critical_high"
        out[v] = (s, float(x))
    return out

# ---------- 3D prosedural ----------
def plant_state(gi, yield_g, day):
    cum = np.cumsum(gi)[:day + 1]; size = cum[-1] / CYCLE_DAYS
    health = float(np.mean(gi[max(0, day - 6):day + 1]))
    fruits = int(yield_g * min(1, max(0, (day - 60) / 60)) / FRUIT_G) if day > 60 else 0
    return {"height": 15 + 70 * size, "branches": int(3 + 8 * size), "health": health, "fruits": fruits}

def plant_traces(st, seed=1):
    r = np.random.default_rng(seed); x0 = 0
    tr = [go.Scatter3d(x=[0, 0], y=[0, 0], z=[0, st["height"]], mode="lines", line=dict(color="#5b4636", width=8), showlegend=False)]
    col = f"rgb({int(60 + 160 * (1 - st['health']))},{int(70 + 120 * st['health'])},40)"
    lx, ly, lz = [], [], []
    for i in range(st["branches"]):
        z = st["height"] * (0.25 + 0.7 * i / max(1, st["branches"] - 1)); a = i * 2.4
        L = 6 + 10 * (z / st["height"]) * (0.4 + st["health"]); ex, ey = L * np.cos(a), L * np.sin(a)
        tr.append(go.Scatter3d(x=[0, ex], y=[0, ey], z=[z, z + 2], mode="lines", line=dict(color="#6b5a3a", width=4), showlegend=False))
        n = int(4 + 8 * st["health"])
        lx += list(ex + r.normal(0, 2, n)); ly += list(ey + r.normal(0, 2, n)); lz += list(z + 2 + r.normal(0, 2, n))
    tr.append(go.Scatter3d(x=lx, y=ly, z=lz, mode="markers", showlegend=False, marker=dict(size=6, color=col, opacity=.85)))
    if st["fruits"]:
        n = min(st["fruits"], 60)
        tr.append(go.Scatter3d(x=list(r.normal(0, 8, n)), y=list(r.normal(0, 8, n)), z=list(r.uniform(.3, .8, n) * st["height"]),
                               mode="markers", marker=dict(size=5, color="crimson"), showlegend=False))
    return tr

def projection_figure(proj, day_view):
    fig = make_subplots(rows=1, cols=2, specs=[[{"type": "scene"}] * 2],
                        subplot_titles=(f"Tanpa tindakan (≈ {proj['no_action']['yield_g']:.0f} g)", f"Kondisi optimal (≈ {proj['optimal']['yield_g']:.0f} g)"))
    for c, sc in enumerate(["no_action", "optimal"], 1):
        y = proj[sc]["yield_g"] if day_view > proj["day_now"] else proj["no_action"]["yield_g"]
        for t in plant_traces(plant_state(np.array(proj[sc]["gi"]), y, day_view)): fig.add_trace(t, row=1, col=c)
    fig.update_layout(height=520, margin=dict(l=0, r=0, t=40, b=0))
    for s in ("scene", "scene2"):
        fig.update_layout(**{s: dict(zaxis=dict(range=[0, 100]), xaxis=dict(range=[-30, 30]), yaxis=dict(range=[-30, 30]), aspectmode="cube")})
    return fig
