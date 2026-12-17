# personal-ontology-kit

개인비서 AI 에이전트 여러 개가 사용자 한 사람에 대한 정보를 같은 어휘로 함께 쌓고 읽도록 하는 개인 온톨로지 도구다.
사용자 정보(사실)는 이 레포에 두지 않는다. 사용자는 private 데이터 레포를 따로 만들고, 데이터 레포의 GitHub Action 이 이 레포를 불러 검사 · 빌드를 한다.

## 어떻게 동작하나

1. 에이전트는 데이터 레포를 클론하지 않고 GitHub API 로 사실 파일(트리플 하나가 파일 하나)을 새로 만든다.
2. 파일이 main 에 들어오면 데이터 레포의 Action 이 이 레포의 `action.yml` 을 부른다.
3. `tools/build.py` 가 모든 파일을 검사하고, 통과한 사실로 지금 참인 값을 정하고, 규칙으로 추론하고, `views/` 를 다시 만들어 커밋한다.
4. 에이전트는 다음 대화에서 `AGENTS.md` 와 `views/graph.json` · `views/ontology.json` 을 읽고 CQ(에이전트가 답해야 할 질문)에 답한다.
5. 두 에이전트가 같은 값을 다르게 바꾸면 `views/conflicts.md` 에 올라가고, 에이전트가 대화 중에 사용자에게 한 번 묻는다. 사람이 끼는 곳은 이것 하나다.

설계 층 · 온톨로지 그래프 · 에이전트 사용 순서는 [docs/sequence.html](https://wizardee.github.io/personal-ontology-kit/sequence.html) 에 가상 예제 데이터로 그려 두었다.

절차 전체는 [AGENTS.md](AGENTS.md) 에 있다.

## 레포 구조

```
action.yml               데이터 레포 Action 이 부르는 검사 · 빌드 · 커밋 단계
core/                    모든 데이터 레포가 같이 쓰는 어휘
  classes/               Thing · Agent · Person · Group · Event · Trip · Place · Project · Goal · Subscription
  properties/            기본 관계 is_a · label · alias · note
tools/validate.py        검사기. 에이전트가 PUT 전에 파일 하나씩 검사할 때도 쓴다
tools/build.py           views/ 생성
examples/sample/         가상 인물 데이터. 테스트가 쓴다
tests/                   pytest
AGENTS.md                에이전트 절차 템플릿. 데이터 레포로 복사해서 쓴다
```

## 데이터 레포 구조

```
AGENTS.md
ontology/
  classes/<Class>.yaml            core 에 없는 클래스
  concepts/<scheme>/<slug>.yaml   분류 용어 (음식 · 장소 종류 · 활동 등)
  properties/<id>.yaml            관계. used_by 에 쓰는 CQ 가 있어야 한다
  questions/<id>.yaml             CQ
  rules/<id>.yaml                 추론 규칙
facts/<YYYY>/<MM>/<fact id>.yaml  사실. 새 파일로만 쓴다
views/                            빌드 산출물. 에이전트는 읽기만 한다
  graph.json · ontology.json · validate.py
  entities/ · index.md · changes.md · conflicts.md · rejected.md
.github/workflows/build.yml
```

## 데이터 레포 만들기

1. private 레포를 만들고 위 구조로 `ontology/` · `facts/` 를 채운다. 예는 `examples/sample/` 에 있다.
2. 이 레포의 `AGENTS.md` 를 데이터 레포 맨 위에 복사하고 레포 이름과 에이전트 이름을 채운다.
3. `.github/workflows/build.yml` 을 만든다.

```yaml
name: build
on:
  push:
    branches: [main]
    paths-ignore: ['views/**']
  schedule:
    - cron: '0 21 * * *'        # 매일 06:00 KST. valid_to · 7일 표시처럼 날짜로 바뀌는 views 갱신
  workflow_dispatch:
concurrency:
  group: build
  cancel-in-progress: false
permissions:
  contents: write
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          ref: main
          fetch-depth: 0          # 사실 파일이 처음 커밋된 뒤 고쳐졌는지 보려고 전체 히스토리가 필요하다
      - uses: <owner>/personal-ontology-kit@v0.1.0
```

4. 에이전트마다 데이터 레포 하나에 Contents 읽기 · 쓰기만 준 fine-grained 토큰을 만들어 준다.

5. 에이전트마다 아래 글을 시스템 지침 · 메모리처럼 대화가 바뀌어도 남는 곳에 넣는다. 대화 하나에만 붙이면 새 대화에서 에이전트가 레포를 모른다. 에이전트마다 다른 곳은 <에이전트> 하나다.

```text
너는 내 개인 온톨로지 레포 <owner>/<데이터 레포> 를 GitHub API 로 읽고 쓴다.
1. 네 에이전트 이름은 <에이전트> 다. 사실 파일의 agent 값과 fact id 에 이 이름을 쓴다.
2. 절차는 레포 맨 위 AGENTS.md 에 있다. 개인 맥락이 필요한 대화마다 GET /repos/<owner>/<데이터 레포>/contents/AGENTS.md?ref=main 으로 다시 읽고 그대로 따른다.
3. 레포를 클론하지 않는다. 파일은 GET 으로 읽고, 새 파일은 sha 없이 PUT 한다. views/ 는 읽기만 한다.
4. AGENTS.md 는 고치지 않는다. 고칠 내용이 있으면 나에게 말한다.
5. 토큰은 이 레포 Contents 읽기 · 쓰기만 된다. 토큰 값을 대화나 파일에 쓰지 않는다.
```

## 로컬에서 돌리기

```sh
python3 -m pip install pyyaml pytest
python3 -m pytest -q tests
python3 tools/build.py --root examples/sample --kit . --no-git --out /tmp/sample-views
python3 tools/validate.py --all --root <데이터 레포> --kit .
```

## 검사하는 것

1. 사실 파일 필드 형식, `source: user` 면 `quote`, `observed` 면 `evidence`.
2. 관계가 정의돼 있는지, 주어 클래스가 domain 에, 값이 range 에 드는지.
3. 사실 파일이 처음 커밋된 뒤 고쳐지거나 지워졌는지. 그랬으면 처음 커밋된 내용을 쓴다.
4. 에이전트 커밋이 `views/` 를 건드렸는지.
5. 어휘 파일 id 와 경로, 관계의 `used_by`, 분류 용어의 `broader`, label · aliases 겹침.
6. 휴대폰 · 카드 · 계좌 번호 모양의 숫자, 비밀값을 뜻하는 단어.

검사에 떨어진 파일은 views 에서 빠지고 `views/rejected.md` 에 적힌다.

## 빌드가 하는 추론

1. 개체 id 앞부분으로 클래스를 정하고 상위 클래스까지 붙인다(`trip/x` → Trip · Event · Thing).
2. 분류 용어 상하위 전이(`broader_any`).
3. 대칭 관계(`symmetric: true`)와 역관계(`inverse`).
4. `ontology/rules/` 의 if-then 규칙.

추론한 트리플은 `graph.json` 에서 `derived_by` 로 구분한다.
