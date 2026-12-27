"""Read-only mania chart evidence, using the vendored /ma Chromium pipeline.

Only NM/DT/HT are supported. Chart estimates never establish player ability.
The async entry point runs expensive parsing/WASM in a killable process group.
"""
from __future__ import annotations

import asyncio
import copy
import json
import math
import os
import re
import signal
import sys
import tempfile
import time
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA = "mania.chart.v1"
ANALYSER_VERSION = "3.1.0"
ETTERNA_VERSION = "0.72.3"
SCORE_GOAL = 0.93
TIMEOUT_SECONDS = 75
CACHE_TTL_SECONDS = 600
CACHE_SIZE = 32
MAX_INFLIGHT = 4
PLUGIN_ROOT = Path(__file__).resolve().parent
_SKILLS = ("Overall", "Stream", "Jumpstream", "Handstream", "Stamina", "JackSpeed", "Chordjack", "Technical")


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if math.isfinite(value) else None


def _text(value: Any, limit: int = 240) -> str:
    return str(value or "")[:limit]


def _normalize_request(bid: int, mods: str) -> tuple[int, str, float]:
    if isinstance(bid, bool) or not isinstance(bid, int) or not 0 < bid <= 2**31 - 1:
        raise ValueError("BID 必须是正整数")
    if not isinstance(mods, str):
        raise ValueError("Mods 必须是字符串")
    normalized = mods.strip().upper().removeprefix("+") or "NM"
    if normalized not in {"NM", "DT", "HT"}:
        raise NotImplementedError("谱面证据当前支持 NM、DT、HT。其他 Mods 和自定义倍率未分析，不能套用 NM 结果。")
    return bid, normalized, {"NM": 1.0, "DT": 1.5, "HT": .75}[normalized]


def _error_result(status: str, message: str, bid: Any = None, mods: Any = "") -> dict:
    return {"schema": SCHEMA, "status": status, "message": message,
            "chart": {"bid": bid if isinstance(bid, int) and not isinstance(bid, bool) else None,
                      "mods": mods if isinstance(mods, str) else None},
            "limitations": ["未获得有效谱面证据，不能据此推断键型、难度或玩家能力。"], "cached": False}


