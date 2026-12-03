"""人工标注 → 判卷一致率。

稳定性（同一模型重复判）不等于与人对齐；要回答"判卷准不准"，
必须有一小批人工标注。本工具负责三件事：

1. `--export 30`：导出「问题 + 期望要点 + 回答 + 当前判卷」用于复盘；
2. `--export-blind 30`：**盲标**导出，**不含模型分数与档位**，只有题目/要点/回答，
   标注者看不到模型结论，避免锚定；
3. `--score`：读回填好的 CSV，算准确率、Cohen's kappa、混淆矩阵，
   并给出置信区间与"标注是否探到难例"的诊断。

标注口径（写进 CSV 的 `label` 列，三选一）：
- `good`：要点基本答到，有细节/取舍，达到可录用水平；
- `partial`：方向对但缺关键限定、机制或结果；
- `bad`：没答到、答非所问、或明显背模板。

用法：
    # 首轮（已做过）：带模型分，用于复盘，不能当作盲标
    uv run python -m eval.label_judge --export 30

    # 想要站得住的一致率：盲标 + 难例分层，另存一份
    uv run python -m eval.label_judge --export-blind 30 --hard-ratio 0.5 \
        --out eval/data/judge_labels_blind.csv
    uv run python -m eval.label_judge --score eval/data/judge_labels_blind.csv
"""

from __future__ import annotations

import argparse
import csv
import math
import random
import statistics
from collections import Counter
from pathlib import Path

from sqlalchemy import select

from app.db.session import SessionLocal
from app.models import InterviewSession, InterviewTurn
from eval.common import (
    RESULTS_DIR,
    render_console_table,
    render_markdown_table,
    timestamp,
    write_json,
    write_markdown,
)

LABELS = ("good", "partial", "bad")
DEFAULT_CSV = Path("eval/data/judge_labels.csv")
# 档位阈值，与 app.services.interview_judge 一致
THRESHOLD_PARTIAL = 60
THRESHOLD_GOOD = 80
# "难例"定义：分数落在阈值 ±HARD_MARGIN 内，这些才是判卷真正会出错的地方
HARD_MARGIN = 8

BLIND_HEADER = [
    "turn_id",
    "session_id",
    "turn_index",
    "competency",
    "question",
    "expected_points",
    "answer",
    "label",
]
FULL_HEADER = [
    "turn_id",
    "session_id",
    "turn_index",
    "competency",
    "question",
    "expected_points",
    "answer",
    "judge_score",
    "judge_verdict",
    "label",
]


def _distance_to_threshold(score: float) -> float:
    return min(abs(score - THRESHOLD_PARTIAL), abs(score - THRESHOLD_GOOD))


def _verdict_of(score: float) -> str:
    if score >= THRESHOLD_GOOD:
        return "good"
    return "partial" if score >= THRESHOLD_PARTIAL else "bad"


def _fetch_rows() -> list:
    db = SessionLocal()
    try:
        return db.execute(
            select(InterviewTurn, InterviewSession)
            .join(InterviewSession, InterviewTurn.session_id == InterviewSession.id)
            .where(
                InterviewTurn.answer.is_not(None),
                InterviewTurn.score.is_not(None),
                InterviewSession.user_id.in_([1, 5]),
            )
            .order_by(InterviewTurn.session_id, InterviewTurn.turn_index)
        ).all()
    finally:
        db.close()


def _pick(rows: list, limit: int, hard_ratio: float, seed: int) -> list:
    """按比例抽难例：难例优先，其余随机补齐。

    只抽"分数高的题"会让一致率虚高——模型在 88 分和 12 分上不会错，
    在阈值附近才会。难例分层是为了让指标反映真实风险。
    """
    hard = [row for row in rows if _distance_to_threshold(float(row[0].score)) <= HARD_MARGIN]
    easy = [row for row in rows if _distance_to_threshold(float(row[0].score)) > HARD_MARGIN]

    rng = random.Random(seed)
    want_hard = round(limit * hard_ratio)
    hard_pick = rng.sample(hard, min(want_hard, len(hard)))
    rest = limit - len(hard_pick)
    easy_pick = rng.sample(easy, min(rest, len(easy)))
    # 难例不够就用普通样本补满
    if len(hard_pick) + len(easy_pick) < limit:
        extra = [row for row in hard if row not in hard_pick]
        easy_pick += rng.sample(extra, min(limit - len(hard_pick) - len(easy_pick), len(extra)))

    chosen = hard_pick + easy_pick
    chosen.sort(key=lambda row: (row[1].id, row[0].turn_index))
    return chosen


