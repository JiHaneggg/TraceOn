# 조사 검토 묶음(packet) ↔ Spring 연결 · 2026-12-01 (v2)

상태: **방식 합의(에이전트 12/01), Spring 구현 완료(8장), 결정 B·C는 팀장 확인 대기(6장)**
기준: Spring 사람 검토 저장(`codex/repeat-cash-review-demo`의 `humanReview`), 에이전트 검토 묶음(`feature/agent-evidence-handoff`, `review_packet.py`).

## 1. 전달 방식

agent-service가 Spring 스냅샷(그래프·룰 결과 응답 그대로)으로 조사한 뒤 묶음을 파일로 쓰고, Spring이 읽기 전용으로 읽는다. 브라우저는 묶음 ID만 보낸다.

```text
data/agent-packets/<packetSha256>.json      (compose: /app/agent-packets:ro)
```

- **`packetSha256` = 파일 바이트의 SHA-256.** 파일 안에는 넣지 않는다. JSON을 다시 직렬화하면 아주 작은 소수·제어 문자에서 Python과 값이 달라지므로, Spring은 파싱한 값이 아니라 **원본 바이트**로 해시를 계산한다.
- 파일 이름: 소문자 16진수 64자 + `.json`만 허용. 이름과 바이트 해시가 다르면 무시하고 로그에 남긴다.
- 크기 상한 1MB(관측 최대 138KB).
- 조사 입력은 **저장할 시점의 스냅샷**이다. 계좌 추가 조회(69→72, 53→56)를 하면 그래프 해시가 바뀌므로 확장 응답으로 다시 조사해야 연결된다.

## 2. 현재 스냅샷의 묶음 찾기

`GET /api/review/packet?snapshotId=<reviewSnapshotId>`

- 조건: `identity.graphSha256`, `identity.ruleResultSha256`, `identity.targetTxId`가 현재 스냅샷과 같은 묶음 중 `createdAt`이 가장 최신인 것. 후보 수도 함께 반환한다.
- `identity.snapshotId`(에이전트의 `INV-…`)는 Spring `snapshotId`와 비교하지 않는다.
- 응답: `packetSha256`, `createdAt`, 조사 절, 유형 가설, `judge.parts.investigation`, 우선순위 재료, `allowedDecisions`, 아래 3장의 검사 결과.

## 3. 검사

| 검사 | 기준 | 불일치 시 |
|---|---|---|
| 바이트 해시 | 파일 이름 = SHA-256(파일 바이트) | 읽지 않음 |
| 스냅샷 | graph·ruleResult·target 해시 일치 | 이 스냅샷의 묶음으로 보지 않음 |
| 문서 버전 | `identity.corpusSha256` = 초안 Context의 `corpusSha256` | 연결 거부 (409) |
| 초안 일치 | 묶음에 초안이 있고 Spring 초안(`reviewId`)도 있으면 `reportId` 비교 | `packetReportMatches=false`로 기록, 화면 경고 (6장 결정 B) |
| 플래그 | `humanReviewRequired=true`, `readyForSubmission=false` | 읽지 않음 |

조사 절의 사실 재계산·원문 대조는 Python `verify_section` 결과(`sectionVerification`)를 그대로 보관한다. Spring에서 다시 계산하지 않는다.

## 4. 저장

```json
{"snapshotId":"...","reviewId":"... 또는 null","packetSha256":"...(선택)","humanReview":{"decision":"...","note":"..."}}
```

- 저장본에는 묶음 **원문 문자열**과 `packetSha256`을 넣는다. 다시 열 때 원문 바이트로 해시를 재계산해 무결성을 확인한다(묶음 파일이 사라져도 복원 가능).
- `reviewId:null` + `packetSha256`: 초안 없는 조사 건(의심 없음, 조사 중단, 유형 미정, 게이트 보류)의 사람 결정. 허용 결정은 묶음의 `allowedDecisions`.
- `packetSha256` 없이 저장하는 기존 요청은 그대로 동작한다.

## 5. 화면 표시 원칙

- "보고서 Judge"(Spring→RAG)와 "조사 Judge"는 별도 영역. 조사 영역에는 `judge.parts.investigation`만 표시한다(`parts.draft`는 보고서 Judge와 다를 수 있음). 판정하지 않은 건은 `judge=null` → "조사 Judge 미실행".
- `unverifiedModelNotes`는 "검증하지 않은 모델 메모"로 표시한다.
- `expandedTransactions`는 "조사에서 인용한 추가 조회 거래(원본 DB와 대조하지 않음)". 읽은 건수는 `toolCalls[].addedTransactions`.
- 게이트 종료·입력 반려 건은 묶음이 없으므로 검토 목록에 올리지 않는다.

