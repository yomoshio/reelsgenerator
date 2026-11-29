"""Reads the same lines with many voices, so they can be heard side by side.

    python bench/say.py design                      four reference voices from descriptions
    python bench/say.py chatterbox                  every round of one engine
    python bench/say.py f5 --round pick sweep       some rounds
    python bench/say.py higgs --episode jobs/1125-68dbbb --variant expressive --voice teller

bench/tests/voice.json holds the lines, the voices to design, the rounds and each engine's
variants. A round is lines x voices x variants; a clip is named round/engine-variant-voice-line.
Lines carry a plus before each stressed vowel; an engine gets them the way it was taught
(`marks`: acute, plus or none). Voices are the clips in voices/: `narrator`, the designed
`bench-*`, and `own` if you record one, each with its transcript beside it.

Runs on the server inside the engine's own environment (bench/voice.sh makes them), one
engine a process, so the card is empty for the next. Every clip adds a line to results.jsonl:
seconds to make, seconds of sound, the most video memory. A clip already there is skipped."""

import argparse
import json
import re
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
PLAN = HERE / "tests" / "voice.json"
_PLUS = re.compile(r"\+([аеёиоуыэюя])", re.IGNORECASE)
_SENTENCE = re.compile(r"(?<=[.!?…])\s+")
Sound = tuple[Any, int]
Say = Callable[[str, Path, str, dict[str, Any]], Sound]


def marked(text: str, how: str) -> str:
    """The line with its stresses the way the engine reads them."""
    if how == "plus":
        return text
    if how == "acute":
        return _PLUS.sub("\\1\u0301", text)
    return text.replace("+", "")


def voices(folder: Path) -> dict[str, Path]:
    """Reference clips by name: the narrator, the designed ones, your own."""
    found = [folder / "narrator.wav", *sorted(folder.glob("bench-*.wav")), folder / "own.wav"]
    return {
        clip.stem.removeprefix("bench-"): clip
        for clip in found
        if clip.is_file() and clip.with_suffix(".txt").is_file()
    }


def clips(plan: dict[str, Any], engine: str, rounds: list[str], known: list[str]) -> Iterator[dict]:
    """Every clip the rounds ask of the engine."""
    setup = plan["engines"][engine]
    for name in rounds:
        asked = plan["rounds"][name]
        who = known if asked["voices"] == "all" else [v for v in asked["voices"] if v in known]
        for variant in setup["variants"]:
            if bool(variant.get("sweep")) != (asked["variants"] == "sweep"):
                continue
            for voice in who:
                for line in asked["texts"]:
                    for with_marks in asked.get("marks", [True]):
                        if not with_marks and setup["marks"] == "none":
                            continue
                        how = setup["marks"] if with_marks else "none"
                        tail = "" if with_marks else "-nomarks"
                        yield {
                            "name": f"{name}/{engine}-{variant['tag']}-{voice}-{line}{tail}",
                            "voice": voice,
                            "text": marked(plan["texts"][line], how),
                            "options": variant,
                        }


def episode(job: Path, plan: dict[str, Any], engine: str, tag: str, voice: str) -> Iterator[dict]:
    """Every beat of a job read by one variant in one voice."""
    setup = plan["engines"][engine]
    variant = next(v for v in setup["variants"] if v["tag"] == tag)
    beats = json.loads((job / "voice" / "timing.json").read_text(encoding="utf-8"))["beats"]
    for n, beat in enumerate(beats, 1):
        yield {
            "name": f"episode-{job.name}/{engine}-{tag}-{voice}/beat{n:02d}",
            "voice": voice,
            "text": marked(beat["spoken"], setup["marks"]),
            "options": variant,
        }


# --- engines ----------------------------------------------------------------------------


