"""Windows-oriented desktop app. No local server and no API key written to disk."""
from __future__ import annotations

import json
import multiprocessing as mp
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from dataclasses import asdict
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

from core import (APP_VERSION, DEFAULT_MODEL, GLOSSARY_LIMIT, Cue, DeepSeekClient, UserError,
                  atomic_write, clean,
                  export_files, glossary_hits, import_srt_project, insert_project_cue, load_project,
                  parse_glossary, parse_time, read_srt, restore_axis_cues, save_duration_change,
                  save_offset_change, save_project, set_project_duration,
                  store_imported_project, timestamp, worker, write_blocked_hint,
                  CHINESE_ONLY_KEYS, EXPORT_ITEMS, EXPORT_LABELS, SOURCE_ONLY_KEYS, ZH_KEYS,
                  BUILTIN_MODEL_REPOS, local_model_status, model_download_mb,
                  MODEL_ORDER, MODEL_PROFILES, hardware_profile, model_pros_cons,
                  profile_text, recommend_model,
                  default_export_keys, default_export_selection, export_choices, should_alert)
# ⚠ 这一行是必需的：下面有些地方写的是 `core.xxx`（模块式引用），
# 而 `from core import ...` 只绑定了那些名字、**不绑定 core 这个模块名** ✗
# 2026-10-14：就是因为缺这一行，7 处 `core.xxx` 全是 NameError ——
# 其中「中文自检结果存进项目」那处被 try/except 吞掉了，于是**结果从来没存下来** ✗
import core
from diagnostics import PHASES, Diagnostics, error_info
from dialogs import (AddCueDialog, AssStyleDialog, AssTimingConfirmDialog, ChineseCheckDialog,
                     DurationDialog, ExportDialog, JaFixConfirmDialog,
                     JaIssueDialog, OffsetDialog, PrCutDialog, RuleScopeDialog, SrtImportDialog,
                     TimelineQcDialog, TimingRuleManagerDialog)
from paths import data_root
import chinese_check
import friendly_errors
import ja_fix
import pr_cut
import timeline_qc
import timing_rules

APP_DIR = Path(__file__).resolve().parent
USER_DIR = data_root()
CONFIG_PATH = USER_DIR / "settings.json"
FONT_FAMILY = "Microsoft YaHei UI" if sys.platform == "win32" else "Noto Sans CJK SC"
BG, PANEL, INK, MUTED, ACCENT = "#edf2f6", "#ffffff", "#182d41", "#5f7385", "#137b83"


def save_error_text(exc):
    """保存/导出失败时给使用者看的话。

    顺序：先看是不是「写不进去」（被占用 / 没权限，core 里那套提示最具体），
    其余交给 friendly_errors 按原因翻译成「下一步能照着点」的话。
    """
    return write_blocked_hint(exc) or friendly_errors.explain(exc, context="保存或导出时")

HELP = """快速使用

1. 新视频可选择本地识别；已有字幕请点击「打开项目 / SRT…」，立即进入校对，不需要 API 密钥。
2. SRT 可选原文、中文、原文＋中文两份，或原文在上的混合版。两份字幕按相同起止时间配对；混合版超过两行时需确认语言分界。
3. 选择原视频语言。英语或日语最好手动指定；未知时可以自动识别。
4. 首次建议点击「仅识别原文」。完成后点选字幕条目，在下方校对原文、人名和术语，点击「保存此条修改」。
5. 点击「识别并翻译 / 继续」。已有原文不会重复识别；缺少的中文会通过 DeepSeek API 翻译。
6. 完成后自动导出七份文件：原文、中文、混合版各一份 SRT 和 TXT，以及一份中文 ASS（可在设置里导入自己的 .ass 样式模板）。混合版原文在上、中文在下，逐条对应。点击「打开输出文件夹」。
7. 手动导出点「导出文件…」会先弹出勾选面板：现有七项默认全勾，也可以只勾要的那几项。勾「空轴」会多导出一份只有时间轴、没有文字的字幕，用来交给人工翻译，格式可选 SRT 或 ASS（ASS 会套用设置里选的样式模板）。
8. 点击「新增字幕…」，填写开始、结束时间和原文，也可手填中文。保存后自动按时间插入；继续翻译只补译中文为空的条目。
9. 只有中文字幕时，可直接修改左侧正文并导出中文 SRT / TXT 两份。要生成原文和混合版，还需要对应原文。
10. 只有需要翻译缺失条目时才填写 DeepSeek API 密钥。默认只在本次运行内使用，关闭后清除；勾选「记住密钥」时用 Windows 账户级加密保存在本机（仅当前系统用户可解），仍不放进项目或导出文件。
11. 多个文件可点「添加多个文件…」加入队列，再点识别或翻译；队列依次处理，单个失败自动跳过，完成后统一提示。翻译前会按待译内容弹出费用预估。
12. 主界面按「① 选素材 → ② 开始 → ③ 校对 → ④ 导出」四步排。不常用的（待确认、时间轴体检、ASS 样式、新增字幕、时长设置、整体偏移、添加多个文件、清空队列）收在「更多操作 ▾」里，点一下展开、再点收起。

字幕持续时间

选中字幕后，点击「时长设置…」或按 F4，填写持续秒数（如 2.5），选择「当前字幕」或「全部字幕」，再应用并保存。
每条开始时间保留，结束时间按持续秒数计算，支持毫秒精度。
默认「遇到下一条开始就结束」：如果设定时长跨过下一条开始点，会提前结束；取消后严格使用完整时长，可能重叠。
同时开始的字幕保留同时显示，不会被截成零时长。调整一条时不会移动其他字幕；最后一条使用完整时长。
应用前可查看影响条数及实际时间。每次有效调整都先在项目旁保存 project_before_timing_日期_编号.json；需要恢复时，用「打开项目 / SRT…」打开该备份。
调时保留原文和译文，不需要识别或翻译，也不消耗 API tokens。已有 SRT 可先导入，再设置时长。

PR 剪辑

在 Premiere Pro 中导入所需的 .srt，再放到与原素材起点对齐的位置。
字幕时间以整个输入视频的开头为零点，不能自动跟随你在 PR 中已经剪切、变速的片段。
需要单语时选择原文或中文 SRT；需要双语时选择混合 SRT，两种语言共用每条字幕的时间轴。
TXT 是文稿，没有供 PR 同步的时间轴。要修改字幕样式，请在 PR 中操作。

识别模型（不知道选哪个就看这里）

设置页最下面有「怎么选识别模型」：软件自动检测显卡和显存，给出一个推荐，并把六个模型的大小、速度、质量、适合什么时候用并排列出来。
**它只给依据，不会自动改设置** —— 想用哪个自己选；想一键采用推荐，点「用推荐的模型」。下拉框旁边也直接写着当前模型要不要下载、速度几颗星、质量几颗星。

实测（6 分 22 秒素材，同一台机器、同一份术语表）：
· turbo 与 large-v3 在真正有分歧的 48 处里各赢 10 与 8，另有 30 处 12 次重听票数打平 —— 两者准确度基本持平。
· turbo 整轮快约 1.9 倍（识别部分快 2.5-3 倍）。
· large-v3 的长处是汉字写法更规范（時 / 本当に / 分かる 这类写汉字而不是假名），对中文翻译没有影响；代价是慢，显存小吃紧。
· small 实测会漏字、截断，只在配置很低时用；tiny / base 只适合先看效果；medium 内置但没实测过。

推荐档位：没有 NVIDIA 显卡 → small（走 CPU）；显存小于 5 GB → turbo；显存 5 GB 以上 → large-v3。最终成片仍需人工校对。

CPU 模式可直接使用。NVIDIA 显卡请先点击“启用显卡加速”：首次自动下载约 570 MB 官方组件，之后无需重复下载。
显卡默认使用 4 GB 省显存模式；显存不足或显卡不可用时自动改用 CPU。本程序不会安装整套 CUDA 开发工具。
首次使用某个模型需联网下载：tiny 来自魔搭 ModelScope（国内直连），其余来自 Hugging Face（安装器支持国内镜像）。可以在设置中选择已下载完整的 faster-whisper / CTranslate2 模型文件夹（「本地模型文件夹」留空即可；填了优先用它，需含 model.bin 等模型文件）。
语音识别在电脑上运行。翻译时只向官方 api.deepseek.com 发送原文、相邻上下文、部分已译内容及术语说明。
视频默认读取第一条音轨。需要其他音轨时，先在剪辑软件中导出对应音频，再导入本程序。

识别听错自动改对（日文纠正表）

同一个音被识别成不同汉字，翻译就会跟着错。例：原音「おしょく」被写成「お食」，中文翻成「吃饭」；
正确写法「汚職」应是「贪污」。换模型解决不了 —— 实测三个模型都写「お食」，音频里就没有区分这两个词的信息。

纠正表在数据根目录的「日文纠正表.txt」，一行一条：识别错的 = 改对的。识别之后、翻译之前自动替换；
改完立刻生效，不用重启，不联网、不消耗 API。表不存在就什么都不做，只改日文原文，中文、时间轴、编号一个字都不动。

发现哪句不对：在字幕列表里选中它 → 点「这句识别错了」→ 用中文写一句「应该是什么意思」（例如「应该是贪污」）。
软件会自己推出正确的日文、当场试翻一遍核对，然后写进纠正表，并把本片同错的条目一起改对、中文重新翻。
需要填 API 密钥；没填就只把问题记下来。它拿不准时不会硬写：会弹窗把两种中文摆出来，由你决定用不用。

先分离人声再识别（默认关闭）

素材里游戏音效、音乐盖过说话声时，在设置页勾选「先分离人声再识别」：程序先把说话声与音效拆开，只拿说话声去识别。
实测素材很吵时能明显多听出内容；极端情况下不分离几乎识别不出东西。素材本身安静时改善有限，却一样要多等。
代价是识别前多等约 3 倍时间（1 小时素材约多等 37 分钟）。分离全程在本机完成，不联网、不上传，也不额外下载模型。
分离只影响识别，不改变翻译；术语表只影响翻译，不改变识别，两者互不相干。

项目和恢复

项目保存在输出目录的素材子文件夹，包含 project.json。每次导出都有新的时间文件夹，不覆盖已有交付。
已有项目可点击「打开项目 / SRT…」选择 project.json，再点「导出文件…」。此操作复用已有译文，无需 API 密钥，也不会重新识别或调用翻译 API。
导入 SRT 会在输出目录建立独立的 project.json，不覆盖原始 SRT。下次打开该项目，可以保留所有校对结果。
如果一整套原文、中文和混合 SRT 都还在，优先同时导入原文和中文两份；打开混合 SRT 时，只在确认内容一致后自动使用同目录配套文件。
识别完成后立即保存原文；翻译每完成一批就保存。翻译中断后可打开 project.json 继续。
识别阶段停止会丢弃尚未完成的识别，下次从头识别；模型已下载的内容仍可复用。
修改文字和时间保留当前填写的译文；如果原文含义有变，请同步校对中文，或清空该条中文后继续补译。
修改翻译模型或术语表只影响缺失的译文，不会自动重译已完成内容。
「重新翻译全部」会重新调用 API；普通继续操作只翻译缺失条目。

费用与准确度

本地识别没有按次 API 费用；首次需下载模型。DeepSeek 翻译按其 API 用量收费，并且分高峰 / 空闲两档单价；翻译前会按待译内容预估金额并同时列出两档价格，实际以官方账单为准。
日文纠正表在本地做替换，不调用 API、不产生费用；「这句识别错了」里推正确写法与试翻核对会用一两次翻译模型（一条大约两三厘钱）。
自动识别和翻译可能听错、漏字或断句不理想。发布前请核对人名、数字、术语与字幕同步。
当服务返回缺行、重复序号或截断结果时，程序会缩小批次重试，仍失败则停止，不把空译文当作完成。
网络超时重试可能重复产生调用费用，费用请查看 DeepSeek 后台。

日志与售后

从本版本启动后自动保存本机诊断日志。任务运行时约每 5 秒记录 CPU、系统内存、程序工作集和 NVIDIA 显卡数据。
在「诊断与资源」查看当前情况，或点击右上角「导出诊断包」保存 ZIP。无需停止正在运行的任务。
如遇崩溃，可重新打开软件再导出：包内包含本次及最近两次启动的记录。旧版运行情况无法补录。
诊断包记录版本、阶段、模型实际设备、错误类别与代码位置；不含密钥、字幕正文、术语表、项目或完整文件路径，也不会自动上传。
驱动不提供的指标会显示「未取得」，不代表 0；整卡显存包含其他程序，程序工作集合计可能重复共享页。
日志自动轮换并清理较旧记录。诊断功能只记录情况，不改变识别精度，也不会自动降低 CPU 或内存占用。

关于与署名

本软件作者：lin1024-star（心非）。主页与源码：https://github.com/lin1024-star/zimu-studio
本软件免费公开给朋友使用，不收费、不出售；代码为 MIT 许可。
点击标题栏右侧的版本号，可以打开完整的作者与第三方组件说明。
人声分离模型 Kim_Vocal_2 来自 Ultimate Vocal Remover (UVR) 项目，开发者 Anjok07、aufr33 等。UVR 要求使用其模型的第三方开发者署名，在此致谢。
其余第三方组件与许可证清单见安装包内的 THIRD_PARTY.txt。
"""


