"""AI generation stages (organic lane): text -> reference image -> background removal -> 3D mesh.
Models are loaded lazily once and kept in memory (64GB unified memory fits both)."""
import os
import shutil
import subprocess
from pathlib import Path
import torch
from PIL import Image

os.environ.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "1")
DEVICE = "cuda" if torch.cuda.is_available() else ("mps" if torch.backends.mps.is_available() else "cpu")
_cache = {}

STYLE = ("single {subject}, collectible figurine, full body, centered, 3/4 front view, "
         "vibrant natural colours, hand-painted vinyl toy finish, solid sturdy shapes, thick limbs, "
         "standing on flat ground, plain white background, soft even studio lighting, highly detailed")
NEG = ("multiple objects, cropped, cut off, text, watermark, busy background, thin wires, "
       "floating parts, transparent, glass, hair strands, blurry, grayscale, monochrome, "
       "harsh shadows, dark lighting")


def _flux_available():
    return shutil.which("mflux-generate") and os.path.exists(
        os.path.expanduser("~/.cache/huggingface/token"))


def text_to_images(prompt, out_paths, seed=0, steps=30):
    """Generate len(out_paths) reference images. FLUX.1-schnell (Apache-2.0) if the user
    has HF access, else SDXL base (OpenRAIL++, commercial OK)."""
    full = STYLE.format(subject=prompt)
    if _flux_available():
        for i, p in enumerate(out_paths):
            r = subprocess.run(["mflux-generate", "--model", "schnell", "--steps", "4",
                                "--seed", str(seed + i), "--prompt", full, "--output", p],
                               capture_output=True, text=True)
            if r.returncode != 0:
                break
        else:
            return out_paths
    if "sdxl" not in _cache:
        from diffusers import StableDiffusionXLPipeline
        _cache["sdxl"] = StableDiffusionXLPipeline.from_pretrained(
            "stabilityai/stable-diffusion-xl-base-1.0", torch_dtype=torch.float16,
            variant="fp16", use_safetensors=True).to(DEVICE)
    pipe = _cache["sdxl"]
    for i, p in enumerate(out_paths):
        img = pipe(full, negative_prompt=NEG, num_inference_steps=steps,
                   generator=torch.Generator("cpu").manual_seed(seed + i)).images[0]
        img.save(p)
    return out_paths


def remove_background(in_path, out_path):
    from hy3dgen.rembg import BackgroundRemover
    if "rembg" not in _cache:
        _cache["rembg"] = BackgroundRemover()
    img = Image.open(in_path).convert("RGB")
    _cache["rembg"](img).save(out_path)
    return out_path


def image_to_mesh(nobg_path, out_glb, seed=0, quality="high", multiview=None):
    """Hunyuan3D-2 shape generation on Apple GPU. quality: draft|high|ultra."""
    from hy3dgen.shapegen import Hunyuan3DDiTFlowMatchingPipeline
    key = "hy3d"
    if key not in _cache:
        _cache[key] = Hunyuan3DDiTFlowMatchingPipeline.from_pretrained(
            "tencent/Hunyuan3D-2", subfolder="hunyuan3d-dit-v2-0",
            device=DEVICE, dtype=torch.float16)
    steps, octree = {"draft": (30, 256), "high": (50, 380), "ultra": (60, 512)}[quality]
    img = Image.open(nobg_path)
    mesh = _cache[key](image=img, num_inference_steps=steps, octree_resolution=octree,
                       num_chunks=20000, generator=torch.manual_seed(seed),
                       output_type="trimesh")[0]
    mesh.export(out_glb)
    return out_glb


# ----------------------------------------------------------------- memory management
# 64 GB unified memory is shared by the CPU, GPU and every model. SDXL (~7 GB) and the
# Hunyuan shape model (~6 GB) can stay loaded together, but the texture painter needs ~38 GB,
# so everything is unloaded before it runs. It runs as a separate process and frees all
# of its memory when it exits.

def unload(*names):
    """Free cached models (all if no names given) and return memory to the OS."""
    import gc
    for k in (names or list(_cache)):
        _cache.pop(k, None)
    gc.collect()
    if torch.backends.mps.is_available():
        torch.mps.empty_cache()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()


HY3D_MLX = os.path.abspath(os.path.expanduser(os.environ.get("HY3D_MLX_DIR", os.path.join(os.path.dirname(__file__), "vendor", "Hunyuan3D-MLX"))))


def _mlx_binary():
    for p in (".xcbuild/Build/Products/Release/hy3d", ".build/release/hy3d"):
        b = os.path.join(HY3D_MLX, p)
        lib = os.path.join(os.path.dirname(b), "mlx-swift_Cmlx.bundle/Contents/Resources/default.metallib")
        if os.path.exists(b) and os.path.exists(lib):
            return b
    return None


def texture_available():
    return _mlx_binary() is not None


def texture_mesh(mesh_glb, image_png, out_glb, timeout=900):
    """Real AI texturing (Hunyuan paint, MLX port) on Apple Silicon. ~4 min, ~38 GB peak."""
    b = _mlx_binary()
    if not b:
        raise RuntimeError("Mac texture painter not built yet (run scripts/setup_worker_mac.sh).")
    # the painter runs with cwd=its own folder, so every path must be absolute
    mesh_glb, image_png, out_glb = (str(Path(x).resolve()) for x in (mesh_glb, image_png, out_glb))
    unload()
    # UV unwrapping stalls on 700k+ face AI meshes; a 50k-face copy is plenty for a colour preview
    # (the print file keeps the full-detail mesh).
    import trimesh
    lo = str(out_glb) + ".lo.glb"
    m = trimesh.load(str(mesh_glb), force="mesh")
    if len(m.faces) > 60000:
        m = m.simplify_quadric_decimation(face_count=50000)
    m.export(lo)
    r = subprocess.run([b, "paint", lo, str(image_png), "-o", str(out_glb),
                        "--weights", os.path.join(HY3D_MLX, "weights/paint-root"), "--model", "pbr"],
                       capture_output=True, text=True, timeout=timeout, cwd=HY3D_MLX)
    os.unlink(lo)
    if r.returncode != 0 or not os.path.exists(out_glb):
        raise RuntimeError("Texture paint failed: " + (r.stderr or r.stdout)[-800:])
    return out_glb


def texture_mesh_cuda(mesh_glb, image_png, out_glb):
    """Upstream Hunyuan3D-2 texture painter (NVIDIA GPUs only)."""
    import trimesh
    from hy3dgen.texgen import Hunyuan3DPaintPipeline
    if "paint" not in _cache:
        _cache["paint"] = Hunyuan3DPaintPipeline.from_pretrained("tencent/Hunyuan3D-2")
    m = trimesh.load(str(mesh_glb), force="mesh")
    if len(m.faces) > 60000:
        m = m.simplify_quadric_decimation(face_count=50000)
    out = _cache["paint"](m, image=Image.open(image_png))
    out.export(out_glb)
    return out_glb
