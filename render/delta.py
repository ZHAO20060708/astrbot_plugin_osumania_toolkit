import numpy as np
from matplotlib.figure import Figure

from ..parser.osr_file_parser import osr_file
from ..parser.osu_file_parser import osu_file
from .utils import match_for_visualization, safe_plot, save_plot


@safe_plot
def plot_delta(osr_obj: osr_file, osu_obj: osu_file, output_dir: str):
    """
    绘制 delta_t 分布直方图（按列着色）
    osr_obj: osr_file 实例（已 process）
    osu_obj: osu_file 实例（已 process）
    output_dir: 输出目录
    """
    delta_list, _matched_pairs = match_for_visualization(osu_obj, osr_obj)

    if not delta_list:
        raise ValueError("无匹配的 delta_t，无法绘图")

    # 按列分组
    delta_by_col = {}
    for col, d in delta_list:
        delta_by_col.setdefault(col, []).append(d)

    # 获取 delta_list 的范围
    all_deltas = [d for _, d in delta_list]
    min_delta = min(all_deltas)
    max_delta = max(all_deltas)
    # 添加 5% 的边距
    margin = (max_delta - min_delta) * 0.05
    bin_min = min_delta - margin
    bin_max = max_delta + margin

    fig = Figure(figsize=(12, 6))
    ax = fig.subplots()
    bins = np.linspace(bin_min, bin_max, 75)
    for col, deltas in delta_by_col.items():
        ax.hist(deltas, bins=bins, alpha=0.5, label=f'Col {col+1}', histtype='stepfilled')
    ax.set_xlabel('Delta Time (ms)')
    ax.set_ylabel('Count')
    ax.set_title(f'Delta Time Distribution - {osr_obj.player_name}')
    ax.legend()
    ax.grid(alpha=0.3)

    return save_plot(fig, output_dir, "delta")
