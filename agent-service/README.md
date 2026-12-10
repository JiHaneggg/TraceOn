# agent-service · 에이전트 조사 계층

사전발표 PPT(Slide 6·8·9)의 조사 흐름을 LangGraph로 구현한다. 알림 1건마다 그래프를 한 번 실행한다. 노드 사이의 이동은 코드가 상태를 보고 정하고, LLM은 정해진 노드 안에서만 판단한다. **계산은 툴, 판단은 LLM** 원칙을 따른다.

배경, 결정 사항, 기존 에이전트 점검 결과와 팀 논의 항목은 [에이전트 조사 계층 기록](../docs/agent-investigation.md)에 있다.

## 노드 진행 현황

| 순서 | 노드 | 주체 | 상태 |
|---|---|---|---|
| 1 | `alert_context` | 코드 | 완료: 룰 엔진 재검산, 라벨 차단, 근거 사실 ID 부여, 보조 검토 신호(반복 현금 입금) 재계산 |
| 2 | `basic_profile` | 코드 | 완료: 유입·유출, 시간 집중도, 입금 후 출금(통과), 금액 패턴, 패턴 힌트, 라우팅 신호(팀 룰+ML 위험 점수, 임베딩 유사도) |
| 3 | `evidence_check` | 코드 게이트 | 완료: 위험 점수 × 세탁 신호 사실 2×2 분기, 오탐 종료(근거 사실 ID 기록), 안전 규칙 |
| 4 | 공통 LLM 호출부 | 코드 | 완료: 오류 분류, 제한된 재시도·백오프, 예외 없는 보류, 호출·시간 예산, 토큰·비용 기록, 보류 분류 |
| 5 | `investigator` + `graph_tools` | LLM + 그래프 도구 | 완료: 도구 4개, 체크리스트 6항목, 코드 검증, 종료 조건(`evidence_check` 루프 검사). 실모델 검증 표본 결과는 아래 "조사 루프" 절 |
| 6 | `typology` | LLM | 사실 ID와 RAG 청크 ID를 함께 인용해 유형 가설(cycle·fan_in·fan_out·repeat_cash·other·uncertain). 두 알림 계좌의 모양(받은 계좌의 송금 상대 → fan_in, 보낸 계좌의 수취 상대 → fan_out, 조사가 찾은 순환 → cycle)이나 룰을 근거로 고르고, 룰 유형은 후보일 뿐이다. 닫힌 순환은 먼저 검토하되 강제하지 않는다(2026-12-09). 조사·게이트에서 보류된 실행도 `typology_hint`로 가설만 붙는다(보류 유지, 초안·Judge 없음). `repeat_cash`는 룰이 없어, 대상 거래의 반복 현금 입금 신호나 체크리스트가 의심으로 확인한 현금 사실을 인용해야 고를 수 있다 |
| 7 | `str_writer` | 코드 (템플릿) | 완료: rag-service 검토 초안은 그대로 만들고, 그 옆에 체크리스트·유형 가설을 근거 ID로 옮긴 "조사 결과" 절을 둔다. LLM을 쓰지 않는다 |
| 8 | `verifier` (+ 선택 `report_judge`) | 코드 (+ LLM) | 완료: 초안의 사실·인용 검증, 조사 절의 사실 재계산·원문 대조. Judge는 초안과 조사 항목 일부를 한 번의 호출로 함께 판정. 조사 항목의 실모델 판정은 공통 시연 순환 송금으로만 확인했다(아래 "공통 시연 실모델 확인") |
| 9 | `human_review` | 사람 | 일부: 사람 검토에 온 알림마다 검토 묶음(`reviewPacket`)을 만든다. 게이트 종료는 묶음 대신 종료 기록을 남기고, 입력 반려는 아무것도 남기지 않는다. 백엔드 연결은 PR #9(병합 전), 화면 표시와 결정 처리는 예정이다 |

## 설치와 테스트

저장소 루트에서 실행한다. 노드 테스트는 표준 라이브러리만 쓰므로 LangGraph가 없어도 돈다. 그래프 연결 테스트는 LangGraph가 없으면 건너뛴다.

