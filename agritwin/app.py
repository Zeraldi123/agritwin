"""AgriTwin UI lokal. Jalankan: streamlit run app.py"""
import datetime as dt, pathlib
import numpy as np, pandas as pd, streamlit as st, plotly.graph_objects as go
import agritwin_core as core, collector

BASE = pathlib.Path(__file__).parent
st.set_page_config(page_title="AgriTwin", page_icon="🌶️", layout="wide")

@st.cache_resource
def get_art(): return core.load_artifact(str(BASE / "agritwin_best.joblib"))
@st.cache_resource
def get_db(): return collector.connect(str(BASE / collector.DB_PATH))

art, db = get_art(), get_db()
ICON = {"ok": "🟢", "low": "🟠", "high": "🟠", "critical_low": "🔴", "critical_high": "🔴", "na": "⚪"}
TXT = {"ok": "Normal", "low": "Kurang", "high": "Berlebih", "critical_low": "Kritis (rendah)", "critical_high": "Kritis (tinggi)", "na": "Tidak ada data"}

# ---------------- Sidebar ----------------
st.sidebar.title("🌶️ AgriTwin")
demo = st.sidebar.toggle("Mode demo (data simulasi)", value=False)
if demo:
    sc = st.sidebar.selectbox("Skenario demo", list(core.DEMO_SCENARIOS))
    day_demo = st.sidebar.slider("Hari ke-", 10, 119, 45)
    st.sidebar.warning("DATA SIMULASI — bukan dari sensor.")
else:
    saved = collector.get_meta(db, "plant_date", dt.date.today().isoformat())
    pdate = st.sidebar.date_input("Tanggal tanam (transplant)", dt.date.fromisoformat(saved))
    if str(pdate) != saved: collector.set_meta(db, "plant_date", pdate.isoformat())
    with st.sidebar.expander("Reset siklus / hapus data"):
        sure = st.checkbox("Saya yakin ingin menghapus semua data sensor")
        if st.button("Hapus data sensor", disabled=not sure):
            db.execute("DELETE FROM readings"); db.commit(); st.success("Data sensor dihapus")
    es = collector.get_meta(db, "esp_status", "belum ada")
    st.sidebar.caption(f"Status ESP32 (MQTT): **{es}**")

def get_history():
    if demo:
        rng = np.random.default_rng(sum(map(ord, sc)))
        full = core.simulate_cycle(*core.DEMO_SCENARIOS[sc], noise=1.0, rng=rng)
        return full.iloc[:day_demo + 1].copy(), day_demo + 1
    return collector.daily_history(db, pdate)

def latest_reading():
    if demo:
        h = get_history()[0]; r = h.iloc[-1]
        return {v: float(r[v]) for v in core.VARS}, "simulasi", 0
    r = db.execute("SELECT ts,temp,rh,lux,soil FROM readings ORDER BY rowid DESC LIMIT 1").fetchone()
    if not r: return None, None, None
    age = (dt.datetime.now() - dt.datetime.fromisoformat(r[0])).total_seconds()
    return dict(zip(core.VARS, r[1:])), r[0], age

STALE_S = 30   # data dianggap terputus jika lebih lama dari ini (ESP32 mengirim tiap 10 detik)

def fmt_age(sec):
    sec = int(sec)
    if sec < 60: return f"{sec} detik"
    if sec < 3600: return f"{sec // 60} menit"
    return f"{sec // 3600} jam {(sec % 3600) // 60} menit"

@st.fragment(run_every=5)
def connection_banner():
    """Peringatan di atas semua tab jika data dari ESP32 berhenti masuk."""
    if demo: return
    rd, ts, age = latest_reading()
    esp = collector.get_meta(db, "esp_status", "")
    if esp == "offline" or (age is not None and age > STALE_S):
        since = f"sejak {ts} ({fmt_age(age)} lalu)" if age is not None else "(belum pernah ada data)"
        st.error(f"⚠️ **DATA TERPUTUS** — tidak ada data baru dari ESP32 {since}. "
                 "Cek daya ESP32, WiFi, Mosquitto, dan collector.py. Angka di bawah adalah data terakhir, bukan kondisi saat ini.")
connection_banner()

tab1, tab2, tab3, tab4 = st.tabs(["📡 Monitoring", "📊 Prediksi vs Optimal", "🧊 Proyeksi 3D", "📝 Catatan & Data"])

# ---------------- Tab 1 ----------------
with tab1:
    @st.fragment(run_every=5)
    def live():
        rd, ts, age = latest_reading()
        if rd is None: st.info("Belum ada data. Nyalakan collector + ESP32 (atau aktifkan Mode demo)."); return
        if demo: st.caption("Menampilkan hari terakhir data simulasi.")
        else: st.caption(f"Data terakhir: {ts} ({fmt_age(age)} lalu)")
        stt = core.status(rd, daytime=demo or 6 <= dt.datetime.now().hour <= 17); cols = st.columns(4)
        for col, v in zip(cols, core.VARS):
            s, x = stt[v]; lo, ol, oh, hi = core.CONFIG[v]
            col.metric(core.LABEL[v], ("- (malam)" if v == "lux" and s == "na" else "-") if x is None else f"{x:,.1f}", f"{ICON[s]} {TXT[s]}", delta_color="off")
            col.caption(f"Optimal: {ol:,.0f}–{oh:,.0f}")
        issues = [core.ADVICE[(v, 'low' if 'low' in s else 'high')] for v, (s, x) in stt.items() if s not in ("ok", "na")]
        for i in issues: st.warning(i)
        if not issues and any(s != "na" for s, _ in stt.values()): st.success("Semua parameter dalam rentang optimal.")
        if not demo:
            df = pd.read_sql_query("SELECT ts,temp,rh,lux,soil FROM readings WHERE ts>=? ORDER BY ts",
                                   db, params=((dt.datetime.now() - dt.timedelta(hours=24)).isoformat(timespec="seconds"),))
            if len(df) > 1:
                df["ts"] = pd.to_datetime(df["ts"]); df = df.set_index("ts")
                g1, g2 = st.columns(2)
                g1.line_chart(df[["temp", "rh", "soil"]], height=260); g2.line_chart(df[["lux"]], height=260)
                st.caption("Grafik 24 jam terakhir (kiri: suhu, RH, tanah; kanan: lux).")
        else:
            h = get_history()[0].set_index("day")
            g1, g2 = st.columns(2); g1.line_chart(h[["temp", "rh", "soil"]], height=260); g2.line_chart(h[["lux"]], height=260)
    live()