## 6. 결정 사항 (백엔드 의견)

| # | 질문 | 백엔드 의견 |
|---|---|---|
| A | 현재 스냅샷의 묶음 찾기 | 에이전트 제안대로 해시 일치 중 최신. 저장은 화면에 표시된 `packetSha256`을 명시적으로 받으므로, 저장 순간에 더 새 묶음이 생겨도 사람이 본 묶음이 저장된다 |
| B | Spring 초안이 검증됐는데 묶음 `allowedDecisions`에 `approved`가 없을 때 | **승인 허용.** `allowedDecisions`는 에이전트 초안 기준이다. 사람은 Spring 초안(`reviewId`)을 보고 결정하므로 Spring 검증이 기준이 된다. 묶음 `allowedDecisions`는 `reviewId:null`일 때만 적용. 대신 `reportId`가 다르면 경고와 기록을 남긴다 — **팀장 확인 필요** |
| C | 의심 없음 건을 사람이 정상으로 판단할 때 | 시연은 `rejected` + 사유 기록으로 진행. 다만 `rejected`는 "초안이 틀림"과 "정상 거래"를 구분하지 못하므로, 이후 `humanReview`에 선택 필드 `disposition`(`suspicious` / `not_suspicious` / `undetermined`)을 추가하는 것을 제안 — **팀장 확인 필요**(팀장이 만든 저장 형식 변경) |
| D | Spring 룰 24시간 vs 에이전트 평가 V2 7일 | 시연은 현재 설정 유지에 동의. 단 시연 결과와 평가 결과를 같은 표에 놓을 때 룰 기간이 다르다는 점을 표기 |

## 7. 구현 범위 (백엔드)

1. `AgentPackets`: 폴더 읽기, 이름·바이트 해시·크기·플래그 검사, 스냅샷 해시로 조회
2. `GET /api/review/packet`
3. `history/save`의 `packetSha256` 선택 필드, `reviewId:null` 결정 허용, 저장본에 원문 보관, 열기·검사 시 재계산
4. compose: `./data/agent-packets:/app/agent-packets:ro`, `.gitignore`에 `data/agent-packets/`
5. 테스트: 해시 불일치·이름 형식·1MB 초과·스냅샷 불일치·corpus 불일치·reportId 불일치 경고·초안 없는 결정·기존 저장본 호환

## 8. 구현 (feature/agent-packet-link)

| 파일 | 내용 |
|---|---|
| `backend/.../graph/AgentPackets.java` | 폴더 읽기, 이름·바이트 해시·UTF-8·크기·형식 검사, 스냅샷 매칭(최신 1개), 연결 검사, 화면용 view, 저장본 재검증 |
| `HistoryService` | `save(..., packetSha256)`, 초안 없는 결정 허용(묶음 필수), 저장본 `capture.agentPacket = {packetSha256, raw, link}`, 열기 응답 `agentPacket`, 목록 메타 `agentPacketSha256`, `packetFor()` |
| `GraphController` | `GET /api/review/packet?snapshotId=&reviewId=`(reviewId 선택), `history/save` 본문에 `packetSha256` 선택 필드 |
| 설정 | `traceon.agent-packets` (`TRACEON_AGENT_PACKETS`, 기본 `../data/agent-packets`), compose `./data/agent-packets:/app/agent-packets:ro`, `.gitignore` |
| `AgentPacketTests` (10개) | 최신 묶음 선택·다른 조회 제외·이름 불일치 무시, 폴더 없음, 원본 바이트 해시, 이름·형식·1MB·경로 ID 거부, 초안 없는 결정과 폴더 없이 복원, 묶음 없는 결정 거부, Spring 초안 승인과 reportId 불일치 기록, corpus·스냅샷 불일치 거부, 묶음 원문 변조 저장본 거부, 기존 저장본 호환 |

저장 요청 예시 (초안 없는 조사 건):

```json
{"snapshotId":"<reviewSnapshotId>","reviewId":null,"packetSha256":"<64 hex>",
 "humanReview":{"decision":"rejected","note":"조사 결과 정상 거래로 판단"}}
```

조회 응답의 `packet.link`에 `error`가 있으면(예: `packet_corpus_mismatch`) 화면은 묶음을 보여 주되 저장에 연결할 수 없음을 표시한다.

## 9. 공통 시연 환경 연결 검증 (2026-12-09)

브랜치 `integration/team-demo-20261207` = `codex/team-share-20261207`(7ca89e0) + PR #9(백엔드, 5d1ca8b) + PR #8(에이전트, 57b3ae0). 팀 공유 ZIP(색인 `6e0e01fd…`, 시연 거래 1,977건 `f66b2ae9…`)으로 공통 Compose(18087)를 띄웠다.

