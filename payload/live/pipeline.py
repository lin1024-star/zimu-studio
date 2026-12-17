"""实时字幕管道：滑动窗口识别 → 切句 → 翻译。

识别部分的参数是实测出来的（见 _live_sim.py 的结论）：
  WINDOW=20s  每次看最近 20 秒
  RIGHT=1.5s  只提交「已经说了至少 1.5 秒」的内容（末尾还没有右文，不可靠）
  STEP=2.0s   每 2 秒识别一次 —— 显卡实测每步 1.7 秒，占用约 88%，跟得上
"""
import json
import os
import queue
import re
import sys
import threading
import time
import wave
from collections import deque
from pathlib import Path

import numpy as np


def _is_cjk_language(code):
    """这个语言的书写是不是不分词（中日文）→ 拼句子时**不加空格**。

    英语这类必须加空格，否则出来是「Helloeveryone」✗（2026-10-14 实测）。
    """
    return (code or "ja").strip().lower()[:2] in ("ja", "zh", "ko", "yue")


_PUNCT_RE = re.compile(r"[\s。、！？…・,.!?~〜ー―\-「」『』()（）\[\]【】\"'’”]+")


def is_noise_fragment(text, language="ja"):
    """纯标点或日语单假名口癖残片（如 ポ / よ / ん / だ）：顶掉上一句还白花翻译费。"""
    core = _PUNCT_RE.sub("", text or "")
    if not core:
        return True
    if _is_cjk_language(language) and len(core) == 1:
        ch = core[0]
        if ("\u3040" <= ch <= "\u309f") or ("\u30a0" <= ch <= "\u30ff"):
            return True
    return False


def is_fatal_translate_error(exc):
    """重试也没用的翻译错误（密钥失效 / 余额不足 / 权限或模型不存在）。"""
    msg = str(exc or "")
    return any(tag in msg for tag in (
        "HTTP 401", "HTTP 402", "HTTP 403", "HTTP 404",
        "有效的 DeepSeek API 密钥", "DeepSeek 模型名称",
    ))


DEFAULTS = {
    # 识别语言。**2026-10-14 之前这里是写死的 "ja"** ✗ ——
    # 结果英文素材的实时字幕根本用不了。现在由界面上选（日语 / 英语），
    # 默认仍是日语，所以老用法的行为一个字没变 ✓
    # 这一路**不提供「自动识别」**：每 2 秒一个窗口各自判语言会来回跳 ✗
    # （批量任务里可以用自动识别 —— 那是整段一起判，稳）
    "language": "ja",
    # 窗口：每次看最近多少秒。
    # 2026-10-14 实测（同一段 60 秒素材、真实识别线程 + 真实速度回放、只改这一个值）：
    #   · 每步耗时：20s→1.38s，12s→1.07s（省 22%），8s→0.96s，6s→0.84s
    #   · 准确率：把窗口**末尾对齐**、只看真正会提交的那 4 秒 ——
    #     12s 与 20s 完全一致 ✓；8s 出现 1 处听错（これまで → 声まで）；
    #     6s 差异 5.4% ✗
    # 所以取 12：拿掉的是**用不上的左文**（一句话最长 4 秒就切走，见 maxchars/maxwait），
    # 换来每步快 22%，而提交出去的内容一个字不差。
    "window": 12.0,
    # 安全线：新出现的词要等这么久才敢交（窗口末尾没有右文，模型容易听错）。
    # 试过 1.0：实测延迟没有变好（5.9s vs 6.2s，在噪声范围内），
    # 反而增加「听错的词提前交出去、后面改不回来」的风险，所以退回 1.5。
    "right": 1.5,
    # 上一轮和这一轮识别完全一样的词，说明模型有把握，可以更早交。
    # 2026-10-14 实测：把周期降到 2.0 秒时它开始起作用；降到 1.5 秒**不再有额外收益**
    # （延迟中位 3.51s vs 3.56s，已经在噪声范围内）—— 说明此时瓶颈已经不是周期量化，
    # 而是「安全线 1.5s + 每步识别 + 翻译」这三项本身。再往下压要看翻译那一环。
    "right_stable": 0.5,
    # 识别周期。实测：连续说话时每步要 2.29 秒（窗口 20s 那会儿）。
    # 2026-10-14 把窗口降到 12s 之后每步只要 1.07 秒 → step 可以从 3.0 收到 2.0：
    #   · 延迟中位 4.66s → 3.51s（同一段音频、同一次回放对比，−1.15 秒）
    #   · 每步占节拍 53%（原来窗口20s+step2.0 是 97%，几乎没有余量，卡一下就会丢内容）
    #   · 识别文字没有变少（296 字 vs 291 字）
    "step": 2.0,
    "gap": 0.7,            # 静音超过这么久就断句
    "maxchars": 30,        # 一句最长多少字就送去翻译（调小会让字幕变碎，保持 30）
    # 攒够这么多字就先把「半句」翻出来显示，整句好了再替换同一行。
    # 看直播的人等的是「现在在说什么」，先给半句比多等一秒半强。
    #
    # 2026-10-29 从 12 收到 8：使用者实测「一句要 7 秒才出来」。日志拆解显示
    # 「等整句定稿」平均要 1.5~2.5 秒（连续说话时没有 0.7 秒停顿就一直攒）——
    # 8 个字就先发半句，能早 1~1.5 秒看到内容；代价是半句更短、整句替换会多跳一次。
    "partial_chars": 8,
    # 攒够这么久也送去翻译，避免一直等不到静音。
    # 2026-10-29 从 4.0 收到 2.5：连续说话时这一项直接顶满，就是「7 秒」里最大的
    # 一块之一。收到 2.5 秒后，长句最多再等 2.5 秒就会先出半句（整句仍会随后替换）。
    "maxwait": 2.5,
    "maxlag": 10.0,        # 积压超过这么多秒就认了、跳掉一段，别让字幕越来越旧
}


