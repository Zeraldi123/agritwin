from streamlit.testing.v1 import AppTest
at = AppTest.from_file("app.py", default_timeout=120).run()
assert not at.exception, at.exception
print([(m.label, m.value) for m in at.metric]); print("LIVE UI OK", [w.value for w in at.warning][:3])
