#!/bin/bash
# Double-click once: downloads the two models Auto mode uses, and turns on image understanding.
#   1. Qwen3.6-35B-A3B (4-bit, ~20 GB): fast agentic model for coding, tools and subagents
#   2. Gemma 4 26B-A4B (4-bit, ~15 GB): a model that can see pictures
#   3. mlx-vlm, installed into iClaude's own .venv only (needed to show pictures to Gemma)
# Models go into the normal Hugging Face cache (~/.cache/huggingface/hub), like the app's
# Download button. Nothing is loaded into memory, and Pattern Tutor is not touched.
cd "$(dirname "$0")" || exit 1
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
MLXPY="$HOME/.local/share/uv/tools/mlx-lm/bin/python"
HUB="${HF_HUB_CACHE:-$HOME/.cache/huggingface/hub}"
MODELS=("mlx-community/Qwen3.6-35B-A3B-4bit" "mlx-community/gemma-4-26b-a4b-it-4bit")

fail() {
  echo
  echo "Stopped: $1"
  echo "Nothing after that step was done. You can close this window."
  read -r -p "Press Enter to close..."
  exit 1
}

echo "== Step 1/4: checking free disk space"
FREE_GB=$(df -g "$HOME" | awk 'NR==2 {print $4}')
echo "Free space: ${FREE_GB} GB (needs about 40 GB)"
[ "${FREE_GB:-0}" -ge 40 ] || fail "not enough free disk space."
[ -x "$MLXPY" ] || fail "can't find the mlx_lm tools (expected $MLXPY)."
command -v uv >/dev/null 2>&1 || fail "uv is not installed."

n=1
for REPO in "${MODELS[@]}"; do
  n=$((n + 1))
  echo
  echo "== Step $n/4: downloading $REPO (progress below; it can be resumed if interrupted)"
  "$MLXPY" -I - "$REPO" <<'PY' || fail "the download of $REPO didn't finish (are you online?). Double-click again to resume."
import sys
from huggingface_hub import snapshot_download
repo = sys.argv[1]
path = snapshot_download(repo_id=repo, allow_patterns=[
    "*.json", "*.safetensors", "*.jinja", "*.txt", "*.model", "*.tiktoken", "tokenizer*"])
print("saved in", path)
PY
  DIR="$HUB/models--$(echo "$REPO" | sed 's|/|--|')/snapshots"
  SNAP=$(ls -t "$DIR" 2>/dev/null | head -1)
  [ -n "$SNAP" ] && [ -f "$DIR/$SNAP/config.json" ] || fail "$REPO: config.json is missing after download."
  COUNT=$(ls "$DIR/$SNAP"/*.safetensors 2>/dev/null | wc -l | tr -d ' ')
  [ "$COUNT" -ge 1 ] || fail "$REPO: no model weights after download."
  SIZE=$(du -shL "$DIR/$SNAP" | cut -f1)
  echo "OK: $REPO ($COUNT weight files, $SIZE)"
done

echo
echo "== Step 4/4: enabling image understanding (mlx-vlm into iClaude's own .venv)"
[ -x ".venv/bin/python" ] || fail "iClaude's .venv is missing. Run 'Set up iClaude.command' first."
uv pip install --python .venv/bin/python mlx-vlm || fail "installing mlx-vlm didn't finish."
.venv/bin/python -I -c "import mlx_vlm; print('mlx-vlm', getattr(mlx_vlm, '__version__', 'ok'))" \
  || fail "mlx-vlm is installed but can't be imported."
.venv/bin/python -I -m mlx_vlm.server --help 2>&1 | grep -q -- "--port" \
  || echo "Note: mlx_vlm.server's options look different from what iClaude expects. Tell Claude in the thread."

echo
echo "Done. Open iClaude, click the model chip: both models should be listed under 'On this Mac'."
read -r -p "Press Enter to close..."
