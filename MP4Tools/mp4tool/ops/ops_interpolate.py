"""interpolate 子命令：光流法补帧（CPU minterpolate / GPU fruc_vulkan）。
interpolate subcommand: frame interpolation with motion compensation
(CPU minterpolate or GPU fruc_vulkan).

设计目标 / Design goal:
  * 补帧（运动估计与中间帧合成）尽量交给 GPU：ffmpeg 带 Vulkan 光流滤镜
    fruc_vulkan 时，用 `hwupload -> fruc_vulkan -> hwdownload` 在显卡上补帧。
    Motion estimation and intermediate-frame synthesis go to the GPU when the
    local ffmpeg has the Vulkan optical-flow filter `fruc_vulkan`
    (`hwupload -> fruc_vulkan -> hwdownload`).
  * 解码与编码留在 CPU（libx264）。
    Decoding and encoding stay on the CPU (libx264).
  * GPU 滤镜不可用或运行失败时，自动回退到纯 CPU 的 minterpolate 方案。
    When the GPU filter is unavailable or fails, fall back to the CPU
    minterpolate path automatically.
"""
import os
import subprocess
import sys

from ..core import has_audio, run
from .. import gpu
from .. import validate as V


def _build_minterpolate_filter(target_fps, quality="balanced"):
    """按质量档位拼 CPU minterpolate 滤镜。
    Build the CPU minterpolate filter for the requested quality tier.

    quality:
      fast     -> 快速/低质量（适合预览）/ fast, low quality (good for previews)
      balanced -> 默认 / default
      quality  -> 慢，但小色块更稳定、边缘更干净 / slow, stable on small colour
                  patches and cleaner edges
    """
    base = f"minterpolate=fps={target_fps}:mi_mode=mci:mc_mode=aobmc"
    base += ":me_mode=bilat:scd=fdiff"
    if quality == "fast":
        base += ":me=epzs:vsbmc=0:search_param=16"
    elif quality == "quality":
        # 算法修复 / algorithm fix:
        # 原档位用 UMH + 可变块 (vsbmc=1)。UMH 没有时域运动矢量预测，平坦的
        # 小色块在相邻帧对里可能各自落到不同的局部最优，表现为逐帧“抽搐”；
        # 同时 vsbmc 会逐帧改变块划分，边界像素归属来回跳动。
        # 现改为 EPZS（用前两帧同位块做时域预测，运动矢量更连续）+
        # 固定 8x8 块（mb_size=8，小色块分到自己的运动矢量）+
        # 关闭可变块划分（vsbmc=0，块边界稳定）。
        # The old tier used UMH + variable blocks (vsbmc=1). UMH has no
        # temporal motion-vector prediction, so a flat small colour patch can
        # land in a different local minimum for every frame pair, which shows
        # up as frame-to-frame "twitching"; vsbmc also changes the block
        # partition per frame, making edge pixels jump between neighbours.
        # Use EPZS (temporal prediction from collocated blocks of the previous
        # frames, more coherent motion), fixed 8x8 blocks (mb_size=8, small
        # patches get their own vector) and vsbmc=0 (stable block boundaries).
        base += ":me=epzs:mb_size=8:vsbmc=0:search_param=32"
    else:  # balanced
        base += ":me=epzs:vsbmc=1:search_param=32"
    base += ",setsar=1"
    return base


# 质量档位 → fruc_vulkan 选项 / quality tier -> fruc_vulkan options
# perf: slow=最高质量（默认）/ medium / fast；grid 越小越精细（越慢），
# auto = 设备支持的最细网格。NVIDIA 光流引擎只支持 1/2/4 网格
# （支持掩码 0x7，grid=8 会被拒绝），所以 fast 用 4 而不是 8。
# perf: slow = best quality (default) / medium / fast; a smaller grid is finer
# and slower; auto = the finest grid the device supports. NVIDIA's optical-flow
# engine only supports 1/2/4 grids (supported mask 0x7; grid=8 is rejected), so
# fast uses 4 instead of 8.
_FRUC_TIERS = {
    "fast": ("fast", "4"),
    "balanced": ("medium", "4"),
    "quality": ("slow", "auto"),
}


def _build_fruc_vulkan_filter(target_fps, quality="balanced"):
    """拼 GPU fruc_vulkan 滤镜链：软件帧上传显卡、光流补帧、再下载回内存。
    Build the GPU fruc_vulkan filter chain: upload software frames to the GPU,
    interpolate with optical flow, then download back to system memory."""
    perf, grid = _FRUC_TIERS.get(quality, _FRUC_TIERS["balanced"])
    return (f"format=yuv420p,hwupload,"
            f"fruc_vulkan=fps={target_fps}:perf={perf}:grid={grid},"
            f"hwdownload,format=yuv420p,setsar=1")


