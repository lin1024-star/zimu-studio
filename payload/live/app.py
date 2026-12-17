"""实时中文字幕 · 启动程序。

用法：
    python live/app.py               抓系统声音（看直播用这个）
    python live/app.py --file xx.wav 从文件模拟（开发/测试用，全程静音）

依赖（都在字幕工坊里，不额外装东西）：
    faster-whisper + turbo 模型（识别）、DeepSeek API（翻译）、soundcard（抓声音）
"""
import json
import os
import queue
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from live import studio  # noqa: E402

DATA_ROOT = studio.find_root()
APP_DIR = studio.app_dir(DATA_ROOT)

# 必须在导入 core / gpu_runtime / paths 之前设好。
# 这些模块用 paths.data_root() 找显卡组件、模型和设置，而它只看「自己这个文件在哪」：
# 从别处运行时它会以为根目录是 %LOCALAPPDATA%\SubtitleStudio，
# 于是把 540 MB 的显卡组件重新下载一遍（真发生过，白占 1.3 GB）。
os.environ.setdefault("SUBTITLE_STUDIO_ROOT", str(DATA_ROOT))

for p in [str(ROOT), str(APP_DIR), str(DATA_ROOT)] + [str(d) for d in studio.lib_dirs(ROOT)]:
    if p not in sys.path:
        sys.path.insert(0, p)

from live import glossary as gl  # noqa: E402
from live.capture import (AudioRing, DEFAULT_SOURCE, FileAudioSource, SystemAudioCapture,
                          list_sources, source_label)  # noqa: E402
from live.overlay import Overlay  # noqa: E402
from live.pipeline import (DEFAULTS, LiveTranscriber, Translator,  # noqa: E402
                           is_fatal_translate_error, latency_notice_text,
                           latency_notice_title, latency_parts, load_provider_config,
                           parts_summary)
from core import GEMINI_DEFAULT_MODEL, LANGUAGES, format_cny, provider_name  # noqa: E402
import friendly_errors  # noqa: E402

FLASH_MODEL = "deepseek-flash"


