# -*- coding: utf-8 -*-
"""字幕打轴规范（内置字幕组单人/多人标准 + 用户自由增删切换）。

规则持久化到用户数据目录 `timing_rules.json`（不污染 settings.json）。
"""
import json
import uuid
from pathlib import Path

from core import Cue, atomic_write, clean
from paths import data_root

RULES_FILE = "timing_rules.json"

SINGLE_NOTES = (
    "单人规范：\n"
    "1. 根据文本断句打轴（注意长句子的断句，尽量断在完整的语义块之后）\n"
    "2. 轴的开始时间点贴紧声音，结束时间点延后 300ms 左右\n"
    "3. 一段轴的长度最短为 500ms；少于 500ms 时延长结束时间点\n"
    "4. 按 2 和 3 延长过后，相邻空隙小于 300ms 时将前句结束延至后句开始（消除闪轴）\n"
    "5. 按 2 和 3 延长过后，当前句结束超过后句开始（约 300ms 左右）时切齐到后句开始（避免叠轴）"
)

MULTI_NOTES = (
    "多人规范：\n"
    "1. 基本要求与单人相同（延后 300ms、最短 500ms、消闪轴 300ms、延长导致的叠轴切齐）\n"
    "2. 两条轴开始时间相同时，时间较长的轴放屏幕底部；结束时间也一致时，文字较长的轴放屏幕底部\n"
    "3. （建议）有时间重叠的多条轴结束时间相近但不相同时，统一为最晚的结束时间\n"
    "4. （建议）几个短句重叠时，如有必要，可用 \"-内容A {\\r其他样式}-内容B\" 置于一行"
)

BUILTIN_RULES = [
    {
        "id": "builtin_single",
        "name": "字幕组标准 · 单人",
        "builtin": True,
        "mode": "single",
        "end_extend_ms": 300,
        "min_duration_ms": 500,
        "close_gap_ms": 300,
        "avoid_overlap_ms": 300,
        "align_same_start_order": False,
        "unify_overlap_end_ms": 0,
        "notes": SINGLE_NOTES,
    },
    {
        "id": "builtin_multi",
        "name": "字幕组标准 · 多人",
        "builtin": True,
        "mode": "multi",
        "end_extend_ms": 300,
        "min_duration_ms": 500,
        "close_gap_ms": 300,
        "avoid_overlap_ms": 300,
        "align_same_start_order": True,
        "unify_overlap_end_ms": 300,
        "notes": MULTI_NOTES,
    },
    {
        "id": "none",
        "name": "不套用规则（保持原样）",
        "builtin": True,
        "mode": "none",
        "end_extend_ms": 0,
        "min_duration_ms": 0,
        "close_gap_ms": 0,
        "avoid_overlap_ms": 0,
        "align_same_start_order": False,
        "unify_overlap_end_ms": 0,
        "notes": "不对时间轴做任何自动调整，原样导出。",
    },
]

DEFAULT_ACTIVE_ID = "builtin_single"


def _clamp_int(value, default, lo=0, hi=10000):
    try:
        v = int(round(float(value)))
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, v))


def normalize_rule(raw, *, builtin=False):
    """清洗单条规则字典，缺字段补默认值，防坏配置。"""
    mode = str(raw.get("mode", "single")).strip().lower()
    if mode not in ("single", "multi", "none"):
        mode = "single"
    return {
        "id": str(raw.get("id") or f"custom_{uuid.uuid4().hex[:8]}"),
        "name": str(raw.get("name") or "自定义打轴规则").strip()[:40] or "自定义打轴规则",
        "builtin": bool(builtin),
        "mode": mode,
        "end_extend_ms": _clamp_int(raw.get("end_extend_ms", 300), 300),
        "min_duration_ms": _clamp_int(raw.get("min_duration_ms", 500), 500),
        "close_gap_ms": _clamp_int(raw.get("close_gap_ms", 300), 300),
        "avoid_overlap_ms": _clamp_int(raw.get("avoid_overlap_ms", 300), 300),
        "align_same_start_order": bool(raw.get("align_same_start_order", mode == "multi")),
        "unify_overlap_end_ms": _clamp_int(raw.get("unify_overlap_end_ms", 300 if mode == "multi" else 0), 0),
        "notes": str(raw.get("notes") or "").strip(),
    }


