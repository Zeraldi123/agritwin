# AgriTwin — sistem lokal (ESP32 → MQTT → laptop → Streamlit) — revisi

## File
| File | Status |
|---|---|
| `esp32_agritwin/esp32_agritwin.ino` | DIREVISI (buzzer aktif/pasif, mode kalibrasi soil, scan I2C, auto-range lux) |
| `collector.py` | DIREVISI (env MQTT_HOST, tabel catatan, perintah `export`, auto-reconnect) |
| `app.py` | DIREVISI (tab 4 Catatan & Data, hapus data pakai konfirmasi) |
| `train_model.py` | BARU (training ulang, bisa memakai siklus nyata) |
| `requirements.txt`, `README.md` | DIREVISI |
| `agritwin_core.py`, `simulate_esp.py`, `test_live.py`, `mosquitto.conf`, `agritwin_best.joblib` | TIDAK BERUBAH |

## Urutan menjalankan
1. `pip install -r requirements.txt` (versi scikit-learn harus sama dengan saat membuat joblib).
2. Install Mosquitto, jalankan `mosquitto -c mosquitto.conf -v`. Windows: izinkan port **1883** di firewall.
3. Cek IP laptop (`ipconfig`), isi `MQTT_HOST`, `WIFI_SSID`, `WIFI_PASS` di `.ino`. ESP32 hanya WiFi 2.4 GHz, satu jaringan dengan laptop.
4. **Kalibrasi soil**: set `CALIBRATION_MODE 1`, upload, buka Serial Monitor 115200.
   Sensor di udara kering → catat `soil_raw` = `SOIL_ADC_DRY`; sensor di tanah jenuh air → catat = `SOIL_ADC_WET`.
   Isi keduanya, set `CALIBRATION_MODE 0`, upload ulang.
5. Buzzer pasif? Set `BUZZER_ACTIVE 0`.
6. Terminal 1: `python collector.py` · Terminal 2: `streamlit run app.py`.
7. Di sidebar UI isi **tanggal tanam**. Tanpa hardware: `python simulate_esp.py` atau **Mode demo**.
   Jika collector di laptop lain: `set MQTT_HOST=IP` (Windows) / `export MQTT_HOST=IP` sebelum menjalankan.

## Mengumpulkan data nyata & training ulang
1. Selama siklus, catat tinggi tanaman dan hasil panen di tab **Catatan & Data**.
2. Setelah panen: `python collector.py export` → `data_harian.csv`, `catatan.csv`.
3. `python train_model.py --real data_harian.csv:HASIL_GRAM_AKTUAL` → `agritwin_best_new.joblib`.
4. Cadangkan joblib lama, ganti nama file baru menjadi `agritwin_best.joblib`.
Satu siklus nyata belum cukup untuk klaim akurasi; kumpulkan beberapa siklus.

## Peringatan
- Semua `CONFIG`/rentang optimal/`YMAX_G`/`PHASE_W` = **asumsi**, belum terverifikasi sumber. Model default dilatih dari data sintetis.
- Kode `.ino` BELUM dikompilasi/diuji di hardware. `LUX_AUTORANGE` (setMTreg) khususnya perlu dicek: bandingkan dengan lux meter lain; matikan dengan `LUX_AUTORANGE 0` jika aneh.
- Lux hanya dinilai pukul 06.00–17.59.
- Alert: collector mengirim `agritwin/alert` bila parameter **kritis**, maksimal sekali per 5 menit per parameter; ESP32 membunyikan buzzer 3x dan menampilkan pesan di OLED.
- Mosquitto tanpa autentikasi: hanya untuk jaringan lokal tepercaya.