def _normalize_pipeline(raw: dict, bid: int, mods: str, rate: float, fetched_at: str) -> dict:
    """Keep original units and actual calculator version, never fill missing values with 0."""
    pipeline = raw.get("pipeline") or {}
    parsed = pipeline.get("parsedSummary") or {}
    metadata = parsed.get("metadata") or {}
    source_bid = str(metadata.get("BeatmapID", "")).strip()
    if source_bid and source_bid != str(bid):
        raise ValueError("下载谱面的 BeatmapID 与请求不一致")
    keys = _number(parsed.get("columnCount"))
    if keys is None or keys != int(keys) or not 1 <= keys <= 18:
        raise ValueError("谱面键数无效")
    facts = raw.get("facts") or {}
    count = _number(facts.get("note_count"))
    ln_count = _number(facts.get("ln_count"))
    duration = _number(facts.get("original_duration_seconds"))
    if count is None or count <= 0 or ln_count is None or not 0 <= ln_count <= count or duration is None or duration < 0:
        raise ValueError("谱面音符或时间数据无效")

    pattern_data = pipeline.get("patternReport")
    pattern_ok = isinstance(pattern_data, dict) and not pipeline.get("patternError")
    pattern = {
        "status": "ok" if pattern_ok else "unavailable",
        "basis": "original_chart_nm", "calculator": "LeoBlack 3.1.0",
        "rate": 1.0,
        "units": {"LNPercent": "ratio_0_to_1", "HBRowRatio": "ratio_0_to_1", "Duration": "milliseconds", "SVAmount": "milliseconds_detector_adjusted", "Clusters.BPM": "beats_per_minute", "Clusters.Amount": "milliseconds_detector_coverage"},
        "data": None, "error": _text(pipeline.get("patternError")) or None,
    }
    if pattern_ok:
        clusters = []
        for item in (pattern_data.get("Clusters") or [])[:12]:
            if not isinstance(item, dict):
                continue
            clusters.append({"Pattern": _text(item.get("Pattern"), 80),
                             "SpecificTypes": [[_text(x[0], 80), _number(x[1])]
                                               for x in (item.get("SpecificTypes") or [])[:8]
                                               if isinstance(x, (list, tuple)) and len(x) == 2],
                             "BPM": _number(item.get("BPM")), "Amount": _number(item.get("Amount")),
                             "RatingMultiplier": _number(item.get("RatingMultiplier")),
                             "Mixed": item.get("Mixed") if isinstance(item.get("Mixed"), bool) else None})
        pattern["data"] = {"Category": _text(pattern_data.get("Category"), 120),
                           "ModeTag": _text(pattern_data.get("ModeTag"), 40),
                           **{k: _number(pattern_data.get(k)) for k in ("LNPercent", "HBRowRatio", "Duration", "SVAmount")},
                           "Clusters": clusters}

    ett = pipeline.get("ettResult") or {}
    values = {k: _number((ett.get("values") or {}).get(k)) for k in _SKILLS}
    actual_version = _text(ett.get("etternaVersion"), 40) or None
    ett_ok = bool(actual_version) and all(v is not None and v >= 0 for v in values.values()) and not pipeline.get("ettError") and not ett.get("junkFile")
    difficulty = {"status": "ok" if ett_ok else "unavailable", "calculator": "MinaCalc", "engine": "wasm",
                  "version_requested": ETTERNA_VERSION, "version_actual": actual_version,
                  "version_fallback_reason": _text(ett.get("etternaVersionFallbackReason")) or None,
                  "rate": rate, "score_goal": SCORE_GOAL, "unit": "MSD", "values": values if ett_ok else None,
                  "error": _text(pipeline.get("ettError")) or (None if ett_ok else "计算器未返回可核实的完整原谱结果")}
    rework = pipeline.get("rework") or {}
    star = _number(rework.get("star"))
    estimator = {"status": "ok" if star is not None and star >= 0 else "unavailable",
                 "requested": "Mixed", "actual": _text(pipeline.get("actualEstimatorAlgorithm"), 80),
                 "star": star, "star_calculator": "Sunny", "numeric_difficulty": None,
                 "label": None, "kind": "community_estimate", "rate": rate,
                 "label_status": "unavailable",
                 "label_error": "Mixed 完整难度标签还需前端后处理，此接口只提供已计算的 Sunny 星级。"}
    limitations = ["MSD 和社区难度估算描述谱面，不能直接推出玩家段位、耐力、短板或预期准确率。",
                   "score_goal=0.93 是 MinaCalc 计算参数，不是 osu! 93% 准确率预测。",
                   "estimator.star 使用 Sunny 口径，不能当作 osu! 官方星级。",
                   "键型报告来自原速完整谱面。DT/HT 下其 BPM、Duration、Category 均保持 NM 口径。"]
    if actual_version and actual_version != ETTERNA_VERSION:
        limitations.append(f"MinaCalc 实际使用 {actual_version}，与请求版本 {ETTERNA_VERSION} 不同，比较时需统一版本。")
    return {"schema": SCHEMA, "status": "ok" if pattern_ok and ett_ok and estimator["status"] == "ok" else "partial",
            "chart": {"bid": bid, "url": f"https://osu.ppy.sh/b/{bid}", "title": _text(metadata.get("Title")),
                      "artist": _text(metadata.get("Artist")), "version": _text(metadata.get("Version")),
                      "creator": _text(metadata.get("Creator")), "keys": int(keys), "mods": mods, "rate": rate},
            "facts": {"note_count": int(count), "ln_count": int(ln_count), "ln_ratio": ln_count / count,
                      "original_duration_seconds": duration, "effective_duration_seconds": duration / rate,
                      "duration_basis": "first_note_start_to_last_note_end_including_breaks"},
            "pattern": pattern, "difficulty": difficulty, "estimator": estimator,
            "source": {"osu_url": f"https://osu.ppy.sh/osu/{bid}", "fetched_at": fetched_at, "analyser_version": ANALYSER_VERSION},
            "limitations": limitations, "cached": False}


def _process_identity(pid: int) -> str | None:
    try:
        # starttime distinguishes an owned child from a subsequently reused PID.
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]
    except (OSError, IndexError):
        return None


def _child_processes(pid: int) -> dict[int, str]:
    children: dict[int, str] = {}
    pending = [pid]
    while pending:
        parent = pending.pop()
        for path in Path(f"/proc/{parent}/task").glob("*/children"):
            try:
                ids = [int(value) for value in path.read_text().split()]
            except OSError:
                continue
            for child in ids:
                identity = _process_identity(child)
                if identity is not None and child not in children:
                    children[child] = identity
                    pending.append(child)
    return children


def _signal_children(children: dict[int, str], signum: int) -> None:
    for pid, identity in reversed(list(children.items())):
        if _process_identity(pid) != identity:
            continue
        try:
            os.kill(pid, signum)
        except ProcessLookupError:
            pass


