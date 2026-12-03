# SAML-D 반복 현금 입금 두 구간 평가

동결한 IBM V2 룰과 룰+ML 점수에 반복 현금 입금 신호를 추가했을 때, 같은 검토량에서 Recall이 개선되는지 확인했다. 동일한 송금인→수취인 방향에서 대상 거래를 포함해 7일 내 현금 입금이 4건 이상이면 후보가 된다. 선행 입금은 대상 시각보다 앞서야 한다. 기준선 상위 175건 밖의 반복 입금 후보를 기존 점수순으로 최대 10건 올리고, 같은 수만큼 기준선 하위 거래를 제외했다.

기존 SAML-D 평가가 이력으로 사용한 가장 이른 날짜인 2023년 3월 30일보다 앞선 연속 28일 구간 두 개를 확정했다. 구간마다 합성 이상거래 100건과 정상 거래 150건을 뽑고 대상의 직전 7일 이력을 확보했다. 이전 평가 표본 1,000건과 거래 ID 및 방향성 계좌쌍의 중복은 0건이다. 반복 입금 개발에 쓰인 현금 입금의 방향성 계좌쌍도 제외했으며, 새 두 표본 간 방향성 계좌쌍 중복도 0건이다. 두 표본과 제외 조건을 점수 계산 전에 고정했다.

## 결과

| 대상 기간 | 검토량 | 이상거래 적중 | 미탐 | 보정 Recall | 정상 오탐률 |
|---|---:|---:|---:|---:|---:|
| 2023-02-02 ~ 2023-03-01 | 175 | 70 → 72 | 30 → 28 | 68.96% → 70.86% | 70.00% → 68.67% |
| 2023-03-02 ~ 2023-03-29 | 175 | 78 → 80 | 22 → 20 | 78.74% → 80.80% | 64.67% → 63.33% |
| 합산 | 350 | 148 → 152 | 52 → 48 | 73.58% → 75.56% | 67.46% → 66.12% |

위 값은 기존 룰+ML에서 반복 입금 신호를 추가한 결과로 바뀐 수치다. 합산 표본 Recall은 74.00%에서 76.00%로 증가했고, 정상 검토 건수는 202건에서 198건으로 줄었다. 새로 들어온 이상거래 4건은 방향성 계좌쌍 3개에 집중됐다. 500개 대상 거래를 원본 CSV와 대조했고, 검토 여부가 바뀌거나 신호가 잡힌 9건의 입금 이력을 재확인했다. 모델 호출은 0회다.

동결 표본으로 점수와 순위를 재계산해 처음 실행한 기록과 일치함을 확인했다. 기존 공통 집계 함수가 가중 Recall 자리에 표본 Recall을 덮어쓰던 오류를 수정했다. 결과 JSON에서 `recall`은 표본 추출 가중치를 적용한 값이고 `sampleRecall`은 표본 안의 적중 수를 기준으로 계산한 값이다.

이번 평가는 기존 평가보다 앞선 기간의 SAML-D 합성 거래를 사용한 후향 검증이다. SAML-D에는 패턴 인스턴스 ID가 없으므로 중복 확인 단위는 거래 ID와 방향성 계좌쌍이다.

## 로컬 재현

저장소 루트에서 실행한다. Python에 `polars`가 필요하다. `--model-freeze`와 `--rule-freeze`에는 기존 IBM 동결 파일의 로컬 경로를 넣는다. 출력 폴더는 새 경로를 사용한다.

```powershell
python -B scripts/evaluate-saml-d-repeat-multiperiod.py `
  --source-csv artifacts/saml-d-20261127/SAML-D.csv `
  --cross-dir artifacts/saml-d-20261127 `
  --repeat-dir artifacts/saml-d-repeat-holdout-20261127 `
  --new-pair-dir artifacts/saml-d-new-pair-holdout-20261130 `
  --development-dir artifacts/saml-d-repeated-deposits-20261127 `
  --comparison-dir artifacts/saml-d-history-comparison-20261130 `
  --model-freeze artifacts/recipient-hybrid-frozen-20261123.json `
  --rule-freeze artifacts/rule-v2-frozen.json `
  --output-dir artifacts/saml-d-repeat-multiperiod-reproduction
```

출력에는 고정 조건과 해시, 두 표본, 점수·순위 기록, 원본 대조 근거가 포함된 결과와 조회용 SQLite 색인이 저장된다.
