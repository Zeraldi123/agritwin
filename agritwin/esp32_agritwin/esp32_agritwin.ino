/*
  AgriTwin ESP32 (revisi) — DHT22 + BH1750 + Soil moisture + OLED + Buzzer + LED -> MQTT (lokal)
  Pin: LED=2, DHT22=4, SDA=21, SCL=22, Buzzer=26, Soil=32 (kabel ke pin A0 modul soil)
  Library (Library Manager): DHT sensor library (Adafruit) + Adafruit Unified Sensor, BH1750 (Christopher Laws),
                             Adafruit GFX + Adafruit SSD1306, PubSubClient (Nick O'Leary), ArduinoJson (v7)
  Board: ESP32 Dev Module.
  BELUM dikompilasi/diuji di hardware oleh pembuat kode — cek saat upload pertama.

  Perubahan dari versi sebelumnya:
  - BUZZER_ACTIVE: 1 = buzzer aktif, 0 = buzzer pasif (bunyi lewat PWM/ledc)
  - CALIBRATION_MODE: 1 = hanya cetak nilai ADC soil tiap 1 detik (untuk ukur SOIL_ADC_DRY / SOIL_ADC_WET)
  - Alamat OLED (0x3C/0x3D) dan BH1750 (0x23/0x5C) dicari otomatis; hasil scan I2C dicetak di Serial
  - LUX_AUTORANGE: turunkan sensitivitas BH1750 saat terang agar tidak terpotong ~54.000 lux (belum diuji di hardware)
  - Pembacaan soil memakai rata-rata 16 sampel dengan pembuangan nilai pencilan; aman bila DRY==WET
*/
#include <WiFi.h>
#include <PubSubClient.h>
#include <ArduinoJson.h>
#include <Wire.h>
#include <DHT.h>
#include <BH1750.h>
#include <Adafruit_GFX.h>
#include <Adafruit_SSD1306.h>

// ================= KONFIGURASI =================
const char* WIFI_SSID = "di";
const char* WIFI_PASS = "Mizeraldii";
const char* MQTT_HOST = "192.168.137.1";   // IP laptop (cek: ipconfig / ifconfig)
const uint16_t MQTT_PORT = 1883;
const char* DEVICE_ID = "esp32-01";

#define PIN_LED     2
#define PIN_DHT     4
#define PIN_SDA     21
#define PIN_SCL     22
#define PIN_BUZZER  26
#define PIN_SOIL    32

#define BUZZER_ACTIVE    1      // 1 = buzzer aktif (HIGH/LOW) | 0 = buzzer pasif (nada)
#define BUZZER_FREQ_HZ   2400   // hanya dipakai jika buzzer pasif
#define CALIBRATION_MODE 0     // 1 = mode kalibrasi soil (tanpa WiFi/MQTT), lihat Serial Monitor 115200
#define LUX_AUTORANGE    1      // 1 = auto turunkan sensitivitas BH1750 saat sangat terang

// Soil moisture: 1 = baca ANALOG (kabel sensor pin A0 ke GPIO32) | 0 = baca DIGITAL D0 (hanya kering/basah, kasar)
#define SOIL_USE_ANALOG 1
int SOIL_ADC_DRY = 3200;    // PLACEHOLDER: nilai ADC di udara kering  -> UKUR (CALIBRATION_MODE 1)
int SOIL_ADC_WET = 1300;    // PLACEHOLDER: nilai ADC di tanah jenuh air -> UKUR (CALIBRATION_MODE 1)
#define SOIL_D0_DRY_LEVEL HIGH   // kebanyakan modul: D0 HIGH = kering. Balik jika terbalik.

uint8_t OLED_ADDR = 0x3C;       // otomatis dicari saat setup (0x3C lalu 0x3D)
#define SAMPLE_MS   2500UL      // DHT22 minimal 2 detik antar baca
#define PUBLISH_MS  10000UL
#define ALERT_SHOW_MS 30000UL

