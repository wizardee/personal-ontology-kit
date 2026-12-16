# 에이전트 절차 (템플릿)

데이터 레포를 만들 때 이 파일을 데이터 레포 맨 위에 복사하고 <owner>/<데이터 레포> 와 에이전트 이름을 채운다.

이 레포(<owner>/<데이터 레포>)는 사용자 한 사람에 대한 개인 온톨로지다. 개인비서 에이전트(여러 에이전트)가 사람 확인 없이 읽고, 쓰고, 병합한다.
에이전트는 레포를 클론하지 않고 GitHub API 로 파일을 읽고 만든다.

## 1. 원칙

1. 클래스 · 분류 용어 · 관계는 `ontology/` 와 키트 `core/` 에 정의된 것만 쓴다. 정의되지 않은 것을 쓰면 빌드의 검사가 거절한다.
2. 관계는 CQ(에이전트가 답해야 할 질문)에 쓰이는 것만 등록한다.
3. 사실은 트리플(주어 · 관계 · 목적어) 하나를 파일 하나로 쓴다. 한 번 쓴 사실 파일은 고치거나 지우지 않고, 바꿀 때는 새 사실 파일을 쓴다.
4. 추론한 사실은 파일로 쓰지 않는다. 빌드가 `ontology/rules/` 로 만든다.
5. `views/` 는 빌드(GitHub Action)만 쓴다. 에이전트는 읽기만 한다.
6. 사람은 `views/conflicts.md` 에 올라온 항목에만, 대화 중에 답한다.

## 2. ID 규칙

| 대상 | 형식 | 예 |
|---|---|---|
| 클래스 | 영문 PascalCase | `Person`, `Trip` |
| 분류 용어 | `<scheme>/<slug>` | `food/seafood` |
| 관계 | 영문 snake_case | `cannot_eat` |
| 개체 | `<클래스 소문자(케밥)>/<slug>` | `person/me`, `trip/jeju-2027-05` |
| CQ · 규칙 | slug | `group-venue` |
| 사실 | `f-<YYYYMMDDTHHMMSS>-<에이전트>-<16진수 4자리>` (시각은 KST) | `f-20261223T091100-alpha-c21e` |

일련번호는 쓰지 않는다. 한국어 이름은 `label`, 다른 이름은 `aliases` 에 쓴다.
개체의 클래스는 id 앞부분으로 정해진다. `trip/jeju-2027-05` 는 Trip 이고, 빌드가 Event · Thing 까지 붙인다.

## 3. 사실 파일

```yaml
# facts/2026/12/f-20261223T091100-alpha-c21e.yaml
id: f-20261223T091100-alpha-c21e
op: assert                   # assert | retract
s: person/jiwoo
p: cannot_eat
o: food/oyster               # 개체 · 용어 id, 또는 값 (날짜 "2027-01-31", 수량 {value: 65, unit: kg})
source: user                 # user | observed
quote: "지우는 굴 못 먹어"      # user 면 필수. 사용자가 한 말 그대로
evidence: null               # observed 면 필수. 확인한 곳 (페이지 주소, 캘린더 이벤트 id 등)
agent: alpha
at: 2026-12-23T09:11:00+09:00
replaces: []                 # 대체하는 fact id
valid_to: null               # 이 날이 지나면 참이 아니다
```

값 형식은 관계의 range 로 정해진다.

| range | 값 예 |
|---|---|
| 클래스 이름 (`Person`) | 그 클래스의 개체 id |
| `concept:<scheme>` | 그 scheme 의 분류 용어 id |
| `literal:string` | 글 |
| `literal:date` | `"2027-01-31"` |
| `literal:quantity` | `{value: 65, unit: kg}` |
| `literal:time-range` | `"08:00-22:00"` |
| `literal:recurrence` | `daily`, `weekly:FRI`, `monthly:15` |
| `enum:a\|b` | 목록에 있는 값 하나 |

빌드가 지금 값을 정하는 방법:

1. 다른 사실의 `replaces` 에 들어간 사실은 더는 참이 아니다.
2. many 관계: 같은 (s, p, o) 의 assert · retract 중 `at` 이 가장 늦은 것이 assert 면 참이다.
3. one 관계: 남은 assert 가 지금 값이다. 값이 다른 assert 가 둘 이상 남으면 `at` 이 늦은 것을 쓰고 `conflicts.md` 에 올린다.
4. `valid_to` 가 지난 사실은 「지난 일」로 옮긴다.

## 4. GitHub API

| 하는 일 | REST API | MCP 도구 |
|---|---|---|
| 파일 읽기 | `GET /repos/<owner>/<데이터 레포>/contents/<path>?ref=main` | 파일 읽기 |
| 새 파일 만들기 | `PUT /repos/<owner>/<데이터 레포>/contents/<path>`, 본문에 `message` · `content`(base64) · `branch: main` · `committer`. `sha` 는 넣지 않는다 | 파일 만들기 (branch main) |
| 기존 어휘 파일 고치기 | 같은 PUT 에 읽었을 때의 `sha` 를 넣는다 | 파일 고치기 |

