#!/usr/bin/env bash
# Ставит на арендованный сервер голоса для сравнения и читает ими одни и те же фразы.
# Запускается на сервере из папки проекта, после bash bench/native.sh tools:
#
#   bash bench/voice.sh all                 всё подряд: образцы голосов и все модели
#   bash bench/voice.sh design              четыре образца голоса по описанию (Qwen VoiceDesign)
#   bash bench/voice.sh chatterbox          одна модель: chatterbox, f5, omni, qwen, higgs, moss, cosy
#   bash bench/voice.sh higgs --episode jobs/1125-68dbbb --variant expressive --voice teller
#
# У каждой модели своё окружение в /root/venvs: их зависимости не уживаются вместе. Модель,
# которая не встала, пропускается, остальные идут дальше; что сломалось, видно в logs/voice-*.log.
set -uo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)
export PATH="$HOME/.local/bin:$PATH" HF_HOME="$ROOT/hf" HF_HUB_ENABLE_HF_TRANSFER=1
VENVS=/root/venvs
TORCH="--index-url https://download.pytorch.org/whl/cu128"
PORT=8003
mkdir -p "$VENVS" "$ROOT/logs"

venv() {
    [ -d "$VENVS/$1" ] || uv venv -q --python "$2" "$VENVS/$1"
    PY="$VENVS/$1/bin/python"
}

add() { uv pip install -q --python "$PY" "$@"; }

say() { (cd "$ROOT" && "$PY" bench/say.py "$@"); }

design() {
    venv qwen 3.12
    add torch==2.9.1 torchaudio==2.9.1 $TORCH && add qwen-tts soundfile hf_transfer || return 1
    say design
}

qwen() {
    venv qwen 3.12
    add torch==2.9.1 torchaudio==2.9.1 $TORCH && add qwen-tts soundfile hf_transfer || return 1
    say qwen "$@"
}

chatterbox() {
    # Версия 3 многоязычной модели есть только в исходниках, на PyPI её ещё нет. Пакет тянет
    # torch 2.6, который не знает карт 50-й серии, поэтому torch ставится поверх.
    venv chatterbox 3.11
    add "chatterbox-tts @ git+https://github.com/resemble-ai/chatterbox" soundfile hf_transfer \
        && add torch==2.7.1 torchaudio==2.7.1 $TORCH || return 1
    say chatterbox "$@"
}

f5() {
    venv f5 3.11
    add torch==2.7.1 torchaudio==2.7.1 $TORCH && add f5-tts soundfile hf_transfer || return 1
    say f5 "$@"
}

omni() {
    venv omni 3.12
    add torch==2.8.0 torchaudio==2.8.0 $TORCH && add omnivoice soundfile hf_transfer || return 1
    say omni "$@"
}

# Higgs, MOSS и CosyVoice отдаёт один сервер sglang-omni, по модели за раз.
served() {
    local name=$1 model=$2
    shift 2
    venv sglang 3.12
    [ -d /root/sglang-omni ] || git clone -q --depth 1 https://github.com/sgl-project/sglang-omni /root/sglang-omni
    (cd /root/sglang-omni && add --prerelease=allow -e "." soundfile hf_transfer ninja) || return 1
    export PATH="$VENVS/sglang/bin:$PATH"
    # sglang собирает свои ядра на лету и требует компилятор CUDA не старше 12.9.
    if [ ! -f /usr/local/cuda-12.9/include/curand.h ]; then
        apt-get install -y -qq cuda-nvcc-12-9 cuda-cudart-dev-12-9 cuda-libraries-dev-12-9 >/dev/null 2>&1
    fi
    if [ -x /usr/local/cuda-12.9/bin/nvcc ]; then
        export CUDA_HOME=/usr/local/cuda-12.9 PATH="/usr/local/cuda-12.9/bin:$PATH"
    fi
    local extra=()
    case $name in
        moss) extra=(--config examples/configs/moss_tts.yaml) ;;
        cosy)
            command -v sox >/dev/null || apt-get install -y -qq sox libsox-dev >/dev/null
            (cd /root/sglang-omni && add --prerelease=allow -e ".[fun-cosyvoice3]") || return 1
            if [ ! -d /root/CosyVoice ]; then
                git clone -q --recursive https://github.com/FunAudioLLM/CosyVoice.git /root/CosyVoice
                git -C /root/CosyVoice checkout -q 074ca6dc9e80a2f424f1f74b48bdd7d3fea531cc
                git -C /root/CosyVoice submodule update -q --init --recursive
            fi
            export PYTHONPATH="/root/CosyVoice:/root/CosyVoice/third_party/Matcha-TTS"
            ;;
    esac
    (cd /root/sglang-omni && nohup "$VENVS/sglang/bin/sgl-omni" serve --model-path "$model" \
        --allowed-local-media-path "$ROOT/voices" --port $PORT "${extra[@]}" \
        >"$ROOT/logs/voice-server-$name.log" 2>&1 &)
    local up=
    for _ in $(seq 200); do
        curl -fsS -m 3 "http://127.0.0.1:$PORT/health" >/dev/null 2>&1 && { up=1; break; }
        sleep 5
        pgrep -f "^$VENVS/sglang/bin/python.*sgl-omni" >/dev/null || break
    done
    [ -n "$up" ] && SPEECH_URL="http://127.0.0.1:$PORT" say "$name" "$@"
    local code=$?
    [ -n "$up" ] || { echo "сервер $name не поднялся"; tail -15 "$ROOT/logs/voice-server-$name.log"; code=1; }
    pkill -f "^$VENVS/sglang/bin/python.*sgl-omni" 2>/dev/null
    sleep 5
    unset PYTHONPATH
    return $code
}

higgs() { served higgs bosonai/higgs-tts-3-4b "$@"; }
moss() { served moss OpenMOSS-Team/MOSS-TTS-v1.5 "$@"; }
cosy() { served cosy FunAudioLLM/Fun-CosyVoice3-0.5B-2512 "$@"; }

all() {
    for step in design chatterbox f5 higgs omni qwen moss cosy; do
        echo "== $step $(date +%H:%M)"
        "$step" >"$ROOT/logs/voice-$step.log" 2>&1 && echo "готово: $step" || echo "НЕ ВЫШЛО: $step, см. logs/voice-$step.log"
    done
    echo "клипов: $(find "$ROOT/bench/out/voice" -name '*.wav' | wc -l)"
}

"$@"