| 단계 | 결과 |
|---|---|
| 공통 시연 검증기(`verify-common-review-demo.py`) | 통과. 순환 69→72, 반복 입금 53→56, 인용 원문 대조, 사람 결정 3종 저장·복원 |
| 묶음 생성(`run_packet.py`, offline) | 두 사례 모두 생성. 파일 이름 = 바이트 SHA-256. 묶음 `graphSha256`이 검증기의 확장 그래프 해시와 일치(순환 `2b27beaf…`, 반복 입금 `f5ea5416…`) |
| 묶음 조회(`GET /api/review/packet`) | 두 사례 모두 후보 1개, `snapshotMatched: true` |
| 초안 없는 승인 시도 | `decision_not_allowed`(409)로 거부 |
| 저장 2종 × 2사례 | 초안+승인(`spring_verified_draft`), 초안 없이 반려(`packet_allowed_decisions`) 모두 저장 |
| 백엔드 재시작 후 복원 | 저장본 4개 모두 무결성 검사 통과, 묶음 ID·연결 결과·사람 결정 일치 |

재현: `python -B scripts/verify-packet-link.py verify --base-url http://127.0.0.1:18087 --output artifacts/packet-link/verify.json` → 백엔드 재시작 → `... restore --previous artifacts/packet-link/verify.json --output artifacts/packet-link/restore.json`

**이번 검증의 한계**: 묶음을 모델 없이(offline) 만들어 조사가 `llm_not_configured`로 보류됐다. 그래서 묶음에 초안·문서 버전·조사 Judge가 없고, `corpusChecked`·`reportMatches`·`investigationJudge` 표시는 확인하지 못했다. 에이전트의 실제 모델(`--mode openai`) 묶음으로 같은 스크립트를 다시 실행하면 확인된다(스크립트는 묶음에 문서 버전이 있으면 `corpusChecked: true`를 요구한다).

## 10. 수정: 승인은 Spring이 검증한 초안에서만 (2026-12-09)

에이전트 지적으로 확인한 빈틈: 묶음 안의 에이전트 초안이 에이전트 검증을 통과하면 `allowedDecisions`에 `approved`가 들어가고, Spring 초안 없이(`reviewId:null`) 그 묶음으로 **Spring이 검증하지 않은 초안이 승인**될 수 있었다.

| 저장 요청 | 이전 | 수정 후 |
|---|---|---|
| Spring 초안 + 묶음 + 승인 | 허용 | 허용 (`spring_verified_draft`) |
| 초안 없이 묶음 + 승인 | 묶음이 허용하면 허용 | **항상 409 `approval_requires_verified_draft`** |
| 초안 없이 묶음 + 수정 요청·반려 | `allowedDecisions` 안이면 허용 | 동일 (`packet_allowed_decisions`), 밖이면 409 `decision_not_allowed` |

에이전트 초안을 승인하려면 같은 스냅샷에서 Spring 초안을 준비·검증하고 그 `reviewId`와 함께 저장한다. 두 초안이 다르면 `reportMatches=false`로 기록된다.

## 11. 실제 모델 묶음 검증 (2026-12-09)

에이전트가 실제 모델로 만든 샘플 묶음 v2(`에이전트_조사묶음_샘플_20261209_v2`)로 9절의 스크립트를 10절 수정 후 다시 실행했다. 반복 입금 자리는 기본 묶음 `0d8b0066`(의심 없음 경로)을 고정하고, 순환 송금 자리만 바꿔 가며 검증했다. 다섯 번 모두 `verify`와 재시작 후 `restore`(저장본 4개)가 통과했다.

| 순환 송금 묶음 | 조사 결과 | 조사 Judge | `corpusChecked` | `reportMatches` | 허용 결정 |
|---|---|---|---|---|---|
| `4b7030cc` (기본) | 통과 | passed, 100점 | true (`6e0e01fd…`) | true (`RPT-a3352900e7cd634d01069bb3`) | 승인·수정 요청·반려 |
| `41717b56` | `evidence_insufficient` 보류 | held, 50점 | true | true | 승인·수정 요청·반려 |
| `98a2a132` | `checklist_incomplete` 보류 | 미실행 | false (묶음에 문서 버전 없음) | — | 수정 요청·반려 |
| `a0f4529b` | `model_failure` 보류 (`llm_output_rejected:hypothesis_document_not_cited`) | 미실행 (`judgeRan: false`) | true | true | 승인·수정 요청·반려 |

