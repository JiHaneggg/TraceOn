# 반복 현금 입금 검토 시연

Neo4j의 관리된 합성 자료에서 대상과 동일한 송금인→수취인 방향의 현금 입금을 조회한다. 대상 시각 기준 직전 7일 동안, 대상 시각보다 앞선 `Cash Deposit` 지급 방식의 거래를 최대 3건 읽는다. 과거 3건과 대상 거래가 있을 때 이 네 거래를 보조 검토 근거로 사용한다. 7일의 시작 시각은 포함한다. 계좌별 그래프 조회 상한 때문에 앞선 거래가 생략돼도 근거 4건은 그래프 스냅샷에 포함된다. 조건은 대상에 대한 관찰이며, 기존 룰 점수와 시연용 우선순위 점수는 각각의 계산 결과를 표시한다.

- 기본 시연 거래 `TX-910000004`에서는 시간순 근거 네 건이 그래프에 강조된다.
- RAG가 그래프의 방향·시각·지급 방식·거래 ID를 다시 검사한다. 동일 사실 ID와 근거 네 건으로 초안 수치를 구성하고, 규정 인용은 기존 문서 원문에서 대조한다.
- 검증된 초안과 함께 사람의 초안 승인·수정 요청·반려 및 사유를 저장할 수 있다. 저장본을 다시 열면 결정과 사유, 그래프, 초안, 인용 원문, 당시 Judge 상태가 표시된다. 수정 요청은 보완할 항목을 기록하며 기존 초안의 사실과 인용을 보존한다.
- 기존 분석 이력 요청은 `humanReview` 필드 없이 저장할 수 있다. 입력 시 엄격한 필드 형식 `{"decision":"approved|revision_requested|rejected","note":"검토 사유"}`을 쓰고, 검증된 같은 스냅샷의 초안이 필요하다. 메모는 500자 이내다.

## 초안 점검 근거

반복 입금 초안의 `evidence-repeat-v5`는 같은 그래프에서 다시 계산한 기본 룰 탐지 건수를 `rule.findingCount`에 연결한다. 문서 검색 상태와 점검 대상 건수 및 상태는 `documentCheck.*`에 각각 기록한다. 이 값은 거래 한 건이나 규정의 문장으로 입증하는 대신, 동결된 그래프·룰·코퍼스에서 다시 계산한다. 구조화된 Judge 입력은 초안의 각 관찰에 연결된 사실 ID를 포함한다. 이전 버전은 저장 당시의 사실과 템플릿으로 다시 검증할 수 있다.

## 실제 Judge 검증

같은 합성 시연 거래, 그래프, 고정 RAG 문서를 사용해 두 초안을 각각 실제 OpenAI Judge로 한 차례 판정했다.

| 초안 | 실제 호출 | 근거 있음 | 근거 부족 | 종합 판정 |
|---|---:|---:|---:|---|
| 기존 | 1 | 5 | 2 | 보류 |
| 룰 건수·문서 점검 근거 연결 | 1 | 7 | 0 | 통과 |

반복 현금 입금 네 건과 인용 원문은 두 실행에서 확인했다. 기존 보류 항목인 기본 룰 탐지 없음과 문서 점검 상태가 새 초안에서는 모두 근거 있음으로 판정됐다. 새 판정과 초안은 승인·수정 요청·반려 시나리오의 저장본 세 개에서 복원했다. 여기서 세 가지 사람 검토 상태는 저장·복원 시험에 사용한 입력이다. 이 검증 범위는 시연 거래 한 건이다.

## 로컬 실행

`data/rag`에 팀 시연용 RAG 색인·원문 스냅샷을 먼저 준비한다. 전용 Compose 프로젝트 이름과 별도 Neo4j·이력 볼륨을 사용한다. `.env.example`을 참고해 로컬 `.env`에 Neo4j 비밀번호를 설정한다.

```powershell
python -B scripts/verify-repeat-cash-review.py prepare --output-dir artifacts/repeat-cash-fixture

$env:SERVER_PORT = '18086'
$demo = @('--project-name','traceon-repeat-demo','-f','docker-compose.yml','-f','compose.repeat-review-demo.yml')
docker compose @demo up -d --build --wait neo4j rag rule
docker compose @demo exec -T neo4j sh -c 'cypher-shell -u neo4j -p "${NEO4J_AUTH#neo4j/}" -f /repeat-fixture/seed.cypher'
docker compose @demo up -d --build backend
```

브라우저에서 포트 18086으로 열고 `TX-910000004`를 선택한다. 원문 조회 후 Judge를 실행하고 사람의 결정을 저장한 다음 이력을 다시 연다. 이 시연 구성의 Judge는 미판정으로 표시된다. 모델 응답 파싱과 입금 근거 입력 연결은 별도의 합성 응답 테스트로 확인한다.

```powershell
python -B scripts/verify-repeat-cash-review.py verify --base-url http://127.0.0.1:18086 --output artifacts/repeat-cash-e2e.json
docker compose @demo restart backend
```

백엔드가 다시 준비되면 다음 명령으로 저장본 세 개를 검사한다.

```powershell
python -B scripts/verify-repeat-cash-review.py restore --base-url http://127.0.0.1:18086 --previous artifacts/repeat-cash-e2e.json --output artifacts/repeat-cash-after-restart.json
python -B scripts/verify-repeat-cash-review.py expand --base-url http://127.0.0.1:18086 --output artifacts/repeat-cash-expansion.json
docker compose @demo stop
```

자동 검증은 선행 입금 2건, 역방향, 대상 시각과 동일, 기간 밖, 다른 지급 방식의 5개 사례와 1일·3일 조회를 검사한다. 원문 스냅샷과 근거 건수·ID 일치, 잘못된 검토 요청의 거절, 동일 저장 요청의 중복 방지, 서버 재시작 후 복원을 확인한다. 계좌 추가 조회 후 기존 근거와 새 초안의 일치 및 이전 초안 토큰의 만료도 검사한다.
