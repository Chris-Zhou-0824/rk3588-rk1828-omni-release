# 使用与授权说明

此仓库仅包含应用侧代码、网页、脚本和文件校验清单。仓库访问权限不代表取得任何 SDK、模型或商用分发许可。交付方与使用方应分别确认其使用和分发范围。

- 模型基于 [OpenBMB MiniCPM-o 4.5](https://huggingface.co/openbmb/MiniCPM-o-4_5)，该模型卡列明 Apache-2.0。企业网盘提供的是为双 RK1828 转换的模型，使用和再分发时请保留原始许可、声明及改动说明。
- 板端需要与硬件匹配的 Rockchip 驱动、固件、RKNN3 运行环境、RGA 和 MPP。运行包和板端 BSP 各组件按各自条款使用。
- RK Audio HCI 与 RockTTS V1 的 SDK、头文件、动态库、参数、模型、词典、授权配置与许可证均由客户自行取得。仓库和网盘运行包均不提供这些内容。`app/hci.py`、`app/tts_adapter.cc` 和 `configure_audio.py` 仅用于对接客户已授权的环境。
- 视频链路依赖 GStreamer，板端运行包中的 `libgstnice.so` 来自 Debian 的 [gstreamer1.0-nice](https://packages.debian.org/bullseye/gstreamer1.0-nice)，[对应的 libnice 源码与版权说明](https://sources.debian.org/src/libnice/0.1.16-1/)。请保留实际分发版本的许可和版权说明。
- 请仅在获准使用摄像头和麦克风的场合运行现场模式。网页访问密钥、企业网盘提取码和板端许可证用途各不相同。板端凭证与网页控制密钥不得随交付文件传播。