def rule_summary(rule):
    """一行摘要，给界面状态栏和确认弹窗显示。"""
    if not rule or rule.get("mode") == "none":
        return "不调整时间轴，保持原样"
    parts = [
        "多人" if rule.get("mode") == "multi" else "单人",
        f"结束+{rule.get('end_extend_ms', 0)}ms",
        f"最短{rule.get('min_duration_ms', 0)}ms",
        f"消闪<{rule.get('close_gap_ms', 0)}ms",
    ]
    if rule.get("avoid_overlap_ms", 0) > 0:
        parts.append(f"避叠{rule['avoid_overlap_ms']}ms")
    if rule.get("align_same_start_order"):
        parts.append("同起长轴置底")
    if rule.get("unify_overlap_end_ms", 0) > 0:
        parts.append(f"重叠尾对齐≤{rule['unify_overlap_end_ms']}ms")
    return "｜".join(parts)


def rules_path(root=None):
    return Path(root) / RULES_FILE if root is not None else data_root() / RULES_FILE


def load_store(root=None):
    """读取规则库，返回 {"active_id": str, "rules": [builtin..., custom...]}。"""
    builtins = [dict(r) for r in BUILTIN_RULES]
    custom = []
    active_id = DEFAULT_ACTIVE_ID
    path = rules_path(root)
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                if isinstance(data.get("active_id"), str):
                    active_id = data["active_id"]
                seen = {r["id"] for r in builtins}
                for item in data.get("custom") or []:
                    if isinstance(item, dict):
                        norm = normalize_rule(item, builtin=False)
                        if norm["id"] in seen:
                            norm["id"] = f"custom_{uuid.uuid4().hex[:8]}"
                        seen.add(norm["id"])
                        custom.append(norm)
        except Exception:  # noqa: BLE001 — 配置文件损坏时退回内置默认
            pass
    rules = builtins + custom
    if not any(r["id"] == active_id for r in rules):
        active_id = DEFAULT_ACTIVE_ID
    return {"active_id": active_id, "rules": rules}


def save_store(store, root=None):
    """只把 active_id 和自定义规则写盘；内置规则始终以代码为准。"""
    custom = [normalize_rule(r, builtin=False) for r in store.get("rules", []) if not r.get("builtin")]
    payload = {"active_id": store.get("active_id", DEFAULT_ACTIVE_ID), "custom": custom}
    atomic_write(rules_path(root), json.dumps(payload, ensure_ascii=False, indent=2))


def get_rule(store, rule_id=None):
    target = rule_id or store.get("active_id") or DEFAULT_ACTIVE_ID
    for r in store.get("rules", []):
        if r["id"] == target:
            return r
    return dict(BUILTIN_RULES[0])


def _to_cue(item):
    if isinstance(item, Cue):
        return Cue(item.id, float(item.start), float(item.end), item.source, item.zh)
    return Cue(int(item["id"]), float(item["start"]), float(item["end"]),
               str(item.get("source", "")), str(item.get("zh", "")))


