import datetime as dt
import json
import os
import shutil
import subprocess
import sys

import pytest
import yaml

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(KIT, 'tools'))
import build  # noqa: E402
import validate  # noqa: E402

SAMPLE = os.path.join(KIT, 'examples', 'sample')
NOW = dt.datetime(2026, 1, 15, 9, 0, tzinfo=validate.KST)


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / 'data'
    shutil.copytree(SAMPLE, root)
    return root


def fact(root, ts, agent, s, p, o, op='assert', hexid='beef', quote='사용자가 한 말', **extra):
    fid = f'f-{ts.replace("-", "").replace(":", "")}-{agent}-{hexid}'
    data = {'id': fid, 'op': op, 's': s, 'p': p, 'o': o, 'source': 'user', 'quote': quote,
            'evidence': None, 'agent': agent, 'at': f'{ts}+09:00', 'replaces': [], 'valid_to': None}
    data.update(extra)
    path = root / 'facts' / ts[:4] / ts[5:7] / f'{fid}.yaml'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding='utf-8')
    return fid


def vocab_file(root, rel, data):
    path = root / 'ontology' / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding='utf-8')


def run(root, now=NOW, use_git=False):
    r = build.build(str(root), KIT, now, use_git=use_git)
    graph = json.loads((root / 'views' / 'graph.json').read_text(encoding='utf-8'))
    return r, graph


def has(graph, s, p, o, derived=None):
    for t in graph['triples']:
        if t['s'] == s and t['p'] == p and t['o'] == o:
            return derived is None or t.get('derived_by') == derived
    return False


def test_sample_builds_with_inference(repo):
    r, g = run(repo)
    assert r['rejected'] == [] and r['conflicts'] == 0
    assert has(g, 'person/jiwoo', 'spouse_of', 'person/me', 'symmetric:spouse_of')
    assert has(g, 'person/jiwoo', 'cannot_eat', 'food/oyster', 'food-broader')
    assert has(g, 'group/book-club', 'cannot_eat', 'food/oyster', 'group-diet')
    assert has(g, 'group/book-club', 'has_member', 'person/dohyun', 'inverse:member_of')
    assert has(g, 'person/me', 'is_a', 'Agent', 'id-prefix')
    assert g['names']['person/jiwoo']['label'] == '지우'
    for name in ('ontology.json', 'index.md', 'changes.md', 'conflicts.md', 'rejected.md', 'validate.py'):
        assert (repo / 'views' / name).exists()
    assert (repo / 'views' / 'entities' / 'person' / 'jiwoo.md').exists()


def test_undefined_property_is_rejected_then_closed_by_replaces(repo):
    bad = fact(repo, '2026-01-13T10:00:00', 'alpha', 'person/jiwoo', 'cannot_eat_spicy', True)
    r, g = run(repo)
    assert [x['fact_id'] for x in r['rejected']] == [bad]
    text = (repo / 'views' / 'rejected.md').read_text(encoding='utf-8')
    assert 'cannot_eat_spicy 가 ontology/properties/ 에 없음' in text and '처음 거절: 2026-01-13' in text
    assert '7일 지남' not in text
    _, _ = run(repo, now=NOW + dt.timedelta(days=5))
    assert '7일 지남' in (repo / 'views' / 'rejected.md').read_text(encoding='utf-8')
    vocab_file(repo, 'concepts/food/spicy.yaml', {'id': 'food/spicy', 'scheme': 'food', 'label': '매운 음식', 'added_by': 'alpha'})
    fact(repo, '2026-01-14T10:00:00', 'beta', 'person/jiwoo', 'cannot_eat', 'food/spicy', replaces=[bad])
    r, g = run(repo)
    assert has(g, 'person/jiwoo', 'cannot_eat', 'food/spicy')
    assert '열린 항목 없음' in (repo / 'views' / 'rejected.md').read_text(encoding='utf-8')


def test_one_relation_conflict_and_resolution(repo):
    old = 'f-20260112T080000-gamma-0c01'
    a = fact(repo, '2026-01-14T09:00:00', 'alpha', 'person/me', 'contact_window', '07:00-21:30', replaces=[old], hexid='aaaa')
    b = fact(repo, '2026-01-14T09:00:30', 'beta', 'person/me', 'contact_window', '06:30-22:00', replaces=[old], hexid='bbbb')
    r, g = run(repo)
    assert r['conflicts'] == 1
    assert has(g, 'person/me', 'contact_window', '06:30-22:00')
    text = (repo / 'views' / 'conflicts.md').read_text(encoding='utf-8')
    assert a in text and b in text
    fact(repo, '2026-01-14T12:00:00', 'gamma', 'person/me', 'contact_window', '07:00-22:00', replaces=[a, b])
    r, g = run(repo)
    assert r['conflicts'] == 0
    assert has(g, 'person/me', 'contact_window', '07:00-22:00')
    assert not has(g, 'person/me', 'contact_window', '06:30-22:00')


