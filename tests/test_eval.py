"""抽取质量评估基线 (P2-#8)。

提供：
1. compute_prf(predicted, gold) —— 在 (subject, relation, object) 粒度上算
   precision / recall / F1，作为"调 prompt / 改 schema / 换模型"的客观基线。
2. 一份内联 gold 样本（人工标注的三元组），可作为扩充起点。
3. 不依赖网络的指标单测（始终可跑）。
4. 一个受 KGB_EVAL_LLM=1 控制的真实抽取样板测试——连本地模型跑完，
   打印 PRF 并断言 F1 不低于基线阈值（阈值需你按实际模型校准）。

用法：
- 跑指标单测：pytest tests/test_eval.py
- 跑真实基线：KGB_EVAL_LLM=1 python -m pytest tests/test_eval.py::test_extraction_eval -s
"""

import os
import json
import unittest
from collections import Counter

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def triple_key(t, normalize=True):
    subj = str(t.get("subject", "")).strip()
    rel = str(t.get("relation", "")).strip()
    obj = str(t.get("object", "")).strip()
    if normalize:
        subj = subj.lower()
        rel = rel.lower()
        obj = obj.lower()
    return (subj, rel, obj)


def compute_prf(predicted, gold, normalize=True):
    """在多重集（multiset）意义上匹配三元组，避免重复三元组被重复计数。

    返回 {"precision", "recall", "f1", "tp", "fp", "fn"}。
    """
    pred_counter = Counter(triple_key(t, normalize) for t in predicted)
    gold_counter = Counter(triple_key(t, normalize) for t in gold)

    tp = 0
    for key, gcount in gold_counter.items():
        tp += min(gcount, pred_counter.get(key, 0))

    fp = sum(pred_counter.values()) - tp
    fn = sum(gold_counter.values()) - tp
    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0
    return {"precision": precision, "recall": recall, "f1": f1, "tp": tp, "fp": fp, "fn": fn}


# ---- 内联 gold 样本（人工标注）----
# 说明：这里只放 1 段代表性文本 + 标注三元组作为模板。生产使用建议扩充到
# 20–50 个有代表性的 chunk（覆盖不同实体类型 / 关系类型 / 中英文混合），
# 存到 data/triples/gold_sample.json 再由本模块加载。
GOLD_SAMPLE_TEXT = (
    "苹果公司由史蒂夫·乔布斯、史蒂夫·沃兹尼亚克和罗纳德·韦恩于 1976 年创立，"
    "总部位于美国加利福尼亚州库比蒂诺。iPhone 是苹果公司旗下的旗舰产品。"
)

GOLD_SAMPLE_TRIPLES = [
    {"subject": "苹果公司", "relation": "FOUNDED_BY", "object": "史蒂夫·乔布斯"},
    {"subject": "苹果公司", "relation": "FOUNDED_BY", "object": "史蒂夫·沃兹尼亚克"},
    {"subject": "苹果公司", "relation": "HEADQUARTERED_IN", "object": "库比蒂诺"},
    {"subject": "iPhone", "relation": "PRODUCED_BY", "object": "苹果公司"},
]


class TestPRFMetrics(unittest.TestCase):
    def test_perfect_match(self):
        res = compute_prf(GOLD_SAMPLE_TRIPLES, GOLD_SAMPLE_TRIPLES)
        self.assertAlmostEqual(res["precision"], 1.0)
        self.assertAlmostEqual(res["recall"], 1.0)
        self.assertAlmostEqual(res["f1"], 1.0)

    def test_partial_match(self):
        predicted = GOLD_SAMPLE_TRIPLES[:2]  # 只抽到 2 条
        res = compute_prf(predicted, GOLD_SAMPLE_TRIPLES)
        self.assertAlmostEqual(res["precision"], 1.0)   # 抽到的都对
        self.assertAlmostEqual(res["recall"], 2 / 4)     # 召回 2/4
        self.assertGreater(res["f1"], 0.0)

    def test_normalization_is_case_insensitive(self):
        predicted = [
            {"subject": "APPLE INC.", "relation": "founded_by", "object": "Steve Jobs"},
        ]
        gold = [
            {"subject": "Apple Inc.", "relation": "FOUNDED_BY", "object": "Steve Jobs"},
        ]
        res = compute_prf(predicted, gold)
        self.assertAlmostEqual(res["f1"], 1.0)

    def test_empty_predicted_does_not_crash(self):
        res = compute_prf([], GOLD_SAMPLE_TRIPLES)
        self.assertEqual(res["precision"], 0.0)
        self.assertEqual(res["recall"], 0.0)
        self.assertEqual(res["f1"], 0.0)

    def test_duplicate_triples_counted_as_multiset(self):
        predicted = [GOLD_SAMPLE_TRIPLES[0], GOLD_SAMPLE_TRIPLES[0]]
        gold = [GOLD_SAMPLE_TRIPLES[0]]
        res = compute_prf(predicted, gold)
        # 预测里重复一条 → precision = 1/2
        self.assertAlmostEqual(res["precision"], 0.5)
        self.assertAlmostEqual(res["recall"], 1.0)


@unittest.skipUnless(
    os.environ.get("KGB_EVAL_LLM") == "1",
    "真实抽取评估需要本地模型，置 KGB_EVAL_LLM=1 启用",
)
class TestLiveExtractionEval(unittest.TestCase):
    # 基线阈值：连本地模型跑完后按实际 PRF 校准。先设保守下限，避免静默退化。
    F1_BASELINE = 0.3

    def test_extraction_eval(self):
        from src.extractor import EntityExtractor

        extractor = EntityExtractor()
        predicted = extractor.extract(GOLD_SAMPLE_TEXT, chunk_id="eval_sample")
        res = compute_prf(predicted, GOLD_SAMPLE_TRIPLES)

        print("\n=== 抽取质量评估 (eval_sample) ===")
        print(f"  predicted: {len(predicted)}  gold: {len(GOLD_SAMPLE_TRIPLES)}")
        print(f"  precision={res['precision']:.3f}  recall={res['recall']:.3f}  "
              f"f1={res['f1']:.3f}  (tp={res['tp']}, fp={res['fp']}, fn={res['fn']})")
        print("  predicted triples:")
        for t in predicted:
            print(f"    - {t.get('subject')} --{t.get('relation')}--> {t.get('object')} "
                  f"(conf={t.get('confidence')})")

        self.assertGreaterEqual(res["f1"], self.F1_BASELINE,
                                "F1 低于基线，请检查 prompt / schema / 模型或重新校准基线")


if __name__ == "__main__":
    unittest.main()
