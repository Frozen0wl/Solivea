#!/bin/bash
# Set up the Ditto renderer on a TUM lab GPU box (RTX 5090/5080). Everything goes to local /var/tmp,
# never the NFS home (quota). Idempotent; ~5 min on a fresh box, needs ~20 GB free in /var/tmp.
#
#   scp pipeline/ops/setup_render_box.sh nc-9-3-3:/var/tmp/ && ssh nc-9-3-3 'nice -n 10 bash /var/tmp/setup_render_box.sh'
#   then from the repo:  rsync pipeline/ to $R/pipeline/  and run pipeline/render/restart_ditto.sh on the box
set -euo pipefail
R=${R:-/var/tmp/toyi_solivea}
mkdir -p "$R/tmp" && cd "$R"
export TMPDIR=$R/tmp HF_HOME=$R/hf PIP_NO_CACHE_DIR=1
df -h /var/tmp | tail -1

[ -d venv ] || python3 -m venv venv
. venv/bin/activate
pip install -q --upgrade pip huggingface_hub

[ -d ditto-talkinghead ] || git clone -q --depth 1 https://github.com/antgroup/ditto-talkinghead
# PyTorch weights + aux ONNX models + configs (skip the Ampere-only TensorRT engines, 2 GB)
hf download digital-avatar/ditto-talkinghead --local-dir ditto-talkinghead/checkpoints --include "ditto_pytorch/*" >/dev/null
for f in v0.4_hubert_cfg_pytorch.pkl v0.4_hubert_cfg_trt_online.pkl; do  # --include glob misses the cfg dir
  hf download digital-avatar/ditto-talkinghead "ditto_cfg/$f" --local-dir ditto-talkinghead/checkpoints >/dev/null
done

pip install -q torch torchvision torchaudio --index-url https://download.pytorch.org/whl/cu128
# Pins that matter:
#  - onnxruntime-gpu 1.23.2 is the last CUDA-12 build (newer ones want libcublasLt.so.13; torch cu128 ships CUDA 12)
#  - cuda-python/cuda-bindings < 13 to match torch cu128
pip install -q "onnxruntime-gpu==1.23.2" "cuda-python>=12.9,<13" "cuda-bindings>=12.9.4,<13" \
  librosa tqdm filetype imageio imageio-ffmpeg opencv_python_headless scikit-image cython \
  colored einops mediapipe numpy websockets

# Face restoration (GFPGAN v1.4, Apache-2.0) for sharper frames; enable with: echo 0.5 > $R/.ditto_restore
pip install -q "basicsr==1.4.2" "facexlib==0.3.0" "gfpgan==1.3.8"
SP=$(python -c "import site;print(site.getsitepackages()[0])")
# basicsr imports torchvision.transforms.functional_tensor, which new torchvision removed: shim it
[ -f "$SP/torchvision/transforms/functional_tensor.py" ] || \
  echo "from torchvision.transforms.functional import rgb_to_grayscale  # shim for basicsr" > "$SP/torchvision/transforms/functional_tensor.py"
mkdir -p models/gfpgan
[ -s models/gfpgan/GFPGANv1.4.pth ] || curl -sL -o models/gfpgan/GFPGANv1.4.pth \
  https://github.com/TencentARC/GFPGAN/releases/download/v1.3.0/GFPGANv1.4.pth
[ -s .ditto_steps ] || echo 6 > .ditto_steps      # motion-model steps: 6 measured as good as 10 for lip-sync, faster

python - <<'EOF'
import torch, onnxruntime as ort
ort.preload_dlls()
print("torch", torch.__version__, torch.cuda.get_device_name(0), "| ort", ort.__version__, ort.get_available_providers()[:1])
EOF
mkdir -p "$R/faces"
echo "OK. Faces go in $R/faces/<patient>/<emotion>.png (restart_ditto.sh links pipeline/assets/faces)."
