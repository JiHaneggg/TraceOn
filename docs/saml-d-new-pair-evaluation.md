# SAML-D 동일 계좌쌍 7일 이력 검증

IBM HI-Small에서 확인한 단서를 SAML-D의 새 평가 기간에 적용했다. V2 룰이 알림을 내지 않은 거래 중 대상 시각 직전 7일 동안 같은 송금인→수취인 조합의 거래가 없었던 경우를 보조 후보로 올렸다. 방향을 구분하며 대상과 같은 시각의 다른 거래가 있으면 순서를 확정할 수 없어 후보에서 제외한다. 이력은 SQLite 원본 색인에서 직접 조회한다.

## 평가 조건

- SAML-D의 2023년 5월 4일~5월 31일에서 이상거래 100건과 정상 거래 150건을 뽑았다. 이 기간은 앞선 SAML-D 평가 및 반복 현금 입금 개발 기간보다 앞선 별도 기간이다.
- 앞선 평가 표본 두 개와 거래 ID 및 방향성 계좌쌍의 중복은 각각 0건이다. SAML-D는 개별 세탁 패턴 묶음 ID를 제공하지 않아 해당 단위의 중복은 측정하지 않았다.
- IBM에서 동결한 룰+ML 점수, 기존 2홉 그래프와 7일 이력을 사용했다. SAML-D의 단일 금액 열은 방향별 금액으로 해석할 수 없어 기존 SAML-D 평가에서 사용한 구조 기반 룰 채점을 재사용했다.
- 기준선은 룰+ML 상위 175건이다. 보조 후보가 상위 175건 밖에 있으면 기존 점수가 높은 순서로 최대 10건을 올리고, 같은 수만큼 기준선의 하위 거래를 뺐다.

## 결과

| 데이터 | 방식 | 검토량 | 이상거래 적중 | 미탐 | Recall | 정상 오탐률 |
|---|---|---:|---:|---:|---:|---:|
| IBM HI-Small | 기존 룰+ML | 175 | 78 | 22 | 78.37% | 64.67% |
| IBM HI-Small | 7일 이력 기반 재배정 | 175 | 85 | 15 | 85.25% | 60.00% |
| SAML-D | 기존 룰+ML | 175 | 68 | 32 | 68.00% | 71.33% |
| SAML-D | 7일 이력 기반 재배정 | 175 | 70 | 30 | 70.00% | 70.00% |

IBM HI-Small의 Recall은 표본 추출 가중치를 적용한 값이고, SAML-D의 Recall은 표본 안에서 계산한 값이다.

SAML-D에서 검토선 밖의 보조 후보는 이상거래 20건과 정상 25건이었다. 점수 순서대로 올린 10건에는 이상거래 5건이 포함됐고, 빠진 10건에는 이상거래 3건이 포함됐다. 최종 적중은 2건 늘었고 정상 오탐은 107건에서 105건으로 줄었다. 대상 250건과 신규 후보 10건의 7일 이력을 원본 CSV에서 확인했다. OpenAI 호출은 0회다.

IBM 표본은 이전 대상·확인 가능한 패턴과 중복이 없으며 일부 거래 시점이 기존 모델 개발 기간과 겹친다. SAML-D에서 개선 방향은 재현됐으며, 개선 폭은 IBM의 7건에서 SAML-D의 2건으로 줄었다. 두 결과는 각각 하나의 합성 표본과 고정된 검토량에서 측정했다. [SAML-D 제작자 자료](https://github.com/BOztasUK/Anti_Money_Laundering_Transaction_Data_SAML-D)

## 로컬 재현

저장소 루트에서 실행한다. Python에 `polars`가 필요하다. 원본 CSV, 이전 두 평가의 표본과 반복 입금 평가 프로토콜, IBM 동결 모델·룰 파일이 각 로컬 경로에 있어야 한다. 출력 폴더에는 원본 대조용 SQLite와 표본·결과가 생성된다.

```powershell
$source = 'artifacts/saml-d-20261127'
$prior = 'artifacts/saml-d-repeat-holdout-20261127'
python -B scripts/evaluate-saml-d-new-pairs.py `
  --source-csv "$source/SAML-D.csv" `
  --previous-cross-sample "$source/sample.json" `
  --previous-repeat-sample "$prior/sample.json" `
  --previous-repeat-protocol "$prior/protocol.json" `
  --model-freeze artifacts/recipient-hybrid-frozen-20261123.json `
  --rule-freeze artifacts/rule-v2-frozen.json `
  --output-dir artifacts/saml-d-new-pair-holdout
```
