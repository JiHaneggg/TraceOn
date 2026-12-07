# TraceOn 팀 공통 시연 인수인계

공통 시연 브랜치는 `codex/team-share-20261207`이다. 팀에서 별도로 전달한 `TraceOn-team-demo-20261207.zip`에는 같은 버전의 RAG 색인·공개 원문 스냅샷·합성 시연 거래 1,977건·동결 시연 점수가 들어 있다.

## 실행 순서

1. 아래 명령으로 공통 시연 코드를 별도 폴더에 체크아웃한다.

   ```powershell
   git clone --branch codex/team-share-20261207 https://github.com/JiHaneggg/TraceOn.git TraceOn-team-demo
   Set-Location -LiteralPath 'TraceOn-team-demo'
   ```

2. ZIP의 SHA-256을 함께 전달된 `.sha256` 파일과 비교하고, 방금 체크아웃한 저장소 루트에 ZIP을 푼다. `data/rag`와 `artifacts/common-review-demo/dataset`이 생긴다. 색인 버전과 거래 자료 기준은 저장소의 `docs/common-review-demo-lock.json`에서 확인한다.
3. 저장소의 `docs/common-review-demo.md` 중 **Compose로 서비스 시작 및 확인**을 따른다. 이 기본 시연은 API 키 없이 실행한다. 실제 Judge를 확인할 담당자는 자기 모델 키를 로컬 실행 환경에 입력한다. [Compose 실행 안내](https://github.com/JiHaneggg/TraceOn/blob/codex/team-share-20261207/docs/common-review-demo.md)

## 두 사례의 확인 기준

| 거래 ID | 사례 | 2홉·7일 조회 → 계좌 추가 조회 | 확인할 근거 |
|---|---|---:|---|
| `TX-000619283` | 순환 송금 | 69 → 72건 | 송금 방향과 시각, 보고서 인용 원문 |
| `TX-910000004` | 반복 현금 입금 | 53 → 56건 | 같은 방향의 현금 입금 4건, 보고서 인용 원문 |

두 사례에서 확장한 거래를 확인하고 초안과 인용을 연다. 이어서 검토 결정을 저장한 뒤 다시 열어 그때의 거래·인용과 결정이 복원되는지 확인한다.

## 담당별 통합 확인

- **백엔드**는 팀이 사용할 통합 브랜치를 정하고, 확장 후 그래프와 조사 묶음이 맞는지 검사한다. 저장 후 재시작해 조사 근거와 사람 결정을 확인한다. [PR #9](https://github.com/JiHaneggg/TraceOn/pull/9)
- **에이전트**는 같은 두 사례와 색인으로 실제 조사 Judge를 실행하고, 조사 근거 거래 ID와 판정·사유를 묶음에 기록한다. [PR #8](https://github.com/JiHaneggg/TraceOn/pull/8)
- **프론트**는 통합 Compose의 실제 Spring API를 연결하고, 보고서 Judge·조사 Judge·사람 결정이 화면과 저장본에 표시되는지 확인한다. [PR #7](https://github.com/JiHaneggg/TraceOn/pull/7)
- **DB·RAG**는 현재 시연본의 거래와 원문이 일치하는지 확인하고, 검색·보류 실패를 보완한다. [새 질문 30건 평가](https://github.com/JiHaneggg/TraceOn/blob/codex/team-share-20261207/docs/rag-new-questions-v5-evaluation.md) · [SAML-D 미탐 분석](https://github.com/JiHaneggg/TraceOn/blob/codex/saml-repeat-multiperiod/docs/saml-d-repeat-miss-analysis.md)

이 브랜치는 두 사례를 재현하는 공통 기준이다. 최신 조사 PR의 실제 모델 연동 결과는 담당별 검증에서 확인한다. 팀 ZIP과 실행 기록은 필요한 담당자에게 별도로 전달하며, GitHub에는 코드·실행 안내·평가 질문·집계 결과를 둔다.
