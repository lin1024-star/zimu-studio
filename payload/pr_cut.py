# -*- coding: utf-8 -*-
"""Premiere Pro 粗剪导出（FCP7 XML + 逐帧对齐 SRT）。

用途：看不懂外语时，在字幕工坊里看着中文字幕勾选要保留的句子，
直接导出 Premiere Pro 可导入的粗剪工程（.xml）和同步重算时间轴的 .srt，
不需要内置视频剪辑器，也不重新编码视频。
"""
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path

from core import Cue, UserError, clean, format_srt

AUDIO_ONLY_EXTS = {".mp3", ".wav", ".m4a", ".flac", ".aac", ".ogg", ".opus", ".wma"}


def rate_from_fps(fps):
    """把浮点帧率换算成 FCP7 XML 的 (timebase, ntsc, exact_fps)。"""
    try:
        val = float(fps)
    except (TypeError, ValueError):
        val = 30.0
    if val <= 0 or val > 240:
        val = 30.0
    for tb in (24, 30, 60):
        ntsc_fps = tb * 1000.0 / 1001.0
        if abs(val - ntsc_fps) < 0.02:
            return tb, True, ntsc_fps
    tb = max(1, min(120, int(round(val))))
    return tb, False, float(tb)


def path_to_pathurl(media_path):
    """Windows / POSIX 绝对路径 → Premiere Pro 可直接链接的 file://localhost/... URL。"""
    posix = Path(media_path).resolve().as_posix()
    if len(posix) >= 2 and posix[1] == ":":
        # Windows 盘符冒号在 PR 导出的 FCP7 XML 中编码为 %3a
        drive = posix[0] + "%3a"
        rest = urllib.parse.quote(posix[2:], safe="/")
        return f"file://localhost/{drive}{rest}"
    return "file://localhost" + urllib.parse.quote(posix, safe="/")


def probe_media(media_path, fallback_duration=0.0):
    """用随包 PyAV 探测媒体帧率、分辨率、音频参数与时长；不可用时安全降级。"""
    path = Path(media_path)
    is_audio_ext = path.suffix.lower() in AUDIO_ONLY_EXTS
    info = {
        "has_video": not is_audio_ext,
        "width": 1920,
        "height": 1080,
        "timebase": 30,
        "ntsc": False,
        "exact_fps": 30.0,
        "has_audio": True,
        "sample_rate": 48000,
        "channels": 2,
        "duration": max(1.0, float(fallback_duration or 0.0)),
    }
    if not path.is_file():
        return info
    try:
        import av
        with av.open(str(path), mode="r", metadata_errors="ignore") as container:
            v_stream = next(iter(container.streams.video), None)
            a_stream = next(iter(container.streams.audio), None)
            info["has_video"] = v_stream is not None
            info["has_audio"] = a_stream is not None
            if v_stream is not None:
                if getattr(v_stream, "width", 0):
                    info["width"] = int(v_stream.width)
                if getattr(v_stream, "height", 0):
                    info["height"] = int(v_stream.height)
                rate = v_stream.average_rate or v_stream.base_rate
                if rate:
                    tb, ntsc, exact = rate_from_fps(float(rate))
                    info["timebase"] = tb
                    info["ntsc"] = ntsc
                    info["exact_fps"] = exact
            if a_stream is not None:
                if getattr(a_stream, "rate", 0):
                    info["sample_rate"] = int(a_stream.rate)
                ch = getattr(a_stream, "channels", 0)
                if not ch and getattr(a_stream, "layout", None) is not None:
                    ch = len(getattr(a_stream.layout, "channels", ()))
                if ch:
                    info["channels"] = max(1, min(2, int(ch)))
            durations = [float(fallback_duration or 0.0)]
            if container.duration:
                durations.append(float(container.duration) / float(av.time_base))
            for st in (v_stream, a_stream):
                if st is not None and st.duration and st.time_base:
                    durations.append(float(st.duration * st.time_base))
            info["duration"] = max(1.0, max(durations))
    except Exception:  # noqa: BLE001 — 探测失败时退回默认参数，不阻断粗剪导出
        pass
    if not info["has_video"] and not info["has_audio"]:
        info["has_audio"] = True
    return info


