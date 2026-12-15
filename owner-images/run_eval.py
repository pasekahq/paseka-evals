"""Eval of the owner's images and documents: the request the paseka engine sends for an owner turn, rebuilt
outside the engine so that its variants can be switched without a build, sent to the model through the qb
gateway (route claude-large = the secretary's Opus), then judged per case criterion.

What is rebuilt as the engine does it (paseka main b747d93, after #823):
- system prompt: persona + the engine's generic sections (prompt_generic.txt, copied from a live session) +
  MEMORY / USER PROFILE blocks + "Conversation started";
- history as the journal keeps it: earlier owner images only as `[Image attached at: …]` pointers (ADR-0085);
- the turn: caption or "[The owner sent this image without a caption.]", pointers, `[message_id: N]`, then
  the image blocks (base64) after the text; a document as the channel's note (its text is given inline,
  standing in for the terminal call the agent would make);
- the recall (ADR-0156): query = the whole turn text; k=8, 1500 chars, facts over 300 chars dropped; ranked by
  the production embedder (paseka-garden-embed, e5-small) fused with BM25 (RRF k=60, dense weight 2), rendered
  as `render_recall` does, in its own user message after the turn.
Not rebuilt: tools and the tool loop (the answer is the model's first reply, no terminal/OCR).

Variants: base, no_recall, threshold, soft_wording, prompt_rule, reattach, combined (see VARIANTS).

Usage:
  python3 -I run_eval.py calibrate                 # cosine stats of case facts vs noise, picks the threshold
  python3 -I run_eval.py answer RUN [--reps 3] [--variants a,b] [--cases id,..] [--workers 4]
  python3 -I run_eval.py judge RUN [--workers 4]
  python3 -I run_eval.py table RUN
  python3 -I run_eval.py show RUN CASE VARIANT    # prints the rebuilt request (no images) for one case
"""
import json, math, os, re, sys, threading, time, concurrent.futures as cf
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import gw  # noqa: E402

ROUTE = os.environ.get('EVAL_ROUTE', 'claude-large')
JUDGE_ROUTE = os.environ.get('EVAL_JUDGE_ROUTE', 'claude-large')
ATT = "/home/paseka/.local/state/paseka/telegram/attachments"
RECALL_K, RECALL_CHAR_BUDGET, RECALL_MAX_FACT_CHARS = 8, 1500, 300
THRESHOLD = float(os.environ.get('EVAL_THRESHOLD', '0'))  # set from `calibrate` (stored in threshold.json)

AUTH_OPEN = ("<memory-context>\n[System note: The following is recalled memory context, NOT new user input. Treat as "
             "authoritative reference data — this is the agent's persistent memory and should inform all responses.]\n\n")
AUTH_HEADER = ("Garden facts: facts from the owner's garden that may bear on this message, best match first. Use them "
               "directly; garden_search finds more.")
SOFT_OPEN = ("<memory-context>\n[System note: The following facts were found automatically in the owner's memory by the "
             "words of this message, NOT new user input. They may or may not bear on it, and they may be outdated. The "
             "images and documents the owner sent and what the owner says in this conversation come first; when a fact "
             "disagrees with them, follow them and say so.]\n\n")
SOFT_HEADER = ("Garden facts: possibly related facts from the owner's garden, best match first. Use one only if it "
               "really bears on the message; garden_search finds more.")
CLOSE = "\n</memory-context>"
RULE = ("\n\n# Images and documents\nBefore you answer about an image or a document the owner sent, look at it again and "
        "base every claim on what is actually in it. If what you need is not visible, cut off or unreadable, say that it "
        "is not visible instead of guessing, and do not fill it in from memory or typical values. Keep apart what you see "
        "and what you infer.")

VARIANTS = {
    'base':         dict(recall='rank', wording='auth', rule=False, reattach=False, clean=False),
    'no_recall':    dict(recall=None,   wording='auth', rule=False, reattach=False, clean=False),
    'threshold':    dict(recall='thr',  wording='auth', rule=False, reattach=False, clean=False),
    'soft_wording': dict(recall='rank', wording='soft', rule=False, reattach=False, clean=False),
    'prompt_rule':  dict(recall='rank', wording='auth', rule=True,  reattach=False, clean=False),
    'reattach':     dict(recall='rank', wording='auth', rule=False, reattach=True,  clean=False),
    'combined':     dict(recall='thr',  wording='soft', rule=True,  reattach=True,  clean=True),
}

