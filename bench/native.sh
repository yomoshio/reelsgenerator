#!/usr/bin/env bash
# Планировщик и голос на сервере без Docker (контейнер vast): то же, что поднимает compose.yaml,
# но прямо в системе. Запускается на сервере из папки проекта:
#
#   bash bench/native.sh tools     компилятор, ffmpeg, uv
#   bash bench/native.sh llm       ollama и модель планировщика
#   bash bench/native.sh voice     диктор (Chatterbox) на 8001
#   bash bench/native.sh speech    время слов (whisper) на 8000
#   bash bench/native.sh app       сам reelsmith в .venv
#   bash bench/native.sh stop      выгрузить всё это с видеокарты перед видеомоделью
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)
export PATH="$HOME/.local/bin:$PATH" HF_HOME="$ROOT/hf" DEBIAN_FRONTEND=noninteractive
MODEL=${REELSMITH_PLANNER:-qwen3.5:27b}

up() {
    for _ in $(seq 100); do
        curl -fsS -m 3 "$1" >/dev/null 2>&1 && { echo "отвечает: $1"; return; }
        sleep 3
    done
    echo "не поднялось: $1" >&2
    tail -20 "$2" >&2
    exit 1
}

tools() {
    apt-get update -qq
    apt-get install -y -qq build-essential python3.10-venv libsndfile1 ffmpeg zstd curl git rsync >/dev/null
    command -v uv >/dev/null || curl -LsSf https://astral.sh/uv/install.sh | sh
    mkdir -p "$ROOT/logs" "$ROOT/hf" "$ROOT/jobs"
}

llm() {
    command -v ollama >/dev/null || curl -fsSL https://ollama.com/install.sh | sh
    OLLAMA_NUM_PARALLEL=1 OLLAMA_KEEP_ALIVE=30m OLLAMA_CONTEXT_LENGTH=32768 OLLAMA_FLASH_ATTENTION=1 \
        OLLAMA_KV_CACHE_TYPE=q8_0 nohup ollama serve >"$ROOT/logs/ollama.log" 2>&1 &
    up http://127.0.0.1:11434/api/tags "$ROOT/logs/ollama.log"
    ollama pull "$MODEL" >/dev/null
    echo "есть: $MODEL"
}

voice() {
    [ -d /root/voice-venv ] || python3.10 -m venv /root/voice-venv
    /root/voice-venv/bin/pip install -q "chatterbox-tts==0.1.7" "ruaccent==1.6.0" "fastapi>=0.115,<1" \
        "uvicorn[standard]>=0.30" "soundfile>=0.12"
    /root/voice-venv/bin/pip install -q "torch==2.7.1" "torchaudio==2.7.1" \
        --index-url https://download.pytorch.org/whl/cu128
    (cd "$ROOT/services/voice" && VOICES_DIR="$ROOT/voices" nohup /root/voice-venv/bin/uvicorn app:app \
        --host 127.0.0.1 --port 8001 >"$ROOT/logs/voice.log" 2>&1 &)
    up http://127.0.0.1:8001/health "$ROOT/logs/voice.log"
}

speech() {
    [ -d /root/speech-venv ] || uv venv -q --python 3.12 /root/speech-venv
    uv pip install -q --python /root/speech-venv/bin/python "torch==2.9.1" "torchaudio==2.9.1" \
        --index-url https://download.pytorch.org/whl/cu128
    uv pip install -q --python /root/speech-venv/bin/python qwen-tts "fastapi>=0.115,<1" \
        "uvicorn[standard]>=0.30" "soundfile>=0.12" "faster-whisper>=1.1,<2" "av>=15,<17" \
        "python-multipart>=0.0.9"
    (cd "$ROOT/services/speech" && VOICES_DIR="$ROOT/voices" nohup /root/speech-venv/bin/uvicorn app:app \
        --host 127.0.0.1 --port 8000 >"$ROOT/logs/speech.log" 2>&1 &)
    up http://127.0.0.1:8000/health "$ROOT/logs/speech.log"
}

app() {
    [ -d "$ROOT/.venv" ] || uv venv -q --python 3.12 "$ROOT/.venv"
    uv pip install -q --python "$ROOT/.venv/bin/python" -e "$ROOT"
    "$ROOT/.venv/bin/reelsmith" --help >/dev/null && echo "reelsmith на месте"
}

stop() {
    pkill -f "uvicorn app:app" 2>/dev/null || true
    pkill -x ollama 2>/dev/null || true
    sleep 3
    nvidia-smi --query-gpu=memory.used --format=csv,noheader
}

for step in "$@"; do "$step"; done