const char* TOPIC_SENSOR = "agritwin/sensor";
const char* TOPIC_STATUS = "agritwin/status";
const char* TOPIC_ALERT  = "agritwin/alert";
// ===============================================

#ifndef ESP_ARDUINO_VERSION_MAJOR
#define ESP_ARDUINO_VERSION_MAJOR 2
#endif
#define BUZ_CH 0

DHT dht(PIN_DHT, DHT22);
BH1750 lightMeter;
Adafruit_SSD1306 oled(128, 64, &Wire, -1);
WiFiClient wifiClient;
PubSubClient mqtt(wifiClient);

bool oledOK = false, bhOK = false, bhLowSens = false;
float lastT = NAN, lastH = NAN, lastL = NAN, lastS = NAN;
double sumT = 0, sumH = 0, sumL = 0, sumS = 0, sumRaw = 0;
int nT = 0, nH = 0, nL = 0, nS = 0;
unsigned long tSample = 0, tPublish = 0, tWifi = 0, tMqtt = 0, tLed = 0, alertUntil = 0;
String alertMsg = "";
int beepsLeft = 0; bool buzzOn = false; unsigned long nextToggle = 0;
bool ledState = false;

// ---------- Buzzer ----------
void buzzerInit() {
#if BUZZER_ACTIVE
  pinMode(PIN_BUZZER, OUTPUT); digitalWrite(PIN_BUZZER, LOW);
#else
  #if ESP_ARDUINO_VERSION_MAJOR >= 3
    ledcAttach(PIN_BUZZER, BUZZER_FREQ_HZ, 8);
  #else
    ledcSetup(BUZ_CH, BUZZER_FREQ_HZ, 8); ledcAttachPin(PIN_BUZZER, BUZ_CH);
  #endif
#endif
}
void buzzerSet(bool on) {
#if BUZZER_ACTIVE
  digitalWrite(PIN_BUZZER, on ? HIGH : LOW);
#else
  int f = on ? BUZZER_FREQ_HZ : 0;
  #if ESP_ARDUINO_VERSION_MAJOR >= 3
    ledcWriteTone(PIN_BUZZER, f);
  #else
    ledcWriteTone(BUZ_CH, f);
  #endif
#endif
}
void startBeeps(int n) { beepsLeft = n * 2; buzzOn = false; nextToggle = millis(); }
void handleBuzzer() {
  if (beepsLeft <= 0) { if (buzzOn) { buzzOn = false; } buzzerSet(false); return; }
  if (millis() >= nextToggle) { buzzOn = !buzzOn; buzzerSet(buzzOn); beepsLeft--; nextToggle = millis() + 150; }
}

// ---------- LED status ----------
void handleLed() {      // nyala terus = WiFi+MQTT OK; kedip cepat = WiFi OK, MQTT putus; kedip lambat = WiFi putus
  if (WiFi.status() == WL_CONNECTED && mqtt.connected()) { digitalWrite(PIN_LED, HIGH); return; }
  unsigned long period = (WiFi.status() == WL_CONNECTED) ? 250 : 1000;
  if (millis() - tLed >= period) { tLed = millis(); ledState = !ledState; digitalWrite(PIN_LED, ledState); }
}

// ---------- MQTT / WiFi ----------
void onMqtt(char* topic, byte* payload, unsigned int len) {
  if (String(topic) != TOPIC_ALERT) return;
  JsonDocument doc;
  if (deserializeJson(doc, payload, len)) return;
  alertMsg = String((const char*)(doc["msg"] | "Peringatan"));
  alertUntil = millis() + ALERT_SHOW_MS;
  startBeeps(3);
}

void connectWifi(bool block) {
  WiFi.mode(WIFI_STA); WiFi.begin(WIFI_SSID, WIFI_PASS);
  if (!block) return;
  unsigned long t0 = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - t0 < 15000) { delay(300); handleLed(); }
  if (WiFi.status() == WL_CONNECTED) Serial.printf("WiFi OK, IP ESP32: %s\n", WiFi.localIP().toString().c_str());
  else Serial.println("WiFi GAGAL (cek SSID/password; ESP32 hanya mendukung 2.4 GHz)");
}