def apply_timing_rule(cues, rule, duration=None):
    """按指定打轴规范处理字幕时间轴，返回 (新 Cue 列表, 改动统计 dict)。"""
    items = [_to_cue(c) for c in cues]
    stats = {
        "extended": 0,
        "min_padded": 0,
        "gaps_closed": 0,
        "overlaps_trimmed": 0,
        "ends_unified": 0,
        "reordered": 0,
    }
    if not items or not rule or rule.get("mode") == "none":
        return items, stats

    mode = rule.get("mode", "single")
    ext_s = _clamp_int(rule.get("end_extend_ms", 300), 300) / 1000.0
    min_s = _clamp_int(rule.get("min_duration_ms", 500), 500) / 1000.0
    gap_s = _clamp_int(rule.get("close_gap_ms", 300), 300) / 1000.0
    ov_s = _clamp_int(rule.get("avoid_overlap_ms", 300), 300) / 1000.0
    unify_s = _clamp_int(rule.get("unify_overlap_end_ms", 0), 0) / 1000.0
    cap_end = float(duration) if duration and float(duration) > 0 else None

    # 记住每条原始结束时间，用于多人模式下区分“本来就重叠”和“延长后才叠”
    work = [{"cue": c, "raw_end": c.end, "orig_idx": i} for i, c in enumerate(items)]
    work.sort(key=lambda w: (w["cue"].start, w["orig_idx"]))

    # 规则 2 & 3：结束延后 + 最短时长补足
    for w in work:
        c = w["cue"]
        end = c.end
        if ext_s > 0:
            end = c.end + ext_s
            stats["extended"] += 1
        if min_s > 0 and (end - c.start) < min_s - 1e-9:
            end = c.start + min_s
            stats["min_padded"] += 1
        if cap_end is not None:
            end = min(end, cap_end)
        c.end = round(max(c.start + 0.01, end), 3)

    # 规则 4 & 5：消除闪轴（间隙 < close_gap）与避免叠轴
    for i in range(len(work) - 1):
        cur = work[i]["cue"]
        nxt = work[i + 1]["cue"]
        raw_end = work[i]["raw_end"]
        gap = nxt.start - cur.end
        if 0 < gap < gap_s - 1e-9:
            cur.end = round(nxt.start, 3)
            stats["gaps_closed"] += 1
        elif cur.end > nxt.start + 1e-9 and nxt.start > cur.start + 0.05:
            overlap = cur.end - nxt.start
            if mode == "single":
                if ov_s > 0:
                    cur.end = round(nxt.start, 3)
                    stats["overlaps_trimmed"] += 1
            else:
                # 多人模式：只切齐“原本不重叠或延长导致轻微叠轴（≤ avoid_overlap）”的情况，保留真正多人同时说话
                originally_overlapped = raw_end > nxt.start + 1e-9
                if ov_s > 0 and (not originally_overlapped or overlap <= ov_s + 1e-9):
                    cur.end = round(nxt.start, 3)
                    stats["overlaps_trimmed"] += 1

    # 多人规则 3（建议）：有时间重叠且结束时间相近的轴，统一为最晚结束时间
    if unify_s > 0 and len(work) > 1:
        i = 0
        while i < len(work):
            group = [work[i]]
            group_max_end = work[i]["cue"].end
            j = i + 1
            while j < len(work) and work[j]["cue"].start < group_max_end - 1e-9:
                group.append(work[j])
                group_max_end = max(group_max_end, work[j]["cue"].end)
                j += 1
            if len(group) > 1:
                ends = [w["cue"].end for w in group]
                max_e = max(ends)
                min_e = min(ends)
                if 1e-9 < (max_e - min_e) <= unify_s + 1e-9:
                    for w in group:
                        if abs(w["cue"].end - max_e) > 1e-9:
                            w["cue"].end = round(max_e, 3)
                            stats["ends_unified"] += 1
            i = j

    # 多人规则 2：同开始时间（10ms 内）时，时间较长的排前（ASS 屏幕底部）；结束也一致则文字较长的排前
    if rule.get("align_same_start_order"):
        before_order = [w["orig_idx"] for w in work]

        def _sort_key(w):
            c = w["cue"]
            text = clean(c.zh) or clean(c.source)
            return (round(c.start, 2), -round(c.end - c.start, 3), -len(text), w["orig_idx"])

        work.sort(key=_sort_key)
        after_order = [w["orig_idx"] for w in work]
        if after_order != before_order:
            stats["reordered"] = sum(1 for a, b in zip(before_order, after_order) if a != b)

    out = []
    for idx, w in enumerate(work, 1):
        c = w["cue"]
        out.append(Cue(idx, round(c.start, 3), round(max(c.start + 0.01, c.end), 3), c.source, c.zh))
    return out, stats
