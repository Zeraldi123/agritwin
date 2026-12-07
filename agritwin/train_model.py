"""Training ulang AgriTwin -> agritwin_best_new.joblib (format sama dengan agritwin_best.joblib).

Pakai:
  python train_model.py                                   # data sintetis saja
  python train_model.py --real data_harian.csv:420        # + 1 siklus nyata (hasil panen aktual 420 g), ulangi --real untuk siklus lain
  python train_model.py --real a.csv:420 --real b.csv:380 --real-weight 30

PENTING (jujur soal asumsi):
- Label hasil panen SINTETIS dibuat dari aturan growth_index (fungsi synthetic_yield). YMAX_G dan bobot fase
  adalah ASUMSI, bukan hasil studi agronomi. Selama belum ada siklus nyata, model hanya mempelajari aturan itu.
- File --real harus berisi kolom: day,temp,tmax,tmin,rh,lux,soil (hasil `python collector.py export` atau tombol unduh di UI)
  dan idealnya 120 hari (CYCLE_DAYS). Jika kurang, hari sisanya diperpanjang dengan nilai rata-rata 7 hari terakhir
  (sama seperti proyeksi 'tanpa tindakan'), sehingga kurang akurat dibanding siklus lengkap.
- Satu siklus nyata = satu baris data. Beberapa siklus baru cukup untuk evaluasi serius.
"""
import argparse, joblib, numpy as np, pandas as pd
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.linear_model import Ridge
from sklearn.ensemble import RandomForestRegressor, GradientBoostingRegressor
from sklearn.model_selection import KFold, cross_validate, train_test_split
from sklearn.metrics import r2_score, mean_absolute_error, mean_squared_error
import json, datetime as dt
import agritwin_core as core

YMAX_G = 900.0                                   # ASUMSI: hasil maksimum per tanaman (gram)
PHASE_W = {"veg": 0.15, "flower": 0.40, "fruit": 0.45}   # ASUMSI: pengaruh tiap fase ke hasil

def synthetic_yield(df, rng):
    """Hasil sintetis dari growth_index per fase + penalti hari terlalu panas saat berbunga (ASUMSI)."""
    y = 0.0
    for ph, (a, b) in core.PHASES.items():
        seg = df.iloc[a:b]
        y += PHASE_W[ph] * core.growth_index(seg).mean()
        if ph == "flower": y *= (1 - 0.5 * (seg["tmax"] > core.HEAT_ABORT_TMAX).mean())
    return YMAX_G * y * rng.normal(1, 0.03)

def random_cycle(rng):
    """Siklus 120 hari: tiap fase punya parameter rata-rata berbeda supaya model belajar kondisi campuran."""
    base = (rng.uniform(18, 38), rng.uniform(35, 95), rng.uniform(6_000, 90_000), rng.uniform(15, 95))
    parts = []
    for ph, (a, b) in core.PHASES.items():
        p = [x * rng.normal(1, 0.08) for x in base] if rng.random() < 0.6 else \
            (rng.uniform(18, 38), rng.uniform(35, 95), rng.uniform(6_000, 90_000), rng.uniform(15, 95))
        cyc = core.simulate_cycle(*p, noise=rng.uniform(0.5, 1.5), rng=rng)
        parts.append(cyc.iloc[a:b])
    return pd.concat(parts, ignore_index=True)

