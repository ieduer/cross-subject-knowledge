import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';

const source = readFileSync(new URL('../frontend/assets/dialog.js', import.meta.url), 'utf8');
const topic = ['search', '风', '初中', '', 'book:甲', 'relevance', false];
const reply = text => ({ role: 'assistant', content: text, kind: 'chat', followups: [], sources: [{ id: 23, snippet: '原文' }] });
const account = 'b'.repeat(64);
const clone = x => JSON.parse(JSON.stringify(x));

function page({ owner = account, rows = [], tab = new Map(), mode = 'search', result, pending = [],
    delay = callback => callback() } = {}) {
    const window = new EventTarget(), document = new EventTarget(), input = new EventTarget();
    const elements = {};
    let cleared = false;
    const reads = [];
    document.readyState = 'complete';
    document.getElementById = id => elements[id] ||= Object.assign(new EventTarget(), { classList: {
        add() { elements[id].hidden = true; }, remove() { elements[id].hidden = false; },
    } });
    window.BdfzIdentity = {
        async createLearningRecorder({ siteKey }) {
            assert.equal(siteKey, 'sun');
            if (!owner) throw Object.assign(new Error(), { status: 401 });
            const scope = owner;
            return {
                scope, pending: async () => pending, flush: async () => {}, close() {},
                async record(operation) {
                    assert.equal(owner, scope);
                    rows.push(clone({ ...operation, scope, siteKey }));
                }
            };
        },
        async api(path) {
            if (path.endsWith('?context=1')) return { scope: owner };
            assert.match(path, /^\/api\/learning-operations\?siteKey=sun&limit=100&after=\d+$/);
            const cursor = Number(path.split('after=')[1]);
            const own = rows.filter(op => op.scope === owner);
            return { ok: true, items: own.slice(cursor, cursor+1).map(operation =>
                ({ operation, scoringEligibility: 'record_only' })), nextCursor: own.length > cursor+1 ? cursor+1 : null };
        },
    };
    window.SunAI = { ask(path, data) {
        reads.push(path);
        assert.equal(path, '/api/ai/result');
        assert.deepEqual(Object.keys(data), ['receipt']);
        return { promise: Promise.resolve(result) };
    } };
    const sessionStorage = { getItem: key => tab.get(key) ?? null, setItem: (k,v) => tab.set(k,v), removeItem: k => tab.delete(k) };
    vm.runInNewContext(source, { window, document, crypto, AbortSignal, sessionStorage, setTimeout: delay });
    const dialog = window.SunDialog.attach(mode, input, () => { cleared = true; });
    return { dialog, input, tab, rows, reads, window, document, elements, switchOwner(value) { owner = value; }, cleared: () => cleared };
}

function startup(mode, outcomes, delay) {
    const p = page({ mode, delay });
    const calls = [];
    const api = p.window.BdfzIdentity.api;
    p.window.BdfzIdentity.api = async (path, options) => {
        calls.push(path);
        if (!path.endsWith('?context=1')) return api(path);
        assert.ok(options.signal);
        const next = outcomes.shift();
        if (next instanceof Error) throw next;
        return { scope:next };
    };
    return { ...p, calls };
}

const unavailable = (status = 503) => Object.assign(new Error('offline'), { status });
const tick = () => new Promise(resolve => setImmediate(resolve));
const context = '/api/learning-operations?context=1';
const journal = '/api/learning-operations?siteKey=sun&limit=100&after=0';

for (const mode of ['search', 'dict']) {
    test(mode + ': a guest can save the next turn on the same page without importing guest content', async () => {
        const p = page({ mode, owner: '' });
        const localTopic = mode === 'dict' ? ['dict', '之', '', '', '', '', false] : topic;
        await p.dialog.ready;
        p.window.BdfzIdentity.getSession = async () => ({ authenticated: true });
        assert.equal(p.dialog.open(localTopic).length, 0);
        assert.equal(p.dialog.begin(mode, 'anonymous'), null);
        p.input.value = 'new turn';
        p.switchOwner(account);
        p.window.dispatchEvent(new Event('focus'));
        await tick();
        assert.equal(p.input.value, 'new turn');
        assert.equal(p.rows.length, 0);
        assert.equal(await p.dialog.verify(), true);
        const ticket = p.dialog.begin(mode, p.input.value);
        assert.ok(ticket);
        await Promise.all([p.dialog.commit(ticket, reply('done')), p.dialog.commit(ticket, reply('done'))]);
        assert.equal(p.rows.length, 1);
        assert.equal(p.rows[0].scope, account);
        assert.equal(p.rows[0].operationId, ticket.operationId);
        assert.equal(p.rows[0].content.question, 'new turn');
        assert.equal(p.rows[0].parentOperationId, null);
    });
}

