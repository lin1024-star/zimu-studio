# -*- coding: utf-8 -*-
"""基于真实音频波形包络与 Silero VAD 的连续句团级时间轴贴边。

复用 faster-whisper 已随包分发的 silero_vad_v6.onnx、onnxruntime 与 numpy，
零新增重量级依赖（不引入 PyTorch），在 10ms 网格上修正 Whisper 词级时间戳的
起拍抢跑、尾音早停/拖长以及连续句团整段漂移。
"""
from __future__ import annotations

import time
from copy import copy


def _morph_clean(mask, fill_gap=4, min_run=3):
    """填平极短清辅音凹陷（<=40ms），去除孤立噪点毛刺（<30ms）。"""
    m = mask.copy()
    n = len(m)
    i = 0
    while i < n:
        if not m[i]:
            j = i
            while j < n and not m[j]:
                j += 1
            if i > 0 and j < n and (j - i) <= fill_gap:
                m[i:j] = True
            i = j
        else:
            i += 1
    i = 0
    while i < n:
        if m[i]:
            j = i
            while j < n and m[j]:
                j += 1
            if (j - i) < min_run:
                m[i:j] = False
            i = j
        else:
            i += 1
    return m


def _find_silences(active, min_frames=7):
    """返回所有持续 >= min_frames (10ms) 的静音缝 [(start_f, end_f), ...]。"""
    out = []
    n = len(active)
    i = 0
    while i < n:
        if not active[i]:
            j = i
            while j < n and not active[j]:
                j += 1
            if j - i >= min_frames:
                out.append((i, j))
            i = j
        else:
            i += 1
    return out


def analyze_waveform(audio, sr=16000):
    """计算 10ms 网格的 RMS 能量包络、Silero VAD 人声概率与发声掩码。"""
    import numpy as np
    from faster_whisper.vad import get_vad_model

    audio = np.asarray(audio, dtype=np.float32).reshape(-1)
    hop = sr // 100  # 10ms = 160 samples
    n_frames = len(audio) // hop
    if n_frames <= 0:
        empty_f = np.zeros(0, dtype=np.float32)
        return empty_f, empty_f, np.zeros(0, dtype=bool)

    vad = get_vad_model()
    pad = (-len(audio)) % 512
    padded = np.pad(audio, (0, pad)) if pad else audio
    probs = vad(padded, num_samples=512).reshape(-1)

    frames = audio[: n_frames * hop].reshape(n_frames, hop)
    rms = np.sqrt(np.mean(frames * frames, axis=1) + 1e-12)

    vad_t = (np.arange(len(probs)) + 0.5) * (512.0 / sr)
    grid_t = (np.arange(n_frames) + 0.5) * 0.01
    vad_10ms = np.interp(grid_t, vad_t, probs, left=0.0, right=0.0)

    quiet = rms[vad_10ms < 0.15]
    noise_floor = float(np.percentile(quiet, 75)) if len(quiet) > 20 else float(np.percentile(rms, 20))
    speech_rms = rms[vad_10ms > 0.5]
    speech_med = float(np.median(speech_rms)) if len(speech_rms) > 20 else max(noise_floor * 4.0, 0.02)
    energy_thr = max(noise_floor * 2.2, speech_med * 0.12, 0.004)

    active = (vad_10ms >= 0.35) | ((vad_10ms >= 0.12) & (rms >= energy_thr))
    active = _morph_clean(active, fill_gap=4, min_run=3)
    return rms, vad_10ms, active


