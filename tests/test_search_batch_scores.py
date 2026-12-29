"""Exercise the pure scoring helper without loading models or opening application DBs."""
import ast
import hashlib
import json
import math
from pathlib import Path
import threading
import unittest
from unittest.mock import Mock

class SearchBatchScores(unittest.TestCase):
    def setUp(self):
        path = Path(__file__).resolve().parents[1] / "backend/main.py"
        tree = ast.parse(path.read_text())
        helpers = [d for d in tree.body if getattr(d, 'name', '') in
                   {'_search_prediction_batches', '_search_packed_encoder', '_search_predict', '_search_batch_scores'}]
        self.cache = {}
        self.clock = Mock()
        self.clock.monotonic.return_value = 10
        ns = dict(FAISS_AVAILABLE=False, json=json, hashlib=hashlib, math=math, time=self.clock,
                  _SEARCH_BATCH_SCORES=self.cache, _SEARCH_BATCH_LOCK=threading.Lock())
        exec(compile(ast.Module(body=helpers, type_ignores=[]), str(path), 'exec'), ns)
        self.score = ns['_search_batch_scores']
        self.model = Mock()
        self.model.predict.return_value = [1.0, -0.1]
        self.pairs = [('query', 'alpha'), ('query', 'beta')]

    def test_packed_batches_keep_score_order_and_cap(self):
        ns = self.score.__globals__
        ns['_search_packed_encoder'] = lambda model: object()
        ns['_search_prediction_batches'] = lambda model, pairs: [
            [3, 2], [5, 4, 1], [6, 8, 0], [11], [7, 9, 10]
        ]
        batches = []

        def predict(model, rows):
            batches.append(len(rows))
            return [int(row[1]) for row in rows]

        ns['_search_predict'] = predict
        pairs = [('q', str(i)) for i in range(12)]
        self.assertEqual(self.score(self.model, pairs), tuple(range(12)))
        self.assertEqual(self.score(self.model, pairs), tuple(range(12)))
        self.assertEqual(batches, [8, 4])

    def test_key_and_expiry(self):
        for _ in range(2):
            self.assertEqual(self.score(self.model, self.pairs), (1., -.1))
        self.model.predict.assert_called_once_with(self.pairs, batch_size=8, show_progress_bar=False)
        self.assertNotIn('query', repr(self.cache))
        self.score(self.model, self.pairs[::-1])
        self.score(self.model, [('query','changed'),self.pairs[1]])
        self.clock.monotonic.return_value += 901
        self.score(self.model, self.pairs)
        self.assertEqual(self.model.predict.call_count, 4)

    def test_limit(self):
        for i in range(300):
            self.score(self.model, [(str(i), 'x'), self.pairs[1]])
        self.assertEqual(len(self.cache), 256)

    def test_bad_predictions_never_reused(self):
        self.model.predict.side_effect = [RuntimeError(), [1], [1, math.nan], [1, 2]]
        with self.assertRaises(RuntimeError):
            self.score(self.model, self.pairs)
        for _ in range(2):
            self.score(self.model, self.pairs)
        self.assertFalse(self.cache)
        self.assertEqual(self.score(self.model, self.pairs), (1, 2))

    def varied_inputs(self):
        # Same character count, different token lengths and a partial last batch.
        pairs = [('q', f'{i:02}') for i in range(19)]
        lengths = [48, 504, 120] * 6 + [48]
        self.model.tokenizer.padding_side = 'right'
        self.model.tokenizer.return_value = {
            'attention_mask': [[1] * n + [0] * (504 - n) for n in lengths],
        }
        self.model.predict.side_effect = lambda rows, **kw: [int(row[1]) for row in rows]
        return pairs, lengths

    def test_less_padding_same_input_and_score_order_including_cache_hits(self):
        pairs, lengths = self.varied_inputs()
        before = pairs.copy()
        expected = tuple(range(len(pairs)))
        self.assertEqual(self.score(self.model, pairs), expected)
        self.assertEqual(pairs, before)
        batches = [call.args[0] for call in self.model.predict.call_args_list]
        self.assertCountEqual([pair for batch in batches for pair in batch], before)
        self.assertTrue(all(1 <= len(batch) <= 8 for batch in batches))
        padded = sum(len(batch) * max(lengths[int(p[1])] for p in batch) for batch in batches)
        self.assertLess(padded, sum(len(group) * max(group) for group in
                                    (lengths[:8], lengths[8:16], lengths[16:])))
        self.assertEqual(self.score(self.model, pairs), expected)
        self.model.tokenizer.assert_called_once_with(pairs, padding=True, truncation=True)
        self.assertEqual(self.model.predict.call_count, len(batches))

    def test_uniform_lengths_or_unsupported_tokenizer_keep_original_prediction(self):
        for side, features in [('right', {'attention_mask': [[1] * 12] * 19}),
                               ('right', {}), ('left', {})]:
            pairs, _ = self.varied_inputs()
            self.model.tokenizer.padding_side = side
            self.model.tokenizer.return_value = features
            self.assertEqual(self.score(self.model, pairs), tuple(range(len(pairs))))
            self.model.predict.assert_called_once_with(pairs, batch_size=8, show_progress_bar=False)
            self.cache.clear()
            self.model.reset_mock()

    def test_partial_reordered_scores_cannot_shift_to_other_candidates(self):
        pairs, _ = self.varied_inputs()
        self.model.predict.side_effect = lambda rows, **kw: [1.] * (len(rows) - 1)
        with self.assertRaises(ValueError):
            self.score(self.model, pairs)
        self.assertFalse(self.cache)

    def test_batch_boundaries_and_repeated_pairs(self):
        self.model.tokenizer.padding_side = 'right'
        self.model.tokenizer.side_effect = lambda rows, **kw: {
            'attention_mask': [[1] * int(p[1]) for p in rows],
        }
        self.model.predict.side_effect = lambda rows, **kw: [int(p[1]) for p in rows]
        for n in (1, 8, 9, 16, 17, 35, 36, 37, 64):
            with self.subTest(n=n):
                pairs = [('q', str((i * 181 % 499) + 1)) for i in range(n)]
                if n > 1:
                    pairs[-1] = pairs[0]
                scores = self.score(self.model, pairs)
                self.assertEqual(scores, tuple(int(p[1]) for p in pairs))
                predicted = [p for call in self.model.predict.call_args_list for p in call.args[0]]
                self.assertCountEqual(predicted, pairs)
                if n <= 8:
                    self.model.tokenizer.assert_not_called()
                self.model.reset_mock()

if __name__ == '__main__':
    unittest.main()
