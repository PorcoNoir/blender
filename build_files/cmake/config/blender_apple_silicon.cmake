# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-2.0-or-later

# Apple Silicon (arm64) build tuned for the Metal framework — the blender-sml
# fork's macOS profile. Starts from the release configuration and then:
#
#   * Metal is the only GPU backend (WITH_OPENGL_BACKEND is already forced OFF
#     on macOS in the root CMakeLists) and Cycles' Metal device is on, so the
#     viewport (EEVEE / Workbench), compositor and Cycles all run on Metal;
#     Cycles picks MetalRT hardware ray tracing at run time on M3+ GPUs.
#   * Code generation is tuned for the build machine's cores
#     (-mcpu=native) — set WITH_APPLE_SILICON_CPU=apple-m1 for a portable
#     binary, or "" to keep the stock arm64 baseline.
#   * ThinLTO is on (WITH_APPLE_LTO) for cross-module inlining across
#     Blender's static libraries; unity builds cut compile time.
#   * OpenImageDenoise uses the Accelerate/BNNS and Metal paths in the
#     precompiled library, Embree runs on NEON via sse2neon.
#
# Usage:
#   make apple_silicon            (adds ninja + ccache automatically; see GNUmakefile)
#   cmake -C build_files/cmake/config/blender_apple_silicon.cmake -G Ninja -S . -B ../build_darwin
#   cmake --preset apple-silicon-release   (CMakePresets.json)

include("${CMAKE_CURRENT_LIST_DIR}/blender_release.cmake")

if(NOT APPLE)
  message(FATAL_ERROR "blender_apple_silicon.cmake is a macOS-only configuration")
endif()
# Force the arm64 slice; the platform file otherwise picks the host arch.
set(CMAKE_OSX_ARCHITECTURES "arm64" CACHE STRING "" FORCE)

# --- GPU: Metal everywhere -------------------------------------------------
set(WITH_METAL_BACKEND            ON  CACHE BOOL "" FORCE)
set(WITH_VULKAN_BACKEND           OFF CACHE BOOL "" FORCE)
set(WITH_CYCLES                   ON  CACHE BOOL "" FORCE)
set(WITH_CYCLES_DEVICE_METAL      ON  CACHE BOOL "" FORCE)
set(WITH_CYCLES_EMBREE            ON  CACHE BOOL "" FORCE)
set(WITH_OPENIMAGEDENOISE         ON  CACHE BOOL "" FORCE)
# No NVIDIA / AMD / Intel kernels on macOS.
set(WITH_CYCLES_DEVICE_CUDA       OFF CACHE BOOL "" FORCE)
set(WITH_CYCLES_DEVICE_OPTIX      OFF CACHE BOOL "" FORCE)
set(WITH_CYCLES_DEVICE_HIP        OFF CACHE BOOL "" FORCE)
set(WITH_CYCLES_DEVICE_HIPRT      OFF CACHE BOOL "" FORCE)
set(WITH_CYCLES_DEVICE_ONEAPI     OFF CACHE BOOL "" FORCE)
set(WITH_CYCLES_CUDA_BINARIES     OFF CACHE BOOL "" FORCE)
set(WITH_CYCLES_HIP_BINARIES      OFF CACHE BOOL "" FORCE)
set(WITH_CYCLES_ONEAPI_BINARIES   OFF CACHE BOOL "" FORCE)

# --- CPU code generation ---------------------------------------------------
set(WITH_APPLE_SILICON_CPU        "native" CACHE STRING "" FORCE)
set(WITH_APPLE_LTO                ON  CACHE BOOL "" FORCE)
set(WITH_COMPILER_SIMD            ON  CACHE BOOL "" FORCE)
set(WITH_CPU_CHECK                OFF CACHE BOOL "" FORCE)
set(CMAKE_BUILD_TYPE              Release CACHE STRING "" FORCE)

# --- build speed -----------------------------------------------------------
set(WITH_UNITY_BUILD              ON  CACHE BOOL "" FORCE)
set(WITH_COMPILER_CCACHE          ON  CACHE BOOL "" FORCE)

# --- not applicable / not wanted on this profile ---------------------------
set(WITH_LEGACY_MACOS_X64_LINKER  OFF CACHE BOOL "" FORCE)
set(WITH_BUILDINFO                ON  CACHE BOOL "" FORCE)