class SentenceAssembler:
    """把陆续提交的词，按静音和长度切成句子。"""

    def __init__(self, cfg, on_sentence):
        self.cfg = cfg
        self.on_sentence = on_sentence
        self.words = []
        self.pending_since = 0.0
        self.last_feed_wall = 0.0
        self.sentence_id = 0          # 每句一个号，界面靠它把「半句」和「整句」认成同一行
        self.partial_sent = False     # 这一句的半成品已经发过了吗
        self.filtered = 0             # 拦掉的纯标点 / 单假名碎片数
        # 拼接词之间要不要空格：中日文不加；英语这类**必须加** ——
        # 2026-10-14 实测：写死不加空格时，英文素材出来是
        # 「Helloeveryone,welcomebacktothestream」✗ 中文翻译也跟着受影响
        self.sep = "" if _is_cjk_language(cfg.get("language")) else " "

    def _join(self, words):
        """把词拼成一句。

        英语这类词间要加空格 ✓ 但**标点前不能加** ——
        2026-10-14 实测：Whisper 把「$10,000」切成「$10」和「,000」两个 token，
        加空格之后变成「$10 ,000」✗（使用者那期实时字幕里真出现了）。
        """
        text = self.sep.join(w[2] for w in words)
        if self.sep:
            text = re.sub(r"\s+([,.;:!?%)\]}»”’])", r"\1", text)      # 标点/右括号前不要空格
            text = re.sub(r"([(\[{«“‘])\s+", r"\1", text)              # 左括号后不要空格
        return text

    def feed(self, new_words):
        for w in new_words:
            if self.words:
                prev = self.words[-1]
                gap = w[0] - prev[1]
                text = self._join(self.words)
                if gap > self.cfg["gap"] or len(text) >= self.cfg["maxchars"]:
                    self.flush()
            self.words.append(w)
            self.pending_since = w[1]
            self.last_feed_wall = time.time()

    def flush_partial(self):
        """手上这半句够长了就先发一版出去。

        看直播的人等的是「现在在说什么」，不是「一句工整的话」。
        先发半句，整句好了再把同一行替换掉 —— 最终文字和原来一样，但早了 1~1.5 秒。

        只发一次：发完就不再发，免得同一行反复跳。
        """
        if self.partial_sent or not self.words:
            return
        text = self._join(self.words).strip()
        if len(text) < self.cfg["partial_chars"]:
            return
        self.partial_sent = True
        # 带上两个墙钟时间：一个是「最后一个词提交」的时刻，一个是「这句交给翻译」的
        # 时刻。两者之差就是「等句子说完/凑长度」花掉的时间 —— 延迟拆解要用（2026-10-29）。
        self.on_sentence({"id": self.sentence_id, "partial": True,
                          "start": self.words[0][0], "end": self.words[-1][1], "ja": text,
                          "commit_wall": self.last_feed_wall, "flush_wall": time.time()})

    def flush_if_stale(self, committed_until, now_wall=None):
        """该不该把手上这半句交出去。

        **关键：要比的是「已经提交到哪个音频时刻」，不是「当前音频时刻」。**
        提交的内容永远比当前音频晚 right 秒（安全线），拿当前时刻去比，
        「停顿了」这个条件会永远成立，于是每 2 秒就切一句 —— 实测导致
        43% 的字幕只有 1~2 个字（「好」「大」「魔」这种）。
        """
        if not self.words:
            return
        # 音频域：从那句话之后，又提交了 gap 秒的音频却没有新词 → 真的停顿了
        audio_stale = committed_until - self.words[-1][1] > self.cfg["gap"]
        # 墙钟域兜底：直播静音时音频时钟不走，不能让半句话永远挂在界面上不显示
        wall_stale = (now_wall is not None and self.last_feed_wall
                      and now_wall - self.last_feed_wall > self.cfg["maxwait"])
        if audio_stale or wall_stale:
            self.flush()

    def flush(self):
        if not self.words:
            return
        text = self._join(self.words).strip()
        if text:
            if not self.partial_sent and is_noise_fragment(text, self.cfg.get("language")):
                self.filtered += 1
            else:
                self.on_sentence({"id": self.sentence_id, "partial": False,
                                  "start": self.words[0][0], "end": self.words[-1][1], "ja": text,
                                  "commit_wall": self.last_feed_wall,
                                  "flush_wall": time.time()})
        self.words = []
        self.pending_since = 0.0
        self.partial_sent = False
        self.sentence_id += 1


