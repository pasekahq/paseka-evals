"""One table over several runs of run_tools.py (same answers/judgments format): errors by class, view_image
calls, context tokens per turn (all cases and only the cases with images in earlier turns), latency.
Usage: python3 -I summary.py RUN [RUN ...]"""
import json, os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
CLASSES = ['not_searched', 'not_found', 'model_ignored', 'overreach']


def med(xs):
    xs = sorted(xs); return xs[len(xs) // 2] if xs else 0


def main(runs):
    cases = [json.loads(l) for l in open(os.path.join(HERE, 'cases.jsonl'))]
    earlier = {c['id'] for c in cases if any(m['images'] for m in c['history'])}
    J, A, order = {}, {}, []
    for run in runs:
        d = os.path.join(HERE, 'results', run)
        for l in open(os.path.join(d, 'judgments.jsonl')):
            x = json.loads(l)
            if x['verdict'] in ('PASS', 'FAIL'): J[(x['case'], x['variant'], x['rep'])] = x
        for l in open(os.path.join(d, 'answers.jsonl')):
            x = json.loads(l)
            if not x['error']:
                A[(x['case'], x['variant'], x['rep'])] = x
                if x['variant'] not in order: order.append(x['variant'])
    print(f"Cases with images in earlier turns: {len(earlier)} of {len(cases)}.\n")
    print('| variant | errors / 69 | ' + ' | '.join(CLASSES) + ' | view_image calls (turns with a call) | '
          'input tokens of the turn, median: all / earlier-image cases | model requests per turn | '
          'output tokens, median | latency s, median / p90 |')
    print('|---' * (8 + len(CLASSES)) + '|')
    for v in order:
        ks = [k for k in J if k[1] == v]; an = [A[k] for k in ks if k in A]
        e = sum(J[k]['verdict'] == 'FAIL' for k in ks)
        cl = [sum(J[k]['verdict'] == 'FAIL' and J[k].get('cls') == c for k in ks) for c in CLASSES]
        vc = [sum(x['name'] == 'view_image' for x in a['calls']) for a in an]
        tot = lambda a: sum(s['ctx'] for s in a['steps'])
        t_all = med([tot(a) for a in an]); t_e = med([tot(a) for a in an if a['case'] in earlier])
        nreq = sum(len(a['steps']) for a in an) / max(1, len(an))
        out = med([sum(s['out'] for s in a['steps']) for a in an])
        sec = sorted(a['seconds'] for a in an)
        print(f"| {v} | {e} / {len(ks)} | " + ' | '.join(map(str, cl)) +
              f" | {sum(vc)} ({sum(1 for x in vc if x)}) | {t_all} / {t_e} | {nreq:.2f} | {out} | "
              f"{med(sec)} / {sec[int(.9 * len(sec))] if sec else 0} |")
    print('\nPer case, FAIL of 3 reps (only cases that failed anywhere):')
    print('| case | ' + ' | '.join(order) + ' |'); print('|---' * (len(order) + 1) + '|')
    for c in cases:
        row = [sum(J.get((c['id'], v, r), {}).get('verdict') == 'FAIL' for r in range(3)) for v in order]
        if any(row): print(f"| {c['id']} | " + ' | '.join(map(str, row)) + ' |')


if __name__ == '__main__':
    main(sys.argv[1:])