def test_many_relation_assert_retract_within_24h_is_conflict(repo):
    fact(repo, '2026-01-14T09:00:00', 'alpha', 'person/jiwoo', 'cannot_eat', 'food/seafood', op='retract', quote='이제 해산물 먹어')
    r, g = run(repo)
    assert r['conflicts'] == 0
    assert not has(g, 'person/jiwoo', 'cannot_eat', 'food/seafood')
    fact(repo, '2026-01-14T10:00:00', 'beta', 'person/jiwoo', 'cannot_eat', 'food/seafood', quote='지우 해산물 못 먹어', hexid='cafe')
    r, g = run(repo)
    assert r['conflicts'] == 1
    assert has(g, 'person/jiwoo', 'cannot_eat', 'food/seafood')


def test_sensitive_values_are_rejected(repo):
    fact(repo, '2026-01-14T09:00:00', 'alpha', 'person/me', 'note', '내 번호는 010-1234-5678', hexid='0001')
    fact(repo, '2026-01-14T09:00:01', 'alpha', 'person/me', 'note', '카드 1234 5678 9012 3456', hexid='0002')
    fact(repo, '2026-01-14T09:00:02', 'alpha', 'person/me', 'note', '계좌 110-123-456789', hexid='0003')
    fact(repo, '2026-01-14T09:00:03', 'alpha', 'person/me', 'note', 'github token 은 금고에 있다', hexid='0004')
    fact(repo, '2026-01-14T09:00:04', 'alpha', 'person/me', 'note', '모임은 2027-01-31 부터 08:00-22:00', hexid='0005')
    r, _ = run(repo)
    reasons = {x['fact_id'][-4:]: ' '.join(x['reasons']) for x in r['rejected']}
    assert '휴대폰' in reasons['0001'] and '카드' in reasons['0002'] and '계좌' in reasons['0003'] and '비밀값' in reasons['0004']
    assert '0005' not in reasons


def test_property_without_used_by_is_rejected_with_its_facts(repo):
    vocab_file(repo, 'properties/hobby.yaml', {'id': 'hobby', 'label': '취미', 'domain': ['Person'], 'range': ['literal:string'],
                                               'cardinality': 'many', 'used_by': [], 'added_by': 'alpha'})
    fid = fact(repo, '2026-01-14T09:00:00', 'alpha', 'person/me', 'hobby', '등산')
    r, _ = run(repo)
    paths = {x['path']: x for x in r['rejected']}
    assert 'used_by' in ' '.join(paths['ontology/properties/hobby.yaml']['reasons'])
    assert any(x['fact_id'] == fid for x in r['rejected'])


def test_domain_and_range_are_checked(repo):
    fact(repo, '2026-01-14T09:00:00', 'alpha', 'group/book-club', 'spouse_of', 'person/me', hexid='0001')
    fact(repo, '2026-01-14T09:00:01', 'alpha', 'person/me', 'cannot_eat', 'activity/hiking', hexid='0002')
    fact(repo, '2026-01-14T09:00:02', 'alpha', 'person/me', 'contact_window', '아침부터', hexid='0003')
    r, _ = run(repo)
    reasons = {x['fact_id'][-4:]: ' '.join(x['reasons']) for x in r['rejected']}
    assert 'domain' in reasons['0001'] and 'range' in reasons['0002'] and 'range' in reasons['0003']


def test_alias_overlap_rejects_later_file(repo):
    vocab_file(repo, 'concepts/food/oyster-soup.yaml', {'id': 'food/oyster-soup', 'scheme': 'food', 'label': '굴국',
                                                        'aliases': ['해물'], 'added_by': 'beta'})
    fid = fact(repo, '2026-01-14T09:00:00', 'alpha', 'person/minji', 'label', '지우')
    r, _ = run(repo)
    paths = {x['path']: ' '.join(x['reasons']) for x in r['rejected']}
    assert '겹침' in paths['ontology/concepts/food/oyster-soup.yaml']
    assert any(x['fact_id'] == fid and '겹침' in ' '.join(x['reasons']) for x in r['rejected'])