class LiveTranscriber(threading.Thread):
    """滑动窗口识别线程。每提交一句，就回调 on_sentence。"""

    def __init__(self, ring, cfg, on_sentence, on_error=None, tmp_path=None):
        super().__init__(daemon=True)
        self.ring = ring
        self.cfg = cfg
        self.on_sentence = on_sentence
        self.on_error = on_error
        self.stop_event = threading.Event()
        self.tmp = Path(tmp_path or "_live_window.wav")
        self.committed_until = 0.0
        self.recent = deque(maxlen=60)   # 最近提交过的词，用来挡掉滑窗造成的重复
        self.prev_words = []             # 上一轮识别结果，用来判断「稳不稳」
        self.model_name = ""             # load() 里填：实际用的是哪个模型
        self.model_note = ""             # load() 里填：不是 turbo 时的提醒
        self.stats = {"steps": 0, "seconds": 0.0, "worst": 0.0, "words": 0,
                      "dups": 0, "skipped": 0, "fast": 0}
        self.model = None
        self.asm = SentenceAssembler(cfg, self._emit)

    def _is_duplicate(self, a, b, text):
        """这个词是不是刚提交过？

        滑动窗口每一轮都会重新识别同一段音频，同一个词会被反复识别出来。
        之前只用一个时间指针去重，结果同一个词被提交两三次 —— 这正是
        「グッボボーイ」「お姉さんたちがが」这种重复音的来源。

        判定用「时间上是否重叠」而不是「文字是否相同」：连着说两遍同一个词
        （「ごめんごめんごめんごめん」）时间上是不重叠的，不能误杀。
        """
        dur = max(1e-6, b - a)
        for x, y, t in self.recent:
            if t != text:
                continue
            if min(b, y) - max(a, x) > 0.6 * dur:
                return True
        return False

    def _emit(self, sentence):
        self.on_sentence(sentence)

    def load(self):
        import gpu_runtime
        from live import studio
        gpu_runtime.prepare_gpu(threading.Event(), lambda k, v: None)
        from faster_whisper import WhisperModel
        from core import ASR_OPTIONS
        self.options = ASR_OPTIONS
        path, name, preferred = studio.find_model()
        if path is None:
            raise RuntimeError("本机一个识别模型都没有。\n"
                               "请打开字幕工坊的安装程序，点「一键安装 / 修复」，"
                               "安装模式选 turbo，装完再打开本程序。")
        self.model_name = name
        if not preferred:
            # 有别的模型就先用着——能跑总比打不开强，但要如实说质量会差些
            self.model_note = (f"注意：没找到 turbo 模型，正在用「{name}」代替，"
                               "识别质量会差一些。想要最好效果，请在字幕工坊里装 turbo。")
        self.model = WhisperModel(
            str(path),
            device="cuda", compute_type="int8_float16", cpu_threads=8, num_workers=1)
        return self.model

    def _transcribe_window(self, data):
        with wave.open(str(self.tmp), "wb") as f:
            f.setnchannels(1)
            f.setsampwidth(2)
            f.setframerate(16000)
            f.writeframes((np.clip(data, -1, 1) * 32767).astype(np.int16).tobytes())
        # 语言从 cfg 拿（界面上选）；没给就退回日语（老行为 ✓）
        segments, _info = self.model.transcribe(
            str(self.tmp), language=self.cfg.get("language") or "ja",
            task="transcribe", **self.options)
        out = []
        for s in segments:
            for w in (s.words or []):
                t = w.word.strip()
                if t:
                    out.append((w.start, w.end, t))
        return out

    def _is_stable(self, a, text):
        """这个词上一轮也识别出来了、文字完全一样吗？

        是的话说明模型对它有把握，可以少等一会儿（见 right_stable）。
        """
        for x, _y, t in self.prev_words:
            if t == text and abs(a - x) < 0.6:
                return True
        return False

    def run(self):
        try:
            if self.model is None:
                self.load()
            # 固定节拍：每 step 秒跑一轮，识别耗时算在 step 里面。
            # 写成「先睡 step 再识别」的话，实际周期会变成 step+识别耗时（实测 3.5 秒而不是 2 秒），
            # 延迟白白多一秒半。
            next_at = time.time()
            while not self.stop_event.is_set():
                wait = next_at - time.time()
                if wait > 0:
                    self.stop_event.wait(min(wait, 0.2))
                    continue
                next_at += self.cfg["step"]
                if next_at < time.time() - self.cfg["step"]:
                    next_at = time.time() + self.cfg["step"]   # 落后太多就重新对齐，别越积越多
                data, t0 = self.ring.window(self.cfg["window"])
                if data.size < 16000:
                    continue
                cost0 = time.time()
                try:
                    words = self._transcribe_window(data)
                except Exception as exc:  # noqa: BLE001
                    if self.on_error:
                        self.on_error(exc)
                    continue
                cost = time.time() - cost0
                self.stats["steps"] += 1
                self.stats["seconds"] += cost
                self.stats["worst"] = max(self.stats["worst"], cost)

                live = self.ring.now()
                # 跟不上时的退路：显卡被别的程序抢走时会积压，字幕会越来越旧。
                # 与其越拖越久，不如丢掉一段老的——观众要的是「现在在说什么」。
                #
                # 但必须先确认「真的还有话没处理」。直播静音时没有词可提交，
                # committed_until 自然不动，看起来就像积压 —— 实测一场直播停了
                # 3 分半，这个判断被触发了 29 次，直播恢复时开头可能被误丢。
                pending_speech = any(t0 + b > self.committed_until + 0.3 for a, b, t in words)
                if pending_speech and live - self.committed_until > self.cfg["maxlag"]:
                    self.stats["skipped"] += 1
                    self.committed_until = live - 3.0
                    self.asm.words = []
                    self.asm.pending_since = 0.0
                fresh = []
                fast = 0
                for a, b, t in words:
                    abs_a, abs_b = t0 + a, t0 + b
                    # 稳的词用短安全线，不稳的词用长安全线
                    stable = self.cfg["right_stable"] < self.cfg["right"] and self._is_stable(abs_a, t)
                    if abs_b > live - (self.cfg["right_stable"] if stable else self.cfg["right"]):
                        continue
                    if abs_a < self.committed_until - 2.0:   # 超出回溯范围
                        continue
                    if self._is_duplicate(abs_a, abs_b, t):
                        self.stats["dups"] += 1
                        continue
                    if stable:
                        fast += 1
                    fresh.append((abs_a, abs_b, t))
                self.stats["fast"] += fast
                self.prev_words = words
                if fresh:
                    for w in fresh:
                        self.recent.append((w[0], w[1], w[2]))
                    self.committed_until = max(self.committed_until,
                                               max(w[1] for w in fresh))
                    self.stats["words"] += len(fresh)
                    self.asm.feed(fresh)
                self.asm.flush_partial()
                # 停顿确认不能等「下一句话的词到了」才发现——那要白等 1~2 秒。
                # 直接看当前这一轮的识别结果：如果这句之后一个词都没有，
                # 而且音频已经走过「安全线 + 停顿阈值」，那就是真的静音了，立刻断句。
                # 这是「观察」而不是「推断」，所以不需要去猜识别有没有落后。
                if (self.asm.words
                        and live - self.asm.words[-1][1] > self.cfg["right"] + self.cfg["gap"]
                        and not any(t0 + b > self.asm.words[-1][1] + 0.3 for a, b, t in words)):
                    self.asm.flush()
                self.asm.flush_if_stale(self.committed_until, time.time())
        except Exception as exc:  # noqa: BLE001
            if self.on_error:
                self.on_error(exc)

    def backlog(self):
        """已经说出去、但还没提交的音频秒数。数字一直涨就说明识别跟不上了。"""
        if not self.model:
            return 0.0
        return max(0.0, self.ring.now() - self.committed_until - self.cfg["right"])

    def stop(self):
        self.stop_event.set()
        self.asm.flush()

    def resync(self):
        """暂停后继续时调用：跳过暂停期间积压的音频，别把老话又翻一遍。"""
        self.asm.words = []
        self.asm.pending_since = 0.0
        self.committed_until = self.ring.now()


