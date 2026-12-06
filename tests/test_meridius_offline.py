"""Offline run on the 165 Meridius investors with their raw files. No real calls."""
import importlib.util
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_meridius_165_offline_replay(tmp_path):
    spec = importlib.util.spec_from_file_location("mo", os.path.join(ROOT, "scripts", "meridius_offline.py"))
    mo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mo)
    rep = mo.main(str(tmp_path))
    assert rep["status"] == "done" and rep["investors"] == 165 and rep["investors_finished"] == 165
    assert rep["errors"] == [] and rep["raw_seals_broken"] == []
    assert rep["answered_from_raw"] > 0 and rep["positions_found"] > 0
