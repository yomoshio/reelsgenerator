"""From a coarse idea to a script and a shot list with no person in between, for many ideas.

    python bench/story.py                          every idea of bench/tests/ideas.json
    python bench/story.py --only paw lift --models qwen3.5:27b gemma4:27b

For each idea the planner of the pipeline writes the plan and is checked for whether a
listener can follow it (script.md, as a job would get). The narration is cut into beats of
five to nine seconds by code, and the model writes the shot list a video model needs: the
people, places and things with their looks, and what each beat shows. Code checks the list.
What comes out, in bench/out/story/<model>/<idea>/: plan.json, script.md, shots.json in the
shape of bench/tests/paw.json (bench/shots.py turns it into video tests), and summary.md
over all ideas. Runs where the planner model answers (REELSMITH_LLM_URL)."""

import argparse
import asyncio
import json
import time
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from reelsmith import story
from reelsmith.jobs import Context
from reelsmith.llm import Llm, LlmError
from reelsmith.settings import Settings
from reelsmith.styles import Style, Styles
from reelsmith.text import seconds, sentence_list

HERE = Path(__file__).resolve().parent
BEAT = (5.0, 9.0)
MOST_SEEN = 5


class Subject(BaseModel):
    key: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    kind: Literal["person", "place", "thing"]
    name: str
    look: str


class Shot(BaseModel):
    share: float = Field(gt=0, le=1)
    text: str


class Seen(BaseModel):
    who: list[str] = Field(min_length=1)
    scene: str
    shots: list[Shot] = Field(min_length=1, max_length=3)
    audio: str


class ShotList(BaseModel):
    subjects: list[Subject] = Field(min_length=2, max_length=7)
    beats: list[Seen]


def beats(narration: str) -> list[str]:
    """The narration in runs of whole sentences, each long enough for the video model's
    shortest clip and no longer than a picture holds."""
    out: list[str] = []
    for sentence in sentence_list(narration):
        if out and seconds(out[-1]) < BEAT[0] and seconds(f"{out[-1]} {sentence}") <= BEAT[1]:
            out[-1] += " " + sentence
        else:
            out.append(sentence)
    if len(out) > 1 and seconds(out[-1]) < BEAT[0] / 2:
        out[-2:] = [" ".join(out[-2:])]
    return out


def wrong(shots: ShotList, told: list[str]) -> list[str]:
    """What is wrong with a shot list, each as one instruction to the model."""
    found = []
    known = {s.key: s for s in shots.subjects}
    if len(shots.beats) != len(told):
        found.append(f"There are {len(told)} numbered beats and {len(shots.beats)} in the list; "
                     "write exactly one for each.")  # fmt: skip
    if not any(s.kind == "place" for s in shots.subjects):
        found.append("No subject is a place; every beat happens somewhere.")
    for n, beat in enumerate(shots.beats, 1):
        if strangers := [k for k in beat.who if k not in known]:
            found.append(f"Beat {n} names {', '.join(strangers)}, which are not subject keys.")
            continue
        places = [k for k in beat.who if known[k].kind == "place"]
        if len(places) != 1:
            found.append(f"Beat {n} has {len(places)} places in `who`; it needs exactly one.")
        if len(beat.who) > MOST_SEEN:
            found.append(f"Beat {n} shows {len(beat.who)} subjects; {MOST_SEEN} at most.")
        text = " ".join(shot.text for shot in beat.shots).lower()
        unseen = [
            s.name for s in shots.subjects
            if s.kind != "place" and s.key not in beat.who and s.name.lower() in text
        ]  # fmt: skip
        if unseen:
            found.append(f"Beat {n} shows {', '.join(unseen)} in its shots but not in `who`.")
        if any(ord(letter) > 0x24F for letter in text + beat.scene + beat.audio):
            found.append(f"Beat {n} is not in English.")
    return found


def as_story(plan: story.Outline, shots: ShotList, told: list[str]) -> dict:
    """The shot list in the shape bench/shots.py reads."""
    subjects = {
        s.key: {"name": s.name, "look": s.look} | ({s.kind: True} if s.kind != "person" else {})
        for s in shots.subjects
    }
    out = []
    for line, beat in zip(told, shots.beats, strict=False):
        total = sum(shot.share for shot in beat.shots)
        out.append({
            "who": beat.who, "scene": beat.scene, "audio": beat.audio, "said": line,
            "seconds": round(max(BEAT[0], seconds(line) + 0.5), 2),
            "shots": [[round(shot.share / total, 3), shot.text.rstrip(".")] for shot in beat.shots],
        })  # fmt: skip
    return {"title": plan.title, "subjects": subjects, "beats": out}