def load_real(spec):
    path, yld = spec.rsplit(":", 1)
    df = pd.read_csv(path)
    need = ["day"] + core.VARS + ["tmax", "tmin"]
    miss = [c for c in need if c not in df.columns]
    if miss: raise SystemExit(f"{path}: kolom kurang {miss}")
    df = df[need].sort_values("day").reset_index(drop=True)
    return core.extend(df) if len(df) < core.CYCLE_DAYS else df.iloc[:core.CYCLE_DAYS], float(yld)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=3000, help="jumlah siklus sintetis")
    ap.add_argument("--real", action="append", default=[], help="file.csv:hasil_gram (boleh berulang)")
    ap.add_argument("--real-weight", type=int, default=20, help="siklus nyata diulang N kali dalam data latih")
    ap.add_argument("--out", default="agritwin_best_new.joblib", help="nama file keluaran")
    ap.add_argument("--seed", type=int, default=42)
    a = ap.parse_args(); rng = np.random.default_rng(a.seed)

    X, y = [], []
    for _ in range(a.n):
        c = random_cycle(rng); X.append(core.build_features(c)); y.append(synthetic_yield(c, rng))
    X = pd.DataFrame(X); y = np.array(y)

    # Evaluasi HANYA pada data sintetis: 80% latih (+CV), 20% uji (tidak pernah dilihat saat memilih model)
    Xtr, Xte, ytr, yte = train_test_split(X, y, test_size=0.2, random_state=a.seed)
    print(f"Data sintetis: {len(Xtr)} latih / {len(Xte)} uji | siklus nyata: {len(a.real)}")

    models = {"Ridge": make_pipeline(StandardScaler(), Ridge(alpha=1.0)),
              "RandomForest": RandomForestRegressor(n_estimators=300, min_samples_leaf=3, random_state=a.seed, n_jobs=-1),
              "GradientBoosting": GradientBoostingRegressor(random_state=a.seed)}
    cv = KFold(5, shuffle=True, random_state=a.seed)
    scoring = {"r2": "r2", "mae": "neg_mean_absolute_error", "rmse": "neg_root_mean_squared_error"}
    rows, best, best_r2 = [], None, -9
    print(f"\n{'Model':18s} {'R2 (CV)':>8s} {'MAE g (CV)':>11s} {'RMSE g (CV)':>12s}")
    for name, m in models.items():
        r = cross_validate(m, Xtr, ytr, cv=cv, scoring=scoring)
        row = {"model": name, "cv_r2": r["test_r2"].mean(), "cv_mae_g": -r["test_mae"].mean(), "cv_rmse_g": -r["test_rmse"].mean()}
        rows.append(row); print(f"{name:18s} {row['cv_r2']:8.3f} {row['cv_mae_g']:11.1f} {row['cv_rmse_g']:12.1f}")
        if row["cv_r2"] > best_r2: best, best_r2 = name, row["cv_r2"]

    # metrik data uji (model terbaik dilatih di 80% latih saja)
    probe = models[best].fit(Xtr, ytr); pred = probe.predict(Xte)
    test = {"r2": float(r2_score(yte, pred)), "mae_g": float(mean_absolute_error(yte, pred)),
            "rmse_g": float(np.sqrt(mean_squared_error(yte, pred)))}

    # model akhir: dilatih ulang pada semua data sintetis + siklus nyata (jika ada)
    Xf, yf = X, y
    for spec in a.real:
        c, yl = load_real(spec); f = core.build_features(c)
        Xf = pd.concat([Xf] + [f.to_frame().T] * a.real_weight, ignore_index=True); yf = np.append(yf, [yl] * a.real_weight)
    final = models[best].fit(Xf, yf)
    metrics = {"best_model": best, "n_synthetic": int(len(X)), "n_real_cycles": len(a.real), "cv": rows, "test": test,
               "sklearn": __import__("sklearn").__version__, "date": dt.date.today().isoformat(), "seed": a.seed,
               "catatan": "Metrik dihitung pada data SINTETIS (label dari aturan asumsi), bukan data lapangan."}
    joblib.dump({"model": final, "features": list(X.columns), "config": dict(core.CONFIG),
                 "optimal": dict(core.OPTIMAL), "name": best, "metrics": metrics}, a.out)
    json.dump(metrics, open("hasil_training.json", "w"), indent=2)

    print("\n" + "=" * 52 + "\n HASIL UNTUK TABEL PENGUJIAN ML-02\n" + "=" * 52)
    print(f" Model terbaik : {best}")
    print(f" R2   (data uji) = {test['r2']:.3f}")
    print(f" MAE  (data uji) = {test['mae_g']:.1f} g")
    print(f" RMSE (data uji) = {test['rmse_g']:.1f} g")
    print(f" Rentang hasil sintetis: {yte.min():.0f}-{yte.max():.0f} g (rata-rata {yte.mean():.0f} g)")
    print(f" Kriteria R2 >= 0.80 : {'TERPENUHI' if test['r2'] >= 0.80 else 'TIDAK terpenuhi'}")
    print("=" * 52)
    for spec in a.real:
        c, yl = load_real(spec); p = float(final.predict(core.build_features(c).to_frame().T)[0])
        print(f" Siklus nyata {spec.rsplit(':',1)[0]}: aktual {yl:.0f} g, prediksi {p:.0f} g, selisih {abs(p-yl):.0f} g (model sudah melihat data ini)")
    print(f"\nTersimpan: {a.out} dan hasil_training.json")
    print("CATATAN: R2/MAE/RMSE di atas dari data SINTETIS (label = aturan asumsi), bukan akurasi di kebun.")

if __name__ == "__main__": main()
