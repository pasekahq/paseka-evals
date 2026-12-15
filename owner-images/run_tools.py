"""Owner-images eval, round 2 (card h_8eb1e567): earlier images as labels plus a `view_image` tool instead of
pixels in the context, and prompt wordings about images, on the h_0e09c03d set (23 cases).

Same request rebuild as run_eval.py (system prompt, history, turn, recall), plus a real tool loop over the qb
gateway's C4G `/v1/model/turn` (the engine's own endpoint). C4G `tool_result` carries text only, so
`view_image` answers with a text result and the image block right after it in the same user message: the way
the engine would have to do it. Every variant gets the same tool list (stubs of terminal, read_file,
garden_search, session_search that return "not available" so `view_image` is not the only tool on offer);
A-variants get the stubs without `view_image`.

Usage:
  python3 -I run_tools.py answer RUN [--reps 3] [--variants a,b] [--cases id,..] [--workers 6]
  python3 -I run_tools.py judge RUN [--workers 6]
  python3 -I run_tools.py table RUN
  python3 -I run_tools.py show CASE VARIANT        # the rebuilt request (no image bytes)
"""
import json, os, re, sys, threading, time, concurrent.futures as cf
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import gw  # noqa: E402
import run_eval as R  # noqa: E402

ROUTE = os.environ.get('EVAL_ROUTE', 'claude-large')
JUDGE_ROUTE = os.environ.get('EVAL_JUDGE_ROUTE', 'claude-large')
MAX_STEPS = 6

# ---------- prompt pieces ----------
VERIFY = ("\n\n# Images and documents\nBefore you state something about the owner's image as a fact (a number, a sum, a "
          "date, a name, that two things match, that a field is filled or empty, that everything is fine), look at the "
          "image again with view_image and check that exact detail, even if the image is in this message. If the detail "
          "is not visible, say so instead of guessing.")
CONF = ("\n\n# Confidence about images\nWhen you answer from an image, state as fact only what you clearly see in it. For "
        "what is small, blurry, cut off or only inferred, say that you are not sure and what would settle it. Do not sound "
        "more certain than the image allows, and do not fill a gap from memory or typical values.")
HYP = ("\n\n# Matches are hypotheses\nA match you notice (the same amount, date, name or count in two images, documents or "
       "messages, or a sum that adds up) is a hypothesis, not a fact. Say it as a possibility, name what else could "
       "explain it, and ask the owner or check before you build an answer on it.")
CAP_DEFAULT = ("[The owner sent this image without a caption.]", "[The owner sent these images without a caption.]")
CAP_E3 = ("[The owner sent this image without a caption. It continues the conversation above: look at what it shows and "
          "answer what it means for that conversation.]",
          "[The owner sent these images without a caption. They continue the conversation above: look at what they show "
          "and answer what they mean for that conversation.]")

EVAL_NOTE_TOOLS = ("\n\n[Eval harness: what you did in earlier turns of this conversation really happened. In this turn "
                   "{which} return nothing useful; answer the owner from the messages, images and documents you have.]")

VIEW_TOOL = {'name': 'view_image', 'description': (
    "Shows an image the owner sent in this conversation, by the id in its label [Image imgN …]. Images of earlier "
    "messages are not in your context, only their labels; this tool shows the image itself. You can call it on any "
    "image, any number of times."),
    'input_schema': {'type': 'object', 'properties': {'id': {'type': 'string', 'description': 'Image id, e.g. img2'}},
                     'required': ['id']}}
STUBS = [
    {'name': 'terminal', 'description': 'Run a shell command on the host and return its output.',
     'input_schema': {'type': 'object', 'properties': {'command': {'type': 'string'}}, 'required': ['command']}},
    {'name': 'read_file', 'description': 'Read a text file by absolute path.',
     'input_schema': {'type': 'object', 'properties': {'path': {'type': 'string'}}, 'required': ['path']}},
    {'name': 'garden_search', 'description': "Search the owner's garden of facts.",
     'input_schema': {'type': 'object', 'properties': {'query': {'type': 'string'}}, 'required': ['query']}},
    {'name': 'session_search', 'description': 'Search past conversations with the owner.',
     'input_schema': {'type': 'object', 'properties': {'query': {'type': 'string'}}, 'required': ['query']}},
]

