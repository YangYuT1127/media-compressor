# 压缩工厂 / Compress Factory

离线运行的图片、视频、音频压缩工具，本地网页界面，无需联网、无需安装数据库，双击即可使用。

## 下载安装（银河麒麟 ARM64）

不想编译，直接装现成的安装包：

**[⬇ 下载 media-compressor_1.4.2_arm64.deb](../../releases/latest)**

```bash
sudo dpkg -i 压缩工厂_1.4.2_arm64.deb
# 如提示缺少依赖
sudo apt install -f
```

安装后桌面出现「压缩工厂」图标，双击即可使用。适用于银河麒麟 V10（飞腾 / ARM64）、统信 UOS 及 Debian/Ubuntu ARM64 系统。

专为**银河麒麟桌面操作系统 V10（飞腾 / ARM64）**定制，同时兼容 x86_64 与龙芯平台（使用系统自带的 ffmpeg 与 Pillow 即可）。

## 特性

- **完全离线**：服务端为 Python 3 标准库实现，浏览器界面为原生 HTML/CSS/JS，无任何 npm/pip 依赖
- **图片压缩**：JPEG / PNG / WebP / BMP / TIFF / GIF 等，基于 Pillow 做质量与尺寸双向控制
- **视频压缩**：MP4 / MKV / MOV / AVI / FLV / TS 等，基于 FFmpeg，支持 H.264 / H.265 编码与 CRF、分辨率、码率调节
- **音频处理**：MP3 / WAV / FLAC / AAC 等常用格式
- **本地 Web UI**：启动后浏览器访问 `http://127.0.0.1:端口`，可视化拖拽、批量队列、实时进度
- **资源友好**：自动预留 2 个 CPU 核心给系统，编码时不卡整机
- **持久化配置**：输出目录等设置保存在 `~/.media-compressor/config.json`

## 项目结构

```
.
├── app/
│   ├── server.py          # 后端：HTTP 服务 + 压缩任务调度（纯标准库）
│   └── static/
│       ├── index.html     # 前端单页界面
│       └── wallpapers/    # 内置壁纸素材
├── bin/
│   └── ffmpeg-arm64       # 内置 ARM64 版 FFmpeg（可替换为你自己的构建）
├── vendor/
│   ├── py37/PIL/          # Python < 3.9 时使用的 Pillow
│   └── py311/PIL/         # Python >= 3.9 时使用的 Pillow
└── packaging/             # Debian 打包模板（银河麒麟 / Ubuntu 通用）
    ├── DEBIAN/{control,postinst}
    └── usr/{bin,share}
```

## 快速开始

### 方式一：直接运行

```bash
python3 app/server.py
```

启动后在浏览器打开终端提示的地址（默认 `http://127.0.0.1:8000`）。

### 方式二：打包成 deb 安装

```bash
# 在项目根目录执行
mkdir -p packaging/opt
cp -r app bin vendor packaging/opt/media-compressor
dpkg-deb --build packaging media-compressor_1.0.0_arm64.deb
sudo dpkg -i media-compressor_1.0.0_arm64.deb
```

安装完成后，桌面会出现「压缩工厂」图标，程序资源位于 `/opt/media-compressor`。

## 运行环境

| 项目 | 要求 |
| --- | --- |
| 操作系统 | 银河麒麟 V10 / Ubuntu 18.04+ / 其他主流 Linux |
| 架构 | ARM64（内置 ffmpeg）、x86_64、loongarch64（需系统 ffmpeg） |
| Python | 3.7 及以上 |
| 依赖 | 无（Pillow 已随仓库内置；FFmpeg 优先使用 `bin/` 内的二进制） |

> 如果目标架构与内置 `ffmpeg-arm64` 不匹配，程序会自动回退到系统 `ffmpeg`，请先 `sudo apt install ffmpeg`。

## 说明

- 首次运行会在用户目录下创建 `~/.media-compressor/`，用于存放上传缓存、输出结果与配置
- 压缩结果默认保存到 `~/压缩结果`
- 内置的 FFmpeg 二进制体积较大（约 49 MB），如不需要可直接删除并在系统安装 ffmpeg

## 许可证

MIT