#!/bin/bash
# One-time setup on a new Mac: environment, model and app.
set -euo pipefail
cd "$(dirname "$0")/.."
[[ "$(uname -m)" == arm64 ]] || { echo "Deskhand needs a Mac with Apple silicon."; exit 1; }
[[ -d .venv ]] || python3 -m venv .venv
.venv/bin/pip install -q -e ".[dev]"
if [[ ! -f base_model_4bit/model.safetensors ]]; then
  echo "Downloading Qwen3-4B and converting it to 4-bit (about 8 GB to download)"
  .venv/bin/mlx_lm.convert --hf-path Qwen/Qwen3-4B --mlx-path base_model_4bit -q --q-bits 4
fi
[[ -f contacts.json ]] || cp contacts.example.json contacts.json
scripts/build_app.sh
.venv/bin/deskhand doctor
