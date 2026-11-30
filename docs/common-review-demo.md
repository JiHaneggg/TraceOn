# 공통 시연 데이터와 RAG 버전

두 사례를 같은 Spring·Neo4j·RAG 환경에서 연다. 두 거래 모두 이전 7일·2홉으로 시작하고 생략된 계좌를 한 번 추가 조회한다. [시연 버전 고정 파일](common-review-demo-lock.json)

| 사례 | 대상 거래 | 초기 → 추가 조회 | 확인할 근거 |
| --- | --- | ---: | --- |
| 순환 송금 | `TX-000619283` | 69 → 72건 | 순환 경로, 대상 거래 금액·시각, 인용 원문 |
| 반복 현금 입금 | `TX-910000004` | 53 → 56건 | 보조 신호 4건, 대상 거래와 입금 3건, 인용 원문 |

기존 IBM 합성 시연 1,902건과 반복 입금 고정 자료 75건을 사용한다. 계좌와 거래 ID가 겹치지 않는지 검사하고, 화면에 필요한 거래 필드만 적재한다. 기존 룰+ML 시연 점수는 같은 그래프 지문에만 연결된다. RAG 색인은 공개 문서 10개·근거 청크 61개이며, 이전 버전도 인용을 조회할 수 있도록 보존한다.

## 재현

팀 공유 ZIP을 새 검증용 체크아웃의 저장소 루트에서 풀면 아래 두 경로가 채워진다.

| 경로 | 내용 |
| --- | --- |
| `data/rag` | 활성 색인, 지정한 두 색인 버전, 해당 공개 문서 원문 스냅샷 |
| `artifacts/common-review-demo/dataset` | 합성 거래 1,977건, 시연 목록, 동결 점수 |

ZIP을 받은 경우 이미 생성한 공통 시연본으로 Compose 시작 단계부터 실행한다. Compose의 별도 설정 파일이 공통 시연본을 Spring에 연결한다.

### 공통 시연본을 직접 만들 때

기존 순환 송금 자료 폴더에서 `transactions.csv`, `manifest.json`, `demo-scores.json`을 준비한다. 팀 RAG 색인과 `raw`·`versions` 폴더를 `data/rag` 아래에 배치한다. 저장소 루트에서 시연 자료를 생성한다. 준비 도구는 원본 파일 해시, 두 색인 버전, 각 인용의 원문 스냅샷을 확인하고 새 출력 폴더를 만든다.

```powershell
python -B scripts/verify-common-review-demo.py prepare --cycle-dir data/processed/HI-Small-MVP --output-dir artifacts/common-review-demo/dataset
```

### Compose로 서비스 시작 및 확인

전용 Compose 프로젝트용 `artifacts/common-demo.env`에 임의의 Neo4j 비밀번호와 `SERVER_PORT=18087`을 설정한다. 이 시연은 API 키 없이 실행한다. Neo4j 적재 포트는 로컬 루프백 `17475`다. 각 명령이 성공한 뒤 다음 명령을 실행한다.

```powershell
$traceOnDemo = @('compose', '--project-name', 'traceon-common-demo-qa', '--env-file', 'artifacts/common-demo.env', '-f', 'docker-compose.yml', '-f', 'compose.common-review-demo.yml')
docker @traceOnDemo up -d --build --wait neo4j rule rag
# Neo4j 비밀번호를 가려서 입력하고, 이 적재 명령에만 사용합니다.
$traceOnPriorPassword = $env:NEO4J_PASSWORD
try {
    $env:NEO4J_PASSWORD = [System.Net.NetworkCredential]::new('', (Read-Host -Prompt '시연 Neo4j 비밀번호' -AsSecureString)).Password
    python -B data-pipeline/neo4j_mvp.py --url http://127.0.0.1:17475 load --dataset HI-Small-MVP --transactions artifacts/common-review-demo/dataset/transactions.csv
} finally {
    $env:NEO4J_PASSWORD = $traceOnPriorPassword
}
docker @traceOnDemo up -d --build --wait backend
python -B scripts/verify-common-review-demo.py verify --dataset-dir artifacts/common-review-demo/dataset --base-url http://127.0.0.1:18087 --output artifacts/common-review-demo/api.json
```

