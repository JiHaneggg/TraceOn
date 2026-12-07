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