async def _stop_process_group(proc: asyncio.subprocess.Process) -> None:
    # Playwright starts Chromium in a detached process group on Linux.
    # Capture the worker's descendants before terminating the worker/driver.
    children = _child_processes(proc.pid)
    _signal_children(children, signal.SIGTERM)
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        await asyncio.wait_for(proc.wait(), 2)
    except TimeoutError:
        pass
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    _signal_children(children, signal.SIGKILL)
    await proc.wait()


async def _run_worker(bid: int, mods: str) -> dict:
    env = dict(os.environ)
    env.update(OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", MKL_NUM_THREADS="1")
    # Toolkit bootstrap prepends private runtime packages to sys.path in-process.
    # Preserve that established runtime when starting the child interpreter.
    env["PYTHONPATH"] = os.pathsep.join(str(p) for p in sys.path if p)
    # Parent owns downloaded files so cancellation also removes them after kill.
    with tempfile.TemporaryDirectory(prefix="mania-evidence-") as directory:
        env["MANIA_EVIDENCE_WORKDIR"] = directory
        proc = await asyncio.create_subprocess_exec(
            sys.executable, str(Path(__file__).resolve()), "--worker", str(bid), mods,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            env=env, start_new_session=True,
        )
        try:
            out, err = await proc.communicate()
            if proc.returncode:
                # Raw browser paths/logs stay off the AI wire.
                raise RuntimeError("谱面计算进程失败，未生成可核实的分析结果")
            result = json.loads(out)
            if not isinstance(result, dict) or result.get("schema") != SCHEMA:
                raise RuntimeError("谱面计算返回格式无效")
            return result
        finally:
            await asyncio.shield(_stop_process_group(proc))


class _EvidenceService:
    def __init__(self) -> None:
        self.cache: OrderedDict[tuple[int, str], tuple[float, dict]] = OrderedDict()
        self.inflight: dict[tuple[int, str], asyncio.Task] = {}
        self.waiters: dict[tuple[int, str], int] = {}
        self.semaphore = asyncio.Semaphore(1)

    async def _calculate(self, bid: int, mods: str) -> dict:
        try:
            async with asyncio.timeout(TIMEOUT_SECONDS):
                async with self.semaphore:
                    result = await _run_worker(bid, mods)
        except TimeoutError:
            return _error_result("unavailable", "谱面分析超时，未获得完整计算结果。请稍后重试。", bid, mods)
        except asyncio.CancelledError:
            raise
        except Exception:
            return _error_result("unavailable", "谱面计算失败，未获得有效证据。", bid, mods)
        if result.get("status") in {"ok", "partial"}:
            self.cache[(bid, mods)] = (time.monotonic(), copy.deepcopy(result))
            self.cache.move_to_end((bid, mods))
            while len(self.cache) > CACHE_SIZE:
                self.cache.popitem(last=False)
        return result

    async def analyze(self, bid: int, mods: str) -> dict:
        key = (bid, mods)
        cached = self.cache.get(key)
        if cached and time.monotonic() - cached[0] < CACHE_TTL_SECONDS:
            self.cache.move_to_end(key)
            result = copy.deepcopy(cached[1])
            result.update(cached=True, cache_age_seconds=round(time.monotonic() - cached[0], 2))
            return result
        if key not in self.inflight:
            if len(self.inflight) >= MAX_INFLIGHT:
                return _error_result("unavailable", "谱面分析队列已满，请稍后重试。", bid, mods)
            self.inflight[key] = asyncio.create_task(self._calculate(bid, mods))
            self.waiters[key] = 0
        task = self.inflight[key]
        self.waiters[key] += 1
        try:
            return copy.deepcopy(await asyncio.shield(task))
        finally:
            self.waiters[key] -= 1
            if self.waiters[key] == 0:
                self.waiters.pop(key, None)
                self.inflight.pop(key, None)
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)

    async def close(self) -> None:
        tasks = list(self.inflight.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.cache.clear()


_service: _EvidenceService | None = None


async def analyze_mania_chart(bid: int, mods: str = "") -> dict:
    """Return chart evidence. Propagate cancellation and never emit approximate 7K data."""
    global _service
    try:
        bid, mods, _ = _normalize_request(bid, mods)
    except NotImplementedError as exc:
        return _error_result("unsupported", str(exc), bid, mods)
    except ValueError as exc:
        return _error_result("invalid_input", str(exc), bid, mods)
    if _service is None:
        _service = _EvidenceService()
    return await _service.analyze(bid, mods)


async def close_mania_evidence() -> None:
    """Call from the consumer plugin's terminate hook to release pending workers."""
    global _service
    if _service is not None:
        await _service.close()
        _service = None


def _worker(bid: int, mods: str) -> dict:
    """Single-use sync worker. Existing Playwright runtime owns all browser calls."""
    import importlib
    from contextlib import nullcontext, redirect_stdout

    sys.path.insert(0, str(PLUGIN_ROOT.parent))
    package = PLUGIN_ROOT.name
    runtime_module = importlib.import_module(f"{package}.astrbot_service.browser_runtime")
    downloader = importlib.import_module(f"{package}.astrbot_service.downloader")
    _, mods, rate = _normalize_request(bid, mods)

    class EvidenceRuntime(runtime_module.ChromiumRenderRuntime):
        def _render_page(self, request):
            page = self._context.new_page()
            page.set_default_timeout(60000)
            try:
                # No rendering bridge, covers or UI. Only same-origin vendored modules.
                base_url = f"http://127.0.0.1:{self._static_server.port}/"
                page.goto(base_url, wait_until="domcontentloaded")
                prefix = "osumania_map_analyser/ManiaMapAnalyser%20by%20Leo_Black/js/"
                return page.evaluate("""async ({text, rate, prefix}) => {
                    const {OsuFileParser} = await import('/' + prefix + 'parser/osuFileParser.js');
                    const parser = new OsuFileParser(text); parser.process();
                    const d = parser.getParsedData();
                    if (Number(d.gameMode) !== 3 || d.status !== 'OK') throw new Error('invalid mania chart');
                    if (!d.noteStarts.length || !d.noteStarts.every(Number.isFinite) || !d.noteEnds.every(Number.isFinite)) throw new Error('invalid note times');
                    let first = Infinity, last = -Infinity;
                    for (let i=0; i<d.noteStarts.length; i++) {
                        first = Math.min(first, d.noteStarts[i]);
                        last = Math.max(last, d.noteStarts[i], d.noteEnds[i]);
                    }
                    const facts = {note_count:d.noteStarts.length,
                        ln_count:d.noteTypes.filter(x => (x & 128) !== 0).length,
                        original_duration_seconds:(last-first)/1000};
                    const {runAnalysisPipeline} = await import('/' + prefix + 'pipeline/runAnalysisPipeline.js');
                    const pipeline = await runAnalysisPipeline({rawText:text, estimatorAlgorithm:'Mixed', parsed:parser,
                        options:{speedRate:rate, odFlag:null, cvtFlag:null, withGraph:false,
                            withPattern:true, withEtterna:true, withInterlude:false,
                            etternaVersion:'0.72.3', companellaEtternaVersion:'0.74.0',
                            forceSunnyWindow:false, enableAnalyzeLN:true, forceSunnyReferenceHo:false}});
                    return JSON.parse(JSON.stringify({pipeline, facts}));
                }""", {"text": request.payload["osuText"], "rate": rate, "prefix": prefix})
            finally:
                page.close()

    workdir = os.environ.get("MANIA_EVIDENCE_WORKDIR")
    temporary = nullcontext(workdir) if workdir else tempfile.TemporaryDirectory(prefix="mania-evidence-")
    with temporary as directory, redirect_stdout(sys.stderr):
        path = downloader.download_beatmap_file(str(bid), Path(directory))
        text = path.read_text(encoding="utf-8-sig")
        if not text.lstrip().startswith("osu file format"):
            return _error_result("unavailable", "下载内容不是有效的 .osu 文件", bid, mods)
        mode = re.search(r"(?mi)^\s*Mode\s*:\s*(\d+)\s*$", text)
        if mode is None or mode.group(1) != "3":
            return _error_result("unsupported", "该谱面不是原生 osu!mania，当前不分析转谱。", bid, mods)
        fetched_at = datetime.now(timezone.utc).isoformat()
        runtime = EvidenceRuntime(static_root=PLUGIN_ROOT)
        try:
            raw = runtime.render(runtime_module.RenderRequest(Path(directory) / "unused.png", {"osuText": text}, "evidence"))
            return _normalize_pipeline(raw, bid, mods, rate, fetched_at)
        finally:
            runtime.close()


if __name__ == "__main__":
    try:
        if len(sys.argv) != 4 or sys.argv[1] != "--worker":
            raise ValueError("worker arguments")
        result = _worker(int(sys.argv[2]), sys.argv[3])
    except Exception as exc:
        print(f"mania evidence worker failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        result = _error_result("unavailable", "谱面解析或计算失败，未获得有效证据。",
                               int(sys.argv[2]) if len(sys.argv) > 2 and sys.argv[2].isdigit() else None,
                               sys.argv[3] if len(sys.argv) > 3 else "")
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))