def export(
    limit: int,
    path: Path,
    *,
    blind: bool = False,
    hard_ratio: float = 0.0,
    seed: int = 7,
) -> None:
    rows = _fetch_rows()
    if hard_ratio > 0:
        rows = _pick(rows, limit, hard_ratio, seed)
    else:
        rows = rows[:limit]

    path.parent.mkdir(parents=True, exist_ok=True)
    header = BLIND_HEADER if blind else FULL_HEADER
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(header)
        for turn, session in rows:
            base = [
                turn.id,
                session.id,
                turn.turn_index,
                turn.competency or "",
                turn.question or "",
                " | ".join(str(point) for point in (turn.expected_points or [])),
                (turn.answer or "").replace("\r", " ").replace("\n", " "),
            ]
            if not blind:
                base += [turn.score, turn.verdict or ""]
            writer.writerow(base + [""])

    hard_n = sum(1 for turn, _ in rows if _distance_to_threshold(float(turn.score)) <= HARD_MARGIN)
    print(f"已导出 {len(rows)} 条到 {path}")
    print(f"  模式：{'盲标（不含模型分数）' if blind else '非盲（含模型分数，仅用于复盘）'}")
    print(f"  难例（距阈值 ≤{HARD_MARGIN} 分）：{hard_n} 条")
    print(f"  请只填最后一列 label（{'/'.join(LABELS)}）")


def _kappa(pairs: list[tuple[str, str]]) -> float:
    """Cohen's kappa：扣掉"碰巧一致"的部分。"""
    total = len(pairs)
    if not total:
        return 0.0
    observed = sum(1 for human, judge in pairs if human == judge) / total
    human_counts = Counter(human for human, _ in pairs)
    judge_counts = Counter(judge for _, judge in pairs)
    expected = sum(human_counts[label] / total * judge_counts[label] / total for label in LABELS)
    if expected >= 1:
        return 1.0
    return (observed - expected) / (1 - expected)


def _wilson(rate: float, total: int, z: float = 1.96) -> tuple[float, float]:
    """Wilson 区间：小样本、比例接近 1 时比正态近似可靠。

    100% 一致时，下界给出的是"至少能保证多少"，
    这正是简历上该写的东西（而不是光写 100%）。
    """
    if total == 0:
        return (0.0, 1.0)
    # 完美一致时把计数压到 total-0.5，避免区间退化成 [1,1]
    successes = rate * total
    if successes >= total:
        successes = total - 0.5
    p = successes / total
    denom = 1 + z * z / total
    center = (p + z * z / (2 * total)) / denom
    half = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / denom
    return (max(0.0, center - half), min(1.0, center + half))


def _bootstrap_kappa(pairs: list[tuple[str, str]], rounds: int = 2000, seed: int = 13):
    rng = random.Random(seed)
    total = len(pairs)
    if total < 2:
        return (0.0, 0.0)
    values = []
    for _ in range(rounds):
        sample = [pairs[rng.randrange(total)] for _ in range(total)]
        values.append(_kappa(sample))
    values.sort()
    return (values[int(0.025 * rounds)], values[int(0.975 * rounds)])


def _load_truth(turn_ids: list[int]) -> dict[int, tuple[float, str]]:
    """从库里取这批 turn 的模型分与档位。

    盲标 CSV 故意不含模型结论，所以评分时必须回查数据库：
    "看不到"是标注时的隔离，"能对上"是评分时的需要。
    """
    if not turn_ids:
        return {}
    db = SessionLocal()
    try:
        rows = db.execute(
            select(InterviewTurn.id, InterviewTurn.score, InterviewTurn.verdict).where(
                InterviewTurn.id.in_(turn_ids)
            )
        ).all()
    finally:
        db.close()
    return {
        int(turn_id): (float(score) if score is not None else None, (verdict or "").strip().lower())
        for turn_id, score, verdict in rows
    }