def _to_cue(item):
    if isinstance(item, Cue):
        return item
    return Cue(int(item["id"]), float(item["start"]), float(item["end"]),
               str(item.get("source", "")), str(item.get("zh", "")))


def plan_rough_cut(cues, keep_ids, media_info, pad=0.15, merge_gap=1.0):
    """按勾选的字幕 ID 生成帧对齐的粗剪片段列表 + 重算时间轴的新 Cue 列表。"""
    keep = {int(i) for i in keep_ids}
    selected = sorted((_to_cue(c) for c in cues if int(_to_cue(c).id) in keep),
                      key=lambda c: (c.start, c.end, c.id))
    if not selected:
        raise UserError("请至少勾选一条要保留的字幕。")

    pad = max(0.0, float(pad))
    merge_gap = max(0.0, float(merge_gap))
    exact_fps = float(media_info["exact_fps"])
    max_cue_end = max(c.end for c in selected)
    total_dur = max(float(media_info.get("duration") or 0.0), max_cue_end + pad)
    total_frames = max(1, int(round(total_dur * exact_fps)))

    # 1. 合并相邻区间，避免连续对话被切成零碎片段
    raw_groups = []
    for c in selected:
        s = max(0.0, c.start - pad)
        e = min(total_dur, max(c.end + pad, c.start + 0.05))
        if raw_groups and s <= raw_groups[-1]["end"] + merge_gap:
            raw_groups[-1]["end"] = max(raw_groups[-1]["end"], e)
            raw_groups[-1]["cues"].append(c)
        else:
            raw_groups.append({"start": s, "end": e, "cues": [c]})

    # 2. 按精确帧量化并累加粗剪序列时间轴，同时重算每条字幕的新起止时间
    segments = []
    new_cues = []
    seq_cursor = 0
    for idx, grp in enumerate(raw_groups, 1):
        in_f = max(0, min(total_frames - 1, int(round(grp["start"] * exact_fps))))
        out_f = max(in_f + 1, min(total_frames, int(round(grp["end"] * exact_fps))))
        length = out_f - in_f
        seg = {
            "index": idx,
            "in_frame": in_f,
            "out_frame": out_f,
            "seq_start": seq_cursor,
            "seq_end": seq_cursor + length,
        }
        segments.append(seg)

        seg_in_sec = in_f / exact_fps
        seg_dur_sec = length / exact_fps
        seq_base_sec = seq_cursor / exact_fps
        for c in grp["cues"]:
            rel_s = max(0.0, min(seg_dur_sec - 0.01, c.start - seg_in_sec))
            rel_e = min(seg_dur_sec, max(rel_s + 0.05, c.end - seg_in_sec))
            new_cues.append(Cue(
                len(new_cues) + 1,
                round(seq_base_sec + rel_s, 3),
                round(seq_base_sec + rel_e, 3),
                c.source,
                c.zh,
            ))
        seq_cursor += length

    return {
        "segments": segments,
        "cues": new_cues,
        "total_frames": total_frames,
        "seq_frames": seq_cursor,
        "orig_seconds": total_dur,
        "cut_seconds": seq_cursor / exact_fps,
    }


def _sub(parent, tag, text=None, **attrib):
    el = ET.SubElement(parent, tag, attrib)
    if text is not None:
        el.text = str(text)
    return el


def _add_rate(parent, timebase, ntsc):
    rate = _sub(parent, "rate")
    _sub(rate, "timebase", timebase)
    _sub(rate, "ntsc", "TRUE" if ntsc else "FALSE")
    return rate