void connectMqtt() {
  String cid = String("agritwin-") + DEVICE_ID;
  if (mqtt.connect(cid.c_str(), nullptr, nullptr, TOPIC_STATUS, 1, true, "offline")) {
    mqtt.publish(TOPIC_STATUS, "online", true);
    mqtt.subscribe(TOPIC_ALERT, 1);
    Serial.println("MQTT OK");
  } else Serial.printf("MQTT GAGAL rc=%d (cek IP laptop, Mosquitto jalan, firewall port 1883)\n", mqtt.state());
}

// ---------- Sensor ----------
bool i2cPresent(uint8_t addr) { Wire.beginTransmission(addr); return Wire.endTransmission() == 0; }

void scanI2C() {
  Serial.print("I2C scan:");
  int found = 0;
  for (uint8_t a = 1; a < 127; a++) if (i2cPresent(a)) { Serial.printf(" 0x%02X", a); found++; }
  Serial.println(found ? "" : " (tidak ada perangkat — cek kabel SDA/SCL)");
}

float readSoilPct(int &raw) {
#if SOIL_USE_ANALOG
  int v[16];
  for (int i = 0; i < 16; i++) { v[i] = analogRead(PIN_SOIL); delay(2); }
  for (int i = 1; i < 16; i++) { int k = v[i], j = i - 1; while (j >= 0 && v[j] > k) { v[j + 1] = v[j]; j--; } v[j + 1] = k; }
  long s = 0; for (int i = 3; i < 13; i++) s += v[i];     // buang 3 terendah & 3 tertinggi
  raw = s / 10;
  int span = SOIL_ADC_DRY - SOIL_ADC_WET;
  if (span == 0) return NAN;
  float pct = 100.0f * (SOIL_ADC_DRY - raw) / (float)span;
  return constrain(pct, 0.0f, 100.0f);
#else
  raw = digitalRead(PIN_SOIL);
  return (raw == SOIL_D0_DRY_LEVEL) ? 25.0f : 75.0f;   // sangat kasar: hanya dua tingkat
#endif
}

float readLux() {
  float l = lightMeter.readLightLevel();
  if (l < 0) return l;
#if LUX_AUTORANGE
  if (!bhLowSens && l > 40000) { lightMeter.setMTreg(32); bhLowSens = true; return -1; }       // sampel ini dilewati
  if (bhLowSens && l < 15000)  { lightMeter.setMTreg(69); bhLowSens = false; return -1; }
#endif
  return l;
}

void sampleSensors() {
  float t = dht.readTemperature(), h = dht.readHumidity();
  if (!isnan(t) && t > -40 && t < 80) { lastT = t; sumT += t; nT++; }
  if (!isnan(h) && h >= 0 && h <= 100) { lastH = h; sumH += h; nH++; }
  if (bhOK) { float l = readLux(); if (l >= 0) { lastL = l; sumL += l; nL++; } }
  int raw; float s = readSoilPct(raw);
  if (!isnan(s)) { lastS = s; sumS += s; sumRaw += raw; nS++; }
}

void resetAcc() { nT = nH = nL = nS = 0; sumT = sumH = sumL = sumS = sumRaw = 0; }

void publishAverages() {
  if (!mqtt.connected()) { resetAcc(); return; }
  JsonDocument doc; doc["id"] = DEVICE_ID;
  if (nT) doc["temp"] = round(sumT / nT * 10) / 10.0;
  if (nH) doc["rh"] = round(sumH / nH * 10) / 10.0;
  if (nL) doc["lux"] = round(sumL / nL);
  if (nS) { doc["soil"] = round(sumS / nS * 10) / 10.0; doc["soil_raw"] = round(sumRaw / nS); }
  if (doc.size() > 1) { char buf[256]; size_t n = serializeJson(doc, buf); mqtt.publish(TOPIC_SENSOR, (const uint8_t*)buf, n, false); }
  resetAcc();
}

