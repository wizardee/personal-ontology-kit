#!/usr/bin/env python3
"""데이터 레포를 검사하고 views/ 를 다시 만든다. GitHub Action 이 부른다.

python3 build.py --root <데이터 레포> --kit <키트 레포> [--now 2026-12-15T09:00:00+09:00]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import shutil
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from validate import (KIT_VERSION, KST, Vocab, check_repo, git_history, okey)  # noqa: E402

CHANGES_DAYS = 30
REJECT_HANDOVER_DAYS = 7
CONFLICT_WINDOW = dt.timedelta(hours=24)


# ---------------------------------------------------------------- 지금 값 정하기

def resolve(facts, vocab: Vocab, now: dt.datetime):
    """통과한 사실로 지금 참인 사실 · 지난 사실 · 모순을 정한다."""
    by_id = {f['id']: f for f in facts}
    replacers = defaultdict(list)
    for f in facts:
        for r in f['replaces']:
            replacers[r].append(f['id'])
    active = [f for f in facts if f['id'] not in replacers]
    today = now.astimezone(KST).date()

    def expired(f):
        return bool(f.get('valid_to')) and dt.date.fromisoformat(f['valid_to']) < today

    current, past = [], []
    conflicts = {}

    def add_conflict(fs, chosen, kind):
        ids = tuple(sorted(f['id'] for f in fs))
        if ids in conflicts:
            return
        conflicts[ids] = {'ids': list(ids), 'facts': sorted(fs, key=lambda x: x['at_dt']), 'chosen': chosen['id'],
                          'kind': kind, 'opened': max(f['at_dt'] for f in fs)}

    groups = defaultdict(list)
    for f in active:
        groups[(f['s'], f['p'])].append(f)
    for (s, p), fs in sorted(groups.items()):
        prop = vocab.properties[p]
        if prop.get('cardinality') == 'one':
            asserts = [f for f in fs if f['op'] == 'assert']
            retracts = [f for f in fs if f['op'] == 'retract']
            live = [a for a in asserts
                    if not any(okey(r['o']) == okey(a['o']) and r['at_dt'] > a['at_dt'] for r in retracts)]
            live.sort(key=lambda x: (x['at_dt'], x['id']))
            if live:
                win = live[-1]
                if len({okey(x['o']) for x in live}) > 1:
                    add_conflict(live, win, 'one')
                (past if expired(win) else current).append(win)
        else:
            by_o = defaultdict(list)
            for f in fs:
                by_o[okey(f['o'])].append(f)
            for _, gs in sorted(by_o.items()):
                gs.sort(key=lambda x: (x['at_dt'], x['id']))
                last = gs[-1]
                if last['op'] == 'assert':
                    (past if expired(last) else current).append(last)
                opp = [g for g in gs[:-1] if g['op'] != last['op'] and g['agent'] != last['agent']
                       and last['at_dt'] - g['at_dt'] <= CONFLICT_WINDOW]
                if opp:
                    add_conflict([opp[-1], last], last, 'many')
    # 같은 fact 를 서로 다른 트리플로 대체한 사실이 둘 이상 남아 있으면 모순이다
    for rid, ids in sorted(replacers.items()):
        act = [by_id[i] for i in ids if i not in replacers]
        if len({(f['s'], f['p'], okey(f['o'])) for f in act}) > 1:
            add_conflict(act, max(act, key=lambda x: (x['at_dt'], x['id'])), 'replaces')
    return current, past, list(conflicts.values()), replacers


# ---------------------------------------------------------------- 추론

def fact_triple(f):
    return {'s': f['s'], 'p': f['p'], 'o': f['o'], 'okind': f['okind'], 'fact': f['id'],
            'agent': f['agent'], 'at': f['at'], 'source': f['source']}


def match(patterns, idx):
    results = [{}]
    for pat in patterns:
        new = []
        for b in results:
            for t in idx.get(pat[1], []):
                nb = dict(b)
                ok = True
                for term, val in ((pat[0], t['s']), (pat[2], t['o'])):
                    if isinstance(term, str) and term.startswith('?'):
                        if term in nb and okey(nb[term]) != okey(val):
                            ok = False
                            break
                        nb[term] = val
                    elif okey(term) != okey(val):
                        ok = False
                        break
                if ok:
                    new.append(nb)
        results = new
    return results


def derive(base, vocab: Vocab):
    store = {}

    def add(t):
        k = (t['s'], t['p'], okey(t['o']))
        if k in store:
            return False
        store[k] = t
        return True

    for t in base:
        add(t)
    ents = {t['s'] for t in base} | {t['o'] for t in base if t['okind'] == 'entity'}
    for e in sorted(ents):
        for a in vocab.class_ancestors(vocab.entity_class(e)):
            add({'s': e, 'p': 'is_a', 'o': a, 'okind': 'class', 'derived_by': 'id-prefix'})
    for t in list(store.values()):
        if t['p'] == 'is_a' and t['okind'] == 'class':
            for a in vocab.class_ancestors(t['o'])[1:]:
                add({'s': t['s'], 'p': 'is_a', 'o': a, 'okind': 'class', 'derived_by': 'class-hierarchy'})
    for c in sorted(vocab.concepts):
        for a in vocab.concept_ancestors(c):
            add({'s': c, 'p': 'broader_any', 'o': a, 'okind': 'concept', 'derived_by': 'broader'})
    changed = True
    while changed:
        changed = False
        for t in list(store.values()):
            prop = vocab.properties.get(t['p'])
            if not prop or t['okind'] != 'entity':
                continue
            if prop.get('symmetric'):
                changed |= add({'s': t['o'], 'p': t['p'], 'o': t['s'], 'okind': 'entity',
                                'derived_by': f'symmetric:{t["p"]}'})
            if prop.get('inverse'):
                changed |= add({'s': t['o'], 'p': prop['inverse'], 'o': t['s'], 'okind': 'entity',
                                'derived_by': f'inverse:{t["p"]}'})
        idx = defaultdict(list)
        for t in store.values():
            idx[t['p']].append(t)
        for rid in sorted(vocab.rules):
            rule = vocab.rules[rid]
            for b in match(rule['if'], idx):
                s, p, o = [b.get(x, x) if isinstance(x, str) and x.startswith('?') else x for x in rule['then']]
                changed |= add({'s': s, 'p': p, 'o': o, 'okind': vocab.id_kind(o), 'derived_by': rid})
    return sorted(store.values(), key=lambda t: (t['s'], t['p'], okey(t['o'])))


# ---------------------------------------------------------------- views 쓰기

def names_of(triples, vocab):
    names = {}
    for kind, k in (('classes', 'class'), ('concepts', 'concept')):
        for vid, item in vocab.items[kind].items():
            names[vid] = {'kind': k, 'label': item.get('label'), 'aliases': list(item.get('aliases') or [])}
    for t in triples:
        if t['p'] == 'is_a' and t.get('derived_by') == 'id-prefix' and t['s'] not in names:
            names[t['s']] = {'kind': 'entity', 'class': vocab.entity_class(t['s']), 'label': None, 'aliases': []}
    for t in triples:
        if t['s'] in names and names[t['s']]['kind'] == 'entity':
            if t['p'] == 'label':
                names[t['s']]['label'] = t['o']
            elif t['p'] == 'alias':
                names[t['s']]['aliases'].append(t['o'])
    return {k: names[k] for k in sorted(names)}


def show(v, names):
    if isinstance(v, dict) and set(v) == {'value', 'unit'}:
        return f'{v["value"]} {v["unit"]}'
    if isinstance(v, str) and v in names:
        lab = names[v].get('label')
        return f'{lab} (`{v}`)' if lab else f'`{v}`'
    return str(v)


def cell(s):
    return str(s).replace('|', '\\|').replace('\n', ' ')


def plabel(p, vocab):
    lab = vocab.label(p)
    if lab:
        return f'{p} ({lab})'
    for q in vocab.properties.values():
        if q.get('inverse') == p:
            return f'{p} ({q.get("label")}의 역관계)'
    if p == 'broader_any':
        return 'broader_any (상위 분류 전체)'
    return p


def basis(t):
    if t.get('derived_by'):
        return f'추론: {t["derived_by"]}'
    return f'{t["fact"]} ({t["agent"]}, {t["at"][:10]})'


def render_entity(e, names, triples, past, vocab):
    info = names[e]
    title = info.get('label') or e
    lines = [f'# {title} (`{e}`)', '', f'클래스: {info.get("class")}']
    if info.get('aliases'):
        lines.append(f'다른 이름: {", ".join(info["aliases"])}')
    out_t = [t for t in triples if t['s'] == e and t['p'] not in ('label', 'alias', 'is_a')]
    in_t = [t for t in triples if t['o'] == e and t['okind'] == 'entity']
    lines += ['', '## 지금 사실', '']
    if out_t:
        lines += ['| 관계 | 값 | 근거 |', '|---|---|---|']
        lines += [f'| {cell(plabel(t["p"], vocab))} | {cell(show(t["o"], names))} | {cell(basis(t))} |' for t in out_t]
    else:
        lines.append('없음')
    lines += ['', '## 이 개체를 가리키는 사실', '']
    if in_t:
        lines += ['| 주어 | 관계 | 근거 |', '|---|---|---|']
        lines += [f'| {cell(show(t["s"], names))} | {cell(plabel(t["p"], vocab))} | {cell(basis(t))} |' for t in in_t]
    else:
        lines.append('없음')
    mine = [f for f in past if f['s'] == e]
    if mine:
        lines += ['', '## 지난 일', '', '| 관계 | 값 | valid_to | 근거 |', '|---|---|---|---|']
        lines += [f'| {cell(plabel(f["p"], vocab))} | {cell(show(f["o"], names))} | {f["valid_to"]} | {f["id"]} |' for f in mine]
    return '\n'.join(lines) + '\n'


def render_index(names, vocab):
    lines = ['# 이름 찾기', '', '에이전트가 사용자 말에 나온 이름을 id 로 바꿀 때 본다. 같은 내용이 graph.json 의 names · ontology.json 에 있다.', '']
    lines += ['## 개체', '', '| id | 클래스 | 이름 | 다른 이름 |', '|---|---|---|---|']
    for k, v in names.items():
        if v['kind'] == 'entity':
            lines.append(f'| `{k}` | {v.get("class")} | {cell(v.get("label") or "")} | {cell(", ".join(v["aliases"]))} |')
    lines += ['', '## 분류 용어', '', '| id | 이름 | 다른 이름 | 상위 |', '|---|---|---|---|']
    for k in sorted(vocab.concepts):
        c = vocab.concepts[k]
        lines.append(f'| `{k}` | {cell(c.get("label"))} | {cell(", ".join(c.get("aliases") or []))} | {cell(", ".join(c.get("broader") or []))} |')
    lines += ['', '## 클래스', '', '| id | 이름 | 상위 |', '|---|---|---|']
    for k in sorted(vocab.classes):
        c = vocab.classes[k]
        lines.append(f'| {k} | {cell(c.get("label"))} | {c.get("parent") or ""} |')
    lines += ['', '## 관계', '', '| id | 이름 | domain → range | 개수 | 쓰는 CQ |', '|---|---|---|---|---|']
    for k in sorted(vocab.properties):
        p = vocab.properties[k]
        used = '기본 관계' if p.get('builtin') else ', '.join(p.get('used_by') or [])
        lines.append(f'| {k} | {cell(p.get("label"))} | {cell(", ".join(p.get("domain") or []))} → {cell(", ".join(p.get("range") or []))} | {p.get("cardinality")} | {cell(used)} |')
    lines += ['', '## CQ', '', '| id | 질문 |', '|---|---|']
    for k in sorted(vocab.questions):
        lines.append(f'| {k} | {cell(vocab.questions[k].get("question"))} |')
    return '\n'.join(lines) + '\n'


def render_changes(facts, current_ids, past_ids, replacers, names, vocab, now):
    since = now - dt.timedelta(days=CHANGES_DAYS)
    recent = sorted([f for f in facts if f['at_dt'] >= since], key=lambda x: (x['at_dt'], x['id']), reverse=True)
    lines = [f'# 최근 {CHANGES_DAYS}일에 바뀐 사실', '']
    if not recent:
        return '\n'.join(lines + ['없음']) + '\n'
    lines += ['| at | 에이전트 | op | 주어 | 관계 | 값 | 지금 상태 | fact id |', '|---|---|---|---|---|---|---|---|']
    for f in recent:
        if f['id'] in current_ids:
            st = '지금 참'
        elif f['id'] in past_ids:
            st = '지난 일'
        elif f['id'] in replacers:
            st = '대체됨: ' + ', '.join(replacers[f['id']])
        elif f['op'] == 'retract':
            st = '빼기'
        else:
            st = '더 늦은 사실에 밀림'
        lines.append(f'| {f["at"]} | {f["agent"]} | {f["op"]} | {cell(show(f["s"], names))} | {f["p"]} | {cell(show(f["o"], names))} | {cell(st)} | {f["id"]} |')
    return '\n'.join(lines) + '\n'


def render_conflicts(conflicts, names, vocab):
    lines = ['# 사람 답이 필요한 모순', '',
             '열린 항목이 있으면 에이전트는 AGENTS.md 5장의 2번대로 대화 중에 하나만 묻는다.',
             '답을 받은 에이전트는 사용자 답을 source: user, quote 와 함께 새 사실로 쓰고, replaces 에 그 항목의 fact id 를 모두 넣는다. 그러면 다음 빌드가 항목을 닫는다.', '']
    if not conflicts:
        return '\n'.join(lines + ['열린 항목 없음']) + '\n'
    kind_text = {'one': '값이 하나여야 하는 관계에 값이 둘 이상 남음',
                 'many': '24시간 안에 다른 에이전트가 같은 사실을 더하고 뺌',
                 'replaces': '같은 사실을 서로 다른 내용으로 대체함'}
    for c in sorted(conflicts, key=lambda x: x['opened']):
        f0 = c['facts'][-1]
        lines += [f'## {cell(show(f0["s"], names))} 의 {plabel(f0["p"], vocab)}', '',
                  f'- 종류: {kind_text[c["kind"]]}',
                  f'- 열린 날: {c["opened"].astimezone(KST).date().isoformat()}',
                  f'- 답을 받기 전까지 쓰는 값: {c["chosen"]}',
                  f'- replaces 에 넣을 id: [{", ".join(c["ids"])}]', '',
                  '| fact id | 에이전트 | at | op | 주어 · 관계 · 값 | 사용자 말 · 확인한 곳 |', '|---|---|---|---|---|---|']
        for f in c['facts']:
            said = f.get('quote') or f.get('evidence') or ''
            lines.append(f'| {f["id"]} | {f["agent"]} | {f["at"]} | {f["op"]} | {cell(f["s"])} {f["p"]} {cell(show(f["o"], names))} | {cell(said)} |')
        lines.append('')
    return '\n'.join(lines)


def render_rejected(rejected, replacers, hist, now):
    lines = ['# 거절된 파일', '',
             '검사에서 떨어진 파일은 views 에서 빠진다. 쓴 에이전트가 고친 사실을 새로 쓰고 replaces 에 거절된 fact id 를 넣으면 다음 빌드가 항목을 닫는다.',
             f'처음 거절된 날짜에서 {REJECT_HANDOVER_DAYS}일이 지난 항목은 다른 에이전트도 고친다(AGENTS.md 6장의 8번). 어휘 파일은 쓴 에이전트가 sha 와 함께 같은 파일을 고친다.', '',
             '## 열린 항목', '']
    open_items = [r for r in rejected if not (r['fact_id'] and r['fact_id'] in replacers)]
    if not open_items:
        lines.append('열린 항목 없음')
    today = now.astimezone(KST).date()
    for r in open_items:
        first = r['first']
        first_d = dt.datetime.fromisoformat(first).astimezone(KST).date() if first else None
        lines.append(f'- {r["path"]} ({r["agent"] or "쓴 에이전트 모름"})')
        if r['fact_id']:
            lines.append(f'  - fact id: {r["fact_id"]}')
        lines.append(f'  - 처음 거절: {first_d.isoformat() if first_d else "확인 안 됨"}')
        if first_d and (today - first_d).days >= REJECT_HANDOVER_DAYS:
            lines.append(f'  - {REJECT_HANDOVER_DAYS}일 지남: 다른 에이전트도 고칠 수 있음')
        for e in r['reasons']:
            lines.append(f'  - {e}')
    if hist:
        lines += ['', '## 처음 커밋 뒤 고쳐지거나 지워진 사실 파일', '',
                  '빌드는 이 파일들의 처음 커밋된 내용을 쓴다.', '']
        if hist['fact_changes']:
            lines += ['| 파일 | 커밋 | 작성자 | 시각 | 변경 |', '|---|---|---|---|---|']
            for ch in hist['fact_changes']:
                lines.append(f'| {ch["path"]} | {ch["sha"][:10]} | {ch["author"]} | {ch["at"]} | {"고침" if ch["status"] == "M" else "지움"} |')
        else:
            lines.append('없음')
        since = now - dt.timedelta(days=CHANGES_DAYS)
        vc = [c for c in hist['view_commits'] if dt.datetime.fromisoformat(c['at']) >= since]
        lines += ['', f'## views/ 를 건드린 에이전트 커밋 (최근 {CHANGES_DAYS}일)', '',
                  'views/ 는 빌드만 쓴다. 다음 빌드가 덮어쓴다.', '']
        if vc:
            lines += ['| 커밋 | 작성자 | 시각 |', '|---|---|---|']
            lines += [f'| {c["sha"][:10]} | {c["author"]} | {c["at"]} |' for c in vc]
        else:
            lines.append('없음')
    return '\n'.join(lines) + '\n'


def write_text(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as fh:
        fh.write(text)


def build(root, kit, now, out=None, use_git=True):
    out = out or os.path.join(root, 'views')
    hist = git_history(root) if use_git else None
    vocab, facts, rejected = check_repo(root, kit, hist)
    current, past, conflicts, replacers = resolve(facts, vocab, now)
    triples = derive([fact_triple(f) for f in current], vocab)
    names = names_of(triples, vocab)
    current_ids = {f['id'] for f in current}
    past_ids = {f['id'] for f in past}

    if os.path.isdir(out):
        shutil.rmtree(out)
    os.makedirs(out)
    graph = {'kit_version': KIT_VERSION, 'built_from': hist['head'] if hist else None,
             'triples': [{k: v for k, v in t.items()} for t in triples],
             'past': [fact_triple(f) | {'valid_to': f['valid_to']} for f in past],
             'names': names}
    write_text(os.path.join(out, 'graph.json'), json.dumps(graph, ensure_ascii=False, indent=1) + '\n')
    write_text(os.path.join(out, 'ontology.json'), json.dumps(vocab.to_json(), ensure_ascii=False, indent=1) + '\n')
    for e, info in names.items():
        if info['kind'] != 'entity':
            continue
        prefix, slug = e.split('/', 1)
        write_text(os.path.join(out, 'entities', prefix, f'{slug}.md'), render_entity(e, names, triples, past, vocab))
    write_text(os.path.join(out, 'index.md'), render_index(names, vocab))
    write_text(os.path.join(out, 'changes.md'), render_changes(facts, current_ids, past_ids, replacers, names, vocab, now))
    write_text(os.path.join(out, 'conflicts.md'), render_conflicts(conflicts, names, vocab))
    write_text(os.path.join(out, 'rejected.md'), render_rejected(rejected, replacers, hist, now))
    shutil.copyfile(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'validate.py'),
                    os.path.join(out, 'validate.py'))
    return {'facts': len(facts), 'current': len(current), 'triples': len(triples),
            'conflicts': len(conflicts), 'rejected': rejected}


def main(argv=None):
    ap = argparse.ArgumentParser(description='views/ 생성')
    ap.add_argument('--root', default='.')
    ap.add_argument('--kit', default=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    ap.add_argument('--now', help='기준 시각 (테스트용). 없으면 지금')
    ap.add_argument('--out', help='views 디렉터리 (기본: <root>/views)')
    ap.add_argument('--no-git', action='store_true')
    a = ap.parse_args(argv)
    now = dt.datetime.fromisoformat(a.now) if a.now else dt.datetime.now(KST)
    r = build(a.root, a.kit, now, a.out, not a.no_git)
    print(f'사실 {r["facts"]}개 통과, 지금 참 {r["current"]}개, 트리플 {r["triples"]}개, 모순 {r["conflicts"]}개, 거절 {len(r["rejected"])}개')
    for x in r['rejected']:
        print(f'거절 {x["path"]}: {"; ".join(x["reasons"])}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