class Application(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("字幕工坊 · 原文、中文与混合字幕")
        width = min(1180, max(900, self.winfo_screenwidth() - 60))
        height = min(900, max(560, self.winfo_screenheight() - 100))
        self.geometry(f"{width}x{height}")
        self.minsize(min(1000, width), min(650, height))
        self.configure(bg=BG)
        self.option_add("*Font", (FONT_FAMILY, 10))
        self.project = None
        self.project_path = None
        self.selected_id = None
        self.proc = None
        self.messages = None
        self.stop_event = None
        self.stop_time = None
        self.seen_terminal = False
        self.close_when_stopped = False
        self.checking = False          # 中文自检是否正在跑
        self.ai_merging = False        # AI 语义合句是否正在跑
        self._live_spent_recorded = 0.0
        self.current_config = None
        self.active_stage = ""
        self.task_kind = "job"
        self.gpu_setup_ok = False
        self.queue_files = []
        self.queue_list = None
        self.in_queue = False
        self.queue_mode = ""
        self.queue_index = 0
        self.queue_ok = 0
        self.queue_fail = 0
        self.last_job_ok = False
        self.pending_translate = False
        self.diagnostics = Diagnostics(USER_DIR, APP_VERSION)
        self.diagnostic_results = queue.Queue()
        self.diagnostic_exporting = False
        self.last_diagnostic_refresh = 0.0
        self.settings = self.read_settings()
        self.source_var = tk.StringVar(value="")
        default_out = Path.home() / ("Videos" if (Path.home() / "Videos").exists() else "Documents") / "SubtitleStudio"
        self.out_var = tk.StringVar(value=self.settings.get("output", str(default_out)))
        self.lang_var = tk.StringVar(value=self.settings.get("language", "自动识别"))
        self.asr_var = tk.StringVar(value=self.settings.get("asr_model", "small"))
        saved_device = self.settings.get("device", "CPU（直接使用）")
        self.device_var = tk.StringVar(value="NVIDIA GPU（4 GB 省显存）" if saved_device.startswith("NVIDIA") else "CPU（直接使用）")
        self.local_model_var = tk.StringVar(value=self.settings.get("local_model", ""))
        self.provider_keys = {}
        try:
            import winsecret
            if hasattr(winsecret, "load_keys"):
                self.provider_keys = dict(winsecret.load_keys() or {})
            else:
                legacy = winsecret.load_key() or ""
                if legacy:
                    self.provider_keys = {core.DEFAULT_PROVIDER: legacy}
        except Exception:
            self.provider_keys = {}
        saved_provider = core.provider_code(self.settings.get("provider", core.DEFAULT_PROVIDER))
        self._active_provider = saved_provider
        self.provider_var = tk.StringVar(value=core.provider_name(saved_provider))
        raw_pmodels = self.settings.get("provider_models")
        self.provider_models = {
            "deepseek": (raw_pmodels.get("deepseek") if isinstance(raw_pmodels, dict) else None)
            or (self.settings.get("model") if not str(self.settings.get("model", "")).lower().startswith("gemini") else DEFAULT_MODEL)
            or DEFAULT_MODEL,
            "gemini": (raw_pmodels.get("gemini") if isinstance(raw_pmodels, dict) else None)
            or (self.settings.get("model") if str(self.settings.get("model", "")).lower().startswith("gemini") else core.GEMINI_DEFAULT_MODEL)
            or core.GEMINI_DEFAULT_MODEL,
        }
        env_var = "GEMINI_API_KEY" if saved_provider == "gemini" else "DEEPSEEK_API_KEY"
        remembered_key = self.provider_keys.get(saved_provider, "")
        self.api_key_var = tk.StringVar(value=os.environ.get(env_var, "") or remembered_key)
        self.remember_var = tk.BooleanVar(value=bool(remembered_key))
        self.model_var = tk.StringVar(value=self.provider_models.get(saved_provider) or core.PROVIDER_DEFAULT_MODELS[saved_provider])
        self.provider_hint_var = tk.StringVar()
        self.ass_style_var = tk.StringVar(value=self.settings.get("ass_style_file", ""))
        self.ass_style_name_var = tk.StringVar(value=self.settings.get("ass_style_name", "Default"))
        self.alert_var = tk.BooleanVar(value=bool(self.settings.get("alert_when_done", True)))
        self.tidy_var = tk.BooleanVar(value=bool(self.settings.get("tidy_axis", True)))
        self.separate_var = tk.BooleanVar(value=bool(self.settings.get("separate_vocals", False)))
        # 翻译完自动做一遍中文自检（找"可能翻错、会让你剪错"的句子）。默认开。
        self.ccheck_var = tk.BooleanVar(value=bool(self.settings.get("chinese_check", True)))
        self.model_hint_var = tk.StringVar()
        # 「怎么选模型」那一块用：检测结果、推荐、当前选中模型的长短处
        self.hardware_var = tk.StringVar()
        self.recommend_var = tk.StringVar()
        self.detect_var = tk.StringVar()
        self.selected_model_var = tk.StringVar()
        self.recommended_model = ""
        self.force_var = tk.BooleanVar(value=False)
        self.status_var = tk.StringVar(value="选择视频，或打开已有项目 / SRT 直接校对。")
        spent_info = self.settings.get("spent_stats") or {}
        self.total_spent_cny = float(spent_info.get("total_cny", 0.0) or 0.0) if isinstance(spent_info, dict) else 0.0
        self.session_spent_cny = 0.0
        self.spend_var = tk.StringVar()
        self.summary_var = tk.StringVar(value="尚未载入字幕")
        self.time_start = tk.StringVar()
        self.time_end = tk.StringVar()
        self.busy_controls = []
        self.configure_style()
        self.build_ui()
        self._refresh_provider_hint()
        self._refresh_spend_label()
        self.refresh_model_hint()
        self.bind("<F4>", lambda event: self.set_duration())
        self.protocol("WM_DELETE_WINDOW", self.close_app)
        self.after(150, self.poll)

    @staticmethod
    def read_settings():
        try:
            data = json.loads(CONFIG_PATH.read_text("utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def refresh_glossary_hint(self, _event=None):
        """术语表字数实时提示：粘完立刻看见进去了多少，不用猜有没有存上。

        2026-10-18 起还标出**作用范围**：「全局默认」还是「本期」——
        以前不标，使用者分不清这次改的是以后每一期、还是只管当前这一期。
        """
        self.glossary.edit_modified(False)
        count = len(self.glossary.get("1.0", "end-1c").strip())
        scope = "本期" if getattr(self, "project", None) else "全局默认"
        if count > GLOSSARY_LIMIT:
            self.glossary_hint_var.set("%s术语表 %d 字，超过 %d 字上限，超出部分不会发给翻译模型"
                                       % (scope, count, GLOSSARY_LIMIT))
        elif count:
            self.glossary_hint_var.set("%s术语表 %d 字（上限 %d 字）" % (scope, count, GLOSSARY_LIMIT))
        else:
            self.glossary_hint_var.set("%s术语表未填写（可选，上限 %d 字）" % (scope, GLOSSARY_LIMIT))
        # 术语表一改就重算列表里的术语标记，不用重新翻译
        self.apply_glossary_marks()

    def glossary_for_settings(self):
        """写回 settings.json 的术语表内容。

        **有项目时一律保留原来的全局默认，绝不拿本期术语表去覆盖它。**

        2026-10-18 修的雷（埋了很久）：打开某一期会把它存的术语表塞进输入框，
        关软件时 save_settings 又把输入框内容写回 settings.json ——
        于是"打开某一期看一眼、关掉软件"，全局术语表就被那一期替掉了
        （实测有一期存的是 477 字窄版，全局是 707 字）。
        要改以后每一期的默认值，必须走「存为全局默认」这个明确动作。
        """
        if getattr(self, "project", None):
            return self.settings.get("glossary", "")
        return self.glossary.get("1.0", "end-1c").strip()

    def save_glossary_as_global(self):
        """把当前输入框里的术语表存成全局默认（明确动作，不再隐式发生）。"""
        text = self.glossary.get("1.0", "end-1c").strip()
        previous = self.settings.get("glossary", "")
        self.settings["glossary"] = text
        if not self.save_settings():
            self.settings["glossary"] = previous
            messagebox.showwarning("没能存成全局默认",
                                   "写入本机设置文件失败（多半是磁盘或权限问题）。\n"
                                   "当前这份术语表在本次运行内仍然有效，但关闭软件后会丢。\n\n"
                                   "可以点「诊断与资源 → 导出诊断包」查出原因。")
            return
        self.refresh_glossary_hint()
        self.log("术语表已存为全局默认（%d 字）：以后新任务默认用它。" % len(text))
        messagebox.showinfo("已存为全局默认",
                            "以后新任务默认用这份 %d 字的术语表。\n\n"
                            "当前这一期如果已经存过自己的术语表，它不会被改。" % len(text))

    def save_settings_clicked(self):
        """手动保存并给出明确回执；自动保存是静默的，这里让使用者看得见结果。"""
        count = len(self.glossary.get("1.0", "end-1c").strip())
        if self.save_settings():
            messagebox.showinfo("设置已保存", "已保存到本机：\n%s\n\n术语表 %d 字。下次翻译会把它一起发给翻译模型。"
                                % (CONFIG_PATH, count))
        else:
            messagebox.showwarning("设置没有保存成功", "写入本机设置文件失败，多半是磁盘或权限问题。\n"
                                   "当前填写的术语表仍会在本次运行内有效；建议先不要关闭软件，"
                                   "在「诊断与资源」导出诊断包查看原因。")

    def save_settings(self):
        """保存设置。顺带把密钥也存了。

        为什么在这里存密钥（2026-10-13 真事）：密钥原来只在「开始任务」和「关软件」时
        才写进 Windows 凭据管理器，于是使用者粘了密钥、点了「保存设置」，
        以为已经存好了 —— 结果没存，重启又得粘一遍。
        现在点保存就存；而且 persist_api_key 已经改成"框空着就不动"，不会误删。
        """
        self.persist_api_key()
        prov = getattr(self, "_active_provider", core.DEFAULT_PROVIDER)
        pmodels = dict(getattr(self, "provider_models", None) or {})
        cur_model = self.model_var.get().strip()
        if cur_model:
            pmodels[prov] = cur_model
        data = {"output": self.out_var.get(), "language": self.lang_var.get(),
                "asr_model": self.asr_var.get(), "device": self.device_var.get(),
                "local_model": self.local_model_var.get(),
                "provider": prov, "model": cur_model or core.PROVIDER_DEFAULT_MODELS.get(prov, DEFAULT_MODEL),
                "provider_models": pmodels,
                "spent_stats": {"total_cny": round(float(getattr(self, "total_spent_cny", 0.0) or 0.0), 6)},
                "glossary": self.glossary_for_settings(),
                "ass_style_file": self.ass_style_var.get(), "ass_style_name": self.ass_style_name_var.get(),
                "alert_when_done": bool(self.alert_var.get()),
                "tidy_axis": bool(self.tidy_var.get()),
                "chinese_check": bool(self.ccheck_var.get()),
                "live_language": self.live_lang_var.get() if hasattr(self, "live_lang_var") else "日语",
                "separate_vocals": bool(self.separate_var.get())}
        try:
            atomic_write(CONFIG_PATH, json.dumps(data, ensure_ascii=False, indent=2))
            return True
        except OSError as exc:
            self.log("本机设置未能保存；当前任务仍可继续。")
            hint = write_blocked_hint(exc)
            if hint:
                self.log(hint)
            return False

    def configure_style(self):
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure("TFrame", background=BG)
        style.configure("Panel.TFrame", background=PANEL)
        style.configure("TLabel", background=BG, foreground=INK)
        style.configure("Muted.TLabel", foreground=MUTED)
        style.configure("Title.TLabel", font=(FONT_FAMILY, 22, "bold"))
        style.configure("TButton", padding=(12, 7), background="#e2eaf0", foreground=INK)
        style.configure("Accent.TButton", background=ACCENT, foreground="white", font=(FONT_FAMILY, 10, "bold"))
        style.map("Accent.TButton", background=[("active", "#0f626a"), ("disabled", "#9db8bb")])
        style.configure("TEntry", padding=5, fieldbackground="white")
        style.configure("TCombobox", padding=5)
        style.configure("Treeview", rowheight=29, background="white", fieldbackground="white", foreground=INK)
        style.configure("Treeview.Heading", font=(FONT_FAMILY, 10, "bold"), padding=7)
        style.map("Treeview", background=[("selected", "#d4ebed")], foreground=[("selected", INK)])
        style.configure("TNotebook", background=BG, borderwidth=0)
        style.configure("TNotebook.Tab", padding=(18, 8))
        style.configure("TCheckbutton", background=BG, foreground=INK)
        style.configure("TProgressbar", background=ACCENT)

    def button(self, parent, text, command, accent=False, busy=True, **pack):
        b = ttk.Button(parent, text=text, command=command, style="Accent.TButton" if accent else "TButton")
        b.pack(**pack)
        if busy:
            self.busy_controls.append(b)
        return b

    def build_ui(self):
        header = ttk.Frame(self, padding=(22, 15, 22, 12))
        header.pack(fill="x")
        ttk.Label(header, text="字幕工坊", style="Title.TLabel").pack(side="left")
        ttk.Label(header, text="  本地识别 · DeepSeek 翻译 · PR 字幕与文稿", style="Muted.TLabel").pack(side="left", padx=12, pady=(8, 0))
        credit = ttk.Label(header, text="v" + APP_VERSION + " · lin1024-star（心非）", style="Muted.TLabel", cursor="hand2")
        credit.pack(side="right", padx=(8, 0))
        credit.bind("<Button-1>", lambda _event: self.open_about())
        self.button(header, "导出诊断包", self.export_diagnostics, busy=False, side="right", padx=10)
        self.button(header, "小白指南", self.open_easy_guide, busy=False, side="right")
        self.notebook = ttk.Notebook(self)
        self.notebook.pack(fill="both", expand=True, padx=18)
        main = ttk.Frame(self.notebook, padding=12)
        main.columnconfigure(0, weight=1)
        main.rowconfigure(6, weight=1)
        settings_page = ttk.Frame(self.notebook)
        # 2.5.1（第二版）：不再把这一页拆成几个小页 —— 那只是把滚动问题藏起来。
        # 现在：一页不变、内容排成两栏，默认窗口里就放得下（约 660 像素 < 739 像素可用）；
        # 窗口被拉小了才需要滚。滚轮可用，滚动按像素走（yscrollincrement=1），不抖。
        settings_canvas = tk.Canvas(settings_page, bg=BG, highlightthickness=0,
                                    yscrollincrement=1)
        settings_scroll = ttk.Scrollbar(settings_page, orient="vertical",
                                        command=settings_canvas.yview)
        settings_scroll.pack(side="right", fill="y")
        settings_canvas.pack(side="left", fill="both", expand=True)
        settings_canvas.configure(yscrollcommand=settings_scroll.set)
        settings = ttk.Frame(settings_canvas, padding=(20, 10))
        settings_window = settings_canvas.create_window((0, 0), window=settings, anchor="nw")
        settings.bind("<Configure>",
                      lambda e: settings_canvas.configure(scrollregion=settings_canvas.bbox("all")))
        settings_canvas.bind("<Configure>",
                             lambda e: settings_canvas.itemconfigure(settings_window, width=e.width))
        rows = ttk.Frame(settings)
        rows.pack(fill="x")
        rows.columnconfigure(0, weight=1)
        rows.columnconfigure(1, weight=1)
        top_left = ttk.Frame(rows)
        top_left.grid(row=0, column=0, sticky="nsew", padx=(0, 18))
        top_right = ttk.Frame(rows)
        top_right.grid(row=0, column=1, sticky="nsew")
        bottom_left = ttk.Frame(rows)
        bottom_left.grid(row=1, column=0, sticky="nsew", padx=(0, 18))
        bottom_right = ttk.Frame(rows)
        bottom_right.grid(row=1, column=1, sticky="nsew")

        help_tab = ttk.Frame(self.notebook, padding=16)
        self.notebook.add(main, text="任务与字幕")
        self.notebook.add(settings_page, text="翻译与识别设置")
        self.notebook.add(help_tab, text="使用帮助")
        diagnostic_tab = ttk.Frame(self.notebook, padding=16)
        self.notebook.add(diagnostic_tab, text="诊断与资源")
        toolbar = ttk.Frame(diagnostic_tab)
        toolbar.pack(fill="x", pady=(0, 10))
        self.button(toolbar, "导出诊断包", self.export_diagnostics, busy=False, side="left")
        ttk.Label(toolbar, text="  遇到问题时保存 ZIP，发来即可排查；记录只保存在本机。", style="Muted.TLabel").pack(side="left")
        self.diagnostic_text = ScrolledText(diagnostic_tab, wrap="word", font=(FONT_FAMILY, 10), padx=12, pady=12, relief="flat", state="disabled")
        self.diagnostic_text.pack(fill="both", expand=True)

        files = ttk.Frame(main)
        files.grid(row=0, column=0, sticky="ew")
        files.columnconfigure(1, weight=1)
        ttk.Label(files, text="① 选素材", font=(FONT_FAMILY, 11, "bold")).grid(
            row=0, column=0, columnspan=3, sticky="w", pady=(0, 6))
        for row, (label, var, command) in enumerate([("视频 / 字幕", self.source_var, self.choose_source),
                                                     ("输出目录", self.out_var, self.choose_output)],
                                                    start=1):
            ttk.Label(files, text=label).grid(row=row, column=0, sticky="w", padx=(0, 10), pady=4)
            entry = ttk.Entry(files, textvariable=var, state="readonly" if row == 1 else "normal")
            entry.grid(row=row, column=1, sticky="ew", pady=4)
            btn = ttk.Button(files, text="选择文件" if row == 1 else "选择目录", command=command)
            btn.grid(row=row, column=2, padx=(8, 0), pady=4)
            self.busy_controls.append(btn)
            if row == 2:
                self.busy_controls.append(entry)
        pick = ttk.Frame(files)
        pick.grid(row=3, column=0, columnspan=3, sticky="ew", pady=(2, 0))
        ttk.Label(pick, text="原语言").pack(side="left")
        combo = ttk.Combobox(pick, textvariable=self.lang_var, values=list(core.UI_LANGUAGE_CHOICES),
                             state="readonly", width=10)
        combo.pack(side="left", padx=(8, 16))
        self.busy_controls.append(combo)
        self.button(pick, "打开项目 / SRT…", self.open_project, side="left")

        action = ttk.Frame(main)
        action.grid(row=1, column=0, sticky="ew", pady=(14, 6))
        ttk.Label(action, text="② 开始", font=(FONT_FAMILY, 11, "bold")).pack(side="left", padx=(0, 10))
        self.button(action, "识别并翻译 / 继续", lambda: self.start_job("translate"), accent=True, side="left")
        self.button(action, "仅识别原文", lambda: self.start_job("transcribe"), side="left", padx=8)
        self.stop_button = self.button(action, "停止", self.stop_job, busy=False, side="left")
        self.stop_button.configure(state="disabled")
        self.more_button = ttk.Button(action, text="更多操作 ▾", command=self.toggle_more)
        self.more_button.pack(side="right")

        self.progress = ttk.Progressbar(main, mode="determinate", maximum=100)
        self.progress.grid(row=2, column=0, sticky="ew", pady=(0, 4))
        status_row = ttk.Frame(main)
        status_row.grid(row=3, column=0, sticky="ew")
        ttk.Label(status_row, textvariable=self.status_var, style="Muted.TLabel").pack(side="left")
        ttk.Label(status_row, textvariable=self.spend_var, style="Muted.TLabel").pack(side="right", padx=(12, 0))

        # 不常用的都收在这里，默认不显示 —— 主界面只留一条主线
        self.more_frame = ttk.Frame(main)
        self.more_frame.grid(row=4, column=0, sticky="ew", pady=(10, 0))
        self.more_frame.columnconfigure(0, weight=1)
        more_tools = ttk.Frame(self.more_frame)
        more_tools.grid(row=0, column=0, sticky="ew")
        ttk.Label(more_tools, text="检查与微调", style="Muted.TLabel").pack(side="left", padx=(0, 8))
        self.axis_button = self.button(more_tools, "待确认…", self.show_axis_review, side="left", padx=4)
        self.button(more_tools, "时间轴体检…", self.check_timeline, side="left", padx=4)
        self.timing_rule_button = self.button(more_tools, "打轴规范…", self.manage_timing_rules, side="left", padx=4,
                                              busy=False)
        self.ass_style_button = self.button(more_tools, "ASS 样式…", self.edit_ass_style, side="left", padx=4,
                                            busy=False)
        ttk.Label(more_tools, text="　").pack(side="left")
        self.button(more_tools, "新增字幕…", self.add_cue, side="left", padx=4)
        self.button(more_tools, "时长设置…", self.set_duration, side="left", padx=4)
        self.button(more_tools, "整体偏移…", self.set_offset, side="left", padx=4)
        self.source_export_button = self.button(more_tools, "仅导出原文…", lambda: self.manual_export(False),
                                                side="left", padx=4)
        more_queue = ttk.Frame(self.more_frame)
        more_queue.grid(row=1, column=0, sticky="ew", pady=(8, 0))
        ttk.Label(more_queue, text="批量队列", style="Muted.TLabel").grid(row=0, column=0, sticky="w")
        self.queue_list = tk.Listbox(more_queue, height=2, font=(FONT_FAMILY, 9), relief="solid", borderwidth=1)
        self.queue_list.grid(row=1, column=0, sticky="ew", pady=(2, 0))
        more_queue.columnconfigure(0, weight=1)
        qbtns = ttk.Frame(more_queue)
        qbtns.grid(row=1, column=1, sticky="nsew", padx=(8, 0), pady=(2, 0))
        qbtn_add = ttk.Button(qbtns, text="添加多个文件…", command=self.add_queue_files)
        qbtn_add.pack(fill="x")
        qbtn_clear = ttk.Button(qbtns, text="清空队列", command=self.clear_queue)
        qbtn_clear.pack(fill="x", pady=(2, 0))
        self.busy_controls.extend([qbtn_add, qbtn_clear])
        self.refresh_queue_list()
        self.more_frame.grid_remove()

        table_head = ttk.Frame(main)
        table_head.grid(row=5, column=0, sticky="ew", pady=(16, 4))
        ttk.Label(table_head, text="③ 校对", font=(FONT_FAMILY, 11, "bold")).pack(side="left")
        ttk.Label(table_head, textvariable=self.summary_var, style="Muted.TLabel").pack(side="left", padx=12)

        table = ttk.Frame(main)
        table.grid(row=6, column=0, sticky="nsew")
        table.columnconfigure(0, weight=1)
        table.rowconfigure(0, weight=1)
        self.tree = ttk.Treeview(table, columns=("id", "time", "source", "zh", "term"), show="headings", selectmode="browse", height=8)
        for col, name, width in [("id", "序号", 45), ("time", "时间段", 185), ("source", "原文字幕", 270),
                                 ("zh", "中文字幕", 270), ("term", "术语", 200)]:
            self.tree.heading(col, text=name)
            self.tree.column(col, width=width, minwidth=45, stretch=col in ("source", "zh"))
        # 术语命中用底色标出来：淡黄=命中了且译名在译文里，橙红=命中了但译文里没有（可能翻漏了）
        self.tree.tag_configure("term_ok", background="#FFF8DC")
        self.tree.tag_configure("term_miss", background="#FFE0CC")
        self.tree.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(table, orient="vertical", command=self.tree.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.bind("<<TreeviewSelect>>", self.select_cue)

        editor = ttk.Frame(main)
        editor.grid(row=7, column=0, sticky="ew", pady=(8, 0))
        editor.columnconfigure(0, weight=1)
        editor.columnconfigure(1, weight=1)
        self.source_label = ttk.Label(editor, text="原文校对")
        self.source_label.grid(row=0, column=0, sticky="w")
        self.zh_label = ttk.Label(editor, text="中文校对")
        self.zh_label.grid(row=0, column=1, sticky="w", padx=(8, 0))
        self.source_text = ScrolledText(editor, height=2, wrap="word", font=(FONT_FAMILY, 10), relief="solid", borderwidth=1)
        self.source_text.grid(row=1, column=0, sticky="ew", pady=4)
        self.zh_text = ScrolledText(editor, height=2, wrap="word", font=(FONT_FAMILY, 10), relief="solid", borderwidth=1)
        self.zh_text.grid(row=1, column=1, sticky="ew", padx=(8, 0), pady=4)
        row = ttk.Frame(main)
        row.grid(row=8, column=0, sticky="ew")
        ttk.Label(row, text="起止时间").pack(side="left")
        for v in (self.time_start, self.time_end):
            entry = ttk.Entry(row, textvariable=v, width=13)
            entry.pack(side="left", padx=5)
            self.busy_controls.append(entry)
        self.button(row, "保存此条修改", self.save_current, side="left", padx=(10, 0))
        self.button(row, "合并到下一句", self.merge_with_next, side="left", padx=(8, 0))
        self.button(row, "这句识别错了", self.report_issue, side="left", padx=8, busy=False)
        ttk.Label(row, text="（清空中文可补译此条）", style="Muted.TLabel").pack(side="left", padx=6)

        ccheck_row = ttk.Frame(main)
        ccheck_row.grid(row=9, column=0, sticky="ew", pady=(6, 0))
        self.ccheck_button = ttk.Button(ccheck_row, text="中文自检（找可能翻错的句子）",
                                        command=self.show_chinese_check)
        self.ccheck_button.pack(side="left")
        self.ai_merge_button = self.button(ccheck_row, "AI 语义合句…", self.run_ai_merge,
                                           side="left", padx=(8, 0))
        ttk.Label(ccheck_row, text="翻译完自动跑一遍；点开可看已保存的结果，需要时再点「重新检查」。只报不改。",
                  style="Muted.TLabel").pack(side="left", padx=8)

        export = ttk.Frame(main)
        export.grid(row=10, column=0, sticky="ew", pady=(14, 6))
        ttk.Label(export, text="④ 导出", font=(FONT_FAMILY, 11, "bold")).pack(side="left", padx=(0, 10))
        self.full_export_button = self.button(export, "导出文件…", lambda: self.manual_export(True), side="left")
        self.pr_cut_button = self.button(export, "PR 粗剪…", self.export_pr_cut, side="left", padx=(8, 0))
        self.button(export, "打开输出文件夹", self.open_output, busy=False, side="left", padx=8)
        ttk.Label(export, text="可导出字幕，或看着中文挑片段导出 PR 粗剪工程（.xml + .srt）",
                  style="Muted.TLabel").pack(side="left", padx=10)

        self.logs = ScrolledText(main, height=3, wrap="word", font=(FONT_FAMILY, 9), bg="#e6edf3", fg=MUTED, relief="flat", state="disabled")
        self.logs.grid(row=11, column=0, sticky="ew", pady=(10, 0))

        def card(parent, title):
            """一组设置：粗体标题 + 一条细分隔线，里面的控件按 3 列摆。

            没用 ttk.LabelFrame：在 Windows 主题下它的灰底和页面底色对不上，
            灰框里会浮出一块块浅色小方块（截过图看过，很难看）。
            """
            ttk.Label(parent, text=title, font=(FONT_FAMILY, 12, "bold")).pack(
                anchor="w", pady=(4, 0))
            ttk.Separator(parent).pack(fill="x", pady=(3, 8))
            frame = ttk.Frame(parent)
            frame.pack(fill="x", pady=(0, 6))
            frame.columnconfigure(1, weight=1)
            return frame

        def note(parent, text, row, column=1, columnspan=2, wraplength=380):
            """灰色小字说明：两栏布局下换行宽度按半页算。"""
            label = ttk.Label(parent, text=text, style="Muted.TLabel",
                              wraplength=wraplength, justify="left")
            label.grid(row=row, column=column, columnspan=columnspan,
                       sticky="w", pady=(2, 2))
            return label

        # ---------- 一、翻译（左上） ----------
        translate = card(top_left, "翻译 API（DeepSeek / Google Gemini）")
        ttk.Label(translate, text="服务商").grid(row=0, column=0, sticky="w", padx=(0, 12), pady=4)
        self.provider_combo = ttk.Combobox(
            translate, textvariable=self.provider_var, values=list(core.PROVIDER_CHOICES),
            state="readonly", width=26)
        self.provider_combo.grid(row=0, column=1, sticky="w", pady=4)
        self.provider_combo.bind("<<ComboboxSelected>>", lambda _e: self.on_provider_changed())
        self.busy_controls.append(self.provider_combo)

        ttk.Label(translate, text="API 密钥").grid(row=1, column=0, sticky="w", padx=(0, 12), pady=4)
        self.key_entry = ttk.Entry(translate, textvariable=self.api_key_var, show="●")
        self.key_entry.grid(row=1, column=1, sticky="ew", pady=4)
        show = tk.BooleanVar(value=False)
        show_btn = ttk.Checkbutton(
            translate, text="显示", variable=show,
            command=lambda: self.key_entry.configure(show="" if show.get() else "●"))
        show_btn.grid(row=1, column=2, sticky="w", padx=(10, 0))
        self.busy_controls.extend([self.key_entry, show_btn])
        remember_btn = ttk.Checkbutton(
            translate, text="记住密钥（本机加密保存；取消勾选即清除）",
            variable=self.remember_var)
        remember_btn.grid(row=2, column=1, columnspan=2, sticky="w")
        self.busy_controls.append(remember_btn)

        ttk.Label(translate, text="翻译模型").grid(row=3, column=0, sticky="w", padx=(0, 12), pady=(10, 4))
        self.model_combo = ttk.Combobox(
            translate, textvariable=self.model_var,
            values=list(core.PROVIDER_MODELS.get(self._active_provider, core.PROVIDER_MODELS["deepseek"])),
            width=26)
        self.model_combo.grid(row=3, column=1, sticky="w", pady=(10, 4))
        self.busy_controls.append(self.model_combo)
        ttk.Label(translate, textvariable=self.provider_hint_var, style="Muted.TLabel",
                  wraplength=380, justify="left").grid(row=4, column=1, columnspan=2, sticky="w", pady=(2, 2))

        ttk.Label(translate, text="人名 / 术语说明").grid(
            row=5, column=0, sticky="nw", padx=(0, 12), pady=4)
        self.glossary_hint_var = tk.StringVar()
        self.glossary = ScrolledText(translate, height=3, width=24, wrap="word",
                                     font=(FONT_FAMILY, 10))
        self.glossary.grid(row=5, column=1, columnspan=2, sticky="ew", pady=4)
        self.glossary.insert("1.0", self.settings.get("glossary", ""))
        self.glossary.edit_modified(False)
        self.glossary.bind("<<Modified>>", self.refresh_glossary_hint)
        self.refresh_glossary_hint()
        note(translate, "一行一条，例如 John Smith = 约翰·史密斯。只影响翻译；已有中文不会被自动重译。", 6)
        force = ttk.Checkbutton(translate, text="重新翻译全部（会重新消耗 API 额度）", variable=self.force_var)
        force.grid(row=7, column=1, columnspan=2, sticky="w", pady=(6, 0))
        self.busy_controls.append(force)

        # ---------- 二、本地识别（右上；含自动检测 + 推荐，功能没动） ----------
        speech = card(top_right, "本地语音识别")
        ttk.Label(speech, text="识别模型").grid(row=0, column=0, sticky="w", padx=(0, 12), pady=4)
        c = ttk.Combobox(speech, textvariable=self.asr_var, values=list(MODEL_ORDER),
                         state="readonly", width=26)
        c.grid(row=0, column=1, sticky="w", pady=4)
        self.busy_controls.append(c)
        self.asr_combo = c
        c.bind("<<ComboboxSelected>>", lambda _e: self.refresh_model_hint())
        ttk.Label(speech, textvariable=self.model_hint_var, style="Muted.TLabel",
                  wraplength=380, justify="left").grid(
                      row=1, column=1, columnspan=2, sticky="w", pady=(0, 2))
        ttk.Label(speech, text="处理设备").grid(row=2, column=0, sticky="w", padx=(0, 12), pady=4)
        device_combo = ttk.Combobox(
            speech, textvariable=self.device_var,
            values=["CPU（直接使用）", "NVIDIA GPU（4 GB 省显存）"], state="readonly", width=26)
        device_combo.grid(row=2, column=1, sticky="w", pady=4)
        self.busy_controls.append(device_combo)
        gpu_btn = ttk.Button(speech, text="启用显卡加速", command=self.start_gpu_setup,
                             style="Accent.TButton")
        gpu_btn.grid(row=2, column=2, sticky="w", padx=(12, 0), pady=4)
        self.busy_controls.append(gpu_btn)

        ttk.Label(speech, text="本地模型文件夹").grid(
            row=4, column=0, sticky="w", padx=(0, 12), pady=(8, 4))
        entry = ttk.Entry(speech, textvariable=self.local_model_var)
        entry.grid(row=4, column=1, sticky="ew", pady=(8, 4))
        choose_btn = ttk.Button(speech, text="选择…", command=self.choose_model)
        choose_btn.grid(row=4, column=2, sticky="w", padx=(10, 0), pady=(8, 4))
        self.busy_controls.extend([entry, choose_btn])
        ttk.Separator(speech).grid(row=6, column=0, columnspan=3, sticky="ew", pady=8)
        ttk.Label(speech, text="自动检测", style="Muted.TLabel").grid(
            row=7, column=0, sticky="nw", padx=(0, 12), pady=2)
        ttk.Label(speech, textvariable=self.detect_var, wraplength=380,
                  justify="left").grid(row=7, column=1, columnspan=2, sticky="w", pady=2)
        hw_row = ttk.Frame(speech)
        hw_row.grid(row=9, column=1, columnspan=2, sticky="w", pady=(6, 2))
        self.button(hw_row, "用推荐的模型", self.apply_recommended_model, busy=False, side="left")
        self.button(hw_row, "重新检测", self.refresh_hardware_hint, busy=False, side="left", padx=8)
        self.refresh_hardware_hint()

        # ---------- 三、导出样式（左下，可选） ----------
        ass = card(bottom_left, "ASS 导出样式（可选）")
        ttk.Label(ass, text="样式文件").grid(row=0, column=0, sticky="w", padx=(0, 12), pady=4)
        ass_entry = ttk.Entry(ass, textvariable=self.ass_style_var)
        ass_entry.grid(row=0, column=1, sticky="ew", pady=4)
        ttk.Button(ass, text="选择…", command=self.choose_ass_style).grid(
            row=0, column=2, sticky="w", padx=(10, 0), pady=4)
        self.busy_controls.append(ass_entry)
        ttk.Label(ass, text="样式名").grid(row=1, column=0, sticky="w", padx=(0, 12), pady=4)
        self.ass_style_combo = ttk.Combobox(ass, textvariable=self.ass_style_name_var,
                                            state="readonly", width=24)
        self.ass_style_combo.grid(row=1, column=1, sticky="w", pady=4)
        self.busy_controls.append(self.ass_style_combo)
        self.refresh_ass_styles()
        note(ass, "用模板里的字体/颜色/位置；留空用内置默认。导出中文时自动生成“中文_zh.ass”。", 2)

        # ---------- 四、开关（右下，都可选） ----------
        options = card(bottom_right, "开关（都可选）")
        options.columnconfigure(0, weight=1)
        options.columnconfigure(1, weight=1)
        ttk.Checkbutton(options, text="翻译完成后提醒",
                        variable=self.alert_var).grid(row=0, column=0, sticky="w", pady=2)
        ttk.Checkbutton(options, text="识别后自动整理轴",
                        variable=self.tidy_var).grid(row=0, column=1, sticky="w", pady=2)
        separate_check = ttk.Checkbutton(options, text="先分离人声再识别",
                                         variable=self.separate_var)
        separate_check.grid(row=1, column=0, sticky="w", pady=2)
        self.busy_controls.append(separate_check)
        ttk.Checkbutton(options, text="翻译后自动检查中文",
                        variable=self.ccheck_var).grid(row=1, column=1, sticky="w", pady=2)
        note(options, "整理轴只动时长和重复文本，原文可还原；两类候选只提醒。"
                      "分离人声：吵素材多听出内容，慢约 3 倍。自检只报不改，一期几分钱。",
             2, column=0, columnspan=2)

        save_row = ttk.Frame(settings)
        save_row.pack(fill="x", pady=(6, 0))
        ttk.Button(save_row, text="保存设置", command=self.save_settings_clicked,
                   style="Accent.TButton").pack(side="left")
        ttk.Label(save_row, textvariable=self.glossary_hint_var,
                  style="Muted.TLabel").pack(side="left", padx=12)
        self.glossary_global_button = ttk.Button(
            save_row, text="把术语表存为全局默认", command=self.save_glossary_as_global)
        self.glossary_global_button.pack(side="left")
        ttk.Label(settings, text="改动会自动保存。术语表默认跟着当前这一期；要让以后每期都用同一份，点上面那个按钮。",
                  style="Muted.TLabel", wraplength=1080, justify="left").pack(
                      anchor="w", pady=(2, 0))

        def wrap_long_labels(widget, width=380):
            """长说明自动换行；短标签不动。"""
            for child in widget.winfo_children():
                if isinstance(child, ttk.Label):
                    try:
                        value = str(child.cget("text") or "")
                    except tk.TclError:
                        value = ""
                    if len(value) > 46 and not child.cget("wraplength"):
                        child.configure(wraplength=width)
                wrap_long_labels(child, width)

        wrap_long_labels(settings)

        def scroll_settings(event):
            """滚轮滚这一页；鼠标在术语表文本框里时让它自己滚。"""
            if isinstance(event.widget, tk.Text):
                return None
            settings_canvas.yview_scroll(-3 if event.delta > 0 else 3, "units")
            return "break"

        def bind_settings_wheel(widget):
            widget.bind("<MouseWheel>", scroll_settings)
            for child in widget.winfo_children():
                bind_settings_wheel(child)

        bind_settings_wheel(settings)

        text = ScrolledText(help_tab, wrap="word", font=(FONT_FAMILY, 11), padx=16, pady=16, relief="flat")
        text.pack(fill="both", expand=True)
        text.insert("1.0", "怎么选识别模型（自动检测 + 推荐）\n\n"
                           "设置页的「本地语音识别」会自动检测这台机器、给一个推荐，旁边就能一键换。"
                           "下面这张表是六个模型的长短处；选哪个都行，这里只是给依据。\n\n")
        # 2026-10-18 晚（2.5.1）：原来这张表是「空格对齐的纯文本」，插进正文后表头和
        # 数据对不上（比例字体 + 星号宽度不等于一个字符位）。改成真正的表格控件，
        # 列对齐由 Tk 负责，跟字体无关 —— 就不会再错位了。
        model_tree = ttk.Treeview(
            text, columns=("model", "size", "speed", "quality", "note"),
            show="headings", height=len(MODEL_ORDER), selectmode="none")
        for key, title, width in (("model", "模型", 90), ("size", "大小", 90),
                                  ("speed", "速度", 80), ("quality", "质量", 80),
                                  ("note", "适合什么时候用", 560)):
            model_tree.heading(key, text=title)
            model_tree.column(key, width=width, minwidth=60, anchor="w",
                              stretch=(key == "note"))
        for name in MODEL_ORDER:
            info = core.MODEL_PROFILES[name]
            model_tree.insert("", "end", values=(
                name, "%d MB" % info["mb"], "%d/5" % info["speed"],
                "%d/5" % info["quality"], info["note"]))
        text.window_create("end", window=model_tree)
        text.insert("end", "\n\n\n")
        text.insert("end", HELP)
        text.configure(state="disabled")

        # ⚠ 新页面一律加在 build_ui 的**末尾**。
        # 真出过事：把新代码插进 build_ui 中间，后半页会变成那个方法的方法体，页面直接空掉 ✗
        self.build_live_tab(self.notebook)

    # ---------------- 实时字幕页 ----------------
    def build_live_tab(self, notebook):
        """主界面里的「实时字幕」页。

        为什么要有这一页（2026-10-14）：实时字幕原来是**独立脚本**，
        要敲命令 `python live/app.py` 才能启动（更新记录里自己写着"还是独立入口"）——
        对不懂编程的人来说，等于没有这个功能 ✗
        现在做成主界面的一页：共用术语表，启动/停止一个按钮，结果还能导出 ✓
        """
        page = ttk.Frame(notebook, padding=16)
        notebook.add(page, text="实时字幕")

        ttk.Label(page, text="实时字幕（看直播用）", style="Title.TLabel").pack(anchor="w")
        ttk.Label(page, text="抓电脑正在播的声音 → 在本机识别 → 翻译 → 屏幕下方一条悬浮字幕。\n"
                             "音频不出本机；只有识别出来的原文和中文会发给翻译接口（和普通任务一样）。",
                  style="Muted.TLabel", justify="left").pack(anchor="w", pady=(4, 12))

        row = ttk.Frame(page)
        row.pack(fill="x", pady=(0, 8))
        self.live_start_btn = ttk.Button(row, text="启动实时字幕", command=self.start_live)
        self.live_start_btn.pack(side="left")
        self.live_stop_btn = ttk.Button(row, text="停止", command=self.stop_live, state="disabled")
        self.live_stop_btn.pack(side="left", padx=8)
        ttk.Label(row, text="　说的语言：").pack(side="left")
        # 实时这一路**不给「自动识别」**：每 2 秒一个窗口各自判语言会来回跳 ✗
        self.live_lang_var = tk.StringVar(value=self.settings.get("live_language", "日语"))
        ttk.Combobox(row, textvariable=self.live_lang_var, values=["日语", "英语"],
                     state="readonly", width=7).pack(side="left")
        ttk.Label(row, text="　识别模型：turbo（实时专用，自动挑最快能用的）",
                  style="Muted.TLabel").pack(side="left")

        self.live_state = ttk.Label(page, text="状态：未运行", font=(FONT_FAMILY, 11))
        self.live_state.pack(anchor="w", pady=(6, 2))
        self.live_stats = ttk.Label(page, text="运行时长 —　延迟中位 —　每步 —　已出 0 句",
                                    style="Muted.TLabel")
        self.live_stats.pack(anchor="w")
        self.live_last = ttk.Label(page, text="最近一条：—", style="Muted.TLabel",
                                   wraplength=900, justify="left")
        self.live_last.pack(anchor="w", pady=(2, 8))

        box = ttk.LabelFrame(page, text="这一场的结果（在这个窗口启动的实时字幕）", padding=10)
        box.pack(fill="x", pady=(4, 6))
        self.live_export_srt = ttk.Button(box, text="导出 SRT（原文＋中文）…",
                                          command=lambda: self.export_live("srt"), state="disabled")
        self.live_export_srt.pack(side="left")
        self.live_export_txt = ttk.Button(box, text="导出 TXT…",
                                          command=lambda: self.export_live("txt"), state="disabled")
        self.live_export_txt.pack(side="left", padx=8)
        self.live_count = ttk.Label(box, text="还没有内容", style="Muted.TLabel")
        self.live_count.pack(side="left", padx=10)

        # 2026-10-29：单独打开的实时字幕（桌面图标）结果只在那个进程里，主界面按
        # 「运行记录」只读地把它认出来再导出 —— 不用再启动第二份，也不动正在跑的那一份 ✓
        extra = ttk.LabelFrame(page, text="单独打开的实时字幕（从桌面图标开的）", padding=10)
        extra.pack(fill="x", pady=(0, 8))
        self.live_detect_btn = ttk.Button(extra, text="识别正在运行的实时字幕",
                                          command=self.detect_external_live)
        self.live_detect_btn.pack(side="left")
        self.live_export_detected = ttk.Button(extra, text="导出识别到的这一场…",
                                               command=self.export_detected_live, state="disabled")
        self.live_export_detected.pack(side="left", padx=8)
        self.detected_live = None
        self.live_detected = ttk.Label(
            extra, text="点「识别」把那一场认出来（只读记录，不启动第二份）",
            style="Muted.TLabel", wraplength=820, justify="left")
        self.live_detected.pack(side="left", padx=10)

        ttk.Label(page, text="用法：先让电脑放出声音（视频、直播、游戏都行），再点「启动实时字幕」。\n"
                             "悬浮字幕窗上可以：暂停、换音源、调外观（透明度/字号/宽度）、当场加术语。\n"
                             "术语表用的就是「翻译与识别设置」页那一份（点过「保存设置」就生效）。\n"
                             "如果实时字幕是从桌面图标单独开的：不用在这个窗口再启动一份，\n"
                             "点「识别正在运行的实时字幕」，认出来以后点「导出识别到的这一场…」。",
                  style="Muted.TLabel", justify="left").pack(anchor="w", pady=(6, 0))
        self.refresh_live()           # 每秒刷一次这一页（没启动时也刷，句数会跟着变 ✓）

    def _api_config(self):
        """返回当前选中的 (provider, api_key, model)。"""
        prov = getattr(self, "_active_provider", core.DEFAULT_PROVIDER)
        key = self.api_key_var.get().strip()
        model = self.model_var.get().strip() or core.PROVIDER_DEFAULT_MODELS.get(prov, DEFAULT_MODEL)
        return prov, key, model

    def _refresh_provider_hint(self):
        if not hasattr(self, "provider_hint_var"):
            return
        prov = getattr(self, "_active_provider", core.DEFAULT_PROVIDER)
        if prov == "gemini":
            self.provider_hint_var.set(
                "填入 Google AI Studio（aistudio.google.com）申请的 Gemini API Key；"
                "推荐选 gemini-3.8-flash 或 gemini-4-hydrogen（支持手动输入任意新模型 ID）。")
        else:
            self.provider_hint_var.set("可填 DeepSeek 官方账户可用的模型 ID（非思考模式翻译）。")

    def _refresh_spend_label(self):
        if not hasattr(self, "spend_var"):
            return
        sess = float(getattr(self, "session_spent_cny", 0.0) or 0.0)
        tot = float(getattr(self, "total_spent_cny", 0.0) or 0.0)
        self.spend_var.set(
            f"大概花费：本次 {core.format_cny(sess)} · 累计 {core.format_cny(tot)}"
        )

    def record_spend(self, cny_amount):
        """累加实际调用的大概花费（人民币），刷新显示并静默持久化。"""
        delta = max(0.0, float(cny_amount or 0.0))
        if delta <= 0.0:
            return
        self.session_spent_cny = float(getattr(self, "session_spent_cny", 0.0) or 0.0) + delta
        self.total_spent_cny = float(getattr(self, "total_spent_cny", 0.0) or 0.0) + delta
        self._refresh_spend_label()
        try:
            self.settings["spent_stats"] = {"total_cny": round(self.total_spent_cny, 6)}
            data = self.read_settings()
            if data:
                data["spent_stats"] = self.settings["spent_stats"]
                atomic_write(CONFIG_PATH, json.dumps(data, ensure_ascii=False, indent=2))
        except Exception:                                     # noqa: BLE001
            pass

    def on_provider_changed(self):
        """在「DeepSeek 官方 / Google Gemini 官方」间切换，各自独立记忆密钥与模型。"""
        old_prov = getattr(self, "_active_provider", core.DEFAULT_PROVIDER)
        new_prov = core.provider_code(self.provider_var.get())
        if new_prov == old_prov:
            return
        old_key = self.api_key_var.get().strip()
        if old_key:
            self.provider_keys[old_prov] = old_key
        elif not self.remember_var.get():
            self.provider_keys.pop(old_prov, None)
        old_model = self.model_var.get().strip()
        if old_model:
            self.provider_models[old_prov] = old_model

        self._active_provider = new_prov
        env_var = "GEMINI_API_KEY" if new_prov == "gemini" else "DEEPSEEK_API_KEY"
        saved_key = self.provider_keys.get(new_prov, "")
        self.api_key_var.set(os.environ.get(env_var, "") or saved_key)
        self.remember_var.set(bool(saved_key) or bool(self.provider_keys))
        if hasattr(self, "model_combo"):
            self.model_combo.configure(values=list(core.PROVIDER_MODELS.get(new_prov, ())))
        self.model_var.set(self.provider_models.get(new_prov) or core.PROVIDER_DEFAULT_MODELS.get(new_prov, DEFAULT_MODEL))
        self._refresh_provider_hint()

    def live_language_code(self):
        """实时字幕页上选的语言 → 语言代码（日语 / 英语）。

        选了认不出来的值就退回日语 —— 那是这一路一直以来的默认，行为不变 ✓
        """
        return core.language_code(self.live_lang_var.get()) or "ja"

    def start_live(self):
        """启动实时字幕（浮窗 + 采集 + 识别 + 翻译）。"""
        if getattr(self, "live", None) is not None and self.live.started_at:
            return
        try:
            self.save_settings()          # 先把服务商/模型/术语表存进设置文件，实时这一边才读到同一份 ✓
        except Exception as exc:          # noqa: BLE001
            self.safe_log(f"启动实时字幕前保存设置失败（继续启动）：{type(exc).__name__}")
        prov, live_key, cur_model = self._api_config()
        live_model = cur_model if prov == "gemini" else DEFAULT_MODEL
        self._live_spent_recorded = 0.0
        try:
            if getattr(self, "live", None) is None:
                # 懒导入：live 这一套导入时会改 sys.path、拉声音库，
                # 不该在开软件的时候就做（用不到的人完全不受影响 ✓）
                from live.app import LiveApp
                self.live = LiveApp(master=self, language=self.live_language_code(),
                                    provider=prov, model=live_model, api_key=live_key)
            else:
                self.live.reload_glossary()
                self.live.language = self.live_language_code()
                self.live.provider_override = prov
                self.live.model_override = live_model
                self.live.key_override = live_key
            self.live.start()
        except Exception as exc:          # noqa: BLE001
            self.log(f"实时字幕启动失败：{type(exc).__name__}: {exc}")
            messagebox.showerror("实时字幕启动失败", friendly_errors.brief(exc))
            return
        self.live_state.configure(text="状态：运行中")
        self.live_start_btn.configure(state="disabled")
        self.live_stop_btn.configure(state="normal")
        self.live_export_srt.configure(state="normal")
        self.live_export_txt.configure(state="normal")
        self.log(f"实时字幕已启动（{core.provider_name(prov)} / {live_model}）—— 悬浮窗可以拖动、暂停、调外观；当场加术语立刻生效。")
        self.refresh_live()

    def stop_live(self):
        """停止实时字幕（收起浮窗，不影响主界面）。"""
        live = getattr(self, "live", None)
        if live is not None:
            try:
                live.stop()
            except Exception as exc:      # noqa: BLE001
                self.safe_log(f"停止实时字幕时出错（已忽略）：{type(exc).__name__}")
        self.live_state.configure(text="状态：未运行")
        self.live_start_btn.configure(state="normal")
        self.live_stop_btn.configure(state="disabled")
        self.log("实时字幕已停止。")

    def refresh_live(self):
        """每秒刷一次这一页的状态（运行时长 / 延迟中位 / 每步 / 句数 / 最近一条）。"""
        live = getattr(self, "live", None)
        try:
            if live is not None:
                st = live.stats()
                live_cny = float(st.get("cost_cny") or 0.0)
                if live_cny > float(getattr(self, "_live_spent_recorded", 0.0) or 0.0) + 1e-8:
                    delta = live_cny - float(getattr(self, "_live_spent_recorded", 0.0) or 0.0)
                    self._live_spent_recorded = live_cny
                    self.record_spend(delta)
                parts = st.get("parts") or {}
                part_txt = (f"　拆解 识别{parts['recog']:.1f}+等句{parts['assembly']:.1f}"
                            f"+翻译{parts['trans']:.1f}") if parts else ""
                cost_txt = (f"　大概花费 {core.format_cny(live_cny)}"
                            if (st.get("input_tokens") or st.get("output_tokens")) else "")
                self.live_stats.configure(
                    text=f"运行时长 {st['minutes']:.1f} 分钟　延迟中位 {st['median']:.1f}s　"
                         f"每步 {st['per_step']:.2f}s / 预算 {st['budget']:.1f}s　"
                         f"已出 {st['sentences']} 句{part_txt}{cost_txt}")
                if live.history:
                    last = live.history[-1]
                    self.live_last.configure(
                        text=f"最近一条：{last.get('zh') or ''}　〔{last.get('ja') or ''}〕")
                n = len(live.result_rows())
                self.live_count.configure(text=f"已攒下 {n} 句（可导出）" if n else "还没有内容")
                if st.get("capture_error"):
                    self.live_state.configure(text="状态：抓声音中断（请停止后重新启动）")
                elif live.started_at:
                    self.live_state.configure(
                        text="状态：运行中" + ("（已暂停）" if st["paused"] else ""))
            if live is None or not getattr(live, "started_at", None):
                hint = self._external_live_hint()
                self.live_state.configure(text=hint or "状态：未运行")
        except Exception as exc:          # noqa: BLE001
            self.safe_log(f"刷新实时字幕状态出错（已忽略）：{type(exc).__name__}")
        self.after(1000, self.refresh_live)

    def export_live(self, kind):
        """把这一场的结果导出去。

        为什么要做：实时字幕以前**完全没有导出** ✗ 直播完只能看，没法拿去精修或上传。
        """
        live = getattr(self, "live", None)
        rows = live.result_rows() if live is not None else []
        latest = {}
        for row in rows:                  # 半句与整句共用一个 id → 取最后一次（那就是整句）
            latest[row.get("id")] = row
        ordered = sorted(latest.values(), key=lambda r: r.get("start") or 0.0)
        cues = []
        prev_end = 0.0
        for index, r in enumerate(ordered, 1):
            source = (r.get("ja") or "").strip()
            zh = (r.get("zh") or "").strip()
            if not source or not zh:
                continue
            start = float(r.get("start") or 0.0)
            end = float(r.get("end") or 0.0)
            # 实时这一路的时间轴有两个已知毛病（2026-10-14 实测那份 161 条里 44 处重叠）：
            #   · 偶尔给出零长度/倒着的片段 → format_srt 会拒绝
            #   · 相邻两条**互相重叠** → 在 PR 里会闪、会叠字
            # 导出侧统一排开：起点不早于上一条的结束，时长至少 0.3 秒 ✓
            start = max(start, prev_end)
            if end <= start:
                end = start + 0.3
            prev_end = end
            cues.append(Cue(id=index, start=start, end=end, source=source, zh=zh))
        if not cues:
            messagebox.showinfo("还没有内容", "这一场还没有完整的中日对照，先启动听一会儿。")
            return
        default = time.strftime("实时字幕_%Y%m%d_%H%M") + "." + kind
        path = filedialog.asksaveasfilename(
            title="导出这一场的实时字幕", defaultextension="." + kind, initialfile=default,
            filetypes=[("SRT 字幕", "*.srt")] if kind == "srt" else [("文本文件", "*.txt")])
        if not path:
            return
        try:
            if kind == "srt":
                body = core.format_srt(cues, translated=True, language="ja", bilingual=True)
            else:
                body = "\n".join(line for c in cues for line in (c.source, c.zh, ""))
            with open(path, "w", encoding="utf-8", newline="") as handle:
                handle.write(body)
        except Exception as exc:          # noqa: BLE001
            self.log(f"实时字幕导出失败：{type(exc).__name__}: {exc}")
            messagebox.showerror("导出失败", friendly_errors.brief(exc))
            return
        self.log(f"实时字幕已导出 {len(cues)} 句 → {path}")
        messagebox.showinfo("导出好了", f"导出 {len(cues)} 句：\n{path}")

    def live_log_path(self):
        """实时字幕的运行记录（独立运行时也写这一份，主界面只读它）。"""
        return USER_DIR / "实时字幕_运行记录.txt"

    def _external_live_hint(self):
        """另一份实时字幕是不是正在写记录？是就给一句提示；只读文件时间，不碰它。"""
        try:
            age = time.time() - self.live_log_path().stat().st_mtime
        except OSError:
            return ""
        if age > 20:
            return ""
        return ("状态：检测到另一份实时字幕正在运行 —— 这里不用再启动，"
                "点「识别正在运行的实时字幕」就能把那一场认出来")

    def detect_external_live(self):
        """「识别」单独打开的那份实时字幕这一场（只读它的运行记录）。

        2026-10-29 使用者反馈：先单独开了实时字幕（桌面图标），再开字幕工坊 ——
        字幕工坊里看不到那一场，也就导不出来。原因：那一场的结果只在**那个进程的
        内存**里；两边唯一共用的痕迹是运行记录。这里只读记录文件：
        不启动第二份、不停止也不干扰正在跑的那一份 ✓

        认出之后不马上导出，而是把「几点开始、多少句、最近一句」显示在页面上，
        由使用者确认后再导 —— 这样他知道导的是哪一场。
        """
        live = getattr(self, "live", None)
        if live is not None and getattr(live, "started_at", None):
            messagebox.showinfo(
                "这一份正在当前窗口里跑",
                "当前这一份实时字幕就是从这个窗口启动的，直接用上面的"
                "「导出 SRT / 导出 TXT」即可。\n"
                "「识别正在运行的实时字幕」是给「从桌面图标单独打开的实时字幕」用的。")
            return
        from live import logimport
        path = self.live_log_path()
        if not path.is_file():
            messagebox.showinfo(
                "没找到运行记录",
                f"没有找到实时字幕的运行记录：\n{path}\n\n"
                "如果实时字幕刚打开，等它显示出第一条字幕，记录里才会写出来，再点一次。")
            return
        result = logimport.read_session(path)
        cues = result["cues"]
        if not cues:
            messagebox.showinfo(
                "这一场还没有完整句子",
                "运行记录里还没找到「整句」—— 刚启动时只有半句。\n"
                "等它出几条完整字幕，再点一次。")
            return
        self.detected_live = result
        started = result["started"] or "记录开头"
        self.live_detected.configure(
            text=f"识别到了：{started} 开始 · 这一场 {len(cues)} 句 · "
                 f"最近一句「{cues[-1]['zh']}」")
        self.live_export_detected.configure(state="normal")
        self.log(f"识别到另一份实时字幕的这一场：{len(cues)} 句（{started} 起）")

    def export_detected_live(self):
        """把刚「识别」出来的那一场导出（SRT 或 TXT，按保存的扩展名）。"""
        result = getattr(self, "detected_live", None)
        cues = (result or {}).get("cues") or []
        if not cues:
            messagebox.showinfo("还没识别", "先点「识别正在运行的实时字幕」，认出那一场之后再导出。")
            return
        default = time.strftime("实时字幕记录_%Y%m%d_%H%M") + ".srt"
        path_out = filedialog.asksaveasfilename(
            title="导出识别到的这一场实时字幕",
            defaultextension=".srt", initialfile=default,
            filetypes=[("SRT 字幕", "*.srt"), ("文本文件", "*.txt")])
        if not path_out:
            return
        kind = "txt" if path_out.lower().endswith(".txt") else "srt"
        rows = [Cue(id=index, start=c["start"], end=c["end"], source=c["ja"], zh=c["zh"])
                for index, c in enumerate(cues, 1)]
        try:
            if kind == "srt":
                body = core.format_srt(rows, translated=True, language="ja", bilingual=True)
            else:
                body = "\n".join(line for c in rows for line in (c.source, c.zh, ""))
            with open(path_out, "w", encoding="utf-8", newline="") as handle:
                handle.write(body)
        except Exception as exc:          # noqa: BLE001
            self.log(f"导出识别到的实时字幕失败：{type(exc).__name__}: {exc}")
            messagebox.showerror("导出失败", friendly_errors.brief(exc))
            return
        since = f"（记录从 {result['started']} 开始）" if result.get("started") else ""
        self.log(f"已导出识别到的实时字幕 {len(rows)} 句 → {path_out}")
        messagebox.showinfo(
            "导出好了",
            f"导出 {len(rows)} 句{since}：\n{path_out}\n\n"
            "说明：记录里没有每条的开始/结束时间，时间轴是按「显示时刻 − 延迟」估算的，\n"
            "拿去整理/参考够用；要精确时间轴请在字幕工坊里自己跑识别。")

    def toggle_more(self):
        """「更多操作」展开 / 收起 —— 不常用的东西默认不占地方。

        ⚠️ 这个方法必须放在 build_ui **之外**。
        之前它被插在 build_ui 中间，把后面半页代码（设置页 / 帮助页 / 诊断页）
        全变成了它的方法体 —— 那几页根本没建出来，一点按钮就 NameError。
        （使用者的诊断包直接指出了：app.py:458 toggle_more，NameError）

        用记状态的 self.more_open 而不是 winfo_ismapped()：
        后者在窗口没显示时永远是假，展开/收起会失灵，而且没法自动测。
        """
        self.more_open = not getattr(self, "more_open", False)
        if self.more_open:
            self.more_frame.grid()
            self.more_button.configure(text="收起 ▴")
        else:
            self.more_frame.grid_remove()
            self.more_button.configure(text="更多操作 ▾")

    def open_easy_guide(self):
        import webbrowser
        guide = APP_DIR / "guide.html"
        if not guide.is_file():
            messagebox.showinfo("小白指南", "请打开懒人安装包中的 guide.html，或运行安装器重新安装 / 修复。")
            return
        for env in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
            edge = Path(os.environ.get(env, "")) / "Microsoft/Edge/Application/msedge.exe"
            if edge.is_file():
                try:
                    subprocess.Popen([str(edge), str(guide)])
                    return
                except OSError:
                    pass
        webbrowser.open(guide.as_uri())

    def open_about(self):
        """作者署名与第三方组件说明；随包附带时用系统默认程序打开。"""
        about = APP_DIR / "关于本软件.txt"
        if about.is_file():
            try:
                os.startfile(about)
                return
            except (AttributeError, OSError):
                import webbrowser
                webbrowser.open(about.as_uri())
                return
        messagebox.showinfo(
            "关于本软件",
            "字幕工坊  v" + APP_VERSION + "\n\n"
            "作者：lin1024-star（心非）\n"
            "https://github.com/lin1024-star/zimu-studio\n\n"
            "本软件免费公开使用。人声分离模型 Kim_Vocal_2 来自 Ultimate Vocal "
            "Remover (UVR) 项目（开发者 Anjok07、aufr33 等），此处致谢。\n"
            "完整第三方组件清单见安装包内的 THIRD_PARTY.txt。",
        )

    def log(self, message):
        self.logs.configure(state="normal")
        self.logs.insert("end", time.strftime("%H:%M:%S") + "  " + message + "\n")
        self.logs.see("end")
        self.logs.configure(state="disabled")

    @property
    def busy(self):
        return self.proc is not None

    def set_busy(self, active):
        for control in self.busy_controls:
            if active:
                control.state(["disabled"])
            else:
                control.state(["!disabled"])
        for text in (self.source_text, self.zh_text, self.glossary):
            text.configure(state="disabled" if active else "normal")
        self.stop_button.configure(state="normal" if active else "disabled")
        if not active:
            self.sync_subtitle_mode()

    def sync_subtitle_mode(self):
        chinese = (self.project or {}).get("subtitle_mode") == "chinese"
        self.source_label.configure(text="中文字幕校对" if chinese else "原文校对")
        self.zh_label.configure(text="中文预览（直接修改左侧）" if chinese else "中文校对")
        self.tree.heading("source", text="中文字幕" if chinese else "原文字幕")
        self.tree.heading("zh", text="中文预览" if chinese else "中文字幕")
        self.full_export_button.configure(text="导出中文字幕…" if chinese else "导出文件…")
        self.source_export_button.configure(text="仅导出中文…" if chinese else "仅导出原文…")
        self.zh_text.configure(state="disabled" if chinese or self.busy else "normal")
        if getattr(self, "ass_style_button", None) is not None:
            self.ass_style_button.configure(
                text="ASS 样式…" if (self.project or {}).get("ass") else "ASS 样式（需先导入 .ass）…")

    def refresh_queue_list(self):
        if self.queue_list is None:
            return
        self.queue_list.delete(0, "end")
        for p in self.queue_files:
            self.queue_list.insert("end", Path(p).name)

    def add_queue_files(self):
        paths = filedialog.askopenfilenames(title="添加多个视频 / 音频 / 字幕到队列", filetypes=[
            ("视频 / 音频 / 字幕", "*.mp4 *.mkv *.mov *.avi *.webm *.m4v *.ts *.mp3 *.wav *.m4a *.flac *.srt *.ass"), ("所有文件", "*.*")])
        for p in paths:
            if p not in self.queue_files:
                self.queue_files.append(p)
        self.refresh_queue_list()
        if paths:
            self.log(f"队列现有 {len(self.queue_files)} 个文件。")

    def clear_queue(self):
        self.queue_files = []
        self.refresh_queue_list()
        self.log("队列已清空。")

    def refresh_ass_styles(self):
        names = ["Default"]
        path = self.ass_style_var.get().strip()
        if path and Path(path).is_file():
            try:
                from core import parse_ass_template
                parts = parse_ass_template(Path(path).read_text(encoding="utf-8-sig", errors="replace"))
                if parts and parts[2]:
                    names = list(parts[2].keys())
            except (OSError, ValueError):
                pass
        self.ass_style_combo.configure(values=names)
        if self.ass_style_name_var.get() not in names:
            self.ass_style_name_var.set(names[0])

    def choose_ass_style(self):
        path = filedialog.askopenfilename(title="选择 ASS 样式模板（可选）", filetypes=[("ASS 字幕样式", "*.ass"), ("所有文件", "*.*")])
        if not path:
            return
        try:
            from core import parse_ass_template
            parts = parse_ass_template(Path(path).read_text(encoding="utf-8-sig", errors="replace"))
            if not parts or not parts[2]:
                messagebox.showerror("样式模板", "这个文件里没有可用的 [V4+ Styles] 样式，请换一个 .ass 模板。")
                return
        except (OSError, ValueError):
            messagebox.showerror("样式模板", "无法读取该文件。")
            return
        self.ass_style_var.set(path)
        self.refresh_ass_styles()
        self.log(f"已导入 ASS 样式模板：{Path(path).name}，可选样式 {len(parts[2])} 个。")

    def _ass_styles(self, path=None):
        """读一份 .ass 的样式表。path 为空就读当前项目导入的那份。"""
        import ass
        try:
            if path:
                return ass.Document.load(path, require_events=False).styles
            meta = (self.project or {}).get("ass") or {}
            document = ass.Document.from_parts(meta["text"], meta["encoding"],
                                               meta.get("bom", ""), meta.get("eol", "lf"))
            return document.styles
        except (KeyError, ValueError, OSError):
            return {}

    def edit_ass_style(self):
        """改样式：字号、字体、颜色、描边。样式来源二选一，选哪一套都能改。"""
        meta = (self.project or {}).get("ass")
        if not meta:
            messagebox.showinfo("ASS 样式",
                                "改样式需要先从 .ass 导入字幕：\n\n"
                                "点「打开项目 / SRT…」，选一个 .ass 文件，"
                                "内容类型选「中文 ASS（保留原格式）」，确定后再点这个按钮。\n\n"
                                "样式表是从那份 .ass 里读出来的，所以必须先导入。")
            return
        sources = {}
        own = self._ass_styles()
        if own:
            sources["keep"] = {"label": "导入文件里的样式（%d 个）" % len(own), "styles": own}
        template = self.ass_style_var.get().strip()
        if template:
            found = self._ass_styles(template)
            if found:
                sources["template"] = {"label": "我的模板：%s（%d 个）" % (Path(template).name, len(found)),
                                       "styles": found, "preferred": self.ass_style_name_var.get().strip()}
        if not sources:
            messagebox.showinfo("ASS 样式", "这份文件里没有能识别的样式表，无法改样式。")
            return
        dialog = AssStyleDialog(self, sources, self.project.get("ass_style_mode", "keep"), meta.get("style_edits"))
        self.wait_window(dialog)
        if dialog.result is None:
            return
        meta["style_edits"] = dialog.result["edits"]
        meta["font_sizes"] = dialog.result["font_sizes"]
        self.project["ass_style_mode"] = dialog.result["source"]
        self.save_current(silent=True)
        changed = []
        for name, changes in dialog.result["edits"].items():
            changed.append("%s（%s）" % (name, "、".join(sorted(changes))))
        self.log("ASS 样式已保存：" + ("；".join(changed) if changed else "没有改动")
                 + "。导出时写入，原 .ass 与模板文件都不会被改动。")
        self.status_var.set("ASS 样式已保存，导出时生效。")

    def choose_source(self):
        path = filedialog.askopenfilename(title="选择视频、音频或已有字幕", filetypes=[
            ("视频 / 音频 / 字幕", "*.mp4 *.mkv *.mov *.avi *.webm *.m4v *.ts *.mp3 *.wav *.m4a *.flac *.srt *.ass"), ("所有文件", "*.*")])
        if path:
            if not self.save_current(silent=True):
                return
            if Path(path).suffix.lower() in (".srt", ".ass"):
                self.import_subtitles(path)
                return
            self._load_source(path)

    def _load_source(self, path):
        self.project, self.project_path, self.selected_id = None, None, None
        self.force_var.set(False)
        self.source_var.set(path)
        self.tree.delete(*self.tree.get_children())
        self.summary_var.set("尚未识别；可以先识别原文，也可以一次完成识别与翻译。")
        self.clear_editor()
        self.progress["value"] = 0
        self.status_var.set("已选择素材。")
        self.sync_subtitle_mode()
        self.update_ccheck_button(None)

    def choose_output(self):
        path = filedialog.askdirectory(title="选择项目输出目录")
        if path:
            self.out_var.set(path)
            if self.project_path:
                self.log("当前打开的项目继续保存在原位置；新输出目录对下次选择的素材生效。")

    def choose_model(self):
        path = filedialog.askdirectory(title="选择完整的 faster-whisper 模型目录")
        if path:
            self.local_model_var.set(path)

    def open_project(self):
        path = filedialog.askopenfilename(title="打开以前保存的字幕或项目", filetypes=[("项目 / 字幕", "*.json *.srt *.ass"), ("字幕（SRT / ASS）", "*.srt *.ass"), ("字幕项目", "*.json")])
        if path:
            if not self.save_current(silent=True):
                return
            if Path(path).suffix.lower() in (".srt", ".ass"):
                self.import_subtitles(path)
                return
            try:
                self.reload_project(path)
                self.force_var.set(False)
                self.source_var.set(self.project.get("input", ""))
                lang = self.project.get("language")
                self.lang_var.set(core.language_name(lang))
                profile = self.project.get("translation_profile", {})
                if profile:
                    saved_m = profile.get("model", DEFAULT_MODEL)
                    if core.infer_provider(saved_m) == getattr(self, "_active_provider", core.DEFAULT_PROVIDER):
                        self.model_var.set(saved_m)
                    self.glossary.delete("1.0", "end")
                    self.glossary.insert("1.0", profile.get("glossary", ""))
                else:
                    # 这一期还没翻译过：输入框回到「全局默认」，别把上一期的术语表留在框里
                    self.glossary.delete("1.0", "end")
                    self.glossary.insert("1.0", self.settings.get("glossary", ""))
                self.refresh_glossary_hint()
                self.status_var.set("项目已载入，可编辑、导出或继续翻译。")
            except UserError as exc:
                messagebox.showerror("无法打开", friendly_errors.brief(exc))

    def import_subtitles(self, path):
        if self.busy:
            return
        dialog = SrtImportDialog(self, path)
        self.wait_window(dialog)
        if dialog.result is None:
            return
        if not self.out_var.get().strip():
            self.choose_output()
            if not self.out_var.get().strip():
                return
        try:
            project_path = store_imported_project(dialog.result, self.out_var.get().strip())
            self.reload_project(project_path)
            self.source_var.set(dialog.result["input"])
            self.lang_var.set(core.language_name(dialog.result["language"]))
            self.force_var.set(False)
            self.progress["value"] = 0
            self.status_var.set("已有字幕已导入并保存为项目；可直接校对和导出，未调用翻译 API。")
            self.log("已建立可继续编辑的 project.json；下次打开此项目即可保留所有校对结果。")
            self.notebook.select(0)
            if Path(path).suffix.lower() == ".ass":
                confirm = AssTimingConfirmDialog(self, context="import")
                self.wait_window(confirm)
                if confirm.result and confirm.result.get("apply"):
                    self._apply_timing_rule_to_project(confirm.result["rule"])
        except (UserError, OSError) as exc:
            messagebox.showerror("无法保存导入项目", save_error_text(exc))

    def add_cue(self):
        if self.busy:
            return
        if not self.project:
            messagebox.showinfo("先载入字幕", "请先打开项目 / SRT，或完成一次原文识别。")
            return
        if not self.save_current(silent=True):
            return
        current = next((r for r in self.project["cues"] if r["id"] == self.selected_id), None)
        start = current["end"] if current else 0.0
        following = [r["start"] for r in self.project["cues"] if r["start"] > start]
        end = min(start + 2, min(following)) if following else start + 2
        dialog = AddCueDialog(self, start, end, self.project.get("subtitle_mode") == "chinese")
        self.wait_window(dialog)
        if dialog.result is None:
            return
        c = dialog.result
        try:
            updated, selected = insert_project_cue(self.project, c.start, c.end, c.source, c.zh)
            save_project(self.project_path, updated)
            self.selected_id = selected
            self.reload_project(self.project_path)
            self.tree.see(str(selected))
            self.status_var.set("新增字幕已保存并按时间插入。其他字幕和译文已保留。")
        except (UserError, OSError) as exc:
            messagebox.showerror("无法添加字幕", save_error_text(exc))

    def report_issue(self):
        """「这句识别错了」：把这条抄下来，攒着交给懂日语的人。

        使用者判断不了「正确的日文该怎么写」，但一眼看得出中文不对
        （"喜欢吃饭的警察"）。所以这里只让他用中文写一句哪里不对，
        日文原文由程序自己抄进文件 —— 他一个字日文都不用打。
        """
        row = next((r for r in (self.project or {}).get("cues", []) if r["id"] == self.selected_id), None)
        if row is None:
            messagebox.showinfo("先选一条", "在上面的列表里点一下不对劲的那条字幕，再来标错。")
            return
        name = (self.project or {}).get("name") or Path(self.project_path or "").stem
        dialog = JaIssueDialog(self, row, name, saved_count=ja_fix.count_issues())
        self.wait_window(dialog)
        if dialog.result is None:
            return
        note = dialog.result.get("note", "")
        # 他写清楚了「应该是什么意思」→ 软件自己反推正确日文、核对、写进纠正表
        if ja_fix.note_keywords(note) and self.api_key_var.get().strip():
            self.auto_fix_issue(row, name, note)
        else:
            if ja_fix.note_keywords(note) is False and not self.api_key_var.get().strip():
                self.log("没有填 API 密钥，跳过自动推写法，改为记下来。")
            self.save_issue(row, name, note)

    def auto_fix_issue(self, row, name, note):
        """自动那一步：拿他的中文期望反推正确日文 → 试翻核对 → 写进纠正表并立刻生效。

        为什么能行（2026-10-12 实测，一句真错的字幕）：
          · 只给这一句+上下文让模型自己猜   → 0/5（它猜 おしょく / お食事 / 追い…）
          · 给「这一句 + 现在译文 + 他期望的中文」→ **5/5 全对**
        所以他的中文反馈就是那把钥匙 —— 他不用懂日文。
        """
        prov, key, model = self._api_config()
        glossary = self.glossary.get("1.0", "end-1c").strip()
        cues = (self.project or {}).get("cues") or []
        idx = next((i for i, r in enumerate(cues) if r["id"] == row["id"]), None)
        context = ([cues[i].get("source") or "" for i in range(max(0, idx - 3), min(len(cues), idx + 4))
                    if i != idx] if idx is not None else [])
        language = (self.project or {}).get("language") or "ja"
        before_zh = row.get("zh") or ""
        keywords = ja_fix.note_keywords(note)
        self.status_var.set("正在问模型：这句正确的日文该怎么写…")
        self.log(f"第 {row['id']} 条：拿你说的「{note}」去反推正确写法，并试翻一次核对。")
        box = {"done": False, "fix": None, "zh": "", "ok": None, "error": None, "cny": 0.0}

        def work():
            try:
                client = DeepSeekClient(key, model, provider=prov)
                box["fix"] = ja_fix.guess_fix(row.get("source") or "", before_zh, note, context,
                                              client,
                                              language=(self.project or {}).get("language") or "ja")
                if box["fix"]:
                    cue = Cue(row["id"], row["start"], row["end"], box["fix"]["fixed"])
                    got = client.translate_safe([cue], language, [], glossary)
                    box["zh"] = got.get(row["id"], "")
                    try:
                        # 让模型当判官：改后的译文对不对得上他说的意思。
                        # （本地关键词匹配在"旧译文本来就有这个词"和"换个同义词"时会误判，实测踩过）
                        box["ok"] = ja_fix.judge_fix(note, before_zh, box["zh"], client)
                    except Exception:                        # noqa: BLE001
                        box["ok"] = None
                box["cny"] = client.spent()["cny"]
            except Exception as exc:                     # noqa: BLE001
                box["error"] = exc
            finally:
                box["done"] = True

        threading.Thread(target=work, daemon=True).start()
        self.after(200, lambda: self._wait_auto_fix(box, row, name, note, before_zh, keywords))

    def _wait_auto_fix(self, box, row, name, note, before_zh, keywords):
        """等后台那几下跑完（不卡界面），然后决定是写表还是记下来。"""
        if not box["done"]:
            self.after(200, lambda: self._wait_auto_fix(box, row, name, note, before_zh, keywords))
            return
        if box.get("cny"):
            self.record_spend(box["cny"])
        self.status_var.set("")
        fix = box["fix"]
        if box["error"] is not None:
            self.log(f"自动推写法失败（{type(box['error']).__name__}），改为记下来。")
            self.save_issue(row, name, note)
            return
        if not fix:
            self.log("模型看不出这句哪里听错了，改为记下来留给懂日语的人。")
            self.save_issue(row, name, note)
            return
        approved = box["ok"]
        if approved is None:      # 判官没答上来时，退回本地关键词兜底
            approved = ja_fix.matches_note(before_zh, box["zh"], keywords)
            self.log("判官没答上来，改用本地关键词兜底核对。")
        if not approved:
            # 机器自己不确定 —— 但**使用者说了算**：把改法和试翻结果摆给他，让他决定。
            self.log(f"机器不确定（试翻出来是「{box['zh']}」），交给他决定要不要用。")
            dialog = JaFixConfirmDialog(
                self, row, fix, box["zh"],
                f"按这个改法试翻出来的中文是「{box['zh']}」，跟你要的意思对不上。")
            self.wait_window(dialog)
            if dialog.result != "apply":
                if dialog.result == "record":
                    self.save_issue(row, name, note)
                return
            self.log(f"他说了算：按 {fix['wrong']} = {fix['right']} 写进纠正表。")
        # 先问范围再写：只对这一期（默认）/ 所有视频 / 先不改
        scope_dialog = RuleScopeDialog(self, fix["wrong"], fix["right"],
                                       row.get("source") or "")
        self.wait_window(scope_dialog)
        if scope_dialog.result is None:
            self.log("他没选范围，这条先记下来，没有动纠正表。")
            self.save_issue(row, name, note)
            return
        self.write_rule(row, fix, box["zh"], note, scope=scope_dialog.result)

    def write_rule(self, row, fix, trial_zh, note, scope="local"):
        """把规则写下来，并立刻套到当前项目上。

        scope = "local"：写进**这个项目**（只对这一期生效，换别的视频不受影响）—— 默认
        scope = "global"：写进数据根目录的「日文纠正表.txt」，以后每一期都套用
        """
        state = "new"
        if scope == "local":
            state = ja_fix.add_project_rule(self.project, fix["wrong"], fix["right"], note)
            if state in ("new", "exists"):
                if self.project_path:
                    core.save_project(self.project_path, self.project)
        else:
            state = ja_fix.append_rule(fix["wrong"], fix["right"], note)
        if state == "conflict":
            where = "这个项目里" if scope == "local" else "纠正表里"
            messagebox.showwarning("已经有别的改法",
                                   f"{where}已经有「{fix['wrong']} = 别的写法」，没有覆盖它。\n\n"
                                   f"这次的改法是：{fix['wrong']} = {fix['right']}")
            return
        if state == "error":
            self.log("没能写下来（可能文件不可写），改为把这句记进待处理。")
            self.save_issue(row, "", note)
            return
        changed = self.apply_rule_now(fix["wrong"], fix["right"])
        if state == "exists":
            self.log(f"本来就有「{fix['wrong']} = {fix['right']}」，这次只把项目里剩下的改成一致。")
        elif scope == "local":
            self.log(f"已写进**这一期**的规则：{fix['wrong']} = {fix['right']}（别的视频不受影响）")
        else:
            self.log(f"已写进全局纠正表：{fix['wrong']} = {fix['right']}（以后每一期都套用）")
        # 中文也要跟着变 —— 否则他看到的中文还是旧的（纠正表只改日文原文）
        redone = self.retranslate_cues(set(changed) | {row["id"]})
        messagebox.showinfo(
            "改好了",
            f"这句的原句：{row.get('source') or ''}\n"
            f"改对之后：{fix['fixed']}\n"
            f"试翻结果：trial_zh\n\n"
            f"这条改法：{fix['wrong']} = {fix['right']}\n"
            + ("**只用在这一期**（存在这个项目里，跟着这段素材走；别的视频不受影响）。\n"
               if scope == "local" else
               "**所有视频都套用**（写进了日文纠正表；以后哪一期真的说了「%s」，也会被改掉）。\n"
               % fix["wrong"]) +
            f"本片改了 {len(changed)} 条原文，中文重翻了 {redone} 条。")

    def retranslate_cues(self, ids):
        """把指定条目的中文重新翻一遍。

        为什么必须做：纠正表改的是**日文原文**，而项目里存着的中文是以前翻好的，
        不重翻就不会变 —— 使用者会以为"标了没用"。
        """
        ids = {int(i) for i in ids if i is not None}
        rows = [r for r in (self.project or {}).get("cues") or [] if r["id"] in ids]
        prov, key, model = self._api_config()
        if not rows or not key or not self.project_path:
            return 0
        try:
            client = DeepSeekClient(key, model, provider=prov)
            glossary = self.glossary.get("1.0", "end-1c").strip()
            language = (self.project or {}).get("language") or "ja"
            got = client.translate_safe(
                [Cue(r["id"], r["start"], r["end"], r.get("source") or "") for r in rows],
                language, [], glossary)
            self.record_spend(client.spent()["cny"])
        except Exception as exc:                             # noqa: BLE001
            self.log(f"中文重翻失败（{type(exc).__name__}），原文已经改对了，中文可以稍后补翻。")
            return 0
        count = 0
        for r in rows:
            zh = got.get(r["id"])
            if zh:
                r["zh"] = zh
                count += 1
        if count:
            try:
                save_project(self.project_path, self.project)
            except OSError as exc:
                self.log(f"中文重翻后存盘失败：{exc}")
                return 0
            self.reload_project(self.project_path)
        return count

    def apply_rule_now(self, wrong, right):
        """把刚确认的规则立刻套到当前项目上（只动日文原文），并存盘。

        返回**被改动的条号列表**（中文要不要跟着重翻由调用方决定）。
        """
        if not self.project or not self.project_path:
            return []
        cues = [Cue(r["id"], r["start"], r["end"], r.get("source") or "", r.get("zh") or "")
                for r in self.project["cues"]]
        fixed, report = ja_fix.fix_cues(cues, table=[(wrong, right)])
        if not report["changes"]:
            return []
        changed = set()
        by_id = {c.id: c for c in fixed}
        for row in self.project["cues"]:
            c = by_id.get(row["id"])
            if c is not None and c.source != (row.get("source") or ""):
                row["source"] = c.source
                changed.add(row["id"])
        try:
            save_project(self.project_path, self.project)
        except OSError as exc:
            self.log(f"改好了但存盘失败：{exc}")
            return []
        self.reload_project(self.project_path)
        return sorted(changed)

    def save_issue(self, row, name, note):
        """真正写文件那一步（和弹窗分开，方便单独测）。返回有没有记下。"""
        path, block, status = ja_fix.record_issue(name, row, note)
        if status == "duplicate":
            messagebox.showinfo("已经记过了", f"这一条之前就记过，这次没有重复写。\n\n文件：{path}")
            return False
        if status != "new":
            messagebox.showwarning("没写进去", f"没能写进文件（可能被占用、或者没有写入权限）。\n\n文件：{path}")
            return False
        copied = ""
        try:
            self.clipboard_clear()
            self.clipboard_append(block)
            copied = "，并复制到了剪贴板"
        except tk.TclError:
            pass
        total = ja_fix.count_issues()
        self.log(f"已记下第 {row.get('id')} 条「识别可能有误」（待处理共 {total} 条）：{path}")
        messagebox.showinfo(
            "记下来了",
            f"第 {row.get('id')} 条已经记下{copied}。\n\n"
            f"文件在：{path}\n目前一共记了 {total} 条。\n\n"
            "怎么处理：把里面「日文原文」那一行拿给懂日语的人看一眼，\n"
            "问出正确写法后，填进同目录的「日文纠正表.txt」，写成「错的 = 对的」。\n"
            "填完以后，同样的错在以后的项目里就不会再出现了。")
        return True

    def set_duration(self):
        if self.busy:
            return
        if not self.project or not self.project["cues"]:
            messagebox.showinfo("先载入字幕", "请先打开项目 / SRT，或完成原文识别。")
            return
        if not self.save_current(silent=True):
            return
        dialog = DurationDialog(self, self.project, self.selected_id)
        self.wait_window(dialog)
        if dialog.result is None:
            return
        try:
            _updated, report, backup = save_duration_change(self.project_path, self.project, **dialog.result)
            self.reload_project(self.project_path)
            if report["changed_count"]:
                self.status_var.set(f"已调整 {report['changed_count']} 条字幕时长；原文与译文保留。")
                self.log("调时前项目备份：" + str(backup))
            else:
                self.status_var.set("当前字幕时间已符合设置，无需修改。")
        except (UserError, OSError) as exc:
            messagebox.showerror("无法保存时长", save_error_text(exc))

    def set_offset(self):
        """整体偏移时间轴：整条轨一起提前或延后，不改时长也不动文本。"""
        if not self.project:
            messagebox.showinfo("先载入字幕", "请先打开项目 / SRT，或完成原文识别。")
            return
        if not self.save_current(silent=True):
            return
        dialog = OffsetDialog(self, self.project, self.selected_id)
        self.wait_window(dialog)
        if dialog.result is None:
            return
        try:
            _updated, report, backup = save_offset_change(self.project_path, self.project, **dialog.result)
            self.reload_project(self.project_path)
            if report["changed_count"]:
                moved = report["effective_ms"] / 1000
                direction = "往后挪" if moved > 0 else "往前挪"
                self.status_var.set(f"已把 {report['changed_count']} 条字幕整体{direction} "
                                    f"{abs(moved):g} 秒；原文与译文保留。")
                self.log("平移前项目备份：" + str(backup))
                if report["clamped"]:
                    self.log(f"注意：请求偏移 {report['requested_ms'] / 1000:g} 秒，"
                             f"但最早一条在 {report['earliest_ms'] / 1000:g} 秒处，"
                             f"为避免出现负数，实际只挪了 {abs(moved):g} 秒。")
            else:
                self.status_var.set("偏移量为 0，字幕没有变化。")
        except (UserError, OSError) as exc:
            messagebox.showerror("无法保存偏移", save_error_text(exc))

    def glossary_marks(self):
        """按术语表算出每条字幕的术语命中：{id: (显示文字, 底色标签)}。

        术语表里按「原文 = 译名」一行一条写；命中而译文里没有对应的译名，就标出来——
        那才是真正要核对的东西。整个过程纯本地计算，不联网、不花钱，也不改字幕本身。
        """
        terms = parse_glossary(self.glossary.get("1.0", "end-1c"))
        marks = {}
        if not terms or not self.project:
            return marks
        for row in self.project["cues"]:
            matched, missing = glossary_hits(terms, row.get("source") or "", row.get("zh") or "")
            if not matched and not missing:
                continue
            parts = ["%s=%s" % (term, value) for term, value in matched]
            parts += ["⚠%s=%s" % (term, value) for term, value in missing]
            shown = parts[:3]
            if len(parts) > 3:
                shown.append("等 %d 个" % len(parts))
            marks[row["id"]] = ("、".join(shown), "term_miss" if missing else "term_ok")
        return marks

    def apply_glossary_marks(self):
        """刷新列表里的术语标记。改术语表会立刻重算，不需要重新翻译。"""
        if not getattr(self, "tree", None):
            return
        marks = self.glossary_marks()
        for row in (self.project or {}).get("cues", []):
            ident = str(row["id"])
            if not self.tree.exists(ident):
                continue
            label, tag = marks.get(row["id"], ("", ""))
            values = (row["id"], timestamp(row["start"]) + " — " + timestamp(row["end"]),
                      row.get("source") or "", row.get("zh") or "待翻译", label)
            self.tree.item(ident, values=values, tags=(tag,) if tag else ())

    def reload_project(self, path):
        p = load_project(path)
        selected = self.selected_id if self.project_path == str(path) else None
        self.selected_id = None
        self.project_path, self.project = str(path), p
        rows = {str(c["id"]): c for c in p["cues"]}
        for item in self.tree.get_children():
            if item not in rows:
                self.tree.delete(item)
        for position, (ident, c) in enumerate(rows.items()):
            values = (c["id"], timestamp(c["start"]) + " — " + timestamp(c["end"]), c["source"], c["zh"] or "待翻译")
            if self.tree.exists(ident):
                self.tree.item(ident, values=values)
            else:
                self.tree.insert("", "end", iid=ident, values=values)
            self.tree.move(ident, "", position)
        count = sum(bool(clean(c["zh"])) for c in p["cues"])
        self.summary_var.set(f"原语言：{p.get('language', '—')}     原文 {len(p['cues'])} 条     中文 {count} 条")
        self.apply_glossary_marks()
        if selected and str(selected) in rows:
            self.selected_id = selected
            self.tree.selection_set(str(selected))
        elif rows:
            self.selected_id = int(next(iter(rows)))
            self.tree.selection_set(next(iter(rows)))
        if not rows:
            self.clear_editor()
        self.sync_subtitle_mode()
        self.refresh_glossary_hint()          # 有项目了 → 提示里的作用范围要从「全局默认」变「本期」
        self.select_cue()
        check = self.saved_chinese_check()
        self.update_ccheck_button(len(check["items"]) if check is not None else None)

    def clear_editor(self):
        for text in (self.source_text, self.zh_text):
            old = text.cget("state")
            text.configure(state="normal")
            text.delete("1.0", "end")
            text.configure(state=old)
        self.time_start.set("")
        self.time_end.set("")

    def select_cue(self, _event=None):
        selected = self.tree.selection()
        if not selected or not self.project:
            return
        new_id = int(selected[0])
        if self.selected_id != new_id and not self.busy:
            if not self.save_current(silent=True, refresh=False):
                if self.selected_id and self.tree.exists(str(self.selected_id)):
                    self.tree.selection_set(str(self.selected_id))
                return
        self.selected_id = new_id
        row = next((r for r in self.project["cues"] if r["id"] == new_id), None)
        if not row:
            return
        for text, value in ((self.source_text, row["source"]), (self.zh_text, row["zh"])):
            state = text.cget("state")
            text.configure(state="normal")
            text.delete("1.0", "end")
            text.insert("1.0", value)
            text.configure(state=state)
        self.time_start.set(timestamp(row["start"]))
        self.time_end.set(timestamp(row["end"]))

    def save_current(self, silent=False, refresh=True):
        if self.busy or not self.project or not self.selected_id:
            return True
        row = next((r for r in self.project["cues"] if r["id"] == self.selected_id), None)
        if not row:
            return True
        try:
            source = clean(self.source_text.get("1.0", "end-1c"))
            zh = clean(self.zh_text.get("1.0", "end-1c"))
            if self.project.get("subtitle_mode") == "chinese":
                zh = source
            c = Cue(row["id"], parse_time(self.time_start.get()), parse_time(self.time_end.get()), source, zh)
            c.validate()
            updated = {"id": c.id, "start": c.start, "end": c.end, "source": c.source, "zh": c.zh}
            if updated == row:
                return True
            old = dict(row)
            row.update(updated)
            try:
                save_project(self.project_path, self.project)
            except OSError:
                row.update(old)
                raise
            values = (c.id, timestamp(c.start) + " — " + timestamp(c.end), c.source, c.zh or "待翻译", "")
            self.tree.item(str(c.id), values=values)
            self.apply_glossary_marks()
            if self.project.get("subtitle_mode") == "chinese":
                self.zh_text.configure(state="normal")
                self.zh_text.delete("1.0", "end")
                self.zh_text.insert("1.0", zh)
                self.zh_text.configure(state="disabled")
            count = sum(bool(clean(r["zh"])) for r in self.project["cues"])
            self.summary_var.set(f"原文 {len(self.project['cues'])} 条     中文 {count} 条")
            if not silent:
                self.log(f"已保存第 {c.id} 条修改；保留当前填写的译文。")
            return True
        except (UserError, OSError) as exc:
            messagebox.showerror("无法保存修改", save_error_text(exc))
            return False

    def refresh_model_hint(self):
        """把本机已有的模型标出来，并顺手把**当前选中模型的长短处**写在旁边。

        下拉里六个模型长得一样，选到没下的那个会先下几百 MB 到 3 GB，
        使用者有权在下拉旁边就看见"这个多大、多快、多准、要不要先下"。
        """
        ready = [name for name in BUILTIN_MODEL_REPOS
                 if local_model_status(name, str(USER_DIR / "models"))]
        chosen = self.asr_var.get().strip()
        pros = model_pros_cons(chosen) if chosen in MODEL_PROFILES else ""
        if ready:
            line = "本机已有：" + "、".join(ready) + "；选其他的需要先下载"
        else:
            line = "本机还没有模型，首次使用会自动下载"
        if chosen in MODEL_PROFILES:
            info = MODEL_PROFILES[chosen]
            state = "已下载" if chosen in ready else f"未下载（约 {info['mb']} MB）"
            # 下拉旁边只放"一眼能比"的：下载状态 + 速度 + 质量；完整说明在下面的对照表
            line = (f"{chosen}：{state}　·　速度 {'★' * info['speed']}{'☆' * (5 - info['speed'])}"
                    f"　质量 {'★' * info['quality']}{'☆' * (5 - info['quality'])}")
        self.model_hint_var.set(line)
        if hasattr(self, "selected_model_var"):
            self.selected_model_var.set(f"当前选择：{model_pros_cons(chosen)}" if pros else "")

    def refresh_hardware_hint(self):
        """自动检测这台机器，并给出推荐（只给依据，选哪个由使用者决定）。"""
        profile = hardware_profile()
        self.hardware_var.set(profile_text(profile))
        model, reason = recommend_model(profile)
        self.recommended_model = model
        self.recommend_var.set(f"{model}　——　{reason}")
        self.detect_var.set(f"{profile_text(profile)}　→　推荐 {model}（{reason}）")
        self.refresh_model_hint()

    def apply_recommended_model(self):
        """把识别模型切到推荐的那个（使用者点的，不是自动改的）。"""
        model = getattr(self, "recommended_model", "") or recommend_model(hardware_profile())[0]
        self.asr_var.set(model)
        self.refresh_model_hint()
        self.log(f"识别模型已切换为 {model}（按本机配置推荐）。")
        messagebox.showinfo("已切换", f"识别模型已设成「{model}」。\n\n"
                                      f"{model_pros_cons(model)}\n\n"
                                      "不改也没关系 —— 点「保存设置」或直接开始任务即可。")

    def confirm_model_download(self):
        """选到本机还没有的模型时，先把要下多少、能不能中断说清楚再动手。

        几百 MB 到 3 GB 的下载不能悄悄开始，也不能等失败了才让人知道。
        """
        chosen = self.asr_var.get().strip()
        if chosen not in BUILTIN_MODEL_REPOS:
            return True
        if local_model_status(chosen, str(USER_DIR / "models")):
            return True
        megabytes = model_download_mb(chosen)
        if messagebox.askyesno(
                "需要先下载模型",
                f"“{chosen}”这台电脑上还没有，需要联网下载约 {megabytes} MB。\n\n"
                "只下这一次，以后再用就不用下了。中途断网也不要紧，下次接着下。\n\n"
                "现在开始下载吗？"):
            return True
        self.log(f"已取消：“{chosen}”模型还没下载。可以把“识别模型”换成本机已有的模型。")
        return False

    def start_job(self, mode):
        if self.busy:
            return
        if self.queue_files and not self.in_queue:
            if mode == "translate" and not self.api_key_var.get().strip():
                messagebox.showinfo("填写密钥", "请在「翻译与识别设置」填写当前服务商的 API 密钥，或先选择「仅识别原文」。")
                self.notebook.select(1)
                self.key_entry.focus_set()
                return
            if mode == "translate" and not messagebox.askyesno("开始队列翻译", f"队列共 {len(self.queue_files)} 个文件，将依次识别并翻译。\n翻译费用按所选服务商官方账单结算；每个文件的费用预估会写入日志。\n\n必须确认后才会开始。是否开始？"):
                return
            self.in_queue = True
            self.queue_mode = mode
            self.queue_index = 0
            self.queue_ok = 0
            self.queue_fail = 0
            self.project = None
            self.project_path = None
            self.source_var.set("")
            self.log(f"开始队列处理：共 {len(self.queue_files)} 个文件，模式：" + ("识别并翻译" if mode == "translate" else "仅识别原文") + "。")
        if not self.source_var.get() and not self.project_path:
            if self.in_queue and self.queue_index < len(self.queue_files):
                path = self.queue_files[self.queue_index]
                if Path(path).suffix.lower() in (".srt", ".ass"):
                    self.import_subtitles(path)
                else:
                    self._load_source(path)
            else:
                messagebox.showinfo("选择素材", "请先选择视频、音频或原文 SRT / ASS 字幕文件。")
                return
        if not self.save_current(silent=True):
            return
        chinese = (self.project or {}).get("subtitle_mode") == "chinese"
        complete = self.project and self.project["cues"] and all(clean(r["zh"]) for r in self.project["cues"])
        force_retranscribe = False
        if self.project and self.project.get("recognition_complete"):
            src_file = Path(self.project.get("input") or self.source_var.get() or "")
            is_sub_file = src_file.suffix.lower() in (".srt", ".ass")
            if mode == "transcribe" and not self.in_queue and not chinese and not is_sub_file and src_file.is_file():
                if messagebox.askyesno(
                    "重新识别原视频？",
                    f"当前项目已有 {len(self.project.get('cues') or [])} 条已识别字幕。\n\n"
                    "要按新版语义断句与波形校轴重新识别原视频吗？\n"
                    "（选「是」会重新生成本项目的原文与时间轴，原有导出目录不受影响；选「否」则保持现状。）",
                ):
                    force_retranscribe = True
                else:
                    return
            elif mode == "transcribe" or chinese or (complete and not self.force_var.get()):
                self.manual_export(mode != "transcribe", ask=False)
                return
        if mode == "translate" and self.force_var.get() and self.project:
            count = sum(bool(clean(r["zh"])) for r in self.project["cues"])
            if count and not messagebox.askyesno("重新翻译全部", f"当前已有 {count} 条中文译文。继续会重新调用 API 并替换这些译文。\n仅需补译时，请取消并关闭“重新翻译全部”。"):
                return
        if mode == "translate" and not self.api_key_var.get().strip():
            messagebox.showinfo("填写密钥", "请在「翻译与识别设置」填写当前服务商的 API 密钥，或先选择「仅识别原文」。")
            self.notebook.select(1)
            self.key_entry.focus_set()
            return
        if mode == "translate":
            if not self.persist_api_key():
                self.log("密钥本地保存未生效，本次翻译不受影响。")
            cues_for_estimate = None
            if self.project and self.project.get("recognition_complete"):
                cues_for_estimate = self.project["cues"]
            elif Path(self.source_var.get()).suffix.lower() == ".srt" and Path(self.source_var.get()).is_file():
                try:
                    from core import read_srt
                    cues_for_estimate = read_srt(self.source_var.get())
                except UserError:
                    cues_for_estimate = None
            if cues_for_estimate:
                from core import cost_message, estimate_cost
                prov, _k, model = self._api_config()
                estimate = estimate_cost(cues_for_estimate, model, self.force_var.get(), provider=prov)
                current = estimate.get("current_cost", estimate["peak_cost"] if estimate["is_peak"] else estimate["off_cost"])
                if estimate["count"] and self.in_queue:
                    self.log(f"费用预估（队列模式自动继续）：约 {estimate['count']} 条字幕，"
                             f"{estimate['period_note']}，预计约 {core.format_cny(current)}；实际以官方账单为准。")
                elif estimate["count"] and not messagebox.askyesno(
                        "翻译费用预估", cost_message(estimate, model) + "\n\n是否继续？"):
                    return
            elif not self.in_queue:
                # 全新素材：先本地识别（免费），拿到真实原文后再弹精确的费用确认
                self.pending_translate = True
                self.log("全新素材：先进行本地识别（不产生费用）；识别完成后会按真实原文弹出翻译费用确认。")
        if not self.out_var.get().strip():
            messagebox.showinfo("输出目录", "请先选择输出目录。")
            return
        local = self.local_model_var.get().strip()
        src_for_asr = (self.project or {}).get("input") if force_retranscribe else self.source_var.get()
        needs_asr = (force_retranscribe or not (self.project or {}).get("recognition_complete")) and Path(src_for_asr or "").suffix.lower() not in (".srt", ".ass")
        if needs_asr and local and not (Path(local) / "model.bin").is_file():
            messagebox.showerror("模型目录", "本地模型文件夹中没有 model.bin。请选择完整的 faster-whisper 模型，或清空该字段自动下载。")
            return
        if needs_asr and not local and not self.confirm_model_download():
            return
        self.save_settings()
        effective_mode = "transcribe" if self.pending_translate else mode
        prov, api_key, model = self._api_config()
        config = {"input": self.source_var.get(), "project_path": self.project_path, "output": self.out_var.get(),
                  "asr_model": local or self.asr_var.get(), "language": core.language_code(self.lang_var.get()) or "",
                  "device": "cpu" if self.device_var.get().startswith("CPU") else "cuda", "model_dir": str(USER_DIR / "models"),
                  "provider": prov, "api_key": api_key, "model": model,
                  "glossary": self.glossary.get("1.0", "end-1c").strip(), "force": self.force_var.get(),
                  "force_retranscribe": force_retranscribe, "mode": effective_mode,
                  "ass_style_file": self.ass_style_var.get().strip() or None, "ass_style_name": self.ass_style_name_var.get(),
                  "tidy_axis": bool(self.tidy_var.get()),
                "separate_vocals": bool(self.separate_var.get()),
                # 只对本片生效的纠正规则（存在项目里，跟着这段素材走）
                "ja_fix_local": ja_fix.project_rules(self.project)}
        self.diagnostics.start_task(config)
        self.launch_job(config)
        self.force_var.set(False)

    def launch_job(self, config):
        self.task_kind = "job"
        self.current_config = dict(config)
        self.active_stage = ""
        self.last_job_ok = False
        self.start_process(worker, config)

    def confirm_translate_after_asr(self):
        """首阶段（仅识别）完成后，按真实原文弹费用硬确认，确认后才翻译。"""
        try:
            if not self.project or not self.project.get("recognition_complete"):
                raise UserError("识别结果不可用，请重试。")
            from core import cost_message, estimate_cost
            prov, api_key, model = self._api_config()
            estimate = estimate_cost(self.project["cues"], model, False, provider=prov)
            if not estimate["count"]:
                self.log("原文已全部识别，没有需要翻译的条目。")
                return
            if not messagebox.askyesno("翻译费用预估", "本地识别已完成。\n\n" + cost_message(estimate, model) + "\n\n是否继续？"):
                self.log("已取消翻译；原文已保存，可稍后打开项目继续。")
                return
            if not api_key:
                messagebox.showinfo("填写密钥", "请在「翻译与识别设置」填写当前服务商的 API 密钥，或打开项目后继续。")
                self.notebook.select(1)
                self.key_entry.focus_set()
                return
            self.persist_api_key()
            local = self.local_model_var.get().strip()
            config = {"input": self.source_var.get(), "project_path": self.project_path, "output": self.out_var.get(),
                      "asr_model": local or self.asr_var.get(), "language": core.language_code(self.lang_var.get()) or "",
                      "device": "cpu" if self.device_var.get().startswith("CPU") else "cuda", "model_dir": str(USER_DIR / "models"),
                      "provider": prov, "api_key": api_key, "model": model,
                      "glossary": self.glossary.get("1.0", "end-1c").strip(), "force": False, "mode": "translate",
                      "separate_vocals": bool(self.separate_var.get()),
                      "ja_fix_local": ja_fix.project_rules(self.project)}
            self.diagnostics.start_task(config)
            self.launch_job(config)
        except (UserError, OSError) as exc:
            self.log(str(exc))

    def start_gpu_setup(self):
        if self.busy:
            return
        from gpu_runtime import setup_worker
        self.notebook.select(0)
        self.task_kind = "gpu_setup"
        self.gpu_setup_ok = False
        self.current_config = None
        self.active_stage = ""
        self.diagnostics.start_task()
        self.diagnostics.record("phase", phase="gpu_setup")
        self.start_process(setup_worker)
        self.log("开始配置显卡；首次下载约 570 MB，来自 NVIDIA 官方。无需手动安装 CUDA。")

    def start_process(self, target, config=None):
        ctx = mp.get_context("spawn")
        self.messages, self.stop_event = ctx.Queue(), ctx.Event()
        args = (self.stop_event, self.messages) if config is None else (config, self.stop_event, self.messages)
        self.proc = ctx.Process(target=target, args=args, daemon=True)
        self.stop_time, self.seen_terminal = None, False
        self.set_busy(True)
        self.progress["value"] = 0
        self.status_var.set("正在配置显卡组件…" if config is None else "正在准备任务…")
        if config is not None:
            pname = core.provider_name(config.get("provider"))
            self.log(f"开始处理。识别在本地运行；翻译将调用 {pname} API。" if config["mode"] == "translate" else "开始识别原文，不调用翻译 API。")
        try:
            self.proc.start()
            self.diagnostics.set_worker(self.proc.pid)
        except Exception as exc:
            self.diagnostics.record("error", phase="error", **error_info(exc))
            self.diagnostics.set_worker(None)
            self.proc = None
            self.current_config = None
            self.set_busy(False)
            messagebox.showerror("无法启动",
                                 "无法启动处理进程（多半是程序文件被改动，或被杀毒软件拦住）。\n\n"
                                 "你可以这样办：重新双击桌面「字幕工坊」图标打开；"
                                 "还不行就点「诊断与资源 → 导出诊断包」，把 ZIP 发来。")

    def stop_job(self):
        if self.proc and self.stop_time is None:
            self.stop_event.set()
            self.diagnostics.record("stop_requested", error_category="user_cancel")
            self.stop_time = time.monotonic()
            self.status_var.set("正在停止；如果当前模型或网络请求无法及时退出，将在几秒后结束进程。")
            self.stop_button.configure(state="disabled")
            self.log("已请求停止。完成的识别结果和翻译批次仍保留。")

    def poll(self):
        self.poll_diagnostics()
        if self.messages is not None:
            for _ in range(250):
                try:
                    kind, value = self.messages.get_nowait()
                except (queue.Empty, EOFError, OSError):
                    break
                self.diagnostics.observe(kind, value)
                if kind == "stage":
                    self.active_stage = value
                elif kind == "device" and value == "cpu":
                    self.device_var.set("CPU（直接使用）")
                    self.save_settings()
                elif kind == "gpu_ready":
                    self.gpu_setup_ok = True
                    self.seen_terminal = True
                    self.device_var.set("NVIDIA GPU（4 GB 省显存）")
                    self.save_settings()
                    self.status_var.set("显卡加速已启用。选择视频和本地 Turbo 模型后即可识别。")
                    self.log("显卡组件检查通过：" + value["name"] + "。后续使用省显存模式；模型文件可继续复用。")
                elif kind == "phase":
                    self.status_var.set(PHASES.get(value, value))
                elif kind == "status":
                    self.status_var.set(value)
                elif kind == "log":
                    self.log(value)
                elif kind == "progress":
                    self.progress["value"] = value
                elif kind == "usage":
                    if isinstance(value, dict) and value.get("cny") is not None:
                        self.record_spend(value.get("cny", 0.0))
                elif kind == "project":
                    try:
                        self.reload_project(value)
                    except UserError:
                        self.log("项目正在保存，稍后可重新打开。")
                elif kind == "done":
                    self.seen_terminal = True
                    self.last_job_ok = True
                    self.status_var.set(f"完成：已导出 {len(value['files'])} 份文件。")
                    self.log("导出位置：" + value["folder"])
                    self.force_var.set(False)
                    self.alert_when_finished(value)
                    self.announce_axis_review()
                    self.refresh_model_hint()
                    self.maybe_auto_chinese_check()
                elif kind in ("error", "cancelled"):
                    self.seen_terminal = True
                    self.last_job_ok = False
                    self.pending_translate = False
                    self.status_var.set(value)
                    self.log(value)
                    if kind == "cancelled" and self.in_queue:
                        self.in_queue = False
                        self.queue_files = []
                        self.refresh_queue_list()
                        self.log("队列已停止，剩余文件未处理。")
                    elif kind == "error" and not self.close_when_stopped and not self.in_queue:
                        messagebox.showerror("任务未完成", value)
        if self.proc:
            if self.stop_time is not None and time.monotonic() - self.stop_time > 6 and self.proc.is_alive():
                self.diagnostics.record("forced_stop", phase="cancelled", error_category="user_cancel")
                self.proc.terminate()
                self.seen_terminal = True
                self.status_var.set("显卡组件下载已停止，稍后点击“启用显卡加速”可以继续。" if self.task_kind == "gpu_setup" else "任务已停止。可打开保存的项目继续翻译；未完成的识别需重新开始。")
            if not self.proc.is_alive():
                self.proc.join(timeout=0.1)
                self.diagnostics.record("worker_exited", worker_pid=getattr(self.proc, "pid", None),
                                        exit_code=getattr(self.proc, "exitcode", None), had_terminal_event=self.seen_terminal)
                self.diagnostics.set_worker(None)
                if (not self.seen_terminal and self.stop_time is None and not self.close_when_stopped
                        and self.task_kind == "job" and self.active_stage == "gpu_asr"
                        and self.current_config and self.current_config.get("device") == "cuda"):
                    retry = dict(self.current_config)
                    retry["device"] = "cpu"
                    self.device_var.set("CPU（直接使用）")
                    self.save_settings()
                    self.log("显卡识别进程未能完成，本次将自动使用 CPU 重新识别。")
                    self.diagnostics.record("cpu_fallback", actual_device="unconfirmed", error_category="worker_native_exit",
                                            exit_code=getattr(self.proc, "exitcode", None))
                    self.proc = None
                    self.launch_job(retry)
                    self.after(150, self.poll)
                    return
                if not self.seen_terminal:
                    self.diagnostics.record("error", phase="error", error_category="worker_native_exit")
                    self.log("显卡配置未完成，可先用 CPU 或稍后重试。" if self.task_kind == "gpu_setup" else "处理进程已退出。若未完成，请检查内存或改用 CPU / 较小模型后继续。")
                    self.status_var.set("处理进程已退出；已保存的项目仍可继续使用。")
                self.proc = None
                self.current_config = None
                if self.task_kind == "gpu_setup" and not self.gpu_setup_ok:
                    self.device_var.set("CPU（直接使用）")
                    self.save_settings()
                self.set_busy(False)
                if self.project_path:
                    try:
                        self.reload_project(self.project_path)
                    except UserError:
                        pass
                if self.pending_translate and self.task_kind == "job" and self.last_job_ok:
                    self.pending_translate = False
                    self.after(60, self.confirm_translate_after_asr)
                if self.in_queue and self.task_kind == "job" and self.seen_terminal:
                    if self.last_job_ok:
                        self.queue_ok += 1
                        self.log(f"队列完成第 {self.queue_index + 1}/{len(self.queue_files)} 个。")
                    else:
                        self.queue_fail += 1
                        self.log(f"队列第 {self.queue_index + 1}/{len(self.queue_files)} 个未完成，自动继续下一个。")
                    self.queue_index += 1
                    if self.queue_index < len(self.queue_files):
                        self.log(f"开始队列第 {self.queue_index + 1}/{len(self.queue_files)} 个：{Path(self.queue_files[self.queue_index]).name}")
                        self.project = None
                        self.project_path = None
                        self.start_job(self.queue_mode)
                        self.after(150, self.poll)
                        return
                    self.in_queue = False
                    self.queue_files = []
                    self.refresh_queue_list()
                    summary = f"队列处理完成：成功 {self.queue_ok} 个，未完成 {self.queue_fail} 个。"
                    self.log(summary)
                    messagebox.showinfo("队列完成", summary)
                if self.close_when_stopped:
                    self.destroy()
                    return
        self.after(150, self.poll)

    def announce_axis_review(self):
        """跑完后提醒还有待确认的位置，指向「待确认…」。"""
        review = (self.project or {}).get("axis_review") or []
        counts = {"gap": "处长静音", "short": "条过短",
                  "split": "处可能被切开的词", "repeat": "段出现两遍"}
        parts = []
        for kind, label in counts.items():
            number = sum(1 for row in review if row.get("kind") == kind)
            if number:
                parts.append(f"{number} {label}")
        if parts:
            self.log("待确认：" + "、".join(parts) + "。点「待确认…」查看，程序不会替你删改。")

    def maybe_auto_chinese_check(self):
        """翻译完自动跑一遍中文自检（设置里可以关）。

        为什么不在 done 里直接弹窗：排队处理多个文件时，每导出一个就弹一个框会打断人。
        所以自动模式只写日志 + 把按钮文字改成「⚠ N 处可能翻错」，想看再点。
        """
        if not self.ccheck_var.get():
            return
        if not any((c.get("zh") or "").strip() for c in (self.project or {}).get("cues") or []):
            return
        self.after(600, lambda: self.run_chinese_check(auto=True))

    def saved_chinese_check(self):
        """区分尚未检查与已经检查但没有发现问题。"""
        check = (self.project or {}).get("chinese_check")
        if isinstance(check, dict) and isinstance(check.get("items"), list):
            return check
        return None

    def show_chinese_check(self):
        """查看已保存的结果不调用接口；重新检查仍由原有按钮触发。"""
        check = self.saved_chinese_check()
        if check is None:
            self.run_chinese_check()
            return
        ChineseCheckDialog(self, check["items"],
                           total=check.get("total", len(self.project.get("cues") or [])),
                           batches=check.get("batches", 0), failed=check.get("failed", 0),
                           checked_at=check.get("at"),
                           on_jump=self.jump_to_cue, on_rerun=self.run_chinese_check)

    def run_chinese_check(self, auto=False):
        """中文自检：挑出「可能翻错、会让你剪错」的句子。

        为什么做（实测记录见 chinese_check 模块开头）：使用者不懂日语，
        翻译错了他是看不出来的 —— 会照着错的意思剪片子。所以翻译完再扫一遍。
        成绩：识别质量差的素材召回 7/7；干净的 112 条只报 3 处且全中；一期约几分钱。

        auto=True 时不弹窗（排队处理多个文件时不能打断），只写日志 + 更新按钮。
        """
        if self.checking:
            return
        if not self.project or not self.project.get("cues"):
            if not auto:
                messagebox.showinfo("先载入字幕", "请先完成识别 / 翻译，或打开项目。")
            return
        key = self.api_key_var.get().strip()
        if not key:
            if not auto:
                messagebox.showinfo("需要 API 密钥", "中文自检要问模型，请先在设置里填好 API 密钥。")
            return
        if not self.save_current(silent=True):
            return
        cues = [dict(c) for c in self.project["cues"] if (c.get("zh") or "").strip()]
        if not cues:
            if not auto:
                self.log("还没有中文字幕，自检没有可检查的内容。")
            return
        prov, key, model = self._api_config()
        glossary = self.glossary.get("1.0", "end-1c").strip()
        batches = (len(cues) + chinese_check.BATCH - 1) // chinese_check.BATCH
        self.checking = True
        self.status_var.set("正在检查中文…")
        self.log(f"中文自检开始：{len(cues)} 条，分 {batches} 批问模型。")
        box = {"done": False, "result": None, "error": None, "cny": 0.0}

        def work():
            try:
                client = DeepSeekClient(key, model, provider=prov)
                # 语言跟着项目走：提示词用对应语言的话术（判据完全一样，见 system_prompt）
                box["result"] = chinese_check.check(
                    cues, glossary, client,
                    language=(self.project or {}).get("language") or "ja")
                box["cny"] = client.spent()["cny"]
            except Exception as exc:                          # noqa: BLE001
                box["error"] = exc
            finally:
                box["done"] = True

        threading.Thread(target=work, daemon=True).start()
        self.after(300, lambda: self._wait_chinese_check(box, auto))

    def _wait_chinese_check(self, box, auto):
        """等自检跑完（不卡界面），把结果存进项目、写日志、更新按钮。"""
        if not box["done"]:
            self.after(300, lambda: self._wait_chinese_check(box, auto))
            return
        self.checking = False
        if box.get("cny"):
            self.record_spend(box["cny"])
        self.status_var.set("")
        if box["error"] is not None:
            self.log(f"中文自检没跑成（{type(box['error']).__name__}），不影响导出。")
            if not auto:
                messagebox.showwarning("中文自检没跑成",
                                       f"{box['error']}\n\n自检只是帮忙看一眼，失败不影响字幕和导出。")
            return
        result = box["result"] or {"items": []}
        items = result.get("items") or []
        total = len(self.project.get("cues") or [])
        # 存进项目：下次打开还在（导出的字幕文件不受影响）
        try:
            self.project["chinese_check"] = {
                "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "items": items,
                "total": total,
                "batches": result.get("batches", 0),
                "failed": result.get("failed", 0),
            }
            if self.project_path:
                core.save_project(self.project_path, self.project)
        except Exception:                                     # noqa: BLE001
            self.log("自检结果没能存进项目（不影响使用）。")
        self.log(chinese_check.summarize(items, total))
        self.update_ccheck_button(len(items))
        if not auto:
            # 不做成模态：双击跳转后这个窗口会自己关掉，但如果他不双击、
            # 只是想一边看清单一边改，模态会挡住主界面 ✗（使用者反馈过"没有反馈"）
            self.show_chinese_check()

    def merge_with_next(self):
        """把当前选中的字幕和紧挨着的下一句合并成一条（人点击确认才改）。"""
        if self.busy:
            return
        if not self.project or not self.project.get("cues"):
            messagebox.showinfo("先载入字幕", "请先打开项目或完成识别后再合并。")
            return
        if not self.project_path:
            messagebox.showinfo("还没存过", "这个项目还没有保存过，先保存再合并。")
            return
        if not self.save_current(silent=True):
            return
        cues = self.project.get("cues") or []
        cur_id = self.selected_id
        pos = next((i for i, r in enumerate(cues) if int(r.get("id", 0)) == cur_id), None)
        if pos is None:
            messagebox.showinfo("先选一行", "请先在上方表格里选中要合并的那一条。")
            return
        if pos + 1 >= len(cues):
            messagebox.showinfo("不能合并", "已经是最后一条，没有下一句可合并。")
            return
        first, second = cues[pos], cues[pos + 1]
        lang = (self.project or {}).get("language") or "ja"
        joiner = " " if lang not in ("ja", "zh") else ""
        preview = clean(joiner.join(p.strip() for p in (first.get("source", ""), second.get("source", "")) if p.strip()))
        if not messagebox.askyesno(
                "合并到下一句",
                f"把第 {first['id']} 条「{first.get('source', '')}」和第 {second['id']} 条「{second.get('source', '')}」合成一条？\n\n"
                f"· 合并后原文：{preview}\n"
                "· 这条的中文会被清空（半截译文硬接会出错，之后点「识别并翻译 / 继续」只会补这一条）\n"
                "· 后面的条目编号会往前顺移一位"):
            return
        updated, info = core.apply_merge_groups(self.project, [[int(first["id"]), int(second["id"])]], strict=False)
        if updated is None:
            messagebox.showerror("不能合并", (info or {}).get("error", "未知原因。"))
            return
        try:
            save_project(self.project_path, updated)
        except (OSError, UserError) as exc:
            messagebox.showerror("没存上", save_error_text(exc))
            return
        self.reload_project(self.project_path)
        self.jump_to_cue(int(first["id"]))
        grp = (info.get("groups") or [{}])[0]
        self.log(f"手动合句：第 {first['id']} + {second['id']} 条合并为「{grp.get('merged', preview)}」（中文已清空，可点继续补译）。")

    def run_ai_merge(self):
        """请翻译模型分析可合并的相邻碎句，先预览确认再修改项目。"""
        if self.busy or self.ai_merging:
            return
        if not self.project or not self.project.get("cues"):
            messagebox.showinfo("先载入字幕", "请先完成识别，或打开项目。")
            return
        if not self.project_path:
            messagebox.showinfo("还没存过", "这个项目还没有保存过，先保存再整理。")
            return
        prov, key, model = self._api_config()
        if not key:
            messagebox.showinfo("需要 API 密钥", "AI 语义合句要调用模型，请先在设置里填好 API 密钥。")
            return
        if not self.save_current(silent=True):
            return
        cues = [dict(c) for c in (self.project.get("cues") or [])]
        if len(cues) < 2:
            messagebox.showinfo("不需要合句", "当前字幕不到 2 条，不需要合并。")
            return
        lang = (self.project or {}).get("language") or "ja"
        self.ai_merging = True
        self.ai_merge_button.configure(state="disabled")
        self.status_var.set("正在分析可合并的碎句…")
        self.log(f"AI 语义合句分析开始：共 {len(cues)} 条。")
        box = {"done": False, "groups": [], "error": None, "cny": 0.0}

        def work():
            try:
                client = DeepSeekClient(key, model, provider=prov)
                box["groups"] = core.suggest_ai_merge_groups(cues, client, language=lang)
                box["cny"] = client.spent()["cny"]
            except Exception as exc:                          # noqa: BLE001
                box["error"] = exc
            finally:
                box["done"] = True

        threading.Thread(target=work, daemon=True).start()
        self.after(300, lambda: self._wait_ai_merge(box))

    def _wait_ai_merge(self, box):
        """等待 AI 语义合句分析结束，先弹预览让使用者确认后再应用。"""
        if not box["done"]:
            self.after(300, lambda: self._wait_ai_merge(box))
            return
        self.ai_merging = False
        if box.get("cny"):
            self.record_spend(box["cny"])
        if hasattr(self, "ai_merge_button") and not self.busy:
            self.ai_merge_button.configure(state="normal")
        self.status_var.set("")
        if box["error"] is not None:
            self.log(f"AI 语义合句没跑成（{type(box['error']).__name__}）。")
            messagebox.showwarning("AI 语义合句没跑成", f"{box['error']}")
            return
        groups = box["groups"] or []
        if not groups:
            self.log("AI 语义合句：当前分句已较自然，没有建议合并的碎句。")
            messagebox.showinfo("不需要合句", "当前分句已较自然，没有建议合并的碎句。")
            return
        by_id = {int(c.get("id", 0)): c for c in (self.project.get("cues") or [])}
        preview_lines = []
        for grp in groups[:15]:
            ids_txt = "+".join(f"#{cid}" for cid in grp)
            txts = " / ".join((by_id.get(cid, {}).get("source") or "").strip() for cid in grp)
            preview_lines.append(f"  · {ids_txt}：{txts}")
        if len(groups) > 15:
            preview_lines.append(f"  … 另有 {len(groups) - 15} 组")
        msg = (
            f"共找出 {len(groups)} 组建议合并的相邻碎句：\n\n"
            + "\n".join(preview_lines)
            + "\n\n是否应用这些合并？\n"
            "· 被合并几条的中文会清空，之后点「识别并翻译 / 继续」只补这几条；\n"
            "· 合并前原轴会保留，仍可通过校对工具还原。"
        )
        if not messagebox.askyesno("确认 AI 语义合句", msg):
            self.log("AI 语义合句：已取消应用，原字幕未改动。")
            return
        updated, info = core.apply_merge_groups(self.project, groups, strict=True)
        if updated is None:
            messagebox.showerror("不能合并", (info or {}).get("error", "未知原因。"))
            return
        try:
            save_project(self.project_path, updated)
        except (OSError, UserError) as exc:
            messagebox.showerror("没存上", save_error_text(exc))
            return
        self.reload_project(self.project_path)
        self.log(f"AI 语义合句完成：合并了 {len(info['groups'])} 组，条目从 {info['before_count']} 条变为 {info['after_count']} 条（被合并条的中文已清空，点继续即可补译）。")

    def update_ccheck_button(self, count):
        """按钮文字跟着结果走：有可疑就写几处，让人一眼看见。"""
        if not hasattr(self, "ccheck_button"):
            return
        self.ccheck_button.configure(
            text=("中文自检（找可能翻错的句子）" if count is None else
                  ("⚠ %d 处可能翻错（点开看）" % count) if count else "中文自检（没发现问题）"))

    def check_timeline(self):
        """时间轴体检：不听音频，只查字幕本身的硬伤。

        为什么不做「和音频对齐」：实测过两种不需要额外依赖的做法
        （VAD 覆盖率、能量起音比对），在 BGM 铺满的素材上都找不回已知偏移，
        详见 timeline_qc 模块开头的记录。所以改查这些真正会出事故的：
        叠字、闪帧、时间倒着走、看不清、读不完、成段漏句。
        """
        if not self.project or not self.project.get("cues"):
            messagebox.showinfo("先载入字幕", "请先打开项目 / SRT，或完成原文识别。")
            return
        if not self.save_current(silent=True):
            return
        cues = timeline_qc.cues_from_rows(self.project["cues"])
        result = timeline_qc.check_timeline(cues, duration=self._timeline_duration())
        self.log(timeline_qc.summarize(result))
        self.log(timeline_qc.bilibili_summary(result.get("bilibili")))
        for kind, count in sorted(result["counts"].items(), key=lambda kv: -kv[1]):
            title = timeline_qc.KINDS[kind][0]
            level = timeline_qc.SEVERITY_LABEL[timeline_qc._severity(kind)]
            self.log(f"    [{level}] {title}：{count} 处")
        dialog = TimelineQcDialog(self, result, on_jump=self.jump_to_cue,
                                  on_fix=self.fix_timeline)
        self.wait_window(dialog)

    def _timeline_duration(self):
        """片长：优先用识别时记下的时长，没有就用最后一条的结束时间。"""
        info = (self.project or {}).get("recognition") or {}
        if isinstance(info, dict) and info.get("duration"):
            try:
                return float(info["duration"])
            except (TypeError, ValueError):
                pass
        cues = (self.project or {}).get("cues") or []
        return max((float(c["end"]) for c in cues), default=None)

    def jump_to_cue(self, cue_id):
        """跳到指定条目并选中，让体检 / 自检结果能一条条看过去。

        2026-10-14 修：这里原来调的是 `self.show_selected()` —— **那个方法根本不存在**，
        所以「双击跳到那一条」从来没成功过（时间轴体检、待确认、中文自检都受影响）。
        因为只有真去双击才会炸，单元测试和冒烟都测不到；是使用者双击自检结果时才暴露的。
        现在改调已有的 select_cue()（它会选中、并把原文/中文/时间填进编辑器），
        并在日志里写明跳到了哪一条 —— 使用者反馈过"双击之后没有反馈"，
        跳转必须让他看得见。
        """
        ident = str(cue_id)
        if not self.tree.exists(ident):
            self.log(f"想跳到第 {cue_id} 条，但列表里没有这一条。")
            return
        self.tree.selection_set(ident)
        self.tree.focus(ident)
        self.tree.see(ident)
        self.select_cue()
        self.log(f"已跳到第 {cue_id} 条 —— 下面就显示它的原文和中文，改完点「保存此条修改」。")

    def fix_timeline(self, issues):
        """一键修安全的项：时间倒着走、叠字、间隙过小、太短补到 0.5 秒。改前自动备份。"""
        count = sum(1 for it in issues if it.get("fixable"))
        if not count:
            return False
        if not messagebox.askyesno(
                "一键修时间轴",
                f"要修 {count} 处只涉及时间的毛病吗？\n\n"
                "· 只修：时间倒着走、两条叠在一起、间隙太小会闪、太短补到 0.5 秒\n"
                "· 不修：太长、读不完、单行超过 300 字 —— 那些要重排句子，得你自己看\n"
                "· 文字和译文一个字都不会动\n"
                "· 太短那条如果后面紧挨着下一条，补不了就保持原样\n\n"
                "改之前会自动备份一份项目文件。"):
            return False
        try:
            _updated, changes, backup = timeline_qc.save_fix(self.project_path, self.project)
        except (UserError, OSError) as exc:
            messagebox.showerror("无法保存", save_error_text(exc))
            return False
        if not changes:
            messagebox.showinfo("不用修", "检查了一遍，没有可以自动修的地方。")
            return False
        self.reload_project(self.project_path)
        self.status_var.set(f"时间轴已修 {len(changes)} 处；原文与译文未改动。")
        self.log(f"时间轴体检：修了 {len(changes)} 处（倒序 / 叠字 / 闪帧 / 太短补齐）。")
        self.log("修改前项目备份：" + str(backup))
        remaining = timeline_qc.check_timeline(
            timeline_qc.cues_from_rows(self.project["cues"]), duration=self._timeline_duration())
        self.log(timeline_qc.summarize(remaining))
        self.log(timeline_qc.bilibili_summary(remaining.get("bilibili")))
        messagebox.showinfo("修好了",
                            f"修了 {len(changes)} 处。\n\n" + timeline_qc.summarize(remaining) +
                            "\n\n" + timeline_qc.bilibili_summary(remaining.get("bilibili")) +
                            "\n\n太长、读不完、单行超过 300 字这些没动 —— "
                            "那些要重排句子或拆条，请看「时间轴体检」的列表。")
        return True

    @staticmethod
    def _axis_review_selected(tree, rows):
        """待确认窗口里选中的那一行（没选中返回 None）。"""
        selection = tree.selection()
        if not selection:
            return None
        try:
            return rows[int(selection[0])]
        except (ValueError, IndexError):
            return None

    @staticmethod
    def _axis_review_target(row):
        """这一行双击该跳到第几条。

        长静音没有自己的条目，跳到间隙后面那条（before_id）；其它跳到自己的第一条。
        """
        if not row:
            return None
        kind = row.get("kind")
        if kind == "gap":
            return row.get("before_id") or row.get("after_id")
        if kind == "repeat":
            return row.get("first_id")
        return row.get("id")

    def jump_to_axis_review_row(self, tree, rows):
        """待确认窗口里双击 / 回车：跳到选中的那一条。"""
        target = self._axis_review_target(self._axis_review_selected(tree, rows))
        if target is not None:
            self.jump_to_cue(target)

    def jump_to_repeat_second(self, tree, rows):
        """「出现两遍」跳到后面那一段，方便两处对照。"""
        row = self._axis_review_selected(tree, rows)
        if row and row.get("kind") == "repeat":
            self.jump_to_cue(row["second_id"])

    def merge_axis_review_row(self, win, tree, rows):
        """把选中的拆词候选合并成一条（人确认过才走到这里）。

        只有一个按钮、只处理「可能被切开的词」；重复段落不提供一键删 —— 删哪一段
        要看素材，机器不替他决定。
        """
        row = self._axis_review_selected(tree, rows)
        if not row or row.get("kind") != "split":
            messagebox.showinfo("先选一行", "请先在上面的列表里选中一行「可能被切开的词」。")
            return
        if not self.project_path:
            messagebox.showinfo("还没存过", "这个项目还没有保存过，先保存再合并。")
            return
        if not messagebox.askyesno(
                "合并这两条",
                "把第 {} 条「{}」和第 {} 条「{}」合成一条？\n\n"
                "合并后：\n"
                "· 原文变成「{}」\n"
                "· 开始时间取前一条，结束时间取两条里晚的那个\n"
                "· 这条的中文会被清空 —— 半截译文接起来一定是错意思。合并后"
                "点「识别并翻译 / 继续」只会补这一条，不会重复花钱\n"
                "· 后面的条目编号会往前挪一位".format(
                    row["id"], row["before"], row["next_id"], row["after"], row["merged"])):
            return
        updated, info = core.merge_split_cues(self.project, row["id"])
        if updated is None:
            messagebox.showerror("不能合并", info.get("error", "未知原因。"))
            return
        try:
            save_project(self.project_path, updated)
        except (OSError, UserError) as exc:
            messagebox.showerror("没存上", save_error_text(exc))
            return
        win.destroy()
        self.reload_project(self.project_path)
        self.log("待确认：把第 {} 条「{}」和第 {} 条「{}」合并成「{}」"
                 "（中文已清空，点「识别并翻译 / 继续」只补这一条）。".format(
                     info["id"], info["before"], info["removed_id"],
                     info["after"], info["merged"]))
        self.show_axis_review()

    def show_axis_review(self):
        """列出识别后要人工确认的位置：双击跳过去，拆词候选能当场合并。

        机器只标位置，不替人做决定：像「ほんと?」这种说得很快的完整台词不该合并，
        孤零零一个字的碎片也不该乱删，都留给使用者看一眼。

        2026-10-18 改：原来是只读文本，连双击跳转都没有 —— 列出来也没法处理。
        现在换成能选行的表：双击跳到那一条；拆词候选选中后点「合并这两条」当场合并
        （中文会清空，之后再点「识别并翻译 / 继续」只补这一条）；
        重复段落只提醒，删哪一段由他自己定。
        """
        if not self.project:
            messagebox.showinfo("待确认", "还没有载入字幕。")
            return
        review = self.project.get("axis_review") or []
        raw = self.project.get("axis_raw") or []
        if not review:
            messagebox.showinfo("待确认", "当前项目没有记录到需要人工确认的位置。")
            return
        win = tk.Toplevel(self)
        win.title("待确认的位置")
        win.transient(self)
        win.geometry("920x540")
        ttk.Label(win, text="程序只标出位置，不替你改。双击一行可以跳到那一条；"
                            "拆词候选确认是同一个词，选中它点「合并这两条」。",
                  style="Muted.TLabel", wraplength=880, justify="left").pack(
                      anchor="w", padx=12, pady=(10, 6))
        table = tk.Frame(win)
        table.pack(fill="both", expand=True, padx=12)
        tree = ttk.Treeview(table, columns=("kind", "where", "what"), show="headings",
                            selectmode="browse", height=16)
        for key, title, width in (("kind", "类型", 140), ("where", "位置", 200),
                                  ("what", "内容", 540)):
            tree.heading(key, text=title)
            tree.column(key, width=width, minwidth=80, anchor="w",
                        stretch=(key == "what"))
        scroll = ttk.Scrollbar(table, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        rows = []
        for row in review:
            kind = row.get("kind")
            if kind == "gap":
                values = ("长静音",
                          "{} → {}".format(timestamp(row["start"]), timestamp(row["end"])),
                          "{:.1f} 秒没有字幕（在「第 {} 条」和「第 {} 条」之间），可能漏识别".format(
                              row["seconds"], row["after_id"], row["before_id"]))
            elif kind == "short":
                values = ("过短条目", "第 {} 条".format(row["id"]),
                          "{:.2f} 秒「{}」 —— 说很快的完整台词不用管".format(
                              row["seconds"], row["text"]))
            elif kind == "split":
                values = ("可能被切开的词", "第 {} + {} 条".format(row["id"], row["next_id"]),
                          "「{}」+「{}」→ 可能是「{}」（有一半是正常断句，看原文再决定）".format(
                              row["before"], row["after"], row["merged"]))
            elif kind == "repeat":
                values = ("出现两遍的段落",
                          "第 {}-{} 条 / 第 {}-{} 条".format(
                              row["first_id"], row["first_last_id"],
                              row["second_id"], row["second_last_id"]),
                          "连续 {} 条一样，隔 {:.0f} 秒「{}」".format(
                              row["cues"], row["gap"], row["text"][:60]))
            else:
                continue
            tree.insert("", "end", iid=str(len(rows)), values=values)
            rows.append(row)

        def refresh_buttons(_event=None):
            row = self._axis_review_selected(tree, rows) or {}
            merge_button.configure(state="normal" if row.get("kind") == "split" else "disabled")
            second_button.configure(
                state="normal" if row.get("kind") == "repeat" else "disabled")

        buttons = tk.Frame(win)
        buttons.pack(fill="x", padx=12, pady=10)
        merge_button = ttk.Button(buttons, text="合并这两条", state="disabled",
                                  command=lambda: self.merge_axis_review_row(win, tree, rows))
        merge_button.pack(side="left")
        second_button = ttk.Button(buttons, text="跳到后面那一段", state="disabled",
                                   command=lambda: self.jump_to_repeat_second(tree, rows))
        second_button.pack(side="left", padx=8)
        if raw:
            ttk.Button(buttons, text="还原整理前的轴（{} 条）".format(len(raw)),
                       command=lambda: self.revert_axis(win)).pack(side="left", padx=8)
        ttk.Button(buttons, text="关闭", command=win.destroy).pack(side="right")

        tree.bind("<<TreeviewSelect>>", refresh_buttons)
        tree.bind("<Double-1>", lambda _event: self.jump_to_axis_review_row(tree, rows))
        tree.bind("<Return>", lambda _event: self.jump_to_axis_review_row(tree, rows))
        if rows:
            tree.selection_set(tree.get_children()[0])
        refresh_buttons()
        win.bind("<Escape>", lambda event: win.destroy())
        win.focus_set()

    def revert_axis(self, win=None):
        """把轴换回整理前保存的 axis_raw，并尽量保住已完成的翻译。"""
        raw = (self.project or {}).get("axis_raw") or []
        if not raw or not self.project_path:
            messagebox.showinfo("还原", "当前项目没有可还原的整理前轴。")
            return
        if not messagebox.askyesno("还原", f"把字幕还原成整理前的 {len(raw)} 条？已翻译的中文会按时间保留。"):
            return
        updated = dict(self.project)
        updated["cues"] = restore_axis_cues(raw, self.project["cues"])
        updated.pop("axis_raw", None)
        updated.pop("axis_review", None)
        try:
            save_project(self.project_path, updated)
        except (OSError, UserError) as exc:
            messagebox.showerror("还原失败", friendly_errors.brief(exc))
            return
        self.reload_project(self.project_path)
        self.log(f"已还原整理前的轴：{len(raw)} 条。")
        if win is not None:
            win.destroy()

    def alert_when_finished(self, done):
        """翻译跑完时把窗口拉到前台提醒。

        翻译要跑几分钟到几十分钟，窗口在后台时使用者否则完全不知道跑完了。
        判定交给 core.should_alert，这里只负责动作。
        """
        mode = (self.current_config or {}).get("mode")
        if not should_alert(mode, True, self.in_queue, self.close_when_stopped, self.alert_var.get()):
            return
        self.deiconify()
        try:
            self.lift()
            self.attributes("-topmost", True)
            self.focus_force()
        except tk.TclError:
            pass
        try:
            self.bell()
        except tk.TclError:
            pass
        try:
            messagebox.showinfo("翻译完成",
                                f"中文翻译已完成，共导出 {len(done['files'])} 份文件。\n\n导出位置：\n{done['folder']}")
        finally:
            try:
                self.attributes("-topmost", False)
            except tk.TclError:
                pass

    def ass_style_choice(self):
        """导出对话框里那一段「ASS 样式」：只对从 .ass 导入的项目显示。"""
        if not (self.project or {}).get("ass"):
            return None
        path = self.ass_style_var.get().strip()
        label = ""
        if path:
            label = "%s · %s" % (Path(path).name, self.ass_style_name_var.get().strip() or "Default")
        return {"label": label, "available": bool(path)}

    def style_edit_warning(self):
        """改了样式、但这次导出用不上时说清楚原因。

        样式改动是按样式名记账的，而「导入文件的样式」和「我的模板」各有一套名字。
        改在 A 上却用 B 导出，改动会静默失效——这是最难查的一种失败，所以要主动拦一下。
        """
        meta = (self.project or {}).get("ass")
        edits = (meta or {}).get("style_edits") or {}
        if not edits:
            return ""
        if self.project.get("ass_style_mode") == "template":
            template = self.ass_style_var.get().strip()
            names = set(self._ass_styles(template)) if template else set()
            where = "你的模板"
        else:
            names = set(self._ass_styles())
            where = "导入的那份文件"
        missing = sorted(name for name in edits if name not in names)
        if not missing:
            return ""
        return ("你改过样式「%s」，但这次导出用的是%s的样式（%s），里面没有这个名字，"
                "改动的字号和颜色不会生效。\n\n"
                "请点「ASS 样式…」，把「样式从哪来」切到包含它的那一套，再导出。"
                % ("、".join(missing), where, "、".join(sorted(names)) or "空"))

    def manual_export(self, include_zh, ask=True):
        if not self.project or not self.save_current(silent=True):
            if not self.project:
                messagebox.showinfo("暂无字幕", "请先完成识别或打开已保存项目。")
            return
        if not self.project.get("cues"):
            messagebox.showinfo("暂无字幕", "还没有字幕，请先识别或导入 SRT。")
            return
        chinese_only = self.project.get("subtitle_mode") == "chinese"
        missing = sum(1 for row in self.project["cues"] if not clean(row["zh"]))
        translated = missing == 0
        include, blank_format = None, getattr(self, "last_blank_format", "srt")
        if ask:
            choices = export_choices(chinese_only)
            disabled = {key for key, _ in choices if key in ZH_KEYS and not translated}
            note = f"还有 {missing} 条没有中文译文，中文相关项已暂时禁用；可以先导出原文或空轴。" if missing else ""
            dialog = ExportDialog(self, choices, default_export_selection(include_zh, chinese_only, translated),
                                  disabled=disabled, blank_format=blank_format, note=note,
                                  ass_style=self.ass_style_choice(),
                                  ass_style_mode=self.project.get("ass_style_mode", "keep"))
            self.wait_window(dialog)
            if dialog.result is None:
                return
            include = dialog.result["include"]
            self.last_blank_format = blank_format = dialog.result["blank_format"]
            if "ass_style_mode" in dialog.result:
                self.project["ass_style_mode"] = dialog.result["ass_style_mode"]
        warning = self.style_edit_warning()
        if warning and not messagebox.askyesno("样式改动对不上", warning + "\n\n仍然要导出吗？"):
            return
        wanted_keys = (default_export_keys(include_zh, chinese_only) if include is None else set(include))
        has_ass = ("zh_ass" in wanted_keys) or ("blank" in wanted_keys and blank_format == "ass")
        timing_rule = None
        if ask and has_ass:
            ass_confirm = AssTimingConfirmDialog(self, context="export")
            self.wait_window(ass_confirm)
            if ass_confirm.result is None:
                return
            if ass_confirm.result.get("apply"):
                timing_rule = ass_confirm.result["rule"]
        try:
            self.diagnostics.start_task({"mode": "manual_export", "device": "not_used"})
            self.diagnostics.record("media_info", actual_device="not_used")
            self.diagnostics.record("phase", phase="export")
            export_project = self.project
            rule_stats = None
            if timing_rule is not None:
                adjusted, rule_stats = timing_rules.apply_timing_rule(
                    self.project["cues"], timing_rule, duration=self.project.get("duration")
                )
                export_project = dict(self.project, cues=[asdict(c) for c in adjusted])
            files = export_files(self.project_path, export_project, include_zh,
                                 self.ass_style_var.get().strip() or None, self.ass_style_name_var.get(),
                                 include=include, blank_format=blank_format)
            if timing_rule is not None:
                # 导出副本用规范时间轴，原项目保留未改动版本，只同步 last_export
                self.project["last_export"] = export_project.get("last_export", "")
                save_project(self.project_path, self.project)
                self.log(f"已按打轴规范「{timing_rule['name']}」导出："
                         f"延后 {rule_stats['extended']} 条、补最短 {rule_stats['min_padded']} 条、"
                         f"消闪轴 {rule_stats['gaps_closed']} 处、避叠轴 {rule_stats['overlaps_trimmed']} 处。")
            self.diagnostics.record("exported", phase="completed", export_count=len(files))
            self.status_var.set(f"已导出 {len(files)} 份独立文件。")
            self.log("导出位置：" + str(files[0].parent))
        except (UserError, OSError) as exc:
            self.diagnostics.record("error", phase="error", **error_info(exc))
            messagebox.showerror("无法导出", save_error_text(exc))
        except UnicodeError as exc:
            # 2026-10-24 修 Bug 6：编码异常以前没接住——界面不提示，目录里留下半套导出。
            # 正常情况下 ass.render 已自动改用 UTF-8，走到这里说明还有别的字符问题。
            self.diagnostics.record("error", phase="error", **error_info(exc))
            messagebox.showerror(
                "无法导出",
                "导出失败：字幕文件里有些字符存不成原来的编码。\n"
                "请把这条字幕的文字和来源文件发来排查；SRT / TXT / ASS 可分别重试。\n"
                "（详细原因已写进诊断包，导出诊断包时不需要另外说明。）")

    def _apply_timing_rule_to_project(self, rule):
        if not self.project or not self.project.get("cues"):
            return
        adjusted, st = timing_rules.apply_timing_rule(
            self.project["cues"], rule, duration=self.project.get("duration")
        )
        self.project["cues"] = [asdict(c) for c in adjusted]
        save_project(self.project_path, self.project)
        self.reload_project(self.project_path)
        summary = (f"已套用打轴规范「{rule['name']}」：延后 {st['extended']} 条、"
                   f"补最短 {st['min_padded']} 条、消闪轴 {st['gaps_closed']} 处、"
                   f"避叠轴 {st['overlaps_trimmed']} 处")
        if st["ends_unified"] or st["reordered"]:
            summary += f"、统一重叠尾 {st['ends_unified']} 处、同起排序 {st['reordered']} 条"
        self.status_var.set(summary + "。")
        self.log(summary + "。")

    def manage_timing_rules(self):
        has_project = bool(self.project and self.project.get("cues"))
        dialog = TimingRuleManagerDialog(self, has_project=has_project)
        self.wait_window(dialog)
        if dialog.result and dialog.result.get("action") == "apply":
            if self.save_current(silent=True):
                self._apply_timing_rule_to_project(dialog.result["rule"])

    def export_pr_cut(self):
        """看着中文字幕勾选片段，一键导出 Premiere Pro 粗剪 .xml 和对齐的 .srt。"""
        if not self.project or not self.save_current(silent=True):
            if not self.project:
                messagebox.showinfo("暂无字幕", "请先完成识别或打开已保存项目。")
            return
        cues = self.project.get("cues") or []
        if not cues:
            messagebox.showinfo("暂无字幕", "还没有字幕，请先识别或导入 SRT。")
            return
        media_guess = self.source_var.get().strip() or str(self.project.get("input", "")).strip()
        has_all_zh = all(clean(row.get("zh", "")) for row in cues)
        dialog = PrCutDialog(self, cues, media_path=media_guess, has_all_zh=has_all_zh)
        self.wait_window(dialog)
        if dialog.result is None:
            return
        cfg = dialog.result
        out_dir = (self.out_var.get().strip()
                   or (str(Path(self.project_path).parent) if self.project_path else str(Path(cfg["media_path"]).parent)))
        try:
            res = pr_cut.export_premiere_rough_cut(
                cfg["media_path"], cues, cfg["keep_ids"], out_dir,
                language=self.project.get("language") or "ja",
                srt_mode=cfg["srt_mode"],
                pad=cfg["pad"],
                merge_gap=cfg["merge_gap"],
            )
            self.status_var.set(f"已导出 PR 粗剪（{res['segments']} 段，{res['kept_cues']} 条字幕）。")
            self.log(f"PR 粗剪已导出：{res['xml_path'].name} + {res['srt_path'].name}（位置：{res['xml_path'].parent}）")
            messagebox.showinfo(
                "PR 粗剪已导出",
                f"已保留 {res['kept_cues']} 条字幕，自动合并为 {res['segments']} 段视频剪辑。\n\n"
                f"输出文件（在 {res['xml_path'].parent}）：\n"
                f"· {res['xml_path'].name}\n"
                f"· {res['srt_path'].name}\n\n"
                "在 Premiere Pro 里怎么用：\n"
                "1. 文件 → 导入，选中 *_PR粗剪.xml\n"
                "2. 双击项目面板里新出现的序列，就是切好刀的粗剪时间轴\n"
                "3. 把同目录的 *_PR粗剪.srt 拖进字幕轨（时间已逐帧对齐）",
            )
        except (UserError, OSError) as exc:
            messagebox.showerror("无法导出 PR 粗剪", save_error_text(exc))

    def export_diagnostics(self):
        if self.diagnostic_exporting:
            messagebox.showinfo("诊断包", "正在保存诊断包，请稍候。")
            return
        path = filedialog.asksaveasfilename(title="保存诊断包，随后可发来排查", defaultextension=".zip",
                                          initialfile=time.strftime("SubtitleStudio_Diagnostics_%Y%m%d_%H%M%S.zip"),
                                          filetypes=[("诊断压缩包", "*.zip")])
        if not path: return
        self.diagnostic_exporting = True
        def save():
            try:
                self.diagnostics.export_bundle(path)
                self.diagnostic_results.put((True, path))
            except Exception as exc:
                self.diagnostics.record("error", **error_info(exc))
                self.diagnostic_results.put((False, ""))
        threading.Thread(target=save, name="subtitle-diagnostic-export", daemon=True).start()

    def poll_diagnostics(self):
        try:
            ok, path = self.diagnostic_results.get_nowait()
            self.diagnostic_exporting = False
            if ok:
                messagebox.showinfo("诊断包已保存", "把这个 ZIP 发来即可排查：\n" + path + "\n\n未包含字幕正文、API 密钥或完整文件路径；没有自动上传。")
            else:
                messagebox.showerror("诊断包未保存", "请检查目标目录和系统盘是否有空间、是否允许写入，再尝试导出。识别任务不受影响。")
        except queue.Empty:
            pass
        if time.monotonic() - self.last_diagnostic_refresh >= 1 and self.notebook.index(self.notebook.select()) == 3:
            self.last_diagnostic_refresh = time.monotonic()
            self.diagnostic_text.configure(state="normal")
            self.diagnostic_text.delete("1.0", "end")
            self.diagnostic_text.insert("1.0", self.diagnostics.screen_text())
            self.diagnostic_text.configure(state="disabled")

    def report_callback_exception(self, exc, value, tb):
        if hasattr(self, "diagnostics"):
            self.diagnostics.record("ui_error", **error_info(value.with_traceback(tb)))
        messagebox.showerror("界面提示", "界面操作遇到异常。请点击“导出诊断包”保存记录，发来排查。")

    def destroy(self):
        if hasattr(self, "diagnostics"): self.diagnostics.close()
        super().destroy()

    def open_output(self):
        folder = (self.project or {}).get("last_export")
        folder = Path(folder or (str(Path(self.project_path).parent) if self.project_path else self.out_var.get()))
        if not folder.is_dir():
            messagebox.showinfo("输出目录", "任务完成后即可打开导出目录。")
            return
        try:
            if sys.platform == "win32":
                os.startfile(str(folder))
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(folder)])
            else:
                subprocess.Popen(["xdg-open", str(folder)])
        except OSError:
            messagebox.showinfo("输出位置", str(folder))

    def persist_api_key(self):
        """按勾选状态保存或清除本机密钥；返回是否成功。

        **只在明确取消勾选时清除。** 勾着但输入框是空的 → 什么都不做。
        兼容单/多服务商：仅存在 DeepSeek 密钥时保持原样传字符串，同时支持并存 Google Gemini 密钥。
        """
        try:
            import winsecret
            from winsecret import forget_key, save_key
            prov = getattr(self, "_active_provider", core.DEFAULT_PROVIDER)
            keys = getattr(self, "provider_keys", None)
            val = self.api_key_var.get().strip()
            if keys is None:
                if not self.remember_var.get():
                    forget_key()
                elif val:
                    save_key(val)
                return True
            if not self.remember_var.get():
                keys.pop(prov, None)
                packed = winsecret.pack_keys(keys) if hasattr(winsecret, "pack_keys") else ""
                if packed:
                    save_key(packed)
                else:
                    forget_key()
            elif val:
                keys[prov] = val
                packed = winsecret.pack_keys(keys) if hasattr(winsecret, "pack_keys") else val
                save_key(packed)
            return True
        except Exception:
            return False

    def safe_log(self, message):
        """写日志，但连日志本身坏了也不能抛异常（退出路径上用）。"""
        try:
            self.log(message)
        except Exception:                                    # noqa: BLE001
            pass

    def close_app(self):
        """关窗口。

        ⚠️ 这里的铁律：**不管出什么错，窗口都必须关得上**。
        真出过事：设置页因为一个 bug 没建出来，`save_settings()` 读不到控件抛异常，
        `self.destroy()` 那一行就永远执行不到 —— 使用者只能去任务管理器结束进程。
        所以保存都是"尽力而为"：存不下也照关，异常只写进日志。
        """
        try:
            self.persist_api_key()
        except Exception as exc:                             # noqa: BLE001
            self.safe_log(f"退出时保存密钥失败（不影响关闭）：{type(exc).__name__}")
        # 实时字幕开着的话，先把它收了（采集线程和浮窗不能留在进程里）
        live = getattr(self, "live", None)
        if live is not None and getattr(live, "started_at", None):
            try:
                live.stop()
            except Exception as exc:                         # noqa: BLE001
                self.safe_log(f"退出时停止实时字幕失败（不影响关闭）：{type(exc).__name__}")
        if self.busy:
            try:
                stop = messagebox.askyesno("任务正在运行", "停止当前任务并退出？已完成的翻译批次会保留。")
            except Exception:                                # noqa: BLE001
                stop = True
            if stop:
                self.safe_save_settings()
                self.close_when_stopped = True
                self.stop_job()
            return
        try:
            saved = self.save_current(silent=True)
        except Exception as exc:                             # noqa: BLE001
            self.safe_log(f"退出时保存当前条目失败（不影响关闭）：{type(exc).__name__}")
            saved = True
        if saved:
            self.safe_save_settings()
            try:
                self.api_key_var.set("")
            except Exception:                                # noqa: BLE001
                pass
        self.destroy()

    def safe_save_settings(self):
        """存设置，但绝不让它挡住关闭。"""
        try:
            self.save_settings()
        except Exception as exc:                             # noqa: BLE001
            self.safe_log(f"设置没能保存（不影响关闭）：{type(exc).__name__}")


if __name__ == "__main__":
    mp.freeze_support()
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
    app = Application()
    if "--setup-gpu" in sys.argv:
        app.after(600, app.start_gpu_setup)
    app.mainloop()