void drawOled() {
  if (!oledOK) return;
  oled.clearDisplay(); oled.setTextSize(1); oled.setTextColor(SSD1306_WHITE);
  oled.setCursor(0, 0);  oled.printf("AgriTwin  %s", (WiFi.status() == WL_CONNECTED) ? (mqtt.connected() ? "MQTT OK" : "WiFi OK") : "No WiFi");
  oled.setCursor(0, 14); oled.printf("Suhu : %s C", isnan(lastT) ? "--" : String(lastT, 1).c_str());
  oled.setCursor(0, 24); oled.printf("RH   : %s %%", isnan(lastH) ? "--" : String(lastH, 0).c_str());
  oled.setCursor(0, 34); oled.printf("Lux  : %s", isnan(lastL) ? "--" : String((int)lastL).c_str());
  oled.setCursor(0, 44); oled.printf("Tanah: %s %%", isnan(lastS) ? "--" : String(lastS, 0).c_str());
  if (millis() < alertUntil) { oled.fillRect(0, 54, 128, 10, SSD1306_WHITE); oled.setTextColor(SSD1306_BLACK); oled.setCursor(2, 55); oled.print(alertMsg.substring(0, 20)); }
  oled.display();
}

void setup() {
  Serial.begin(115200);
  pinMode(PIN_LED, OUTPUT);
  buzzerInit();
#if SOIL_USE_ANALOG
  analogReadResolution(12); analogSetPinAttenuation(PIN_SOIL, ADC_11db);
#else
  pinMode(PIN_SOIL, INPUT);
#endif
  Wire.begin(PIN_SDA, PIN_SCL);
  scanI2C();
  dht.begin();
  bhOK = lightMeter.begin(BH1750::CONTINUOUS_HIGH_RES_MODE, 0x23);
  if (!bhOK) bhOK = lightMeter.begin(BH1750::CONTINUOUS_HIGH_RES_MODE, 0x5C);
  OLED_ADDR = i2cPresent(0x3C) ? 0x3C : (i2cPresent(0x3D) ? 0x3D : 0x3C);
  oledOK = oled.begin(SSD1306_SWITCHCAPVCC, OLED_ADDR);
  Serial.printf("BH1750: %s | OLED: %s (0x%02X)\n", bhOK ? "OK" : "GAGAL", oledOK ? "OK" : "GAGAL", OLED_ADDR);
#if CALIBRATION_MODE
  Serial.println("=== MODE KALIBRASI SOIL === udara kering -> catat nilai (SOIL_ADC_DRY); tanah jenuh air -> catat nilai (SOIL_ADC_WET)");
  return;
#endif
  mqtt.setServer(MQTT_HOST, MQTT_PORT); mqtt.setCallback(onMqtt); mqtt.setBufferSize(512);
  connectWifi(true);
  startBeeps(1);
}

void loop() {
#if CALIBRATION_MODE
  int raw; float pct = readSoilPct(raw);
  Serial.printf("soil_raw=%d  (persen dgn kalibrasi saat ini: %.0f%%)\n", raw, pct);
  delay(1000); return;
#endif
  unsigned long now = millis();
  if (WiFi.status() != WL_CONNECTED) {
    if (now - tWifi > 8000) { tWifi = now; connectWifi(false); }
  } else if (!mqtt.connected()) {
    if (now - tMqtt > 5000) { tMqtt = now; connectMqtt(); }
  } else mqtt.loop();

  if (now - tSample >= SAMPLE_MS) {
    tSample = now; sampleSensors(); drawOled();
    Serial.printf("T=%.1f RH=%.0f Lux=%.0f Soil=%.0f%%\n", lastT, lastH, lastL, lastS);
  }
  if (now - tPublish >= PUBLISH_MS) { tPublish = now; publishAverages(); }
  handleBuzzer(); handleLed();
}