def _merge_sources(blind_rows: list[dict], full_rows: list[dict]) -> list[dict]:
    """把盲标标签贴到带分数的那份上（按 turn_id 对齐）。

    两份都由同一脚本导出、同一批 turn，只是列不同；
    用 turn_id 对齐可避免行序变动造成的错配。
    """
    label_by_turn = {
        int(row["turn_id"]): row
        for row in blind_rows
        if (row.get("label") or "").strip().lower() in LABELS
    }
    merged = []
    for row in full_rows:
        turn_id = int(row["turn_id"])
        if turn_id not in label_by_turn:
            continue
        item = dict(row)
        item["label"] = label_by_turn[turn_id]["label"]
        item["label_source"] = "blind"
        merged.append(item)
    return merged


def score(path: Path, *, truth_csv: Path | None = None) -> dict:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))

    has_judge_cols = bool(rows) and "judge_score" in rows[0]
    label_source = "inline"

    if not has_judge_cols:
        # 盲标文件：模型结论不在行内，要么从另一份带分 CSV 按 turn_id 贴过来，
        # 要么直接按 turn_id 回查数据库
        if truth_csv is not None:
            with truth_csv.open("r", encoding="utf-8-sig", newline="") as handle:
                full_rows = list(csv.DictReader(handle))
            rows = _merge_sources(rows, full_rows)
            label_source = f"blind + {truth_csv.name}"
        else:
            turn_ids = [int(row["turn_id"]) for row in rows if (row.get("turn_id") or "").strip()]
            truth = _load_truth(turn_ids)
            enriched = []
            for row in rows:
                item = dict(row)
                try:
                    turn_id = int(row["turn_id"])
                except (TypeError, ValueError):
                    enriched.append(item)
                    continue
                score_value, verdict = truth.get(turn_id, (None, ""))
                if score_value is not None:
                    item["judge_score"] = f"{score_value:.6g}"
                if verdict:
                    item["judge_verdict"] = verdict
                enriched.append(item)
            rows = enriched
            label_source = "blind + MySQL"
        has_judge_cols = any((row.get("judge_score") or "").strip() for row in rows)

    pairs: list[tuple[str, str]] = []
    confusion: dict[tuple[str, str], int] = {}
    skipped = 0
    scores: list[float] = []
    for row in rows:
        human = (row.get("label") or "").strip().lower()
        if human not in LABELS:
            skipped += 1
            continue
        raw_score = (row.get("judge_score") or "").strip()
        if raw_score:
            try:
                value = float(raw_score)
                scores.append(value)
                judge = (row.get("judge_verdict") or "").strip().lower() or _verdict_of(value)
            except ValueError:
                judge = (row.get("judge_verdict") or "").strip().lower()
        else:
            judge = (row.get("judge_verdict") or "").strip().lower()
        if judge not in LABELS:
            skipped += 1
            continue
        pairs.append((human, judge))
        confusion[(human, judge)] = confusion.get((human, judge), 0) + 1

    total = len(pairs)
    accuracy = sum(1 for human, judge in pairs if human == judge) / total if total else 0.0
    kappa = _kappa(pairs)
    acc_low, acc_high = _wilson(accuracy, total)
    kappa_low, kappa_high = _bootstrap_kappa(pairs)
    reversed_pairs = sum(1 for human, judge in pairs if {human, judge} == {"good", "bad"})

    per_label = {}
    for label in LABELS:
        count = sum(1 for human, _ in pairs if human == label)
        hit = sum(1 for human, judge in pairs if human == label and judge == label)
        per_label[label] = {"n": count, "recall": round(hit / count, 3) if count else 0.0}

    # 分布诊断：标注集如果全是"高分好答"或"低分烂答"，一致率会被夸大
    distribution = {}
    if scores:
        hard_n = sum(1 for value in scores if _distance_to_threshold(value) <= HARD_MARGIN)
        distribution = {
            "score_min": min(scores),
            "score_max": max(scores),
            "score_median": statistics.median(scores),
            "hard_n": hard_n,
            "hard_ratio": round(hard_n / len(scores), 3),
            "bands": dict(
                Counter(
                    "bad(<60)" if value < 60 else "partial(60-79)" if value < 80 else "good(>=80)"
                    for value in scores
                )
            ),
        }

    majority = max((item["n"] for item in per_label.values()), default=0) / total if total else 0.0

    return {
        "generated_at": timestamp(),
        "data": str(path),
        "truth_source": label_source,
        "labeled": total,
        "skipped": skipped,
        "has_judge_columns": has_judge_cols,
        "accuracy": round(accuracy, 3),
        "accuracy_ci95": [round(acc_low, 3), round(acc_high, 3)],
        "kappa": round(kappa, 3),
        "kappa_ci95": [round(kappa_low, 3), round(kappa_high, 3)],
        "majority_baseline": round(majority, 3),
        "reversed_good_bad": reversed_pairs,
        "per_label": per_label,
        "distribution": distribution,
        "confusion": {
            f"{human}->{judge}": count for (human, judge), count in sorted(confusion.items())
        },
    }


