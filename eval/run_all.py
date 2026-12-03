"""一键跑完离线评估（检索 / 面试行为 / 成本；判卷稳定性可选）。

用法：
    uv run python -m eval.run_all               # 快速组，约 1-2 分钟（检索要调 embedding）
    uv run python -m eval.run_all --with-judge  # 追加判卷稳定性（约 4-6 分钟、几十次模型调用）

每次运行都会覆盖 `eval/results/*.json|md`，产物可以直接贴进 README / 简历附件。
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import time

STEPS = [
    ("检索消融", ["-m", "eval.run_retrieval"]),
    ("面试行为指标", ["-m", "eval.run_interview_metrics"]),
    ("成本/延迟报表", ["-m", "eval.run_cost_report", "--days", "7"]),
]

JUDGE_STEP = ("判卷稳定性", ["-m", "eval.run_judge_stability", "--repeats", "3", "--sample", "24"])


def _run(name: str, args: list[str]) -> bool:
    print(f"\n===== {name} =====", flush=True)
    started = time.perf_counter()
    completed = subprocess.run([sys.executable, *args], check=False)
    elapsed = time.perf_counter() - started
    status = "OK" if completed.returncode == 0 else f"FAILED({completed.returncode})"
    print(f"===== {name}: {status} {elapsed:.1f}s =====", flush=True)
    return completed.returncode == 0


def main() -> None:
    parser = argparse.ArgumentParser(description="运行全部离线评估")
    parser.add_argument("--with-judge", action="store_true", help="追加判卷稳定性（会调用真实模型）")
    args = parser.parse_args()

    steps = list(STEPS) + ([JUDGE_STEP] if args.with_judge else [])
    failed = [name for name, cmd in steps if not _run(name, cmd)]
    if failed:
        print(f"\n以下步骤失败：{', '.join(failed)}")
        raise SystemExit(1)
    print("\n全部评估完成，产物在 eval/results/")


if __name__ == "__main__":
    main()