def _add_file_def(parent, file_id, media_path, media_info, total_frames):
    f = _sub(parent, "file", id=file_id)
    _sub(f, "name", Path(media_path).name)
    _sub(f, "pathurl", path_to_pathurl(media_path))
    _add_rate(f, media_info["timebase"], media_info["ntsc"])
    _sub(f, "duration", total_frames)
    media = _sub(f, "media")
    if media_info["has_video"]:
        vid = _sub(media, "video")
        sc = _sub(vid, "samplecharacteristics")
        _add_rate(sc, media_info["timebase"], media_info["ntsc"])
        _sub(sc, "width", media_info["width"])
        _sub(sc, "height", media_info["height"])
        _sub(sc, "anamorphic", "FALSE")
        _sub(sc, "pixelaspectratio", "square")
        _sub(sc, "fielddominance", "none")
    if media_info["has_audio"]:
        aud = _sub(media, "audio")
        sc = _sub(aud, "samplecharacteristics")
        _sub(sc, "depth", 16)
        _sub(sc, "samplerate", media_info["sample_rate"])
        _sub(aud, "channelcount", media_info["channels"])
    return f


def _add_links(clipitem, links):
    for clip_id, mediatype, track_index, clip_index in links:
        lk = _sub(clipitem, "link")
        _sub(lk, "linkclipref", clip_id)
        _sub(lk, "mediatype", mediatype)
        _sub(lk, "trackindex", track_index)
        _sub(lk, "clipindex", clip_index)


def build_premiere_xml(media_path, media_info, plan, seq_name=None):
    """生成 Premiere Pro 可直接导入的标准 FCP7 XML（xmeml version="4"）。"""
    path = Path(media_path)
    name = seq_name or f"{path.stem}_PR粗剪"
    tb = media_info["timebase"]
    ntsc = media_info["ntsc"]
    total_frames = plan["total_frames"]
    seq_frames = plan["seq_frames"]
    segments = plan["segments"]
    has_video = bool(media_info["has_video"])
    has_audio = bool(media_info["has_audio"])
    channels = max(1, min(2, int(media_info.get("channels", 2)))) if has_audio else 0

    root = ET.Element("xmeml", version="4")
    seq = _sub(root, "sequence", id="sequence-1")
    _sub(seq, "name", name)
    _sub(seq, "duration", seq_frames)
    _add_rate(seq, tb, ntsc)
    tc = _sub(seq, "timecode")
    _add_rate(tc, tb, ntsc)
    _sub(tc, "string", "00:00:00:00")
    _sub(tc, "frame", 0)
    _sub(tc, "displayformat", "NDF")

    media = _sub(seq, "media")
    file_defined = False
    file_id = "file-1"

    def attach_file(clip):
        nonlocal file_defined
        if not file_defined:
            _add_file_def(clip, file_id, media_path, media_info, total_frames)
            file_defined = True
        else:
            _sub(clip, "file", id=file_id)

    def clip_links(i):
        links = []
        if has_video:
            links.append((f"vclip-{i}", "video", 1, i))
        for ch in range(1, channels + 1):
            links.append((f"aclip-{i}-{ch}", "audio", ch, i))
        return links

    if has_video:
        video = _sub(media, "video")
        fmt = _sub(video, "format")
        sc = _sub(fmt, "samplecharacteristics")
        _add_rate(sc, tb, ntsc)
        _sub(sc, "width", media_info["width"])
        _sub(sc, "height", media_info["height"])
        _sub(sc, "anamorphic", "FALSE")
        _sub(sc, "pixelaspectratio", "square")
        _sub(sc, "fielddominance", "none")

        vtrack = _sub(video, "track")
        for seg in segments:
            i = seg["index"]
            clip = _sub(vtrack, "clipitem", id=f"vclip-{i}")
            _sub(clip, "masterclipid", "masterclip-1")
            _sub(clip, "name", path.name)
            _sub(clip, "enabled", "TRUE")
            _sub(clip, "duration", total_frames)
            _add_rate(clip, tb, ntsc)
            _sub(clip, "start", seg["seq_start"])
            _sub(clip, "end", seg["seq_end"])
            _sub(clip, "in", seg["in_frame"])
            _sub(clip, "out", seg["out_frame"])
            attach_file(clip)
            _add_links(clip, clip_links(i))

    if has_audio:
        audio = _sub(media, "audio")
        _sub(audio, "numOutputChannels", channels)
        fmt = _sub(audio, "format")
        sc = _sub(fmt, "samplecharacteristics")
        _sub(sc, "depth", 16)
        _sub(sc, "samplerate", media_info["sample_rate"])
        for ch in range(1, channels + 1):
            atrack = _sub(audio, "track")
            for seg in segments:
                i = seg["index"]
                clip = _sub(atrack, "clipitem", id=f"aclip-{i}-{ch}")
                _sub(clip, "masterclipid", "masterclip-1")
                _sub(clip, "name", path.name)
                _sub(clip, "enabled", "TRUE")
                _sub(clip, "duration", total_frames)
                _add_rate(clip, tb, ntsc)
                _sub(clip, "start", seg["seq_start"])
                _sub(clip, "end", seg["seq_end"])
                _sub(clip, "in", seg["in_frame"])
                _sub(clip, "out", seg["out_frame"])
                attach_file(clip)
                st = _sub(clip, "sourcetrack")
                _sub(st, "mediatype", "audio")
                _sub(st, "trackindex", ch)
                _add_links(clip, clip_links(i))

    ET.indent(root, space="  ")
    body = ET.tostring(root, encoding="unicode")
    return '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n' + body + "\n"