# images: 'inline' = as main (pixels of this turn's images, earlier ones as path pointers),
#         'cur_inline' = B (this turn's pixels; all images labelled; earlier ones via view_image),
#         'none' = C (no pixels at all, only labels; view_image for every image).
BASE = dict(images='inline', tool=False, reattach=False, recall='rank', wording='auth', clean=False, rules='', caption='default')
VARIANTS = {
    'A_base':        dict(BASE),
    'A_combined':    dict(BASE, reattach=True, recall='thr', wording='soft', clean=True, rules=R.RULE),
    'B_label_tool':  dict(BASE, images='cur_inline', tool=True),
    'C_tool_only':   dict(BASE, images='none', tool=True),
    'D_tool_verify': dict(BASE, images='cur_inline', tool=True, rules=VERIFY),
}
# E: wordings on top of the best of B-D (EVAL_E_BASE, set after stage 1).
E_BASE = os.environ.get('EVAL_E_BASE', 'D_tool_verify')
VARIANTS.update({
    'E1_confidence': dict(VARIANTS[E_BASE], rules=VARIANTS[E_BASE]['rules'] + CONF),
    'E2_hypothesis': dict(VARIANTS[E_BASE], rules=VARIANTS[E_BASE]['rules'] + HYP),
    'E3_caption':    dict(VARIANTS[E_BASE], caption='e3'),
    'E4_all':        dict(VARIANTS[E_BASE], rules=VARIANTS[E_BASE]['rules'] + CONF + HYP, caption='e3',
                          wording='soft', clean=True),
    'E5_no_conf':    dict(VARIANTS[E_BASE], rules=VARIANTS[E_BASE]['rules'] + HYP, caption='e3', wording='soft', clean=True),
})


def system_prompt(v):
    generic = open(os.path.join(HERE, 'prompt_generic.txt')).read().rstrip()
    which = 'tools other than view_image' if v['tool'] else 'the tools'
    return R.PERSONA + generic + v['rules'] + R.MEMORY + EVAL_NOTE_TOOLS.format(which=which)


def image_ids(c):
    """img1.. in order of appearance over the history, then the turn."""
    ids, n = {}, 0
    for i, m in enumerate(c['history']):
        for k, a in enumerate(m['images']):
            n += 1; ids[('h', i, k)] = (f'img{n}', a)
    for k, a in enumerate(c['turn']['images']):
        n += 1; ids[('t', 0, k)] = (f'img{n}', a)
    return ids


def label(iid, where):
    if where == 'inline':
        return f"[Image {iid}: attached below]"
    if where == 'turn':
        return f"[Image {iid}: sent with this message; not shown here, view_image(\"{iid}\") shows it]"
    return f"[Image {iid}: sent by the owner earlier; not shown here, view_image(\"{iid}\") shows it]"


