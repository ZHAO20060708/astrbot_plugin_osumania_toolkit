import json
import zipfile
import os
import re
import shutil

from pathlib import Path

from ..parser.osu_file_parser import osu_file
from ..parser.ruleset_file_parser import load_ruleset_json, validate_ruleset_data


_OSU_BEATMAPSET_URL_RE = re.compile(
    r"^https?://osu\.ppy\.sh/beatmapsets/\d+#(?P<mode>[A-Za-z0-9_]+)/(?P<bid>\d+)(?:[/?].*)?$",
    re.IGNORECASE,
)


def parse_bid_or_url(part: str) -> tuple[int | None, str | None]:
    """
    summary:
        解析 b<bid> 或 osu 谱面链接中的 bid。
    Args:
        part: 待解析文本。
    Returns:
        (bid, error_message)。若当前文本不适用则返回 (None, None)。
    """
    token = part.strip()

    # 支持 b<bid>
    if token.lower().startswith("b") and len(token) > 1:
        try:
            if not token[1:].isdecimal() or int(token[1:]) <= 0:
                raise ValueError
            return int(token[1:]), None
        except ValueError:
            return None, f"无效的谱面ID: {token[1:]}"

    # 支持 https://osu.ppy.sh/beatmapsets/<sid>#mania/<bid>
    m = _OSU_BEATMAPSET_URL_RE.fullmatch(token)
    if m:
        mode = m.group("mode").lower()
        if mode != "mania":
            return None, f"仅支持 mania 谱面链接，当前模式为 {mode}"
        return int(m.group("bid")), None

    # 其他谱面链接视为无效输入，避免静默回退。
    if token.lower().startswith("https://osu.ppy.sh/beatmapsets/") or token.lower().startswith("http://osu.ppy.sh/beatmapsets/"):
        return None, "谱面链接格式无效，请使用 https://osu.ppy.sh/beatmapsets/<sid>#mania/<bid>"

    return None, None

async def send_forward_text_messages(
    bot,
    event,
    texts,
    nickname: str = "Bot",
):
    """
    在 AstrBot 中，我们将这个逻辑改为简单的连续发送。
    """
    for item in texts:
        if hasattr(event, 'plain_result'):
             # 这是一个 AstrMessageEvent 兼容逻辑
             # 实际上在 main.py 中我们会处理这个
             pass
        else:
            # 原有的回退逻辑
            pass

_MAX_EXPANDED_BYTES = 256 * 1024 * 1024


def extract_chart_batch(
    zip_path: Path, extract_dir: Path, *, max_charts: int,
    max_bytes: int = _MAX_EXPANDED_BYTES,
) -> tuple[list[Path], int]:
    """Select in archive order and budget before writing. Retain the original total."""
    paths = []
    used = set()
    with zipfile.ZipFile(zip_path) as archive:
        charts = [
            info for info in archive.infolist()
            if not info.is_dir() and info.filename.lower().endswith((".osu", ".mc"))
        ]
        total = len(charts)
        if not total:
            raise ValueError("压缩包中没有找到 .osu 或 .mc 文件。")
        selected = charts[:max_charts] if max_charts > 0 else charts
        if sum(info.file_size for info in selected) > max_bytes:
            raise ValueError(f"谱面展开总大小超过 {max_bytes / 1024**2:g} MB 限制。")
        for info in selected:
            base = info.filename.replace("\\", "/").rsplit("/", 1)[-1]
            stem, suffix = os.path.splitext(base)
            name = base
            index = 0
            while name.casefold() in used or (extract_dir / name).exists():
                index += 1
                name = f"{stem}_{index}{suffix}"
            used.add(name.casefold())
            target = extract_dir / name
            with archive.open(info) as src, target.open("xb") as dst:
                shutil.copyfileobj(src, dst)
            paths.append(target)
    return paths, total


def extract_zip_file(zip_path: Path, extract_dir: Path) -> list[Path]:
    """Compatibility API for callers that need all charts and no count."""
    return extract_chart_batch(zip_path, extract_dir, max_charts=0)[0]


