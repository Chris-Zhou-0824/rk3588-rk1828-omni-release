# MiniCPM-o 4.5 音视频对话 Demo

在 RK3588 和两颗 RK1828 上运行 MiniCPM-o 4.5。此版本仅提供一套测试配置，使用内部 RoPE、4096 槽循环 KV 缓存和 RockTTS V1 分段播报。模型直接接收音频和可选图像，网页只显示 AI 回答。推理在板端完成，无需云端 API。

| 目标 | 入口 | 需要客户提供的资源 |
| --- | --- | --- |
| 将自己的音频、图像或视频帧送入模型，拿到增量文字 | `bash start.sh example` 或 `app/model.py` | 板端 BSP、双卡、模型和运行包，无需 HCI 或 TTS |
| 验证网页和 H.264 视频通路 | `bash start.sh --video-test` | 板端视频运行环境和运行包，使用动态测试图 |
| 用实物摄像头、阵列麦克风和喇叭全双工对话 | `bash start.sh` | 上述环境、匹配的板卡与外设、已授权的 RK HCI 和 RockTTS V1 |

## 1. 取得匹配的文件

GitHub 保存应用代码、部署脚本、接口示例、网页和校验清单。模型与 ARM64 运行程序在 [联想企业网盘下载](https://console.box.lenovo.com/l/d5GAK1)，提取码为 `qdek`。

此链接于 2026 年 12 月 28 日创建，分享页当时显示约 30 天后到期。请以网盘页面为准。若已失效，请联系交付方获取本版本的新链接。

打开 `MiniCPM-o 4.5 / release-c53`，此目录对应 [v0.1.0-rc.1](https://github.com/Chris-Zhou-0824/rk3588-rk1828-omni-release/releases/tag/v0.1.0-rc.1)。将以下 **6 个文件** 放在板端同一目录，保留文件名，无需手工合并或解压。也可下载整个 `release-c53` 目录。若网盘将目录打包为 ZIP，请先解开外层 ZIP，将包含 `part00` 的目录传给 `install.sh`。网盘内另附校验清单和 `notices` 第三方声明。

~~~text
miniav-rk3588-arm64.tar.gz
minicpmo45-rknn.tar.part00
minicpmo45-rknn.tar.part01
minicpmo45-rknn.tar.part02
minicpmo45-rknn.tar.part03
minicpmo45-rknn.tar.part04
~~~

五个模型分卷合计约 7.02 GiB，包含双段语言模型、词表、嵌入、音频编码器和视觉编码器。运行包提供本版本的推理引擎、流式编码程序、视频程序、音频辅助组件和 GStreamer nice 插件。文件名 `sage_apm` 是公共音频编码程序的历史名称，随包仅提供 MiniCPM-o 4.5 这一套权重。请先阅读 [使用与授权说明](NOTICE.md)。

### 参考环境

- RK3588 ROBOTIC EVB V11，Debian 11 ARM64，Linux 6.1.172，双 RK1828 PCIe，使用匹配的 RKNN3 1.2.0 驱动、固件和运行环境。脚本不改写固件或系统库。
- Python 3.9、NumPy、Pillow、Bash、GNU coreutils、tar、gzip、util-linux、ALSA 工具。现场模式还需 g++、Python GI、GStreamer 的 WebRTC、SDP、App、H.264、RTP、libnice 依赖和 BSP 提供的 RGA、MPP。
- 现场模式使用 `/dev/video62`、RK730 声卡 0、8 路麦克风和 2 路回采。运行账户需有设备、`/run/lock`、`/dev/shm` 和创建网络命名空间的权限。参考板上用 root 运行。连接不同声卡或阵列时先接入文件模式，再按硬件适配采集和播放，保留功放路由检查。
- 建议初始预留 18 GiB 以上可用存储，另计客户的音频 SDK。下载后安装目标分区至少再留 8 GiB。解压请使用支持 Linux 执行权限的本地文件系统。

## 2. 安装与检查

取得对应版本的源代码，解压到可写的新目录，在该目录执行以下命令。下文带示例的路径与局域网地址请换成实际值。

~~~bash
bash install.sh /opt/miniav-downloads
bash check.sh
~~~

安装脚本先用 [SHA256SUMS](checksums/SHA256SUMS) 校验所有分卷，再合并解包，并比对 21 项模型文件和 8 项运行文件。已有安装会被拒绝覆盖。可随时执行 `bash check.sh --verify` 重新校验。SHA-256 用于确认文件与该版本一致，请从可信渠道取得代码和清单。

`bash check.sh` 检查完整演示所需设备和依赖，不启动录放。仅使用文件接口时可以跳过现场摄像头、声卡和 GStreamer 的检查。如果 PCIe 枚举地址不同，请先用 `lspci -D` 确认两颗卡，然后在启动程序的同一个终端设置并保留以下变量。

~~~bash
export MINIAV_FIRST=0002:21:00.0
export MINIAV_SECOND=0004:41:00.0
~~~

## 3. 接入自己的音视频

~~~bash
bash start.sh example /opt/samples/question.wav
bash start.sh example /opt/samples/question.pcm --rgb /opt/samples/frame.rgb
~~~

音频为 16 kHz 单通道、有符号 16 位小端 PCM，支持无压缩 WAV 或裸 PCM。图像为 448 × 448 RGB888 行优先裸数据，共 602112 字节。可用以下命令将一张常规图片转为示例输入。

~~~bash
python3 -c 'from PIL import Image, ImageOps; from pathlib import Path; Path("frame.rgb").write_bytes(ImageOps.fit(Image.open("photo.jpg").convert("RGB"), (448,448)).tobytes())'
~~~

命令行示例只在首个单元送入这张图，语音尾块补零，随后最多补 12 个静音单元等待回答，可用 `--tail` 调整。标准输出逐行给出 JSON 事件，驱动诊断在标准错误输出。运行示例时不要同时启动其他推理任务。

### 自定义连续输入

[MiniAV](app/model.py) 支持连续调用。将以下示例放在仓库根目录执行，用自己的同步采集逻辑提供 `units`。每个单元包括 32000 字节的一秒 PCM 和一张与该秒对齐的 RGB 图像，图像可为 `None`。

~~~python
import sys
sys.path.insert(0, "app")
from model import MiniAV

def infer(units):
    with MiniAV(video=True) as model:
        for pcm, rgb in units:
            event = model.step(pcm, rgb)
            if event["cancel"]:
                # 此处也应停止客户自己的播放队列。
                print("已取消当前回答")
            elif event["text_delta"]:
                print(event["text_delta"], end="", flush=True)
            if event["end"]:
                print()
            if event["reset_required"]:
                model.reset()
~~~

同一会话须在一个线程顺序调用。仅音频时可用 `MiniAV(video=False)`。模型在 `listen` 时可能没有文字，请继续供给实际音频或文件尾部静音，直到回答结束。只追加 `text_delta`，根据 `cancel` 丢弃旧队列。事件中的 `kv` 是逻辑位置，超过 4096 并不表示需要清空。物理 KV 循环复用，接近 16384 的位置边界或出现需要重建的状态时按 `reset_required` 重置。重置会丢失上文。打开全新会话时应允许模型加载时间。

## 4. 配置本机授权音频组件

只做模型接入可跳过本节。完整现场对话需要客户自行取得两套 SDK 及本机授权。不要将安装后的目录打包转发。参考目录结构如下。

~~~text
<客户 HCI depends>/
  lib/aarch64/librk_audio_hci.so
  para/                         # rk_audio_hci.json、rk_audio_hci.cfg、S3 参数及模型
<客户 RockTTS V1 ARM64>/
  include/                      # rockx.h、rockx_builder.h、rockx_module.h 等
  lib/                          # librocktts、librockx2、librockx_modules、librknnrt
  data/models/
  data/frontend_dicts/
  demo/rockx_auth_config.json   # 原始授权配置，包含一个 tts 模块
~~~

将四个路径替换为目标板上的实际文件，完成安装后请勿移动当前目录。脚本在板端编译应用侧适配器，并复制运行所需的本机依赖，许可证仅按路径引用。请确保相应授权允许在该设备上使用。

~~~bash
python3 -B configure_audio.py \
  --hci /opt/vendor/hci/depends \
  --tts /opt/vendor/rocktts-v1/arm64 \
  --hci-license /opt/licenses/audio.lic \
  --tts-license /opt/licenses/tts.lic
bash check.sh --audio
~~~

自检用全零数据测试 HCI，合成一句短语并在内存中检查 PCM，无需现场录音或外放。参考配置关闭唤醒、命令识别、声纹和 AIBF，使用 8+2 阵列、回采、应用层端点检测与打断控制。附近其他人说话仍可能触发打断。

## 5. 启动现场演示

请在受信任的隔离局域网测试。以下地址为示例，须换成板端网卡实际的私有 IPv4 地址。默认只绑定板端回环地址。控制页采用 HTTP，请勿暴露到互联网。

~~~bash
bash start.sh --bind 192.168.1.100 --port 8765
~~~

1. 复制终端打印的**完整访问地址**到同一局域网内的 Chrome 或 Edge，保留 `#` 后的临时访问密钥。密钥可以控制现场设备，切勿放进文档、截图或网盘。
2. 点击“开始对话”并确认开启外设，等待界面进入聆听状态。画面来自板端摄像头，录音和外放也在板端完成。网页只传视频和字幕。
3. 可先问“九加九等于几”，再把物体放在镜头前问“我手里拿的是什么”。让它讲一个故事，播报中说“停一下，七加八等于几”，观察旧回答是否停止且新问题有回应。
4. 点击“停止对话”释放推理和外设，网页服务保留。网页失联超过 45 秒会请求停止。另开板端终端进入同一目录，可运行以下命令。

~~~bash
bash start.sh status
bash start.sh stop
~~~

第一条显示对话进程与最近状态，第二条关闭本安装目录的网页服务。服务停止后可单独启动视频自检，不使用现场摄像头和麦克风。

~~~bash
bash start.sh --video-test --bind 192.168.1.100 --port 8765
~~~

在测试页点击“开始自检”，观察动态测试图。正常预览使用 RGA、MPP H.264 和 WebRTC。现场模式下 WebRTC 连接失败会临时退回 JPEG 并自动重试。若长时间只显示 JPEG，请检查局域网 UDP 互通、浏览器 H.264 支持及 GStreamer 的 nice 插件。

## 6. 故障定位与验证

| 现象 | 优先检查 |
| --- | --- |
| 分卷损坏或版本不匹配 | 按 `checksums/SHA256SUMS` 重新获取失败文件，使用全新源码目录安装 |
| 推理启动失败 | 双卡 BDF 是否不同、RKNN3 环境是否匹配、是否有其他进程占用、供电与散热 |
| 现场模式不能启动 | 执行 `bash check.sh` 和 `bash check.sh --audio`，检查板型、声卡路由、设备占用、授权路径与网络命名空间权限 |
| 网页能打开但无法控制 | 使用当前启动时打印的完整地址，避免多个页面同时操作 |
| 有收音但没有回答 | 保留一段静音供模型继续推理，查看 `bash start.sh status` 中的 listen、speak、播放计数与异常标记 |

- 在已安装的参考板上运行 `python3 -B tests/board_web.py` 可测试网页资源、访问控制、H.264 测试图和 WebRTC SDP 应答。需保持本版本网页服务关闭，测试占用回环端口 18766。
- 在 Linux 和已装 NumPy 的 Python 环境执行 `python3 -B -m unittest discover -s tests` 可检查输入格式与会话逻辑，无需连接推理硬件。
- 该演示面向参考板的单用户验证。迁移到客户硬件后，请实测音视频同步、扬声器音量、回声消除、打断与多轮问答。文件回放和静音自检无法覆盖现场声学环境。