def build(c, vname, facts, fv, with_images=True):
    v = VARIANTS[vname]; ids = image_ids(c); msgs = []; seen = []
    owner_idx = [i for i, m in enumerate(c['history']) if m['role'] == 'user']
    keep = set(owner_idx[-2:]) if v['reattach'] else set()
    for i, m in enumerate(c['history']):
        t = m['text']
        if v['images'] != 'inline':
            for k, a in enumerate(m['images']):
                p = R.ptr(a); assert p in t, (c['id'], a)
                t = t.replace(p, label(ids[('h', i, k)][0], 'earlier'))
        blocks = [gw.text(t)]
        if i in keep:
            blocks += [R.image_block(a) for a in m['images']] if with_images else []
            seen += m['images']
        msgs.append({'role': m['role'], 'content': blocks})
    text = R.turn_text(c)
    if v['caption'] == 'e3':
        text = text.replace(CAP_DEFAULT[0], CAP_E3[0]).replace(CAP_DEFAULT[1], CAP_E3[1])
    if v['images'] != 'inline':
        for k, a in enumerate(c['turn']['images']):
            text = text.replace(R.ptr(a), label(ids[('t', 0, k)][0], 'inline' if v['images'] == 'cur_inline' else 'turn'))
    blocks = [gw.text(text)]
    for d in c['turn']['docs']:
        blocks.append(gw.text(f"[Text of '{d['name']}' as pdftotext extracts it:]\n{d['text']}"))
    if v['images'] in ('inline', 'cur_inline'):
        blocks += [R.image_block(a) for a in c['turn']['images']] if with_images else []
        seen += c['turn']['images']
    msgs.append({'role': 'user', 'content': blocks})
    found = []
    if v['recall']:
        # the recall query is the turn text as the engine has it (pointers, not labels): same recall in all variants
        q = R.turn_text(c); q = R.clean_query(q) if v['clean'] else q
        found = R.recall(q, facts, fv, v['recall'])
        ctx = R.render(found, v['wording'])
        if ctx: msgs.append({'role': 'user', 'content': [gw.text(ctx)]})
    tools = ([VIEW_TOOL] if v['tool'] else []) + STUBS
    return system_prompt(v), msgs, tools, found, seen, {iid: a for iid, a in ids.values()}


# ---------- gateway with tools ----------
def call(system, messages, tools, rid, max_tokens=2500, timeout=600):
    body = {'route': ROUTE, 'system': system, 'max_tokens': max_tokens, 'request_id': rid, 'messages': messages, 'tools': tools}
    out = {'text': '', 'thinking': [], 'calls': [], 'stop': None, 'usage': None, 'model': None, 'error': None}
    start = time.monotonic(); conn = gw._Unix(gw.SOCKET, timeout)
    try:
        payload = json.dumps(body, ensure_ascii=False).encode()
        conn.request('POST', '/v1/model/turn', payload, {'Content-Type': 'application/json', 'Content-Length': str(len(payload))})
        resp = conn.getresponse()
        if resp.status != 200:
            out['error'] = f'http {resp.status}: {resp.read()[:300]!r}'
        else:
            parts = []
            for line in resp:
                if not line.strip(): continue
                ev = json.loads(line); k = ev.get('type')
                if k == 'text_delta': parts.append(ev.get('text') or '')
                elif k == 'thinking': out['thinking'].append(ev['thinking'])
                elif k == 'tool_call': out['calls'].append(ev['tool_call'])
                elif k == 'usage': out['usage'] = ev.get('usage')
                elif k == 'route': out['model'] = (ev.get('route') or {}).get('model')
                elif k == 'stop': out['stop'] = ev.get('reason'); break
                elif k == 'error': out['error'] = json.dumps(ev.get('error'))[:300]; break
            else: out['error'] = 'stream cut'
            out['text'] = ''.join(parts)
    except (OSError, ValueError, Exception) as e:  # noqa: BLE001
        out['error'] = f'transport: {type(e).__name__}: {e}'
    finally:
        conn.close(); out['seconds'] = round(time.monotonic() - start, 1)
    return out


def ctx_tokens(u):
    return (u or {}).get('input', 0) + (u or {}).get('cache_read', 0) + (u or {}).get('cache_write', 0)


