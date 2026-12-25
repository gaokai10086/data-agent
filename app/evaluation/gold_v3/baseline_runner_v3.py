"""V3.0 综合业务金标候选问题的真实端到端 Baseline Runner 适配层。

最小化复用 `app/evaluation/gold_v2/baseline_runner.py`：
- 不修改 V2 runner 与 V2/V1 评测资产；
- 仅覆盖 V3 输入 CSV、V3 输出目录、V3 人工复核标记、V3 冒烟用例与报告标题/路径；
- 复用生产 ChatService / Orchestrator / Data-Agent Graph、并发/重试/断点续跑、
  环境与污染检查、结果采集逻辑。

用法（与 V2 runner 一致）：
    conda run -n data-agent python app/evaluation/gold_v3/baseline_runner_v3.py \
        --run-id baseline_v3_20261224_01 --concurrency 5
"""

from __future__ import annotations

import argparse
import asyncio
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.evaluation.gold_v2 import baseline_runner as v2  # noqa: E402

GOLD_V3_DIR = Path(__file__).resolve().parent
V3_CANDIDATE_CSV = GOLD_V3_DIR / "stage1_candidate_questions_v3.csv"
V3_RUNS_DIR = GOLD_V3_DIR / "baseline_runs"

# 业务口径/判分边界需人工审核、不自动判分的 V3 候选：
# - v3_006 全订单状态笔数 vs 已发布 order_count 仅已完成口径
# - v3_016 空结果（0 行）判分口径
# - v3_024 NULL 基期/月份窗口口径（沿用 V2 REVIEW_REQUIRED）
# - v3_028 Top3 并列规则（DENSE_RANK 可能多于 3 条）
# - v3_029 多轮继承的 Top3 集合与同比基期/并列规则
V3_BUSINESS_REVIEW_REQUIRED = {"v3_006", "v3_016", "v3_024", "v3_028", "v3_029"}
V3_SMOKE_CASE_IDS = ["v3_001", "v3_019", "v3_030"]

# 在调用 v2.async_main 前覆盖其模块级配置（不改磁盘上的 V2 文件）
v2.CANDIDATE_CSV = V3_CANDIDATE_CSV
v2.RUNS_DIR = V3_RUNS_DIR
v2.BUSINESS_REVIEW_REQUIRED = set(V3_BUSINESS_REVIEW_REQUIRED)
v2.SMOKE_CASE_IDS = list(V3_SMOKE_CASE_IDS)

_original_generate_report = v2.generate_report


def _v3_generate_report(records, cases, run_meta, run_dir):
    report = _original_generate_report(records, cases, run_meta, run_dir)
    report = (
        report.replace("V2.0", "V3.0")
        .replace("V2 数据未入库", "V3 数据未入库")
        .replace("app/evaluation/gold_v2/baseline_runs", "app/evaluation/gold_v3/baseline_runs")
        .replace("gold_v2/baseline_runs", "gold_v3/baseline_runs")
    )
    # V2 报告模板中硬编码的用例轮次与难度档位按 V3 实际数据重写
    single = sum(1 for c in cases if len(c.get("turns") or []) == 1)
    multi = len(cases) - single
    planned_calls = sum(len(c.get("turns") or []) for c in cases)
    report = report.replace(
        f"- 计划测试用例：{len(cases)} 条（18 条单轮 + 2 条双轮，正常共 22 次用户级工作流调用）",
        f"- 计划测试用例：{len(cases)} 条（{single} 条单轮 + {multi} 条双轮，正常共 {planned_calls} 次用户级工作流调用）",
    )
    report = re.sub(
        r"- 实际用户级工作流调用次数：\d+（正常目标 22 次 = 18 单轮 \+ 2 双轮×2）",
        f"- 实际用户级工作流调用次数：{sum((r.get('conversation_turn_count') or 0) for r in records if r.get('case_id') in {c['case_id'] for c in cases})}（正常目标 {planned_calls} 次 = {single} 单轮 + {multi} 双轮×2）",
        report,
    )
    ordered = [r for c in cases for r in records if r.get("case_id") == c["case_id"]]
    stats = dict(v2._group_stats(ordered, "difficulty"))
    section_lines = [
        "## 3. 不同难度测试问题的执行表现", "",
        "| 难度 | 用例数 | 已尝试 | EXECUTED | 执行成功率 | 平均耗时(ms) | 平均 Token |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for level in ("L1", "L2", "L3", "L4"):
        s = stats.get(level)
        if s:
            section_lines.append(
                f"| {level} | {s['total']} | {s['attempted']} | {s['executed']} | "
                f"{s['execution_rate_pct']}% | {s['avg_latency_ms']} | {s['avg_tokens']} |"
            )
    section_lines.append("")
    if "## 3. 不同难度测试问题的执行表现" in report and "## 4. 不同 SQL 能力类别的执行表现" in report:
        before, rest = report.split("## 3. 不同难度测试问题的执行表现", 1)
        _, after = rest.split("## 4. 不同 SQL 能力类别的执行表现", 1)
        report = before + "\n".join(section_lines) + "\n## 4. 不同 SQL 能力类别的执行表现" + after
    executed = sum(1 for r in ordered if r.get("execution_status") == "EXECUTED")
    attempted = len(ordered)
    level_text = "，".join(
        f"{lvl} {stats[lvl]['executed']}/{stats[lvl]['total']}"
        for lvl in ("L1", "L2", "L3", "L4") if lvl in stats
    )
    report = re.sub(
        r"- 总体技术执行成功 .*?\n",
        f"- 总体技术执行成功 {executed}/{attempted}（{v2._pct(executed, attempted)}%）；其中 {level_text}。\n",
        report,
        count=1,
    )
    return report


v2.generate_report = _v3_generate_report


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Data-Agent V3.0 真实端到端 Baseline Runner（复用 V2 runner）")
    parser.add_argument("--run-id", default=None, help="运行 ID；缺省使用时间戳")
    parser.add_argument("--concurrency", type=int, default=5, help="并发数，默认 5（冒烟阶段最多 3）")
    parser.add_argument("--cases", default=None, help="逗号分隔的用例编号，如 v3_001,v3_019,v3_030")
    parser.add_argument("--resume", action="store_true", help="断点续跑（跳过已完成用例并校验环境一致性）")
    parser.add_argument("--turn-timeout", type=float, default=300.0, help="单轮工作流超时秒数，默认 300")
    parser.add_argument("--max-infra-retries", type=int, default=2, help="基础设施异常时单轮最大额外重试次数")
    parser.add_argument("--skip-connectivity-check", action="store_true", help="跳过 LLM/Embedding 连通性探测（不计入用例统计）")
    parser.add_argument("--check-env-only", action="store_true", help="只执行环境检查并输出 JSON，不运行任何用例")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.concurrency < 1:
        print("--concurrency 必须 >= 1", file=sys.stderr)
        return 2
    return asyncio.run(v2.async_main(args))


if __name__ == "__main__":
    sys.exit(main())