def export_premiere_rough_cut(media_path, cues, keep_ids, out_dir, language="ja",
                              srt_mode="zh", pad=0.15, merge_gap=1.0, stem=None):
    """一键导出 `<stem>_PR粗剪.xml` 和时间轴逐帧对齐的 `<stem>_PR粗剪.srt`。"""
    media = Path(media_path)
    if not media.is_file():
        raise UserError(f"找不到原视频或音频文件：\n{media}\n\n请点「选原视频…」指定对应的素材文件。")

    all_cues = [_to_cue(c) for c in cues]
    max_end = max((c.end for c in all_cues), default=0.0)
    media_info = probe_media(media, fallback_duration=max_end + float(pad))
    plan = plan_rough_cut(all_cues, keep_ids, media_info, pad=pad, merge_gap=merge_gap)

    if srt_mode == "zh":
        missing = [c.id for c in plan["cues"] if not clean(c.zh)]
        if missing:
            raise UserError(f"勾选的字幕里有 {len(missing)} 条还没有中文译文；"
                            "请先补译，或把配套字幕切为「仅原文」。")
        srt_text = format_srt(plan["cues"], translated=True, language=language)
    elif srt_mode == "bilingual":
        missing = [c.id for c in plan["cues"] if not clean(c.zh)]
        if missing:
            raise UserError(f"勾选的字幕里有 {len(missing)} 条还没有中文译文，无法导出双语字幕。")
        srt_text = format_srt(plan["cues"], translated=True, language=language, bilingual=True)
    else:
        srt_text = format_srt(plan["cues"], translated=False, language=language)

    base = stem or media.stem
    out_root = Path(out_dir)
    out_root.mkdir(parents=True, exist_ok=True)
    xml_path = out_root / f"{base}_PR粗剪.xml"
    srt_path = out_root / f"{base}_PR粗剪.srt"

    xml_text = build_premiere_xml(media, media_info, plan, seq_name=f"{base}_PR粗剪")
    xml_path.write_text(xml_text, encoding="utf-8")
    srt_path.write_text(srt_text, encoding="utf-8")

    return {
        "xml_path": xml_path,
        "srt_path": srt_path,
        "kept_cues": len(plan["cues"]),
        "segments": len(plan["segments"]),
        "orig_seconds": plan["orig_seconds"],
        "cut_seconds": plan["cut_seconds"],
        "media_info": media_info,
    }