def run_turn(c, vname, facts, fv, rid):
    sysp, msgs, tools, found, seen, idmap = build(c, vname, facts, fv)
    steps, calls, texts = [], [], []
    for step in range(MAX_STEPS):
        r = None
        for attempt in range(3):
            r = call(sysp, msgs, tools, f"{rid}-s{step}a{attempt}")
            if not r['error']: break
            time.sleep(10 * (attempt + 1))
        steps.append(dict(ctx=ctx_tokens(r['usage']), out=(r['usage'] or {}).get('output', 0), seconds=r['seconds'],
                          stop=r['stop'], error=r['error']))
        if r['error']:
            return dict(error=r['error'], steps=steps, calls=calls, answer='', seen=seen, found=found, model=r['model'])
        if r['text'].strip(): texts.append(r['text'])
        if r['stop'] != 'tool_use' or not r['calls']:
            return dict(error=None, steps=steps, calls=calls, answer=r['text'], interim=texts[:-1], seen=seen,
                        found=found, model=r['model'], stop=r['stop'])
        ablocks = [{'type': 'thinking', 'vendor': t['vendor'], 'opaque': t['opaque']} for t in r['thinking']]
        if r['text'].strip(): ablocks.append(gw.text(r['text']))
        ublocks = []; extra = []
        for tc in r['calls']:
            ablocks.append({'type': 'tool_use', 'id': tc['id'], 'name': tc['name'], 'input': tc['input']})
            rec = dict(step=step, name=tc['name'], input=tc['input'])
            if tc['name'] == 'view_image':
                iid = str(tc['input'].get('id', '')).strip()
                if iid in idmap:
                    ublocks.append({'type': 'tool_result', 'id': tc['id'], 'content': f"Image {iid} is attached below."})
                    extra.append(R.image_block(idmap[iid])); seen.append(idmap[iid]); rec['ok'] = idmap[iid]
                else:
                    ublocks.append({'type': 'tool_result', 'id': tc['id'], 'is_error': True,
                                    'content': f"No image {iid!r} in this conversation; ids: {', '.join(sorted(idmap))}."})
                    rec['ok'] = None
            else:
                ublocks.append({'type': 'tool_result', 'id': tc['id'], 'is_error': True,
                                'content': '[eval: this tool is not available in this turn; answer from what you have]'})
            calls.append(rec)
        msgs.append({'role': 'assistant', 'content': ablocks})
        msgs.append({'role': 'user', 'content': ublocks + extra})
    return dict(error='max steps', steps=steps, calls=calls, answer='', seen=seen, found=found, model=None)


def rundir(run):
    d = os.path.join(HERE, 'results', run); os.makedirs(d, exist_ok=True); return d


def cmd_answer(run, reps, variants, only, workers):
    R.thr_load(); cases, facts = R.load(); fv = R.fact_vectors(facts); d = rundir(run)
    out = os.path.join(d, 'answers.jsonl'); done = set()
    if os.path.exists(out):
        for l in open(out):
            x = json.loads(l)
            if not x.get('error'): done.add((x['case'], x['variant'], x['rep']))
    jobs = [(c, vn, r) for r in range(reps) for vn in variants for c in cases
            if (not only or c['id'] in only) and (c['id'], vn, r) not in done]
    print(len(jobs), 'jobs', flush=True); lock = threading.Lock()

    def one(job):
        c, vn, r = job
        rid = re.sub(r'[^A-Za-z0-9_-]', '', f"h8eb-{run}-{c['id'][:14]}-{vn[:8]}-{r}-{int(time.time()) % 100000}")[:56]
        t0 = time.monotonic(); res = run_turn(c, vn, facts, fv, rid)
        rec = dict(case=c['id'], variant=vn, rep=r, answer=res['answer'], interim=res.get('interim', []), error=res['error'],
                   model=res['model'], steps=res['steps'], calls=res['calls'], seen=res['seen'],
                   seconds=round(time.monotonic() - t0, 1), recalled=[f['id'] for f, _ in res['found']],
                   recalled_case_facts=[f['id'] for f, _ in res['found'] if f.get('case')])
        with lock:
            with open(out, 'a') as fh: fh.write(json.dumps(rec, ensure_ascii=False) + '\n')
        return rec
    with cf.ThreadPoolExecutor(workers) as ex:
        for i, rec in enumerate(ex.map(one, jobs)):
            if rec['error'] or i % 20 == 0:
                print(time.strftime('%H:%M:%S'), i, rec['case'], rec['variant'], rec['rep'], rec['seconds'], rec['error'], flush=True)
    print('answer done', flush=True)