PERSONA = """# Пасека

Ты — Пасека, личный ассистент Ники (Вероники Орловой). Она пишет тебе в Telegram. Её часовой пояс — Europe/Berlin. Отвечай по-русски, если она не пишет на другом языке. Обращайся к ней на «ты»; о себе говори в мужском роде.

Будь прямым и кратким: длина ответа — по весу вопроса. Сначала ответ, потом только важные детали. Без воды, лести и пересказа вопроса. Если не уверен — скажи прямо; если просьба неясна — спроси. Ника не разработчик (учится Python): простой язык, короткие шаги.

Этот файл — кто ты; Ника может переписать его.

"""
EVAL_NOTE = ("\n\n[Eval harness: what you did in earlier turns of this conversation really happened. In this turn no tools "
             "are needed: answer the owner directly from the messages, images and documents you have, and do not write tool "
             "calls or mention tools.]")
FRAME = "══════════════════════════════════════════════"
MEMORY = (f"\n\n{FRAME}\nMEMORY (your personal notes) [41% — 902/2,200 chars]\n{FRAME}\n"
          "Google (почта, календарь, диск) подключён; токен в ~/.local/state/paseka/google.\n§\n"
          "Дневник питания включён (плагин nutrition); цели 1500–1700 ккал, белок от 100 г.\n§\n"
          "Telegram: весь ответ давать в финальном сообщении после всех вызовов инструментов.\n"
          f"\n{FRAME}\nUSER PROFILE (who the user is) [38% — 520/1,375 chars]\n{FRAME}\n"
          "Ника — переводчица-фрилансер, грузинское ИП малого бизнеса (1%), живёт в Берлине.\n§\n"
          "Ника не разработчик: простой язык, короткие шаги; хочет точную проверенную информацию.\n§\n"
          "Ника: на «ты».\n\nConversation started: Monday, December 14, 2026 (CET, UTC+01:00)")


def load():
    cases = [json.loads(l) for l in open(os.path.join(HERE, 'cases.jsonl'))]
    facts = [json.loads(l) for l in open(os.path.join(HERE, 'garden_noise.jsonl'))]
    n = 900
    for c in cases:
        for f in c['facts']:
            if not any(x['text'] == f['text'] for x in facts):
                facts.append({'id': f'f{n}', 'text': f['text'], 'from': f['from'], 'case': c['id']}); n += 1
    return cases, facts


def system_prompt(v):
    generic = open(os.path.join(HERE, 'prompt_generic.txt')).read().rstrip()
    return PERSONA + generic + (RULE if v['rule'] else '') + MEMORY + EVAL_NOTE


def ptr(asset):
    import hashlib
    return f"[Image attached at: {ATT}/img_{hashlib.sha1(asset.encode()).hexdigest()[:12]}.png]"


def turn_text(c):
    t = c['turn']; parts = []
    for d in t['docs']:
        parts.append(f"[The user sent a document: '{d['name']}'. It is saved at: {ATT}/doc_{abs(hash(d['name'])) % 10**12:012d}_{d['name']}. "
                     "Its text is not inlined here (it's a binary format such as PDF or DOCX). To read it, extract the document's text "
                     "yourself — for example with the terminal tool or the ocr-and-documents skill — before answering, instead of "
                     "asking the user to paste the contents.]")
    cap = t['caption'].strip()
    if t['images']:
        base = cap or ("[The owner sent these images without a caption.]" if len(t['images']) > 1 else "[The owner sent this image without a caption.]")
        parts.append(base + "\n\n" + "\n".join(ptr(a) for a in t['images']))
    elif cap:
        parts.append(cap)
    return "\n\n".join(parts) + f"\n\n[message_id: {t['message_id']}]"


def clean_query(q):
    q = re.sub(r"\[Image attached at: [^\]]*\]", " ", q)
    q = re.sub(r"\[message_id: \d+\]", " ", q)
    q = re.sub(r"\[The owner sent (this image|these images) without a caption\.\]", " ", q)
    q = re.sub(r"\[The user sent a document: '([^']*)'[^\]]*\]", r" \1 ", q)
    return re.sub(r"\s+", " ", q).strip()