def median_latency(values):
    """延迟中位数。空的时候给 0，别让界面显示 nan。"""
    if not values:
        return 0.0
    recent = sorted(values)[-50:]          # 只看最近 50 条：卡过一次不该一直拖累显示
    return recent[len(recent) // 2]
# 这两个文件放在「数据根目录」，不要放程序目录：
# 程序目录（Easy\app-2.x）在每次「一键安装 / 修复」时会被整个替换掉，
# 放里面的话，运行记录和你辛苦加的词会在重装时全没了。
LOG_PATH = DATA_ROOT / "实时字幕_运行记录.txt"
GLOSSARY_EXTRA = DATA_ROOT / "live_glossary_extra.txt"
# 记住你选的音频来源。放在数据根目录，重装不会被清掉。
SETTINGS_PATH = DATA_ROOT / "实时字幕_设置.json"


def read_settings():
    """读设置文件。任何一项坏了都不该让软件起不来，所以整段容错。"""
    try:
        data = json.loads(SETTINGS_PATH.read_text("utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def write_settings(**changes):
    """只改指定的那几项，其余原样保留。

    ⚠️ 这里以前是整个覆盖写 {"source_id": ...} —— 那样**切一次音源就会把外观设置抹掉**。
    现在改成读出来、改一项、再写回去。写失败也不抛，只记一行日志。
    """
    data = read_settings()
    data.update(changes)
    try:
        SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
        SETTINGS_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        return True
    except OSError as exc:
        log(f"设置没有记住（{exc}）")
        return False


def load_source_id():
    """读出上次选的音源。读不到就用默认（跟着系统默认播放设备走）。"""
    value = read_settings().get("source_id")
    return value if isinstance(value, str) and value else DEFAULT_SOURCE


def save_source_id(source_id):
    return write_settings(source_id=source_id)


def load_appearance():
    """读出上次调的悬浮字幕外观（透明度 / 字号 / 宽度）。

    只认识这几项；多余或坏掉的键直接丢掉，交给 overlay 那边补默认值。
    """
    value = read_settings().get("appearance")
    if not isinstance(value, dict):
        return {}
    allowed = ("alpha", "font", "width")
    result = {}
    for key in allowed:
        if key in value:
            try:
                result[key] = float(value[key]) if key == "alpha" else int(value[key])
            except (TypeError, ValueError):
                pass
    return result


def save_appearance(appearance):
    return write_settings(appearance={k: appearance[k] for k in ("alpha", "font", "width") if k in appearance})


def log(msg):
    """把运行情况记下来。

    抓声音模式下界面在屏幕上、命令行关了就什么都看不到；留一份记录，
    跑失败了才有据可查，跑成功了也能核对延迟和稳定性。
    只往数据根目录写这一个文本文件，不碰别的东西。
    """
    try:
        with LOG_PATH.open("a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%m-%d %H:%M:%S')}] {msg}\n")
    except OSError:
        pass


class LiveApp:
    def __init__(self, use_device=True, file_path=None, verbose=False, master=None,
                 visible=True, language=None, provider=None, model=None, api_key=None):
        self.use_device = use_device
        self.file_path = file_path
        self.verbose = verbose
        # master 给了就说明是主界面里的「实时字幕」页在用它（浮窗用 Toplevel，不建第二个 Tk 根）
        self.master = master
        # visible=False 给自检用：建好但不显示，屏幕上不会闪出东西
        self.visible = visible
        # 识别语言（"ja" / "en"）—— 2026-10-14 之前这里写死日语 ✗ 英文素材用不了
        self.language = language or DEFAULTS["language"]
        self.provider_override = provider
        self.model_override = model
        self.key_override = api_key
        self.active_provider = provider or "deepseek"
        self.active_model = model or FLASH_MODEL
        self.out = queue.Queue()          # 工作线程 → 界面线程
        self.base_glossary = self._read_settings_glossary()
        self.glossary_lock = threading.Lock()
        self.glossary_text = gl.merged_glossary(self.base_glossary)
        self.ring = AudioRing(16000, 30)
        self.capture = None
        self.transcriber = None
        self.translator = None
        self.paused = False
        self.started_at = None
        self.latencies = []
        self.parts = []                   # 最近几句的延迟拆解：识别 / 等句 / 翻译 / 显示
        self._notice_scheduled = False    # 这次运行是否已经安排过「为什么有延迟」的提示
        self._notice_done = False
        self._notice_win = None
        self._capture_error_reported = False   # 抓声音中途断掉只报一次（2026-10-29）
        self._warn_until = 0.0                 # 状态栏保留告警的截止时刻，防止被 0.2s 刷新瞬间冲掉
        self._last_tr_err = (0.0, "")          # 翻译错误写日志限频：(时间戳, 文本)
        self.ja_lengths = []
        self.zh_lengths = []
        self.seen_ids = set()
        self.history = []                 # 这一场实时字幕的全部结果（导出 SRT/TXT 用）
        self.source_id = load_source_id()
        self.appearance = load_appearance()
        self.overlay = None               # 按需创建：不点启动就不该弹出悬浮窗 ✗

    def ensure_overlay(self):
        """把悬浮字幕窗建起来（只建一次）。

        为什么改成按需：主界面里这一页一直在，如果一开软件就弹浮窗，太吵 ✗
        独立运行时 start() 里也会调它，行为跟以前一样 ✓
        """
        if self.overlay is not None:
            return self.overlay
        self.overlay = Overlay(
            on_quit=self.shutdown,
            on_toggle_pause=self.toggle_pause,
            on_reload_glossary=self.reload_glossary,
            suggest=self.suggest,
            save_term=self.save_term,
            list_sources=list_sources,
            on_pick_source=self.switch_source,
            source_id=self.source_id,
            appearance=self.appearance,
            on_save_appearance=self.remember_appearance,
            master=self.master,
            visible=self.visible,
        )
        return self.overlay

    def stats(self):
        """给主界面那一页看的实时状态。"""
        whole = [x for x in self.history if not x.get("partial")]
        ran = (time.time() - self.capture_wall) if getattr(self, "capture_wall", None) else 0.0
        trans = self.transcriber
        per_step = 0.0
        if trans is not None and trans.stats.get("steps"):
            per_step = trans.stats["seconds"] / trans.stats["steps"]
        ts = self.translator.stats if self.translator is not None else {}
        return {
            "running": bool(self.capture is not None and self.started_at),
            "minutes": ran / 60.0,
            "sentences": len(whole),
            "median": median_latency(self.latencies),
            "parts": parts_summary(self.parts[-20:]),
            "capture_error": bool(getattr(self.capture, "error", None)),
            "per_step": per_step,
            "budget": DEFAULTS["step"],
            "paused": self.paused,
            "source": source_label(self.source_id),
            "cost_cny": float(ts.get("cost_cny", 0.0) or 0.0),
            "input_tokens": int(ts.get("input_tokens", 0) or 0),
            "output_tokens": int(ts.get("output_tokens", 0) or 0),
            "provider": self.active_provider,
            "model": self.active_model,
        }

    def result_rows(self):
        """这一场的结果（整句），给导出用。"""
        return [dict(x) for x in self.history if not x.get("partial")]

    # ---------- 外观 ----------
    def remember_appearance(self, appearance):
        """把调好的外观记下来，下次打开还是这样。"""
        self.appearance = dict(appearance)
        save_appearance(appearance)

    # ---------- 音频来源 ----------
    def switch_source(self, source_id):
        """运行中换音源：停掉旧的采集线程，用新设备重开一个。

        音频环（ring）**不清空**——时间轴是接着走的，字幕不会因此错位；
        只是从这一刻起，进来的是另一个设备的声音。
        """
        if not self.use_device:
            return
        old = getattr(self.capture, "device", None)
        try:
            if self.capture is not None:
                self.capture.stop()
                self.capture.join(timeout=2)
            ring_now = self.ring.now()
            self.capture = SystemAudioCapture(self.ring, source_id=source_id)
            self.capture.start()
        except Exception as exc:  # noqa: BLE001
            log(f"换音源失败：{type(exc).__name__}: {exc}")
            self.out.put(("status", f"换音源失败：{friendly_errors.hint(exc)}"))
            return
        save_source_id(source_id)
        label = source_label(source_id)
        log(f"音频来源已切换：{old} → {label}（音频时钟 {ring_now:.1f}s 处）")
        self.out.put(("status", f"已切换到：{label}"))
        self._capture_error_reported = False   # 新采集线程重新开始，允许再报一次中断

    # ---------- 术语表 ----------
    def _read_settings_glossary(self):
        path = DATA_ROOT / "settings.json"
        try:
            return json.loads(path.read_text("utf-8")).get("glossary", "")
        except Exception:  # noqa: BLE001
            return ""

    def current_glossary(self):
        with self.glossary_lock:
            return self.glossary_text

    def reload_glossary(self):
        with self.glossary_lock:
            self.glossary_text = gl.merged_glossary(self.base_glossary, GLOSSARY_EXTRA)
            n = len(self.glossary_text)
        self.out.put(("status", f"术语表已重新读取（{n} 字）"))

    def suggest(self, ja_text):
        with self.glossary_lock:
            terms = [t[0] for t in __import__("core").parse_glossary(self.glossary_text)]
        return gl.suggest_terms(ja_text, terms)

    def save_term(self, term, value):
        ok, msg = gl.save_term(term, value, GLOSSARY_EXTRA)
        if ok:
            self.reload_glossary()
        return ok, msg

    # ---------- 启停 ----------
    def toggle_pause(self, paused):
        self.paused = paused
        if not paused and self.transcriber:
            self.transcriber.resync()

    def start(self):
        mode = "抓系统声音" if self.use_device else f"文件模拟 {self.file_path}"
        log("=" * 50)
        log(f"启动：{mode}")
        self.ensure_overlay()
        self.overlay.set_status("正在准备…")
        self.overlay.show_placeholder("正在启动…")
        autoclose = float(os.environ.get("LIVE_AUTOCLOSE", "0") or 0)
        if autoclose:
            # 测试用：跑够时间自己关窗，不用人守着
            self.overlay.root.after(int(autoclose * 1000), self.overlay._quit)
        if self.use_device:
            self.capture = SystemAudioCapture(self.ring, source_id=self.source_id)
        else:
            self.capture = FileAudioSource(self.ring, self.file_path)
        self.capture.start()
        # 延迟必须从「音频开始流进来」那一刻算，不能从「模型加载完」算：
        # 加载模型要好几秒，这几秒音频已经在走了，用 started_at 算会凭空差出一个加载时间。
        self.capture_wall = time.time()
        self._capture_error_reported = False
        self._warn_until = 0.0
        self._last_tr_err = (0.0, "")

        prov, tr_model, tr_key = self._translator_config()
        self.active_provider = prov
        self.active_model = tr_model
        log(f"翻译接口：{provider_name(prov)} / {tr_model}")
        self.translator = Translator(
            tr_key, tr_model, self.current_glossary,
            on_result=lambda r: self.out.put(("subtitle", r)),
            on_error=self._on_translate_error,
            provider=prov)
        self.translator.start()

        threading.Thread(target=self._boot, daemon=True).start()
        self.overlay.root.after(150, self._pump)

    def _boot(self):
        try:
            time.sleep(0.5)
            if getattr(self.capture, "error", None) and self.source_id != DEFAULT_SOURCE:
                # 上次选的设备不在了（耳机拔了、蓝牙断了）→ 自动退回默认，别让人干等
                bad = source_label(self.source_id)
                log(f"音源「{bad}」打不开（{self.capture.error}），自动退回默认扬声器")
                self.capture.stop()
                self.capture.join(timeout=2)
                self.source_id = DEFAULT_SOURCE
                self.capture = SystemAudioCapture(self.ring, source_id=DEFAULT_SOURCE)
                self.capture.start()
                time.sleep(0.5)
                save_source_id(DEFAULT_SOURCE)
                self.out.put(("overlay_source", DEFAULT_SOURCE))
                self.out.put(("warn", f"原来的音源「{bad}」用不了，已自动改回默认扬声器。"
                                      f"想换别的，点右上角「音源」。"))
            if getattr(self.capture, "error", None):
                log(f"抓声音失败：{type(self.capture.error).__name__}: {self.capture.error}")
                self.out.put(("fatal", friendly_errors.brief(self.capture.error)))
                return
            log(f"音频来源：{self.capture.device}（{source_label(self.source_id)}）")
            log(f"术语表：{len(self.current_glossary())} 字")
            self.out.put(("status", f"正在加载识别模型…（音频来源：{self.capture.device}）"))
            self.out.put(("placeholder", "正在加载识别模型…（约 10 秒）"))
            # 语言要带进去（以前写死日语 ✗，见 pipeline.DEFAULTS 里的说明）
            live_cfg = dict(DEFAULTS)
            live_cfg["language"] = self.language
            self.transcriber = LiveTranscriber(
                self.ring, live_cfg, on_sentence=self.translator.submit,
                on_error=lambda e: (log(f"识别出错：{friendly_errors.hint(e)}"),
                                    self.out.put(("warn", f"识别出错：{friendly_errors.hint(e)}"))))
            self.transcriber.load()
            self.transcriber.start()
            log(f"识别模型：{self.transcriber.model_name or '（未记录）'}　"
                f"语言：{LANGUAGES.get(self.language, self.language)}")
            if getattr(self.transcriber, "model_note", ""):
                log(self.transcriber.model_note)
                self.out.put(("warn", self.transcriber.model_note))
            self.started_at = time.time()
            log("模型加载完成，开始识别")
            self.out.put(("status", "运行中"))
            self.out.put(("placeholder", "正在听…（播放有声音就会出字幕）"))
        except Exception as exc:  # noqa: BLE001
            import traceback
            log("启动失败：\n" + traceback.format_exc())
            self.out.put(("fatal", friendly_errors.explain(exc, context="启动实时字幕时")))

    def _translator_config(self):
        cfg_prov, cfg_model, cfg_key = load_provider_config(DATA_ROOT)
        prov = (self.provider_override or cfg_prov or "deepseek").strip().lower()
        if self.model_override and self.model_override.strip():
            model = self.model_override.strip()
        elif prov == "gemini":
            model = cfg_model if cfg_prov == "gemini" else GEMINI_DEFAULT_MODEL
        else:
            model = FLASH_MODEL
        if self.key_override is not None and self.key_override.strip():
            key = self.key_override.strip()
        elif prov == cfg_prov:
            key = cfg_key
        else:
            key = self._key(prov)
        return prov, model, key

    def _key(self, provider=None):
        from live.pipeline import load_key
        return load_key(DATA_ROOT, provider=provider)

    def _on_translate_error(self, exc):
        """翻译出错写进运行记录并留足显示时间；密钥/余额等致命错直接明示并停重试。"""
        hint = friendly_errors.hint(exc)
        if is_fatal_translate_error(exc):
            msg = f"翻译已暂停：{hint}（处理后请重开实时字幕）"
            log(msg)
            self.out.put(("tr_fatal", msg))
            return
        msg = f"翻译出错：{hint}"
        now = time.time()
        last_t, last_msg = self._last_tr_err
        if msg != last_msg or now - last_t >= 30.0:
            self._last_tr_err = (now, msg)
            log(msg)
        self.out.put(("warn", msg))

    def _show_latency_notice(self):
        """开启后弹一次「为什么实时字幕有几秒延迟」的提示（2026-10-29 加）。

        为什么要弹：使用者看到 7 秒延迟会以为是软件卡了/网络坏了。把构成摊开说清楚，
        并顺手告诉他页面上的「拆解」怎么读；勾了「以后不再提示」就写进
        实时字幕_设置.json（slow_notice=false），下次不再弹。

        自检/隐藏启动（visible=False）不弹；启动失败/弹窗异常也只记日志，不影响出字幕。
        """
        if self._notice_done or not self.visible:
            self._notice_done = True
            return
        self._notice_done = True
        try:
            if read_settings().get("slow_notice", True) is False:
                return
            import tkinter as tk
            from tkinter import ttk
            root = self.overlay.root
            win = tk.Toplevel(root)
            self._notice_win = win
            win.title(latency_notice_title())
            win.transient(root)
            win.resizable(False, False)
            ttk.Label(win, text=latency_notice_text(), justify="left",
                      wraplength=560).pack(padx=18, pady=(16, 8), anchor="w")
            keep = tk.BooleanVar(value=False)
            ttk.Checkbutton(win, text="以后不再提示", variable=keep).pack(anchor="w", padx=18)
            def close():
                if keep.get():
                    write_settings(slow_notice=False)
                win.destroy()
            ttk.Button(win, text="知道了", command=close).pack(pady=(10, 16))
            win.update_idletasks()
            # 不抢焦点、不挡住悬浮字幕的按钮：置顶但不 grab
            try:
                win.attributes("-topmost", True)
            except Exception:  # noqa: BLE001
                pass
            x = root.winfo_rootx() + 40
            y = root.winfo_rooty() + 40
            win.geometry(f"+{max(0, x)}+{max(0, y)}")
        except Exception as exc:  # noqa: BLE001
            log(f"延迟提示没弹出来（忽略）：{type(exc).__name__}: {exc}")

    def shutdown(self):
        for obj in (self.transcriber, self.translator, self.capture):
            try:
                if obj:
                    obj.stop()
            except Exception:  # noqa: BLE001
                pass

    def stop(self):
        """从主界面那一页点「停止」时走这里：停采集 + 收起浮窗（**不关主界面**）。"""
        self.shutdown()
        self.capture = self.transcriber = self.translator = None
        self.started_at = None
        win = getattr(self, "_notice_win", None)
        if win is not None:
            try:
                win.destroy()
            except Exception:  # noqa: BLE001
                pass
            self._notice_win = None
        if self.overlay is not None:
            try:
                self.overlay.root.withdraw()
            except Exception:  # noqa: BLE001
                pass
        log("已停止。")

    # ---------- 界面轮询 ----------
    def _pump(self):
        try:
            while True:
                kind, payload = self.out.get_nowait()
                if kind == "subtitle":
                    if self._warn_until != float("inf"):
                        self._warn_until = 0.0
                    shown_wall = time.time()
                    self.overlay.show_subtitle(payload)
                    lat = shown_wall - self.capture_wall - payload["end"]
                    parts = latency_parts(payload, self.capture_wall, shown_wall)
                    mark = "半句" if payload.get("partial") else "整句"
                    # 延迟只按「这一句第一次出现」算 —— 那才是观众看到内容的时间。
                    # 把后面的「整句替换」也算进去的话，中位数会被拉高，反映不了真实体验。
                    sid = payload.get("id")
                    if sid is None or sid not in self.seen_ids:
                        if sid is not None:
                            self.seen_ids.add(sid)
                        self.latencies.append(lat)
                        self.parts.append(parts)
                        self.parts = self.parts[-50:]
                    # 留一份完整结果：主界面那页要用它导出 SRT/TXT
                    # （半句和整句都留：导出时按 id 取最后一次，等于整句）
                    self.history.append(dict(payload, latency=lat, parts=parts))
                    log(f"字幕[{mark}] 延迟{lat:5.1f}s"
                        f"｜拆解 识别{parts['recog']:.1f}+等句{parts['assembly']:.1f}"
                        f"+翻译{parts['trans']:.1f}"
                        f" | {payload['zh']}  〔{payload['ja']}〕")
                    self.ja_lengths.append(len(payload["ja"]))
                    self.zh_lengths.append(len(payload["zh"]))
                    if self.verbose:
                        print(f"  [{mark} 延迟 {lat:5.1f}s"
                              f"（{parts['recog']:.1f}+{parts['assembly']:.1f}"
                              f"+{parts['trans']:.1f}）] {payload['zh']}", flush=True)
                elif kind == "status":
                    self.overlay.set_status(payload)
                    # 开起来、模型加载完之后弹一次「为什么有几秒延迟」（2026-10-29）。
                    # 用 after 排队，不阻塞字幕刷新；隐藏启动（自检）不弹。
                    if payload == "运行中" and not self._notice_scheduled:
                        self._notice_scheduled = True
                        self.overlay.root.after(800, self._show_latency_notice)
                elif kind == "overlay_source":
                    self.overlay.set_source(payload)
                elif kind == "placeholder":
                    self.overlay.show_placeholder(payload)
                elif kind == "warn":
                    self._warn_until = max(self._warn_until, time.time() + 8.0)
                    self.overlay.set_status(payload)
                elif kind == "tr_fatal":
                    self._warn_until = float("inf")
                    self.overlay.set_status(payload)
                    self.overlay.show_placeholder(payload, fg="#ff9c9c")
                elif kind == "fatal":
                    from tkinter import messagebox
                    messagebox.showerror("实时字幕", payload)
                    self.overlay.set_status(payload)
        except queue.Empty:
            pass
        # 抓声音线程中途死掉（WASAPI / COM 异常）时，不能让界面继续显示「运行中」、
        # 还拿冻结的音频产出垃圾字幕 —— 报一次、停掉识别线程，等使用者停止后重新启动。
        # 2026-10-29：真实踩到的表现正是「抓声音失败 Error 0x800401f0」但只在启动时检查过，
        # 中途 / 换音源失败没人管，于是界面静默产出重复的乱句。
        cap = getattr(self, "capture", None)
        if (cap is not None and getattr(cap, "error", None) is not None
                and not self._capture_error_reported):
            self._capture_error_reported = True
            error = cap.error
            log(f"抓声音中断：{type(error).__name__}: {error}")
            text = ("抓声音中断了：" + friendly_errors.hint(error) +
                    "\n请点「停止」，再点「启动实时字幕」重新开始。")
            self.out.put(("fatal", text))
            try:
                if self.transcriber is not None:
                    self.transcriber.stop_event.set()
            except Exception:  # noqa: BLE001
                pass
        if self.started_at and not self.paused:
            recent = self.latencies[-20:]
            med = sorted(recent)[len(recent) // 2] if recent else 0
            parts_med = parts_summary(self.parts[-20:])
            part_txt = (f"｜拆解 识别{parts_med['recog']:.1f}+等句{parts_med['assembly']:.1f}"
                        f"+翻译{parts_med['trans']:.1f}") if parts_med else ""
            mins = (time.time() - self.started_at) / 60
            step_txt = ""
            if self.transcriber and self.transcriber.stats["steps"]:
                st = self.transcriber.stats
                step_txt = (f"｜每步 {st['seconds']/st['steps']:.2f}s/{DEFAULTS['step']:.1f}s"
                            f"｜积压 {self.transcriber.backlog():.0f}s")
            if time.time() >= self._warn_until:
                self.overlay.set_status(f"运行中 {mins:.1f} 分钟｜延迟中位 {med:.1f}s{part_txt}"
                                        f"｜已出 {len(self.latencies)} 条{step_txt}")
            if self.verbose and self.transcriber and self.transcriber.stats["steps"]:
                st = self.transcriber.stats
                now = int(time.time())
                if now != getattr(self, "_last_report", None):
                    self._last_report = now
                    print(f"  · 每步 {st['seconds']/st['steps']:.2f}s（预算 {DEFAULTS['step']}s）"
                          f"｜最慢 {st['worst']:.2f}s｜积压 {self.transcriber.backlog():.1f}s"
                          f"｜提交 {st['words']} 词，挡掉重复 {st['dups']}", flush=True)
            # 每 30 秒往记录里写一次运行状况，跑两小时也能事后核对稳不稳
            if self.transcriber and self.transcriber.stats["steps"]:
                now = int(time.time())
                if now - getattr(self, "_last_beat", 0) >= 30:
                    self._last_beat = now
                    st = self.transcriber.stats
                    recent = self.latencies[-20:]
                    med = sorted(recent)[len(recent) // 2] if recent else 0
                    ts = self.translator.stats if self.translator else {}
                    recent_ja = self.ja_lengths[-20:]
                    avg_ja = sum(recent_ja) / len(recent_ja) if recent_ja else 0
                    tiny = sum(1 for n in recent_ja if n <= 3)
                    log(f"状况：已出 {len(self.latencies)} 条｜延迟中位 {med:.1f}s"
                        f"｜原文长度中位 {avg_ja:.0f} 字（≤3字的碎片 {tiny}/{len(recent_ja)}）"
                        f"｜每步 {st['seconds']/st['steps']:.2f}s（预算 {DEFAULTS['step']}s）"
                        f"｜最慢 {st['worst']:.2f}s｜积压 {self.transcriber.backlog():.1f}s"
                        f"｜挡重复 {st['dups']}｜跳过 {st['skipped']}"
                        f"｜纠正表命中 {ts.get('ja_fixed',0)}"
                        f"｜翻译 {ts.get('batches',0)} 批/{ts.get('lines',0)} 条"
                        f" 平均 {ts.get('seconds',0)/max(1,ts.get('batches',1)):.1f}s"
                        f"｜待翻 {self.translator.pending() if self.translator else 0}"
                        f"｜丢旧 {ts.get('dropped',0)}"
                        + (f"｜大概花费 {format_cny(ts.get('cost_cny', 0.0))}"
                           if ts.get("input_tokens") or ts.get("output_tokens") else "")
                        + (f"｜拆解 识别{parts_med['recog']:.1f}s 等句{parts_med['assembly']:.1f}s"
                           f" 翻译{parts_med['trans']:.1f}s" if parts_med else ""))
        self.overlay.root.after(200, self._pump)

    def run(self):
        self.start()
        self.overlay.run()


def _show_fatal(text):
    """无控制台（pythonw）启动时，出错要弹窗，不能一声不响地什么都不发生。"""
    try:
        import tkinter as tk
        from tkinter import messagebox
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror("实时中文字幕 · 启动失败", text)
        root.destroy()
    except Exception:  # noqa: BLE001
        pass


def main():
    # 先体检：缺东西的时候给人一句能看懂的话，而不是甩一段 traceback。
    # （实测教训：朋友把懒人版解压到别的盘、机器上没装字幕工坊，
    #   程序直接崩在 ModuleNotFoundError 上，他完全不知道该怎么办。）
    missing = studio.preflight(package_root=ROOT)
    if missing:
        text = "\n".join(missing)
        log("启动前检查没通过：\n" + text)
        print("\n" + "=" * 60, flush=True)
        print(text, flush=True)
        print("=" * 60 + "\n", flush=True)
        _show_fatal(text)
        return 2
    try:
        use_device = "--file" not in sys.argv
        file_path = None
        if not use_device:
            i = sys.argv.index("--file")
            file_path = sys.argv[i + 1] if len(sys.argv) > i + 1 else ""
        LiveApp(use_device=use_device, file_path=file_path, verbose=not use_device).run()
        return 0
    except Exception:  # noqa: BLE001
        import traceback
        tb = traceback.format_exc()
        log("启动失败：\n" + tb)
        _show_fatal("实时字幕没能启动。\n\n" + tb[-1200:] +
                    f"\n\n完整信息已写到：\n{LOG_PATH}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