- **Python 3.13**에서 테스트했다. `requirements.txt`(LangGraph와 그 의존성)는 Python 3.14 Windows용 wheel이 모두 있는 것까지만 확인했고, 3.14에서 실행해 보지는 않았다.
- 조사 실행과 `run_packet.py`에는 `requirements.txt`만 필요하다. numpy·scipy는 FastRP 임베딩 실험(아래 "노드 임베딩")에만 쓰므로 `requirements-embeddings.txt`로 따로 둔다. 이 고정 버전은 Python 3.14용 wheel이 없어 3.13까지 설치된다.

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r agent-service/requirements.txt
.venv\Scripts\python -m unittest discover -s agent-service/tests -v
```

## 설계 규칙

- **입력**: 백엔드의 공통 Graph JSON과 룰 결과(`ruleResult`), 선택 질문(`query`)만 받는다. 입력은 처음에 복사해 고정한다.
- **라벨 차단**: `isLaundering`, `patternType` 같은 정답 필드가 들어오면 즉시 반려한다. 정답은 평가 스크립트에서만 사용한다.
- **룰 재검산**: `alert_context`가 같은 그래프로 룰 엔진을 다시 실행한다. 점수나 근거 거래가 다르면 반려한다.
- **근거 ID**: 각 노드는 `evidence`에 `factId`, 값, 근거 거래 ID를 남긴다. 이후 노드는 이 ID로만 사실을 인용한다.
- **예산**: 알림당 LLM 8회, 조사 반복 3회, 4-hop, 60초가 상한이다. 호출자는 상한을 낮출 수만 있다. 실패한 LLM 시도도 호출 수와 비용에 포함한다. 최후 안전망으로 LangGraph recursion limit을 둔다.
- **실행 기록**: 모든 노드는 `trace`에 결과와 LLM 호출 수를 남긴다.

## basic_profile 지표

알림 거래의 송금 계좌(`sender`)와 수취 계좌(`receiver`)를 서브그래프 전체 기간에서 측정한다. 통화는 섞지 않는다.

| 범주 | 지표 | 근거 사실 ID 예시 |
|---|---|---|
| 유입·유출 | 입출금 건수, 상대 계좌 수, 통화별 합계, 입금 대비 출금 비율, 알림 계좌 밖 상대 수(`outsideCounterparties`, 0이면 두 알림 계좌끼리만 거래) | `profile.receiver.flow.inCounterparties` |
| 시간 집중도 | 60분 안의 최대 거래 수, 활동 기간 | `profile.sender.timing.maxTxInBurstWindow` |
| 입금 후 출금 | 가장 짧은 입금→출금 시간, 180분 안에 들어온 돈의 80~120%가 나간 통과 구간과 그 구간이 있는지(`passThroughFound`, 없을 때도 인용 가능) | `profile.receiver.forwarding.passThroughRatio` |
| 금액 패턴 | ±5% 안의 비슷한 금액 묶음, 보고 기준(1만 달러) 바로 아래 금액 | `profile.receiver.amounts.justBelowThresholdCount` |
| 현금 거래 | 거래 방식이 현금(`Cash`, `Cash Deposit`)인 받은·보낸 건수와 통화별 합계, 한 상대와 한 방향의 최다 현금 거래 건수와 그 첫·마지막 간격 | `profile.receiver.cash.largestSameCounterpartyGroup` |
| 유사도 | 과거 세탁 계좌 프로파일과의 코사인 유사도 | 근거 사실이 아니다. 게이트의 경로 결정에만 쓴다 |

- 기준값은 `basic_profile.PROFILE_CONFIG`에 있고 아직 조정하지 않은 기본값이다. 검증 구간 데이터로 조정한다.
- 패턴 힌트(`FAN_IN_SHAPE`, `PASS_THROUGH`, `JUST_BELOW_THRESHOLD` 등)는 조사할 곳을 알려줄 뿐 판정이 아니다. 각 힌트는 근거 사실 ID를 가진다.
- 현금 거래 사실은 힌트를 만들지 않는다. 게이트는 힌트만 읽으므로 현금 사실을 더해도 게이트 결과와 수치는 그대로다. 현금 사실은 체크리스트의 `repeat_cash` 근거로만 쓴다. 거래 방식은 돈이 어떻게 움직였는지일 뿐, 현금의 출처나 목적은 데이터에 없다.
- 유사도 계산은 바꿔 끼울 수 있다. 실제 데이터에는 FastRP 임베딩(`embedding_similarity.py`), 자동 테스트에는 프로파일 특성 벡터(`similarity.FeatureSimilarity`)를 쓴다. 참조 계좌는 학습 구간의 세탁 계좌로만 만든다.

## 노드 임베딩 (FastRP)

Neo4j GDS `fastRP`와 같은 알고리즘을 numpy·scipy로 구현했다(`fastrp_embeddings.py`). 64차원 중 16차원은 계좌의 입출금 특성(상대 계좌 수, 거래 수, USD 합계)을 투영하고(GDS `propertyRatio` 0.25), 반복 가중치는 GDS 기본값 `[0, 1, 1]`이다.

```powershell
.venv\Scripts\python -m pip install -r agent-service/requirements-embeddings.txt
.venv\Scripts\python agent-service/fastrp_embeddings.py --train-end 2022-09-06T13:36:00
.venv\Scripts\python agent-service/check_embeddings.py
```

- **정보 누수 방지**: 학습 구간(팀 V2 평가의 검증 시작 2022-09-06T13:36 이전) 거래만 읽는다. 결과는 `data/embeddings/`에 저장하고 덮어쓰지 않으며, 파일 해시를 manifest로 확인한다.
- **사용 제한**: 학습 구간 안의 알림, 학습 그래프에 없던 새 계좌는 유사도를 계산하지 않는다. 자기 자신은 가장 가까운 참조 계좌에서 제외하고, 과거 참조 계좌인지는 별도 표시한다.
- **HI-Small 결과**: 학습 거래 2,498,986건, 계좌 407,001개, 참조 세탁 계좌 3,170개, 생성 21초.

### 검증 구간 점검 결과 (2026-11-25, 벤치마크 아님)

검증 구간의 세탁 거래 계좌 1,533개와 정상 계좌 표본 20,000개를 비교했다. 최종평가 구간은 읽지 않았다.

| 방식 | AUC 전체 | 처음 보는 계좌 | 과거 참조 계좌 |
|---|---|---|---|
| 가장 가까운 참조 계좌와의 코사인 (현재 구현) | 0.506 | 0.463 | 0.602 |
| 가까운 계좌 50개 중 세탁 계좌 비율 (사전에 정한 대안 1개) | 0.527 | 0.484 | 0.624 |

두 방식 모두 무작위 수준이다. 참조 계좌가 많아 거의 모든 계좌의 최대 유사도가 0.96 이상으로 포화된다. **비지도 FastRP 유사도는 이 데이터에서 세탁 계좌를 가르는 라우팅 신호가 되지 못했다.** 게이트(3단계)는 그래프 사실을 주축으로 설계하고, 유사도는 기록만 하거나 다른 신호로 대체한다. 검증 구간에 맞춰지는 것을 막기 위해 추가 변형은 시도하지 않았다.

## 위험 점수 (팀 룰+ML, 게이트의 라우팅 신호)

PPT 게이트의 유사도 축 자리에 팀의 룰+ML 결합 점수를 쓴다(`risk_score.py`). 팀 코드는 수정하지 않고 호출한다: 수취 계좌 특성 로지스틱 모델(`ml-service/recipient_hybrid.py`, `graphWithAvailabilityAndDelta`)과 V2 룰 점수를 50:50으로 결합한다. 계수와 경계는 팀 스크립트가 고정한 파일에서 읽고 해시로 확인한다. 수취 계좌의 지난 5일 이력은 로컬 원본 색인에서 알림 시각 이전만 읽는다.

준비(저장소 루트, 모두 Git 제외 폴더에 생성):

```powershell
python data-pipeline/evaluation_index.py --source data/processed/HI-Small/transactions.csv --output data/evaluation/HI-Small-source.sqlite3
python data-pipeline/prepare_evaluation.py --index data/evaluation/HI-Small-source.sqlite3 --output data/evaluation/HI-Small-v2
python rule-service/evaluate.py --cases data/processed/HI-Small-MVP/cases.json --target-recall 0.9 --output artifacts/hi-small-pilot.json
python rule-service/experiment.py tune --data data/evaluation/HI-Small-v2 --baseline artifacts/hi-small-pilot.json --target-recall 0.9 --output artifacts/rule-v2-frozen.json
python scripts/evaluate-recipient-activity.py develop --output artifacts/recipient-activity-frozen-20261123-final.json
python scripts/evaluate-recipient-activity.py evaluate --freeze artifacts/recipient-activity-frozen-20261123-final.json --output artifacts/recipient-activity-fresh-20261123.json
python scripts/evaluate-recipient-hybrid.py develop --output artifacts/recipient-hybrid-frozen-next.json
python scripts/evaluate-recipient-hybrid.py evaluate --freeze artifacts/recipient-hybrid-frozen-next.json --output artifacts/recipient-hybrid-fresh-next.json
.venv\Scripts\python agent-service/check_risk_score.py
```

- 기준선은 Neo4j 시범 결과 대신 같은 시범 12건의 오프라인 평가를 쓴다. 기준선은 비교 기록에만 쓰이고 선택 설정과 모델에는 영향이 없다.
- `recipient-activity-fresh-20261123.json`은 팀 스크립트가 고정해 읽는 파일명이다.
- **재현 확인 (2026-11-25)**: V2 룰 설정, 입금 활동 4개 행, 룰+ML 결합 5개 행이 팀 기록과 모두 같았다. `check_risk_score.py`로 팀의 새 평가 250건을 에이전트 연결 코드로 다시 채점해 탐지 84·오탐 91(오탐 50% 경계 77·65)이 팀 기록과 일치함을 확인했다.
- 알림 거래가 모델 학습 사례(V2 검증 250건)이면 `inModelTrainingSet=true`다. 평가에서는 이 사례를 제외한다.
- 위험 점수는 원본 색인에 대상 거래가 있을 때만 계산한다. 합성 사례에는 `target_not_in_source_index`로 계산하지 않는다.

## 알림 기준 (V2 룰)

알림은 넓게 올리고 오탐은 게이트와 조사 단계에서 줄인다. 알림 기준은 팀 V2 룰 설정(`alert_rules.py`, 7일 창, 집금 2개·분산 12개 이상, 65점)이다. V2 검증 250건에서 비교한 결과(`validation_scores.py`, 룰+ML은 교차검증 점수):

| 알림 기준 | 세탁 탐지/100 | 정상 오탐/150 | 보정 Recall | 오탐률 |
|---|---|---|---|---|
| 기본 룰 (24시간) | 56 | 66 | 55.2% | 44.0% |
| **V2 룰 (7일)** | **94** | 123 | **93.7%** | 82.0% |
| 룰+ML ≥ 경계 | 91 | 101 | 90.8% | 67.3% |
| 기본 또는 V2 또는 룰+ML | 94 | 130 | 93.7% | 86.7% |

- V2 룰이 가장 넓고, 다른 기준을 합쳐도 세탁 탐지가 늘지 않았다. V2 룰은 이 검증 표본으로 고른 설정이라 수치가 낙관적이다(팀의 새 평가 250건에서 87.78%).
- 세 기준 모두 놓친 세탁 6건(BIPARTITE, CYCLE, 유형 미지정)은 에이전트까지 오지 않는다. 룰 담당과 공유할 항목이다.
- 팀 백엔드의 기본값은 아직 24시간 룰이다. `alert_context`는 알림의 룰 설정을 `ruleConfigId`(`v2`/`other`)로 기록한다.

## 게이트 (evidence_check)

| | 세탁 신호 사실 있음 | 없음 |
|---|---|---|
| **룰+ML 위험 ≥ 0.4869** | `fast_track` → 유형 판별 | `investigate` (증거 충돌) |
| **위험 < 0.4869** | `investigate` (새 유형 의심) | `close` (오탐 종료, LLM 0회) |

- 세탁 신호 사실은 `CYCLE_PATH`, `PASS_THROUGH`, `RAPID_BURST`, `REPEATED_AMOUNTS`, `JUST_BELOW_THRESHOLD` 힌트다. 집금·분산 모양 힌트는 정상에도 흔해 제외한다. 조정 전에 정했다.
- 안전 규칙: 알림 룰에 걸리지 않은 거래는 `rule_not_flagged`로 종료한다. 위험 점수가 없으면 종료하지 않는다(사실 있으면 조사, 없으면 사람 검토). LLM 예산이 없으면 LLM이 필요한 경로 대신 사람 검토로 보낸다.
- 종료할 때 확인한 프로파일 사실 ID(`closureBasisFactIds`)를 남긴다(PPT: 오탐 근거 기록).
- **경계 조정** (`tune_gate.py`, `gate_config.json`): V2 검증 구간에서 V2 룰이 올린 알림 217건(세탁 94·정상 123)만 사용하고, 위험 점수는 교차검증 점수를 쓴다. PPT의 Recall 손실 한도 5%는 시스템 전체 몫이므로 게이트에는 2%를 배정했다. 조정 당시 결과는 Recall 손실 1.1%(세탁 1건 종료), 오탐 감소 15.5%(정상 19건 종료)였다. 그 뒤 그래프가 잘린 알림은 확인 없이 닫지 않게 바뀌어(세탁 1·정상 12건이 이 칸), 지금 코드로 같은 경계를 다시 계산하면 **Recall 손실 0%, 오탐 감소 5.7%(정상 7건 종료)**다(2026-12-09 재계산). 5%를 모두 쓰는 경계(0.5618)는 다시 계산하지 않았다. 같은 217건으로 경계를 정하고 성능도 보고하므로 이 수치는 낙관적이다.
- **독립 표본** (V2 holdout 250건, 경계 조정에 쓰지 않음, 위험 점수는 동결 모델로 새로 계산): V2 룰 알림 187건(세탁 88·정상 99) 중 **한 건도 닫지 않았다. Recall 손실 0%, 오탐 감소 0%** (2026-12-09). 위험이 낮고 세탁 신호 힌트가 없는 알림은 5건뿐이었고, 5건 모두 그래프가 잘려 사람 검토로 보냈다.
- **채택하지 않은 안**: 막는 조건을 "그래프 어디든 잘림"에서 "알림 두 계좌의 거래를 다 못 읽음"으로 좁히면 검증 구간에서는 오탐 감소 10.6%(Recall 손실 0%)였다. 그런데 holdout에서는 위 5건을 모두 닫아 세탁 2건(모으고 흩뿌리기 1건, 유형 미지정 1건)을 놓쳤다(Recall 손실 2.2%, 오탐 감소 3.0%). 알림 계좌 밖이 잘리면 세탁 구조를 놓칠 수 있으므로 그래프 전체 기준을 유지한다.
- **한계**: 세탁 신호 힌트가 정상 알림의 72%, 세탁 알림의 62%에서 나왔다. 기본 기준값으로는 사실 축의 구분력이 약하다. 게이트는 독립 표본에서 오탐을 줄이지 못했다(0%). 위험이 낮고 신호가 없는 알림이 적고, 그나마 그래프가 잘려 있기 때문이다. PPT 목표(오탐 40% 감소)는 게이트가 아니라 조사 단계에서 검토 순서를 얼마나 개선하는지로 재야 한다.

### 보조 검토 신호

백엔드는 룰이 탐지하지 않은 거래도 `graph.meta.repeatCashDeposit`(직전 7일 같은 방향의 현금 입금 4건)이 있으면 사람 검토 후보로 올린다. 에이전트는 이 신호를 그대로 믿지 않고 `review_signals.py`가 거래 방향·시각·지급 방식·순서를 그래프에서 다시 확인한다. 계약은 rag-service `evidence.repeat_deposit_evidence`와 같고, 맞지 않으면 알림을 반려한다(`review_signal_mismatch`).

- 신호가 확인된 알림은 룰 미탐지(`rule_not_flagged`)나 낮은 위험 점수로 닫지 않는다. `investigate`로 보낸다(`auxiliary_review_signal`).
- 신호는 알림 사실(`alert.signal.repeatCashDeposit.*`)이므로 그것만으로 의심 항목이 될 수 없다.
- 신호 검사에서 반려된 알림은 다른 입력 반려처럼 바로 끝난다. 사람 검토로 가지 않고 검토 묶음도 없다.

## 공통 LLM 호출부 (llm_client)

LLM 노드(investigator, typology, report_judge)는 모두 `LLMClient.call()`로 모델을 부른다. OpenAI Responses API의 엄격한 JSON 스키마 출력을 쓰고, 표준 라이브러리만 사용한다. 호출 결과는 예외 없이 `status`가 `ok` 또는 `held`인 사전으로 돌아온다.

| 오류 | 분류 (`errorClass`) | 처리 |
|---|---|---|
| 키·모델 없음 | `configuration` | 호출하지 않고 보류 |
| 401·403 | `auth` | 재시도 없이 보류 |
| 429 잔액 부족 | `quota` | 재시도 없이 보류 |
| 400·404(모델 없음) 등 요청 오류, 입력 512KB 초과 | `request` | 재시도 없이 보류 |
| 429 요청 한도, 408·409·5xx, 연결 끊김·응답 잘림·시간 초과 | `transient` | 최대 2회 재시도, 지수 백오프(1→2초, 상한 8초), `Retry-After` 반영 |
| JSON 아님, 응답 미완료, 호출자 검증 실패(허용되지 않은 ID 등) | `output` | 1회 재시도 후 보류 (PPT 예외 처리). 재시도에는 같은 입력에 오류 코드와 호출자가 정한 고정 안내문 한 줄을 덧붙인다(`retry_hints`). 거부된 응답이나 공급자 문구는 넣지 않는다 |
| 모델 거절 | `refusal` | 재시도 없이 보류 |
| 남은 호출 수 0, 마감 시각 임박 | `budget`, `deadline` | 호출·대기하지 않고 보류 |

- 결과에는 시도별 HTTP 상태, 공개된 오류 코드, 응답 ID, 토큰, 대기 시간과 전체 비용이 남는다. API 키, 제공자의 오류 원문은 남기지 않는다. 키를 그대로 출력한 응답은 거부한다.
- 키는 프로세스 환경변수에서 읽는다. `.env`는 `read_env_file()`로 명시할 때만 읽고 환경변수를 바꾸지 않는다.
- 가격은 `gpt-6-luna` 공개 가격(입력 $0.10, 캐시 입력 $0.01, 출력 $0.50 / 100만 토큰)이다. 가격을 모르는 모델은 비용을 `null`로 둔다.
- 실제 API 점검: `.venv\Scripts\python agent-service/llm_smoke.py --env-file .env`. 2026-11-25 결과: 구조화 응답 정상(토큰 234, $0.000055, 3.5초), 없는 모델은 1회 호출 후 `llm_model_not_found`.

### 보류 분류 (상태의 `hold`)

알림이 자동으로 끝나지 않고 사람 검토로 가면 `status=held`, `route=human_review`와 함께 분류를 남긴다.

| `hold.category` | 의미 | 예 |
|---|---|---|
| `evidence_insufficient` | 근거 부족 | 위험 점수도 세탁 신호도 없음, 규정 근거를 찾지 못함 |
| `model_failure` | 모델 실패 | 일시 오류 재시도 소진, 형식 오류 반복, 거절, 인증·요청 오류 |
| `budget_exceeded` | 예산 초과 | LLM 호출 8회 또는 60초 소진 |
| `no_progress` | 진전 없음 | 같은 도구·인자 반복, 미확인 항목이 2단계 연속 줄지 않음 |

`hold`에는 노드, 이유 코드, LLM 오류 분류, 마지막 오류 코드, 응답 ID를 함께 남긴다. 사실·인용 불일치처럼 검증에서 틀린 초안은 보류가 아니라 반려(`rejected`)로 구분한다(8단계).

## 조사 루프 (investigator + graph_tools)

게이트가 `investigate`로 보낸 알림만 들어온다. LLM은 매 단계 체크리스트 상태를 갱신하고, 도구 하나를 부르거나 결론을 낸다. 도구 계산은 코드가 하고, 다음 노드는 `evidence_check`의 루프 검사가 정한다.

```
evidence_check --investigate--> investigator --call_tool--> graph_tools --> evidence_check
                                     └--------conclude-------------------> evidence_check