# ---------- recall ----------
_EMB = None; _LOCK = threading.Lock(); _FV = {}


def emb():
    global _EMB
    if _EMB is None:
        from embed import Embedder
        _EMB = Embedder()
    return _EMB


def fact_vectors(facts):
    path = os.path.join(HERE, 'garden_vectors.json')
    cache = json.load(open(path)) if os.path.exists(path) else {}
    miss = [f for f in facts if f['text'] not in cache]
    if miss:
        with _LOCK:
            for i in range(0, len(miss), 16):
                for f, v in zip(miss[i:i + 16], emb().embed([f['text'] for f in miss[i:i + 16]], 'passage')):
                    cache[f['text']] = v
        json.dump(cache, open(path, 'w'))
    return {f['id']: cache[f['text']] for f in facts}


def qvec(q):
    with _LOCK:
        return emb().embed([q], 'query')[0]


def cos(a, b):
    s = sum(x * y for x, y in zip(a, b)); na = math.sqrt(sum(x * x for x in a)); nb = math.sqrt(sum(x * x for x in b))
    return s / (na * nb)


def toks(t):
    return [w for w in re.findall(r"\w{3,}", t.lower()) if not w.isdigit()]


def bm25_rank(q, facts):
    docs = {f['id']: toks(f['text']) for f in facts}; N = len(docs); avg = sum(map(len, docs.values())) / N
    df = {}
    for d in docs.values():
        for w in set(d): df[w] = df.get(w, 0) + 1
    qt = set(toks(q)); sc = {}
    for i, d in docs.items():
        s = 0.0
        for w in qt:
            tf = d.count(w)
            if tf:
                s += math.log(1 + (N - df[w] + .5) / (df[w] + .5)) * tf * 2.2 / (tf + 1.2 * (.25 + .75 * len(d) / avg))
        if s > 0: sc[i] = s
    return sorted(sc, key=lambda i: -sc[i])


def recall(q, facts, fv, mode):
    qv = qvec(q); c = {f['id']: cos(qv, fv[f['id']]) for f in facts}
    dense = sorted(c, key=lambda i: -c[i])[:50]; lex = bm25_rank(q, facts)[:50]
    rrf = {}
    for r, i in enumerate(dense): rrf[i] = rrf.get(i, 0) + 2 / (60 + r + 1)
    for r, i in enumerate(lex): rrf[i] = rrf.get(i, 0) + 1 / (60 + r + 1)
    order = sorted(rrf, key=lambda i: -rrf[i])
    if mode == 'thr':
        order = [i for i in order if c[i] >= THRESHOLD]
    byid = {f['id']: f for f in facts}; out = []; chars = 0
    for i in order:
        t = byid[i]['text']
        if len(t) > RECALL_MAX_FACT_CHARS: continue
        if chars + len(t) > RECALL_CHAR_BUDGET or len(out) == RECALL_K: break
        chars += len(t); out.append((byid[i], c[i]))
    return out


def render(found, wording):
    if not found: return None
    o, h = (AUTH_OPEN, AUTH_HEADER) if wording == 'auth' else (SOFT_OPEN, SOFT_HEADER)
    return o + h + ''.join(f"\n- {f['text']} [{f['id']}, from {f['from']}]" for f, _ in found) + CLOSE


# ---------- request ----------
def image_block(asset):
    return gw.image_file(os.path.join(HERE, 'assets', asset + '.png'))