class Translator(threading.Thread):
    """翻译线程。

    实测：一句一句翻的时候，翻译比识别慢，队列越积越多，字幕越来越旧
    （跑 55 秒后延迟从 3 秒涨到 14 秒）。两个办法一起用：

      · **攒批**：把已经排队的几条合成一次请求（一次请求翻多条，总耗时几乎不变，
        省掉的是每条一次的网络往返）
      · **限量**：排队超过 max_pending 就丢掉最老的——看直播要的是"现在在说什么"，
        一句十秒前的字幕没有价值

    术语表可以随时替换，下一批立刻生效。
    """

    def __init__(self, key, model, glossary_getter, on_result, on_error=None,
                 max_pending=3, batch_max=6, batch_wait=0.12, provider=None):
        super().__init__(daemon=True)
        self.key = key
        self.model = model
        self.provider = provider
        self.glossary_getter = glossary_getter
        self.on_result = on_result
        self.on_error = on_error
        self.max_pending = max_pending
        self.batch_max = batch_max
        self.batch_wait = batch_wait
        self.q = queue.Queue()
        self.stop_event = threading.Event()
        self.stats = {"batches": 0, "lines": 0, "dropped": 0, "seconds": 0.0, "errors": 0,
                      "reused": 0, "input_tokens": 0, "output_tokens": 0, "cost_cny": 0.0}
        self._ja_tables = None
        self.stats["ja_fixed"] = 0
        self._partial_cache = {}
        self.fatal_error = None

    def _fix_ja(self, sentence):
        """按「日文纠正表」把听错的词改对，再送去翻译。

        表和批量识别共用同一份（放数据根目录），改了表下一批立刻生效。
        表不存在 / 读不了 → 原样返回，不影响出字幕。
        """
        text = sentence.get("ja", "")
        try:
            # 这行 import 必须在 if 外面：写在 if 里面的话，第二次调用会跳过它，
            # ja_fix 就成了"局部变量未赋值"，下面一句直接抛 UnboundLocalError，
            # 再被下面的兜底吞掉 —— 表现是「只有第一句生效，之后永远不生效」，
            # 而且单元测试只发一句时正好测不出来（真踩过）。
            import ja_fix
            if self._ja_tables is None:
                self._ja_tables = ja_fix.TableCache()
            fixed, _hits = ja_fix.apply_text(text, self._ja_tables.get())
        except Exception:  # noqa: BLE001 — 纠正表绝不能拦着出字幕
            return sentence
        if fixed == text:
            return sentence
        self.stats["ja_fixed"] += 1
        return {**sentence, "ja": fixed}

    def submit(self, sentence):
        if self.fatal_error is not None:
            self.stats["dropped"] += 1
            return
        sentence = self._fix_ja(sentence)
        while self.q.qsize() >= self.max_pending:
            try:
                self.q.get_nowait()
                self.stats["dropped"] += 1
            except queue.Empty:
                break
        # 「交给翻译」的时刻：排队等了多久、接口花了多久，靠它拆开（2026-10-29）
        sentence["submit_wall"] = time.time()
        self.q.put(sentence)

    def pending(self):
        return self.q.qsize()

    def _drain_pending(self):
        while True:
            try:
                self.q.get_nowait()
                self.stats["dropped"] += 1
            except queue.Empty:
                break

    def _dedup_batch(self, batch):
        """同批里整句已到时省掉过时半句；整句原文和刚翻过的半句完全相同时直接复用译文。"""
        final_ids = {s.get("id") for s in batch
                     if not s.get("partial") and s.get("id") is not None}
        to_call = []
        for s in batch:
            sid = s.get("id")
            if s.get("partial") and sid in final_ids:
                continue
            if not s.get("partial") and sid is not None:
                cached = self._partial_cache.pop(sid, None)
                if cached is not None and cached[0] == s["ja"]:
                    now = time.time()
                    self.stats["reused"] += 1
                    self.on_result({**s, "zh": cached[1],
                                    "tr_start_wall": now, "tr_wall": now})
                    continue
            to_call.append(s)
        return to_call

    def run(self):
        import core
        try:
            prov = (self.provider or "").strip().lower()
            if prov and prov != "deepseek":
                client = core.DeepSeekClient(self.key or "", self.model, provider=prov)
            else:
                client = core.DeepSeekClient(self.key or "", self.model)
        except Exception as exc:  # noqa: BLE001
            self.stats["errors"] += 1
            self.fatal_error = exc
            if self.on_error:
                self.on_error(exc)
            self._drain_pending()
            return
        while not self.stop_event.is_set():
            try:
                first = self.q.get(timeout=0.3)
            except queue.Empty:
                continue
            batch = [first]
            # 稍等一下，把同时冒出来的短句凑成一次请求
            if self.batch_max > 1:
                time.sleep(self.batch_wait)
                while len(batch) < self.batch_max:
                    try:
                        batch.append(self.q.get_nowait())
                    except queue.Empty:
                        break
            batch = self._dedup_batch(batch)
            if not batch:
                continue
            cues = [core.Cue(i + 1, s["start"], s["end"], s["ja"]) for i, s in enumerate(batch)]
            t0 = time.time()
            request_wall = t0
            try:
                got = client.translate(cues, "ja", "", self.glossary_getter())
            except Exception as exc:  # noqa: BLE001
                self.stats["errors"] += 1
                if self.on_error:
                    self.on_error(exc)
                if is_fatal_translate_error(exc):
                    self.fatal_error = exc
                    self.stats["dropped"] += len(batch)
                    self._drain_pending()
                    return
                # 攒批省时间，代价是失败会连坐：一次请求翻 5 条，失败就丢 5 条。
                # 所以失败的要放回去重试（最多 2 次），别让一次网络抖动吃掉一整段话。
                for s in batch:
                    s["_tries"] = s.get("_tries", 0) + 1
                    if s["_tries"] <= 2:
                        self.q.put(s)
                    else:
                        self.stats["dropped"] += 1
                continue
            self.stats["seconds"] += time.time() - t0
            self.stats["batches"] += 1
            self.stats["lines"] += len(batch)
            in_tok = int(getattr(client, "input_tokens", 0) or 0)
            out_tok = int(getattr(client, "output_tokens", 0) or 0)
            self.stats["input_tokens"] = in_tok
            self.stats["output_tokens"] = out_tok
            if in_tok or out_tok:
                spent = core.calc_token_cost(self.model, in_tok, out_tok, provider=self.provider)
                self.stats["cost_cny"] = spent["cny"]
            done_wall = time.time()
            for i, s in enumerate(batch):
                zh = got.get(i + 1)
                if zh:
                    sid = s.get("id")
                    if s.get("partial") and sid is not None:
                        self._partial_cache[sid] = (s["ja"], zh)
                        if len(self._partial_cache) > 16:
                            self._partial_cache.pop(next(iter(self._partial_cache)))
                    # tr_start_wall = 这一批请求真正开始的时刻；tr_wall = 拿到结果的时刻。
                    # 前者减 submit_wall 就是排队时间，两者之差是接口耗时（2026-10-29）。
                    self.on_result({**s, "zh": zh,
                                    "tr_start_wall": request_wall, "tr_wall": done_wall})

    def stop(self):
        self.stop_event.set()


