#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""DiskGuard 磁盘可用空间趋势（纯标准函式库）。

样本按时间由旧到新排列，每笔仅包含 ``ts``、``total_bytes`` 与
``free_bytes``。``ts`` 是 Unix 秒数； append_sample 也接受 datetime 或
ISO 8601 时间。预测先以稳健直线筛除孤立异常值，再对剩馀样本做最小平方
线性回归。样本数或时间跨度不足、噪音过高时，不会给出耗尽时间估计。

predict 的 direction 为 ``down`` / ``up`` / ``flat`` / ``unknown``；
daily_change_bytes 是回归得到的每日可用空间变化（下降为负数）。
"""
from __future__ import annotations

import datetime
import math
import time
from collections.abc import Mapping


DEFAULT_TREND = {
    "enabled": True,
    "sample_interval_sec": 900,
    "history_days": 30,
    "max_samples": 4000,
    "min_samples": 24,
    "min_span_hours": 6,
}

__all__ = [
    "DEFAULT_TREND",
    "normalize_config",
    "append_sample",
    "predict",
]

_DAY_SEC = 86400.0
# 趋势至少横跨样本中位容量的 0.1%，才把极小变化视为有意义的方向。
_MIN_RELATIVE_SPAN_CHANGE = 0.001
# 比 MAD 宽八倍，避免把正常读取波动当成异常值。
_OUTLIER_MAD_MULTIPLIER = 8.0 * 1.4826
# 即便样本完全贴合直线，也忽略小于容量 0.1% 的孤立偏差。
_OUTLIER_CAPACITY_FRACTION = 0.001
_MAX_ROBUST_POINTS = 128


def _positive_number(value, field):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("%s must be a positive finite number" % field)
    try:
        finite = math.isfinite(float(value))
    except (OverflowError, TypeError, ValueError):
        finite = False
    if not finite or value <= 0:
        raise ValueError("%s must be a positive finite number" % field)
    return value


def _positive_int(value, field):
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError("%s must be a positive integer" % field)
    return value


def normalize_config(raw=None):
    """合并并验证趋势设定；未知键忽略，不修改传入物件或预设值。"""
    if raw is None:
        raw = {}
    if not isinstance(raw, Mapping):
        raise ValueError("trend config must be a mapping")

    config = dict(DEFAULT_TREND)
    enabled = raw.get("enabled", DEFAULT_TREND["enabled"])
    if not isinstance(enabled, bool):
        raise ValueError("enabled must be a boolean")
    config["enabled"] = enabled

    for field in ("sample_interval_sec", "history_days", "min_span_hours"):
        config[field] = _positive_number(raw.get(field, DEFAULT_TREND[field]),
                                         field)
    for field in ("max_samples", "min_samples"):
        config[field] = _positive_int(raw.get(field, DEFAULT_TREND[field]),
                                      field)
    if config["min_samples"] < 3:
        raise ValueError("min_samples must be at least 3")
    return config


def _timestamp(value, field="timestamp"):
    if isinstance(value, datetime.datetime):
        try:
            if value.tzinfo is None:
                value = value.replace(tzinfo=datetime.timezone.utc)
            result = value.timestamp()
        except (OverflowError, OSError, ValueError) as exc:
            raise ValueError("invalid %s" % field) from exc
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            result = float(value)
        except (OverflowError, TypeError, ValueError) as exc:
            raise ValueError("invalid %s" % field) from exc
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            raise ValueError("invalid %s" % field)
        try:
            if text.endswith(("Z", "z")):
                text = text[:-1] + "+00:00"
            parsed = datetime.datetime.fromisoformat(text)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=datetime.timezone.utc)
            result = parsed.timestamp()
        except (OverflowError, OSError, ValueError) as exc:
            raise ValueError("invalid %s" % field) from exc
    else:
        raise ValueError("invalid %s" % field)
    if not math.isfinite(result):
        raise ValueError("invalid %s" % field)
    return result


def _bytes_value(value, field):
    if isinstance(value, bool):
        raise ValueError("%s must be a non-negative integer" % field)
    if isinstance(value, int):
        result = value
    elif isinstance(value, float) and math.isfinite(value) and value.is_integer():
        result = int(value)
    else:
        raise ValueError("%s must be a non-negative integer" % field)
    if result < 0:
        raise ValueError("%s must be a non-negative integer" % field)
    return result


def _clean_samples(samples):
    """复制合法样本、按时间排序，并对相同时间戳保留最后一笔。"""
    by_ts = {}
    for row in samples or []:
        if not isinstance(row, Mapping):
            continue
        if not all(key in row for key in ("ts", "total_bytes", "free_bytes")):
            continue
        try:
            ts = _timestamp(row["ts"], "sample ts")
            total = _bytes_value(row["total_bytes"], "total_bytes")
            free = _bytes_value(row["free_bytes"], "free_bytes")
        except (TypeError, ValueError, OverflowError):
            continue
        if total <= 0 or free > total:
            continue
        by_ts[ts] = {"ts": ts, "total_bytes": total, "free_bytes": free}
    return [by_ts[ts] for ts in sorted(by_ts)]


def _disk_sample(disk, ts):
    if not isinstance(disk, Mapping):
        raise ValueError("disk must be a mapping")
    if "total_bytes" not in disk or "free_bytes" not in disk:
        raise ValueError("disk must contain total_bytes and free_bytes")
    total = _bytes_value(disk["total_bytes"], "total_bytes")
    free = _bytes_value(disk["free_bytes"], "free_bytes")
    if total <= 0 or free > total:
        raise ValueError("disk bytes are outside the valid range")
    return {"ts": ts, "total_bytes": total, "free_bytes": free}


def append_sample(samples, disk, now=None, config=None):
    """加入一笔样本，按采样间隔去重，再依历史天数与笔数修剪。

    同一采样时间桶内保留较新的一笔，因此重复轮询会更新该桶而不会无限
    增长。传入的 samples 与 disk 均不会被修改。趋势停用时只修剪旧样本。
    """
    cfg = normalize_config(config)
    now_ts = _timestamp(time.time() if now is None else now, "now")
    cleaned = _clean_samples(samples)
    if cfg["enabled"]:
        cleaned.append(_disk_sample(disk, now_ts))

    interval = float(cfg["sample_interval_sec"])
    by_bucket = {}
    for row in cleaned:
        bucket = math.floor(row["ts"] / interval)
        previous = by_bucket.get(bucket)
        if previous is None or row["ts"] >= previous["ts"]:
            by_bucket[bucket] = row
    cleaned = [by_bucket[key] for key in sorted(by_bucket)]

    cutoff = now_ts - float(cfg["history_days"]) * _DAY_SEC
    cleaned = [row for row in cleaned if row["ts"] >= cutoff]
    return cleaned[-int(cfg["max_samples"]):]


def _median(values):
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2.0


def _ols(points):
    """对 (x_days, y_bytes) 做线性回归，返回斜率、截距与拟合诊断。"""
    count = len(points)
    if count < 3:
        return None
    mean_x = math.fsum(point[0] for point in points) / count
    mean_y = math.fsum(point[1] for point in points) / count
    sxx = math.fsum((x - mean_x) ** 2 for x, _y in points)
    if sxx <= 0:
        return None
    sxy = math.fsum((x - mean_x) * (y - mean_y) for x, y in points)
    slope = sxy / sxx
    intercept = mean_y - slope * mean_x
    fitted = [intercept + slope * x for x, _y in points]
    residuals = [y - estimate for (x, y), estimate in zip(points, fitted)]
    sse = math.fsum(residual * residual for residual in residuals)
    sst = math.fsum((y - mean_y) ** 2 for _x, y in points)
    tolerance = max(1e-9, abs(sst) * 1e-12)
    if sse <= tolerance:
        sse = 0.0
    r2 = 1.0 if sst <= tolerance else max(0.0, min(1.0, 1.0 - sse / sst))
    if sst <= tolerance and sse > 0:
        r2 = 0.0
    noise_std = math.sqrt(sse / (count - 2)) if count > 2 else 0.0
    slope_se = noise_std / math.sqrt(sxx)
    if slope_se > 0:
        t_ratio = abs(slope) / slope_se
    else:
        t_ratio = math.inf if slope != 0 else 0.0
    return {
        "slope": slope,
        "intercept": intercept,
        "r2": r2,
        "noise_std": noise_std,
        "slope_se": slope_se,
        "t_ratio": t_ratio,
        "count": count,
    }


def _robust_regression(samples, min_samples):
    """先用 Theil-Sen 子样本定线，再以 MAD 筛掉孤立异常值。"""
    count = len(samples)
    if count < max(3, min_samples):
        return None
    origin_ts = samples[0]["ts"]
    origin_y = samples[0]["free_bytes"]
    xs = [(row["ts"] - origin_ts) / _DAY_SEC for row in samples]
    ys = [row["free_bytes"] - origin_y for row in samples]

    if count <= _MAX_ROBUST_POINTS:
        indexes = list(range(count))
    else:
        last = count - 1
        indexes = [((index * last + _MAX_ROBUST_POINTS // 2)
                    // (_MAX_ROBUST_POINTS - 1))
                   for index in range(_MAX_ROBUST_POINTS)]

    slopes = []
    for offset, left in enumerate(indexes):
        for right in indexes[offset + 1:]:
            dx = xs[right] - xs[left]
            if dx > 0:
                slopes.append((ys[right] - ys[left]) / dx)
    if not slopes:
        return None
    robust_slope = _median(slopes)
    robust_intercept = _median([y - robust_slope * x
                                for x, y in zip(xs, ys)])
    residuals = [y - (robust_intercept + robust_slope * x)
                 for x, y in zip(xs, ys)]
    center = _median(residuals)
    mad = _median([abs(residual - center) for residual in residuals])
    typical_total = _median([row["total_bytes"] for row in samples])
    limit = max(_OUTLIER_MAD_MULTIPLIER * mad,
                typical_total * _OUTLIER_CAPACITY_FRACTION, 1.0)
    kept = [(x, y) for x, y, residual in zip(xs, ys, residuals)
            if abs(residual - center) <= limit]

    # 最多忽略两笔异常值；再多就拒绝预测，不能让少数点决定整条趋势。
    minimum_fit = max(3, min_samples - 2)
    if len(kept) < minimum_fit:
        return None
    fit = _ols(kept)
    if fit is None:
        return None
    fit["origin_y"] = origin_y
    fit["last_x"] = xs[-1]
    fit["span_days"] = kept[-1][0] - kept[0][0]
    return fit


def _threshold(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("threshold_pct must be between 0 and 100")
    try:
        number = float(value)
    except (OverflowError, TypeError, ValueError) as exc:
        raise ValueError("threshold_pct must be between 0 and 100") from exc
    if not math.isfinite(number) or not 0 <= number <= 100:
        raise ValueError("threshold_pct must be between 0 and 100")
    return number


def _result(status, direction, confidence, r2, sample_count, span_days,
            daily_change, eta, threshold, free_pct, message, short_message):
    return {
        "status": status,
        "direction": direction,
        "confidence": confidence,
        "r2": r2,
        "samples": sample_count,
        "span_days": span_days,
        "daily_change_bytes": daily_change,
        "eta_days": eta,
        "threshold_pct": threshold,
        "free_pct": free_pct,
        "message": message,
        "short_message": short_message,
    }


def _format_daily_bytes(value):
    return "%.2f GiB" % (abs(value) / (1024 ** 3))


def predict(samples, disk, threshold_pct, config=None):
    """预测指定磁盘的可用空间趋势；disk 仅用于标识与未来扩展，不参与计算。"""
    del disk  # samples 已属于该磁盘；保留参数以符合公共 API。
    cfg = normalize_config(config)
    threshold = _threshold(threshold_pct)
    cleaned = _clean_samples(samples)
    count = len(cleaned)
    latest = cleaned[-1] if cleaned else None
    free_pct_exact = (latest["free_bytes"] * 100.0 / latest["total_bytes"]
                      if latest else None)
    free_pct = round(free_pct_exact, 4) if latest else None
    span_days = ((cleaned[-1]["ts"] - cleaned[0]["ts"]) / _DAY_SEC
                 if len(cleaned) >= 2 else 0.0)
    rounded_span = round(span_days, 6)

    if not cfg["enabled"]:
        return _result("disabled", "unknown", "low", None, count, rounded_span,
                       None, None, threshold, free_pct,
                       "磁碟趋势预测已停用。", "趋势已停用")

    enough = (count >= cfg["min_samples"]
              and span_days * 24.0 >= cfg["min_span_hours"])
    fit = _robust_regression(cleaned, cfg["min_samples"]) if enough else None
    if fit is None:
        if latest and free_pct_exact < threshold:
            return _result(
                "critical", "unknown", "low", None, count, rounded_span,
                None, None, threshold, free_pct,
                "目前剩馀 %.2f%%，已低於門檻 %.2f%%。" % (free_pct, threshold),
                "空間嚴重不足")
        return _result(
            "insufficient", "unknown", "low", None, count, rounded_span,
            None, None, threshold, free_pct,
            "样本不足或波动过大：需至少 %d 笔并涵盖 %.1f 小时；目前 %d 笔、%.2f 天。"
            % (cfg["min_samples"], cfg["min_span_hours"], count, span_days),
            "资料不足")

    # 回归横轴已经以天为单位，因此斜率本身就是每日字节变化。
    daily_change = fit["slope"]
    typical_total = _median([row["total_bytes"] for row in cleaned])
    relative_span_change = abs(daily_change) * fit["span_days"] / typical_total
    reliable_direction = (fit["t_ratio"] >= 3.0
                          and fit["r2"] >= 0.6
                          and relative_span_change >= _MIN_RELATIVE_SPAN_CHANGE)

    if reliable_direction and daily_change < 0:
        status = "draining"
        direction = "down"
    elif reliable_direction and daily_change > 0:
        status = "recovering"
        direction = "up"
    else:
        status = "stable"
        direction = "flat"

    if reliable_direction:
        if (fit["t_ratio"] >= 8.0 and fit["r2"] >= 0.98
                and fit["count"] >= 48 and fit["span_days"] >= 1.0):
            confidence = "high"
        elif fit["t_ratio"] >= 3.0 and fit["r2"] >= 0.8:
            confidence = "medium"
        else:
            confidence = "low"
    else:
        # 低噪音的稳定趋势可以给中可信度；高噪音时即使看似稳定也降为低。
        confidence = ("medium" if fit["r2"] >= 0.8
                      and fit["noise_std"] <= typical_total * 0.001
                      else "low")

    eta = None
    if status == "draining" and confidence != "low":
        threshold_bytes = latest["total_bytes"] * threshold / 100.0
        fitted_latest = (fit["origin_y"] + fit["intercept"]
                         + fit["slope"] * fit["last_x"])
        headroom = fitted_latest - threshold_bytes
        # 用慢两倍标准误差以上的下降速度估算，避免把噪音当成快速耗尽。
        conservative_rate = -daily_change - 2.0 * fit["slope_se"]
        if conservative_rate > 0:
            eta = round(max(0.0, headroom) / conservative_rate, 4)

    r2 = round(fit["r2"], 6)
    change_out = round(daily_change, 3)
    eta_out = eta

    if latest and free_pct_exact < threshold:
        status = "critical"
        eta_out = None
        message = "目前剩馀 %.2f%%，已低於門檻 %.2f%%。" % (free_pct, threshold)
        short_message = "空間嚴重不足"
    elif status == "draining":
        if eta_out is not None:
            message = ("可用空間持續下降，預估約 %.1f 天後達到 %.2f%% 門檻。"
                       % (eta_out, threshold))
            short_message = "持續下降"
        else:
            message = "可用空間呈下降趨勢，但噪音偏高，暫不預估耗盡時間。"
            short_message = "下降且不穩"
    elif status == "recovering":
        message = "可用空間持續恢復，每日約增加 %s。" % _format_daily_bytes(daily_change)
        short_message = "空間恢復中"
    elif confidence == "low":
        message = "可用空間波動較大，暫不預測耗盡時間。"
        short_message = "波動較大"
    else:
        message = "可用空間趨勢穩定。"
        short_message = "空間穩定"

    return _result(status, direction, confidence, r2, count, rounded_span,
                   change_out, eta_out, threshold, free_pct, message,
                   short_message)


if __name__ == "__main__":
    # 模块本身不读写配置或历史文件；直接执行时只展示默认设定。
    print(normalize_config())