test('a refused save waits for authentication and never flushes to a switched owner', async () => {
    const p = page();
    await p.dialog.ready;
    const identity = p.window.BdfzIdentity;
    let onState, checks = 0, flushes = 0;
    const initial = identity.createLearningRecorder;
    identity.createLearningRecorder = async options => {
        onState = options.onState;
        assert.equal(options.events, null);
        const recorder = await initial(options);
        recorder.flush = async () => { flushes++; };
        return recorder;
    };
    const dialog = p.window.SunDialog.attach('search', p.input, () => {});
    await dialog.ready;
    const originalApi = identity.api;
    identity.api = async (...args) => { checks++; return originalApi(...args); };
    onState({ status: 'needs_attention', code: 'authentication_required' });
    assert.equal(p.elements.app.hidden, true);
    assert.equal(p.elements['dialog-retry'].disabled, false);
    identity.getSession = async () => ({ authenticated: false });
    assert.equal(await dialog.verify(), false);
    assert.equal(checks, 0);
    assert.equal(flushes, 0);
    identity.getSession = async () => ({ authenticated: true });
    p.switchOwner('f'.repeat(64));
    assert.equal(await dialog.verify(), false);
    assert.equal(checks, 1);
    assert.equal(p.elements.app.hidden, true);
    assert.equal(flushes, 0);
    assert.equal(dialog.begin('chat', 'new'), null);
});

test('identity checks after suspension ignore an earlier guest login result', async () => {
    const p = page({ owner: '' });
    await p.dialog.ready;
    p.dialog.open(topic);
    let complete;
    p.window.BdfzIdentity.getSession = () => new Promise(resolve => { complete = resolve; });
    const old = p.dialog.verify();
    p.window.dispatchEvent(new Event('pagehide'));
    p.switchOwner(account);
    p.window.BdfzIdentity.getSession = async () => ({ authenticated: true });
    const resumed = await p.dialog.verify();
    complete({ authenticated: true });
    assert.equal(await old, false);
    assert.equal(resumed, true);
    assert.equal(p.rows.length, 0);
    assert.ok(p.dialog.begin('chat', 'new'));
});

test('a guest who is still anonymous never opens a protected journal on return', async () => {
    const p = page({ owner: '' });
    await p.dialog.ready;
    p.dialog.open(topic);
    let protectedReads = 0;
    p.window.BdfzIdentity.getSession = async () => ({ authenticated: false });
    p.window.BdfzIdentity.createLearningRecorder = async () => { protectedReads++; throw unavailable(401); };
    p.window.dispatchEvent(new Event('focus'));
    await tick();
    assert.equal(await p.dialog.verify(), true);
    assert.equal(protectedReads, 0);
    assert.equal(p.dialog.begin('chat', 'anonymous'), null);
});

test('an identity switch while upgrading a guest page refuses capture', async () => {
    const p = page({ owner: '' });
    await p.dialog.ready;
    p.dialog.open(topic);
    p.switchOwner(account);
    p.window.BdfzIdentity.getSession = async () => ({ authenticated: true });
    p.window.BdfzIdentity.api = async () => ({ scope: 'f'.repeat(64) });
    assert.equal(await p.dialog.verify(), false);
    assert.equal(p.cleared(), true);
    assert.equal(p.dialog.begin('chat', 'private'), null);
    assert.equal(p.rows.length, 0);
});

for (const mode of ['search', 'dict']) {
    test(mode + ': an expired journal read stops later checks until reload', async () => {
        const p = page({ mode });
        const calls = [];
        p.window.BdfzIdentity.api = async path => {
            calls.push(path);
            throw unavailable(401);
        };
        await p.dialog.ready;
        p.window.dispatchEvent(new Event('focus'));
        p.window.dispatchEvent(new Event('blur'));
        p.window.dispatchEvent(new Event('focus'));
        await tick();
        assert.deepEqual(calls, [journal]);
        assert.equal(p.cleared(), true);
        assert.equal(p.elements.app.hidden, true);
        assert.equal(p.elements['dialog-retry'].disabled, false);
        assert.equal(await p.dialog.verify(), false);
        assert.deepEqual(p.rows, []);
        assert.deepEqual(p.reads, []);
    });

    test(mode + ': recover one interrupted startup context without replaying the journal', async () => {
        for (const failure of [unavailable(), new TypeError('network'), new DOMException('timeout', 'TimeoutError')]) {
            const p = startup(mode, [failure, account]);
            await tick();
            assert.deepEqual(p.calls, [journal, context, context]);
            await p.dialog.ready;
            assert.equal(p.elements.app.hidden, false);
            assert.equal(p.cleared(), false);
            assert.deepEqual(p.reads, []);
            assert.deepEqual(p.rows, []);
        }
    });
}