1. `sha` 없이 PUT 했는데 같은 경로에 파일이 이미 있으면 GitHub 이 거절한다. 다른 에이전트가 만든 파일을 덮어쓰지 않는다.
2. 이 API 를 병렬로 부르면 요청끼리 충돌해 오류가 날 수 있다. 오류가 나면 몇 초 기다렸다가 같은 요청을 다시 보내고, 3번까지 한다.
3. 커밋 메시지는 `fact(<에이전트>): <s> <p> <o>` 또는 `vocab(<에이전트>): <파일 경로>`, committer 이름은 도구가 지원하면 `<에이전트>-bot` 으로 한다.

## 5. 읽기

1. 개인 맥락이 필요한 요청을 받으면 맨 위 `AGENTS.md` 와 `views/graph.json`, `views/ontology.json`, `views/conflicts.md`, `views/rejected.md` 를 API 로 읽는다. 대화 하나에서 한 번 읽으면 되고(쓰기 전에는 6장 2번대로 다시 읽는다), 그 대화에서 자기가 쓴 사실은 views 에 들어오기 전(빌드 1분 안팎)이라도 직접 반영해서 쓴다. `AGENTS.md` 는 바뀔 수 있어서, 전에 읽은 내용을 기억하고 있어도 대화마다 다시 읽는다.
2. `views/conflicts.md` 에 열린 항목이 있으면, 지금 대화와 관계있을 때 또는 열린 지 3일이 지났을 때 대화 중에 하나만 묻는다. `contact_window` 밖이면 묻지 않는다.
3. `views/rejected.md` 에 자기가 쓴 파일이 있으면 6장의 7번으로 고친다. 다른 에이전트가 쓴 파일이라도 「7일 지남」이 붙어 있으면 6장의 8번으로 고친다.
4. 요청에 맞는 CQ 를 `ontology.json` 의 `questions` 에서 찾고, `graph.json` 의 `triples` 로 답한다. 추론한 트리플에는 `derived_by` 가 붙어 있다. 이름으로 개체를 찾을 때는 `graph.json` 의 `names` 를 본다.
5. 맞는 CQ 가 없고 같은 질문이 다시 나올 것 같으면 7장으로 CQ 를 만든다.

## 6. 사실 쓰기

1. 쓸 것인지 정한다. 사용자가 직접 말한 오래 갈 사실이나 도구로 확인한 사실만 쓴다. 한 번 하고 끝나는 대화 내용, 자격 증명, 건강 수치 원본, 가족 · 지인의 민감한 정보는 쓰지 않는다.
2. 사실이나 어휘를 쓰기 직전에 `views/graph.json` 과 `views/ontology.json` 을 API 로 다시 읽는다. 대화 시작 때 읽은 내용에는 그 뒤 다른 에이전트가 쓴 사실 · 어휘가 없다. 다시 읽은 `graph.json` 의 `names` · `triples` 와 `ontology.json` 의 classes · concepts · properties · questions 에서 같은 뜻의 개체 · 용어 · 관계 · CQ 를 label · aliases · definition 으로 찾고, 있으면 그것을 쓴다. 같은 내용의 사실이 이미 있으면 새로 쓰지 않는다. 없으면 7장으로 먼저 만든다. 새 개체는 `label` 사실을 먼저 쓴다.
3. 사실 내용을 만든다. one 관계 값을 바꿀 때는 2번에서 다시 읽은 `graph.json` 의 지금 값 fact id 를 `replaces` 에 넣는다. many 관계에서 값 하나를 뺄 때는 `op: retract` 를 쓴다.
4. Python 을 실행할 수 있으면 `views/validate.py` 와 `views/ontology.json` 을 API 로 받아 `python3 validate.py --ontology ontology.json <파일>` 로 먼저 검사한다(PyYAML 필요). 실행할 수 없으면 건너뛰고 빌드 검사에 맡긴다.
5. `facts/<YYYY>/<MM>/<id>.yaml` 경로에 `sha` 없이 PUT 한다.
6. 같은 경로에 파일이 이미 있으면 GitHub 이 HTTP 422 `"sha" wasn't supplied.` 로 거절한다. 이렇게 거절되면 fact id 의 16진수 4자리를 새로 뽑아 다시 PUT 한다.
7. `views/rejected.md` 에 자기가 쓴 파일이 있으면, 고친 사실을 새로 쓰고 `replaces` 에 거절된 fact id 를 넣는다. 다음 빌드가 그 항목을 닫는다.
8. `views/rejected.md` 에 「7일 지남」이 붙은 항목이 있으면 쓴 에이전트가 아니어도 고친다.
   1. 거절된 파일을 API 로 읽는다.
   2. 원래 파일의 `quote`(`source: observed` 면 `evidence`)만으로 뜻을 정할 수 있을 때만 고친다. 뜻을 추측해야 하면 고치지 않고 둔다.
   3. 새 사실의 `agent` 는 고치는 에이전트 자기 이름, `source` · `quote` 는 원래 파일 값을 그대로 옮기고, `replaces` 에 거절된 fact id 를 넣는다.

