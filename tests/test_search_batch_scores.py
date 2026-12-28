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
        helper = next(d for d in tree.body if getattr(d, 'name', '') == '_search_batch_scores')
        self.cache = {}
        self.clock = Mock()
        self.clock.monotonic.return_value = 10
        ns = dict(json=json, hashlib=hashlib, math=math, time=self.clock,
                  _SEARCH_BATCH_SCORES=self.cache, _SEARCH_BATCH_LOCK=threading.Lock())
        exec(compile(ast.Module(body=[helper], type_ignores=[]), str(path), 'exec'), ns)
        self.score = ns['_search_batch_scores']
        self.model = Mock()
        self.model.predict.return_value = [1.0, -0.1]
        self.pairs = [('query', 'alpha'), ('query', 'beta')]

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

if __name__ == '__main__':
    unittest.main()