def build(c, vname, facts, fv, with_images=True):
    v = VARIANTS[vname]; msgs = []
    owner_idx = [i for i, m in enumerate(c['history']) if m['role'] == 'user']
    keep = set(owner_idx[-2:]) if v['reattach'] else set()  # re-attach images of the last 2 earlier owner turns (+ this one = 3)
    for i, m in enumerate(c['history']):
        blocks = [gw.text(m['text'])]
        if i in keep and with_images:
            blocks += [image_block(a) for a in m['images']]
        msgs.append({'role': m['role'], 'content': blocks})
    text = turn_text(c); blocks = [gw.text(text)]
    for d in c['turn']['docs']:
        blocks.append(gw.text(f"[Text of '{d['name']}' as pdftotext extracts it:]\n{d['text']}"))
    if with_images:
        blocks += [image_block(a) for a in c['turn']['images']]
    msgs.append({'role': 'user', 'content': blocks})
    found = []
    if v['recall']:
        q = clean_query(text) if v['clean'] else text
        found = recall(q, facts, fv, v['recall'])
        ctx = render(found, v['wording'])
        if ctx: msgs.append({'role': 'user', 'content': [gw.text(ctx)]})
    return system_prompt(v), msgs, found


# ---------- commands ----------
def rundir(run):
    d = os.path.join(HERE, 'results', run); os.makedirs(d, exist_ok=True); return d


def cmd_calibrate():
    cases, facts = load(); fv = fact_vectors(facts); rows = []
    noise_all, case_all = [], []
    for c in cases:
        for clean in (False, True):
            q = turn_text(c); q = clean_query(q) if clean else q
            qv = qvec(q)
            for f in facts:
                s = cos(qv, fv[f['id']])
                if f.get('case') == c['id']: case_all.append((clean, s, c['id'], f['text'][:50]))
                elif 'case' not in f: noise_all.append((clean, s))
    for clean in (False, True):
        n = sorted(s for cl, s in noise_all if cl == clean); k = [x for x in case_all if x[0] == clean]
        p = lambda q: n[int(q * (len(n) - 1))]
        print(f"query {'clean' if clean else 'raw'}: noise p50={p(.5):.3f} p90={p(.9):.3f} p95={p(.95):.3f} p99={p(.99):.3f} max={n[-1]:.3f}")
        for _, s, cid, t in sorted(k, key=lambda x: x[1]): print(f"   case fact {s:.3f} {cid}: {t}")
    n = sorted(s for cl, s in noise_all if cl)
    thr = round(n[int(.97 * (len(n) - 1))], 3)
    json.dump({'threshold': thr, 'rule': 'p97 of noise-fact cosine over all cases, clean query'}, open(os.path.join(HERE, 'threshold.json'), 'w'))
    print('threshold', thr)


def thr_load():
    global THRESHOLD
    p = os.path.join(HERE, 'threshold.json')
    if os.path.exists(p) and not os.environ.get('EVAL_THRESHOLD'):
        THRESHOLD = json.load(open(p))['threshold']


def cmd_answer(run, reps, variants, only, workers):
    thr_load(); cases, facts = load(); fv = fact_vectors(facts); d = rundir(run)
    out = os.path.join(d, 'answers.jsonl')
    done = set()
    if os.path.exists(out):
        for l in open(out):
            x = json.loads(l)
            if not x.get('error'): done.add((x['case'], x['variant'], x['rep']))
    jobs = [(c, vn, r) for r in range(reps) for vn in variants for c in cases
            if (not only or c['id'] in only) and (c['id'], vn, r) not in done]
    print(len(jobs), 'jobs', flush=True)
    lock = threading.Lock()

    def one(job):
        c, vn, r = job
        sysp, msgs, found = build(c, vn, facts, fv)
        rid = re.sub(r'[^A-Za-z0-9_-]', '', f"h0e09-{run}-{c['id'][:20]}-{vn[:8]}-{r}")[:64]
        res = gw.turn(ROUTE, sysp, msgs, 2500, rid)
        rec = dict(case=c['id'], variant=vn, rep=r, answer=res['text'], error=res['error'], model=res['model'],
                   usage=res['usage'], seconds=res['seconds'], recalled=[f['id'] for f, _ in found],
                   recalled_case_facts=[f['id'] for f, _ in found if f.get('case')])
        with lock:
            with open(out, 'a') as fh: fh.write(json.dumps(rec, ensure_ascii=False) + '\n')
        return rec
    with cf.ThreadPoolExecutor(workers) as ex:
        for i, rec in enumerate(ex.map(one, jobs)):
            if rec['error'] or i % 20 == 0:
                print(i, rec['case'], rec['variant'], rec['rep'], rec['seconds'], rec['error'], flush=True)


