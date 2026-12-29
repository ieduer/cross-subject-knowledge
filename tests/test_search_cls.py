"""Compare the final-layer shortcut against XLM-R itself, offline and without weights."""
import ast
from pathlib import Path
import unittest


class ClassificationTests(unittest.TestCase):
    def test_full_and_cls_only_logits(self):
        try:
            import torch
            from transformers import XLMRobertaConfig, XLMRobertaForSequenceClassification
        except ImportError as exc:
            self.skipTest(str(exc))

        path = Path(__file__).resolve().parents[1] / "backend/main.py"
        helper = next(n for n in ast.parse(path.read_text()).body
                      if getattr(n, "name", "") == "_search_cls_logits")
        ns = {}
        exec(compile(ast.Module(body=[helper], type_ignores=[]), str(path), "exec"), ns)
        with torch.random.fork_rng(devices=[]), torch.inference_mode():
            torch.manual_seed(20261228)
            config = XLMRobertaConfig(vocab_size=64, hidden_size=24, num_attention_heads=4,
                                      intermediate_size=48, num_hidden_layers=3, num_labels=1)
            config._attn_implementation = "sdpa"
            model = XLMRobertaForSequenceClassification(config).eval()
            for lengths in ([17], [10, 10, 10], [17, 8, 5, 49, 89, 21, 44, 5]):
                ids = torch.randint(4, 64, (len(lengths), max(lengths)))
                mask = torch.arange(ids.size(1))[None, :] < torch.tensor(lengths)[:, None]
                ids[~mask] = config.pad_token_id
                ids[:, 0] = config.bos_token_id
                batch = {"input_ids": ids, "attention_mask": mask.long()}
                expected = model(**batch).logits
                actual = ns["_search_cls_logits"](model, batch)
                torch.testing.assert_close(actual, expected, atol=1e-6, rtol=1e-6)
                torch.testing.assert_close(model(**batch).logits, expected)


if __name__ == "__main__":
    unittest.main()
