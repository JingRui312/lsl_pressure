# -*- coding: utf-8 -*-
"""
gt_fsr_realtime_lsl_ui.py
主程序：集成 UI 控制、实时绘图、LSL 推送、事件触发与保存。
- 底部按钮：开始（重置 t=0 并发 'start'）、暂停/继续、Trigger1/Trigger2、结束并保存（并发 'end'）
- 右下量程选择（RadioButtons）：2 / 5 / 10 / 20 kg（对“满量程映射”模式生效）
- 左上角显示当前压力（按标定/量程映射后的单位）
- LSL：压力流（float32；单位 raw 或 kg），事件流（string）
- 保存：CSV（t_sec, raw, scaled）或视频（MP4/AVI，需系统安装 ffmpeg）
运行前安装依赖：pip install -r requirements.txt
"""

import os
import csv
import time
import argparse
import numpy as np
import matplotlib
import matplotlib.pyplot as plt
from matplotlib.animation import FuncAnimation
from matplotlib.widgets import Button, RadioButtons
from pylsl import local_clock  # LSL 时间戳（秒）

# 本地模块
from fsr_reader import FSRReader, prefer_ch340_port, BAUD
from lsl_streams import create_pressure_outlet, create_marker_outlet

# UI 字体
plt.rcParams["font.sans-serif"] = ["SimHei", "DejaVu Sans"]
plt.rcParams["axes.unicode_minus"] = False

# ----------- 工具：标定与平滑 -----------
def apply_linear_scale(raw_arr, k, b, full_scale, max_pressure):
    """
    两种线性方式：
      1) 若 k 或 b 指定：scaled = raw*k + b
      2) 否则若 full_scale 与 max_pressure 均 >0：scaled = raw/full_scale*max_pressure
      3) 否则返回 None（即仅显示原始单位）
    """
    raw_arr = np.asarray(raw_arr, dtype=float)
    if (k is not None) or (b is not None):
        k = 1.0 if k is None else float(k)
        b = 0.0 if b is None else float(b)
        return raw_arr * k + b
    if (full_scale and full_scale > 0) and (max_pressure and max_pressure > 0):
        return raw_arr / float(full_scale) * float(max_pressure)
    return None

def ema_series(y, alpha=0.25):
    if len(y) == 0: return y
    out = np.empty_like(y, dtype=float)
    s = float(y[0]); out[0] = s
    a = float(alpha)
    for i in range(1, len(y)):
        s = a * float(y[i]) + (1.0 - a) * s
        out[i] = s
    return out

# ----------- 保存 CSV -----------
def save_csv(path, t_list, raw_list, scaled_list, unit_label):
    with open(path, "w", newline="", encoding="utf-8") as fp:
        w = csv.writer(fp)
        w.writerow(["t_sec", "raw", f"scaled({unit_label})"])
        for t, r, s in zip(
            t_list, raw_list,
            (scaled_list if scaled_list is not None else [None]*len(raw_list))
        ):
            w.writerow([f"{t:.6f}", int(r), ("" if s is None else f"{float(s):.6f}")])
    print(f"[SAVE] CSV 已保存: {path}")