def parse_cmd(cmd_text: str):
    """Collect independent arguments first; apply each modifier exactly once."""
    mods = []
    errors = []
    speed = od = bid = None
    conversion = []
    for token in cmd_text.split():
        part = token.lower()
        if part.startswith("b") and "+" in part:
            base, _, suffix = part.partition("+")
            parsed, error = parse_bid_or_url(base)
            if error or parsed is None:
                errors.append(error or "无效的谱面 ID")
                continue
            if bid is not None:
                errors.append("请只指定一个谱面 ID。")
            bid = parsed
            part = "+" + suffix
        if part.startswith("+"):
            letters = part.upper().replace("+", "")
            if not letters:
                errors.append("请在 + 后填写模组。")
            for i in range(0, len(letters), 2):
                code = letters[i:i + 2]
                if code in {"NC", "DT", "HT", "DC", "HR", "EZ", "IN", "HO"}:
                    mods.append(code)
                else:
                    errors.append(f"不支持的模组：{code}")
        elif part.startswith(("x", "*", "×")):
            try:
                value = float(part[1:])
            except ValueError:
                errors.append("无效的倍速。")
                continue
            if speed is not None:
                errors.append("请只指定一个倍速。")
            if not 0.25 <= value <= 3:
                errors.append("倍速必须在 0.25 到 3.0 之间。")
            else:
                speed = value
        elif part.startswith("od"):
            try:
                value = float(part[2:])
            except ValueError:
                errors.append("无效的 OD。")
                continue
            if od is not None:
                errors.append("请只指定一个 OD。")
            if -15 <= value <= 15:
                od = value
            else:
                errors.append("OD 必须在 -15 到 15 之间。")
        else:
            parsed, error = parse_bid_or_url(token)
            if error:
                errors.append(error)
            if parsed is not None:
                if bid is not None:
                    errors.append("请只指定一个谱面 ID。")
                bid = parsed

    speed = speed if speed is not None else 1.0
    rate_mod = None
    for code in mods:
        if code in {"HR", "EZ"}:
            if od is not None:
                errors.append("OD 覆写、HR 和 EZ 只能选择一种。")
            od = code
        elif code in {"IN", "HO"}:
            if conversion:
                errors.append("IN 和 HO 只能选择一种。")
            conversion = [code]
        elif rate_mod is not None:
            errors.append("DT、NC、HT 和 DC 只能选择一种。")
        else:
            rate_mod = code
            speed *= 1.5 if code in {"DT", "NC"} else 0.75
    if not 0.25 <= speed <= 3:
        errors.append("应用模组后的倍速必须在 0.25 到 3.0 之间。")
    display = "+" + "+".join(mods) if mods else "NM"
    return round(speed, 3), od, conversion, bid, display, errors


def is_mc_file(file_path: str) -> bool:
    """
    检查文件是否为有效的 .mc 文件
    
    Args:
        file_path: 文件路径
        
    Returns:
        是否为有效的 .mc 文件
    """
    if not os.path.exists(file_path):
        return False
    
    try:
        with open(file_path, 'r', encoding='utf-8') as f:
            data = json.load(f)
        
        # 基本验证
        if 'meta' not in data:
            return False
        
        meta = data['meta']
        if 'mode' not in meta or meta['mode'] != 0:
            return False
        
        if 'mode_ext' not in meta or 'column' not in meta['mode_ext']:
            return False
        
        if 'time' not in data or not data['time']:
            return False
        
        if 'note' not in data:
            return False
        
        return True
    except:
        return False


def is_ruleset_file_valid(ruleset_path: str | Path) -> bool:
    """判断路径是否指向结构有效的 ruleset 文件。"""
    path = Path(ruleset_path)
    if not path.exists() or not path.is_file():
        return False

    if path.suffix.lower() != ".ruleset":
        return False

    try:
        data = load_ruleset_json(path)
        result = validate_ruleset_data(data)
        return result.is_valid
    except Exception:
        return False
    

def parse_osu_filename(file_path: str) -> dict | None:
    """
    <artist> - <title> (<mapper>) [<difficulty>].osu
    """
    import os
    
    # 提取文件名（去除路径）
    filename = os.path.basename(file_path)

    # 检查扩展名并去除
    if not filename.lower().endswith('.osu'):
        return None
    name_without_ext = filename[:-4]  # 去掉最后的 .osu

    # 提取难度名：位于最后一个 [ ... ] 中
    last_left_bracket = name_without_ext.rfind('[')
    last_right_bracket = name_without_ext.rfind(']')
    if last_left_bracket == -1 or last_right_bracket == -1 or last_left_bracket > last_right_bracket:
        return None  # 缺少有效的难度名括号
    difficulty = name_without_ext[last_left_bracket + 1:last_right_bracket]
    # 剩余部分（去掉难度名及其方括号，并去除可能多余的空格）
    remaining_after_diff = name_without_ext[:last_left_bracket].rstrip()

    # 提取谱师：位于最后一个 ( ... ) 中
    last_left_paren = remaining_after_diff.rfind('(')
    last_right_paren = remaining_after_diff.rfind(')')
    if last_left_paren == -1 or last_right_paren == -1 or last_left_paren > last_right_paren:
        return None  # 缺少有效的谱师括号
    mapper = remaining_after_diff[last_left_paren + 1:last_right_paren]
    # 剩余部分（去掉谱师及其括号）
    remaining_after_mapper = remaining_after_diff[:last_left_paren].rstrip()

    # 提取曲师和曲名：以 " - " 分隔，只分割一次
    if ' - ' not in remaining_after_mapper:
        return None
    artist, title = remaining_after_mapper.split(' - ', 1)
    artist = artist.strip()
    title = title.strip()
    
    return {
        'Artist': artist,
        'Title': title,
        'Creator': mapper,
        'Version': difficulty
    }
    
def resolve_meta_data(chart_file: Path, file_name: str):
    required_keys = {"Creator", "Artist", "Title", "Version"}

    # 优先从 osu 文件内部元信息读取，失败或字段不完整时回退到文件名解析。
    try:
        osu_obj = osu_file(chart_file)
        osu_obj.process()
        if isinstance(osu_obj.meta_data, dict) and required_keys.issubset(osu_obj.meta_data.keys()):
            return osu_obj.meta_data
    except Exception:
        pass

    return parse_osu_filename(file_name)