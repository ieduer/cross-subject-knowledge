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
            for lengths in ([17], [10, 10, 10], [17, 8, 5, 49, 89, 21, 44, 5], [1, 36, 72, 255], [3, 2, 3, 2]):
                ids = torch.randint(4, 64, (len(lengths), max(lengths)))
                mask = torch.arange(ids.size(1))[None, :] < torch.tensor(lengths)[:, None]
                ids[~mask] = config.pad_token_id
                ids[:, 0] = config.bos_token_id
                batch = {"input_ids": ids, "attention_mask": mask.long()}
                expected = model(**batch).logits
                actual = ns["_search_cls_logits"](model, batch)
                torch.testing.assert_close(actual, expected, atol=1e-6, rtol=1e-6)
                torch.testing.assert_close(model(**batch).logits, expected)
                # No information passes between packed passages.
                if len(lengths) > 1:
                    changed = ids.clone()
                    changed[-1, 1:lengths[-1]] = 8
                    observed = ns["_search_cls_logits"](model, dict(batch, input_ids=changed))
                    torch.testing.assert_close(observed[:-1], expected[:-1], atol=1e-6, rtol=1e-6)
                    batch["attention_mask"][0, 1:2] = 0
                    fallback = ns["_search_cls_logits"](model, batch)
                    torch.testing.assert_close(fallback, model(**batch).logits, atol=1e-6, rtol=1e-6)


if __name__ == "__main__":
    unittest.main()
