# Third-party software, models and services

PrintStudio's own code is MIT. Nothing below is redistributed in this repository. It is downloaded when
you build or first run the software, under its own terms. You are responsible for complying with them,
especially for commercial use.

| Component | Used for | License / terms |
|---|---|---|
| [Hunyuan3D-2](https://github.com/Tencent-Hunyuan/Hunyuan3D-2) (code + weights) | local image → 3D, texture (CUDA) | Tencent Hunyuan 3D 2.0 Community License: **not licensed in the EU, UK or South Korea**; additional terms above 1M monthly active users; acceptable-use policy |
| [Hunyuan3D-MLX](https://github.com/ZimengXiong/Hunyuan3D-MLX) | local texture painting on Apple Silicon | MIT (Swift code); weights keep the Hunyuan license |
| [Stable Diffusion XL base 1.0](https://huggingface.co/stabilityai/stable-diffusion-xl-base-1.0) | local design images | CreativeML Open RAIL++-M |
| [PrusaSlicer](https://github.com/prusa3d/PrusaSlicer) | slicing (installed from Debian in the Docker image) | AGPL-3.0, invoked as a separate program |
| [rembg](https://github.com/danielgatis/rembg) + IS-Net model | background removal | MIT / Apache-2.0 |
| [CadQuery](https://github.com/CadQuery/cadquery) | exact-size parts | Apache-2.0 |
| trimesh, PyMeshLab (GPL-3.0), manifold3d, SciPy, scikit-image, Gradio, SQLAlchemy | mesh processing, UI, DB | respective open-source licenses |
| Anthropic Claude API, Google Gemini API / Vertex AI, Tripo3D API | cloud providers | each provider's commercial terms. Check output-ownership and usage terms before selling |

The order brief screens orders for obviously copyrighted or trademarked characters. That is a helper,
not legal advice: you remain responsible for what you print and sell.
