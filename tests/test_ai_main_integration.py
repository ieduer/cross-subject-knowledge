"""Integration of the real backend/main.py with ai_guard.

main.py's heavy dependencies (torch, FAISS, jieba, the runtime corpus) are all
optional at import time, so the real FastAPI app can be imported against an
empty temporary DATA_ROOT. Retrieval is replaced by synthetic fixtures and the
upstream by a counter: no model endpoint is ever contacted.
"""
import asyncio
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "https://sun.bdfz.net"
HEADERS = {"Origin": ORIGIN, "Content-Type": "application/json", "Sec-Fetch-Site": "same-origin", "X-Sun-AI-Client": "2"}
OLD_CLIENT_HEADERS = {"Origin": ORIGIN, "Content-Type": "application/json", "Sec-Fetch-Site": "same-origin"}
LEGACY = json.loads((Path(__file__).resolve().parent / "fixtures" / "ai_legacy_replies.json").read_text(encoding="utf-8"))
# This test must NEVER load an embedding / reranker model, whatever the interpreter has installed
# and whatever index files the checkout contains. Importing these names is made to fail, so
# main.py takes its dependency-free path (FAISS_AVAILABLE = False) by construction.
HEAVY_MODULES = ("faiss", "sentence_transformers", "torch", "transformers")
_SAVED_MODULES = {}
KEY = "integration-key-" + "q" * 40
_TMP = None
main = None
_SAVED_ENV = {}


def setUpModule():
    global _TMP, main
    _TMP = tempfile.TemporaryDirectory()
    root = Path(_TMP.name)
    (root / "data" / "index").mkdir(parents=True)
    env = {
        "DATA_ROOT": str(root / "data"), "STATE_ROOT": str(root / "state"), "PROJECT_ROOT": str(ROOT),
        "RERANKER_ENABLED": "0", "RERANKER_PRELOAD": "0", "RUNTIME_DB_SYNC_MODE": "disabled",
        "SUPPLEMENTAL_VECTOR_ENABLED": "0", "GRAPH_RAG_ENABLED": "0",
        "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1", "HF_HOME": str(root / "hf-empty"),
        "AI_ENABLED": "1", "AI_SESSION_KEY": KEY, "AI_DAILY_REQUEST_BUDGET": "5", "AI_RATE_BURST": "50",
        # A non-routable placeholder: the upstream function is replaced below and never used.
        "AI_SERVICE_URL": "http://127.0.0.1:9/never-called",
    }
    for name, value in env.items():
        _SAVED_ENV[name] = os.environ.get(name)
        os.environ[name] = value
    sys.path.insert(0, str(ROOT / "backend"))
    if "main" in sys.modules:
        _restore()
        raise unittest.SkipTest("a module named 'main' is already imported in this process; run this file on its own")
    for name in HEAVY_MODULES:
        _SAVED_MODULES[name] = sys.modules.get(name, _ABSENT)
        sys.modules[name] = None          # `import faiss` now raises ImportError
    try:
        import main as imported  # noqa: WPS433
    except Exception as exc:  # pragma: no cover - environment without fastapi etc.
        _restore()
        raise unittest.SkipTest(f"backend/main.py is not importable here: {exc!r}")
    loaded = [name for name in ("faiss_index", "supplemental_faiss_index", "embedder", "reranker") if getattr(imported, name, None) is not None]
    if getattr(imported, "FAISS_AVAILABLE", False) or loaded:
        _restore()
        raise unittest.SkipTest(f"refusing to run: main.py took a model-loading path (FAISS_AVAILABLE or {loaded})")
    main = imported


_ABSENT = object()


def _restore():
    for name, value in _SAVED_MODULES.items():
        if value is _ABSENT:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = value
    _SAVED_MODULES.clear()
    for name, value in _SAVED_ENV.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value
    _SAVED_ENV.clear()


def tearDownModule():
    _restore()
    sys.modules.pop("main", None)
    if _TMP is not None:
        _TMP.cleanup()


CHAT_IDS_SEEN = []


def fake_chat_context(query, user_message, history=None, *, scope_subject=None, book_key=None, phase=None, ids=None):
    CHAT_IDS_SEEN.append(ids)
    evidence = [{
        "id": 11, "subject": "物理", "title": "必修第一册", "book_key": "physics_b1", "section": 87, "logical_page": 92,
        "snippet": "物体加速度的大小跟它受到的作用力成正比。", "citation": "[物理·必修第一册·p92]", "text": "RAW " * 400,
    }]
    return {
        "mode": "cross_subject", "query": query, "user_message": user_message, "evidence": evidence,
        "context_text": "【物理】（1条命中）\n[物理·必修第一册·p92] 物体加速度的大小跟它受到的作用力成正比。",
        "gaokao_text": "（无）", "history_text": "\n".join(main._format_chat_history_lines(history)) or "（无）",
        "search_terms_used": [query], "retrieval_terms_used": [query], "alias_text": "", "relation_text": "",
        "alias_hints": [], "relation_hints": [], "query_resolution_text": "",
        "summary": {"subject_count": 1, "evidence_count": 1, "gaokao_hit_count": 0, "coverage_line": "覆盖 1 个学科"},
        "suggested_questions": ["追问一"], "phase": phase,
    }


OVERVIEW_IDS_SEEN = []


def fake_overview_context(query, *, ids=None, scope_subject=None, book_key=None, phase=None):
    OVERVIEW_IDS_SEEN.append(ids)
    evidence = [
        {"id": 21, "subject": "物理", "title": "普通高中教科书·物理必修 第三册（人教版）", "base_title": "普通高中教科书·物理必修 第三册",
         "edition": "人教版", "book_key": "physics_b3", "section": 97, "logical_page": 93, "source": "mineru",
         "snippet": "这个规律叫作能量守恒定律。", "citation": "[物理·物理必修 第三册（人教版）·p93]", "text": "RAW " * 400},
        {"id": 31, "subject": "生物学", "title": "生物学选择性必修2", "book_key": "bio_s2", "section": 64, "logical_page": 56,
         "source": "mineru", "snippet": "能量流动逐级递减，与能量守恒定律矛盾吗？", "citation": "[生物学·生物学选择性必修2·p56]"},
        {"id": 41, "subject": "物理", "year": 2023, "category": "全国乙卷", "source": "gaokao",
         "snippet": "一物体沿光滑斜面下滑", "citation": "[真题·2023·全国乙卷·物理]"},
    ] if query != "无结果" else []
    groups = [{"subject": "物理", "count": 3, "items": evidence[:1]}, {"subject": "生物学", "count": 1, "items": evidence[1:2]}] if evidence else []
    return {
        "mode": "overview", "query": query, "phase": phase, "evidence": evidence, "groups": groups,
        "context_text": "【物理】（教材命中 3 段，下面摘 1 段）\n[物理·物理必修 第三册（人教版）·p93] 这个规律叫作能量守恒定律。",
        "gaokao_text": "[真题·2023·全国乙卷·物理] 一物体沿光滑斜面下滑", "alias_text": "能量守恒：机械能守恒定律",
        "summary": {"subject_count": len(groups), "evidence_count": 2, "gaokao_hit_count": 1, "coverage_line": "整合 2 个学科"},
        "suggested_questions": ["追问甲"],
    }


class MainIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.calls = []
        self.upstream_kwargs = []
        self.context_calls = 0
        self.answer = "加速度与合力成正比，见 [物理·必修第一册·p92]；另见 [物理·必修第一册·p1234]。"

        async def upstream(prompt, **kwargs):
            self.calls.append(prompt)
            self.upstream_kwargs.append(kwargs)
            return self.answer

        def counted_context(*args, **kwargs):
            self.context_calls += 1
            return fake_chat_context(*args, **kwargs)

        self.guard = main.AI_GUARD
        self._saved = (self.guard._upstream, main._build_chat_context_for_request, main._build_dict_chat_context_for_request,
                       main._ai_gaokao_context_for_request, main._build_overview_context_for_request)
        self.guard._upstream = upstream
        main._build_chat_context_for_request = counted_context
        main._build_overview_context_for_request = fake_overview_context
        main._build_dict_chat_context_for_request = lambda headword, phase=None: {
            "dict_context": "[辞源·p12] 之：往也。", "textbook_context": "[教材·必修上·p30] 之", "gaokao_context": "",
            "summary": {"evidence_count": 2},
        }
        main._ai_gaokao_context_for_request = lambda question_id: {
            "question_title": "2024 全国卷", "question_subject": "物理", "question_year": 2024, "question_category": "全国甲卷",
            "question_type": "objective", "matched_concepts": [{"concept": "牛顿第二定律"}], "precomputed_analysis": None,
            "links": [{"id": 1, "subject": "物理", "title": "必修第一册", "book_key": "physics_b1", "section": 87, "summary": "牛顿第二定律", "text": "T" * 2000}],
            "cross_links": [], "_question_text": "一物体在水平面上……",
        }
        self.guard._cache.clear()
        self.guard._status_budget = None
        self.budget_before = self.guard.budget.snapshot(main.AI_GUARD_CONFIG.daily_budget)["count"]
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app, client=("127.0.0.1", 40000)), base_url=ORIGIN)

    async def asyncTearDown(self):
        await self.client.aclose()
        await self.guard.drain_logs()
        (self.guard._upstream, main._build_chat_context_for_request, main._build_dict_chat_context_for_request,
         main._ai_gaokao_context_for_request, main._build_overview_context_for_request) = self._saved

    async def post(self, path, payload):
        return await self.client.post(path, headers=HEADERS, content=json.dumps(payload, ensure_ascii=False).encode())

    def log_rows(self):
        con = sqlite3.connect(main.DB_PATH)
        con.row_factory = sqlite3.Row
        try:
            return [dict(row) for row in con.execute("SELECT * FROM ai_chat_logs ORDER BY id")]
        finally:
            con.close()

    async def test_long_history_is_verbatim_through_the_prompt_builder(self):
        history = [{"role": "user", "content": "引" * 795 + "问题末尾"},
                   {"role": "assistant", "content": "答" * 19995 + "引文末尾"}]
        history += [{"role": "user", "content": "追问"}, {"role": "assistant", "content": "回答"}] * 2
        fields = main.ai_guard.validate_chat(
            {"query": "牛顿第二定律", "user_message": "如何解释？", "history": history}, main.AI_GUARD_CONFIG)
        built = await main._ai_build_chat(fields)
        self.assertIn(history[0]["content"], built.prompt)
        self.assertIn(history[1]["content"], built.prompt)
        self.assertLessEqual(len(built.prompt), main.AI_GUARD_CONFIG.max_prompt_chars)

    async def test_real_app_flow(self):
        # 1. No token → 401, nothing runs.
        refused = await self.post("/api/chat", {"query": "牛顿第二定律", "user_message": "请解释"})
        self.assertEqual((refused.status_code, refused.json()["code"]), (401, "AI_SESSION_REQUIRED"))
        self.assertEqual((self.calls, self.context_calls), ([], 0))

        # 2. Admission, then one question = one retrieval + one upstream call.
        session = await self.client.post("/api/ai/session", headers=HEADERS, content=b"{}")
        self.assertEqual(session.status_code, 200)
        history = [{"role": "user", "content": "上一问"}, {"role": "assistant", "content": "上一答"}]
        payload = {"query": "牛顿第二定律", "user_message": "请解释其核心", "history": history, "phase": "高中"}
        answer = await self.post("/api/chat", payload)
        self.assertEqual(answer.status_code, 200, answer.text)
        data = answer.json()
        self.assertEqual((len(self.calls), self.context_calls), (1, 1))
        self.assertEqual(data["answer"], self.answer)
        self.assertEqual(data["provider"], main.AI_SERVICE_LABEL)
        evidence = data["context"]["evidence"]
        self.assertEqual((evidence[0]["book_key"], evidence[0]["section"], evidence[0]["logical_page"]), ("physics_b1", 87, 92))
        self.assertNotIn("text", evidence[0])
        self.assertEqual(data["citation_check"]["unverified"], ["[物理·必修第一册·p1234]"])
        self.assertEqual(data["context"]["suggested_questions"], ["追问一"])
        prompt = self.calls[0]
        self.assertIn("请解释其核心", prompt)
        self.assertIn("用户: 上一问", prompt)
        self.assertIn("[物理·必修第一册·p92]", prompt)
        self.assertLessEqual(len(prompt), main.AI_GUARD_CONFIG.max_prompt_chars)

        # 3. Identical question again → cached, still one upstream call.
        again = await self.post("/api/chat", payload)
        self.assertTrue(again.json()["cached"])
        self.assertEqual((len(self.calls), self.context_calls), (1, 1))

        # 4. Dictionary and gaokao go through the same guard; client-authored context is ignored.
        dict_answer = await self.post("/api/dict/chat", {"headword": "之", "user_message": "讲讲", "dict_context": "IGNORE-ME " * 50})
        self.assertEqual(dict_answer.status_code, 200, dict_answer.text)
        self.assertNotIn("IGNORE-ME", self.calls[1])
        self.assertIn("[辞源·p12]", self.calls[1])
        gaokao = await self.post("/api/gaokao/chat", {"question_id": 42, "phase": "高中"})
        self.assertEqual(gaokao.status_code, 200, gaokao.text)
        self.assertEqual(gaokao.json()["question"], {"subject": "物理", "year": 2024, "category": "全国甲卷", "link_count": 1, "cross_link_count": 0})
        self.assertEqual(gaokao.json()["sources"][0]["book_key"], "physics_b1")
        self.assertIn("【题干】\n一物体在水平面上", self.calls[2])
        self.assertEqual(len(self.calls), 3)

        # 5. Retired endpoints.
        self.assertEqual((await self.post("/api/chat/log", {"query": "伪造", "user_message": "伪造"})).status_code, 410)
        retired_context = await self.post("/api/chat/context", payload)   # no retrieval; fixed reply for old pages
        self.assertEqual((retired_context.status_code, retired_context.json()), (200, LEGACY["context"]["body"]))
        self.assertEqual(self.context_calls, 1)

        # 6. Server-side log in the real table: additive columns, no raw text.
        await self.guard.drain_logs()
        rows = self.log_rows()
        self.assertEqual([row["kind"] for row in rows], ["chat", "dict", "gaokao"])
        for row in rows:
            self.assertEqual((row["query"], row["user_message"], row["success"], row["outcome"]), ("", "", 1, "ok"))
        blob = json.dumps(rows, ensure_ascii=False)
        for forbidden in ("牛顿第二定律", "请解释其核心", "伪造", "127.0.0.1", "IGNORE-ME"):
            self.assertNotIn(forbidden, blob)
        self.assertEqual(rows[0]["query_len"], len("牛顿第二定律"))
        self.assertEqual(rows[0]["evidence_count"], 1)

        # 7. Budget (5) is a hard stop across all three endpoints; the counter file lives in STATE_ROOT.
        for index in range(2):
            self.assertEqual((await self.post("/api/chat", dict(payload, query=f"新问题{index}"))).status_code, 200)
        stopped = await self.post("/api/chat", dict(payload, query="第六个问题"))
        self.assertEqual((stopped.status_code, stopped.json()["code"]), (503, "AI_BUDGET_EXHAUSTED"))
        self.assertEqual(len(self.calls), 5)
        status = (await self.client.get("/api/ai/status")).json()
        self.assertEqual((status["budget"]["count"], status["budget"]["limit"], status["budget"]["remaining"]), (5, 5, 0))
        self.assertTrue((Path(os.environ["STATE_ROOT"]) / "ai_guard" / "ai_budget.sqlite3").exists())

    async def test_overview_on_the_real_app(self):
        # Own budget file and log cleanup: test_real_app_flow asserts absolute budget and log contents.
        saved_budget = self.guard.budget
        budget_dir = tempfile.TemporaryDirectory()
        self.guard.budget = main.ai_guard.BudgetStore(Path(budget_dir.name) / "budget.sqlite3")
        self.guard._status_budget = None
        try:
            await self._overview_flow()
        finally:
            await self.guard.drain_logs()
            con = sqlite3.connect(main.DB_PATH)
            try:
                con.execute("DELETE FROM ai_chat_logs WHERE kind = 'overview'")
                con.commit()
            finally:
                con.close()
            self.guard.budget = saved_budget
            self.guard._status_budget = None
            budget_dir.cleanup()

    async def _overview_flow(self):
        session = await self.client.post("/api/ai/session", headers=HEADERS, content=b"{}")
        self.assertEqual(session.status_code, 200)
        self.answer = "### 一句话\n守恒。[物理·物理必修 第三册（人教版）·p93]\n### 高考怎么考\n见 [真题·2023·全国乙卷·物理]。[物理·伪造·p404]"
        response = await self.post("/api/overview", {"query": "能量守恒", "phase": "高中", "ids": [21, "supp:443409c8d697fbf3"]})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(OVERVIEW_IDS_SEEN[-1], [21, "supp:443409c8d697fbf3"])
        data = response.json()
        self.assertEqual(data["answer"], self.answer)
        evidence = data["context"]["evidence"]
        self.assertEqual([item["citation"] for item in evidence],
                         ["[物理·物理必修 第三册（人教版）·p93]", "[生物学·生物学选择性必修2·p56]", "[真题·2023·全国乙卷·物理]"])
        self.assertNotIn("text", evidence[0], "raw chunk text never leaves the server")
        self.assertEqual(data["citation_check"]["unverified"], ["[物理·伪造·p404]"])
        prompt = self.calls[-1]
        for heading in ("### 一句话", "### 各学科怎么说", "### 学科之间的接缝", "### 高考怎么考", "### 值得追问"):
            self.assertIn(heading, prompt)
        self.assertIn("[物理·物理必修 第三册（人教版）·p93] 这个规律叫作能量守恒定律。", prompt)
        self.assertIn("不要写题号", prompt)
        self.assertIn("未必与「能量守恒」等价", prompt)
        self.assertIn("（教材外补充）", prompt)
        self.assertLessEqual(len(prompt), main.AI_GUARD_CONFIG.max_prompt_chars)
        # A search with nothing to integrate refuses before the budget is touched.
        before = self.guard.status()["budget"]["count"]
        empty = await self.post("/api/overview", {"query": "无结果", "phase": "高中"})
        self.assertEqual((empty.status_code, empty.json()["code"]), (404, "no_evidence"))
        self.assertEqual(self.guard.status()["budget"]["count"], before)
        await self.guard.drain_logs()
        self.assertEqual([row["kind"] for row in self.log_rows()][-2:], ["overview", "overview"])

    async def test_overview_prompt_for_junior_phase_has_no_exam_claims(self):
        prompt = main._build_overview_prompt(dict(fake_overview_context("光合作用", phase="初中"), phase="初中", gaokao_text=""))
        self.assertIn("### 中考怎么考", prompt)
        self.assertIn("本站暂无初中真题数据", prompt)
        self.assertNotIn("高考真题摘录", prompt)

    async def test_overview_prompt_over_both_stages(self):
        """r49: an overview without a 学段 speaks to 中学 students and asks the model to keep 初中 / 高中 apart."""
        prompt = main._build_overview_prompt(dict(fake_overview_context("光合作用", phase=None), phase=None))
        self.assertIn("「AI 中学教材」", prompt)
        self.assertIn(main.MERGED_STAGE_RULE, prompt)
        self.assertIn("### 高考怎么考", prompt)
        single = main._build_overview_prompt(dict(fake_overview_context("光合作用", phase="高中"), phase="高中"))
        self.assertNotIn(main.MERGED_STAGE_RULE, single)
        self.assertIn("「AI 高中教材」", single)

    def test_skip_only_unreachable_fallback_scans(self):
        with sqlite3.connect(":memory:") as con:
            self.addCleanup(con.close)
            con.row_factory = sqlite3.Row
            con.execute("CREATE TABLE ai_synonyms(term, synonyms)")
            con.execute("INSERT INTO ai_synonyms VALUES ('细胞', '{}')")
            with (
                patch.object(main, "_get_concept_catalog", return_value=(("能量", {}, True),)),
                patch.object(main, "_derive_query_candidate_terms", return_value=["气泡"]) as derive,
                patch.object(main, "_count_textbook_term_hits", return_value=0) as primary,
                patch.object(main, "_count_supplemental_term_hits", return_value=1) as extra,
            ):
                for q, mode in (("能量", "concept"), ("细胞", "alias")):
                    plan = main._analyze_search_query(con, q)
                    self.assertEqual((plan["mode"], plan["fallback_terms"]), (mode, []))
                for fn in (derive, primary, extra):
                    fn.assert_not_called()
                plan = main._analyze_search_query(con, "气泡")
                self.assertTrue(plan["used_supplemental_fallback"])
                for fn in (derive, primary, extra):
                    self.assertEqual(fn.call_count, 1)

    def test_search_filters_and_exact_excerpt(self):
        con = sqlite3.connect(":memory:")
        self.addCleanup(con.close)
        con.row_factory = sqlite3.Row
        con.execute("""CREATE TABLE chunks(id, content_id, subject, title, book_key, section,
                     logical_page, text, source, year, category, phase)""")
        con.executemany("INSERT INTO chunks VALUES (?, NULL, '物理', 'T', ?, 1, 1, ?, 'mineru', NULL, NULL, ?)", [
            (1, "A", "机械能量", "初中"), (2, "B", "机械能量", "高中"),
            (3, "A", "守恒", "高中"), (4, "A", "机械能量", "高中"),
        ])
        where, params = main._build_textbook_search_filters(scope_subject="物理", book_key="A", phase="高中")
        with patch.object(main, "_is_supported_textbook_book", return_value=True):
            rows = main._search_chunks_by_term(con, "能量", where_extra=where, filter_params=params,
                                               candidate_limit=1, sort="relevance")
        self.assertEqual([(row["id"], row["snippet"]) for row in rows], [(4, "机械<mark>能量</mark>")])

    def test_supplemental_first_hit_keeps_original_priority(self):
        page = main._normalize_supplemental_page_entry({
            "subject": "化学", "section": 1, "title": "T", "text": "　溶  液\n与水 混合。 " * 4,
        })
        self.assertEqual(page["normalized_text"], "溶液与水混合" * 4)
        plan = [{"term": "！"}, {"term": "溶 液", "basis": "alias"}, {"term": "水"}]
        with patch.object(main, "_load_supplemental_textbook_pages", return_value=[page]):
            rows = main._search_supplemental_textbook_pages("液体", plan)
        self.assertEqual([(r["match_basis"], r["matched_term"], r["rank"]) for r in rows],
                         [("alias", "溶液", -(420 - 24 + 4 * 18 + 2 * 3))])

    def test_search_without_stage_searches_each_stage_and_tags_results(self):
        """r49: one site. No 学段 = each 学段 searched on its own (as its old page did), merged, every hit tagged."""
        calls = []

        def fake_hybrid(con, q, query_analysis, *, scope_subject=None, book_key=None, phase=None, candidate_limit=80):
            calls.append(phase)
            prefix = {"初中": "初中_生物学_x", "高中": "高中_生物学_y"}[phase]
            rows = [{"id": (1000 if phase == "初中" else 2000) + n, "subject": "生物学", "title": f"{phase}书", "book_key": prefix,
                     "section": n, "logical_page": n, "text": f"{phase}光合作用 {n}", "snippet": "光合作用", "source": "mineru",
                     "content_id": None, "rank": -100.0 + n, "match_channel": "exact"} for n in range(3)]
            return rows, {"mode": "hybrid_rerank", "precision_mode": False, "query_intent": "lookup", "candidate_count": 3,
                          "term_plan": [], "semantic_queries": [], "reranker_loaded": False}

        saved = (main._collect_hybrid_search_rows, main._collect_legacy_search_rows, main._analyze_search_query,
                 main._build_search_term_plan, main._book_page_ref, main.log_search)
        main._collect_hybrid_search_rows = fake_hybrid
        main._collect_legacy_search_rows = lambda *args, **kwargs: []
        main._analyze_search_query = lambda con, q, **kwargs: {}
        main._build_search_term_plan = lambda analysis: [{"term": "光合作用", "basis": "query"}]
        main._book_page_ref = lambda book_key, page: None
        main.log_search = lambda *args, **kwargs: None
        args = dict(q="光合作用", subject=None, scope_subject=None, book_key=None, source=None, sort="relevance",
                    has_images=False, limit=2, offset=0)
        try:
            merged = main.search(phase=None, **args)
            merged_calls, calls[:] = list(calls), []
            junior = main.search(phase="初中", **args)
            junior_calls = list(calls)
        finally:
            (main._collect_hybrid_search_rows, main._collect_legacy_search_rows, main._analyze_search_query,
             main._build_search_term_plan, main._book_page_ref, main.log_search) = saved
        self.assertEqual(merged_calls, ["初中", "高中"])
        self.assertEqual(junior_calls, ["初中"])
        results = [r for g in merged["groups"] for r in g["results"]]
        self.assertEqual(sorted(r["phase"] for r in results), ["初中", "初中", "高中", "高中"], "limit applies per 学段")
        self.assertEqual(merged["phase_counts"], {"初中": 3, "高中": 3})
        self.assertTrue(merged["stages_merged"])
        self.assertEqual({r["phase"] for g in junior["groups"] for r in g["results"]}, {"初中"})
        self.assertFalse(junior["stages_merged"])

    def test_overview_context_over_both_stages_labels_each_stage(self):
        """r49: without a 学段 the ids of both 学段 are kept and each citation names its 学段."""
        con = sqlite3.connect(main.DB_PATH)
        con.row_factory = sqlite3.Row
        saved = (main._analyze_search_query, main._expand_chat_search_terms)
        main._analyze_search_query = lambda con, query, **kwargs: {"retrieval_terms": ["光合作用"]}
        main._expand_chat_search_terms = lambda con, terms, limit=10: (terms, [])
        try:
            con.execute("DROP TABLE IF EXISTS chunks")
            con.execute("""CREATE TABLE chunks (id INTEGER PRIMARY KEY, content_id TEXT, phase TEXT, subject TEXT, title TEXT,
                           book_key TEXT, section INTEGER, logical_page INTEGER, text TEXT, source TEXT, year INTEGER, category TEXT)""")
            con.executemany("INSERT INTO chunks VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", [
                (31, None, "高中", "生物学", "普通高中教科书·生物学必修1 分子与细胞", "高中_生物学_a", 100, 98, "光合作用的过程", "mineru", None, None),
                (32, None, "初中", "生物学", "义务教育教科书·生物学七年级上册", "初中_生物学_b", 90, 88, "绿色植物的光合作用", "mineru", None, None),
                (5002, None, "高中", "生物学", "2022年全国甲卷生物第1题", "高考_生物学", 1, None, "1. 关于光合作用……", "gaokao", 2022, "甲卷"),
            ])
            con.commit()
            payload = main._build_overview_context_from_ids(con, "光合作用", [31, 32, 5002], phase=None)
        finally:
            con.execute("DROP TABLE IF EXISTS chunks")
            con.commit()
            con.close()
            main._analyze_search_query, main._expand_chat_search_terms = saved
        citations = [item["citation"] for item in payload["evidence"] if item.get("source") != "gaokao"]
        self.assertEqual(len(citations), 2)
        self.assertTrue(citations[0].startswith("[生物学·高中·") and citations[0].endswith("·p98]"), citations)
        self.assertTrue(citations[1].startswith("[生物学·初中·") and citations[1].endswith("·p88]"), citations)
        self.assertIn("绿色植物的光合作用", payload["context_text"])
        check = main.ai_guard.check_citations(f"一句话 {citations[1]}", payload["evidence"])
        self.assertEqual(check["unverified_count"], 0, "a 学段-labelled citation still verifies")

    def test_vector_gate_accepts_declared_passages_only(self):
        """r50: several passage vectors per chunk pass the gate only when the manifest declares them."""
        class FakeIndex:
            d, ntotal = 1024, 5
        con = sqlite3.connect(main.DB_PATH)
        try:
            con.execute("DROP TABLE IF EXISTS chunks")
            con.execute("CREATE TABLE chunks (id INTEGER PRIMARY KEY, source TEXT, text TEXT)")
            con.executemany("INSERT INTO chunks VALUES (?,?,?)", [(1, "mineru", "甲" * 900), (2, "mineru", "乙" * 300), (3, "gaokao", "题")])
            con.commit()
            rows, fingerprint = main._compute_vector_source_fingerprint(2048)
            self.assertEqual(rows, 2)
            base = {"model": {"name": main.EMBEDDER_NAME, "text_limit_chars": 2048},
                    "index": {"dimension": 1024, "vector_rows": 5}, "vector_source": {"row_count": 2, "fingerprint_sha256": fingerprint}}
            single = main._validate_faiss_manifest(FakeIndex(), 2, base)
            self.assertTrue(any(issue.startswith("index_rows=5 expected_rows=2") for issue in single), single)
            declared = json.loads(json.dumps(base))
            declared["model"]["passages"] = {"chars": 512, "stride": 400, "vectors": 5, "chunks": 2}
            self.assertEqual(main._validate_faiss_manifest(FakeIndex(), 2, declared), [])
            wrong = json.loads(json.dumps(declared))
            wrong["model"]["passages"]["vectors"] = 4
            self.assertTrue(any(issue.startswith("passage_vectors=4") for issue in main._validate_faiss_manifest(FakeIndex(), 2, wrong)))
            self.assertEqual(main._passages_per_row(FakeIndex(), 2), 2.5)
            self.assertEqual(main._passages_per_row(None, 2), 1.0)
        finally:
            con.execute("DROP TABLE IF EXISTS chunks")
            con.commit()
            con.close()
        saved = main._compute_supplemental_vector_source_fingerprint
        main._compute_supplemental_vector_source_fingerprint = lambda limit: (2, "fp")
        try:
            supp = {"model": {"name": main.EMBEDDER_NAME, "text_limit_chars": 4096, "passages": {"chars": 512, "stride": 400, "vectors": 5, "chunks": 2}},
                    "index": {"dimension": 1024, "vector_rows": 5}, "vector_source": {"row_count": 2, "fingerprint_sha256": "fp"}}
            self.assertEqual(main._validate_supplemental_vector_manifest(FakeIndex(), supp), [])
            del supp["model"]["passages"]
            self.assertTrue(main._validate_supplemental_vector_manifest(FakeIndex(), supp))
        finally:
            main._compute_supplemental_vector_source_fingerprint = saved

    def test_overview_context_from_the_ids_on_screen(self):
        """Real SQL over a throwaway chunks table: the overview reloads exactly the rows the
        reader sees, in their order, with original text and without exam solutions."""
        con = sqlite3.connect(main.DB_PATH)
        con.row_factory = sqlite3.Row
        saved = (main._analyze_search_query, main._expand_chat_search_terms, main._supplemental_pages_by_id)
        main._analyze_search_query = lambda con, query, **kwargs: {"retrieval_terms": ["能量守恒定律"]}
        main._expand_chat_search_terms = lambda con, terms, limit=10: (terms, [{"term": "能量守恒", "aliases": ["机械能守恒定律"]}])
        main._supplemental_pages_by_id = lambda: {"supp:443409c8d697fbf3": {
            "id": "supp:443409c8d697fbf3", "phase": "高中", "subject": "物理", "title": "普通高中教科书·物理必修 第三册（人教版）",
            "base_title": "普通高中教科书·物理必修 第三册", "edition": "人教版", "book_key": "suppbook:cabf9ae26e37ed0f",
            "section": 97, "logical_page": 93, "text": "这个规律叫作能量守恒定律。", "source": "mineru"}}
        try:
            con.execute("DROP TABLE IF EXISTS chunks")
            con.execute("""CREATE TABLE chunks (id INTEGER PRIMARY KEY, content_id TEXT, phase TEXT, subject TEXT, title TEXT,
                           book_key TEXT, section INTEGER, logical_page INTEGER, text TEXT, source TEXT, year INTEGER, category TEXT)""")
            con.executemany("INSERT INTO chunks VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", [
                (16356, None, "高中", "生物学", "普通高中教科书·生物学选择性必修2 生物与环境", "bio_s2", 64, 56,
                 "能量在流动过程中逐级递减，与能量守恒定律矛盾吗？", "mineru", None, None),
                (16357, None, "初中", "生物学", "义务教育教科书·生物学", "bio_j", 3, 3, "初中的段落", "mineru", None, None),
                (5001, None, "高中", "物理", "2023年全国乙卷物理第3题", "gk", 3, None,
                 "3. 一物体沿光滑斜面下滑……\n【解析】机械能守恒……", "gaokao", 2023, "乙卷"),
            ])
            con.commit()
            payload = main._build_overview_context_from_ids(con, "能量守恒", [16356, "supp:443409c8d697fbf3", 16357, 5001, 999999], phase="高中")
        finally:
            con.execute("DROP TABLE IF EXISTS chunks")
            con.commit()
            con.close()
            main._analyze_search_query, main._expand_chat_search_terms, main._supplemental_pages_by_id = saved
        self.assertEqual([group["subject"] for group in payload["groups"]], ["生物学", "物理"], "display order, other phase dropped")
        citations = [item["citation"] for item in payload["evidence"]]
        self.assertIn("[物理·物理必修 第三册（人教版）·p93]", citations)
        self.assertIn("[真题·2023·全国乙卷·物理]", citations)
        self.assertTrue(citations[0].startswith("[生物学·") and citations[0].endswith("·p56]"))
        self.assertIn("逐级递减，与能量守恒定律矛盾吗？", payload["context_text"])
        self.assertIn("一物体沿光滑斜面下滑", payload["gaokao_text"])
        self.assertNotIn("机械能守恒……", payload["gaokao_text"], "the worked solution is cut off")
        self.assertNotIn("初中的段落", payload["context_text"])
        self.assertEqual(payload["summary"]["evidence_count"], 2)
        self.assertIn("能量守恒：机械能守恒定律", payload["alias_text"])

    def test_chat_rows_prefer_the_most_occurrences_not_the_lowest_id(self):
        con = sqlite3.connect(main.DB_PATH)
        con.row_factory = sqlite3.Row
        try:
            for table in ("chunks", "ai_summaries", "ai_gaokao_links"):
                con.execute(f"DROP TABLE IF EXISTS {table}")
            con.execute("""CREATE TABLE chunks (id INTEGER PRIMARY KEY, content_id TEXT, phase TEXT, subject TEXT, title TEXT,
                           book_key TEXT, section INTEGER, logical_page INTEGER, text TEXT, source TEXT, year INTEGER, category TEXT)""")
            con.execute("CREATE TABLE ai_summaries (chunk_id INTEGER, summary TEXT)")
            con.execute("CREATE TABLE ai_gaokao_links (chunk_id INTEGER, summary TEXT, knowledge_points TEXT, textbook_refs TEXT)")
            rows = [(i, None, "高中", "物理", "早入库的书", "early", i, i, "提到一次能量守恒。", "mineru", None, None) for i in range(1, 11)]
            rows.append((16356, None, "高中", "生物学", "后入库的书", "late", 64, 56, "能量守恒、能量守恒、能量守恒反复出现。", "mineru", None, None))
            con.executemany("INSERT INTO chunks VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", rows)
            con.commit()
            found = main._fetch_chat_rows(con, "能量守恒", source="mineru", limit=1, phase="高中")
        finally:
            for table in ("chunks", "ai_summaries", "ai_gaokao_links"):
                con.execute(f"DROP TABLE IF EXISTS {table}")
            con.commit()
            con.close()
        self.assertEqual([row["id"] for row in found], [16356])

    def test_follow_up_keeps_the_overview_evidence(self):
        """Real SQL over a throwaway chunks table: the records the overview cited come first in a follow-up's
        evidence and prompt context, ahead of (and deduplicated against) the turn's own retrieval."""
        con = sqlite3.connect(main.DB_PATH)
        con.row_factory = sqlite3.Row
        try:
            con.execute("DROP TABLE IF EXISTS chunks")
            con.execute("""CREATE TABLE chunks (id INTEGER PRIMARY KEY, content_id TEXT, phase TEXT, subject TEXT, title TEXT,
                           book_key TEXT, section INTEGER, logical_page INTEGER, text TEXT, source TEXT, year INTEGER, category TEXT)""")
            con.executemany("INSERT INTO chunks VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", [
                (16355, None, "高中", "生物学", "普通高中教科书·生物学选择性必修2 生物与环境", "bio_s2", 63, 55,
                 "流入某一营养级的能量，一部分在呼吸作用中以热能的形式散失，一部分用于生长、发育和繁殖。", "mineru", None, None),
                (16356, None, "高中", "生物学", "普通高中教科书·生物学选择性必修2 生物与环境", "bio_s2", 64, 56,
                 "能量在流动过程中逐级递减，与能量守恒定律矛盾吗？", "mineru", None, None),
            ])
            con.commit()
            turn = {"query": "能量守恒", "retrieval_terms_used": ["能量"], "context_text": "【物理】\n[物理·必修第三册·p60] 新检索",
                    "evidence": [{"id": 16356, "citation": "[生物学·重复·p56]"}, {"id": 21, "citation": "[物理·必修第三册·p60]"}],
                    "summary": {"evidence_count": 2}}
            merged = main._merge_prior_evidence(con, turn, [16355, 16356, 999999], phase="高中")
            unchanged = main._merge_prior_evidence(con, turn, [], phase="高中")
        finally:
            con.execute("DROP TABLE IF EXISTS chunks")
            con.commit()
            con.close()
        self.assertIs(unchanged, turn)
        self.assertEqual([item["id"] for item in merged["evidence"]], [16355, 16356, 21], "overview records first, duplicate kept once")
        self.assertTrue(merged["context_text"].startswith("【导读已用的原文】"))
        self.assertIn("以热能的形式散失", merged["context_text"])
        self.assertIn("[物理·必修第三册·p60] 新检索", merged["context_text"])
        self.assertEqual((merged["summary"]["prior_evidence_count"], merged["summary"]["evidence_count"]), (2, 3))

    def test_overview_text_helpers(self):
        stem = main._gaokao_stem("4. 下列说法正确的是\nA. 甲\nB. 乙\n【解析】\n【详解】A 错误……")
        self.assertEqual(stem, "下列说法正确的是 A. 甲 B. 乙")
        self.assertEqual(main._gaokao_stem("题干\n答案：C"), "题干")
        self.assertEqual(main._normalize_gaokao_category("（新课标Ⅰ）"), "新课标I卷")
        self.assertEqual(main._normalize_gaokao_category("甲卷"), "全国甲卷")
        self.assertEqual(main._normalize_gaokao_category("其他"), "")
        self.assertEqual(main._normalize_gaokao_category("北京卷"), "北京卷")
        text = "甲" * 500 + "能量守恒定律" + "乙" * 500
        excerpt = main._excerpt_around_terms(text, ["能量守恒", "能量守恒定律"], limit=120)
        self.assertIn("能量守恒定律", excerpt)
        self.assertTrue(excerpt.startswith("…") and excerpt.endswith("…"))
        self.assertLessEqual(len(excerpt), 122)
        self.assertEqual(main._excerpt_around_terms("短文 ![img](a.png) 能量", ["能量"]), "短文 能量")
        self.assertEqual(main._short_book_title("普通高中教科书·物理必修 第三册", "人教版"), "物理必修 第三册（人教版）")
        self.assertEqual(main._short_book_title("普通高中教科书·物理必修 第三册（人教版）", "人教版"), "物理必修 第三册（人教版）")
        hinted = main._gaokao_overview_item({"id": 1, "subject": "物理", "year": 2019, "category": "新课标Ⅲ",
                                            "text": "5. 如图，线圈中感应电流的方向……\n【解析】楞次定律是能量守恒定律在电磁感应中的体现，故选 B"}, ["能量守恒"])
        self.assertEqual(hinted["citation"], "[真题·2019·新课标III卷·物理]")
        self.assertTrue(hinted["snippet"].startswith("如图，线圈中感应电流的方向"))
        self.assertIn("（解析摘录：", hinted["snippet"])
        self.assertIn("能量守恒定律", hinted["snippet"])
        plain = main._gaokao_overview_item({"id": 2, "subject": "物理", "year": 2020, "category": "其他",
                                           "text": "1. 关于能量守恒，下列说法正确的是\n【解析】能量守恒……"}, ["能量守恒"])
        self.assertEqual(plain["citation"], "[真题·2020·卷别不详·物理]")
        self.assertNotIn("解析摘录", plain["snippet"], "the stem already names the concept")

    def test_answer_label_names_the_actual_writer(self):
        """raw_response.provider first, then the model prefix, then the pool; unknown is neutral, never Gemini."""
        label = main._served_by_label
        cases = [
            ({"provider": "anthropic", "model": "claude-sonnet-5-5", "pool": "claude_credit_pool"}, "Claude", "Claude"),
            ({"provider": "openai", "model": "gpt-6.1-sol", "pool": "openai_credit_pool"}, "OpenAI", "OpenAI"),
            ({"provider": "openai", "model": "gpt-6.1-terra", "pool": ""}, "OpenAI", "OpenAI"),
            ({"provider": "", "model": "gemini-3.6-flash", "pool": "google_primary_pool"}, "Gemini（备用）", "Gemini"),
            ({"provider": "google", "model": "", "pool": ""}, "Gemini（备用）", "Gemini"),
            # No provider: the model id decides, then the pool.
            ({"provider": "", "model": "claude-sonnet-5-5", "pool": ""}, "Claude", "Claude"),
            ({"provider": "", "model": "gpt-6.1-terra", "pool": ""}, "OpenAI", "OpenAI"),
            ({"provider": "", "model": "models/gemini-flash-latest", "pool": ""}, "Gemini（备用）", "Gemini"),
            ({"provider": "", "model": "", "pool": "claude_credit_pool"}, "Claude", "Claude"),
            ({"provider": "", "model": "", "pool": "openai_credit_pool"}, "OpenAI", "OpenAI"),
            # The provider outranks a model id that says otherwise.
            ({"provider": "openai", "model": "claude-sonnet-5-5", "pool": "claude_credit_pool"}, "OpenAI", "OpenAI"),
            # Nothing identifies the writer: a neutral label.
            ({"provider": "", "model": "", "pool": ""}, "AI 模型", "AI 模型"),
            ({"provider": "mistral", "model": "mistral-large", "pool": "other_pool"}, "AI 模型", "AI 模型"),
            ({}, "AI 模型", "AI 模型"),
        ]
        for result, synthesis_label, plain_label in cases:
            self.assertEqual(label(result, synthesis=True), synthesis_label, result)
            self.assertEqual(label(result, synthesis=False), plain_label, result)
            self.assertLessEqual(len(synthesis_label), 40, "ai_chat_logs.provider keeps 40 characters")

    async def test_synthesis_label_for_each_gateway_provider(self):
        """End to end through post_upstream: each provider's real response shape gives its own label."""
        bodies = [
            {"answer": "整合", "source_api_provider_pool": "claude_credit_pool", "model": "claude-sonnet-5-5",
             "raw_response": {"candidates": [{"content": {"parts": [{"text": "整合"}]}}], "modelVersion": "claude-sonnet-5-5", "provider": "anthropic"}},
            {"answer": "整合", "source_api_provider_pool": "openai_credit_pool", "model": "gpt-6.1-sol",
             "raw_response": {"candidates": [{"content": {"parts": [{"text": "整合"}]}}], "modelVersion": "gpt-6.1-sol", "provider": "openai"}},
            {"answer": "整合", "source_api_provider_pool": "google_primary_pool", "model": "gemini-3.6-flash",
             "raw_response": {"candidates": [{"content": {"parts": [{"text": "整合"}]}}], "modelVersion": "gemini-3.6-flash"}},
            {"answer": "整合"},
        ]
        seen = []

        def handler(request):
            seen.append(request)
            return httpx.Response(200, json=bodies[len(seen) - 1])

        real_post = main.ai_guard.post_upstream

        async def patched(url, payload, headers, **kwargs):
            return await real_post(url, payload, headers, transport=httpx.MockTransport(handler), **kwargs)

        saved = (main.AI_SYNTHESIS_AVAILABLE, main.AI_INTERNAL_TOKEN, main.AI_SERVICE_PROJECT)
        main.ai_guard.post_upstream = patched
        main.AI_SYNTHESIS_AVAILABLE, main.AI_INTERNAL_TOKEN, main.AI_SERVICE_PROJECT = True, "caller-token-fixture", "sun.bdfz.net"
        try:
            labels = [(await main._call_ai_service("PROMPT", task_type="synthesis"))["provider"] for _ in bodies]
        finally:
            main.ai_guard.post_upstream = real_post
            main.AI_SYNTHESIS_AVAILABLE, main.AI_INTERNAL_TOKEN, main.AI_SERVICE_PROJECT = saved
        self.assertEqual(labels, ["Claude", "OpenAI", "Gemini（备用）", "AI 模型"])

    async def test_openai_writer_label_reaches_overview_follow_up_cache_and_log(self):
        """An OpenAI-written overview and follow-up say 由 OpenAI 撰写 in the response, the cached repeat and the log row."""
        async def upstream(prompt, **kwargs):
            self.calls.append(prompt)
            return {"answer": self.answer, "provider": main._served_by_label(
                {"provider": "openai", "model": "gpt-6.1-sol", "pool": "openai_credit_pool"}, synthesis=True)}

        self.guard._upstream = upstream
        # Own budget file and log cleanup: test_real_app_flow asserts absolute budget and log contents.
        saved_budget = self.guard.budget
        budget_dir = tempfile.TemporaryDirectory()
        self.guard.budget = main.ai_guard.BudgetStore(Path(budget_dir.name) / "budget.sqlite3")
        self.guard._status_budget = None
        last_id = max([row["id"] for row in self.log_rows()] or [0])
        try:
            session = await self.client.post("/api/ai/session", headers=HEADERS, content=b"{}")
            self.assertEqual(session.status_code, 200)
            overview = await self.post("/api/overview", {"query": "能量守恒", "phase": "高中", "ids": [21]})
            self.assertEqual(overview.status_code, 200, overview.text)
            self.assertEqual(overview.json()["provider"], "OpenAI")
            payload = {"query": "能量守恒", "user_message": "能量去了哪里", "phase": "高中", "ids": [21]}
            follow_up = await self.post("/api/chat", payload)
            self.assertEqual(follow_up.status_code, 200, follow_up.text)
            self.assertEqual(follow_up.json()["provider"], "OpenAI")
            again = await self.post("/api/chat", payload)
            self.assertEqual((again.json()["cached"], again.json()["provider"]), (True, "OpenAI"))
            self.assertEqual(len(self.calls), 2)
            await self.guard.drain_logs()
            served = [(row["kind"], row["provider"]) for row in self.log_rows() if row["id"] > last_id and row["upstream_called"]]
            self.assertEqual(served, [("overview", "OpenAI"), ("chat", "OpenAI")])
        finally:
            await self.guard.drain_logs()
            con = sqlite3.connect(main.DB_PATH)
            try:
                con.execute("DELETE FROM ai_chat_logs WHERE id > ?", (last_id,))
                con.commit()
            finally:
                con.close()
            self.guard.budget = saved_budget
            self.guard._status_budget = None
            budget_dir.cleanup()

    async def test_synthesis_lane_request_shape_and_label(self):
        """Overview and follow-ups ask the gateway's synthesis lane once this site has a caller identity;
        without one (the test default) they stay plain chat. The label says who actually answered."""
        self.assertFalse(main.AI_SYNTHESIS_AVAILABLE)
        seen = []

        def handler(request):
            seen.append(request)
            pool = "claude_credit_pool" if len(seen) == 1 else "google_primary_pool"
            return httpx.Response(200, json={"answer": "整合", "source_api_provider_pool": pool, "model": "claude-sonnet-5-5" if len(seen) == 1 else "gemini-3.6-flash"})

        real_post = main.ai_guard.post_upstream
        captured = []

        async def patched(url, payload, headers, **kwargs):
            captured.append(kwargs)
            return await real_post(url, payload, headers, transport=httpx.MockTransport(handler), **kwargs)

        saved = (main.AI_SYNTHESIS_AVAILABLE, main.AI_INTERNAL_TOKEN, main.AI_SERVICE_PROJECT)
        main.ai_guard.post_upstream = patched
        main.AI_SYNTHESIS_AVAILABLE, main.AI_INTERNAL_TOKEN, main.AI_SERVICE_PROJECT = True, "caller-token-fixture", "sun.bdfz.net"
        try:
            first = await main._call_ai_service("PROMPT", task_type="synthesis")
            second = await main._call_ai_service("PROMPT", task_type="synthesis")
            plain = await main._call_ai_service("PROMPT")
        finally:
            main.ai_guard.post_upstream = real_post
            main.AI_SYNTHESIS_AVAILABLE, main.AI_INTERNAL_TOKEN, main.AI_SERVICE_PROJECT = saved
        self.assertEqual((first["provider"], second["provider"], plain["provider"]), ("Claude", "Gemini（备用）", "Gemini"))
        body = json.loads(seen[0].content)
        self.assertEqual(body, {"contents": [{"role": "user", "parts": [{"text": "PROMPT"}]}],
                                "generationConfig": {"maxOutputTokens": main.AI_SYNTHESIS_MAX_OUTPUT_TOKENS}, "taskType": "synthesis"})
        self.assertEqual((seen[0].headers["x-task-type"], seen[0].headers["x-project-name"], seen[0].headers["x-internal-token"]),
                         ("synthesis", "sun.bdfz.net", "caller-token-fixture"))
        self.assertEqual(json.loads(seen[2].content)["taskType"], main.AI_SERVICE_TASK_TYPE)
        self.assertEqual((captured[0]["deadline_sec"], captured[0]["hard_max_sec"]), (65.0, 65.0))
        self.assertEqual((captured[2]["deadline_sec"], captured[2]["hard_max_sec"]), (30.0, 30.0))
        # The two builders that write from retrieved excerpts ask for the lane; dictionary and 真题 do not.
        # Own budget file: test_real_app_flow spends the shared one.
        saved_budget = self.guard.budget
        budget_dir = tempfile.TemporaryDirectory()
        self.guard.budget = main.ai_guard.BudgetStore(Path(budget_dir.name) / "budget.sqlite3")
        self.guard._status_budget = None
        try:
            session = await self.client.post("/api/ai/session", headers=HEADERS, content=b"{}")
            self.assertEqual(session.status_code, 200)
            chat = await self.post("/api/chat", {"query": "牛顿第二定律", "user_message": "车道", "phase": "高中", "ids": [11, "supp:443409c8d697fbf3"]})
            dict_chat = await self.post("/api/dict/chat", {"headword": "之", "user_message": "车道"})
            self.assertEqual((chat.status_code, dict_chat.status_code), (200, 200), chat.text + dict_chat.text)
            self.assertEqual(self.upstream_kwargs[-2:], [{"task_type": "synthesis"}, {}])
            self.assertEqual(CHAT_IDS_SEEN[-1], [11, "supp:443409c8d697fbf3"], "the overview ids reach the follow-up context")
        finally:
            await self.guard.drain_logs()
            con = sqlite3.connect(main.DB_PATH)
            try:
                con.execute("DELETE FROM ai_chat_logs WHERE user_message = '' AND query = '' AND kind IN ('chat', 'dict') AND message_len = 2")
                con.commit()
            finally:
                con.close()
            self.guard.budget = saved_budget
            self.guard._status_budget = None
            budget_dir.cleanup()

    async def test_old_client_on_the_real_app(self):
        """A page still running the 035d2d4 script (no client marker) against the real app."""
        chat = await self.client.post("/api/chat", headers=OLD_CLIENT_HEADERS, content=json.dumps({"query": "牛顿第二定律", "user_message": "x", "history": []}).encode())
        self.assertEqual((chat.status_code, chat.json()), (200, LEGACY["chat"]["body"]))
        context = await self.client.post("/api/chat/context", headers=OLD_CLIENT_HEADERS, content=b"{}")
        self.assertEqual((context.status_code, context.json()), (200, LEGACY["context"]["body"]))
        dict_chat = await self.client.post("/api/dict/chat", headers=OLD_CLIENT_HEADERS, content=b'{"headword":"x","user_message":"y"}')
        self.assertEqual((dict_chat.status_code, dict_chat.json()), (200, LEGACY["dict"]["body"]))
        link = await self.client.get("/api/gaokao/link?question_id=12&limit=5", headers={"Sec-Fetch-Site": "same-origin", "Referer": ORIGIN + "/"})
        self.assertEqual((link.status_code, link.json()), (410, LEGACY["gaokao_link"]["body"]))
        self.assertEqual((self.calls, self.context_calls), ([], 0))
        self.assertEqual(self.guard.status()["budget"]["count"], self.budget_before)

    async def test_no_model_was_loaded(self):
        self.assertFalse(main.FAISS_AVAILABLE)
        for name in ("faiss_index", "supplemental_faiss_index", "embedder", "reranker"):
            self.assertIsNone(getattr(main, name), name)

    async def test_served_pages_and_assets(self):
        for page, script in (("/", "assets/app.js"), ("/dict.html", "assets/dict.js")):
            html = (await self.client.get(page)).text
            self.assertLess(html.index("assets/ai-client.js"), html.index(script))
        # r49: the former 初中 pages redirect to the merged pages, keep their query and preselect 初中 on the search view
        for page, expected in (("/chuzhong.html", "/?stage=%E5%88%9D%E4%B8%AD"),
                               ("/chuzhong.html?view=pdf&edition=cn-x&p=3", "/?view=pdf&edition=cn-x&p=3"),
                               ("/chuzhong-dict.html?q=%E4%B9%8B", "/dict.html?q=%E4%B9%8B&stage=%E5%88%9D%E4%B8%AD")):
            response = await self.client.get(page, follow_redirects=False)
            self.assertEqual(response.status_code, 302, page)
            self.assertEqual(response.headers["location"], expected, page)
        client_js = await self.client.get("/assets/ai-client.js")
        self.assertEqual(client_js.status_code, 200)
        self.assertIn("window.SunAI", client_js.text)

    async def test_upstream_headers_and_single_attempt(self):
        """The real _call_ai_service, pointed at a mock transport: one POST, server-side credentials only."""
        seen = []

        def handler(request):
            seen.append(request)
            return httpx.Response(200, json={"answer": "好", "model": main.AI_SERVICE_MODEL})

        real_post = main.ai_guard.post_upstream

        async def patched(url, payload, headers, **kwargs):
            return await real_post(url, payload, headers, transport=httpx.MockTransport(handler), **kwargs)

        main.ai_guard.post_upstream = patched
        try:
            self.assertEqual(await main._call_ai_service("PROMPT"), {"answer": "好", "provider": main.AI_SERVICE_LABEL})
        finally:
            main.ai_guard.post_upstream = real_post
        self.assertEqual(len(seen), 1)
        body = json.loads(seen[0].content)
        self.assertEqual(body["prompt"], "PROMPT")
        self.assertEqual(seen[0].headers["origin"], main.AI_SERVICE_ORIGIN)
        self.assertEqual((main.AI_GUARD_CONFIG.retries, main.AI_SERVICE_RETRIES), (0, 0))
        self.assertLessEqual(main.AI_GUARD_CONFIG.upstream_deadline_sec, 30.0)


sys.path.insert(0, str(Path(__file__).resolve().parent))
import ai_test_timeout  # noqa: E402

ai_test_timeout.protect(globals())

if __name__ == "__main__":
    unittest.main()