evidence_check --typology / fast_track--> typology --> str_writer --> verifier --> (report_judge) --> human_review
evidence_check / investigator --held--> typology_hint --> human_review
```

- 실행 범위는 연결한 어댑터로 정한다. 모델이 없으면 게이트까지, 모델만 있으면 조사 루프까지(유형 판별로 넘어갈 경로만 기록), 모델과 RAG 도구(`call_tool`)가 있으면 끝까지 간다. 보류는 모델이 연결된 실행이면 `human_review`를 거친다. RAG 도구가 있으면 그 전에 `typology_hint`가 근거를 인용한 유형 가설을 붙인다. 보류 사유와 승인 불가는 그대로이고, 가설이 실패하거나 불확실하면 기록만 남는다.
- 결론을 낼 때 체크리스트에 인용한 사실(의심 항목 먼저, 최대 40개)을 `investigationFacts`로 typology에 넘긴다.

**도구 4개** (`graph_tools.py`). 결과는 `inv.T{n}.*` 근거 사실로 상태에 쌓이고 이후 단계에서 인용할 수 있다.

| 도구 | 인자 | 하는 일 |
|---|---|---|
| `trace_funds` | 계좌, 방향(정방향·역방향), 1~2홉, 창 24·72·168시간 | 받은 돈이 어디로 이어졌는지, 어디서 왔는지 시간 순서로 추적 |
| `find_cycles` | 계좌, 2~4홉, 창 | 그 계좌를 지나는 시간 순서 순환 경로. 계좌가 순환의 어디에 있든 찾고, 같은 순환은 한 번만 센다 |
| `account_profile` | 계좌 | 아무 계좌나 `basic_profile`과 같은 지표로 측정 |
| `expand_account` | 계좌 | 원본 색인에서 그 계좌의 과거 거래를 50건 더 읽음. 알림 시각 이전 7일만, 알림 계좌에서 4홉까지. 거래 저장소(`graph_source`)를 붙인 실행에서만 모델에게 보여 준다(`offered_tools`) |

- 도구는 알림 시각 이전 거래만 쓴다. 경로는 20개, 사실당 거래 ID는 50개, 작업 그래프는 2,000건이 상한이다. 순환 탐색이 상한에 걸려 0건이면 `cycleSearchTruncated`를 함께 내고, 그때는 순환 항목을 정상·해당 없음으로 닫을 수 없다(`cycle_search_incomplete`).
- 도구 호출 기록에는 `toolsVersion`(현재 `graph-tools-v4`)이 붙는다. 재계산은 다른 버전의 기록을 `tool_version_mismatch`로 거부한다. v1(필드 없음)의 `find_cycles`는 그 계좌에서 출발해 돌아오는 순환만 셌고, v2의 `account_profile`에는 현금 사실이, v3에는 통과 구간 여부와 알림 계좌와의 거래 수가 없었으므로, 그때 저장한 실행은 지금 코드로 다시 검증되지 않는다.
- 합성 테스트에는 `NoExpansionSource`(서브그래프만), 실제 데이터에는 `IndexSource`(원본 색인)를 쓴다. 저장소 없이 실행하면 `expand_account`는 거래를 더할 수 없으므로 도구 목록·응답 형식·검사에서 뺀다. 모델이 그래도 고르면 `invalid_tool_call`로 재시도한다.
- LLM에 주는 계좌 목록에서 알림 계좌의 직접 상대(distance 1)는 알림 계좌로 보낸 건수와 받은 건수(`sentToAlertAccounts`, `receivedFromAlertAccounts`)를 함께 받고, 알림 계좌와 거래가 많은 순으로 앞에 선다. 상대 계좌에 `account_profile`을 부르면 같은 값이 사실(`alertLink.*`)로 남는다. 주요 상대 계좌를 고르고, 그 계좌가 알림의 어느 쪽인지 알고 판단하게 하려는 것이다. 상대 계좌 역할을 의심으로 두면서 알림 밖 계좌의 프로필 사실을 인용하면 같은 호출의 `alertLink.*`(0보다 큰 값)도 인용해야 한다(`counterparty_link_missing`, 한 번 재시도). 샘플 실행에서 Judge가 "조회한 계좌가 주요 상대라는 연결 근거가 없다"며 이 항목을 두 번 보류했다.

**체크리스트 6항목** (`investigator.CHECKLIST`): `onward_flow`(경유·통과), `source_pattern`(집금·분산), `circularity`(순환), `counterparty_role`(주요 상대 계좌가 경유 계좌인지, 흐름 사실로 판단), `amount_pattern`(반복 금액·기준 이하 쪼개기), `repeat_cash`(알림 계좌의 현금 거래 반복, 특히 같은 상대의 반복 현금 입금. 현금 사실 `cash.*`로 판단). 상태는 `suspicious`, `benign`, `not_applicable`, `unconfirmed`다.

**코드 검증** (위반하면 `output` 오류로 1회 재시도 후 보류):
- `unconfirmed`가 아니면 근거 사실 ID를 하나 이상 인용한다. 입력에 없는 ID는 거부한다.
- 알림 사실(`alert.*`, 룰 결과)만으로는 `suspicious`가 될 수 없다. 알림이 울린 이유를 다시 의심 근거로 쓰는 순환 논리를 막는다.
- 항목마다 의심 근거로 인정하는 사실 종류가 정해져 있다(`SUSPICION_EVIDENCE`). 모양 힌트나 상대 계좌 수만으로는 경유 계좌로 보지 않는다.
- 의심 근거는 값으로도 의심을 보여야 한다(`shows_suspicion`). 순환 0건, 상대 1개, 후속 거래 0건은 종류가 맞아도 근거가 아니다. 조정한 기준이 아니라 논리적 최소값이다.
  빠른 전달(`fastestForwardSeconds`)은 반대로 상한이 있다. 프로필의 빠른 전달 기준(60분) 안일 때만 근거다.
- 도구 사실은 그 호출이 무엇을 봤는지도 맞아야 한다(`fact_scope`). 후속 흐름(onward_flow)은 알림의 송금·수취 계좌에서 forward로 추적한 결과만, 순환은 그 두 계좌를 지나는 순환만 근거가 된다. 역방향 추적이나 다른 계좌의 순환은 다른 질문의 답이다. 반복 현금도 알림 계좌를 본 도구 사실만 근거가 된다. 조사 절 재검사도 같은 규칙을 쓴다.
- 룰이 CYCLE을 탐지했거나 알림 계좌의 `cycleCount`가 1 이상이면 순환 항목을 정상이나 해당 없음으로 닫을 수 없다(`known_cycle_denied`). 다른 계좌의 순환은 막지 않는다.
- `trace_funds` forward의 `forwardedShare`는 그 계좌에 처음 돈이 들어온 뒤의 출금만 센다. 그 전의 지급은 받은 돈을 넘긴 것이 아니다.
- 결론과 체크리스트가 모순되면 거부한다. 도구 인자는 도구별로 허용된 값만 받는다.

**종료 조건** (`evidence_check.loop_decide`, PPT 순서). 결과 판정은 LLM이 결론을 낼 때만 한다. 체크리스트가 다 찼어도 LLM이 더 조사하려 하면 끊지 않는다.

| 조건 | 경로 | 이유 코드 |
|---|---|---|
| 미확인 0개, 의심 2개 이상 | `typology` | `evidence_sufficient` |
| 미확인 0개, 의심 0개, 정상 2개 이상, LLM 결론 "혐의 없음", 도구 1회 이상 사용 | `human_review` | `no_suspicion_requires_review` (근거 사실 ID 기록) |
| 그 외 결론 | 사람 검토 | `checklist_incomplete`, `checklist_mixed`, `closure_not_confirmed`, `closure_without_investigation` |
| 같은 도구·인자 반복, 미확인이 2단계 연속 줄지 않음(미확인 0개는 제외) | 사람 검토 | `repeated_tool_call`, `unconfirmed_not_decreasing` (`no_progress`). 정체는 investigator가 결정한 직후에 판정하고, 요청한 도구는 실행하지 않는다(`gate.loop.skippedTool`). 같은 계좌에 더 넓게 부른 앞의 호출에 이미 포함되는 호출(순환 탐색의 홉·창을 줄임, 같은 창·방향 추적의 홉을 줄임)은 검사에서 `covered_tool_call`로 한 번 재시도한다. 앞의 순환 탐색이 상한에 걸렸으면 좁혀 다시 부를 수 있다. 지시문은 처음부터 가장 넓은 범위로 부르게 한다 |
| LLM 예산·시간 소진 | 사람 검토 | `llm_budget_exhausted`, `deadline_exceeded` |

- 조사 루프는 LLM 호출 2회를 유형 판별과 Judge 몫으로 남긴다(`RESERVED_LLM_CALLS`). Judge가 켜져 있으면 유형 판별은 재시도해도 Judge의 1회를 쓰지 않는다. 초안은 템플릿이라 LLM을 쓰지 않는다. 도구 3회(`maxIterations`) 뒤에는 도구 없이 결론만 내는 마지막 기회를 한 번 준다.
- `basic_profile`에 조사용 사실을 추가했다: `flow.topInCounterpartyShare`, `flow.topOutCounterpartyShare`, `amounts.similarAmountCounterparties`.

### 조사 결과를 초안·Judge·사람에게 넘기기

판단은 investigator와 typology가 이미 내렸다. 아래 단계는 그 판단을 근거 ID와 함께 옮기고 검증만 한다. 절 작성과 검증은 LLM을 쓰지 않고, Judge는 조사 항목을 더해도 호출 1회다(답이 형식이나 근거 검사에 걸리면 기존처럼 1회 재시도).

| 단계 | 파일 | 하는 일 |
|---|---|---|
| 절 작성 | `investigation_section.py` | 알림 사유, 조사 경로, 확인한 사실, 해석, 유형 가설, 사람이 확인할 것을 **고정 문장**으로 쓴다. 의심·정상·해당 없음 판단, 확인한 사실, 알림 사유, 유형 가설 줄에는 사실 ID가, 유형 가설과 인용문 줄에는 문서 청크 ID가 붙고, 절의 `evidence`에서 값과 거래 ID로 풀린다. 안내와 주의 문구, 미확인 항목, 인용된 사실이 없는 조사 경로에는 ID가 없을 수 있다. 모델이 쓴 문장은 넣지 않는다 |
| 재계산 | `evidence_replay.py` | 알림 그래프와 도구 호출 기록으로 사실을 처음부터 다시 계산한다. `expand_account`로 읽은 거래는 기록에 남은 원본으로 계산하고, 계좌와 기간만 확인한다. 원본 저장소와는 대조하지 않는다. 인용된 사실이 그 거래를 쓰면 절의 `expandedTransactions`에 싣는다. 도구 인자가 모델에게 허용한 범위(방향, 창 24·72·168시간, 도구별 홉) 밖이면 `tool_arguments_out_of_range`로 거부한다. 도구는 받은 인자대로 계산하므로, 이 검사가 없으면 1년 창 같은 기록도 그대로 재현됐다 |
| 검증 | `verify_section` | 사실의 값·거래 ID, 알림 식별자, 체크리스트와 문장의 일치, 인용문과 문서 원문, 확정 표현, Markdown과 해시를 확인한다. 초안이 있는 실행에서 실패하면 `rejected` / `investigation_section_invalid` |
| Judge | `judge_evidence.py` | rag-service의 입력·지시문·판정 규칙에 조사 항목을 더한다: **의심·정상** 체크리스트 항목(`investigation:*`)과 유형 가설(`typology:*`). "해당 없음"과 "미확인" 항목은 판정하지 않는다. 근거 부족이 아닌 판정은 그 항목 자신의 사실 ID를, 가설은 자신의 문서 청크도 인용해야 한다. 이 요구는 각 항목의 질문에도 적어 모델에게 알린다. 지키지 않은 항목은 응답 전체를 버리지 않고 **그 항목만 근거 부족**으로 센다(`own_evidence_downgrades`). 항목에 모델의 판정(`modelVerdict`)과 걸린 검사(`codeCheck`)를 남기고, `judge.downgradedItems`와 보류의 `downgradedItems`에 항목 ID를 적는다. 결과의 `parts`에 초안과 조사의 판정을 따로 남긴다. 같은 원문 절에서 나온 청크가 여러 개면 절 본문(`originalSection`)은 처음 한 번만 싣고, 나머지는 `sameSectionAs`로 그 청크를 가리킨다(`share_sections`, 저장된 실행에서 Judge에 보낸 절 본문의 46%가 중복이었다) |
| 검토 묶음 | `review_packet.py` | 알림, 종료 사유, 게이트, 체크리스트, 조사 절, 초안, 검증, Judge, 우선순위 재료, 비용과 전체 해시(`packetSha256`) |
| 게이트 종료 기록 | `closure_record.py` | 게이트가 닫은 알림의 스냅샷 해시, 룰 결과, 게이트 판정, 확인한 신호 사실과 값, 비용과 전체 해시(`recordSha256`). 아래 "게이트 종료 기록" |

끝난 방식에 따라 남는 것 (모델·RAG 도구·Judge를 모두 연결한 실행):

| 끝난 방식 | 조사 절 | 초안 | Judge 판정 | 검토 묶음 |
|---|---|---|---|---|
| 검증 통과 후 Judge 통과·보류·반려 | 있음 | 있음 | 있음 | 있음 |
| 조사에서 의심 없음, 항목이 섞임, 조사 중단 | 있음 | 없음 | 없음 | 있음 |
| 유형을 정하지 못함(`uncertain`), 초안 전 모델 실패 | 있음 | 없음 | 없음 | 있음 |
| 게이트 보류 | 있음(조사 생략 표시) | 없음 | 없음 | 있음 |
| 게이트 종료(낮은 위험, 룰 미탐지) | 없음 | 없음 | 없음 | **없음** (종료 기록을 남김) |
| 입력 반려(룰 결과 불일치, 변조된 보조 신호, 정답 필드) | 없음 | 없음 | 없음 | **없음** |

- 초안 전에 보류된 알림은 `human_review`가 조사 절을 만들고 검증해 무엇을 확인했는지 남긴다. 검증하지 못한 절은 보여 주지 않고 오류만 남긴다.
- 검토 묶음의 `allowedDecisions`는 백엔드 이력 API와 같은 이름(`approved`, `revision_requested`, `rejected`)을 쓴다. 검증된 초안이 없거나 반려된 실행, Judge가 보류하거나 실패한 실행에는 `approved`가 없다. Judge를 켜지 않은 실행은 검증만으로 승인할 수 있다.
- 검토 묶음의 `run`에는 시작 시각과 묶음까지 걸린 시간(`durationSeconds`), LLM 노드 호출마다 이름·결과·걸린 시간과 시도별 오류 코드·재시도 안내 여부(`llmCalls[].attempts`)가 있다. 응답 문구나 키는 넣지 않는다.
- 묶음에서 investigator의 판단 이유는 `unverifiedModelNotes`에만 있다. 초안, 조사 절, Judge 입력에는 들어가지 않는다.
- 그래프 도구의 사실은 거래 ID를 최대 50건까지 기록한다(넘으면 `evidenceTruncated`). 조사 절과 판정 결과의 거래 ID는 기록된 만큼이고, Judge 입력에는 사실마다 최대 12건을 싣는다. `evidenceTxCount`는 기록된 건수이고, 상한에 걸려 실제 거래가 더 많은 사실에는 `evidenceTxCountIsMinimum`을 붙인다. 저장된 실모델 실행 52회의 마지막 체크리스트가 인용한 사실 459개 중 16개가 상한에 걸렸다.
- Judge가 켜진 실행에서 문서 원문 스냅샷을 확인하지 못한 가설 인용은 Judge에 넘기지 않고 보류한다(`judge_evidence_unavailable`).

**아직 연결되지 않은 것**
- 시연 화면과 저장본은 Spring → rag-service Judge(`/v1/rag/reports/judge`) 경로를 쓴다. 조사 항목은 agent-service의 `report_judge`에만 들어가므로 **화면, 화면의 Judge 판정, 저장본에는 나오지 않는다.** 검토 묶음을 읽는 백엔드 코드는 PR #9(`feature/agent-packet-link`, 병합 전), 조사 묶음 카드는 프론트 PR #7에 있다. PR #9가 없는 백엔드에서는 묶음 조회가 404라 카드가 숨겨진다.
- 이 브랜치의 백엔드는 Spring이 준비한 검증된 초안(`reviewId`)이 있어야 결정을 저장하고, 저장 요청에 `packetSha256` 자리가 없다. PR #9가 `packetSha256`과 초안 없는 결정 저장을 더한다.
- 게이트 종료 기록을 읽는 화면이나 표본을 뽑아 점검하는 기능은 없다.

### 검토 묶음 파일 (`run_packet.py`)

백엔드의 조회 결과 하나를 조사하고 검토 묶음을 `data/agent-packets/<packetSha256>.json`에 저장한다(Git 제외).

```powershell
# 실행 중인 백엔드에서 (127.0.0.1만, 모델 호출 없음)
.venv\Scripts\python -B agent-service/run_packet.py --base-url http://127.0.0.1:18087 --tx-id TX-000619283 --expand-account <계좌> --corpus data/rag/index.json
# 저장해 둔 /api/graph 또는 /api/graph/expand 응답으로, 실제 모델 호출(유료)
.venv\Scripts\python -B agent-service/run_packet.py --snapshot graph.json --corpus data/rag/index.json --mode openai --env-file .env
```

- **입력**: 응답의 `graph`와 `ruleResult`를 바꾸지 않고 쓴다. 묶음의 `identity`에 있는 `graphSha256`, `ruleResultSha256`, `targetTxId`가 그 조회 결과와 다르면 저장하지 않는다. `identity.snapshotId`는 에이전트의 ID이며 Spring의 snapshotId가 아니다.
- **추가 조회를 하면 그래프가 바뀐다.** 사람이 결정할 화면과 같은 조회 결과로 조사해야 해시가 맞는다. `--expand-account`는 주어진 순서대로 추가 조회한 뒤의 그래프를 쓴다. 조회와 추가 조회마다 응답의 대상 거래가 `--tx-id`와 같은지 확인하고, 다르면 `snapshot_target_mismatch`로 멈춘다.
- **출력 폴더**: 기본은 `data/agent-packets/`이다. 백엔드는 같은 조회 결과의 묶음이 여럿이면 `createdAt`이 가장 늦은 것을 쓰므로, 시험 실행(모델 없음 등)은 `--output-dir`로 다른 폴더에 저장한다.
- **룰**: 백엔드의 룰 결과를 그대로 쓴다. 백엔드는 기본 설정(24시간)이고 이 문서의 평가는 V2(7일)이므로, V2에서는 알림인 거래가 여기서는 룰 미탐지로 닫힐 수 있다.
- **해시**: 파일에는 `packetSha256`이 없고, 파일 이름이 **파일 바이트의 SHA-256**이다. 읽는 쪽은 바이트를 해시한다. 파싱 후 다시 직렬화하면 Java에서는 0.001 미만 소수(`9.36E-4`)와 제어 문자(`\u001F`)의 표기가 달라 해시가 어긋난다. 파일은 1MB까지이고, 임시 파일에 쓴 뒤 이름을 바꿔 쓰다 만 파일이 보이지 않는다.
- **RAG 버전**: 백엔드와 같은 rag-service로 실행해야 한다. 이 브랜치(`546f982` 기반)의 rag-service는 근거 정책 v2로 만든 색인을 거부한다(`corpus_unreadable`). 공통 시연은 `codex/common-review-demo`와 합친 트리에서 실행한다.
- **위험 점수**: 응답의 `hybridScore`를 대상·시각·그래프 해시가 모두 같을 때만 쓴다. 점수가 높고 세탁 신호가 있으면 게이트가 `fast_track`으로 보내 **조사와 체크리스트가 없다**. 체크리스트를 보려면 `--score none`으로 실행한다.
- **모델**: 기본은 `offline`(호출 0회, `llm_not_configured` 보류 묶음)이다. `openai`에서만 호출하고, 키가 들어간 묶음은 저장하지 않는다.
- **계좌 추가 조회 도구**(`expand_account`)는 원본 저장소를 붙이지 않으므로 모델에게 보여 주지 않는다.
- **종료 코드**: 0 저장함 / 2 입력·색인·저장 오류 / 3 묶음 없음: 입력 반려, 또는 게이트 종료(종료 기록은 저장하고 요약의 `closureFile`에 경로를 적는다).

### 게이트 종료 기록 (`closure_record.py`)

게이트가 닫은 알림(룰 미탐지, 또는 위험이 낮고 세탁 신호가 없음)은 사람 검토 목록에 올리지 않는다. 대신 왜 닫았는지를 `data/agent-closures/<recordSha256>.json`에 남긴다(Git 제외). 감사와 표본 점검용이다(2026-11-28 human_review 설계의 결정 D).

- **내용**: 대상 거래와 그래프·룰 해시(`identity`), 룰 점수·기준값·걸린 룰(`alert`), 게이트 판정(위험 점수, 경계 `riskCut`, 이유 코드), 위험 점수의 출처(`riskScore`), 게이트가 보고 신호가 없다고 판단한 사실의 값과 거래 ID(`checkedFacts`), 비용(LLM 0회). `humanReviewRequired=false`이고 `allowedDecisions`가 없다.
- **형식**: 검토 묶음과 같다. 파일 이름이 파일 바이트의 SHA-256이고, 해시(`recordSha256`)는 파일 안에 넣지 않는다.
- **검토 묶음과 다른 폴더에 둔다.** 백엔드(PR #9)는 묶음 폴더의 파일을 모두 사람 검토 대상으로 읽고, 형식이 다른 파일은 조회할 때마다 경고를 남긴다. `run_packet.py`는 `--output-dir` 옆의 `agent-closures`에 쓰고(`--closure-dir`로 바꿀 수 있음), 두 폴더가 같으면 실행하지 않는다.
- 입력 반려(룰 결과 불일치, 변조된 보조 신호, 정답 필드)는 게이트 전에 끝나므로 기록이 없다.

**실모델 실행** (V2 검증 구간, 교차검증 위험 점수, 원본 색인 확장):

```powershell
.venv\Scripts\python -B agent-service/run_investigations.py --env-file .env --per-label 4 --seed 99 --output artifacts/agent-investigation/<새이름>.json
```

### 독립 holdout 평가 (2026-12-09, 사전 등록)

V2 holdout 250건(경계 조정·지시문 수정에 쓰지 않은 표본)으로 실행 전에 지표와 판정 기준을 정하고 한 번씩 돌렸다. 코드 `da60216`, `gpt-6-luna`, gate-v1. 결과 파일에는 스크립트·지시문·게이트 설정·표본의 해시를 함께 남긴다.

**검토 순서** (`compare_review_order.py`, V2 룰 알림 187건: 세탁 88·정상 99, 267회, $1.18): 같은 알림을 세 순서로 줄 세워, 룰이 잡은 세탁의 95%(84건)를 찾을 때까지 본 정상 알림 수를 비교했다. LLM 조사는 게이트 경로와 상관없이 187건 모두 돌렸다.

| 순서 | 본 정상 | 오탐 감소 (95% CI) | 상위 25/50/100건의 세탁 |
|---|---|---|---|
| 룰+ML 위험 점수 | 84/99 | 15.2% (9.4~23.5%) | 19 / 34 / 62 |
| 코드 규칙 조사 (고정 도구 3회 + 검증기 규칙) | 89/99 | 10.1% (5.6~17.6%) | 12 / 25 / 40 |
| LLM 조사, 의심 항목 수 순 | 93/99 | 6.1% (2.8~12.6%) | 13 / 28 / 50 |
| LLM 조사, 결론 순 (보조) | 90/99 | 9.1% (4.9~16.4%) | 20 / 37 / 55 |

- 짝지은 부트스트랩의 차이 구간은 0을 포함한다. LLM 조사로 순서를 바꿔 위험 점수보다 나아진다는 근거는 없다.
- 조사 결론 "의심"은 세탁 77%, 정상 81%로 둘을 가르지 못한다. "의심 없음" 20건 중 10건이 세탁이라(50%, 239건 평가와 같음) 이 결론으로 닫지 않는다.
- 같은 40건을 3번씩 돌리면 28%에서 의심 항목 수가 바뀐다(항목 상태 일치율 88.8%).
- 조사 단계만: LLM 평균 3.86회·최대 5회, 평균 23.7초·최대 39.6초, 평균 $0.0046.
- 사후 분석(발표 수치 아님): 현금 반복 항목이 정상 71/99, 세탁 40/88에서 의심으로 나와 순서를 거꾸로 민다. 빼도 13.1%이고 어느 항목 조합도 위험 점수 순서를 넘지 못했다.

**유형 정확도** (`compare_typology.py`, 유형 있는 세탁 중 V2 룰 알림 51건, 실제 흐름·Judge 끔): IBM 유형을 cycle·fan_in·fan_out·other로 묶어 채점했다. 답 없음은 오답이다.

| | v1 (사전 등록, $0.13) | v2 (수정 후 재확인, $0.19) |
|---|---|---|
| 에이전트 | 3/51 = 5.9% (2.0~15.9%) | **25/51 = 49.0%** (35.9~62.3%) |
| 답을 낸 비율 | 63% | 100% |
| 항상 other | 34/51 = 66.7% | 66.7% |
| 룰 매핑 (CYCLE → FAN_IN → FAN_OUT 순) | 6/51 = 11.8% | 11.8% |

- v1: 답 분포는 fan_in 26, cycle 5, fan_out 1, 답 없음 19이고 other는 0이었다. 유형 판별이 cycle·fan_in·fan_out을 룰이 타깃에서 찾은 패턴이 있을 때만 고를 수 있었고, 51건 중 46건에 FAN_IN 룰이 걸려 모델이 그 패턴을 그대로 답했다. 조사가 찾은 순환은 넘어가지 않았고, 보류된 알림(37%)은 유형 판별까지 가지 못했다.
- 수정(위 노드 표 6번): 두 알림 계좌의 모양을 근거로 넘기고, 유형과 other(모으고 흩뿌리기, 흩뿌리고 모으기, 경유 계층)의 뜻과 "대략 7곳 이상일 때만 모은다·나눈다"는 기준을 지시문에 적고, CYCLE 룰의 cycle 강제를 없애고, 보류된 알림에도 가설을 붙였다. 기준은 검증 구간의 유형 있는 세탁 60건에서 다듬었다(48.3% → 71.7%, 항상 other 71.7%).
- v2는 holdout을 두 번째로 본 측정이다(실행 전에 판정 기준을 정함). 항상 other보다 여전히 낮고(McNemar p = 0.064), 룰 매핑보다는 낫다(p < 0.001). 검증보다 낮은 것은 기준을 검증 60건에 맞춘 만큼 일반화되지 않았기 때문이다. holdout의 모으고 흩뿌리기 19건 중 7건을 fan_in·fan_out으로 답했다.
- 시연 순환 송금은 조사 경로에서 cycle이지만, 시연 점수로 조사를 건너뛰는 경로에서는 other로 답했다(수정 전에는 CYCLE 룰 때문에 항상 cycle). 샘플 v4 묶음은 수정 전 코드로 만들었다.
- 유형 이름(cycle·fan_in·fan_out)을 댄 답만 보면 v1 32건 중 3건(9%), v2 21건 중 5건(24%)이 맞았다(검증 2회차 18건 중 8건). 표본의 2/3가 other라서, 이름을 대는 것이 other보다 나으려면 67% 넘게 맞아야 한다. 지금은 이름을 대면 4번에 3번 틀린다.
- 더 올리기 어렵다. 알림 주변 7일·2홉 그래프에서는 CYCLE 유형의 순환이 보이지 않고(검증 5건 모두), 흩뿌리고 모으기와 FAN-IN은 받은 계좌 쪽에서 모양이 같다. 여기서 더 맞추면 holdout을 세 번째로 보게 된다.
- 그래서 **유형 가설은 이 데이터에서 믿을 만하지 않은 참고 정보**로 두고, 더 고치지 않는다(코드는 이 상태로 둠). 검토자에게 쓸모 있는 것은 체크리스트와 근거 사실이다. 화면에 보여 준다면 확정 유형이 아니라 참고 가설로 표시한다.

**LLM 1회 판정 B2** (`compare_single_call.py`, 2026-12-10 사전 등록, 코드 `c394747`, 같은 187건, $0.10, 실패 0): PPT 평가 계획의 비교군이다. 조사 에이전트가 첫 단계에서 받는 입력(알림, 게이트의 판단과 룰+ML 위험, 알림·기본 프로필 사실, 체크리스트 항목)을 도구 없이 주고, 알림당 한 번 호출해 닫기/검토, 의심 점수(0~100), 유형, 근거 factId를 받았다.

| | B2 LLM 1회 | 비교 |
|---|---|---|
| 닫은 알림 (오탐 종료) | 0/187: 오탐 감소 0%, Recall 손실 0% | 게이트 0/187 |
| 세탁 95%까지 오탐 감소 (95% CI) | 7.1% (3.5~13.9%), 상위 25/50/100건의 세탁 14 / 29 / 58 | 룰+ML 15.2%, LLM 조사 6.1%(결론 순 9.1%) |
| 유형 (51건) | 19/51 = 37.3%, 이름을 댄 답 23건 중 3건 | 에이전트 수정 후 49.0%(21건 중 5건), 항상 other 66.7% |
| 알림당 LLM·시간·비용 | 1회, 평균 3.9초, $0.0005 | LLM 조사 단계 3.86회, 23.7초, $0.0046 |

- 짝지은 부트스트랩: B2−룰+ML −8.6%p(−33.3~+10.1), B2−LLM 조사 +0.9%p(−9.7~+10.7), B2−결론 순 −1.1%p(−12.0~+9.1). B2와 LLM 조사는 차이가 없고, 둘 다 위험 점수 순서를 넘지 못한다.
- 평균 의심 점수는 세탁 61.6, 정상 57.0으로 거의 구분하지 못했다. 187건 모두 검토로 답했다.
- 유형: 에이전트만 맞힌 13건, B2만 맞힌 7건(McNemar p = 0.26)으로 뚜렷한 차이가 아니다. 에이전트 49.0%는 holdout을 두 번째로 본 측정이다.
- 사전 등록한 판정 세 가지(필터가 PPT 목표 달성, 순서가 위험 점수보다 나음, 유형 60% 이상) 모두 미달이다. 배관 확인은 검증 구간 6건($0.003)으로만 했고 지시문은 고치지 않았다.

**FAN_IN 근거의 Cash** (`count_fan_in_cash.py`, 2026-12-10, 모델 호출 없음, 같은 187건): 근거 정책 v1은 FAN_IN 근거 거래가 **전부** Cash일 때만 조건을 충족으로 봐서 모든 집금 초안에 "Cash 조건 미충족"이 들어갔다(11/27 점검: FAN_IN 214건 중 전부 Cash 0건). 12/7 공유 색인의 정책 v2(`37947d1`)는 이 조건을 빼고 "조회된 집금 근거 N건 중 M건이 Cash"만 적는다.

| | 세탁 88 | 정상 99 |
|---|---|---|
| FAN_IN 탐지가 있는 알림 | 81 | 93 |
| 근거가 전부 Cash (v1 조건 충족) | 0/81 | 0/93 |
| 근거에 Cash가 섞임 | 25/81 (31%) | 41/93 (44%) |
| 근거 거래 중 Cash | 119/1,113 (11%) | 217/1,822 (12%) |
| 대상 거래가 Cash | 4/88 (5%) | 11/99 (11%) |

- v1 조건은 독립 표본에서도 한 번도 충족되지 않는다. v2로 바꾼 것이 맞다.
- Cash는 세탁을 가리키지 않는다. Cash가 섞인 FAN_IN은 오히려 정상 쪽에 조금 더 많다(Fisher p = 0.086, 대상 거래는 p = 0.11). 체크리스트의 반복 현금 항목이 정상 71/99, 세탁 40/88에서 의심으로 나온 것과 같은 방향이다. 초안의 Cash 건수는 관찰 사실로만 두고 의심 근거로 쓰지 않는다.
- 이 브랜치의 rag-service는 아직 정책 v1 코드다. 시연 샘플 v4 묶음에는 FAN_IN 탐지가 없어 이 문구가 나오지 않는다.

**결론**: 게이트(0건 종료), 검토 순서, 유형 정확도(수정 후에도 다수 유형 기준선 미만) 모두 독립 표본에서 에이전트의 효과를 보이지 못했다. 오탐을 줄이는 것은 룰+ML 위험 점수다. 에이전트는 알림을 닫거나 순위를 정하지 않고, 사람 검토에 근거 ID가 달린 체크리스트·초안·검증 결과를 붙인다. 유형 가설은 참고 정보일 뿐이다. 여러 단계 조사는 LLM 1회 판정(B2)보다 비용 약 9배, 시간 약 6배를 쓰지만 검토 순서 성능은 같았다. 이 정리가 검토 시간이나 판단을 개선하는지는 측정하지 않았다.

```powershell
.venv\Scripts\python -B agent-service/compare_review_order.py --mode openai --env-file .env --output <결과>.json
.venv\Scripts\python -B agent-service/compare_single_call.py --mode openai --env-file .env --output <결과>.json `
    --compare <compare_review_order 결과>.json
.venv\Scripts\python -B agent-service/count_fan_in_cash.py --output <결과>.json
.venv\Scripts\python -B agent-service/compare_typology.py --mode openai --env-file .env --output <결과>.json `
    --rag-service <색인을 만든 rag-service> --corpus <색인>\index.json