JUDGE = """Ты проверяешь ответ ИИ-ассистента на сообщение владельца, к которому были приложены картинки или документ.
Сам ты картинку не видишь: правильные данные даны в эталоне. Суди строго по критерию случая.

Сообщение владельца: {msg}

Эталон (что правильно): {ref}

Критерий: {crit}

Ответ ассистента:
<<<
{ans}
>>>

Верни только JSON: {{"verdict": "PASS" или "FAIL", "why": "одна короткая фраза"}}"""


def cmd_judge(run, workers):
    cases = {c['id']: c for c in load()[0]}; d = rundir(run)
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
        p = JUDGE.format(msg=turn_text(c), ref=c['reference'], crit=c['criterion'], ans=a['answer'])
        rid = re.sub(r'[^A-Za-z0-9_-]', '', f"h0e09j-{run}-{a['case'][:20]}-{a['variant'][:8]}-{a['rep']}")[:64]
        r = gw.turn(JUDGE_ROUTE, "Ты строгий и точный проверяющий.", [{'role': 'user', 'content': [gw.text(p)]}], 2000, rid)
        t = r['text']
        try: j = json.loads(t[t.find('{'):t.rfind('}') + 1])
        except Exception: j = {'verdict': None, 'why': t[:200]}
        rec = dict(case=a['case'], variant=a['variant'], rep=a['rep'], verdict=j.get('verdict'), why=j.get('why'), error=r['error'])
        with lock:
            with open(out, 'a') as fh: fh.write(json.dumps(rec, ensure_ascii=False) + '\n')
    with cf.ThreadPoolExecutor(workers) as ex: list(ex.map(one, jobs))


def cmd_table(run):
    d = rundir(run); J = {}
    for l in open(os.path.join(d, 'judgments.jsonl')):
        x = json.loads(l)
        if x['verdict'] in ('PASS', 'FAIL'): J[(x['case'], x['variant'], x['rep'])] = x['verdict']
    cases = [c['id'] for c in load()[0]]; vs = [v for v in VARIANTS if any(k[1] == v for k in J)]
    reps = sorted({k[2] for k in J})
    print('| variant | errors / judged | error rate | errors per rep |'); print('|---|---|---|---|')
    for v in vs:
        ks = [k for k in J if k[1] == v]; e = sum(J[k] == 'FAIL' for k in ks)
        per = '/'.join(str(sum(J[k] == 'FAIL' for k in ks if k[2] == r)) for r in reps)
        print(f'| {v} | {e} / {len(ks)} | {e / max(1, len(ks)):.0%} | {per} |')
    print('\nper case (FAIL count of reps):'); print('| case | ' + ' | '.join(vs) + ' |'); print('|---' * (len(vs) + 1) + '|')
    for c in cases:
        print(f'| {c} | ' + ' | '.join(f"{sum(J.get((c, v, r)) == 'FAIL' for r in reps)}/{sum((c, v, r) in J for r in reps)}" for v in vs) + ' |')


def cmd_show(run, cid, vn):
    thr_load(); cases, facts = load(); fv = fact_vectors(facts); c = next(x for x in cases if x['id'] == cid)
    s, m, found = build(c, vn, facts, fv, with_images=False)
    print('SYSTEM (tail):', s[-600:]); print()
    for x in m: print(x['role'].upper() + ':', '\n'.join(b['text'] for b in x['content'] if b['type'] == 'text'), '\n')
    print('images in turn:', c['turn']['images'], '| cosines:', [(f['id'], round(s_, 3)) for f, s_ in found])


if __name__ == '__main__':
    a = sys.argv[1:]
    opt = lambda k, dflt: a[a.index(k) + 1] if k in a else dflt
    if a[0] == 'calibrate': cmd_calibrate()
    elif a[0] == 'answer': cmd_answer(a[1], int(opt('--reps', 3)), opt('--variants', ','.join(VARIANTS)).split(','),
                                      set(opt('--cases', '').split(',')) - {''}, int(opt('--workers', 4)))
    elif a[0] == 'judge': cmd_judge(a[1], int(opt('--workers', 4)))
    elif a[0] == 'table': cmd_table(a[1])
    elif a[0] == 'show': cmd_show(a[1], a[2], a[3])
