# Blender-SML on Apple Silicon — Metal build profile

This fork builds natively for Apple Silicon with the **Metal framework** as
the only GPU path. Everything that touches the GPU — the viewport and EEVEE
(`source/blender/gpu/metal`, 50 files), Cycles (`intern/cycles/device/metal`,
MetalRT hardware ray tracing on M3 and newer), OpenImageDenoise (Accelerate /
Metal) and the compositor — goes through Metal; OpenGL is compiled out on
macOS (`WITH_OPENGL_BACKEND` is forced OFF in the root `CMakeLists.txt`).

The profile lives in `build_files/cmake/config/blender_apple_silicon.cmake`
and is reachable as **`make apple_silicon`**.

## What the profile sets

| Area | Setting | Effect |
|---|---|---|
| GPU backend | `WITH_METAL_BACKEND=ON`, `WITH_VULKAN_BACKEND=OFF` | Metal-only `GPU` module; shaders compiled by the Metal shader compiler at run time and cached |
| Cycles | `WITH_CYCLES_DEVICE_METAL=ON`, CUDA/OptiX/HIP/oneAPI OFF | Metal compute kernels only; MetalRT chosen at run time on M3+ |
| Denoise / BVH | `WITH_OPENIMAGEDENOISE=ON`, `WITH_CYCLES_EMBREE=ON` | OIDN uses BNNS/Metal, Embree uses NEON via sse2neon |
| CPU codegen | `WITH_APPLE_SILICON_CPU=native` → `-mcpu=native` | Clang schedules for the build machine's cores (M5 Pro here); set `apple-m1` for a binary that runs on every Apple Silicon Mac, or `""` for the stock arm64 baseline |
| LTO | `WITH_APPLE_LTO=ON` → `-flto=thin` + `-cache_path_lto`, executable linked with `-export_dynamic` | Cross-module inlining across Blender's ~300 static libraries; incremental relinks reuse `lto.cache`. `-export_dynamic` keeps the embedded CPython API exported (LTO would otherwise drop the functions only Python's extension modules use, breaking `import math`) |
| Build speed | `WITH_UNITY_BUILD=ON`, `WITH_COMPILER_CCACHE=ON`, Ninja | Fewer translation units, cached rebuilds |
| Baseline | `CMAKE_OSX_ARCHITECTURES=arm64`, deployment target 11.2 (upstream) | No x86_64 / universal slices |

The two new options are declared in `CMakeLists.txt` (Apple + arm64 only)
and applied in `build_files/cmake/platform/platform_apple.cmake` right after
the stock `-O2 -mdynamic-no-pic` release flags, so they compose with any
other config (`make release BUILD_CMAKE_ARGS="-DWITH_APPLE_SILICON_CPU=apple-m4"`).

Clang on this machine accepts `-mcpu=native`, `apple-m4` and `apple-m5`
(Apple clang 21, Command Line Tools 27 — no full Xcode needed; the CMake
platform file handles the CLT-only case).

## Build

```
# once: toolchain + precompiled libraries (git-lfs submodule lib/macos_arm64)
brew install cmake ninja ccache git-lfs
python3 build_files/utils/make_update.py --no-blender     # libs only, leaves the checkout alone

# build (Ninja, ccache, ThinLTO) into ../build_darwin_apple_silicon
make apple_silicon

# manual equivalent
cmake -C build_files/cmake/config/blender_apple_silicon.cmake -G Ninja -S . -B ../build_darwin_apple_silicon
cmake --build ../build_darwin_apple_silicon --target install
```

Output: `../build_darwin_apple_silicon/bin/Blender.app`. The blender-mcp
server (`mcp-plugins/blender-mcp`) finds it automatically.

## Verify Metal is in use

```
../build_darwin_apple_silicon/bin/Blender.app/Contents/MacOS/Blender --background --python-expr '
import bpy, gpu
print("GPU backend :", gpu.platform.backend_type_get(), gpu.platform.renderer_get())
p = bpy.context.preferences.addons["cycles"].preferences
print("Cycles Metal:", [(d.name, d.type) for d in p.get_devices_for_type("METAL")])'
```

Expected: `GPU backend : METAL Apple M5 Pro` and one `METAL` Cycles device.
`blender_status` from the MCP server reports the same fields. The
`--debug-gpu` flag prints Metal shader compilation, `--debug-cycles` the
kernel/MetalRT selection.

## Tuning notes

* `-mcpu=native` binaries are **not portable** to older cores (a build on
  an M5 will crash on an M1). Use `WITH_APPLE_SILICON_CPU=apple-m1` for
  distribution builds.
* ThinLTO roughly doubles link time and memory for the final `Blender`
  executable; turn `WITH_APPLE_LTO` OFF for quick iteration builds
  (`make apple_silicon BUILD_CMAKE_ARGS="-DWITH_APPLE_LTO=OFF"`).
* Cycles Metal kernels are compiled on first use and cached under
  `~/Library/Caches/Blender`; the first render after a rebuild is slower.
* `make apple_silicon developer` adds tests + asserts on top of the profile.

## Source changes made for this profile (2026-09-25)

| File | Change | Why |
|---|---|---|
| `CMakeLists.txt` | `WITH_APPLE_SILICON_CPU`, `WITH_APPLE_LTO` options + config summary lines | Per-core tuning and ThinLTO as opt-in knobs |
| `build_files/cmake/platform/platform_apple.cmake` | Applies `-mcpu=` / `-flto=thin` on arm64; links the executable with `-export_dynamic` under LTO | Without `-export_dynamic`, ThinLTO dropped the embedded CPython API that the bundled Python's extension modules resolve against the executable (`import math` failed with `symbol not found: __PyLong_GCD`) |
| `build_files/cmake/config/blender_apple_silicon.cmake`, `GNUmakefile` | The profile and the `make apple_silicon` target | |
| `source/blender/nodes/sysml/CMakeLists.txt` | Installs `sml2c` / `sysml-stdlib` into `Blender.app/Contents/MacOS/` on macOS | `BKE_appdir_program_dir()` is the bundle's `MacOS/` dir, not the install prefix root; the old rule tried `/usr/local/` |
| `intern/cycles/util/path.cpp` | `path_cache_get()` initialises its cache path with a function-local static | The lazily-assigned global was racy: the Metal `ShaderCache` compiles kernels from several threads at once and a torn `std::string` reached `[NSURL fileURLWithPath:nil]` in `MetalKernelPipeline::compile`, crashing the GUI on the first Cycles render (headless runs never hit it) |

Verified on 2026-09-25: `gpu.platform.backend_type_get() == 'METAL'`, Cycles
device `Apple M5 Pro (GPU - 16 cores)` / `METAL`, a Cycles render and the
SysML import both driven through blender-mcp's live bridge.
