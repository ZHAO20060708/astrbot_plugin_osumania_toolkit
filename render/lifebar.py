from matplotlib.figure import Figure

from ..parser.osr_file_parser import osr_file
from .utils import safe_plot, save_plot


@safe_plot
def plot_life(osr_obj: osr_file, output_dir: str) -> str:
    """
    绘制玩家血量随时间变化图
    osr_obj: osr_file 实例（已 process）
    output_dir: 输出目录
    返回:
        生成的图片路径
    """
    life_str = osr_obj.life_bar_graph
    if not life_str:
        raise ValueError("无血条数据")

    # 解析 "time|life,time|life,..."
    points = []
    for segment in life_str.split(','):
        if not segment:
            continue
        parts = segment.split('|')
        if len(parts) != 2:
            continue
        try:
            t = int(parts[0])
            life = float(parts[1]) * 100
            points.append((t, life))
        except ValueError:
            continue

    if not points:
        raise ValueError("血条数据解析失败")

    times, lives = zip(*points)

    fig = Figure(figsize=(12, 4))
    ax = fig.subplots()
    ax.plot(times, lives, color='green', linewidth=1.5)
    ax.fill_between(times, 0, lives, alpha=0.2, color='green')
    ax.set_xlabel('Time (ms)')
    ax.set_ylabel('Health (%)')
    ax.set_title(f'HP Bar - {osr_obj.player_name}')
    ax.grid(alpha=0.3)
    ax.set_ylim(0, 100)

    return save_plot(fig, output_dir, "life")
