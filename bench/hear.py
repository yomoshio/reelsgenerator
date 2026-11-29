"""Measures how lively a voice reads and lays the clips out to be heard side by side.

    python bench/hear.py bench/out/voice --page outbox/голоса/index.html
    python bench/hear.py --clip some.mp4 --from 5 --to 45

For every clip: how wide the melody of the voice swings (the spread of its pitch in
semitones, the middle half of it, which a few slips of the tracker do not move), how much
the loudness moves, what share of the time is pause and the longest pause, and, when the text is known,
syllables a second while speaking. The numbers are rough: they sort the page and catch a
voice that is far off in pitch or pace, and the ear decides. Needs ffmpeg, numpy."""

import argparse
import html
import json
import os
import re
import subprocess
from pathlib import Path

import numpy as np

RATE = 16000
FRAME, HOP = 640, 160
PITCH = (70.0, 400.0)
VOICED = 0.5
QUIET_DB = -35.0
PAUSE = 0.18
_VOWELS = re.compile(r"[аеёиоуыэюяaeiouy]", re.IGNORECASE)


def samples(clip: Path, start: float = 0.0, end: float | None = None) -> np.ndarray:
    span = ["-ss", str(start)] + (["-to", str(end)] if end else [])
    asked = ["ffmpeg", "-v", "error", *span, "-i", str(clip), "-ac", "1", "-ar", str(RATE),
             "-f", "s16le", "-"]  # fmt: skip
    raw = subprocess.run(asked, capture_output=True, check=True).stdout
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768


def pitch(sound: np.ndarray) -> np.ndarray:
    """The pitch of every voiced frame in Hz, by autocorrelation. The shortest period that
    is nearly as good as the best is taken, or a low voice is heard an octave down; a frame
    far from its neighbours is a consonant or a slip of the tracker and is dropped."""
    low, high = int(RATE / PITCH[1]), int(RATE / PITCH[0])
    window = np.hanning(FRAME)
    shape = np.fft.irfft(np.abs(np.fft.rfft(window, 2 * FRAME)) ** 2)[:FRAME]
    found = []
    for at in range(0, len(sound) - FRAME, HOP):
        frame = sound[at : at + FRAME] * window
        corr = np.fft.irfft(np.abs(np.fft.rfft(frame, 2 * FRAME)) ** 2)[:FRAME]
        if corr[0] <= 1e-7:
            found.append(0.0)
            continue
        corr = corr / corr[0] / (shape / shape[0])
        span = corr[low:high]
        good = np.flatnonzero(span >= max(VOICED, 0.9 * span.max()))
        found.append(RATE / (low + good[0]) if len(good) else 0.0)
    track = np.array(found)
    kept = []
    for n in range(2, len(track) - 2):
        near = track[n - 2 : n + 3]
        if track[n] and np.count_nonzero(near) >= 4:
            middle = np.median(near[near > 0])
            if abs(np.log2(track[n] / middle)) < 0.2:
                kept.append(track[n])
    return np.array(kept)


