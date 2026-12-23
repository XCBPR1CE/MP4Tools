# MP4Tools

[中文说明](README_ZH.md) | [English documentation](README_EN.md)

A general-purpose MP4 toolkit built on ffmpeg / ffprobe, with both a command line and an
interactive menu: WebP → MP4, resize, speed change, motion-compensated frame interpolation
(`minterpolate`), audio-track extract / remove / mux, and media information.
All Chinese prompts and comments in the source are paired with English translations.
Frame interpolation prefers the GPU: when the local ffmpeg carries the Vulkan optical-flow filter
`fruc_vulkan`, motion estimation and synthesized frames run on the GPU while decoding and encoding
stay on the CPU; otherwise it falls back to CPU `minterpolate` automatically.

基于 ffmpeg / ffprobe 的视频处理小工具，提供命令行与交互式菜单：WebP 转 MP4、调分辨率、变速、
光流补帧（minterpolate）、音轨提取 / 移除 / 合并、查看媒体信息。源码中所有中文提示与注释均紧邻
英文译文。补帧优先使用 GPU：本机 ffmpeg 带 Vulkan 光流滤镜 `fruc_vulkan` 时，运动估计与中间帧合成在
显卡上完成，解码与编码留在 CPU；不可用时自动回退纯 CPU 的 `minterpolate`。

## 项目结构 / Project layout

```
MP4Tools/
├── README.md                   # this overview (中文 / English)
├── README_ZH.md                # 中文说明文档
├── README_EN.md                # English documentation
├── mp4tool.py                  # CLI entry point (forwards to the mp4tool package)
└── mp4tool/
    ├── __init__.py             # package info and version
    ├── __main__.py             # python -m mp4tool entry point
    ├── utils.py                # resolution parsing, mp4 file collection
    ├── core.py                 # ffmpeg / ffprobe wrappers, filter and command assembly
    ├── webp.py                 # WebP → MP4 (Pillow + imageio, no ffmpeg required)
    ├── cli.py                  # argparse builder, dispatch, interactive entry
    ├── interact.py             # interactive menu and per-feature parameter wizards
    ├── validate.py             # input validation: syntax / bounds / dangerous operations
    ├── gpu.py                  # Vulkan optical-flow interpolation (fruc_vulkan) probe and device selection, CPU fallback
    └── ops/
        ├── __init__.py         # re-exports the cmd_* functions
        ├── ops_webp.py         # webp subcommand
        ├── ops_resize.py       # resize subcommand
        ├── ops_speed.py        # speed subcommand
        ├── ops_interpolate.py  # interpolate subcommand (motion-compensated frame interpolation)
        ├── ops_audio.py        # audio subcommand (extract / remove / mux)
        ├── ops_info.py         # info subcommand
        └── ops_help.py         # help subcommand
```

> Note: an older version of this tree listed the interpolation file as `ops_interact.py`; the
> real file is `ops_interpolate.py`. This revision also adds `validate.py`, `gpu.py`,
> `README_ZH.md` and `README_EN.md`.

## Quick start / 快速开始

```bash
pip install pillow imageio numpy     # optional, only for the webp subcommand
python mp4tool.py                    # interactive menu / 交互式菜单
python mp4tool.py --help             # all subcommands / 查看全部子命令
python mp4tool.py interpolate input.mp4 --fps 60 --quality quality
```

Requirements: Python 3.8+ and ffmpeg / ffprobe on `PATH` (`webp` and `help` do not need ffmpeg).
See [README_ZH.md](README_ZH.md) and [README_EN.md](README_EN.md) for full documentation.
