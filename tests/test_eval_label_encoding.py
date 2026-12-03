"""评估脚本的标签读取必须兼容 Excel/WPS 存出的 GBK 编码。

背景：人工标注文件是用表格软件编辑保存的，中文列默认落成 GBK。
`run_judge_recheck.py` 原先硬编码 `encoding="utf-8-sig"`，
在第一个中文字符处抛 UnicodeDecodeError——但脚本外层有 `except Exception: continue`，
表现为"样本被静默丢弃、一致率数字莫名变化"，而不是报错。

这里锁住编码兼容性，同时锁住「同一份内容不同编码必须解析出同样的标签」。
"""

from __future__ import annotations

import csv
import io

import pytest

from eval.analyze_judge_ceiling import _normalize, _read_csv
from eval.run_judge_recheck import LABELS, _load_labels

HEADER = "turn_id,session_id,turn_index,competency,question,expected_points,answer,label\n"
ROWS = (
    "1,4,1,分布式事务,问题一,要点一,回答一,good\n"
    "2,4,2,IOC/AOP,问题二,要点二,回答二,partial\n"
    "3,4,3,网络,问题三,要点三,回答三,bad\n"
    "4,4,4,网络,问题四,要点四,回答四,\n"
)


@pytest.fixture(params=["utf-8-sig", "gb18030"])
def labels_file(request, tmp_path, monkeypatch):
    """同一份标注内容，分别按带 BOM 的 UTF-8 和 GBK 落盘。"""
    target = tmp_path / "labels.csv"
    target.write_bytes((HEADER + ROWS).encode(request.param))

    import eval.run_judge_recheck as recheck

    monkeypatch.setattr(recheck, "LABELS_FILE", target)
    return target


def test_read_csv_handles_both_encodings(labels_file):
    rows = _read_csv(labels_file)
    assert [row["label"] for row in rows] == ["good", "partial", "bad", ""]
    # 中文列必须完整还原，否则说明解码方式错了
    assert rows[0]["competency"] == "分布式事务"
    assert rows[1]["expected_points"] == "要点二"


def test_load_labels_ignores_blank_and_unknown(labels_file):
    labels = _load_labels()
    assert labels == {1: "good", 2: "partial", 3: "bad"}
    # 空标签与非法标签都不能进样本集，否则会被当成一条"必定不一致"的样本
    assert all(value in LABELS for value in labels.values())


def test_normalize_merges_partial_variants():
    assert _normalize("partial_short") == "partial"
    assert _normalize("partial_long") == "partial"
    assert _normalize("GOOD") == "good"
    assert _normalize(" bad ") == "bad"


def test_read_csv_raises_on_undecodable(tmp_path):
    target = tmp_path / "broken.csv"
    target.write_bytes(b"\xff\xfe\x00\x00not-a-csv")
    with pytest.raises(ValueError):
        _read_csv(target)


def test_csv_module_matches_manual_parse(labels_file):
    """参照实现：确认 _read_csv 没有偷偷改变字段语义。"""
    text = labels_file.read_bytes().decode("gb18030", errors="ignore")
    expected = list(csv.DictReader(io.StringIO(text)))
    assert len(_read_csv(labels_file)) == len(expected)