# ---------------- Tab 2 & 3 ----------------
hist, n_real = get_history()
ready = hist is not None and len(hist) >= 1
with tab2:
    st.warning("Model dilatih dari data **sintetis** dengan rentang optimal yang masih **asumsi**. Angka di sini = indikasi pipeline, bukan klaim agronomis.")
    if not ready: st.info("Belum ada riwayat harian. Pastikan tanggal tanam benar dan data sensor sudah masuk.")
    else:
        proj = core.project(hist, art); st.session_state["proj"] = proj
        if not demo and n_real < len(hist): st.caption(f"{n_real} dari {len(hist)} hari punya data; hari kosong diisi interpolasi.")
        if len(hist) < 7: st.caption("⚠️ Riwayat < 7 hari: proyeksi masih sangat kasar.")
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Hari ke-", f"{proj['day_now'] + 1} / {core.CYCLE_DAYS}")
        c2.metric("Hasil jika tanpa tindakan", f"{proj['no_action']['yield_g']:.0f} g")
        c3.metric("Hasil jika optimal", f"{proj['optimal']['yield_g']:.0f} g")
        c4.metric("Potensi hilang (gap)", f"{proj['yield_gap_g']:.0f} g", delta=f"{-100*proj['yield_gap_g']/max(proj['optimal']['yield_g'],1):.0f}%", delta_color="inverse")
        left, right = st.columns(2)
        with left:
            st.subheader("Parameter penyebab gap terbesar")
            ct = pd.Series(proj["contrib"]).rename(index=core.LABEL).sort_values()
            f = go.Figure(go.Bar(x=ct.values, y=ct.index, orientation="h")); f.update_layout(height=300, xaxis_title="Tambahan hasil jika parameter ini dioptimalkan (g)", margin=dict(l=0, r=0, t=10, b=0))
            st.plotly_chart(f, width="stretch")
            top = max(proj["contrib"], key=proj["contrib"].get)
            if proj["contrib"][top] > 1:
                rd, _, _ = latest_reading(); s = core.status(rd, daytime=demo or 6 <= dt.datetime.now().hour <= 17)[top][0] if rd else "ok"
                if s not in ("ok", "na"): st.info(core.ADVICE[(top, 'low' if 'low' in s else 'high')])
        with right:
            st.subheader("Indeks pertumbuhan harian")
            gi = pd.DataFrame({"Tanpa tindakan": proj["no_action"]["gi"], "Optimal": proj["optimal"]["gi"]})
            st.line_chart(gi, height=300); st.caption(f"Garis berpisah setelah hari ke-{proj['day_now'] + 1} (mulai proyeksi).")
with tab3:
    if not ready or "proj" not in st.session_state: st.info("Belum ada data untuk diproyeksikan.")
    else:
        proj = st.session_state["proj"]
        dv = st.slider("Hari yang ditampilkan", 0, core.CYCLE_DAYS - 1, core.CYCLE_DAYS - 1)
        st.plotly_chart(core.projection_figure(proj, dv), width="stretch")
        st.caption(f"Hari ke-{dv + 1}. " + ("Bagian ini sudah proyeksi (belum terjadi)." if dv > proj["day_now"] else "Bagian ini berdasarkan data yang sudah terjadi.")
                   + " Bentuk 3D adalah model prosedural dari indeks pertumbuhan, skala diselaraskan dengan prediksi ML.")

# ---------------- Tab 4 ----------------
with tab4:
    if demo:
        st.info("Tab ini hanya untuk data nyata. Matikan Mode demo.")
    else:
        st.subheader("Catat pengukuran manual")
        st.caption("Tinggi tanaman & hasil panen aktual dipakai nanti untuk melatih ulang model dengan data nyata (bukan sintetis).")
        c1, c2, c3 = st.columns([2, 1, 3])
        kind = c1.selectbox("Jenis", list(collector.OBS_KINDS), format_func=lambda k: collector.OBS_KINDS[k])
        val = c2.number_input("Nilai", min_value=0.0, value=0.0, step=1.0, disabled=(kind == "note"))
        note = c3.text_input("Keterangan (opsional)")
        if st.button("Simpan catatan"):
            collector.add_observation(db, kind, None if kind == "note" else float(val), note); st.success("Tersimpan")
        obs = pd.read_sql_query("SELECT ts,kind,value,note FROM observations ORDER BY ts DESC LIMIT 100", db)
        if len(obs): st.dataframe(obs, width="stretch", hide_index=True)
        st.subheader("Ekspor data untuk training")
        raw = pd.read_sql_query("SELECT * FROM readings ORDER BY ts", db)
        d1, d2 = st.columns(2)
        d1.download_button("Unduh data mentah (CSV)", raw.to_csv(index=False), "readings_mentah.csv", "text/csv", disabled=raw.empty)
        if ready and not demo:
            d2.download_button("Unduh data harian (CSV)", hist.to_csv(index=False), "data_harian.csv", "text/csv")
        st.caption(f"Jumlah baris mentah: {len(raw):,}")