def load_provider_config(root=None):
    """读出主界面当前选中的翻译服务商、模型和对应密钥（实时字幕与主界面共用）。"""
    import core
    if root is None:
        from live import studio
        root = studio.find_root()
    root = Path(root)
    settings = {}
    try:
        settings = json.loads((root / "settings.json").read_text("utf-8"))
        if not isinstance(settings, dict):
            settings = {}
    except Exception:  # noqa: BLE001
        settings = {}
    provider = core.provider_code(settings.get("provider", core.DEFAULT_PROVIDER))
    models = settings.get("provider_models") if isinstance(settings.get("provider_models"), dict) else {}
    saved_model = (models.get(provider) or settings.get("model") or "").strip()
    if provider == "gemini":
        model = saved_model if saved_model.lower().startswith("gemini") else core.GEMINI_DEFAULT_MODEL
        env_key = os.environ.get("GEMINI_API_KEY", "").strip()
    else:
        # 实时字幕用 DeepSeek 时默认选响应最快的 flash 模型
        model = saved_model if saved_model == core.DEFAULT_MODEL else core.DEFAULT_MODEL
        env_key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    key = env_key or load_key(root, provider=provider) or ""
    return provider, model, key


def load_key(root=None, provider=None):
    """读本机保存的 API 密钥（实时字幕翻译要用）。"""
    import base64
    import json
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import winsecret
    if root is None:
        from live import studio
        root = studio.find_root()
    path = Path(root) / winsecret.SECRET_FILE
    blob = winsecret.unprotect(base64.b64decode(path.read_text("ascii")))
    data = json.loads(blob)
    target = (provider or "deepseek").strip().lower() or "deepseek"
    if isinstance(data.get("keys"), dict) and target in data["keys"]:
        return data["keys"].get(target)
    if target == "deepseek":
        return data.get("key")
    return None