test('startup stays covered after two failures and never retries an explicit refusal or a foreground read', async () => {
    for (const status of [401,403,429]) {
        const p = startup('search', [unavailable(status), account]);
        await tick();
        assert.deepEqual(p.calls, [journal, context]);
        assert.equal(p.elements.app.hidden, true);
    }
    const p = startup('dict', [unavailable(), unavailable(), account, unavailable(), account]);
    await tick();
    assert.deepEqual(p.calls, [journal, context, context]);
    assert.equal(p.elements['dialog-retry'].disabled, false);
    p.elements['dialog-retry'].dispatchEvent(new Event('click'));
    await p.dialog.ready;
    p.window.dispatchEvent(new Event('focus'));
    await tick();
    assert.equal(p.calls.length, 5);
    assert.equal(p.elements.app.hidden, true);
});

test('logout, suspension and account switch win over delayed startup checks', async () => {
    for (const event of ['bdfz:session-invalidated','pagehide']) {
        const callbacks = [];
        const p = startup('search', [unavailable(), account], callback => callbacks.push(callback));
        await tick();
        p.window.dispatchEvent(new Event(event));
        callbacks.shift()();
        await tick();
        assert.deepEqual(p.calls, [journal, context]);
        assert.equal(p.elements.app.hidden, true);
    }
    const p = startup('dict', [unavailable(), 'c'.repeat(64)]);
    await tick();
    assert.equal(p.cleared(), true);
    assert.equal(p.elements.app.hidden, true);
});

test('an interrupted identity check covers both readers without dropping drafts or replaying AI', async () => {
    for (const mode of ['search', 'dict']) {
        const p = page({ mode });
        await p.dialog.ready;
        const key = [mode, ...topic.slice(1)];
        p.dialog.open(key);
        await p.dialog.commit(p.dialog.begin('chat', '上文'), reply('已保存'));
        p.input.value = '未发送';
        p.input.dispatchEvent(new Event('input'));
        const api = p.window.BdfzIdentity.api;
        p.window.BdfzIdentity.api = async () => { throw Object.assign(new Error(), { status: 503 }); };
        p.document.hidden = true;
        p.document.dispatchEvent(new Event('visibilitychange'));
        assert.equal(p.elements.app.hidden, true);
        p.document.hidden = false;
        p.window.dispatchEvent(new Event('focus'));
        assert.equal(await p.dialog.verify(), false);
        assert.equal(p.dialog.begin('chat', '不应提交'), null);
        assert.equal(p.cleared(), false);
        assert.equal(p.elements['dialog-retry'].disabled, false);
        p.window.BdfzIdentity.api = api;
        p.elements['dialog-retry'].dispatchEvent(new Event('click'));
        assert.equal(await p.dialog.verify(), true);
        assert.equal(p.elements.app.hidden, false);
        assert.equal(p.input.value, '未发送');
        assert.equal(p.dialog.open(key).at(-1).content, '已保存');
        assert.equal(p.rows.length, 1);
        assert.deepEqual(p.reads, []);
    }
});

test('a late check cannot uncover the previous account and a rejected session stays closed', async () => {
    const p = page();
    await p.dialog.ready;
    p.dialog.open(topic);
    let settle;
    p.window.BdfzIdentity.api = () => new Promise(resolve => { settle = resolve; });
    const old = p.dialog.verify();
    await Promise.resolve();
    p.window.dispatchEvent(new Event('pagehide'));
    settle({ scope: account });
    assert.equal(await old, false);
    assert.equal(p.elements.app.hidden, true);
    p.window.BdfzIdentity.api = async () => { throw Object.assign(new Error(), { status: 401 }); };
    assert.equal(await p.dialog.verify(), false);
    assert.equal(p.cleared(), true);
    p.window.BdfzIdentity.api = async () => ({ scope: account });
    assert.equal(await p.dialog.verify(), false);
    assert.equal(p.elements.app.hidden, true);
});