async def shot_list(ctx: Context, plan: story.Outline, told: list[str]) -> tuple[ShotList, list]:
    system = (HERE / "prompts" / "shots.md").read_text(encoding="utf-8")
    numbered = "\n".join(f"{n}. ({seconds(t) + 0.5:.0f} s) {t}" for n, t in enumerate(told, 1))
    user = f"{plan.brief()}\n\nBeats:\n{numbered}"
    best = await ctx.llm.json(ctx.settings.planner, system, user, ShotList)
    left = wrong(best, told)
    for _ in range(ctx.settings.rewrites):
        if not left:
            break
        notes = f"{user}\n\nFix these problems of the last list: {' '.join(left)}"
        again = await ctx.llm.json(ctx.settings.planner, system, notes, ShotList)
        if len(found := wrong(again, told)) <= len(left):
            best, left = again, found
    return best, left


def styled(styles: Styles, briefs: dict[str, str], name: str) -> Style:
    """The channel's style with the story brief the idea asks for; an empty brief keeps the
    style's own rules serial."""
    style = styles.get("parlour")
    if not briefs.get(name):
        return style
    rules = style.story.model_copy(update={"brief": briefs[name], "rules": (0, 0)})
    return style.model_copy(update={"story": rules})


def saved(folder: Path, files: dict[str, str]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (folder / name).write_text(text, encoding="utf-8")


async def one(ctx: Context, style: Style, idea: dict, folder: Path) -> dict:
    row: dict = {"idea": idea["name"]}
    started = time.time()
    try:
        plan, heard, left = await story.plan(ctx, style, idea["idea"])
        told = beats(plan.narration)
        shots, shot_left = await shot_list(ctx, plan, told)
        made = as_story(plan, shots, told)
        saved(folder, {
            "plan.json": plan.model_dump_json(indent=1),
            "script.md": story.script(plan, heard, left),
            "shots.json": json.dumps(made, ensure_ascii=False, indent=1),
        })  # fmt: skip
        row |= {
            "title": plan.title, "seconds": round(sum(b["seconds"] for b in made["beats"])),
            "beats": len(told), "subjects": len(shots.subjects),
            "heard": heard.story if heard else "", "unclear": left, "shots_wrong": shot_left,
        }  # fmt: skip
    except LlmError as exc:
        row["error"] = str(exc)[:600]
    row["took"] = round(time.time() - started)
    return row


def summary(model: str, rows: list[dict]) -> str:
    lines = [f"# {model}", ""]
    for row in rows:
        lines.append(f"## {row['idea']}: {row.get('title', 'не вышло')} ({row['took']} с)")
        if "error" in row:
            lines += [f"Ошибка: {row['error']}", ""]
            continue
        lines += [
            f"{row['seconds']} с, битов {row['beats']}, героев, мест и вещей {row['subjects']}.",
            f"Слушатель понял: {row['heard'] or '—'}",
            "Неясно: " + ("; ".join(row["unclear"]) or "ничего"),
            "Раскадровка: " + ("; ".join(row["shots_wrong"]) or "без замечаний"),
            "",
        ]
    return "\n".join(lines)


async def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("--ideas", type=Path, default=HERE / "tests" / "ideas.json")
    parser.add_argument("--only", nargs="*", help="only the ideas with these names")
    parser.add_argument("--models", nargs="*", help="planner models to compare; the set one if not")
    parser.add_argument("--out", type=Path, default=HERE / "out" / "story")
    args = parser.parse_args()
    asked = json.loads(args.ideas.read_text(encoding="utf-8"))
    base = Settings()
    styles = Styles(base.styles)
    for model in args.models or [base.planner]:
        settings = base.model_copy(update={"planner": model})
        llm = Llm(settings.llm_url, temperature=settings.temperature, reasoning=settings.reasoning)
        ctx = Context(settings, llm, styles)
        folder = args.out / model.replace(":", "-").replace("/", "-")
        rows = []
        for idea in asked["ideas"]:
            if args.only and idea["name"] not in args.only:
                continue
            style = styled(styles, asked["briefs"], idea["brief"])
            rows.append(await one(ctx, style, idea, folder / idea["name"]))
            print(json.dumps(rows[-1], ensure_ascii=False), flush=True)
            saved(folder, {"summary.md": summary(model, rows)})
        await llm.close()


if __name__ == "__main__":
    asyncio.run(main())
