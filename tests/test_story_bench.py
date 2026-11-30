import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "bench"))
import shots as shot_tests
import story as bench

from reelsmith.styles import Styles
from tests.fakes import REPO, FakeLlm, context
from tests.test_story import HEARD, _golden, _outline

TOLD = ["Старик открыл дверь и замер на пороге.", "На столе лежала высохшая лапа."]
LIST = {
    "subjects": [
        {"key": "white", "kind": "person", "name": "Mr White", "look": "a thin man of sixty"},
        {"key": "parlour", "kind": "place", "name": "the parlour", "look": "a small lamplit room"},
        {"key": "paw", "kind": "thing", "name": "the paw", "look": "a dried monkey's paw"},
    ],
    "beats": [
        {"who": ["white", "parlour"], "scene": "He opens the door.", "audio": "rain",
         "shots": [{"share": 0.5, "text": "Mr White opens the door"},
                   {"share": 0.25, "text": "Mr White freezes"}]},
        {"who": ["paw", "parlour"], "scene": "The paw lies on the table.", "audio": "fire",
         "shots": [{"share": 1, "text": "Close-up of the paw on the table"}]},
    ],
}  # fmt: skip


def _list(**changes: object) -> bench.ShotList:
    return bench.ShotList.model_validate({**LIST, **changes})


def test_the_narration_is_cut_into_beats_a_clip_can_hold() -> None:
    narration = " ".join(b.text for b in _golden().beats)
    cut = bench.beats(narration)
    assert " ".join(cut) == narration
    assert all(bench.seconds(beat) <= bench.BEAT[1] for beat in cut)
    assert sum(bench.seconds(beat) < bench.BEAT[0] for beat in cut) <= len(cut) // 3


def test_a_sound_shot_list_has_nothing_wrong() -> None:
    assert bench.wrong(_list(), TOLD) == []


def test_what_a_shot_list_gets_wrong_is_named() -> None:
    beats = json.loads(json.dumps(LIST["beats"]))
    beats[0]["who"] = ["white"]
    beats[1]["shots"][0]["text"] = "Mr White picks up the paw"
    found = bench.wrong(_list(beats=[*beats, beats[1]]), TOLD)
    assert any("2 numbered beats and 3" in p for p in found)
    assert any("Beat 1 has 0 places" in p for p in found)
    assert any("Beat 2 shows Mr White" in p for p in found)
    beats[1]["who"] = ["ghost", "parlour"]
    beats[0]["scene"] = "Он открывает дверь."
    found = bench.wrong(_list(beats=beats), TOLD)
    assert any("ghost" in p for p in found)
    assert any("Beat 1 is not in English" in p for p in found)


def test_the_list_becomes_a_story_the_video_tests_are_made_from() -> None:
    made = bench.as_story(_outline(_golden()), _list(), TOLD)
    assert made["subjects"]["parlour"]["place"] is True
    assert made["subjects"]["paw"]["thing"] is True
    assert made["beats"][0]["shots"] == [
        [0.667, "Mr White opens the door"],
        [0.333, "Mr White freezes"],
    ]
    assert made["beats"][0]["seconds"] >= bench.BEAT[0]
    looks = json.loads((REPO / "bench" / "tests" / "looks.json").read_text(encoding="utf-8"))
    for look in looks.values():
        args = shot_tests.argparse.Namespace(
            megapixels=0.98, seed=7, turbo=True, beats=None, refs="r"
        )
        clips = shot_tests.tests(made | look, "h3-r2v", args)
        assert len(clips) == 2
        assert clips[1]["refs"] == ["out/r/paw.png", "out/r/parlour.png"]
        assert look["style"] in clips[0]["set"][-1][2]
        sheets = shot_tests.tests(made | look, "refs", args)
        assert look["thing_style"] in sheets[2]["set"][-1][2]


async def test_an_idea_becomes_a_script_and_a_checked_shot_list(tmp_path: Path) -> None:
    outline = _outline(_golden())
    count = len(bench.beats(outline.narration))
    beat = LIST["beats"][0]
    good = {**LIST, "beats": [beat] * count}
    llm = (
        FakeLlm()
        .answer("Outline", outline)
        .answer("Told", outline.model_dump(include={"narration", "stakes_line", "turn_line"}))
        .answer("Heard", HEARD)
        .answer("ShotList", {**LIST, "beats": [beat]}, good)
    )
    ctx = context(tmp_path, llm)
    asked = json.loads((REPO / "bench" / "tests" / "ideas.json").read_text(encoding="utf-8"))
    style = Styles(REPO / "styles").get(asked["ideas"][0]["style"])
    assert style.story.rules == (0, 0)
    row = await bench.one(ctx, style, asked["ideas"][0], tmp_path / "paw")
    assert row["shots_wrong"] == []
    assert row["beats"] == count
    assert "Fix these problems" in llm.calls[-1][3]
    assert "turn at the end" in llm.calls[0][2]
    assert {p.name for p in (tmp_path / "paw").iterdir()} == {
        "plan.json",
        "script.md",
        "shots.json",
    }
    assert "Слушатель понял" in bench.summary("m", [row])