test('full questions, answers and sources survive reload and a fresh login, drafts stay in the original tab', async () => {
    const p = page();
    await p.dialog.ready;
    p.dialog.open(topic);
    const first = reply('长'.repeat(5000) + '原文末尾');
    await p.dialog.commit(p.dialog.begin('overview', ''), first);
    await p.dialog.commit(p.dialog.begin('chat', '上文如何解释？'), reply('第二答'));
    assert.equal(p.rows[1].parentOperationId, p.rows[0].operationId);
    assert.ok(!JSON.stringify(p.rows).includes('receipt'));
    p.input.value = '尚未发送';
    p.input.dispatchEvent(new Event('input'));
    for (const tab of [p.tab, new Map()]) {
        const next = page({ rows: p.rows, tab });
        await next.dialog.ready;
        assert.deepEqual(clone(next.dialog.latest('')), topic);
        assert.deepEqual(clone(next.dialog.open(topic)), [first, {role:'user', content:'上文如何解释？'}, reply('第二答')]);
        assert.equal(next.input.value, tab === p.tab ? '尚未发送' : '');
        assert.equal((await next.dialog.recover()).length, 0);
        assert.equal(next.reads.length, 0);
        for (const [index, other] of [[1,'云'],[2,'高中'],[3,'物理'],[4,'book:乙'],[5,'images'],[6,true]]) {
            const changed = topic.slice(); changed[index] = other;
            assert.equal(next.dialog.open(changed).length, 0);
            assert.equal(next.input.value, '');
        }
    }
    const other = page({ rows:p.rows, tab:p.tab, owner:'a'.repeat(64) });
    await other.dialog.ready;
    assert.equal(other.dialog.latest(''), null);
    assert.equal(other.dialog.open(topic).length, 0);
    assert.equal(other.input.value, '');
    p.switchOwner('c'.repeat(64));
    assert.equal(await p.dialog.verify(), false);
    assert.ok(p.cleared());
    assert.equal(p.input.value, '');
    assert.equal(p.dialog.latest(''), null);
});

test('reload checks an unsettled dispatch exactly once without starting a generation', async () => {
    const p = page();
    await p.dialog.ready;
    p.dialog.open(topic);
    p.dialog.begin('chat', '问题');
    const missing = page({ tab:p.tab });
    await missing.dialog.ready;
    missing.dialog.open(topic);
    const uncertain = await missing.dialog.recover();
    assert.equal(uncertain[1].isError, true);
    assert.equal(missing.rows.length, 0);
    assert.deepEqual(missing.reads, ['/api/ai/result']);
    const next = page({ tab:p.tab, result:{ answer:'晚到的回答' } });
    await next.dialog.ready;
    next.dialog.open(topic);
    const answers = await next.dialog.recover(data => reply(data.answer));
    assert.equal(answers[1].content, '晚到的回答');
    assert.equal(next.rows.length, 1);
    assert.deepEqual(next.reads, ['/api/ai/result']);
    assert.equal((await next.dialog.recover()).length, 0);
    assert.equal(next.reads.length, 1);
});

test('dictionary, anonymous pages and switched contexts keep separate state', async () => {
    const p = page({mode:'dict'});
    const word = ['dict','之','初中','','','',false];
    await p.dialog.ready;
    p.dialog.open(word);
    const ticket = p.dialog.begin('dict', '解释');
    p.dialog.reset();
    p.dialog.open([...word.slice(0,2),'高中',...word.slice(3)]);
    await p.dialog.commit(ticket, reply('晚到'));
    assert.equal(p.rows.length, 0);
    p.dialog.open(word);
    await p.dialog.commit(p.dialog.begin('dict','解释'), {role:'assistant', content:'字词答复'});
    const next = page({ mode:'dict', rows:p.rows });
    await next.dialog.ready;
    assert.equal(next.dialog.open(word)[1].content, '字词答复');
    next.window.dispatchEvent(new Event('bdfz:session-invalidated'));
    assert.ok(next.cleared());
    const guest = page({ owner:'', rows:p.rows, tab:p.tab, mode:'dict' });
    await guest.dialog.ready;
    assert.equal(guest.dialog.latest(''), null);
    assert.equal(guest.dialog.open(word).length, 0);
    assert.equal(guest.dialog.begin('dict','问题'), null);
});

test('a stale tab cannot replace a longer chain, including a turn still in the outbox', async () => {
    const p = page();
    await p.dialog.ready;
    p.dialog.open(topic);
    await p.dialog.commit(p.dialog.begin('overview',''), reply('导读'));
    const stale = page({ rows:p.rows });
    await stale.dialog.ready;
    stale.dialog.open(topic);
    for (const q of ['第二','第三','第四']) await p.dialog.commit(p.dialog.begin('chat',q), reply(q + '答'));
    const latest = p.rows.pop();
    await stale.dialog.commit(stale.dialog.begin('chat','另一分支'),reply('较短分支'));
    const next = page({rows:p.rows,pending:[{operation:latest}]});
    await next.dialog.ready;
    assert.equal(next.dialog.open(topic).at(-1).content, '第四答');
});
