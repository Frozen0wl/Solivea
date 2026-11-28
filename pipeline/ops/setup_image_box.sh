#!/bin/bash
# Set up FLUX.2-klein-4B (Apache-2.0, ungated) for portrait + expression-variant generation on a lab GPU box.
# Local /var/tmp only (~25 GB). A 16 GB card (5080) works with CPU offload; a 5090 runs it fully on GPU.
#
#   scp pipeline/ops/setup_image_box.sh nc-11-2-3:/var/tmp/ && ssh nc-11-2-3 'nice -n 10 bash /var/tmp/setup_image_box.sh'
set -euo pipefail
R=${R:-/var/tmp/toyi_solivea}
mkdir -p "$R/tmp" && cd "$R"
export TMPDIR=$R/tmp HF_HOME=$R/hf PIP_NO_CACHE_DIR=1 HF_XET_HIGH_PERFORMANCE=1
df -h /var/tmp | tail -1

[ -d venv ] || python3 -m venv venv
. venv/bin/activate
pip install -q --upgrade pip huggingface_hub
hf download black-forest-labs/FLUX.2-klein-4B --local-dir models/flux2-klein-4b \
  --exclude "flux-2-klein-4b.safetensors" >/dev/null   # single-file duplicate of the transformer
pip install -q torch torchvision --index-url https://download.pytorch.org/whl/cu128
pip install -q transformers accelerate safetensors sentencepiece pillow mediapipe opencv_python_headless
pip install -q "git+https://github.com/huggingface/diffusers"   # Flux2KleinPipeline needs diffusers main
python -c "from diffusers import Flux2KleinPipeline; import torch; print('klein OK, cuda', torch.cuda.is_available())"
