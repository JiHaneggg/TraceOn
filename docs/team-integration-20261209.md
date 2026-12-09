# 12월 9일 TraceOn 통합 검증

`codex/team-integration-20261209`는 `codex/team-share-20261207`을 포함한 기존 통합본에 프론트 PR #7, 에이전트 PR #8, 백엔드 PR #9의 최신 코드를 합친 시연 기준이다. 확인한 작업 버전은 각각 `5025ed9`, `da60216`, `80ad08a`다. [팀 공통 자료 준비](team-share-20261207.md)

## 사람 검토와 승인

- 조사 묶음에 연결된 승인은 **Spring이 검증한 초안**과 **묶음의 승인 허용**이 모두 필요하다. Judge가 보류하거나 실패한 구형 묶음의 승인 허용도 제거한다. 승인 요청에서 현재 조회의 조사 묶음을 생략하면 Spring이 409를 반환한다.
- 초안이 없는 묶음은 허용 목록에 따라 수정 요청·반려를 저장한다. `humanReview.disposition`은 사람이 확인한 거래 판단을 기록하는 선택 항목이다. 값은 `suspicious`, `not_suspicious`, `undetermined`이며 결정과 사유는 각자 보관한다.
- 프론트는 묶음 확인 중에 사람 검토 저장을 기다리고, 조사 Judge의 실패·보류·미실행을 구분한다. 처음 시연 목록과 그래프를 읽을 때 503을 받으면 짧게 재시도한다. [조사 묶음 API 설계](agent-packet-integration.md)

## v4 조사 묶음 검증

첫 시연에는 기존 팀 자료 ZIP과 기존 색인 `6e0e01fd…`을 사용한다. 새 색인은 아래 절의 별도 자료로 준비한다. 같은 조회에서 만든 샘플은 한 번에 하나씩 읽히도록 검증 스크립트가 묶음 순서와 파일 해시를 확인한다.

| v4 사례 | 확인한 결과 |
|---|---|
| 순환 송금 `e8c0d8be` | 조사 Judge 통과. 검증된 Spring 초안을 함께 제출하면 승인 가능 |
| 근거 부족 `09733c83`, `80fc8e93` | 검증된 초안이 있어도 승인 거부. 수정 요청과 반려 저장 |
| Judge 실패 `95c12ee0` | 실패 표시와 승인 거부. 수정 요청과 반려 저장 |
| 체크리스트 미완 `1b3688ae`, 혼재 `0fdf137b` | 사람 검토로 이동. 초안 없이 반려 저장 가능 |

실제 Spring·Neo4j에서 두 거래의 조회·확장(순환 송금 69→72건, 반복 입금 53→56건)과 저장을 확인했다. RAG를 끄고 Spring을 재시작해 원본 묶음 파일 없이 저장본 12개를 복원했다. 이번 검증에서는 제공된 실모델 샘플을 재사용했다.

v2 묶음 5개도 다시 확인했다. 과거에 승인 가능으로 표시됐던 근거 부족·모델 실패 묶음은 현재 코드에서 승인이 거부됐다. 브라우저에서 v4의 통과·보류·실패·미실행 상태를 각각 열고, 첫 목록 요청에 투입한 503 이후 18건을 불러오는 것을 확인했다.

```powershell
python -B scripts/verify-packet-link.py verify --base-url http://127.0.0.1:18087 --sample-zip '에이전트_조사묶음_샘플_20261209_v4.zip' --packet-dir data/agent-packets --output artifacts/packet-link/v4-verify.json
# Spring을 재시작한 뒤 저장본을 읽는다.
python -B scripts/verify-packet-link.py restore --base-url http://127.0.0.1:18087 --previous artifacts/packet-link/v4-verify.json --output artifacts/packet-link/v4-restore.json
```

## RAG 순환·반복 입금 근거

룩셈부르크 FIU의 지표 안내서 1.2판 인쇄 9쪽(PDF 10번째 페이지)에서 순환 거래 정의를 확인했다. 원본 PDF의 SHA-256과 인용구를 검증한 뒤 짧은 발췌와 한국어 요약을 등록한다. 이 근거는 해외 유형 참고로 표시한다. [FIU 공식 안내서](https://crf.public.lu/dam-assets/publications/handbook-indicators1.pdf#page=10)

확장 색인(문서 11개·청크 62개)에서는 순환 케이스의 유형 판별에 일반 순환 정의를 우선 전달한다. 반복 현금 입금의 보조 신호가 원본 거래와 일치할 때 FINTRAC의 분할 관련 참고 자료와 KoFIU의 CTR 안내를 추가 검색한다. 반복 입금 4건은 사람 검토 사유로 사용한다. 분할 회피 의도와 거래 목적은 별도 근거가 필요하다.

확장 색인 `5692f092…`으로 두 거래의 Spring 초안을 생성해 제목·본문과 저장된 인용 원문을 대조했다. 순환 1개, 반복 입금 3개의 추가 인용에 대해 원문 위치를 확인했다. 팀 전달용 `TraceOn-RAG-20261209.zip`에는 활성 색인과 보존된 이전 색인, 인용 스냅샷이 담겨 있다. 파일 SHA-256은 `5d32719c8d41523ffb08336695109fd3c33cd3451c3bc192480386523c0e2c91`이다.

신규 색인을 적용할 때 조사 에이전트와 Spring RAG에 같은 색인을 사용한다. 기존 v4 묶음 검증에는 기존 색인을 사용하고, 새 색인으로 검증할 묶음은 그 색인에서 생성한다. 이번 검증의 신규 모델 호출은 0회였으며, 새 근거가 실모델 Judge 보류를 줄이는지 확인하는 실험은 남아 있다.

Spring 59개, 프론트 74개, 에이전트 226개, RAG 281개 자동 테스트가 통과했다.

## 성능 비교에 사용할 수치

| 평가 | 표본과 지표 | 결과 |
|---|---|---|
| V2 게이트 개발 검증 | 알림 217건 중 정상 알림 123건 | 정상 7건 종료(5.7%), 추가 이상거래 미탐 0건 |
| V2 게이트 독립 홀드아웃 | 알림 187건 | 정상 종료 0건, 추가 이상거래 미탐 0건 |
| SAML-D 탐지 · 기존 룰+ML | 합성 거래 500건, 검토 350건 | 보정 Recall 73.58%, 표본 Precision 42.29%(148/350) |
| SAML-D 탐지 · 반복 입금 포함 | 동일 표본과 검토 한도 | 보정 Recall 75.56%, 표본 Precision 43.43%(152/350) |

PPT의 게이트 오탐 감소 40%는 목표치로 표시한다. 계좌별 50건·전체 1,000건을 공통 시연 조회 기준으로 사용한다. [V2 게이트 기록](agent-investigation.md) · [SAML-D 평가](https://github.com/JiHaneggg/TraceOn/blob/codex/saml-repeat-multiperiod/docs/saml-d-repeat-multiperiod-evaluation.md)