## 7. 어휘 더하기

1. 새 질문이면 `ontology/questions/<slug>.yaml` 을 만든다.
2. 필요한 클래스 · 분류 용어 · 관계 파일을 만든다. 관계는 `used_by` 에 CQ id 를, 분류 용어는 `broader` 를 적는다(scheme 맨 위 용어는 빼고).
3. 파일은 하나씩 PUT 하고 순서를 지킨다. CQ → 클래스 · 분류 용어 → 관계 → 사실 순서다. 파일 하나가 커밋 하나라서 중간에 빌드가 돌 수 있는데, 이 순서면 각 시점에 가리키는 대상이 이미 있다.
   같은 id 의 어휘 파일이 이미 있다고 거절되면 그 파일을 읽고, 뜻이 같으면 aliases 만 더해 `sha` 와 함께 다시 PUT 한다. 뜻이 다르면 다른 slug 로 만든다.
4. 기존 어휘 파일에서 할 수 있는 변경은 aliases 추가, definition 보강, `replaced_by` 설정 셋뿐이다. id 변경, 삭제, domain · range 를 좁히는 변경은 하지 않는다.
5. 어휘 파일의 label · aliases 는 다른 어휘나 개체 이름과 겹치면 안 된다(공백을 빼고 소문자로 비교). 겹치면 나중 파일이 거절된다.

어휘 파일 예:

```yaml
# ontology/questions/group-venue.yaml
id: group-venue
question: 모임 자리를 고를 때 빼야 할 메뉴와 맞는 활동은?
uses: [member_of, cannot_eat, likes]
rules: [group-diet, food-broader]
added_by: gamma

# ontology/concepts/food/oyster.yaml
id: food/oyster
scheme: food
label: 굴
aliases: []
broader: [food/seafood]
added_by: gamma

# ontology/properties/cannot_eat.yaml
id: cannot_eat
label: 못 먹는 음식
domain: [Agent]
range: ["concept:food"]
cardinality: many            # one | many
symmetric: false
inverse: null                # 역관계 이름 (예: member_of → has_member)
used_by: [group-venue]
added_by: gamma
```

## 8. 넣지 않는 정보

휴대폰 번호, 16자리 카드 번호, 계좌 번호 모양의 숫자, `password` · `token` · `api_key` · `비밀번호` 같은 단어가 값이나 quote 에 있으면 검사가 거절한다.

## 9. 충돌 처리

| 상황 | 처리 | 사람 |
|---|---|---|
| 서로 다른 사실 파일을 동시에 만듦 | 경로가 달라서 둘 다 들어간다. 동시 호출 오류가 나면 몇 초 뒤 다시 보낸다 | 없음 |
| 같은 어휘 id 파일을 동시에 만듦 | 늦은 쪽 PUT 이 「파일 있음」으로 거절된다. 기존 파일을 읽고 aliases 만 더해 `sha` 와 함께 다시 PUT | 없음 |
| 같은 어휘 파일을 동시에 고침 | 늦은 쪽 `sha` 가 맞지 않아 거절된다. 다시 읽고 다시 고친다 | 없음 |
| one 관계에 값이 다른 assert 가 둘 남음 | 늦은 `at` 을 쓰고 `conflicts.md` 에 올림 | 대화 중 한 번 |
| many 관계 같은 트리플에 다른 에이전트가 24시간 안에 assert · retract | 늦은 `at` 을 쓰고 `conflicts.md` 에 올림 | 대화 중 한 번 |
| 같은 사실을 두 에이전트가 서로 다른 내용으로 대체함 | 늦은 `at` 을 쓰고 `conflicts.md` 에 올림 | 대화 중 한 번 |
| 같은 트리플 assert 를 두 에이전트가 씀 | 하나로 본다 | 없음 |
| 정의되지 않은 관계 · 겹치는 이름 · 형식 오류 | 검사 실패, `rejected.md`. 쓴 에이전트가 고친다. 7일이 지나면 다른 에이전트도 고친다 | 없음 |

사람이 답한 뒤:

1. 묻던 에이전트가 사용자 답을 `source: user`, `quote` 와 함께 새 사실로 쓰고, `replaces` 에 `conflicts.md` 항목의 fact id 를 모두 넣는다.
2. 다음 빌드가 항목을 닫는다.