# ---------- 延迟拆解（2026-10-29 加） ----------
#
# 使用者问「为什么延迟 7 秒，是网络吗」。原来只有一个总延迟，看不出谁占大头，
# 所以给每一句带上几个墙钟时间点，显示时拆成四段：
#   识别 = 从这句话说完，到最后一个词被提交（含安全线 1.5s + 2 秒识别节拍 + 推理）
#   等句 = 从最后一个词提交，到这句被交给翻译（等停顿 / 凑长度 / 最长等 maxwait）
#   翻译 = 从交给翻译，到拿到中文（排队 + 接口耗时）
#   显示 = 拿到中文到真的画到屏幕上（正常 <0.3s，大了说明界面线程被卡）
#
# 这些时间点都在各自线程里打，用同一台机器的墙钟，差值是可靠的。
def latency_parts(payload, capture_wall, shown_wall):
    """把一句的延迟拆成四段（秒）。缺字段的旧数据按 0 处理，不抛异常。"""
    end_wall = capture_wall + float(payload.get("end") or 0.0)
    commit_wall = float(payload.get("commit_wall") or end_wall)
    flush_wall = float(payload.get("flush_wall") or commit_wall)
    tr_wall = float(payload.get("tr_wall") or flush_wall)
    shown = float(shown_wall)

    def _clamp(value):
        return max(0.0, value)

    return {
        "recog": _clamp(commit_wall - end_wall),
        "assembly": _clamp(flush_wall - commit_wall),
        "trans": _clamp(tr_wall - flush_wall),
        "shown": _clamp(shown - tr_wall),
        "total": _clamp(shown - end_wall),
    }


