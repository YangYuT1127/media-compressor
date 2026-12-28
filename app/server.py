#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
压缩工厂 - 本地压缩服务（纯标准库实现，兼容 Python 3.7+）
图片 + 视频压缩，离线单机运行，浏览器界面。
"""
import os, sys, json, time, uuid, shutil, threading, subprocess, re, platform, signal
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

BASE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(BASE)
STATIC = os.path.join(BASE, "static")
WORK = os.path.join(os.path.expanduser("~"), ".media-compressor")
UPLOADS = os.path.join(WORK, "uploads")
OUTPUTS = os.path.join(WORK, "outputs")
for d in (UPLOADS, OUTPUTS):
    os.makedirs(d, exist_ok=True)

# ---- Pillow 加载（优先系统，其次按版本选 vendor）----
PIL_OK = False
try:
    from PIL import Image
    PIL_OK = True
except Exception:
    tag = "py37" if sys.version_info < (3, 9) else "py311"
    vp = os.path.join(ROOT, "vendor", tag)
    if os.path.isdir(vp):
        sys.path.insert(0, vp)
        try:
            from PIL import Image
            PIL_OK = True
        except Exception:
            pass

# ---- FFmpeg 路径：按架构选自带二进制，退化到系统 ffmpeg ----
def find_ffmpeg():
    mach = platform.machine().lower()
    cand = []
    if "aarch64" in mach or "arm" in mach:
        cand.append(os.path.join(ROOT, "bin", "ffmpeg-arm64"))
    cand += [os.path.join(ROOT, "bin", "ffmpeg"),
             shutil.which("ffmpeg") or "/usr/bin/ffmpeg"]
    for c in cand:
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    return None

FFMPEG = find_ffmpeg()

# 预留 2 个核给系统，防止编码占满 CPU 导致整机卡顿
WORKER_THREADS = max(1, (os.cpu_count() or 4) - 2)

IMG_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tiff", ".tif", ".gif", ".ico", ".jfif", ".heic", ".ppm", ".pgm"}
VID_EXTS = {".mp4", ".mkv", ".avi", ".mov", ".flv", ".wmv", ".webm", ".ts", ".m2ts", ".mpg", ".mpeg", ".3gp", ".rmvb", ".rm", ".vob", ".mts", ".f4v", ".m4v"}
AUD_EXTS = {".mp3", ".wav", ".flac", ".aac", ".ogg", ".m4a", ".wma", ".amr", ".opus", ".aiff", ".aif", ".ac3", ".ape", ".mka", ".ra", ".au", ".snd"}

JOBS = {}
JOBS_LOCK = threading.Lock()

# ---- 输出目录配置（持久化）----
CONFIG_PATH = os.path.join(WORK, "config.json")
def load_config():
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}
def save_config(cfg):
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False)
    except Exception:
        pass
CONFIG = load_config()
DEFAULT_OUTDIR = os.path.join(os.path.expanduser("~"), "压缩结果")
OUTDIR = CONFIG.get("outdir", DEFAULT_OUTDIR)  # 空字符串 = 不自动保存

def final_name(job, used=None):
    """结果文件名：原文件名/重命名名 + 输出扩展名（去重，不加额外字样）"""
    base = os.path.splitext(job["name"])[0] or "未命名"
    ext = os.path.splitext(job["dst"])[1]
    name = base + ext
    if used is not None:
        k = 1
        while name in used:
            k += 1
            name = "%s(%d)%s" % (base, k, ext)
        used.add(name)
    return name

def auto_save(job):
    """压缩完成后自动保存到输出目录"""
    if not OUTDIR:
        return
    try:
        os.makedirs(OUTDIR, exist_ok=True)
        name = final_name(job)
        dst = os.path.join(OUTDIR, name)
        k = 1
        while os.path.exists(dst):
            k += 1
            dst = os.path.join(OUTDIR, "%s(%d)%s" % (os.path.splitext(name)[0], k,
                                                     os.path.splitext(name)[1]))
        shutil.copy2(job["dst"], dst)
        job["saved_to"] = dst
    except Exception as e:
        job["save_error"] = str(e)

def kind_of(name):
    ext = os.path.splitext(name)[1].lower()
    if ext in IMG_EXTS: return "image"
    if ext in VID_EXTS: return "video"
    if ext in AUD_EXTS: return "audio"
    return "unknown"

def probe_duration(path):
    try:
        p = subprocess.Popen([FFMPEG, "-i", path], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        _, err = p.communicate(timeout=15)
        m = re.search(rb"Duration: (\d+):(\d+):([\d.]+)", err)
        if m:
            return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    except Exception:
        pass
    return 0.0

def probe_video_meta(path):
    meta = {"duration": probe_duration(path)}
    try:
        p = subprocess.Popen([FFMPEG, "-i", path], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        _, err = p.communicate(timeout=15)
        m = re.search(rb"(\d{2,5})x(\d{2,5})", err)
        if m:
            meta["width"], meta["height"] = int(m.group(1)), int(m.group(2))
    except Exception:
        pass
    return meta

# ---------------- 压缩引擎 ----------------
def compress_image(src, dst, cfg, job):
    fmt = cfg.get("img_format", "origin")
    quality = int(cfg.get("img_quality", 80))
    scale = int(cfg.get("img_scale", 100))
    im = Image.open(src)
    if im.mode in ("P", "RGBA", "LA") and fmt in ("jpg", "jpeg"):
        im = im.convert("RGB")
    if scale < 100:
        w, h = im.size
        im = im.resize((max(1, w * scale // 100), max(1, h * scale // 100)), Image.LANCZOS)
    ext_map = {"jpg": "JPEG", "jpeg": "JPEG", "png": "PNG", "webp": "WEBP",
               "bmp": "BMP", "tiff": "TIFF", "tif": "TIFF", "gif": "GIF", "ico": "ICO"}
    if fmt == "origin":
        fmt = os.path.splitext(src)[1].lower().lstrip(".") or "jpg"
    pil_fmt = ext_map.get(fmt, "JPEG")
    kwargs = {}
    if pil_fmt in ("JPEG", "WEBP"):
        kwargs.update(quality=quality, optimize=True)
        if pil_fmt == "WEBP":
            kwargs["method"] = 4
    elif pil_fmt == "PNG":
        kwargs.update(optimize=True)
    job["progress"] = 0.5
    im.save(dst, pil_fmt, **kwargs)
    job["progress"] = 1.0

def _parse_resolution(cfg):
    """从 v_width / v_height（或旧的 v_resolution）解析分辨率，返回 (w,h) 或 None"""
    w, h = cfg.get("v_width"), cfg.get("v_height")
    if w and h:
        try:
            w, h = int(w), int(h)
            return (w - w % 2, h - h % 2)  # 编码要求偶数
        except (TypeError, ValueError):
            return None
    s = cfg.get("v_resolution", "")
    if not s: return None
    m = re.match(r"^\s*(\d{2,5})\s*[xX*×]\s*(\d{2,5})\s*$", str(s))
    if not m: return None
    w, h = int(m.group(1)), int(m.group(2))
    return (w - w % 2, h - h % 2)

def _parse_time(s):
    """解析时间：'1m30s' / '90' / '1:30' / '00:01:30' / '2h5m'，返回秒(float)，无效返回 None"""
    if s is None: return None
    s = str(s).strip().lower()
    if not s: return None
    m = re.match(r"^(?:(\d+(?:\.\d+)?)h)?(?:(\d+(?:\.\d+)?)m)?(?:(\d+(?:\.\d+)?)s?)?$", s)
    if m and any(m.groups()):
        h, mi, sec = (float(x) if x else 0.0 for x in m.groups())
        return h * 3600 + mi * 60 + sec
    m = re.match(r"^(\d+):(\d{1,2})(?::(\d{1,2}(?:\.\d+)?))?$", s)
    if m:
        if m.group(3) is not None:
            return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
        return int(m.group(1)) * 60 + float(m.group(2))
    return None

def compress_video(src, dst, cfg, job):
    """
    视频压缩。参数：
      v_codec    h265 / h264
      v_rcmode   crf / vbr / cbr     编码（码率控制）方式
      v_crf      CRF 值（rcmode=crf 时生效）
      v_bitrate  视频码率 Mbps（vbr/cbr 时生效）
      v_resolution  手动分辨率，如 1920x1080（空 = 保持原分辨率）
      v_fps      帧率（0 = 保持原帧率）
      v_audio    音频比特率 kbps
      v_preset   ultrafast / fast / medium
      v_target_mb 目标大小（>0 时优先，按时长反算码率，VBR 方式）
      v_start / v_end  裁剪时间段（如 1m30s 到 3m30s），先裁剪再压缩
    """
    codec = cfg.get("v_codec", "h265")
    rcmode = cfg.get("v_rcmode", "crf")
    crf = str(int(cfg.get("v_crf", 28)))
    bitrate = float(cfg.get("v_bitrate", 4) or 4)          # Mbps
    fps = int(cfg.get("v_fps", 0) or 0)
    audio_kbps = int(cfg.get("v_audio", 128) or 128)
    preset = cfg.get("v_preset", "fast")
    target_mb = float(cfg.get("v_target_mb", 0) or 0)
    res = _parse_resolution(cfg)
    duration = job.get("duration") or probe_duration(src)

    # 裁剪时间段
    t_start = _parse_time(cfg.get("v_start")) or 0.0
    t_end = _parse_time(cfg.get("v_end"))
    if t_end is not None and t_end <= t_start:
        t_end = None
    if t_start > 0 or t_end is not None:
        eff_end = t_end if t_end is not None else duration
        duration = max(0.0, eff_end - t_start) or duration

    venc = "libx265" if codec == "h265" else "libx264"
    args = [FFMPEG, "-y"]
    if t_start > 0:
        args += ["-ss", "%.3f" % t_start]
    args += ["-i", src]
    if t_end is not None:
        args += ["-t", "%.3f" % duration]
    if res:
        args += ["-vf", "scale=%d:%d" % res]
    if fps > 0:
        args += ["-r", str(fps)]
    args += ["-c:v", venc, "-preset", preset, "-pix_fmt", "yuv420p",
             "-threads", str(WORKER_THREADS)]

    if target_mb > 0 and duration > 1:
        # 目标大小模式：反算码率，VBR 限峰值
        total_kbps = max(100, int(target_mb * 8 * 1024 / duration) - audio_kbps)
        args += ["-b:v", "%dk" % total_kbps,
                 "-maxrate", "%dk" % int(total_kbps * 1.5),
                 "-bufsize", "%dk" % (total_kbps * 2)]
    elif rcmode == "vbr":
        kbps = int(bitrate * 1000)
        args += ["-b:v", "%dk" % kbps,
                 "-maxrate", "%dk" % int(kbps * 1.5),
                 "-bufsize", "%dk" % (kbps * 2)]
    elif rcmode == "cbr":
        kbps = int(bitrate * 1000)
        args += ["-b:v", "%dk" % kbps,
                 "-minrate", "%dk" % kbps,
                 "-maxrate", "%dk" % kbps,
                 "-bufsize", "%dk" % kbps]
    else:
        args += ["-crf", crf]

    args += ["-c:a", "aac", "-b:a", "%dk" % audio_kbps, "-ac", "2"]
    if codec == "h265":
        args += ["-tag:v", "hvc1"]
    args += ["-progress", "pipe:1", "-nostats", dst]

    p = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                         universal_newlines=True, bufsize=1)
    job["proc"] = p
    total_us = duration * 1e6
    for line in p.stdout:
        if job.get("cancel"):
            p.kill()
            break
        if line.startswith("out_time_us="):
            try:
                t = float(line.strip().split("=")[1])
                if total_us > 0:
                    job["progress"] = min(0.99, t / total_us)
            except Exception:
                pass
    p.wait()
    job["proc"] = None
    if job.get("cancel"):
        if os.path.isfile(dst):
            try: os.remove(dst)
            except Exception: pass
        raise InterruptedError("已取消")
    if p.returncode != 0 or not os.path.isfile(dst) or os.path.getsize(dst) == 0:
        raise RuntimeError("ffmpeg 压缩失败（源文件可能损坏或编码不受支持）")
    job["progress"] = 1.0

def compress_audio(src, dst, cfg, job):
    """音频压缩：全格式输入，输出格式可选（默认 MP3），码率可调"""
    kbps = int(cfg.get("a_bitrate", 128) or 128)
    fmt = cfg.get("a_format", "mp3")
    duration = job.get("duration") or probe_duration(src)
    codec_map = {"mp3": "libmp3lame", "aac": "aac", "ogg": "libvorbis",
                 "wav": "pcm_s16le", "flac": "flac"}
    venc = codec_map.get(fmt, "libmp3lame")
    args = [FFMPEG, "-y", "-i", src, "-vn", "-c:a", venc]
    if fmt != "wav":
        args += ["-b:a", "%dk" % kbps]
    args += ["-progress", "pipe:1", "-nostats", dst]
    p = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                         universal_newlines=True, bufsize=1)
    job["proc"] = p
    total_us = duration * 1e6
    for line in p.stdout:
        if job.get("cancel"):
            p.kill()
            break
        if line.startswith("out_time_us="):
            try:
                t = float(line.strip().split("=")[1])
                if total_us > 0:
                    job["progress"] = min(0.99, t / total_us)
            except Exception:
                pass
    p.wait()
    job["proc"] = None
    if job.get("cancel"):
        if os.path.isfile(dst):
            try: os.remove(dst)
            except Exception: pass
        raise InterruptedError("已取消")
    if p.returncode != 0 or not os.path.isfile(dst) or os.path.getsize(dst) == 0:
        raise RuntimeError("ffmpeg 压缩失败（源文件可能损坏或编码不受支持）")
    job["progress"] = 1.0

def run_job(job_id):
    with JOBS_LOCK:
        job = JOBS[job_id]
    if job.get("cancel") or job["status"] == "cancelled":
        job["status"] = "cancelled"
        return
    job["status"] = "running"
    job["t0"] = time.time()
    try:
        src = job["src"]
        if job["kind"] == "image":
            fmt = job["cfg"].get("img_format", "origin")
            ext = os.path.splitext(src)[1] if fmt == "origin" else "." + fmt
        elif job["kind"] == "audio":
            ext = "." + job["cfg"].get("a_format", "mp3")
        else:
            ext = ".mp4"
        dst = os.path.join(OUTPUTS, job_id + ext)
        job["dst"] = dst
        if job["kind"] == "image":
            if not PIL_OK:
                raise RuntimeError("Pillow 未安装，图片功能不可用")
            compress_image(src, dst, job["cfg"], job)
        else:
            if not FFMPEG:
                raise RuntimeError("未找到 ffmpeg，音视频功能不可用")
            if job["kind"] == "audio":
                compress_audio(src, dst, job["cfg"], job)
            else:
                compress_video(src, dst, job["cfg"], job)
        job["out_size"] = os.path.getsize(dst)
        job["elapsed"] = round(time.time() - job["t0"], 1)
        auto_save(job)
        job["status"] = "done"
    except InterruptedError:
        job["status"] = "cancelled"
    except Exception as e:
        if job.get("cancel"):
            job["status"] = "cancelled"
        else:
            job["status"] = "error"
            job["error"] = str(e)

# ---------------- HTTP 服务 ----------------
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def _json(self, obj, code=200):
        b = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/" or u.path == "/index.html":
            return self._file(os.path.join(STATIC, "index.html"), "text/html; charset=utf-8")
        if u.path.startswith("/wallpapers/"):
            fn = os.path.basename(u.path)
            ext = os.path.splitext(fn)[1].lower()
            ctype = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}.get(ext)
            if ctype:
                return self._file(os.path.join(STATIC, "wallpapers", fn), ctype)
            return self._json({"error": "not found"}, 404)
        if u.path == "/api/status":
            return self._json({"ffmpeg": bool(FFMPEG), "pillow": PIL_OK,
                               "ffmpeg_path": FFMPEG or "", "threads": WORKER_THREADS,
                               "outdir": OUTDIR})
        if u.path == "/api/download":
            q = parse_qs(u.query)
            job = JOBS.get(q.get("job", [""])[0])
            if not job or job.get("status") != "done":
                return self._json({"error": "文件不存在"}, 404)
            return self._file(job["dst"], "application/octet-stream", final_name(job))
        if u.path == "/api/download_all":
            import zipfile
            done = [j for j in JOBS.values() if j.get("status") == "done"]
            if not done:
                return self._json({"error": "暂无已完成的结果"}, 404)
            zpath = os.path.join(WORK, "压缩结果.zip")
            used = set()
            with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
                for j in done:
                    z.write(j["dst"], final_name(j, used))
            return self._file(zpath, "application/zip", "压缩结果.zip")
        if u.path == "/api/events":
            return self._sse(u)
        return self._json({"error": "not found"}, 404)

    def _file(self, path, ctype, download_name=None):
        if not os.path.isfile(path):
            return self._json({"error": "not found"}, 404)
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(os.path.getsize(path)))
        if download_name:
            from urllib.parse import quote
            self.send_header("Content-Disposition",
                             "attachment; filename*=UTF-8''" + quote(download_name))
        self.end_headers()
        with open(path, "rb") as f:
            shutil.copyfileobj(f, self.wfile)

    def _sse(self, u):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        last = 0
        while True:
            time.sleep(0.4)
            with JOBS_LOCK:
                snap = [{k: v for k, v in j.items() if k not in ("src", "dst", "proc")}
                        for j in JOBS.values()]
            data = json.dumps(snap, ensure_ascii=False)
            if data != last:
                last = data
                try:
                    self.wfile.write(("data: %s\n\n" % data).encode("utf-8"))
                    self.wfile.flush()
                except Exception:
                    break
            if snap and all(j["status"] in ("done", "error", "cancelled") for j in snap):
                try:
                    self.wfile.write(b"data: END\n\n")
                    self.wfile.flush()
                except Exception:
                    pass
                break

    def do_PUT(self):
        u = urlparse(self.path)
        if u.path == "/api/upload":
            q = parse_qs(u.query)
            name = q.get("filename", ["file"])[0]
            length = int(self.headers.get("Content-Length", 0))
            fid = uuid.uuid4().hex[:12]
            ext = os.path.splitext(name)[1].lower()
            path = os.path.join(UPLOADS, fid + ext)
            remaining = length
            with open(path, "wb") as f:
                while remaining > 0:
                    chunk = self.rfile.read(min(1 << 20, remaining))
                    if not chunk: break
                    f.write(chunk)
                    remaining -= len(chunk)
            k = kind_of(name)
            meta = {}
            if k == "video" and FFMPEG:
                meta = probe_video_meta(path)
            elif k == "audio" and FFMPEG:
                meta = {"duration": probe_duration(path)}
            elif k == "image" and PIL_OK:
                try:
                    with Image.open(path) as im:
                        meta = {"width": im.size[0], "height": im.size[1]}
                except Exception:
                    pass
            return self._json({"id": fid, "name": name, "kind": k,
                               "size": os.path.getsize(path), "path": path, "meta": meta})
        return self._json({"error": "not found"}, 404)

    def do_POST(self):
        u = urlparse(self.path)
        if u.path == "/api/compress":
            length = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(length) or b"{}")
            file_id = body.get("id")
            cfg = body.get("cfg", {})
            src = None
            for fn in os.listdir(UPLOADS):
                if fn.startswith(file_id):
                    src = os.path.join(UPLOADS, fn)
                    break
            if not src:
                return self._json({"error": "上传文件不存在"}, 404)
            jid = uuid.uuid4().hex[:12]
            job = {"id": jid, "name": body.get("name", "file"),
                   "kind": body.get("kind", kind_of(src)),
                   "in_size": os.path.getsize(src), "src": src, "cfg": cfg,
                   "status": "queued", "progress": 0.0, "cancel": False,
                   "duration": float(body.get("duration", 0) or 0)}
            with JOBS_LOCK:
                JOBS[jid] = job
            threading.Thread(target=run_job, args=(jid,), daemon=True).start()
            return self._json({"job": jid})

        if u.path == "/api/pause":
            job = self._job_from_body()
            if job and job.get("proc") and job["status"] == "running":
                try:
                    job["proc"].send_signal(signal.SIGSTOP)
                    job["status"] = "paused"
                except Exception as e:
                    return self._json({"error": str(e)}, 500)
            return self._json({"ok": True})

        if u.path == "/api/resume":
            job = self._job_from_body()
            if job and job.get("proc") and job["status"] == "paused":
                try:
                    job["proc"].send_signal(signal.SIGCONT)
                    job["status"] = "running"
                except Exception as e:
                    return self._json({"error": str(e)}, 500)
            return self._json({"ok": True})

        if u.path == "/api/cancel":
            job = self._job_from_body()
            if job and job["status"] in ("queued", "running", "paused"):
                job["cancel"] = True
                proc = job.get("proc")
                if proc:
                    try:
                        proc.send_signal(signal.SIGCONT)  # 若处于暂停先唤醒再杀
                        proc.kill()
                    except Exception:
                        pass
                if job["status"] == "queued":
                    job["status"] = "cancelled"
            return self._json({"ok": True})

        if u.path == "/api/clear":
            with JOBS_LOCK:
                JOBS.clear()
            for d in (UPLOADS, OUTPUTS):
                for fn in os.listdir(d):
                    try: os.remove(os.path.join(d, fn))
                    except Exception: pass
            return self._json({"ok": True})
        if u.path == "/api/rename":
            length = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(length) or b"{}")
            job = JOBS.get(body.get("job", ""))
            new_name = (body.get("name") or "").strip()
            if not job:
                return self._json({"error": "任务不存在"}, 404)
            if not new_name:
                return self._json({"error": "名称不能为空"}, 400)
            # 保留原扩展名（用户可不带扩展名输入）
            old_ext = os.path.splitext(job["name"])[1]
            if old_ext and not new_name.lower().endswith(old_ext.lower()):
                new_name += old_ext
            job["name"] = new_name
            return self._json({"ok": True, "name": new_name})
        if u.path == "/api/outdir":
            global OUTDIR
            length = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(length) or b"{}")
            path = (body.get("path") or "").strip()
            if path:
                path = os.path.expanduser(path)
                try:
                    os.makedirs(path, exist_ok=True)
                except Exception as e:
                    return self._json({"error": "目录无法创建：%s" % e}, 400)
                if not os.access(path, os.W_OK):
                    return self._json({"error": "目录没有写入权限"}, 400)
            OUTDIR = path
            CONFIG["outdir"] = path
            save_config(CONFIG)
            return self._json({"ok": True, "outdir": OUTDIR})
        return self._json({"error": "not found"}, 404)

    def _job_from_body(self):
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length) or b"{}")
        return JOBS.get(body.get("job", ""))

def main():
    port = int(os.environ.get("MC_PORT", "8765"))
    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    url = "http://127.0.0.1:%d" % port
    print("压缩工厂已启动: %s" % url)
    print("ffmpeg: %s | pillow: %s | 编码线程: %d" % (FFMPEG, PIL_OK, WORKER_THREADS))
    if os.environ.get("MC_NO_BROWSER") != "1":
        threading.Timer(0.8, lambda: subprocess.Popen(
            ["xdg-open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass

if __name__ == "__main__":
    main()