def loudness(sound: np.ndarray) -> np.ndarray:
    """Loudness of every frame in dB under the loudest."""
    count = max(1, (len(sound) - FRAME) // HOP)
    power = np.array([np.mean(sound[i * HOP : i * HOP + FRAME] ** 2) for i in range(count)])
    level = 10 * np.log10(power + 1e-10)
    return level - level.max()


def measured(sound: np.ndarray, text: str = "") -> dict[str, float]:
    level = loudness(sound)
    speaking = level > QUIET_DB
    edges = np.flatnonzero(speaking)
    if len(edges) < 10:
        return {}
    inside = speaking[edges[0] : edges[-1] + 1]
    runs, run = [], 0
    for on in inside:
        run = 0 if on else run + 1
        runs.append(run)
    pauses = [r * HOP / RATE for r, after in zip(runs, [*runs[1:], 0], strict=True) if after == 0]
    pauses = [p for p in pauses if p >= PAUSE]
    spoken = (len(inside) * HOP / RATE) - sum(pauses)
    out = {
        "seconds": round(len(sound) / RATE, 2),
        "pause_share": round(sum(pauses) / (len(inside) * HOP / RATE), 3),
        "longest_pause": round(max(pauses, default=0.0), 2),
        "loudness_spread": round(float(np.std(level[speaking])), 2),
    }
    tones = pitch(sound)
    if len(tones) > 20:
        semitones = 12 * np.log2(tones / np.median(tones))
        low, high = np.percentile(semitones, [25, 75])
        out["pitch_hz"] = round(float(np.median(tones)))
        out["pitch_spread"] = round(float(high - low), 2)
    if text and spoken > 0:
        out["pace"] = round(len(_VOWELS.findall(text)) / spoken, 2)
    return out


COLUMNS = (
    ("pitch_spread", "размах интонации, полутоны"),
    ("loudness_spread", "размах громкости, дБ"),
    ("pace", "слогов в секунду"),
    ("pause_share", "доля пауз"),
    ("longest_pause", "самая длинная пауза, с"),
    ("made", "секунд на клип"),
    ("peak_gb", "память, ГБ"),
)
STYLE = """body{font:15px/1.4 system-ui,sans-serif;margin:16px;background:#14151a;color:#e8e8ea}
h2{margin:28px 0 6px}p{color:#a0a3ad;max-width:70ch}table{border-collapse:collapse;width:100%}
td,th{padding:6px 8px;border-bottom:1px solid #2a2c35;text-align:left;vertical-align:middle}
th{font-weight:600;color:#a0a3ad;font-size:12px}audio{height:32px;width:260px}
.wrap{overflow-x:auto}.bad{color:#e0705f}"""


def page(rows: list[dict], target: Path) -> str:
    """One table a line: the same words by every voice, the widest melody first."""
    groups: dict[str, list[dict]] = {}
    for row in rows:
        groups.setdefault(row["group"], []).append(row)
    parts = [f"<!doctype html><meta charset=utf-8><title>Голоса</title><style>{STYLE}</style>"]
    parts.append(
        "<h1>Голоса</h1><p>Одни и те же слова разными голосами. Сверху те, у кого шире размах "
        "интонации: узкий размах слышится как монотонное чтение. Цифры только сортируют, "
        "решает слух.</p>"
    )
    head = "".join(f"<th>{title}</th>" for _, title in COLUMNS)
    for group, found in sorted(groups.items()):
        found.sort(key=lambda r: -r.get("pitch_spread", 0))
        parts.append(f"<h2>{html.escape(group)}</h2>")
        parts.append(f"<p>{html.escape(found[0].get('text', '').replace('+', ''))}</p>")
        parts.append(f"<div class=wrap><table><tr><th>голос</th><th></th>{head}</tr>")
        for row in found:
            if "error" in row:
                cells = f"<td class=bad colspan={len(COLUMNS) + 1}>{html.escape(row['error'])}</td>"
            else:
                source = html.escape(os.path.relpath(row["file"], target.parent))
                numbers = "".join(f"<td>{row.get(key, '')}</td>" for key, _ in COLUMNS)
                cells = f"<td><audio controls preload=none src='{source}'></audio></td>{numbers}"
            parts.append(f"<tr><td>{html.escape(row['voice'])}</td>{cells}</tr>")
        parts.append("</table></div>")
    return "\n".join(parts)


def rows(folder: Path) -> list[dict]:
    """Every clip of a say.py run with its numbers. `round/engine-variant-voice-line` is
    grouped by round and line, an episode by its reader."""
    log = folder / "results.jsonl"
    lines = log.read_text(encoding="utf-8").splitlines() if log.is_file() else []
    known = {entry["name"]: entry for entry in map(json.loads, lines)}
    out = []
    for name, entry in sorted(known.items()):
        clip = folder / f"{name}.wav"
        head, _, tail = name.rpartition("/")
        if head.startswith("episode-"):
            group, voice = head, tail
        else:
            voice, _, line = tail.rpartition("-")
            if line == "nomarks":
                voice, _, line = voice.rpartition("-")
                voice += " без ударений"
            group = f"{head}: {line}"
        row = {"group": group, "voice": voice, "text": entry.get("text", ""), "file": str(clip)}
        if clip.is_file():
            row |= measured(samples(clip), entry.get("text", ""))
            row |= {"made": entry.get("seconds", ""), "peak_gb": entry.get("peak_gb", "")}
        else:
            row["error"] = entry.get("error", "нет файла")
        out.append(row)
    return out


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("folder", type=Path, nargs="?")
    parser.add_argument("--page", type=Path, help="where the listening page is written")
    parser.add_argument("--clip", type=Path, help="measure one file, sound or video")
    parser.add_argument("--from", dest="start", type=float, default=0.0)
    parser.add_argument("--to", dest="end", type=float)
    parser.add_argument("--text", default="")
    args = parser.parse_args()
    if args.clip:
        print(json.dumps(measured(samples(args.clip, args.start, args.end), args.text)))
        return
    found = rows(args.folder)
    target = args.page or args.folder / "index.html"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(page(found, target), encoding="utf-8")
    (args.folder / "measured.json").write_text(
        json.dumps(found, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    print(target)


if __name__ == "__main__":
    main()
