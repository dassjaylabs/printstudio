#!/bin/zsh
# Set up the LOCAL GPU worker natively on Apple Silicon (Docker can't use the Mac GPU).
# Installs: Hunyuan3D-2 (shape, MPS), SDXL (images), and optionally the MLX texture painter.
# Needs: Python 3.11, git, ~40 GB disk, 32 GB+ RAM (64 GB recommended for texturing).
#   ./scripts/setup_worker_mac.sh            # shape + images
#   ./scripts/setup_worker_mac.sh --texture  # + MLX texture painter (needs Xcode)
set -euo pipefail
cd "$(dirname "$0")/../worker"
PY=${PYTHON:-python3.11}
HY3D_COMMIT=f8db63096c8282cb27354314d896feba5ba6ff8a
MLX_COMMIT=292331f4d26ddb80b9dcea6bcb5629ff82f12b82
mkdir -p vendor

if [ ! -d vendor/Hunyuan3D-2 ]; then
  git clone https://github.com/Tencent-Hunyuan/Hunyuan3D-2 vendor/Hunyuan3D-2
  git -C vendor/Hunyuan3D-2 checkout -q $HY3D_COMMIT
fi
[ -d .venv ] || $PY -m venv .venv
source .venv/bin/activate
pip install -U pip
pip install -r requirements.txt
pip install -e vendor/Hunyuan3D-2

if [[ "${1:-}" == "--texture" ]]; then
  if [ ! -d vendor/Hunyuan3D-MLX ]; then
    git clone https://github.com/ZimengXiong/Hunyuan3D-MLX vendor/Hunyuan3D-MLX
    git -C vendor/Hunyuan3D-MLX checkout -q $MLX_COMMIT
  fi
  cd vendor/Hunyuan3D-MLX
  xcodebuild -downloadComponent MetalToolchain || true
  xcodebuild -scheme hy3d -configuration Release -destination 'platform=macOS,arch=arm64' -derivedDataPath .xcbuild build
  pip install -U "huggingface_hub[cli]"
  python -c "from huggingface_hub import snapshot_download as s; s('zimengxiong/hunyuan3d-mlx-paint-large', local_dir='weights/paint-large')"
  W=$PWD/weights/paint-large; R=$PWD/weights/paint-root
  mkdir -p $R/hunyuan3d-paint-v2-0 $R/hunyuan3d-paintpbr-v2-1
  ln -sfn $W/vae $R/hunyuan3d-paint-v2-0/vae; ln -sfn $W/scheduler $R/hunyuan3d-paint-v2-0/scheduler
  ln -sfn $W/unet $R/hunyuan3d-paintpbr-v2-1/unet; ln -sfn $W/scheduler $R/hunyuan3d-paintpbr-v2-1/scheduler
  ln -sfn $W/dinov2 $R/dinov2-giant; ln -sfn $W/realesrgan $R/realesrgan
fi
echo "✅ Worker ready. Start it with: ./scripts/start_worker_mac.sh"