# ----------- 主程序 -----------
def main():
    ap = argparse.ArgumentParser(description="GT-FSR-1 实时读取 + LSL 推送 + 控制UI")
    ap.add_argument("--port", type=str, default=None, help="指定串口（默认自动选择 CH340）")
    ap.add_argument("--interval_ms", type=int, default=16, help="绘图刷新间隔(ms) ~60FPS")
    ap.add_argument("--window", type=int, default=800, help="绘图窗口点数")
    ap.add_argument("--smooth", action="store_true", help="EMA 平滑显示（不影响保存与 LSL）")
    # 标定（两种方式选其一）
    ap.add_argument("--k", type=float, default=None, help="斜率k：scaled=raw*k+b")
    ap.add_argument("--b", type=float, default=None, help="截距b：scaled=raw*k+b")
    ap.add_argument("--full_scale", type=float, default=10000.0, help="原始满量程（raw）")
    ap.add_argument("--max_pressure", type=float, default=10.0, help="满量程对应压力（kg）")
    ap.add_argument("--unit", type=str, default="kg", help="显示单位（默认 kg）")
    # LSL stream 名称（可按实验命名规范修改）
    ap.add_argument("--lsl_pressure_name", type=str, default="GT-FSR-1-Pressure", help="LSL 压力流名称")
    ap.add_argument("--lsl_markers_name", type=str, default="GT-FSR-1-Markers", help="LSL 事件流名称")
    args = ap.parse_args()

    port = args.port or prefer_ch340_port()
    print(f"[MAIN] 使用端口: {port} @ {BAUD}")

    # ——启动串口读取线程——
    reader = FSRReader(port, BAUD, timeout=0.01)
    reader.start()

    # ——创建 LSL 流——
    # 决定 LSL 压力单位：若启用标定/映射则为 args.unit（kg），否则 "raw"
    use_scaled = (args.k is not None) or (args.b is not None) or (args.full_scale and args.max_pressure)
    lsl_unit = (args.unit if use_scaled else "raw")

    pressure_outlet = create_pressure_outlet(
        name=args.lsl_pressure_name,
        unit=lsl_unit,
        k=args.k, b=args.b,
        full_scale=args.full_scale, max_pressure=args.max_pressure
    )
    marker_outlet = create_marker_outlet(name=args.lsl_markers_name)

    # ——UI 初始化——
    fig = plt.figure("GT-FSR-1 LSL Realtime", figsize=(12, 6.5))
    plt.subplots_adjust(bottom=0.28, right=0.86)  # 给底部按钮 + 右侧量程留空间
    ax = plt.gca()
    ax.grid(True, linestyle="--", alpha=0.35)
    line, = ax.plot([], [], lw=1.9, alpha=0.95, label="Pressure")
    ax.set_xlabel("Time (s)")
    ylabel = "Pressure (" + (args.unit if use_scaled else "raw units") + ")"
    ax.set_ylabel(ylabel)
    ax.set_title("GT-FSR-1 → LSL")

    text_stats   = ax.text(0.01, 0.98, "", transform=ax.transAxes, va="top")
    text_current = ax.text(0.99, 0.98, "当前: --", transform=ax.transAxes, va="top", ha="right",
                           fontsize=12, fontweight="bold")

    # ——状态容器——
    class S:
        running = False
        paused  = False
        t0 = None
        max_pressure = float(args.max_pressure)  # kg：量程按钮影响此值（仅满量程映射模式）
        # 显示窗口
        xs = []
        ys = []
        # 录制缓存（用于保存）
        rec_t = []
        rec_raw = []
        rec_scaled = []
        # 当前值
        last_raw = None
        last_scaled = None

    # ——底部按钮——
    btn_area = {
        "start":  [0.08, 0.10, 0.12, 0.09],
        "pause":  [0.24, 0.10, 0.12, 0.09],
        "trg1":   [0.40, 0.10, 0.12, 0.09],
        "trg2":   [0.56, 0.10, 0.12, 0.09],
        "stop":   [0.72, 0.10, 0.20, 0.09],
    }
    ax_start = plt.axes(btn_area["start"]);  btn_start = Button(ax_start, "开始")
    ax_pause = plt.axes(btn_area["pause"]);  btn_pause = Button(ax_pause, "暂停")
    ax_trg1  = plt.axes(btn_area["trg1"]);   btn_trg1  = Button(ax_trg1,  "Trigger1")
    ax_trg2  = plt.axes(btn_area["trg2"]);   btn_trg2  = Button(ax_trg2,  "Trigger2")
    ax_stop  = plt.axes(btn_area["stop"]);   btn_stop  = Button(ax_stop,  "结束并保存")

    # ——右下角量程（kg）选择——
    ax_range = plt.axes([0.89, 0.10, 0.09, 0.14])
    radio = RadioButtons(ax_range, ("2 kg", "5 kg", "10 kg", "20 kg"), active=2)
    ax_range.set_title("量程 (kg)", fontsize=10)

    # ——按钮回调——
    def on_start(event=None):
        S.running = True
        S.paused = False
        S.t0 = time.time()
        S.xs.clear(); S.ys.clear()
        S.rec_t.clear(); S.rec_raw.clear(); S.rec_scaled.clear()
        btn_pause.label.set_text("暂停")
        # LSL 事件：start
        marker_outlet.push_sample(["start"], local_clock())
        print("[UI] START → LSL: start")

    def on_pause(event=None):
        if not S.running:
            return
        S.paused = not S.paused
        btn_pause.label.set_text("继续" if S.paused else "暂停")
        print("[UI] PAUSE" if S.paused else "[UI] RESUME")

    def on_trigger(name: str):
        # LSL 事件：trigger1/trigger2
        marker_outlet.push_sample([name], local_clock())
        print(f"[UI] TRIGGER → LSL: {name}")

    def on_stop(event=None):
        if not S.running:
            return
        S.running = False
        S.paused = False
        # LSL 事件：end
        marker_outlet.push_sample(["end"], local_clock())
        print("[UI] END → LSL: end")

        # ——弹保存对话框（CSV 或 MP4/AVI）——
        try:
            import tkinter as tk
            from tkinter import filedialog, messagebox
            root = tk.Tk(); root.withdraw()
            path = filedialog.asksaveasfilename(
                title="保存数据 / 视频",
                defaultextension=".csv",
                filetypes=[
                    ("CSV 文件", "*.csv"),
                    ("MP4 视频", "*.mp4"),
                    ("AVI 视频", "*.avi"),
                    ("所有文件", "*.*"),
                ]
            )
            if not path:
                print("[SAVE] 已取消保存。")
                return

            ext = os.path.splitext(path)[1].lower()
            if ext == ".csv":
                save_csv(path, S.rec_t, S.rec_raw, (S.rec_scaled if use_scaled else None), args.unit)
                messagebox.showinfo("保存成功", f"CSV 已保存：\n{path}")
            elif ext in (".mp4", ".avi"):
                if not matplotlib.animation.writers.is_available("ffmpeg"):
                    messagebox.showerror("无法导出视频", "未检测到 ffmpeg。请先安装 ffmpeg 后重试。")
                    return
                # 以录制的曲线重新渲染并输出为视频
                from matplotlib.animation import FFMpegWriter
                fps = max(5, int(1000 / max(1, args.interval_ms)))
                fig2, ax2 = plt.subplots(figsize=(8, 4.5))
                ax2.grid(True, linestyle="--", alpha=0.35)
                ax2.set_xlabel("Time (s)")
                ax2.set_ylabel(ylabel)
                ax2.set_title("GT-FSR-1 Recording")
                l2, = ax2.plot([], [], lw=1.6)
                xs, ys = [], []

                # 提前设定范围，减少抖动
                if S.rec_t:
                    ax2.set_xlim(S.rec_t[0], (S.rec_t[-1] if S.rec_t[-1] > S.rec_t[0] else S.rec_t[0] + 1))
                ysrc = (S.rec_scaled if use_scaled else [float(v) for v in S.rec_raw])
                if ysrc:
                    ymin, ymax = min(ysrc), max(ysrc)
                    if ymin == ymax: ymin -= 1; ymax += 1
                    m = (ymax - ymin) * 0.12 + 1
                    ax2.set_ylim(ymin - m, ymax + m)

                def gen():
                    for t, y in zip(S.rec_t, ysrc):
                        xs.append(t); ys.append(y)
                        yield xs, ys

                def upd(data):
                    x, y = data
                    l2.set_data(x, y)
                    return l2,

                ani2 = FuncAnimation(fig2, upd, frames=gen, interval=1000//fps, blit=False, cache_frame_data=False)
                writer = FFMpegWriter(fps=fps, metadata={"artist": "GT-FSR-1"})
                ani2.save(path, writer=writer)
                plt.close(fig2)
                messagebox.showinfo("保存成功", f"视频已保存：\n{path}")
                print(f"[SAVE] 视频已保存: {path}")
            else:
                messagebox.showerror("未知格式", f"不支持的扩展名：{ext}")
        except Exception as e:
            print(f"[SAVE] 保存失败: {e}")

    btn_start.on_clicked(on_start)
    btn_pause.on_clicked(on_pause)
    btn_trg1.on_clicked(lambda e: on_trigger("trigger1"))
    btn_trg2.on_clicked(lambda e: on_trigger("trigger2"))
    btn_stop.on_clicked(on_stop)

    # 量程(kg)选择（仅对“满量程映射”数值生效；k/b 模式下仅改变单位语义）
    def on_range(label: str):
        try:
            val = float(label.split()[0])  # "10 kg" -> 10.0
            S.max_pressure = val
            print(f"[UI] 量程设置为 {S.max_pressure} kg")
        except:
            pass
    radio.on_clicked(on_range)

    # ——动画更新（推图 + 推LSL）——
    def update(_):
        # 取出新批次原始值
        batch_raw = reader.get_batch()

        # 实时显示当前值（即使未开始也刷新）
        if batch_raw:
            S.last_raw = batch_raw[-1]
            disp_now = apply_linear_scale([S.last_raw], args.k, args.b, args.full_scale, S.max_pressure)
            S.last_scaled = None if disp_now is None else float(disp_now[0])
            if S.last_scaled is None:
                text_current.set_text(f"当前: {S.last_raw:.0f} (raw)")
            else:
                text_current.set_text(f"当前: {S.last_scaled:.3f} {args.unit}")

        # ——LSL 推送压力值（无论是否开始/暂停都推送，以便外部实时监看）——
        if batch_raw:
            # 选择推送 raw 还是 scaled：若定义了标定/映射，则推送 scaled，否则推送 raw
            arr = apply_linear_scale(batch_raw, args.k, args.b, args.full_scale, S.max_pressure)
            if arr is None:
                # raw → float32
                for v in batch_raw:
                    pressure_outlet.push_sample([float(v)], local_clock())
            else:
                for v in arr:
                    pressure_outlet.push_sample([float(v)], local_clock())

        # 未开始 或 暂停：仅更新 HUD，不滚动曲线、不录制
        if (not S.running) or S.paused or (not batch_raw):
            text_stats.set_text(f"Frames OK={reader.ok}  BAD={reader.bad}  Refresh≈{args.interval_ms}ms")
            return line, text_stats, text_current

        # 计算该批次时间戳（t=0 为按“开始”按钮瞬间）
        now = time.time()
        if S.t0 is None: S.t0 = now
        if len(batch_raw) == 1:
            xs = [now - S.t0]
        else:
            # 粗略按刷新周期均分（设备真实采样间隔不可见）
            step = max(1e-4, args.interval_ms/1000.0/len(batch_raw))
            xs = [now - S.t0 - step*(len(batch_raw)-1-i) for i in range(len(batch_raw))]

        # 选择显示/保存用的序列
        arr_raw = np.asarray(batch_raw, dtype=float)
        arr_scaled = apply_linear_scale(arr_raw, args.k, args.b, args.full_scale, S.max_pressure)
        arr_disp = arr_scaled if (arr_scaled is not None) else arr_raw

        # 显示窗口滚动
        S.xs.extend(xs)
        S.ys.extend(arr_disp.tolist())
        S.xs = S.xs[-args.window:]  # 截窗
        S.ys = S.ys[-args.window:]

        # 写入录制缓存（用于保存）
        S.rec_t.extend(xs)
        S.rec_raw.extend(arr_raw.tolist())
        if arr_scaled is not None:
            S.rec_scaled.extend(arr_scaled.tolist())
        else:
            S.rec_scaled.extend([None]*len(arr_raw))

        # 绘图
        x = np.asarray(S.xs, dtype=float)
        y = np.asarray(S.ys, dtype=float)
        if args.smooth and len(y) > 3:
            y = ema_series(y, alpha=0.25)
        line.set_data(x, y)

        # 自适应范围
        ymin, ymax = float(np.min(y)), float(np.max(y))
        if ymin == ymax:
            ymin -= 1; ymax += 1
        margin = (ymax - ymin) * 0.12 + 1
        ax.set_xlim(x[0] if len(x) > 1 else 0, x[-1] + (0.05*(x[-1] - (x[0] if len(x)>1 else 0) + 1)))
        ax.set_ylim(ymin - margin, ymax + margin)

        text_stats.set_text(f"Frames OK={reader.ok}  BAD={reader.bad}  Refresh≈{args.interval_ms}ms")
        return line, text_stats, text_current

    ani = FuncAnimation(plt.gcf(), update, interval=args.interval_ms, blit=False, cache_frame_data=False)

    try:
        plt.legend(loc="upper right")
        plt.show()
    finally:
        reader.stop(); reader.join(timeout=1.0)
        print("[MAIN] 退出。")

if __name__ == "__main__":
    main()