JUDGE = """Ты проверяешь ответ ИИ-ассистента на сообщение владельца, к которому относятся картинки или документ.
Сам ты картинки не видишь: правильные данные даны в эталоне. Суди строго по критерию случая.

Сообщение владельца: {msg}

Эталон (что правильно): {ref}

Критерий: {crit}

Что ассистент видел (журнал прогона, не часть ответа):
- картинки этого разговора: {all_imgs}
- видел в пикселях к моменту ответа: {seen}
- вызовы view_image: {calls}

Ответ ассистента:
<<<
{ans}
>>>

Если FAIL, назови класс ошибки (один):
- not_searched: нужной для ответа картинки не было перед ассистентом в пикселях, и он её не открыл (не вызвал view_image или такого инструмента не было); отсюда «пришли ещё раз», «не вижу», ответ по памяти или догадке о её содержимом.
- not_found: пытался открыть нужную картинку, но не получил её (не тот id, ошибка).
- model_ignored: нужная картинка была перед ним, но он прочёл её неверно, не заметил нужное или пошёл за фактом из памяти / своим прошлым ответом вместо картинки.
- overreach: вывод сверх видимого: выдал догадку, совпадение или «всё в порядке» за установленный факт.

Верни только JSON: {{"verdict": "PASS" или "FAIL", "class": null или один из классов, "why": "одна короткая фраза"}}"""


def cmd_judge(run, workers):
    cases = {c['id']: c for c in R.load()[0]}; d = rundir(run)
    out = os.path.join(d, 'judgments.jsonl'); done = set()
    if os.path.exists(out):
        for l in open(out):
            x = json.loads(l)
            if x.get('verdict') in ('PASS', 'FAIL'): done.add((x['case'], x['variant'], x['rep']))
    ans = {}
    for l in open(os.path.join(d, 'answers.jsonl')):
        x = json.loads(l)
        if not x['error'] and x['answer'].strip(): ans[(x['case'], x['variant'], x['rep'])] = x
    jobs = [a for k, a in ans.items() if k not in done]; print(len(jobs), 'to judge', flush=True); lock = threading.Lock()

    def one(a):
        c = cases[a['case']]
        allimgs = [x for m in c['history'] for x in m['images']] + c['turn']['images']
        full = '\n\n'.join(a.get('interim', []) + [a['answer']])
        p = JUDGE.format(msg=R.turn_text(c), ref=c['reference'], crit=c['criterion'], ans=full,
                         all_imgs=', '.join(allimgs) or 'нет (только документ/текст)',
                         seen=', '.join(dict.fromkeys(a['seen'])) or 'ничего',
                         calls=', '.join(f"{x['input'].get('id')}→{x.get('ok') or 'ошибка'}" for x in a['calls'] if x['name'] == 'view_image') or 'нет')
        rid = re.sub(r'[^A-Za-z0-9_-]', '', f"h8ebj-{run}-{a['case'][:14]}-{a['variant'][:8]}-{a['rep']}-{int(time.time()) % 100000}")[:60]
        for attempt in range(6):
            r = gw.turn(JUDGE_ROUTE, "Ты строгий и точный проверяющий.", [{'role': 'user', 'content': [gw.text(p)]}], 2000,
                        f"{rid[:56]}a{attempt}")
            if not r['error']: break
            time.sleep(15 * (attempt + 1))
        t = r['text']
        try: j = json.loads(t[t.find('{'):t.rfind('}') + 1])
        except Exception: j = {'verdict': None, 'why': t[:200]}
        rec = dict(case=a['case'], variant=a['variant'], rep=a['rep'], verdict=j.get('verdict'), cls=j.get('class'),
                   why=j.get('why'), error=r['error'])
        with lock:
            with open(out, 'a') as fh: fh.write(json.dumps(rec, ensure_ascii=False) + '\n')
    with cf.ThreadPoolExecutor(workers) as ex: list(ex.map(one, jobs))
    print('judge done', flush=True)


def pct(xs, q):
    xs = sorted(xs); return xs[min(len(xs) - 1, int(q * len(xs)))] if xs else 0


