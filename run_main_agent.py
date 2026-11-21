# -*- coding: utf-8 -*-
"""MainAgent → pred.jsonl 适配器

把 QuantInsight Pro 的 MainAgent（多智能体编排器）输出，规范化成 evaluate.py 需要的预测格式：

    输入（MainAgent.process_query 返回的 OrchestratorResult）
      - summary             -> answer
      - agent_results[].citations / citations -> citations（统一为 dict）
      - reasoning_chain     -> trace（把 "PLAN/EXECUTE/REFLECT/SYNTHESIZE" 映射为 step_type）
      - duration_ms         -> latency_ms

用法:
    # 用默认 LLM 配置（读 deploy/secrets.toml.local 的第一个可用 provider）跑全量
    python run_main_agent.py --items data/items_v0.jsonl --out runs/pred_mainagent.jsonl

    # 只跑前 20 条、只跑 T1/T7，并先看一条规范化结果
    python run_main_agent.py --items data/items_v0.jsonl --limit 20 --cats T1_point_value,T7_out_of_scope --dry-run

    # 断点续跑（默认行为：已存在的 id 自动跳过）
    python run_main_agent.py --items data/items_v0.jsonl --out runs/pred_mainagent.jsonl --resume

注意：适配器不替系统补造引用或日期。引用缺失、无数据日期，评测时就会体现为 CP/CR 偏低 ——
这正是论文要暴露的问题，不能在这里掩盖。
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import sys
import time
import tomllib
from datetime import datetime
from pathlib import Path

STEP_KEYWORDS = {
    "PLAN": "plan",
    "EXECUTE": "tool_call",
    "ADJUST": "tool_call",
    "REFLECT": "reflect",
    "SYNTHESIZE": "conclusion",
}
AGENT_RE = re.compile(r"\[\s*([a-z_]+)\s*\]")
DATE_RE = re.compile(r"日期\s*:\s*(\d{4}-\d{2}-\d{2})")
SOURCE_RE = re.compile(r"^\[(.+?)\]")


def _normalize_base_url(url: str) -> str:
    """LLM 客户端按完整端点 POST，缺 /chat/completions 时补齐。"""
    url = url.strip().rstrip("/")
    return url if url.endswith("/chat/completions") else url + "/chat/completions"


def _extract_token(text: str) -> str:
    """从密钥文件里取 token，兼容 sk-/ak_ 与 QC- 等前缀的长密钥。"""
    m = re.search(r"\bsk-[A-Za-z0-9_\-]{20,}", text)
    if m:
        return m.group(0)
    m = re.search(r"\bak_[A-Za-z0-9_\-]{20,}", text)
    if m:
        return m.group(0)
    m = re.search(r"\b[A-Za-z]{2}-[A-Za-z0-9\-]{30,}", text)
    return m.group(0) if m else ""


def load_llm_config(secrets_path: Path | None, config_path: Path | None,
                    provider: str | None = None) -> dict:
    """支持两种配置文件：

    1. 扁平配置：{"provider": "...", "api_key": "...", "model": "...", "base_url": "..."}
    2. 供应商集合：{"default": "sensenova", "providers": [{"name","token_file","base_url","model"}]}
       —— token_file 指向存放密钥的文本文件，密钥不落进 JSON。
    """
    if config_path:
        data = json.loads(Path(config_path).read_text(encoding="utf-8-sig"))
        if data.get("providers"):
            entries = data["providers"]
            pick = provider or data.get("default") or entries[0]["name"]
            for e in entries:
                if e["name"] != pick:
                    continue
                token = e.get("api_key")
                if not token:
                    raw = Path(e["token_file"]).read_text(encoding="utf-8-sig")
                    token = _extract_token(raw)
                return {
                    "provider": e["name"],
                    "api_key": token,
                    "model": e["model"],
                    "base_url": _normalize_base_url(e["base_url"]),
                }
            raise SystemExit(f"配置里没有名为 {pick} 的供应商，可选：{[e['name'] for e in entries]}")
        data["base_url"] = _normalize_base_url(data.get("base_url", ""))
        return data

    if not secrets_path or not Path(secrets_path).exists():
        return {}

    data = tomllib.loads(Path(secrets_path).read_text(encoding="utf-8-sig"))
    defaults = {
        "QWEN": ("qwen3.6-plus", "https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1/chat/completions"),
        "SENSENOVA": ("sensenova-6.7-flash-lite", "https://token.sensenova.cn/v1/chat/completions"),
        "STEPFUN": ("step-3.7-flash", "https://api.stepfun.com/v1/chat/completions"),
        "DEEPSEEK": ("deepseek-chat", "https://api.deepseek.com/chat/completions"),
    }
    for provider, (model, base) in defaults.items():
        key = data.get(f"{provider}_API_KEY")
        if key:
            return {
                "provider": provider.lower(),
                "api_key": key,
                "model": data.get(f"{provider}_MODEL", model),
                "base_url": data.get(f"{provider}_BASE_URL", base),
            }
    return {}


def normalize_citation(raw) -> dict | None:
    """把子 Agent 的引用（dict 或字符串）统一成 evaluate.py 认的 dict。"""
    if isinstance(raw, dict):
        return {
            "source": str(raw.get("source", "")),
            "api_name": str(raw.get("api_name") or raw.get("api") or ""),
            "description": str(raw.get("description") or raw.get("desc") or ""),
            "date": str(raw.get("date", "")),
            "data_snippet": str(raw.get("data_snippet", "")),
            "confidence": raw.get("confidence", 1.0),
        }

    if not isinstance(raw, str):
        return None

    text = raw.strip()
    # 形如 "{'source': '东方财富', 'api': '...', 'desc': '...'}" 的 Python repr
    if text.startswith("{") and text.endswith("}"):
        try:
            obj = ast.literal_eval(text)
            if isinstance(obj, dict):
                return normalize_citation(obj)
        except (ValueError, SyntaxError):
            pass

    m = SOURCE_RE.match(text)
    source = m.group(1) if m else ""
    api = ""
    desc = ""
    for part in [p.strip() for p in text.split("|")]:
        if part.startswith("API:"):
            api = part[4:].strip()
        elif part.startswith("日期:"):
            pass
        elif not part.startswith("["):
            desc = part
    date_m = DATE_RE.search(text)
    return {
        "source": source,
        "api_name": api,
        "description": desc,
        "date": date_m.group(1) if date_m else "",
        "data_snippet": "",
    }


def normalize_trace(reasoning_chain: list, agent_results: list) -> list[dict]:
    """把编排器的字符串推理链映射成结构化 trace。"""
    trace = []
    for line in reasoning_chain or []:
        step_type = None
        for kw, mapped in STEP_KEYWORDS.items():
            if kw in line:
                step_type = mapped
                break
        if step_type is None:
            continue
        agent_m = AGENT_RE.search(line)
        trace.append({
            "step_type": step_type,
            "agent": agent_m.group(1) if agent_m else "MainAgent",
            "description": re.sub(r"[*`]", "", line).strip()[:200],
        })

    if not trace:
        # 编排器没给推理链时，用子 Agent 执行结果兜底（仍然不算完整 trace）
        for r in agent_results or []:
            if isinstance(r, dict):
                trace.append({
                    "step_type": "tool_call",
                    "agent": str(r.get("agent_name", "agent")),
                    "description": f"success={r.get('success')}",
                })
    return trace


def to_prediction(item_id: str, result, wall_ms: float) -> dict:
    """OrchestratorResult -> pred.jsonl 一行。"""
    if result is None:
        return {
            "id": item_id, "answer": "", "citations": [], "trace": [],
            "latency_ms": wall_ms, "_error": "process_query 返回 None",
        }

    d = result.to_dict() if hasattr(result, "to_dict") else dict(result)
    agent_results = d.get("agent_results") or []

    citations = []
    for r in agent_results:
        if isinstance(r, dict):
            for c in r.get("citations") or []:
                nc = normalize_citation(c)
                if nc:
                    citations.append(nc)
    for c in d.get("citations") or []:
        nc = normalize_citation(c)
        if nc:
            citations.append(nc)

    # 去重（同一来源同一接口只留一条）
    seen, uniq = set(), []
    for c in citations:
        key = (c["source"], c["api_name"], c["date"], c["description"])
        if key not in seen:
            seen.add(key)
            uniq.append(c)

    answer = (d.get("summary") or "").strip()
    if not answer:
        answer = (d.get("recommendation") or "").strip()

    return {
        "id": item_id,
        "answer": answer,
        "citations": uniq,
        "trace": normalize_trace(d.get("reasoning_chain") or [], agent_results),
        "latency_ms": wall_ms,
        "_meta": {
            "title": d.get("title", ""),
            "reflection_count": d.get("reflection_count", 0),
            "agent_names": [
                r.get("agent_name") for r in agent_results if isinstance(r, dict)
            ],
            "agent_errors": [
                {"agent": r.get("agent_name"), "error": r.get("error")}
                for r in agent_results
                if isinstance(r, dict) and r.get("error")
            ],
        },
    }


def build_agent(app_dir: Path, llm_config: dict, qi_db_path: Path | None, use_cache: bool,
                time_context: str = ""):
    sys.path.insert(0, str(app_dir))
    from ai.agent_orchestrator import MainAgent  # noqa: WPS433

    cache = None
    if use_cache:
        try:
            from data_cache import DataCacheManager
            from eastmoney_source import EastMoneyChoiceSource
            cache = DataCacheManager(EastMoneyChoiceSource())
            print("[init] DataCacheManager 就绪")
        except Exception as e:
            print(f"[init] 缓存不可用，降级为无缓存模式: {type(e).__name__}: {e}")

    qi_db = None
    if qi_db_path and qi_db_path.exists():
        try:
            from features.sqlite_data_layer import QIDataDB
            qi_db = QIDataDB(str(qi_db_path))
            print(f"[init] QIDataDB 就绪: {qi_db_path}")
        except Exception as e:
            print(f"[init] QIDataDB 不可用: {type(e).__name__}: {e}")

    agent = MainAgent(cache_manager=cache, llm_config=llm_config, qi_db=qi_db,
                      time_context=time_context)
    print(f"[init] MainAgent 就绪，LLM provider={llm_config.get('provider') or '无（走规则/模板路径)'}"
          + ("，时间接地=开" if time_context else ""))
    return agent


RETRY_HINTS = ("429", "限流", "rate_limit", "quota", "超时", "timeout", "余额")


def build_time_context(args) -> str:
    """修复实验：构造时间接地文本（当前日期 + 数据截止日），关闭时返回空串。"""
    if not getattr(args, "time_grounding", False):
        return ""
    import sqlite3

    today = datetime.now().strftime("%Y-%m-%d")
    cutoff = None
    if args.qi_db and Path(args.qi_db).exists():
        try:
            con = sqlite3.connect(args.qi_db)
            cutoff = con.execute(
                "SELECT MAX(date) FROM stock_history WHERE close IS NOT NULL"
            ).fetchone()[0]
            con.close()
        except Exception as e:
            print(f"[warn] 读取数据截止日失败: {e}")
    cutoff = cutoff or "未知"
    print(f"[fix] 时间接地已启用: today={today}, data_cutoff={cutoff}")
    return (
        f"【时间基准】今天是 {today}。本地行情库数据截止 {cutoff}："
        f"{cutoff} 及之前的交易日均为历史数据，不是未来时间；"
        f"问题涉及的个股行情请直接查询落库数据并给出具体数值。"
    )


def needs_retry(pred: dict) -> bool:
    """子 Agent 吞掉限流错误时，从 _meta.agent_errors 里识别出来。"""
    errs = " ".join(str(e.get("error", "")) for e in pred.get("_meta", {}).get("agent_errors", []))
    return any(h in errs.lower() or h in errs for h in RETRY_HINTS)


def main():
    here = Path(__file__).resolve().parent
    default_app = here.parent.parent / "quantinsight-deploy" / "streamlit_app"

    ap = argparse.ArgumentParser()
    ap.add_argument("--items", default="data/items_v0.jsonl")
    ap.add_argument("--out", default="runs/pred_mainagent.jsonl")
    ap.add_argument("--app-dir", default=str(default_app))
    ap.add_argument("--secrets", default=str(default_app.parent / "deploy" / "secrets.toml.local"))
    ap.add_argument("--llm-config", default=None, help="JSON 文件（扁平配置或供应商集合），优先级高于 --secrets")
    ap.add_argument("--provider", default=None, help="供应商集合里的 name，如 sensenova / chipcloud / unisound")
    ap.add_argument("--model", default=None, help="覆盖供应商配置里的 model")
    ap.add_argument("--list-providers", action="store_true", help="只列出配置文件里的供应商，不跑评测")
    ap.add_argument("--qi-db", default=str(default_app / "data" / "qi_data.db"))
    ap.add_argument("--no-cache", action="store_true", help="不初始化在线行情缓存")
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 条")
    ap.add_argument("--offset", type=int, default=0)
    ap.add_argument("--cats", default="", help="逗号分隔的类别，如 T1_point_value,T7_out_of_scope")
    ap.add_argument("--resume", action="store_true", help="跳过输出文件里已有的 id")
    ap.add_argument("--sleep", type=float, default=0.0, help="每条之间的间隔秒数（避开 TPM 限流）")
    ap.add_argument("--retries", type=int, default=0, help="遇到限流/超时类错误时整条重试次数")
    ap.add_argument("--time-grounding", action="store_true",
                    help="修复实验开关：向编排器注入当前日期 + 数据截止日")
    ap.add_argument("--dry-run", action="store_true", help="只跑第一条并打印，不写文件")
    args = ap.parse_args()

    items = [json.loads(l) for l in Path(args.items).read_text(encoding="utf-8").splitlines() if l.strip()]
    if args.cats:
        keep = {c.strip() for c in args.cats.split(",") if c.strip()}
        items = [i for i in items if i["category"] in keep]
    items = items[args.offset:]
    if args.limit:
        items = items[: args.limit]

    out_path = Path(args.out)
    done_ids = set()
    if args.resume and out_path.exists():
        done_ids = {
            json.loads(l)["id"]
            for l in out_path.read_text(encoding="utf-8").splitlines() if l.strip()
        }
        print(f"[resume] 已有 {len(done_ids)} 条，跳过")

    llm_config = load_llm_config(Path(args.secrets) if args.secrets else None,
                                 Path(args.llm_config) if args.llm_config else None,
                                 args.provider)
    if args.model:
        llm_config["model"] = args.model
    if args.list_providers:
        src = Path(args.llm_config) if args.llm_config else None
        if src and src.exists():
            for e in json.loads(src.read_text(encoding="utf-8-sig")).get("providers", []):
                print(f"  {e['name']:<12} {e.get('label', ''):<20} {e['model']:<24} {e.get('status', '')}")
        print(f"当前选择: {llm_config.get('provider') or '无'} / {llm_config.get('model') or '-'}")
        return
    agent = build_agent(Path(args.app_dir), llm_config,
                        Path(args.qi_db) if args.qi_db else None, not args.no_cache,
                        time_context=build_time_context(args))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    f = None if args.dry_run else out_path.open("a", encoding="utf-8")

    ok, failed, started = 0, 0, datetime.now()
    try:
        for n, item in enumerate(items, 1):
            if item["id"] in done_ids:
                continue
            t0 = time.time()
            pred = None
            for attempt in range(args.retries + 1):
                try:
                    result = agent.process_query(item["question"], [])
                    pred = to_prediction(item["id"], result, (time.time() - t0) * 1000)
                    pred.setdefault("_meta", {})["time_grounding"] = bool(args.time_grounding)
                    if attempt < args.retries and needs_retry(pred):
                        time.sleep(max(8.0, args.sleep))
                        continue
                    ok += 1
                    break
                except Exception as e:
                    pred = {
                        "id": item["id"], "answer": "", "citations": [], "trace": [],
                        "latency_ms": (time.time() - t0) * 1000,
                        "_error": f"{type(e).__name__}: {e}",
                    }
                    if attempt < args.retries:
                        time.sleep(max(8.0, args.sleep))
                        continue
                    failed += 1
            if args.sleep:
                time.sleep(args.sleep)
            if args.dry_run:
                print(json.dumps(pred, ensure_ascii=False, indent=2))
                break
            f.write(json.dumps(pred, ensure_ascii=False) + "\n")
            f.flush()
            if n % 10 == 0 or n == len(items):
                print(f"[{n}/{len(items)}] ok={ok} failed={failed} "
                      f"elapsed={(datetime.now() - started).seconds}s")
    finally:
        if f:
            f.close()

    if not args.dry_run:
        print(f"完成：成功 {ok}，失败 {failed} -> {out_path}")
        print(f"下一步：python evaluate.py --items {args.items} --pred {out_path}")


if __name__ == "__main__":
    main()