def chatterbox() -> Say:
    import torch
    from chatterbox.mtl_tts import ChatterboxMultilingualTTS

    loaded: dict[str, Any] = {}

    def say(text: str, clip: Path, _: str, options: dict[str, Any]) -> Sound:
        version = options.get("model", "")
        if version not in loaded:
            loaded.clear()
            torch.cuda.empty_cache()
            extra = {"t3_model": version} if version else {}
            loaded[version] = ChatterboxMultilingualTTS.from_pretrained(device="cuda", **extra)
        model = loaded[version]
        wav = model.generate(
            text,
            language_id="ru",
            audio_prompt_path=str(clip),
            exaggeration=options.get("exaggeration", 0.55),
            cfg_weight=options.get("cfg", 0.4),
            temperature=options.get("temperature", 0.75),
        )
        return wav.squeeze(0).cpu().numpy(), model.sr

    return say


def f5() -> Say:
    from f5_tts.infer.utils_infer import (
        infer_process,
        load_model,
        load_vocoder,
        preprocess_ref_audio_text,
    )
    from f5_tts.model import DiT
    from huggingface_hub import hf_hub_download

    shape = {"dim": 1024, "depth": 22, "heads": 16, "ff_mult": 2, "text_dim": 512, "conv_layers": 4}
    vocoder = load_vocoder()
    loaded: dict[str, Any] = {}

    def say(text: str, clip: Path, transcript: str, options: dict[str, Any]) -> Sound:
        key = options["repo"] + options["file"]
        if key not in loaded:
            loaded.clear()
            weights = hf_hub_download(options["repo"], options["file"])
            vocab = hf_hub_download(options["repo"], options["vocab"])
            loaded[key] = load_model(DiT, shape, weights, vocab_file=vocab)
        ref_audio, ref_text = preprocess_ref_audio_text(str(clip), transcript)
        wave, rate, _ = infer_process(
            ref_audio, ref_text, text, loaded[key], vocoder,
            nfe_step=32, speed=options.get("speed", 1.0),
        )  # fmt: skip
        return wave, rate

    return say


SERVED = {
    "higgs": ("bosonai/higgs-tts-3-4b", ""),
    "moss": ("OpenMOSS-Team/MOSS-TTS-v1.5", "Russian"),
    "cosy": ("FunAudioLLM/Fun-CosyVoice3-0.5B-2512", ""),
}


def served(engine: str) -> Callable[[], Say]:
    """A model behind sglang-omni's /v1/audio/speech (bench/voice.sh starts it). `prefix`
    is put before every sentence, which is where Higgs wants its control tags;
    `instructions` is a style note in plain words for the models that take one."""

    def load() -> Say:
        import io
        import os
        import urllib.request

        import soundfile as sf

        url = os.environ.get("SPEECH_URL", "http://127.0.0.1:8003") + "/v1/audio/speech"
        model, language = SERVED[engine]

        def say(text: str, clip: Path, transcript: str, options: dict[str, Any]) -> Sound:
            prefix = options.get("prefix", "")
            body: dict[str, Any] = {
                "model": model,
                "voice": "default",
                "input": " ".join(prefix + part for part in _SENTENCE.split(text)),
                "references": [{"audio_path": str(clip), "text": transcript}],
            }
            if language:
                body["language"] = language
            if "instructions" in options:
                body["instructions"] = options["instructions"]
            request = urllib.request.Request(
                url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}
            )
            with urllib.request.urlopen(request, timeout=900) as reply:
                wav, rate = sf.read(io.BytesIO(reply.read()), dtype="float32")
            return wav, rate

        return say

    return load


def omni() -> Say:
    import torch
    from omnivoice import OmniVoice

    model = OmniVoice.from_pretrained("k2-fsa/OmniVoice", device_map="cuda:0", dtype=torch.float16)

    def say(text: str, clip: Path, transcript: str, _: dict[str, Any]) -> Sound:
        return model.generate(text=text, ref_audio=str(clip), ref_text=transcript)[0], 24000

    return say