확인된 점:
- 에이전트와 Spring이 같은 스냅샷·색인에서 같은 초안(`reportId` 일치)을 만들고, 백엔드가 그 일치를 저장본에 기록한다.
- 묶음이 승인을 허용한 세 경우(`4b7030cc`, `41717b56`, `a0f4529b`)에도 초안 없는 승인은 `approval_requires_verified_draft`로 거부됐다. 10절의 수정이 실제 묶음에서 동작한다.
- 모델 실패(`model_failure`, Judge 미실행)와 Judge 미실행(`checklist_incomplete`)이 `hold`·`judgeRan`으로 구분되어 표시된다.

에이전트 확인 요청: 근거 부족·모델 실패로 보류된 묶음도 `allowedDecisions`에 승인을 넣는다. 백엔드는 Spring 초안 없이는 승인을 받지 않으므로 안전하지만, 의도인지(사람이 Spring 초안을 보고 최종 승인 가능) 확인이 필요하다.

참고: PowerShell에서 `curl.exe ... > NUL`은 실패한다. 미리 호출은 `curl.exe -s -o NUL http://127.0.0.1:18087/api/health`로 한다.

## 12. 수정: 묶음이 승인을 허용하지 않으면 Spring 초안이 있어도 승인 불가 (2026-12-09)

에이전트 요청으로 확인한 빈틈: 10절 이후에도 Spring 초안이 있으면 `allowedDecisions`를 보지 않았다. 그래서 Judge가 보류·실패해 승인을 허용하지 않은 묶음에도 초안 + 승인이 저장됐다(11절 v2 검증의 `0d8b0066`, `98a2a132` 저장본이 실제 사례).

| 저장 요청 (묶음 포함) | 10절 | 12절 |
|---|---|---|
| 초안 + 승인, 묶음이 승인 허용 | 허용 | 허용 (`spring_verified_draft`) |
| 초안 + 승인, 묶음이 승인 불허 | 허용 | **409 `decision_not_allowed`** |
| 초안 없이 승인 | 409 `approval_requires_verified_draft` | 동일 |
| 초안 유무 무관, 수정 요청·반려 | 초안 없을 때만 허용 목록 검사 | **항상 허용 목록 검사** |

승인 = Spring이 검증한 초안 있음 **그리고** 묶음 `allowedDecisions`에 `approved` 있음. 묶음 없이 Spring 초안만으로 저장하는 경로는 바뀌지 않았다.

**이전 저장본 호환**: 저장본을 다시 열 때(`verifyArchived`)는 저장 당시 규칙(초안이 있으면 허용 목록 검사 생략)으로 연결 결과를 재계산한다. 새 규칙은 저장 시점에만 적용하고, 저장본은 해시로 보호된다. 그래서 12절 이전에 저장된 초안 + 승인 기록도 무결성 실패 없이 열린다(테스트 `approvalSavedUnderTheEarlierRuleStillOpens`).

### 샘플 v4 검증 (PR #8 `2812b61`, 실제 모델)

반복 입금 자리는 `0fdf137b`(체크리스트 6항목, `checklist_mixed`)로 고정하고 순환 송금 자리를 바꿔 5회 실행했다. 5회 모두 verify와 백엔드 재시작 후 restore(각 4건)가 통과했다.

| 순환 송금 묶음 | 결과 | 조사 Judge | 허용 결정 | 초안 + 승인 | corpus / report |
|---|---|---|---|---|---|
| `e8c0d8be` (기본) | 완료 (`judge_supported`) | passed 100 | 승인·수정 요청·반려 | 저장됨 | true / true |
| `09733c83` | 근거 부족 보류 | held 50 | 수정 요청·반려 | `decision_not_allowed` | true / true |
| `80fc8e93` | 근거 부족 보류 (체크리스트 경로) | held 50 | 수정 요청·반려 | `decision_not_allowed` | true / true |
| `1b3688ae` | `checklist_incomplete` | 미실행 | 수정 요청·반려 | `decision_not_allowed` | false / — |
| `95c12ee0` | `model_failure` (`forced_judge_failure`) | 미실행 | 수정 요청·반려 | `decision_not_allowed` | true / true |
| 반복 입금 `0fdf137b` | `checklist_mixed` | 없음 | 수정 요청·반려 | `decision_not_allowed` | false / — |

모든 경우 초안 없는 승인은 `approval_requires_verified_draft`로 거부됐다. 검증 스크립트는 묶음이 승인을 허용하지 않으면 초안 + 승인의 409를 확인하고(`refusedWithDraft`), 초안 저장은 수정 요청으로 한다.

`data/agent-packets` 기본 상태: `e8c0d8be`(순환) + `0fdf137b`(반복 입금). v2 묶음은 `artifacts/packet-link/model-packets/`로 옮겼다.
