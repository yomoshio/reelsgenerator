#!/usr/bin/env bash
# Картинка на сервере, где уже стоит ComfyUI с весами H3 (bash bench/box.sh comfy; weights h3).
# Запускается из папки проекта:
#
#   bash bench/visual.sh looks bench/tests/paw.json 2 7 13      одна история во всех стилях
#   bash bench/visual.sh stories 4                              первые 4 бита каждой раскадровки
#                                                               из bench/out/story
#
# Каждый стиль и каждая история получают свои листы героев и мест, потом биты по этим листам.
set -uo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)
cd "$ROOT"
PY=${PYTHON:-python3}

made() {
    local story=$1 out=$2
    shift 2
    mkdir -p "bench/out/$out/refs" "bench/out/$out/clips"
    $PY bench/shots.py "$story" refs "$@" --to "bench/out/$out/refs.json" >/dev/null
    $PY bench/run.py "bench/out/$out/refs.json" --out "bench/out/$out/refs"
    $PY bench/shots.py "$story" h3-r2v --turbo --refs "$out/refs" "$@" ${BEATS:+--beats $BEATS} \
        --to "bench/out/$out/clips.json" >/dev/null
    $PY bench/run.py "bench/out/$out/clips.json" --out "bench/out/$out/clips"
}

looks() {
    local story=$1
    shift
    BEATS="$*"
    for look in $($PY -c "import json;print(*json.load(open('bench/tests/looks.json')))"); do
        echo "== $look $(date +%H:%M)"
        made "$story" "looks/$look" --look "$look"
    done
}

stories() {
    BEATS=$(seq -s ' ' 1 "${1:-4}")
    for shots in bench/out/story/*/*/shots.json; do
        name=$(basename "$(dirname "$shots")")
        echo "== $name $(date +%H:%M)"
        made "$shots" "stories/$name" --look "${LOOK:-storybook}"
    done
}

"$@"