def qwen() -> Say:
    import torch
    from qwen_tts import Qwen3TTSModel

    model = Qwen3TTSModel.from_pretrained(
        "Qwen/Qwen3-TTS-12Hz-1.7B-Base", device_map="cuda:0", dtype=torch.bfloat16
    )
    prompts: dict[Path, Any] = {}

    def say(text: str, clip: Path, transcript: str, _: dict[str, Any]) -> Sound:
        if clip not in prompts:
            prompts[clip] = model.create_voice_clone_prompt(
                ref_audio=str(clip), ref_text=transcript, x_vector_only_mode=False
            )
        wavs, rate = model.generate_voice_clone(
            text=text, language="Russian", voice_clone_prompt=prompts[clip]
        )
        return wavs[0], rate

    return say


ENGINES: dict[str, Callable[[], Say]] = {
    "chatterbox": chatterbox, "f5": f5, "omni": omni, "qwen": qwen,
    **{name: served(name) for name in SERVED},
}  # fmt: skip


def design(plan: dict[str, Any], folder: Path) -> None:
    """A reference clip for each description, by Qwen3-TTS VoiceDesign, telling a lively line:
    a cloned voice takes its manner from its reference."""
    import soundfile as sf
    import torch
    from qwen_tts import Qwen3TTSModel

    model = Qwen3TTSModel.from_pretrained(
        "Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign", device_map="cuda:0", dtype=torch.bfloat16
    )
    for name, about in plan["designs"].items():
        clip = folder / f"bench-{name}.wav"
        if clip.exists():
            continue
        torch.manual_seed(1)
        wavs, rate = model.generate_voice_design(
            text=plan["sample"], language="Russian", instruct=about
        )
        sf.write(clip, wavs[0], rate)
        clip.with_suffix(".txt").write_text(plan["sample"] + "\n", encoding="utf-8")
        print(f"{clip.name}  {len(wavs[0]) / rate:.1f} s", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("engine", choices=[*ENGINES, "design"])
    parser.add_argument("--round", nargs="*", help="rounds of voice.json; all of them if not given")
    parser.add_argument("--episode", type=Path, help="a job whose every beat is read")
    parser.add_argument("--variant", default="clone", help="the variant that reads the episode")
    parser.add_argument("--voice", default="teller", help="the voice that reads the episode")
    parser.add_argument("--voices", type=Path, default=ROOT / "voices")
    parser.add_argument("--out", type=Path, default=HERE / "out" / "voice")
    args = parser.parse_args()
    plan = json.loads(PLAN.read_text(encoding="utf-8"))
    if args.engine == "design":
        design(plan, args.voices)
        return

    import soundfile as sf

    sys.path.insert(0, str(HERE))
    from run import Memory

    known = voices(args.voices)
    if args.episode:
        wanted = list(episode(args.episode, plan, args.engine, args.variant, args.voice))
    else:
        wanted = list(clips(plan, args.engine, args.round or list(plan["rounds"]), list(known)))
    wanted = [clip for clip in wanted if not (args.out / f"{clip['name']}.wav").exists()]
    if not wanted:
        return
    say = ENGINES[args.engine]()
    for clip in wanted:
        target = args.out / f"{clip['name']}.wav"
        target.parent.mkdir(parents=True, exist_ok=True)
        line: dict[str, Any] = {"name": clip["name"], "text": clip["text"]}
        watch = Memory()
        watch.start()
        started = time.time()
        try:
            reference = known[clip["voice"]]
            transcript = reference.with_suffix(".txt").read_text(encoding="utf-8").strip()
            wav, rate = say(clip["text"], reference, transcript, clip["options"])
            sf.write(target, wav, rate, subtype="PCM_16")
            line["sound"] = round(len(wav) / rate, 2)
        except Exception as exc:  # one broken clip must not stop the rest
            line["error"] = f"{type(exc).__name__}: {exc}"[:800]
        watch.done.set()
        line["seconds"] = round(time.time() - started, 1)
        line["peak_gb"] = round(watch.most, 1)
        with (args.out / "results.jsonl").open("a", encoding="utf-8") as log:
            log.write(json.dumps(line, ensure_ascii=False) + "\n")
        print(json.dumps(line, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