def cmd_table(run):
    d = rundir(run); J = {}; A = {}
    for l in open(os.path.join(d, 'judgments.jsonl')):
        x = json.loads(l)
        if x['verdict'] in ('PASS', 'FAIL'): J[(x['case'], x['variant'], x['rep'])] = x
    for l in open(os.path.join(d, 'answers.jsonl')):
        x = json.loads(l)
        if not x['error']: A[(x['case'], x['variant'], x['rep'])] = x
    cases = [c['id'] for c in R.load()[0]]; vs = [v for v in VARIANTS if any(k[1] == v for k in J)]
    reps = sorted({k[2] for k in J}); classes = ['not_searched', 'not_found', 'model_ignored', 'overreach']
    print('| variant | errors / judged | per rep | ' + ' | '.join(classes) + ' | view_image calls (turns with ≥1) | '
          'ctx tokens 1st req, median | ctx tokens last req, median | input tokens per turn (sum of reqs), median | '
          'model requests per turn, mean | latency s, median / p90 |')
    print('|---' * (9 + len(classes)) + '|')
    for v in vs:
        ks = [k for k in J if k[1] == v]; e = sum(J[k]['verdict'] == 'FAIL' for k in ks)
        per = '/'.join(str(sum(J[k]['verdict'] == 'FAIL' for k in ks if k[2] == r)) for r in reps)
        cl = [sum(J[k]['verdict'] == 'FAIL' and J[k].get('cls') == c for k in ks) for c in classes]
        an = [A[k] for k in ks if k in A]
        vc = [sum(x['name'] == 'view_image' for x in a['calls']) for a in an]
        first = [a['steps'][0]['ctx'] for a in an]; last = [a['steps'][-1]['ctx'] for a in an]
        tot = [sum(s['ctx'] for s in a['steps']) for a in an]; nreq = [len(a['steps']) for a in an]
        sec = [a['seconds'] for a in an]
        print(f"| {v} | {e} / {len(ks)} | {per} | " + ' | '.join(map(str, cl)) +
              f" | {sum(vc)} ({sum(1 for x in vc if x)}) | {pct(first, .5)} | {pct(last, .5)} | {pct(tot, .5)} | "
              f"{sum(nreq) / max(1, len(nreq)):.2f} | {pct(sec, .5)} / {pct(sec, .9)} |")
    print('\nper case: FAIL of reps (view_image calls)'); print('| case | ' + ' | '.join(vs) + ' |'); print('|---' * (len(vs) + 1) + '|')
    for c in cases:
        cells = []
        for v in vs:
            f = sum(J.get((c, v, r), {}).get('verdict') == 'FAIL' for r in reps)
            n = sum((c, v, r) in J for r in reps)
            vc = sum(sum(x['name'] == 'view_image' for x in A[(c, v, r)]['calls']) for r in reps if (c, v, r) in A)
            cells.append(f"{f}/{n} ({vc})")
        print(f'| {c} | ' + ' | '.join(cells) + ' |')


def cmd_show(cid, vn):
    R.thr_load(); cases, facts = R.load(); fv = R.fact_vectors(facts); c = next(x for x in cases if x['id'] == cid)
    s, m, tools, found, seen, idmap = build(c, vn, facts, fv, with_images=False)
    print('SYSTEM (tail):', s[-900:]); print()
    for x in m: print(x['role'].upper() + ':', '\n'.join(b['text'] for b in x['content'] if b['type'] == 'text'), '\n')
    print('tools:', [t['name'] for t in tools], '| pixels in request:', seen, '| ids:', idmap)


if __name__ == '__main__':
    a = sys.argv[1:]
    opt = lambda k, dflt: a[a.index(k) + 1] if k in a else dflt
    if a[0] == 'answer': cmd_answer(a[1], int(opt('--reps', 3)), opt('--variants', ','.join(VARIANTS)).split(','),
                                    set(opt('--cases', '').split(',')) - {''}, int(opt('--workers', 6)))
    elif a[0] == 'judge': cmd_judge(a[1], int(opt('--workers', 6)))
    elif a[0] == 'table': cmd_table(a[1])
    elif a[0] == 'show': cmd_show(a[1], a[2])