def align_clusters_to_waveform(cues, rms, active, cluster_gap_s=0.15,
                               max_expand_left_s=0.25, max_expand_right_s=0.65,
                               lead_in_s=0.02):
    """连续句团级波形贴边与内部静音缝吸附。

    - 相邻间隔 <= cluster_gap_s 的连续句子打包为同一句团；
    - 句团首尾贴紧真实发声边界（向左回溯限 0.25s 防吞前句孤立词，向右扩展限 0.65s 修尾音早停）；
    - 句团内部切点先随首尾偏移线性重映射（消除 Whisper 整段漂移），再吸附到最近真实静音缝或能量谷底。
    """
    import numpy as np

    if not cues or len(active) == 0:
        return list(cues), {"aligned": False, "moved": 0}

    n = len(active)
    dur = n * 0.01
    silences = _find_silences(active, min_frames=7)
    out = [copy(c) for c in cues]

    clusters = []
    cur = [0]
    for i in range(1, len(out)):
        if float(out[i].start) - float(out[i - 1].end) <= cluster_gap_s:
            cur.append(i)
        else:
            clusters.append(cur)
            cur = [i]
    clusters.append(cur)

    for c_idx, idxs in enumerate(clusters):
        c_first = out[idxs[0]]
        c_last = out[idxs[-1]]
        orig_s = float(c_first.start)
        orig_e = float(c_last.end)

        prev_lim = float(out[clusters[c_idx - 1][-1]].end) if c_idx > 0 else 0.0
        next_lim = float(out[clusters[c_idx + 1][0]].start) if c_idx + 1 < len(clusters) else dur

        si = max(0, min(n - 1, int(round(orig_s * 100))))
        ei = max(si + 1, min(n, int(round(orig_e * 100))))
        if not np.any(active[si:ei]):
            continue

        # 1) 句团开头贴紧声音
        if not active[si]:
            new_si = si + int(np.argmax(active[si:ei]))
        else:
            lo = max(int(round(prev_lim * 100)), int(round((orig_s - max_expand_left_s) * 100)))
            k = si
            while k > lo and active[k - 1]:
                k -= 1
            new_si = k
        new_s = max(prev_lim, new_si * 0.01 - lead_in_s)

        # 2) 句团结尾贴紧落音
        if not active[min(n - 1, ei - 1)]:
            new_ei = ei - int(np.argmax(active[si:ei][::-1]))
        else:
            hi = min(int(round(next_lim * 100)), int(round((orig_e + max_expand_right_s) * 100)))
            k = ei
            while k < hi and active[k]:
                k += 1
            new_ei = k
        new_e = max(new_s + 0.08, min(next_lim, new_ei * 0.01))

        if len(idxs) == 1:
            c_first.start = round(new_s, 3)
            c_first.end = round(new_e, 3)
            continue

        # 3) 句团内多句：线性重映射内部切点 + 吸附真实静音缝 / 局部能量谷底
        orig_span = max(0.05, orig_e - orig_s)
        new_span = max(0.05, new_e - new_s)
        mapped_starts = [new_s]
        mapped_ends = []
        for k_pos in range(len(idxs) - 1):
            a = out[idxs[k_pos]]
            b = out[idxs[k_pos + 1]]
            mid_orig = 0.5 * (float(a.end) + float(b.start))
            frac = (mid_orig - orig_s) / orig_span
            est = new_s + frac * new_span
            est_f = int(round(est * 100))

            best_sil = None
            best_dist = 31  # 300ms 吸附窗口
            min_f = int(round(mapped_starts[-1] * 100)) + 12
            max_f = int(round(new_e * 100)) - 12
            for g0, g1 in silences:
                if g0 <= min_f or g1 >= max_f:
                    continue
                dist = 0 if g0 <= est_f <= g1 else min(abs(g0 - est_f), abs(g1 - est_f))
                if dist < best_dist:
                    best_dist = dist
                    best_sil = (g0, g1)

            if best_sil is not None:
                g0, g1 = best_sil
                b_end = g0 * 0.01
                b_start = max(b_end, g1 * 0.01 - 0.01)
            else:
                lo_v = max(min_f, est_f - 12)
                hi_v = min(max_f, est_f + 12)
                if hi_v > lo_v and len(rms) >= hi_v:
                    vf = lo_v + int(np.argmin(rms[lo_v:hi_v]))
                    b_end = b_start = vf * 0.01
                else:
                    b_end = b_start = est

            b_end = max(mapped_starts[-1] + 0.08, min(new_e - 0.08, b_end))
            b_start = max(b_end, min(new_e - 0.06, b_start))
            mapped_ends.append(b_end)
            mapped_starts.append(b_start)
        mapped_ends.append(new_e)

        for k_pos, idx_c in enumerate(idxs):
            out[idx_c].start = round(mapped_starts[k_pos], 3)
            out[idx_c].end = round(max(mapped_starts[k_pos] + 0.05, mapped_ends[k_pos]), 3)

    moved = sum(
        1 for a, b in zip(cues, out)
        if abs(float(b.start) - float(a.start)) >= 0.05 or abs(float(b.end) - float(a.end)) >= 0.05
    )
    return out, {"aligned": True, "moved": moved}


def align_cues_with_media(cues, media_path):
    """对媒体文件解码并执行句团波形贴边；异常时安全回退原轴，不中断识别。"""
    if not cues or not media_path:
        return list(cues), {"aligned": False, "moved": 0, "elapsed": 0.0}
    t0 = time.perf_counter()
    try:
        from faster_whisper.audio import decode_audio

        audio = decode_audio(str(media_path), sampling_rate=16000)
        rms, _vad_10ms, active = analyze_waveform(audio, sr=16000)
        aligned, stats = align_clusters_to_waveform(cues, rms, active)
        stats["elapsed"] = round(time.perf_counter() - t0, 2)
        return aligned, stats
    except Exception:
        # shortcut: 解码或 VAD 失败时静默回退原轴，避免破坏识别主流程；若未来需排障可接入 diagnostics
        return list(cues), {"aligned": False, "moved": 0, "elapsed": round(time.perf_counter() - t0, 2)}
