"""NVIDIA GPU 补帧（Vulkan 光流滤镜 fruc_vulkan）探测与设备选择。
Detection and device selection for GPU motion interpolation through the
FFmpeg Vulkan optical-flow filter (fruc_vulkan).

设计目标 / Design goal:
  * 补帧（运动估计与中间帧合成）交给 GPU
    motion estimation and intermediate-frame synthesis run on the GPU
  * 解码与编码留在 CPU（libx264）
    decoding and encoding stay on the CPU (libx264)

探测方式 / How it is probed:
  * `ffmpeg -filters` 必须列出 `fruc_vulkan`
    `ffmpeg -filters` must list `fruc_vulkan`
  * 再对每个 Vulkan 设备实跑一次极小的「上传 → fruc_vulkan → 下载」链路，
    确认驱动真的支持 VK_NV_optical_flow / VK_KHR_maintenance9 等扩展；
    全部失败返回 None，并记下简短失败原因供界面打印，调用方回退 CPU。
    A tiny real "upload -> fruc_vulkan -> download" chain is run on each Vulkan
    device to confirm the driver supports VK_NV_optical_flow and
    VK_KHR_maintenance9; when every device fails the function returns None and
    keeps a short failure reason for the UI to print, and callers fall back to
    the CPU path.
"""
import functools
import subprocess

# 常见的 Vulkan 设备序号 / common Vulkan device indices to try
_DEVICE_INDICES = (0, 1, 2, 3)


def _probe(argv, timeout=30):
    """运行探测命令，返回 CompletedProcess；工具缺失或超时返回 None。
    Run a probe command; return CompletedProcess, or None if the tool is
    missing or the call times out."""
    try:
        return subprocess.run(
            argv,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            encoding="utf-8", errors="replace", timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def _listed_names(res):
    """从 ffmpeg 列表输出里取第二列（滤镜 / 编码器名）集合。
    Extract the set of names from the second column of an ffmpeg listing."""
    names = set()
    if res is None or res.returncode != 0:
        return names
    for line in res.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 2:
            names.add(parts[1])
    return names


def _fruc_test(idx):
    """在指定 Vulkan 设备上实跑一次最小的 GPU 补帧链路。
    Run the smallest GPU interpolation chain on the given Vulkan device."""
    # 探测链不要写死 grid=8：NVIDIA 光流引擎只支持 1 / 2 / 4 网格
    # （支持掩码 0x7），写死 8 会被拒绝（"Requested optical flow grid size 8
    # is not supported by the device"）并导致探测误判失败；grid=auto 总是取
    # 设备支持的最细网格。
    # Do not hardcode grid=8 in the probe: NVIDIA's optical-flow engine only
    # supports 1 / 2 / 4 grids (supported mask 0x7), so asking for 8 is rejected
    # ("Requested optical flow grid size 8 is not supported by the device") and
    # the probe would wrongly report failure; grid=auto always picks the finest
    # grid the device supports.
    return _probe([
        "ffmpeg", "-hide_banner", "-loglevel", "error",
        "-init_hw_device", f"vulkan=vk:{idx}",
        "-filter_hw_device", "vk",
        "-f", "lavfi", "-i", "testsrc2=size=128x128:rate=10:duration=0.5",
        "-vf", ("format=yuv420p,hwupload,"
                "fruc_vulkan=fps=20:perf=fast:grid=auto,"
                "hwdownload,format=yuv420p"),
        "-frames:v", "6", "-f", "null", "-",
    ], timeout=60)


def _brief(res):
    """把一次失败探测的 stderr 压成一行短原因，去掉 `[filter @ 0x...]` 前缀。
    Compress the stderr of a failed probe into a short single-line reason and
    strip the `[filter @ 0x...]` prefix."""
    if res is None:
        return "探测命令未运行或超时 / probe did not run or timed out"
    cleaned = []
    for line in res.stderr.splitlines():
        line = line.strip()
        if line.startswith("[") and "]" in line:
            line = line.split("]", 1)[1].strip()
        if line and line not in cleaned:
            cleaned.append(line)
    return " | ".join(cleaned[:3])


@functools.lru_cache(maxsize=1)
def _detect():
    """探测 GPU 补帧设备，返回字典 {"device", "reason", "errors", "hint"}。
    Probe the GPU interpolation device; return a dict
    {"device", "reason", "errors", "hint"}.
      device: 可用的 Vulkan 设备序号或 None / usable Vulkan device index or None
      reason: None、"missing"（ffmpeg 无该滤镜）或 "failed"（滤镜存在但实跑失败）
              None, "missing" (the filter is absent) or "failed" (present but the
              real test run failed)
      errors: "failed" 时的简短 stderr 原因列表（已去重）/ short deduplicated
              stderr reasons when reason == "failed"
      hint:   针对失败原因的双语修复提示，或 None / bilingual repair hint or None
    """
    if "fruc_vulkan" not in _listed_names(
            _probe(["ffmpeg", "-hide_banner", "-filters"])):
        return {"device": None, "reason": "missing", "errors": [], "hint": None}
    errors = []
    for idx in _DEVICE_INDICES:
        res = _fruc_test(idx)
        if res is not None and res.returncode == 0:
            return {"device": idx, "reason": None, "errors": [], "hint": None}
        # 该序号不存在（No such device）说明后面不会再有设备，提前结束探测，
        # 避免在界面上打印一串 "Unable to find device with index N" 的噪声。
        # "No such device" means no further devices exist; stop probing early
        # so the UI is not flooded with "Unable to find device with index N".
        if res is not None and ("Unable to find device with index" in res.stderr
                                or "No such device" in res.stderr):
            if idx == 0:
                detail = _brief(res)
                if detail and detail not in errors:
                    errors.append(detail)
            break
        detail = _brief(res)
        if detail and detail not in errors:
            errors.append(detail)
    hint = None
    if "maintenance9" in " ".join(errors).lower():
        hint = ("NVIDIA 驱动过旧，缺少 VK_KHR_maintenance9；请更新驱动"
                "（最新 Game Ready/Studio 或 Vulkan 开发者 beta 驱动）/ "
                "outdated NVIDIA driver (missing VK_KHR_maintenance9); "
                "update the NVIDIA driver")
    return {"device": None, "reason": "failed", "errors": errors, "hint": hint}


def fruc_vulkan_device():
    """返回实测可用的 Vulkan 设备序号；不可用时返回 None。
    Return the Vulkan device index that passed the real test, or None when
    GPU interpolation is unavailable."""
    return _detect()["device"]


def fruc_vulkan_reason():
    """返回 GPU 补帧不可用的原因（"missing" / "failed"）；可用时返回 None。
    Return why GPU interpolation is unavailable ("missing" / "failed"), or None
    when it is available."""
    return _detect()["reason"]


def fruc_vulkan_errors():
    """返回实跑失败时的简短错误原因列表（已去重）；可用或缺少滤镜时为空。
    Return the short error reasons from the failed real test run
    (deduplicated); empty when the device is usable or the filter is missing."""
    return list(_detect()["errors"])


def fruc_vulkan_hint():
    """返回针对失败的修复提示（如驱动过旧）；没有提示时返回 None。
    Return a repair hint for a failed probe (e.g. an outdated driver), or None."""
    return _detect()["hint"]


def available():
    """是否存在可用的 GPU 补帧设备。
    Whether a usable GPU interpolation device exists."""
    return fruc_vulkan_device() is not None