검증기가 전용 이력에 시연 기록을 저장한다. 그래프 거래 ID·금액·시각, 확장 전 초안 만료, 확장 후 초안의 그래프·RAG 버전, 원문 강조 위치를 검사한다. 이력을 다시 열어 저장 당시 거래와 인용을 대조하고, 반복 입금의 승인·수정 요청·반려 기록을 확인한다.

화면에서는 각 대상 거래를 선택하고 **추가 조회 → 근거·초안 준비 → 수치·거래 근거와 연결 근거·원문 → 이력 저장 → 다시 열기** 순서로 확인한다. 탐지 성능 평가 결과와 실제 Judge 결과는 각 평가 기록에서 확인한다. [반복 입금 실제 Judge 검증](repeat-cash-review-demo.md)

## 담당별 연동 확인

- 프론트는 `feature/frontend-status`의 `frontend` 폴더에서 `npm start -- --port 4174 --api http://127.0.0.1:18087`로 실행한다. 브라우저에서 두 사례의 5단계 표시, 확장 후 초안 초기화, Judge 판정 상태, 사람 검토 이력이 같은 거래를 가리키는지 확인한다.
- 에이전트는 `feature/agent-evidence-handoff`에서 ZIP의 `data/rag/index.json`을 공통 색인으로 사용한다. 두 사례부터 조사 근거 ID, 초안과 조사 각각의 Judge 판정, 검토 묶음 생성 여부를 기록한다. 특히 반복 입금은 보조 신호로 조사에 진입하는지 확인한다. 239건 재실행 여부는 소수 사례의 실모델 결과를 확인한 뒤 결정한다.
- 백엔드 연동에서는 Spring 저장본에 조사 절, 조사 Judge 판정, 검토 묶음의 `packetSha256`이 함께 남는 형식을 정한다. 제안은 서버가 검토 묶음을 가져와 내용 해시와 대상 거래·그래프·색인 버전의 일치를 확인한 뒤, 사람이 검토한 묶음을 결정 기록에 연결하는 방식이다. 이 방식이 연결되면 저장본에서 같은 조사 결과를 열어 확인한다.

## 2026-11-30 검증 결과

- 실제 Spring·Neo4j API에서 두 사례의 그래프, 초안, 저장본에 걸쳐 거래 ID와 금액·시각이 일치했다. 원문 대조를 통과한 초안 인용은 순환 송금 14개, 반복 현금 입금 12개였다.
- 브라우저에서 두 사례를 각각 확장한 뒤, 거래 근거와 인용 하이라이트가 저장 전후에 일치했다. 반복 입금에서 근거 거래 4건과 사람이 남긴 수정 요청을 열었다.
- RAG를 끄고 Spring을 재시작한 뒤 저장본 6건의 그래프와 인용을 복원했다. 이 통합 검증의 신규 OpenAI 호출은 0회였다.

## 2026-12-01 프론트 브랜치 연동

- `feature/frontend-status`의 `027d62e`를 공통 Compose에 연결했다. 새 화면에서 두 사례의 거래 수, 초안 준비, 인용 원문, 이력의 수정 요청 복원을 확인했다. 프론트 자동 테스트 59개가 통과했다.
- 모델 설정이 없는 상태에서 실제 Spring API의 Judge 결과 `not_judged`가 현재 분석의 5단계 목록에는 ‘모델 판정 미완료’로 표시됐다. 이력을 열면 Judge 상세와 API의 `review.judge`에는 같은 판정이 남아 있었지만, 5단계 목록에는 ‘미연동’으로 표시됐다. 저장 응답에는 실시간 상태 필드인 `judgeState`가 없다. 프론트에서 저장본의 Judge 단계는 `review.judge`를 기준으로 표시하는 방향을 확인한다.
