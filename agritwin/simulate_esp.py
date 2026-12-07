"""Pengganti ESP32 untuk uji tanpa hardware: python simulate_esp.py [detik_antar_pesan]"""
import json, sys, time, numpy as np, paho.mqtt.client as mqtt
every = float(sys.argv[1]) if len(sys.argv) > 1 else 2
cl = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="sim-esp"); cl.connect("localhost", 1883); cl.loop_start()
cl.subscribe("agritwin/alert"); cl.on_message = lambda c, u, m: print("ALERT diterima:", m.payload.decode())
cl.publish("agritwin/status", "online", retain=True)
while True:
    p = {"id": "sim-esp", "temp": round(np.random.normal(33, 1), 1), "rh": round(np.random.normal(55, 3), 1),
         "lux": round(np.random.uniform(20000, 50000)), "soil": round(np.random.normal(10, 1), 1), "soil_raw": 2800}
    cl.publish("agritwin/sensor", json.dumps(p)); print("kirim", p); time.sleep(every)