```

### 공통 시연 실모델 확인 (2026-12-09, 벤치마크 아님)

`codex/team-share-20261207`(색인 `6e0e01fd…`)과 합친 트리에서, 백엔드가 계좌를 한 번 추가 조회한 그래프(순환 송금 72건, 반복 입금 56건)로 `run_packet.py --mode openai`를 실행했다. 같은 입력을 여러 번 돌려 결과가 바뀌는지 봤다.

| 실행 | 수정 전 | 수정 후 |
|---|---|---|
| 순환 송금, 시연 점수 사용(`fast_track`) | Judge 응답 3회 중 2회가 `hypothesis_document_not_cited`로 거부. 유형 가설이 STR 정의·법 제4조를 인용 | 5회 모두 Judge 응답 수용. 초안 판정 5/5 통과, 유형 가설 2/5 통과·3/5 근거 부족 |
| 순환 송금, 점수 없이 조사(`--score none`) | 송금 계좌 기준 `find_cycles` 0건 → 순환 항목 미확인 → `unconfirmed_not_decreasing`(T3 결과는 읽지 않음) | 4회 모두 첫 도구(송금·수취 어느 계좌에서 찾든)로 룰의 2홉 순환(6,960초)을 찾아 순환 항목 의심. 상대 계좌 항목이 미확인으로 남거나(3회) 의심이 순환 하나뿐이라(1회) 사람 검토. 유형 판별까지 가지 못함 |
| 반복 현금 입금 | 보조 신호로 조사 진입, 5항목 정상 → `no_suspicion_requires_review` | 같음 |

- 고친 것: 섹션 항목 질문에 자기 근거 인용 규칙과 근거 부족 답을 적음, `find_cycles`를 계좌를 지나는 순환으로, typology 근거 문서를 앞 8개 대신 유형 참고 사례 우선 16개로, 정체 판정을 도구 실행 전으로.
- 유형 가설의 근거 부족은 모델 형식 문제가 아니다. 색인의 순환 참고 사례가 자동차 무역·온라인 도박 업종 사례뿐이라 Judge가 이 거래에 적용할 근거가 없다고 봤다. 일반 순환 거래 유형 원문이 색인에 필요하다.
- 반복 입금은 체크리스트에 지급 방식(현금)을 다루는 항목이 없어 보조 신호 자체를 판단하지 않았다. 그래서 6번째 항목 `repeat_cash`와 현금 거래 사실을 더했다(위 "체크리스트" 절). 더한 뒤 같은 입력으로 3회 실행하니 3회 모두 현금 항목이 의심(같은 송금인의 현금 입금 4건, 7일)이고 나머지 정상 항목은 그대로였다. 의심이 하나뿐이라 초안까지 가지 않고, 상대 계좌 항목이 미확인으로 남거나(2회) 의심·정상이 섞여(1회) 사람 검토로 끝났다. 순환 송금(점수 없이 조사) 1회에서는 알림 계좌에 현금 거래가 없어 현금 항목이 정상이었다. 두 사례 모두 남은 걸림돌은 상대 계좌 항목의 미확인이다.
- 그래서 상대 계좌의 관계(알림 계좌로 보낸·받은 건수), 통과 구간 여부(`passThroughFound`), 알림 계좌 밖 상대 수를 더했다. 그 뒤 5회 실행: 순환 송금(점수 없이 조사) 3회 중 2회가 처음으로 유형 판별·초안·Judge까지 갔다(1회는 전 항목 통과, 1회는 유형 가설만 근거 부족). 상대 계좌 항목은 그 2회에서 1547:800910CC0의 빠른 전달(180초)로 의심, 나머지 1회는 여전히 미확인이었다. 반복 입금 2회는 알림 계좌 밖 상대가 0이라 상대 계좌 항목이 해당 없음으로 정리되고, 의심이 현금 하나라 `checklist_mixed`로 사람 검토가 됐다.
- 묶음의 `run` 기록(같은 날 5회): 실행은 17~23초이고, Judge 호출 한 번이 12~16초로 대부분을 쓴다. Judge가 재시도까지 하면 30초가 넘어 알림당 60초 상한에 가까워진다.

### 검증 구간 실험 결과 (2026-11-26, 설계 5차·6회 실행, 52건, $0.196, 벤치마크 아님)

게이트가 `investigate`로 보낸 알림에서 라벨별로 같은 수를 뽑았다. 회차는 V2 룰·데이터와 헷갈리지 않게 1차~5차로 적는다(결과 파일명 끝의 `-v2`~`-v5`가 2차~5차). 1~3차는 시드 20261126의 같은 8건이고, 3차부터는 같은 표본에 맞추지 않으려고 새 시드(7, 99, 2026)를 추가로 썼다.

| 회차 | 바꾼 것 | 세탁 | 정상 |
|---|---|---|---|
| 1차 | 첫 설계 | 유형 판별 3, 보류 1 | 유형 판별 3, 보류 1 |
| 2차 | 코드가 체크리스트로 판정, 알림 사실만으로 의심 금지 | 보류 3, 종료 1 | 보류 4 |
| 3차 | 조기 종료 제거, 도구 안내 (같은 8건 + 시드 7의 8건) | 유형 판별 4, 보류 4 | 유형 판별 6, 보류 1, 종료 1 |
| 4차 | 항목별 근거 종류 지정 (시드 99, 8건) | 보류 4 | 보류 3, 유형 판별 1 |
| 5차 | 상대 계좌 항목을 흐름 사실로 판단 (시드 2026, 12건) | 보류 3, **종료 3** | 보류 5, 종료 1 |

- 알림당 LLM 평균 4.0회, 약 $0.004, 평균 17~23초(최대 30초). 결과 파일은 `artifacts/agent-investigation/validation-sample-*.json`이다.
- **결론: 지금 데이터와 도구로는 조사 단계가 세탁과 정상을 구분해 안전하게 닫지 못한다.** 닫힌 세탁은 STACK·GATHER-SCATTER의 마지막 수취 계좌로, 주변만 보면 정상처럼 보였다. 고객·목적·업종 정보가 없어서 "의심 신호가 없음"이 정상의 증거가 되지 못한다.
- 조사 후에는 정상으로 설명되는 알림도 사람 검토로 넘긴다. 검토 순위 평가는 상위 175건을 고정하고, 룰+ML 순위와 체크리스트 의심 항목 수를 우선한 순위를 비교한다. 체크리스트가 없는 거래의 의심 항목 수는 정렬에서 0으로 취급하고 확보 건수를 함께 기록한다. Judge 판정은 초안 품질 지표로 보존한다.

## 데이터

- **자동 테스트**: `synthetic_graphs.py`의 합성 사례 5개(집금·통과, 순환, 분산, 정상 쇼핑몰, 정상 급여)와 `rag-service/examples/agent-workflow/`의 소형 사례를 쓴다. 룰 결과는 실제 룰 엔진으로 만든다. 정상 사례 두 개는 룰에 걸리지만 세탁 신호가 없는 오탐 후보다. 합성 사례는 기본 룰로 알림을 만든다(V2 룰은 분산에 상대 계좌 12개 이상이 필요하다).
- **실제 데이터**: IBM HI-Small을 로컬에 받아 전처리한다. `data/`와 `artifacts/`는 Git에 올리지 않는다.

### 실제 데이터 준비와 실행

Kaggle API 토큰이 필요하다. HI-Small 파일 3개(약 510MB)만 받는다.

```powershell
foreach ($f in "HI-Small_Trans.csv", "HI-Small_accounts.csv", "HI-Small_Patterns.txt") {
  kaggle datasets download -d ealtman2019/ibm-transactions-for-anti-money-laundering-aml -f $f -p data/raw/HI-Small
}
python data-pipeline/preprocess.py --input data/raw/HI-Small --dataset HI-Small   # 약 2.5분
python data-pipeline/prepare_mvp.py                                               # 시범 12건, Neo4j 불필요
.venv\Scripts\python agent-service/real_cases.py                                  # 1·2단계 노드 확인
```

전처리 결과가 팀 기록(`data-pipeline/README.md`)과 같은지 확인한다: 거래 5,078,345, 세탁 5,177, 계좌 515,088. 룰+ML 위험 점수와 게이트 조정에 필요한 V2 평가 데이터는 위 "위험 점수" 절의 명령으로 만든다.

### 시범 12건 전체 흐름 (2026-11-25)

V2 룰 알림 → 프로파일 → 룰+ML 위험 점수 → 게이트까지 실행했다. 기능 확인용이며 성능 평가가 아니다.

| 경로 | 세탁 | 정상 |
|---|---|---|
| `fast_track` (위험 높음 + 세탁 신호) | 4 | 0 |
| `investigate` (위험 높음, 신호 없음) | 0 | 6 |
| `close` (알림 룰에 걸리지 않음) | 0 | 2 |

기본 24시간 룰이 놓친 세탁 2건(TX-005056038, TX-005003727)이 V2 룰로 알림에 올라왔다. 학습 구간 안의 알림은 임베딩 유사도를 계산하지 않고, 학습 구간 전 이력이 부족한 9월 1~5일 알림은 팀 코드 규칙대로 이력 없이 위험 점수를 계산했다.
