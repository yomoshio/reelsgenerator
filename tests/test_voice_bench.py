import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent.parent / "bench"))
import hear
import say

PLAN = json.loads(say.PLAN.read_text(encoding="utf-8"))
VOICES = ["narrator", "teller", "trailer"]


def _tone(hz: np.ndarray) -> np.ndarray:
    phase = 2 * np.pi * np.cumsum(hz) / hear.RATE
    return (0.2 * sum(np.sin(k * phase) / k for k in range(1, 8))).astype(np.float32)


def test_stress_marks_reach_each_engine_its_own_way() -> None:
    assert say.marked("з+амок ушёл", "plus") == "з+амок ушёл"
    assert say.marked("з+амок ушёл", "acute") == "за́мок ушёл"
    assert say.marked("з+амок ушёл", "none") == "замок ушёл"


def test_every_engine_reads_every_base_voice_and_sweeps_on_one() -> None:
    for engine, setup in PLAN["engines"].items():
        made = list(say.clips(PLAN, engine, ["pick", "sweep"], VOICES))
        names = [clip["name"] for clip in made]
        assert len(names) == len(set(names))
        base = [v for v in setup["variants"] if not v.get("sweep")]
        assert sum(n.startswith("pick/") for n in names) == len(base) * len(VOICES) * 2
        assert all("-teller-" in n for n in names if n.startswith("sweep/"))


def test_only_engines_that_take_marks_read_the_line_without_them() -> None:
    plain = [c["name"] for c in say.clips(PLAN, "qwen", ["marks"], VOICES)]
    both = list(say.clips(PLAN, "f5", ["marks"], VOICES))
    assert not any(name.endswith("-nomarks") for name in plain)
    assert any(c["name"].endswith("-nomarks") and "+" not in c["text"] for c in both)
    assert any(not c["name"].endswith("-nomarks") and "+" in c["text"] for c in both)


def test_a_gliding_voice_measures_wide_and_a_level_one_flat() -> None:
    seconds = np.arange(0, 3, 1 / hear.RATE)
    glide = hear.measured(_tone(100 * 2 ** (seconds / 3)))
    level = hear.measured(_tone(np.full(len(seconds), 110.0)))
    assert 5 < glide["pitch_spread"] < 7
    assert level["pitch_spread"] < 0.5
    assert abs(level["pitch_hz"] - 110) < 5


def test_a_pause_and_the_pace_are_measured() -> None:
    tone = _tone(np.full(2 * hear.RATE, 150.0))
    sound = np.concatenate([tone, np.zeros(hear.RATE // 2, dtype=np.float32), tone])
    found = hear.measured(sound, "а" * 20)
    assert 0.4 < found["longest_pause"] < 0.6
    assert 4.5 < found["pace"] < 5.5


def test_the_page_groups_clips_by_line_and_shows_what_failed(tmp_path: Path) -> None:
    log = [
        {"name": "pick/f5-espeech-teller-hook", "text": "Что б+удет?", "seconds": 2.0},
        {"name": "marks/f5-espeech-teller-stress-nomarks", "text": "замок", "error": "boom"},
    ]
    (tmp_path / "results.jsonl").write_text("\n".join(map(json.dumps, log)), encoding="utf-8")
    found = hear.rows(tmp_path)
    assert [r["group"] for r in found] == ["marks: stress", "pick: hook"]
    assert found[0]["voice"] == "f5-espeech-teller без ударений"
    made = hear.page(found, tmp_path / "index.html")
    assert "boom" in made
    assert "Что будет?" in made