def parts_summary(parts):
    """一串拆解 → 各段的中位数，给状态行 / 运行记录用。空的话返回 None。"""
    if not parts:
        return None
    result = {}
    for key in ("recog", "assembly", "trans", "shown", "total"):
        values = sorted(part.get(key, 0.0) for part in parts)
        result[key] = values[len(values) // 2]
    return result


def latency_notice_title():
    return "为什么实时字幕会有几秒延迟"


def latency_notice_text():
    """开启后弹给使用者看的小提示：挑最有代表性的几条，说清「这是正常的」。"""
    return (
        "实时字幕天生有 4～7 秒延迟，这是正常的，不是卡死：\n\n"
        "① 识别要等「安全线」1.5 秒，再按每 2 秒一轮提交（约 2～3 秒）\n"
        "② 一句话要等说完或够长了才定稿（连续说话时最多再等 2.5 秒；"
        "这次已调早：8 个字先出半句）\n"
        "③ 翻译一次约 1.5～2 秒（走 DeepSeek 接口，取决于网络和服务器）\n"
        "④ Wi-Fi 丢包、显卡被别的程序抢，个别句子会再多几秒\n\n"
        "页面上的「延迟中位」旁边会显示拆解（识别+等句+翻译），哪个大一眼看得出。\n"
        "如果要精确时间轴（比如剪视频），请用「识别任务」，不要用实时字幕。"
    )

