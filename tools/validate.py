#!/usr/bin/env python3
"""개인 온톨로지 검사기.

쓰는 방법은 두 가지다.

1. 에이전트가 사실 · 어휘 파일을 PUT 하기 전에 하나씩 검사한다.
   python3 validate.py --ontology ontology.json <파일> [<파일> ...]
2. 데이터 레포 전체를 검사한다. build.py 도 이 모듈의 함수를 쓴다.
   python3 validate.py --all --root <데이터 레포> --kit <키트 레포>
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys

try:
    import yaml
except ImportError:  # pragma: no cover
    sys.exit('PyYAML 이 필요하다: python3 -m pip install pyyaml')

KIT_VERSION = '0.1.0'
KST = dt.timezone(dt.timedelta(hours=9))
BOT_NAME = 'ontology-bot'
MIGRATION_AGENT = 'migration'
VOCAB_KINDS = ('classes', 'concepts', 'properties', 'questions', 'rules')
VOCAB_DIR_LABEL = {
    'classes': 'ontology/classes/',
    'concepts': 'ontology/concepts/',
    'properties': 'ontology/properties/',
    'questions': 'ontology/questions/',
    'rules': 'ontology/rules/',
}
BUILTIN_PREDICATES = {'broader_any'}

FACT_ID_RE = re.compile(r'^f-(\d{4})(\d{2})(\d{2})T(\d{6})-([a-z0-9]+)-([0-9a-f]{4})$')
ENTITY_RE = re.compile(r'^([a-z][a-z0-9-]*)/([a-z0-9][a-z0-9-]*)$')
CLASS_RE = re.compile(r'^[A-Z][A-Za-z0-9]*$')
SNAKE_RE = re.compile(r'^[a-z][a-z0-9_]*$')
SLUG_RE = re.compile(r'^[a-z0-9][a-z0-9-]*$')
DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
TIME_RANGE_RE = re.compile(r'^([01]\d|2[0-3]):[0-5]\d-([01]\d|2[0-3]):[0-5]\d$|^([01]\d|2[0-3]):[0-5]\d-24:00$')
DAYS = 'MON|TUE|WED|THU|FRI|SAT|SUN'
RECUR_RE = re.compile(rf'^(daily|weekly:({DAYS})(,({DAYS}))*|monthly:([1-9]|[12]\d|3[01]))$')
LITERAL_TYPES = ('string', 'date', 'quantity', 'time-range', 'recurrence')

PHONE_RE = re.compile(r'(?<!\d)01[016789][- .]?\d{3,4}[- .]?\d{4}(?!\d)')
CARD_RE = re.compile(r'(?<!\d)\d{4}[- ]?\d{4}[- ]?\d{4}[- ]?\d{4}(?!\d)')
ACCOUNT_RE = re.compile(r'(?<![\d-])\d{2,6}(?:-\d{2,8}){2,3}(?![\d-])')
SECRET_WORD_RE = re.compile(r'password|api[_-]?key|token|비밀번호', re.I)

FACT_KEYS = {'id', 'op', 's', 'p', 'o', 'source', 'quote', 'evidence', 'agent', 'at',
             'replaces', 'valid_to', 'migrated_from'}


def kebab(name: str) -> str:
    return re.sub(r'(?<!^)(?=[A-Z])', '-', name).lower()


def norm(s) -> str:
    return re.sub(r'\s+', '', str(s)).lower()


def okey(o) -> str:
    return json.dumps(o, sort_keys=True, ensure_ascii=False)


def to_plain(v):
    """YAML 이 날짜 · 시각을 객체로 읽은 값을 ISO 문자열로 바꾼다."""
    if isinstance(v, dt.datetime):
        return v.isoformat()
    if isinstance(v, dt.date):
        return v.isoformat()
    if isinstance(v, dict):
        return {str(k): to_plain(x) for k, x in v.items()}
    if isinstance(v, list):
        return [to_plain(x) for x in v]
    return v


def read_yaml_text(text: str):
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as e:
        return None, f'YAML 을 읽을 수 없음 ({e.__class__.__name__})'
    if not isinstance(data, dict):
        return None, 'YAML 최상위가 key: value 형식이 아님'
    return to_plain(data), None


def parse_at(v):
    try:
        t = dt.datetime.fromisoformat(str(v))
    except ValueError:
        return None
    return t if t.tzinfo else None


def valid_date(v) -> bool:
    if not isinstance(v, str) or not DATE_RE.match(v):
        return False
    try:
        dt.date.fromisoformat(v)
    except ValueError:
        return False
    return True


def strings_in(v):
    if isinstance(v, str):
        yield v
    elif isinstance(v, dict):
        for x in v.values():
            yield from strings_in(x)
    elif isinstance(v, list):
        for x in v:
            yield from strings_in(x)


def sensitive_reasons(values) -> list[str]:
    out = []
    for text in strings_in(values):
        if PHONE_RE.search(text):
            out.append('휴대폰 번호 모양의 숫자가 있음')
        if CARD_RE.search(text):
            out.append('16자리 카드 번호 모양의 숫자가 있음')
        for m in ACCOUNT_RE.finditer(text):
            g = m.group()
            if PHONE_RE.fullmatch(g) or CARD_RE.fullmatch(g):
                continue
            if sum(c.isdigit() for c in g) >= 10:
                out.append('계좌 번호 모양의 숫자가 있음')
                break
        if SECRET_WORD_RE.search(text):
            out.append('비밀값을 뜻하는 단어(password · token · api_key · 비밀번호)가 있음')
    return list(dict.fromkeys(out))


# ---------------------------------------------------------------- 어휘

class Vocab:
    def __init__(self):
        self.items = {k: {} for k in VOCAB_KINDS}

    @property
    def classes(self):
        return self.items['classes']

    @property
    def concepts(self):
        return self.items['concepts']

    @property
    def properties(self):
        return self.items['properties']

    @property
    def questions(self):
        return self.items['questions']

    @property
    def rules(self):
        return self.items['rules']

    def add(self, kind, data, path=None, origin=None):
        item = dict(data)
        item['origin'] = origin
        item['path'] = path
        self.items[kind][data['id']] = item

    def class_by_prefix(self, prefix):
        for cid in self.classes:
            if kebab(cid) == prefix:
                return cid
        return None

    def entity_class(self, eid):
        if not isinstance(eid, str):
            return None
        m = ENTITY_RE.match(eid)
        if not m:
            return None
        return self.class_by_prefix(m.group(1))

    def class_ancestors(self, cid):
        out, c = [], cid
        while c and c in self.classes and c not in out:
            out.append(c)
            c = self.classes[c].get('parent')
        return out

    def concept_ancestors(self, cid):
        out, todo = [], list(self.concepts.get(cid, {}).get('broader') or [])
        while todo:
            c = todo.pop(0)
            if c in out or c == cid or c not in self.concepts:
                continue
            out.append(c)
            todo.extend(self.concepts[c].get('broader') or [])
        return out

    def schemes(self):
        return {c.get('scheme') for c in self.concepts.values()}

    def inverse_names(self):
        return {p['inverse'] for p in self.properties.values() if p.get('inverse')}

    def id_kind(self, x):
        if not isinstance(x, str):
            return 'literal'
        if x in self.classes:
            return 'class'
        if x in self.concepts:
            return 'concept'
        if self.entity_class(x):
            return 'entity'
        return 'literal'

    def label(self, x):
        for kind in ('classes', 'concepts', 'properties'):
            if isinstance(x, str) and x in self.items[kind]:
                return self.items[kind][x].get('label')
        return None

    def to_json(self):
        out = {'kit_version': KIT_VERSION}
        for k in VOCAB_KINDS:
            out[k] = {i: self.items[k][i] for i in sorted(self.items[k])}
        return out

    @classmethod
    def from_json(cls, data):
        v = cls()
        for k in VOCAB_KINDS:
            for i, item in (data.get(k) or {}).items():
                v.items[k][i] = dict(item)
        return v

    def copy(self):
        return Vocab.from_json(json.loads(json.dumps(self.to_json())))


def expected_vocab_id(kind, sub_parts):
    """ontology/<kind>/ 아래 경로 조각으로 그 파일이 가져야 할 id 를 만든다."""
    if not sub_parts or not sub_parts[-1].endswith('.yaml'):
        return None
    stem = sub_parts[-1][:-5]
    if kind == 'concepts':
        return f'{sub_parts[0]}/{stem}' if len(sub_parts) == 2 else None
    return stem if len(sub_parts) == 1 else None


def range_spec_error(spec, vocab):
    if not isinstance(spec, str):
        return f'range 값 {spec!r} 를 읽을 수 없음'
    if spec == 'class' or spec in vocab.classes:
        return None
    if spec.startswith('concept:'):
        return None if spec[8:] in vocab.schemes() else f'range {spec} 의 scheme 에 분류 용어가 없음'
    if spec.startswith('literal:'):
        return None if spec[8:] in LITERAL_TYPES else f'range {spec} 는 모르는 값 형식임 (쓸 수 있는 것: {", ".join(LITERAL_TYPES)})'
    if spec.startswith('enum:'):
        return None if spec[5:] else 'range enum: 뒤에 값이 없음'
    return f'range {spec} 가 클래스 · concept:<scheme> · literal:<형식> · enum:<값|값> · class 중 어느 것도 아님'


def check_vocab(rec, vocab: Vocab) -> list[str]:
    """어휘 파일 하나를 검사한다. vocab 은 거절되지 않은 다른 어휘 전체다."""
    if rec.get('parse_error'):
        return [rec['parse_error']]
    kind, data = rec['kind'], rec['data']
    errs = []
    vid = data.get('id')
    if rec.get('expected_id') is None:
        errs.append('ontology/<종류>/ 아래 위치가 규칙과 맞지 않음')
    elif vid != rec['expected_id']:
        errs.append(f'id {vid!r} 가 파일 경로와 맞지 않음 (경로로 보면 {rec["expected_id"]})')
    if not isinstance(vid, str):
        return errs or ['id 가 없음']
    if kind in ('classes', 'concepts', 'properties', 'rules'):
        if not isinstance(data.get('label'), str) or not data['label'].strip():
            errs.append('label 이 없음')
    aliases = data.get('aliases')
    if aliases is not None and (not isinstance(aliases, list) or not all(isinstance(a, str) for a in aliases)):
        errs.append('aliases 는 글 목록이어야 함')

    if kind == 'classes':
        if not CLASS_RE.match(vid):
            errs.append('클래스 id 는 영문 PascalCase 여야 함')
        parent = data.get('parent')
        if vid != 'Thing':
            if not parent:
                errs.append('parent 가 없음 (Thing 만 parent 없이 둘 수 있음)')
            elif parent not in vocab.classes:
                errs.append(f'parent {parent} 가 ontology/classes/ 에 없음')
            elif vid in vocab.class_ancestors(parent):
                errs.append('parent 를 따라가면 자기 자신으로 돌아옴')
        if kebab(vid) in vocab.schemes():
            errs.append(f'개체 id 앞부분 {kebab(vid)} 가 분류 용어 scheme 이름과 겹침')

    elif kind == 'concepts':
        scheme = data.get('scheme')
        if '/' in vid and scheme != vid.split('/')[0]:
            errs.append('scheme 이 디렉터리 이름과 맞지 않음')
        if '/' in vid and not SLUG_RE.match(vid.split('/', 1)[1]):
            errs.append('분류 용어 slug 는 영문 소문자 · 숫자 · 하이픈만 씀')
        if isinstance(scheme, str) and vocab.class_by_prefix(scheme):
            errs.append(f'scheme {scheme} 이 클래스 {vocab.class_by_prefix(scheme)} 의 개체 id 앞부분과 겹침')
        broader = data.get('broader') or []
        if not isinstance(broader, list):
            errs.append('broader 는 목록이어야 함')
            broader = []
        for b in broader:
            if b == vid:
                errs.append('broader 에 자기 자신이 있음')
            elif b not in vocab.concepts:
                errs.append(f'broader {b} 가 ontology/concepts/ 에 없음')
            elif vocab.concepts[b].get('scheme') != scheme:
                errs.append(f'broader {b} 가 다른 scheme 임')
            elif vid in vocab.concept_ancestors(b):
                errs.append(f'broader {b} 를 따라가면 자기 자신으로 돌아옴')

    elif kind == 'properties':
        if not SNAKE_RE.match(vid):
            errs.append('관계 id 는 영문 snake_case 여야 함')
        domain = data.get('domain')
        if not isinstance(domain, list) or not domain:
            errs.append('domain 이 없음')
        else:
            for d in domain:
                if d not in vocab.classes:
                    errs.append(f'domain {d} 가 ontology/classes/ 에 없음')
        rng = data.get('range')
        if not isinstance(rng, list) or not rng:
            errs.append('range 가 없음')
        else:
            for spec in rng:
                e = range_spec_error(spec, vocab)
                if e:
                    errs.append(e)
        if data.get('cardinality') not in ('one', 'many'):
            errs.append('cardinality 는 one 또는 many 여야 함')
        if data.get('symmetric') not in (None, True, False):
            errs.append('symmetric 은 true 또는 false 여야 함')
        inv = data.get('inverse')
        if inv is not None:
            if not isinstance(inv, str) or not SNAKE_RE.match(inv):
                errs.append('inverse 는 snake_case 이름이어야 함')
            elif inv in vocab.properties:
                errs.append(f'inverse {inv} 가 이미 있는 관계 id 와 겹침')
        if vid in vocab.inverse_names():
            errs.append(f'{vid} 가 다른 관계의 inverse 이름과 겹침')
        if not data.get('builtin'):
            used_by = data.get('used_by')
            if not isinstance(used_by, list) or not used_by:
                errs.append('used_by 가 비어 있음 (이 관계를 쓰는 CQ 를 적어야 함)')
            else:
                for q in used_by:
                    if q not in vocab.questions:
                        errs.append(f'used_by 의 CQ {q} 가 ontology/questions/ 에 없음')

    elif kind == 'questions':
        if not SLUG_RE.match(vid):
            errs.append('CQ id 는 영문 소문자 · 숫자 · 하이픈만 씀')
        if not isinstance(data.get('question'), str) or not data['question'].strip():
            errs.append('question 이 없음')
        if not isinstance(data.get('uses') or [], list):
            errs.append('uses 는 목록이어야 함')

    elif kind == 'rules':
        if not SLUG_RE.match(vid):
            errs.append('규칙 id 는 영문 소문자 · 숫자 · 하이픈만 씀')
        known = set(vocab.properties) | vocab.inverse_names() | BUILTIN_PREDICATES
        conds = data.get('if')
        then = data.get('then')
        bound = set()
        if not isinstance(conds, list) or not conds:
            errs.append('if 가 없음')
            conds = []
        for c in conds:
            if not (isinstance(c, list) and len(c) == 3):
                errs.append(f'if 항목 {c!r} 가 [주어, 관계, 목적어] 형식이 아님')
                continue
            if c[1] not in known:
                errs.append(f'if 의 관계 {c[1]} 가 없음')
            bound |= {t for t in c if isinstance(t, str) and t.startswith('?')}
        if not (isinstance(then, list) and len(then) == 3):
            errs.append('then 이 [주어, 관계, 목적어] 형식이 아님')
        else:
            if then[1] not in vocab.properties:
                errs.append(f'then 의 관계 {then[1]} 가 ontology/properties/ 에 없음')
            free = {t for t in then if isinstance(t, str) and t.startswith('?')} - bound
            if free:
                errs.append(f'then 의 변수 {", ".join(sorted(free))} 가 if 에 없음')

    text_fields = {k: v for k, v in data.items() if k not in ('id', 'added_by')}
    errs.extend(sensitive_reasons(text_fields))
    return errs


def vocab_names(vocab: Vocab):
    """클래스 · 분류 용어의 label · aliases 를 정규화한 이름 → id."""
    names = {}
    for kind in ('classes', 'concepts'):
        for vid, item in vocab.items[kind].items():
            for n in [item.get('label')] + list(item.get('aliases') or []):
                if n:
                    names.setdefault(norm(n), vid)
    return names


def check_vocab_records(records):
    """어휘 파일 전체를 검사한다. 거절된 파일을 빼고 다시 검사하기를 바뀌는 것이 없을 때까지 한다.

    돌려주는 값: (거절되지 않은 어휘, {경로: [이유]})
    """
    rejected = {}
    order = sorted(records, key=lambda r: (r['origin'] != 'core', r.get('order_ts') or 0, r['path']))
    core_ids = {(r['kind'], (r['data'] or {}).get('id')) for r in order if r['origin'] == 'core' and r['data']}
    for r in order:
        if r['origin'] != 'core' and r['data'] and (r['kind'], r['data'].get('id')) in core_ids:
            rejected[r['path']] = ['키트 core/ 에 같은 id 가 있음']
    while True:
        vocab = Vocab()
        for r in order:
            if r['path'] not in rejected and r['data'] and isinstance(r['data'].get('id'), str):
                vocab.add(r['kind'], r['data'], r['path'], r['origin'])
        new = {}
        for r in order:
            if r['path'] in rejected:
                continue
            others = vocab.copy()
            if r['data'] and isinstance(r['data'].get('id'), str):
                others.items[r['kind']].pop(r['data']['id'], None)
                if r['kind'] in ('classes', 'concepts', 'properties'):
                    # 자기 자신을 parent · broader 로 가리키는 경우를 잡기 위해 자신은 넣어 둔다
                    others.add(r['kind'], r['data'], r['path'], r['origin'])
            errs = check_vocab(r, others)
            if errs:
                new[r['path']] = errs
        # 이름 겹침: 먼저 들어온 파일을 남기고 나중 파일을 거절한다
        seen = {}
        prop_seen = {}
        for r in order:
            if r['path'] in rejected or r['path'] in new or not r['data']:
                continue
            target = prop_seen if r['kind'] == 'properties' else seen
            if r['kind'] not in ('classes', 'concepts', 'properties'):
                continue
            vid = r['data'].get('id')
            for n in [r['data'].get('label')] + list(r['data'].get('aliases') or []):
                if not n:
                    continue
                owner = target.get(norm(n))
                if owner and owner != vid:
                    new.setdefault(r['path'], []).append(f'이름 {n!r} 가 {owner} 의 label · aliases 와 겹침')
                else:
                    target[norm(n)] = vid
        if not new:
            return vocab, rejected
        rejected.update(new)


def match_range(o, specs, vocab: Vocab):
    """o 가 맞는 range 를 찾아 o 의 종류(entity · concept · class · literal)를 돌려준다. 없으면 None."""
    for spec in specs or []:
        if not isinstance(spec, str):
            continue
        if spec == 'class':
            if isinstance(o, str) and o in vocab.classes:
                return 'class'
        elif spec.startswith('concept:'):
            if isinstance(o, str) and o in vocab.concepts and vocab.concepts[o].get('scheme') == spec[8:]:
                return 'concept'
        elif spec.startswith('enum:'):
            if isinstance(o, str) and o in spec[5:].split('|'):
                return 'literal'
        elif spec.startswith('literal:'):
            t = spec[8:]
            if t == 'string' and isinstance(o, str) and o.strip():
                return 'literal'
            if t == 'date' and valid_date(o):
                return 'literal'
            if (t == 'quantity' and isinstance(o, dict) and set(o) == {'value', 'unit'}
                    and isinstance(o['value'], (int, float)) and not isinstance(o['value'], bool)
                    and isinstance(o['unit'], str)):
                return 'literal'
            if t == 'time-range' and isinstance(o, str) and TIME_RANGE_RE.match(o):
                return 'literal'
            if t == 'recurrence' and isinstance(o, str) and RECUR_RE.match(o):
                return 'literal'
        elif spec in vocab.classes:
            c = vocab.entity_class(o)
            if c and spec in vocab.class_ancestors(c):
                return 'entity'
    return None


def check_fact(data, path, vocab: Vocab):
    """사실 파일 하나를 검사한다. 돌려주는 값: ([이유], o 의 종류)"""
    errs = []
    unknown = sorted(set(data) - FACT_KEYS)
    if unknown:
        errs.append(f'모르는 필드: {", ".join(unknown)}')
    for k in ('id', 'op', 's', 'p', 'o', 'source', 'agent', 'at'):
        if data.get(k) in (None, '', []):
            errs.append(f'{k} 가 없음')
    if errs:
        return errs, None
    fid = data['id']
    m = FACT_ID_RE.match(str(fid))
    if not m:
        errs.append('id 가 f-<YYYYMMDDTHHMMSS>-<에이전트>-<16진수 4자리> 형식이 아님')
    else:
        stem = os.path.basename(path)
        if stem.endswith('.yaml'):
            stem = stem[:-5]
        if stem != fid:
            errs.append('파일 이름이 id 와 다름')
        parts = path.replace(os.sep, '/').split('/')
        if 'facts' in parts:
            i = len(parts) - 1 - parts[::-1].index('facts')
            if len(parts) >= i + 4 and (parts[i + 1], parts[i + 2]) != (m.group(1), m.group(2)):
                errs.append(f'경로가 facts/{m.group(1)}/{m.group(2)}/ 가 아님')
        if data['agent'] != m.group(5):
            errs.append('agent 가 id 의 에이전트 이름과 다름')
    if data['op'] not in ('assert', 'retract'):
        errs.append('op 는 assert 또는 retract 여야 함')
    if data['source'] == 'user':
        if data['agent'] != MIGRATION_AGENT and (not isinstance(data.get('quote'), str) or not data['quote'].strip()):
            errs.append('source: user 인데 quote(사용자가 한 말)가 없음')
    elif data['source'] == 'observed':
        if not data.get('evidence'):
            errs.append('source: observed 인데 evidence(확인한 곳)가 없음')
    else:
        errs.append('source 는 user 또는 observed 여야 함')
    if parse_at(data['at']) is None:
        errs.append('at 이 시간대가 붙은 ISO 시각이 아님 (예: 2026-12-23T09:11:00+09:00)')
    rep = data.get('replaces')
    if rep is not None and (not isinstance(rep, list) or not all(isinstance(x, str) and FACT_ID_RE.match(x) for x in rep)):
        errs.append('replaces 는 fact id 목록이어야 함')
    if data.get('valid_to') is not None and not valid_date(data['valid_to']):
        errs.append('valid_to 는 YYYY-MM-DD 날짜여야 함')

    okind = None
    p = data['p']
    prop = vocab.properties.get(p)
    if not prop:
        errs.append(f'p: {p} 가 ontology/properties/ 에 없음')
    else:
        s = data['s']
        cls = vocab.entity_class(s)
        if not cls:
            errs.append(f's: {s} 의 앞부분이 어떤 클래스의 개체 id 형식(<클래스 소문자>/<slug>)과도 맞지 않음')
        elif not set(vocab.class_ancestors(cls)) & set(prop.get('domain') or []):
            errs.append(f's: {s} 의 클래스 {cls} 가 {p} 의 domain {prop.get("domain")} 에 들지 않음')
        okind = match_range(data['o'], prop.get('range'), vocab)
        if okind is None:
            errs.append(f'o: {data["o"]!r} 가 {p} 의 range {prop.get("range")} 에 맞지 않음')
    errs.extend(sensitive_reasons([data.get('o'), data.get('quote'), data.get('evidence')]))
    return errs, okind


def check_fact_records(records, vocab: Vocab):
    """사실 파일 전체를 검사한다. 돌려주는 값: ([통과한 사실], {경로: [이유]})"""
    rejected, valid = {}, []
    for r in records:
        if r.get('parse_error'):
            rejected[r['path']] = [r['parse_error']]
            continue
        errs, okind = check_fact(r['data'], r['path'], vocab)
        if errs:
            rejected[r['path']] = errs
            continue
        f = dict(r['data'])
        f['okind'] = okind
        f['path'] = r['path']
        f['at_dt'] = parse_at(f['at'])
        f['replaces'] = list(f.get('replaces') or [])
        valid.append(f)
    # 개체 이름(label · alias)이 어휘나 다른 개체 이름과 겹치면 나중 사실을 거절한다
    names = vocab_names(vocab)
    owners = {}
    keep = []
    for f in sorted(valid, key=lambda x: (x['at_dt'], x['id'])):
        if f['p'] in ('label', 'alias') and f['op'] == 'assert':
            n = norm(f['o'])
            if n in names:
                rejected[f['path']] = [f'이름 {f["o"]!r} 가 어휘 {names[n]} 의 label · aliases 와 겹침']
                continue
            if owners.get(n, f['s']) != f['s']:
                rejected[f['path']] = [f'이름 {f["o"]!r} 가 개체 {owners[n]} 의 이름과 겹침']
                continue
            owners[n] = f['s']
        keep.append(f)
    return keep, rejected


# ---------------------------------------------------------------- 파일 읽기 · git

def git(root, *args):
    r = subprocess.run(['git', '-C', root, *args], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip())
    return r.stdout


def git_history(root):
    """facts/ · ontology/ · views/ 를 건드린 커밋을 오래된 것부터 읽는다. git 레포가 아니면 None."""
    try:
        git(root, 'rev-parse', '--is-inside-work-tree')
        head = git(root, 'rev-parse', 'HEAD').strip()
    except (RuntimeError, FileNotFoundError):
        return None
    out = git(root, 'log', '--reverse', '--no-renames', '--format=C%x09%H%x09%aI%x09%an',
              '--name-status', '--', 'facts', 'ontology', 'views')
    hist = {'head': head, 'added': {}, 'fact_changes': [], 'view_commits': []}
    cur = None
    for line in out.splitlines():
        if not line.strip():
            continue
        cols = line.split('\t')
        if cols[0] == 'C':
            cur = {'sha': cols[1], 'at': cols[2], 'author': cols[3]}
            continue
        status, path = cols[0], cols[-1]
        if path.startswith('views/'):
            if cur['author'] != BOT_NAME and (not hist['view_commits'] or hist['view_commits'][-1]['sha'] != cur['sha']):
                hist['view_commits'].append(dict(cur))
            continue
        if status == 'A' and path not in hist['added']:
            hist['added'][path] = dict(cur)
        elif status in ('M', 'D') and path.startswith('facts/') and path in hist['added']:
            hist['fact_changes'].append(dict(cur, path=path, status=status))
    return hist


def walk_yaml(base):
    out = []
    if not os.path.isdir(base):
        return out
    for d, _, files in os.walk(base):
        for f in files:
            if f.endswith('.yaml'):
                out.append(os.path.join(d, f))
    return sorted(out)


def load_vocab_records(root, kit, hist=None):
    recs = []
    for origin, base, prefix in (('core', os.path.join(kit, 'core'), 'core'),
                                 ('data', os.path.join(root, 'ontology'), 'ontology')):
        for kind in VOCAB_KINDS:
            kdir = os.path.join(base, kind)
            for full in walk_yaml(kdir):
                sub = os.path.relpath(full, kdir).replace(os.sep, '/').split('/')
                rel = f'{prefix}/{kind}/' + '/'.join(sub)
                with open(full, encoding='utf-8') as fh:
                    data, err = read_yaml_text(fh.read())
                added = (hist or {}).get('added', {}).get(rel) if origin == 'data' else None
                # 이름이 겹칠 때 어느 파일이 먼저인지 정하는 값. 커밋되지 않은 파일은 수정 시각을 쓴다
                order_ts = dt.datetime.fromisoformat(added['at']).timestamp() if added else os.path.getmtime(full)
                recs.append({'kind': kind, 'path': rel, 'origin': origin, 'data': data, 'parse_error': err,
                             'expected_id': expected_vocab_id(kind, sub),
                             'added_at': added['at'] if added else None, 'order_ts': order_ts,
                             'agent': (data or {}).get('added_by')})
    return recs


def load_fact_records(root, hist=None):
    """사실 파일을 읽는다. 처음 커밋 뒤 고쳐지거나 지워진 파일은 처음 커밋된 내용을 쓴다."""
    texts = {}
    for full in walk_yaml(os.path.join(root, 'facts')):
        rel = os.path.relpath(full, root).replace(os.sep, '/')
        with open(full, encoding='utf-8') as fh:
            texts[rel] = fh.read()
    if hist:
        for ch in hist['fact_changes']:
            first = hist['added'][ch['path']]
            try:
                texts[ch['path']] = git(root, 'show', f'{first["sha"]}:{ch["path"]}')
            except RuntimeError:
                pass
    recs = []
    for rel in sorted(texts):
        data, err = read_yaml_text(texts[rel])
        added = (hist or {}).get('added', {}).get(rel)
        recs.append({'kind': 'fact', 'path': rel, 'data': data, 'parse_error': err,
                     'added_at': added['at'] if added else None,
                     'agent': (data or {}).get('agent') if data else None})
    return recs


def check_repo(root, kit, hist=None):
    vrecs = load_vocab_records(root, kit, hist)
    frecs = load_fact_records(root, hist)
    vocab, vrej = check_vocab_records(vrecs)
    facts, frej = check_fact_records(frecs, vocab)
    rejected = []
    for recs, rej in ((vrecs, vrej), (frecs, frej)):
        by_path = {r['path']: r for r in recs}
        for path in sorted(rej):
            r = by_path[path]
            first = r.get('added_at')
            if not first and r['kind'] == 'fact' and r['data'] and parse_at(r['data'].get('at')):
                first = r['data']['at']
            rejected.append({'path': path, 'kind': r['kind'], 'agent': r.get('agent'),
                             'fact_id': (r['data'] or {}).get('id') if r['kind'] == 'fact' else None,
                             'first': first, 'reasons': rej[path]})
    return vocab, facts, rejected


# ---------------------------------------------------------------- CLI

def guess_kind(path, data):
    parts = path.replace(os.sep, '/').split('/')
    for k in VOCAB_KINDS:
        if k in parts:
            i = len(parts) - 1 - parts[::-1].index(k)
            return k, parts[i + 1:]
    if isinstance(data, dict) and 'op' in data:
        return 'fact', None
    return None, None


def main_local(ontology_json, files):
    with open(ontology_json, encoding='utf-8') as fh:
        base = Vocab.from_json(json.load(fh))
    bad = 0
    for path in files:
        with open(path, encoding='utf-8') as fh:
            data, err = read_yaml_text(fh.read())
        if err:
            errs = [err]
        else:
            kind, sub = guess_kind(path, data)
            if kind == 'fact':
                errs, _ = check_fact(data, path, base)
            elif kind:
                vocab = base.copy()
                if isinstance(data.get('id'), str):
                    vocab.items[kind].pop(data['id'], None)
                    if kind in ('classes', 'concepts', 'properties'):
                        vocab.add(kind, data, path, 'data')
                rec = {'kind': kind, 'path': path, 'data': data, 'expected_id': expected_vocab_id(kind, sub)}
                errs = check_vocab(rec, vocab)
            else:
                errs = ['사실 파일인지 어휘 파일인지 알 수 없음 (어휘 파일은 ontology/<종류>/ 경로로 저장해서 검사)']
        if errs:
            bad += 1
            print(f'거절 {path}')
            for e in errs:
                print(f'  - {e}')
        else:
            print(f'통과 {path}')
    return 1 if bad else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description='개인 온톨로지 검사기')
    ap.add_argument('--ontology', help='views/ontology.json 경로 (파일 하나씩 검사할 때)')
    ap.add_argument('--all', action='store_true', help='데이터 레포 전체 검사')
    ap.add_argument('--root', default='.', help='데이터 레포 경로')
    ap.add_argument('--kit', default=os.path.dirname(os.path.dirname(os.path.abspath(__file__))), help='키트 레포 경로')
    ap.add_argument('files', nargs='*')
    a = ap.parse_args(argv)
    if a.all:
        hist = git_history(a.root)
        _, facts, rejected = check_repo(a.root, a.kit, hist)
        for r in rejected:
            print(f'거절 {r["path"]}')
            for e in r['reasons']:
                print(f'  - {e}')
        print(f'통과한 사실 {len(facts)}개, 거절 {len(rejected)}개')
        return 1 if rejected else 0
    if not a.ontology or not a.files:
        ap.error('--all 또는 --ontology <ontology.json> <파일> 을 줘야 함')
    return main_local(a.ontology, a.files)


if __name__ == '__main__':
    sys.exit(main())