def _make_cmd(src, out, vf, args, audio_tail, vulkan_device=None):
    """拼一条补帧 ffmpeg 命令：解码与编码都在 CPU，只有中间滤镜可能用 GPU。
    Build one interpolation ffmpeg command: decoding and encoding stay on the
    CPU; only the filter in the middle may run on the GPU."""
    cmd = ["ffmpeg", "-y"]
    if vulkan_device is not None:
        # 为 hwupload / hwdownload 准备 Vulkan 设备（必须支持光流扩展）
        # set up the Vulkan device for hwupload / hwdownload (needs optical flow)
        cmd += ["-init_hw_device", f"vulkan=vk:{vulkan_device}",
                "-filter_hw_device", "vk"]
    cmd += ["-i", src, "-vf", vf]
    # 编码固定在 CPU：libx264，与旧版本参数一致
    # encoding stays on the CPU: libx264 with the same options as before
    cmd += ["-c:v", "libx264", "-crf", str(args.crf),
            "-preset", args.preset, "-pix_fmt", "yuv420p"]
    # 清掉旋转元数据，避免手机竖拍视频二次旋转
    # drop rotation metadata to avoid double rotation on phone videos
    cmd += ["-metadata:s:v:0", "rotate=0"]
    cmd += list(audio_tail)
    cmd.append(out)
    return cmd


def cmd_interpolate(args):
    try:
        src = V.check_input_file(args.path, V.VIDEO_SUFFIXES)
        fps = V.parse_float(str(args.fps), "帧率", "frame rate", V.MIN_FPS, V.MAX_FPS)
    except V.ValidationError as e:
        print(f"错误 / error: {e}", file=sys.stderr)
        return 1
    if fps <= 0:
        print("错误 / error: 目标帧率必须 > 0 / the target frame rate must be > 0",
              file=sys.stderr)
        return 1
    if args.quality not in ("fast", "balanced", "quality"):
        print(f"错误 / error: 未知质量档位 / unknown quality tier: {args.quality}",
              file=sys.stderr)
        return 1

    base = os.path.splitext(src)[0]
    out = args.output or f"{base}_{fps:g}fps.mp4"
    try:
        # 危险操作校验 / danger check (same file, protected dir, bad suffix)
        out = V.check_output_path(out, source=src,
                                  suffixes=V.OUT_MP4_SUFFIXES, overwrite=True)
    except V.ValidationError as e:
        print(f"错误 / error: {e}", file=sys.stderr)
        return 1
    if os.path.exists(out) and not args.overwrite:
        print(f"输出已存在，跳过 / output exists, skipped: {out} "
              f"(用 / use --overwrite 覆盖 / to overwrite)")
        return 0

    fps_text = f"{fps:g}"
    vf_cpu = _build_minterpolate_filter(fps_text, args.quality)
    print(f"[补帧 / interpolate] {src} -> {fps_text} fps  [{args.quality}]")

    if getattr(args, "no_audio", False) or not has_audio(src):
        audio_tail = ["-an"]
    else:
        # 补帧不改变时长，音频直接复制 / duration is unchanged, so copy audio as-is
        audio_tail = ["-c:a", "copy"]

    attempts = []

    # 1) GPU 补帧：Vulkan 光流滤镜 fruc_vulkan（CPU 解码 → GPU 补帧 → CPU 编码）
    # 1) GPU interpolation: the Vulkan optical-flow filter fruc_vulkan
    #    (CPU decode -> GPU interpolation -> CPU encode)
    dev = gpu.fruc_vulkan_device()
    if dev is not None:
        vf_gpu = _build_fruc_vulkan_filter(fps_text, args.quality)
        attempts.append((
            "GPU 补帧 / GPU interpolation (fruc_vulkan)",
            _make_cmd(src, out, vf_gpu, args, audio_tail, vulkan_device=dev),
        ))
    elif gpu.fruc_vulkan_reason() == "missing":
        print("  本机 ffmpeg 没有 fruc_vulkan 滤镜，使用 CPU / "
              "fruc_vulkan filter not found in ffmpeg, using CPU")
    else:
        print("  Vulkan 光流补帧探测失败，使用 CPU / "
              "Vulkan optical-flow probe failed, using CPU")
        # 打印探测命令的真实报错，便于判断是驱动过旧（缺
        # VK_KHR_maintenance9 / VK_NV_optical_flow）还是设备选错
        # print the real probe error so the user can tell an outdated driver
        # (missing VK_KHR_maintenance9 / VK_NV_optical_flow) from a wrong device
        for err in gpu.fruc_vulkan_errors():
            print(f"  原因 / reason: {err}")
        hint = gpu.fruc_vulkan_hint()
        if hint:
            print(f"  提示 / hint: {hint}")

    # 2) 纯 CPU 补帧（与旧版本一致）
    # 2) pure CPU interpolation (identical to the previous implementation)
    attempts.append((
        "CPU 补帧 / CPU interpolation (minterpolate)",
        _make_cmd(src, out, vf_cpu, args, audio_tail),
    ))

    for label, cmd in attempts:
        try:
            run(cmd)
            print(f"  补帧设备 / interpolation device: {label}")
            print(f"✓ 输出 / output: {out}")
            return 0
        except (subprocess.CalledProcessError, OSError):
            if "CPU" in label:
                raise
            # GPU 方案失败（驱动 / Vulkan 扩展 / 队列缺失等），回退 CPU
            # the GPU attempt failed (driver / Vulkan extension / queue ...):
            # fall back to the CPU path
            print("  ! GPU 补帧失败，自动回退 CPU / "
                  "GPU interpolation failed, falling back to CPU")
    return 0
