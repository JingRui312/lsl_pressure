# -*- coding: utf-8 -*-
"""
lsl_streams.py
提供两个便捷函数：
- create_pressure_outlet(...)：压力数据流（float32），channel_count=1，nominal_srate=0(不规则)
- create_marker_outlet(...)  ：事件标记流（string）
会把单位、标定方式等写入流的 XML metadata，方便下游记录与复现。
"""

from pylsl import StreamInfo, StreamOutlet

def create_pressure_outlet(
    name: str = "GT-FSR-1-Pressure",
    type_: str = "Pressure",
    unit: str = "raw",  # 或 "kg"
    k: float | None = None,
    b: float | None = None,
    full_scale: float | None = None,
    max_pressure: float | None = None,
    source_id: str | None = None
) -> StreamOutlet:
    """
    创建压力 LSL Outlet（1 通道 float32，非定频）。
    unit：数据单位（"raw" 或 "kg"...）
    k/b：若使用线性标定 scaled=raw*k+b，会写入 metadata
    full_scale/max_pressure：若使用满量程映射，也写入 metadata
    """
    info = StreamInfo(
        name=name,
        type=type_,
        channel_count=1,
        nominal_srate=0.0,       # 0 = irregular sampling
        channel_format="float32",
        source_id=source_id or name
    )
    # 元数据（XML）
    desc = info.desc()
    desc.append_child_value("manufacturer", "GT-FSR-1")
    chs = desc.append_child("channels")
    ch = chs.append_child("channel")
    ch.append_child_value("label", "pressure")
    ch.append_child_value("unit", unit)

    cal = desc.append_child("calibration")
    if (k is not None) or (b is not None):
        cal.append_child_value("mode", "linear_kb")
        if k is not None: cal.append_child_value("k", str(k))
        if b is not None: cal.append_child_value("b", str(b))
    elif (full_scale is not None) and (max_pressure is not None):
        cal.append_child_value("mode", "fullscale_map")
        cal.append_child_value("full_scale_raw", str(full_scale))
        cal.append_child_value("max_pressure", str(max_pressure))
    else:
        cal.append_child_value("mode", "raw")

    outlet = StreamOutlet(info, chunk_size=0, max_buffered=360)
    print(f"[LSL] 压力流已创建：name={name}, unit={unit}")
    return outlet

def create_marker_outlet(
    name: str = "GT-FSR-1-Markers",
    type_: str = "Markers",
    source_id: str | None = None
) -> StreamOutlet:
    """
    创建事件标记（Markers）LSL Outlet（1 通道 string，非定频）
    """
    info = StreamInfo(
        name=name,
        type=type_,
        channel_count=1,
        nominal_srate=0.0,
        channel_format="string",
        source_id=source_id or name
    )
    desc = info.desc()
    desc.append_child_value("purpose", "event_markers")
    outlet = StreamOutlet(info, chunk_size=1, max_buffered=128)
    print(f"[LSL] 事件流已创建：name={name}")
    return outlet