def test_missing_quote_and_bad_id(repo):
    fact(repo, '2026-01-14T09:00:00', 'alpha', 'person/me', 'note', '메모', quote=None, hexid='0001')
    path = repo / 'facts' / '2026' / '01' / 'f-20260114T090001-alpha-0002.yaml'
    path.write_text(yaml.safe_dump({'id': 'f-20260114T090001-beta-0002', 'op': 'assert', 's': 'person/me', 'p': 'note',
                                    'o': '메모', 'source': 'user', 'quote': '메모', 'agent': 'beta',
                                    'at': '2026-01-14T09:00:01+09:00'}, allow_unicode=True), encoding='utf-8')
    r, _ = run(repo)
    reasons = {x['path']: ' '.join(x['reasons']) for x in r['rejected']}
    assert 'quote' in reasons['facts/2026/01/f-20260114T090000-alpha-0001.yaml']
    assert '파일 이름' in reasons['facts/2026/01/f-20260114T090001-alpha-0002.yaml']


def test_valid_to_moves_fact_to_past(repo):
    fact(repo, '2026-01-14T09:00:00', 'alpha', 'person/me', 'note', '이번 주는 재택', valid_to='2026-01-14')
    r, g = run(repo)
    assert not has(g, 'person/me', 'note', '이번 주는 재택')
    assert any(t['o'] == '이번 주는 재택' for t in g['past'])
    assert '지난 일' in (repo / 'views' / 'entities' / 'person' / 'me.md').read_text(encoding='utf-8')


def git_cmd(root, *args, author='alpha-bot'):
    env = dict(os.environ, GIT_AUTHOR_NAME=author, GIT_AUTHOR_EMAIL='a@example.com',
               GIT_COMMITTER_NAME=author, GIT_COMMITTER_EMAIL='a@example.com')
    subprocess.run(['git', '-C', str(root), *args], check=True, capture_output=True, env=env)


def test_modified_fact_uses_first_committed_content(repo):
    git_cmd(repo, 'init', '-q', '-b', 'main')
    git_cmd(repo, 'add', '.')
    git_cmd(repo, 'commit', '-q', '-m', 'init')
    path = repo / 'facts' / '2026' / '01' / 'f-20260110T090003-alpha-0a04.yaml'
    path.write_text(path.read_text(encoding='utf-8').replace('food/seafood', 'food/cilantro'), encoding='utf-8')
    git_cmd(repo, 'commit', '-q', '-am', 'edit', author='beta-bot')
    r, g = run(repo, use_git=True)
    assert has(g, 'person/jiwoo', 'cannot_eat', 'food/seafood')
    assert not has(g, 'person/jiwoo', 'cannot_eat', 'food/cilantro')
    text = (repo / 'views' / 'rejected.md').read_text(encoding='utf-8')
    assert 'f-20260110T090003-alpha-0a04.yaml' in text and '고침' in text
    assert g['built_from']


def test_local_validation_with_ontology_json(repo, tmp_path, capsys):
    run(repo)
    onto = repo / 'views' / 'ontology.json'
    good = tmp_path / 'f-20260114T090000-alpha-1234.yaml'
    good.write_text(yaml.safe_dump({'id': 'f-20260114T090000-alpha-1234', 'op': 'assert', 's': 'person/me', 'p': 'cannot_eat',
                                    'o': 'food/oyster', 'source': 'user', 'quote': '굴 못 먹어', 'agent': 'alpha',
                                    'at': '2026-01-14T09:00:00+09:00'}, allow_unicode=True), encoding='utf-8')
    bad = tmp_path / 'f-20260114T090000-alpha-5678.yaml'
    bad.write_text(yaml.safe_dump({'id': 'f-20260114T090000-alpha-5678', 'op': 'assert', 's': 'person/me', 'p': 'dislikes',
                                   'o': 'food/oyster', 'source': 'user', 'quote': '굴 싫어', 'agent': 'alpha',
                                   'at': '2026-01-14T09:00:00+09:00'}, allow_unicode=True), encoding='utf-8')
    assert validate.main(['--ontology', str(onto), str(good)]) == 0
    assert validate.main(['--ontology', str(onto), str(good), str(bad)]) == 1
    out = capsys.readouterr().out
    assert 'dislikes 가 ontology/properties/ 에 없음' in out
    vfile = tmp_path / 'ontology' / 'properties' / 'dislikes.yaml'
    vfile.parent.mkdir(parents=True)
    vfile.write_text(yaml.safe_dump({'id': 'dislikes', 'label': '싫어함', 'domain': ['Agent'], 'range': ['concept:food'],
                                     'cardinality': 'many', 'used_by': ['meal-with-spouse'], 'added_by': 'alpha'},
                                    allow_unicode=True), encoding='utf-8')
    assert validate.main(['--ontology', str(onto), str(vfile)]) == 0


def test_validate_all_cli(repo):
    assert validate.main(['--all', '--root', str(repo), '--kit', KIT]) == 0
    fact(repo, '2026-01-14T09:00:00', 'alpha', 'person/me', 'unknown_rel', 'x')
    assert validate.main(['--all', '--root', str(repo), '--kit', KIT]) == 1