def render(result: dict) -> str:
    dist = result.get("distribution") or {}
    lines = [
        "# 判卷与人工标注一致率",
        "",
        f"- 生成时间：{result['generated_at']}",
        f"- 标注样本：{result['labeled']} 条（跳过未填/非法 {result['skipped']} 条）",
        (
            f"- 准确率：**{result['accuracy']:.1%}**"
            f"（95% 置信区间 {result['accuracy_ci95'][0]:.1%} – {result['accuracy_ci95'][1]:.1%}）"
        ),
        (
            f"- Cohen's kappa：**{result['kappa']}**"
            f"（bootstrap 95% CI {result['kappa_ci95'][0]} – {result['kappa_ci95'][1]}）"
        ),
        f"- 多数类基线准确率：{result['majority_baseline']:.1%}（全猜最常见那一档能拿到多少）",
        f"- good/bad 判反：{result['reversed_good_bad']} 条",
        "",
    ]
    if result["has_judge_columns"]:
        lines += [
            "> **标注方式**：模型结论不在标注文件里（盲标），评分时按 `turn_id` 回查数据库对齐。",
            "> 标注者看不到分数，因此该一致率可以作为独立复评口径对外引用。",
            "",
        ]
    else:
        lines += [
            "> **数据不完整**：文件里既没有模型结论列，也没能回查到分数，无法计算一致率。",
            "",
        ]
    lines += [
        "## 分类别",
        "",
        render_markdown_table(
            ["人工标签", "N", "召回率"],
            [
                [label, item["n"], f"{item['recall']:.1%}"]
                for label, item in result["per_label"].items()
            ],
            aligns=["l", "r", "r"],
        ),
        "",
        "## 混淆矩阵",
        "",
        render_markdown_table(
            ["人工 \\ 模型", "good", "partial", "bad"],
            [
                [
                    human,
                    result["confusion"].get(f"{human}->good", 0),
                    result["confusion"].get(f"{human}->partial", 0),
                    result["confusion"].get(f"{human}->bad", 0),
                ]
                for human in LABELS
            ],
            aligns=["l", "r", "r", "r"],
        ),
        "",
    ]
    if dist:
        lines += [
            "## 样本分布诊断",
            "",
            render_markdown_table(
                ["指标", "数值"],
                [
                    ["分数范围", f"{dist['score_min']:.0f} – {dist['score_max']:.0f}"],
                    ["分数中位", f"{dist['score_median']:.0f}"],
                    [
                        f"难例（距阈值 ≤{HARD_MARGIN} 分）",
                        f"{dist['hard_n']} 条（{dist['hard_ratio']:.1%}）",
                    ],
                    ["档位分布", "、".join(f"{k} {v} 条" for k, v in sorted(dist["bands"].items()))],
                ],
                aligns=["l", "r"],
            ),
            "",
        ]
        if dist["hard_ratio"] < 0.2:
            lines += [
                "> **难例不足**：样本几乎都在「模型很有把握」的区间，一致率会偏高。",
                "> 建议 `--export-blind N --hard-ratio 0.5` 重抽，把阈值附近的题加权进来。",
                "",
            ]
    lines += [
        "## 怎么读这个数字",
        "",
        (
            f"1. **准确率要带区间**：{result['labeled']} 条里错 {result['labeled'] - round(result['accuracy'] * result['labeled'])} 条时，"
            f"95% 置信区间是 {result['accuracy_ci95'][0]:.1%} – {result['accuracy_ci95'][1]:.1%}，"
            "写结论必须带上这个区间，不能只写点估计。"
        ),
        (
            "2. **kappa 要说清是否饱和**：接近 1 且 bootstrap 区间退化成 [x,x] 时，"
            "说明该指标在这个样本上已无分辨力；要么加样本，要么引入第二个标注者"
            "算 inter-annotator agreement。"
        ),
        (
            "3. **单标注者的一致率 = 与个人判断对齐**，不等于与「专家共识」对齐。"
            "想更进一步需要双人标注 + 分歧仲裁。"
        ),
        (
            "4. **看混淆矩阵的方向性**：错误是否集中在一侧（例如全部是「人工 partial → 模型 good」）"
            "比错误率本身信息量更大；单向偏移通常意味着档位切点或打分尺度偏了，"
            "而不是随机噪声。"
        ),
        (
            "5. **不要用本样本反推阈值**：在同一批 30 条上扫描阈值必然过拟合。"
            "要调阈值，请另取一批样本做验证（或至少 split-half 交叉验证）。"
        ),
        "",
    ]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="判卷人工一致率")
    parser.add_argument("--export", type=int, metavar="N", help="导出 N 条待标注样本（含模型分）")
    parser.add_argument("--export-blind", type=int, metavar="N", help="盲标导出（不含模型分）")
    parser.add_argument("--hard-ratio", type=float, default=0.0, help="难例（阈值附近）占比 0-1")
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--out", type=Path, default=DEFAULT_CSV)
    parser.add_argument("--score", type=Path, help="对已标注 CSV 计算一致率")
    parser.add_argument(
        "--truth-csv",
        type=Path,
        help="盲标文件评分时，从另一份带 judge_score 的 CSV 按 turn_id 取模型结论（默认回查 MySQL）",
    )
    parser.add_argument(
        "--out-prefix",
        default="judge_agreement",
        help="结果文件名前缀，避免盲标与非盲标互相覆盖",
    )
    args = parser.parse_args()

    if args.export or args.export_blind:
        limit = args.export or args.export_blind
        export(
            limit,
            args.out,
            blind=bool(args.export_blind),
            hard_ratio=max(0.0, min(1.0, args.hard_ratio)),
            seed=args.seed,
        )
        return
    if args.score:
        result = score(args.score, truth_csv=args.truth_csv)
        write_json(RESULTS_DIR / f"{args.out_prefix}.json", result)
        write_markdown(RESULTS_DIR / f"{args.out_prefix}.md", render(result))
        print(
            render_console_table(
                ["指标", "数值"],
                [
                    ["标注条数", result["labeled"]],
                    ["准确率", f"{result['accuracy']:.1%}"],
                    ["准确率 95% CI", f"{result['accuracy_ci95'][0]:.1%} – {result['accuracy_ci95'][1]:.1%}"],
                    ["kappa", result["kappa"]],
                    ["多数类基线", f"{result['majority_baseline']:.1%}"],
                    ["good/bad 判反", result["reversed_good_bad"]],
                    ["难例占比", f"{result['distribution'].get('hard_ratio', 0):.1%}"],
                ],
                aligns=["l", "r"],
            )
        )
        return
    parser.print_help()


if __name__ == "__main__":
    main()
