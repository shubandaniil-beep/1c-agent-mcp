#!/usr/bin/env bash
# Скачивает исходные данные для базы знаний (код + документация) с Hugging Face.
# Запускать один раз перед первой сборкой индекса (src/build_index.py) —
# и на серваке при первом деплое, если data/ не переносится вместе с репо.
set -euo pipefail
cd "$(dirname "$0")"

mkdir -p data/code data/docs

echo "== код: parquet-шарды pupkaZALUPKA/1c-bsl-dataset (~370MB) =="
BASE_URL="https://huggingface.co/datasets/pupkaZALUPKA/1c-bsl-dataset/resolve/refs%2Fconvert%2Fparquet/default/train"
for i in 0000 0001 0002; do
  out="data/code/shard${i: -1}.parquet"
  if [ -f "$out" ]; then
    echo "  $out уже есть, пропускаю"
    continue
  fi
  echo "  качаю $out ..."
  curl -sL -o "$out" "$BASE_URL/$i.parquet"
done

echo "== документация: its.1c.ru + habr (~20MB) =="
if [ -d data/docs/data_its ] && [ -d data/docs/data_habr ]; then
  echo "  доки уже есть, пропускаю"
else
  tmp=$(mktemp -d)
  GIT_LFS_SKIP_SMUDGE=1 git clone -q --depth 1 \
    https://huggingface.co/datasets/pupkaZALUPKA/1c-bsl-dataset "$tmp/repo" || true
  mv "$tmp/repo/data_its" data/docs/data_its
  mv "$tmp/repo/data_habr" data/docs/data_habr
  rm -rf "$tmp"
fi

echo "Готово. Теперь: ./venv/bin/python3 src/build_index.py"
