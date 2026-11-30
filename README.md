# Best_Seller — AQuA Hybrid Trading Agent

모의투자 API를 사용하는 LLM + 정량분석 하이브리드 자동매매 프로젝트입니다.
종목별 뉴스를 수집하고 경제사건을 분석해 매매 판단의 보조지표로 사용합니다.

## 모의투자 전략

기본 감시 대상은 국내 주식 40종목입니다. 일봉으로 추세와 모멘텀을 확인하고, 조건이 맞을 때 가용 현금이나 보유 수량에 맞춰 주문 수량을 계산합니다.

| 판단 | 가격 지표 기준 |
| --- | --- |
| 매수 후보 | 종가 > EMA20 > EMA50, 최근 20거래일 수익률이 양수, RSI14가 50~70 |
| 매도 후보 | 종가 < EMA20, 최근 20거래일 수익률이 음수, RSI14가 50 미만 |
| 보류 | 가격 조건이 맞지 않거나 데이터가 부족한 경우 |

매수 목표액은 현금 유보분을 뺀 총자산을 감시종목 수로 나눠 계산하며, 종목 비중 한도도 적용합니다. 목표액에서 기존 보유액을 뺀 뒤 가용 현금과 주문 한도에 맞춰 수량을 계산합니다. 매도 수량에는 매도 가능한 보유 수량과 주문 한도를 적용합니다. 지표 설명은 [Fidelity EMA](https://www.fidelity.com/learning-center/trading-investing/technical-analysis/technical-indicator-guide/ema)와 [Charles Schwab 기술 지표](https://www.schwab.com/learn/story/choosing-technical-indicators-to-analyze-stocks)를 참고했습니다.

2026년 11월 13일 5팀 계정에서 자동으로 제출한 셀트리온 9주 매수 주문의 전량 체결을 확인했습니다. 이 주문은 감시종목 20개 설정에서 실행했으며, 확장한 40종목은 조회 전용으로 분석을 확인했습니다.

**안전 기본값:** `DRY_RUN=true`, `ENABLE_TRADING=false`입니다. 주문 API를 호출하지 않는 상태로 시작합니다. 이 프로젝트는 제공된 모의투자 API 전용이며 실계좌 주문 기능은 없습니다.

## 설치
```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
```
`.env`에 본인 팀 코드를 입력하세요. 뉴스 조회에는 `GNEWS_API_KEY`가 필요하며 `OPENAI_API_KEY`는 선택입니다.
실제 키가 들어 있는 `.env`와 실행 중 생성되는 `data/`는 커밋하지 않습니다.

## 실행

GitHub Actions의 장중 실행 작업은 시작 단계에서 후속 작업 하나를 미리 대기시킵니다. 실행 중인 작업이 정상 종료·실패·취소되면 대기 중인 작업이 시작해 클라우드 대기를 이어갑니다. 연속 실행 작업의 대기열과 실제 주문 작업의 실행 잠금은 별도로 유지합니다. 평일 한국 시간 09:00~15:00에는 15분마다 40종목을 확인하고, 야간·주말에는 다음 평일 09:00까지 대기합니다. 장 마감 후에도 작업 인계를 이어가므로 다음 날 기동을 GitHub 예약에만 의존하지 않습니다. 회차 사이의 조회 실패는 60초 뒤 재시도하며, 작업 인계 통신은 최대 4회 시도합니다.

작업은 GitHub 실행 시간 한도 전에 인계하며 동일 팀의 주문 작업은 한 번에 하나만 실행합니다. 최근 15분 안에 완료한 회차는 저장된 시각으로 확인해 중복 실행을 건너뜁니다. 주문 결과가 불확실하면 주문을 보류하고 서버 내역을 대조하며, 40종목 조사는 계속합니다. 평일 05:17·08:17 및 09:07~14:52의 15분 간격 예약은 추가 기동 경로로 유지합니다. GitHub 예약의 정확한 실행 시각과 서비스 장애 시 가용성은 보장되지 않습니다.

Actions 로그의 `waiting_for_open`과 `next_open_at`, `cycle_started`, `cycle_completed`, `cycle_retry`, `handoff_requested`로 진행 상태를 확인할 수 있습니다. 최초 기동이나 중단 후 재개는 수동 실행에서 `trade=true`, `session=true`를 함께 선택합니다. `session_minutes`는 한 작업의 길이(11~330분)이며 인계받은 작업은 기본 330분을 사용합니다. 이 값은 장중 15분 확인 간격을 바꾸지 않습니다. `trade=true`만 선택하면 한 회차만 실행합니다. 자동 실행을 멈추려면 먼저 `AQuA simulation` 워크플로를 비활성화하고 진행·대기 중인 `trade` 작업을 취소합니다.


`AQuA automatic recovery`는 종료 이벤트를 수신했을 때 후속 실행이 없으면 다시 기동하는 보조 경로입니다. 자동 생성된 작업의 종료 이벤트가 누락되더라도 이미 대기 중인 후속 작업이 이어받습니다. 주문 직전과 응답 직후의 상태는 암호화한 체크포인트에 저장합니다. 중단 뒤에는 서버의 전체 주문 내역을 대조해 유일하게 일치하는 체결·취소 주문을 확인한 후 재개합니다. 미확정·중복 후보가 있는 주문은 다시 전송하지 않고 내역을 재조회합니다. 이전 버전에서 중단되어 주문 직전 기록이 없는 상태는 자동 판정할 수 없습니다.

야간 대기 시작 시각과 다음 개장 시각을 체크포인트에 보존합니다. 날짜를 넘겨 다음 장에서 모든 종목을 오류 없이 처리하면 상태 브랜치에 `AQuA overnight resume verified YYYY-MM-DD: 40 symbols` 기록을 남깁니다. 이 기록은 실제 클라우드 실행에서 생성되며, 시간 진행 단위 테스트의 결과와 구분합니다.

예약 실행에는 저장소의 `AQUA_TEAM_CODE`, `AQUA_GNEWS_API_KEY`, `AQUA_DART_API_KEY`, `AQUA_STATE_KEY`, `AQUA_GEMINI_API_KEY` 비밀 설정을 사용합니다. 기본 Gemini 경로는 일반 Developer API이며 유료 Google 검색 도구를 호출하지 않습니다. 클라우드에서는 15분 회차마다 40종목의 공개 Google News RSS 제목·발행 시각·매체와 DART 공시·재무자료를 조사합니다. 매수 후보 및 보유 종목은 실제 가격 신호·뉴스·재무자료·당일 공시·과거 공시 뒤 주가 변화를 함께 검토합니다. 매수는 출처가 연결된 Gemini의 확인 의견이 있어야 진행하며, 오류·출처 부족·판단 보류는 매수 승인이 아닙니다.

긍정 뉴스는 이미 발생한 가격 기준 매도를 취소하지 않습니다. 보유 종목의 새 경제사건에 따른 매도는 당일 또는 전일 사건, 같은 근거 문장에 연결된 서로 다른 출처 그룹 두 개 이상, 확정된 부정 사건의 규칙 추출을 모두 충족해야 합니다. 이 조건도 사실의 독립 검증이나 수익 보장을 뜻하지 않습니다. 주문 직전에는 시세와 수량을 다시 확인합니다.

GNews·정기 재무자료의 평일 08:47·12:03 수집은 유지하며, 주문 회차에서는 별도로 공시 유형 제한 없이 당일 DART 전체 목록을 조회해 40종목에 귀속시킵니다. 뉴스 자료와 의견, 사용량은 주문 기록과 함께 암호화 체크포인트에 보존합니다. API 오류는 상태와 원인을 기록하며 다른 공급원으로 몰래 대체하지 않습니다.

추가 매수 제한 비교에서는 목표 비중 대비 부족분 5%·10%·20% 제한을 시험했지만, 비용 후 수익과 최대 낙폭을 함께 개선한 후보가 없어 기본값을 0으로 유지했습니다. 2023-01-05~2026-11-19의 현재 40종목 일봉을 사용한 전체 기간 비용 후 수익은 기존 전략 +33.06%, 단순 보유 +101.15%였고 최대 낙폭은 각각 14.06%, 40.75%였습니다. 이 결과는 현재 전략이 단순 보유보다 높은 수익을 냈다는 근거가 아닙니다. 과거 시점의 뉴스·Gemini 판단을 확보하지 못했으므로 새 판단 경로의 수익 개선은 검증되지 않았습니다. 자세한 비교·근거·제약은 [검색 기반 판단 안내](docs/GROUNDED_DECISIONS.md)를 참고하세요.

수수료 비교는 실습 서버의 40종목 일봉에서 2026-08-14~11-12의 60거래일을 사용했습니다. 전일까지의 데이터로 신호를 계산하고 다음 거래일 시가에 체결되는 것으로 가정했습니다. 매수·매도 각각 0.015% 수수료와 매도세 0.20%를 원 단위로 절사해 적용했습니다.

| 가격 규칙 | 비용 전 | 비용 후 | 모의 주문 수 |
| --- | ---: | ---: | ---: |
| EMA만 사용 | -2.84% | -2.87% | 137 |
| 기존 EMA·RSI·모멘텀 | -2.63% | -2.80% | 87 |

두 규칙은 동일한 초기 자금 5,000만 원과 포지션 한도를 사용했습니다. 평가 종료 시점의 잔고는 종가로 평가했습니다. 호가·슬리피지·장중 체결과 과거 시점의 뉴스·공시 효과는 이 비교에서 확인하기 어렵습니다. 동일한 형식의 일봉 JSON은 `python -m app.fee_comparison candles.json`으로 비교할 수 있습니다.

로컬에서 실행하려면 아래 명령을 사용합니다.
```bash
python -m app.main --once --scan-only
python -m app.main --once
python -m app.main
```

`--once --scan-only`는 조회와 분석을 한 번 실행합니다. 주문을 활성화한 상태에서는 `--once`로 한 사이클, 옵션 없이 반복 실행합니다. 반복 실행은 사이클 완료 후 기본 15분 간격이며, 종료할 때는 `Ctrl+C`를 누릅니다.

뉴스 수집과 로컬 API 사용 현황은 별도로 확인할 수 있습니다. 아래 명령은 주문하지 않습니다.
```bash
python -m app.news_cli --provider gnews --symbol 005930 --output data/news.json
python -m app.news_cli --api-status
python -m app.dart_cli --symbol 005930 --output data/dart.json
python -m app.company_cli --symbol 035420 --output data/company_035420.json
```

외부 API 호출 없이 합성 자료로 판단 규칙과 분류 결과를 확인할 수 있습니다.
```bash
python -m app.strategy_demo
python -m app.news_evaluation --output data/evaluation.json
python -m app.event_evaluation evaluate --dataset examples/event_diagnostics.json --split development --output data/event_evaluation.json
python -m app.policy_comparison --dataset examples/policy_comparison.json --output data/policy_comparison.json
python -m app.company_cli --fixture examples/company_event_history.json --output data/company_history_demo.json
python -m pytest -q
```

## 구성
- API 인증, 종목 검색, 시세/캔들/호가/포트폴리오/주문 내역/리더보드 조회
- 선택적 OpenAI LLM 보조 판단. 사용 가능하고 신뢰도 조건을 충족하면 정량 80% + LLM 20%, 그 외에는 정량 점수를 기준으로 사용
- GNews 영문 뉴스 수집과 종목 관련성·중복·발행/수집 시각·공급 지연 검사
- 이익·매출·계약·주주환원·운영 위험의 규칙 기반 분석과 매출 변화율 추출
- 출처 조건과 시간 감쇠를 적용한 뉴스 보조점수. 조정 한도는 기본 ±0.15이며 수익률 예측값이 아님
- 종목 비중, 주문 금액, 가용 현금·수량, 장 운영시간, 쿨다운 등 사전 위험검사
- 직접 만든 규칙 기반 에이전트(`app/loss_guard.py`, LLM 미사용): 당일 첫 관측 총자산 대비 손실 한도 도달 시 그날 신규 매수 중단, 평균 매입가 대비 손절선 이하 보유 종목은 매도로 전환, 당일 손절 종목 재매수 보류, 상승 추세 안의 눌림목(EMA50~EMA20, RSI14 40~55) 매수
- 에이전트가 판단을 바꾼 거래에는 `loss_guard:STOP_LOSS`·`loss_guard:PULLBACK_BUY` 같은 태그를 주문 기록(`orders.tag`)과 판단 기록(`agent_tag`)에 남김. `python -m app.loss_guard`로 당일 상태와 태그가 붙은 주문 조회
- SQLite 의사결정/주문/뉴스 기록, 영속 캐시, 로컬 호출 예산과 오류 후 호출 중지
- 기사 제거 전후의 판단 비교, 분류 평가와 오답 확인 도구
- DART 공시·연결재무제표 수집, 매출·영업이익·영업이익률 비교, 비교 조건이 명확한 매출 기사의 수치 대조
- 경제사건의 기업·근거 위치·기간 표현, 매출·영업이익 변화율, 보도·전망·부인·철회·불확실성 구분
- 실제 뉴스의 독립 정답 검토 목록, 사건·수치 평가, 동일 입력의 가격/뉴스/DART 판단 비교 기록
- 사건 주체·협력사·거래 상대방의 보수적 구분, 명시적 회계기간의 정정·부인·재보도 이력
- 공시 원문 사업·위험·재무 문단 수집, 유동비율·부채/자본·누적 영업현금흐름 확인, 비교 가능한 긍정 실적 뉴스의 제한적 감쇠

## 설정
- `GEMINI_BACKEND=developer` 일반 Gemini API. 유료 검색 도구는 차단하며 현재 키의 무료 한도 안에서 사용합니다.
- `GEMINI_DAILY_BUDGET=100`, `GEMINI_REVIEWS_PER_CYCLE=8`, `GEMINI_MIN_INTERVAL_SECONDS=12` 로컬 호출 예산·회차 한도·간격입니다. 실제 무료 한도는 계정에 따라 더 작을 수 있으며 초과 시 매수 확인을 보류합니다.
- `API_BASE_URL=http://136.119.248.78`
- `DRY_RUN=true` 주문 API 호출 없음
- `ENABLE_TRADING=false` 주문 비활성화
- `MAX_POSITION_PCT=0.15` 종목별 최대 비중
- `MAX_ORDER_VALUE_KRW=2000000` 단일 주문 최대 금액
- `CASH_RESERVE_PCT=0.10` 현금 최소 보유 비율
- `DAILY_LOSS_LIMIT_PCT=0.03` 일일 손실 한도, `STOP_LOSS_PCT=0.08` 종목 손절선. 0이면 해당 규칙을 끕니다.
- `PULLBACK_BUY_ENABLED=true` 에이전트 눌림목 매수, `AGENT_TAG=loss_guard` 태그 접두어
- 일일 손실 제한의 기준 자산은 장 시작가가 아니라 그날 첫 사이클에서 관측한 총자산입니다. 에이전트의 매수·손절 매도도 주문 한도·쿨다운·결과 미확정 주문 차단을 그대로 따릅니다. 눌림목 매수 규칙은 수익률을 검증하지 않은 실험적 규칙입니다. 태그는 로컬 기록이며 거래 API에는 태그 필드가 없어 서버 주문에는 남지 않습니다.
- `WATCHLIST` 기본값은 `.env.example`의 국내 주식 40종목입니다.
- `NEWS_ENABLED=true`, `NEWS_PROVIDERS=gnews` 뉴스 분석 활성화
- `NEWS_USE_IN_LLM=false` 뉴스의 LLM 직접 입력 비활성화
- `GNEWS_DAILY_BUDGET=80` 로컬 일일 호출 예산
- `GNEWS_CACHE_SECONDS=3600` 뉴스 캐시 유지 시간
- `DART_ENABLED=true`, `DART_API_KEY=` 선택적 DART 연동. 키가 없으면 기존 뉴스 판단을 유지
- `DART_DAILY_BUDGET=500`, `DART_CACHE_SECONDS=3600` 로컬 호출 예산과 캐시 유지 시간
- `RESEARCH_COMPARISON_ENABLED=true` 실제 판단과 별도로 LLM을 제외한 세 가지 연구용 판단 및 입력 기록
- `EVENT_HISTORY_ENABLED=true`, `DART_DOCUMENT_ENABLED=true` 사건 이력과 공시 원문 수집
- `FUNDAMENTAL_GUARD_ENABLED=true` 같은 기간의 매출 증가·이익 감소 또는 영업손실에 따른 긍정 실적 뉴스 감쇠. 실험적 규칙이며 수익률 검증값은 아님

## 주의 및 한계
- 거래 API 기준 시간은 09:00~15:00, 시간당 주문 30회, 동일 종목 30분 쿨다운, 분당 호출 100회입니다. 클라이언트는 한 프로세스에서 분당 60회로 제한합니다.
- 왕복 수수료/세금은 약 0.23%이며 시장가 주문은 일부 체결 후 잔량이 취소될 수 있습니다.
- 거래 API에는 뉴스 검색 경로가 없습니다. GNews 무료 플랜의 12시간 지연을 표시하고 감쇠하며, 당일 조사는 Gemini Google 검색과 DART로 별도 수행합니다.
- 네이버 API HUB 통신 어댑터는 포함하지만 현행 이용 조건에 따라 자동 수집·분석·저장 경로에서는 제외합니다.
- 뉴스 분석은 학습된 금융 감성 모델이 아닌 규칙 기반 도구입니다. 합성 자료의 평가 결과를 실제 뉴스 정확도나 수익률로 해석하지 않습니다.
- DART는 실시간 뉴스 대체재가 아닙니다. 현재 관측한 공시를 사용하며 과거 시점의 공시 상태를 복원하지 않습니다. 연결 기준·연도·분기·전년 동기 비교가 명확한 매출 기사만 대조하고, 불일치 기사는 뉴스 점수와 LLM 입력에서 제외합니다. 일치하더라도 별도 매수 점수를 더하지 않습니다.
- 로컬 뉴스 호출 예산은 같은 API 키와 같은 SQLite 파일을 공유하는 실행에만 적용됩니다. 다른 컴퓨터나 외부 프로그램의 호출은 포함하지 않습니다.
- 일일 손실 제한은 당일 첫 관측 총자산을 기준으로 작동합니다. 응답이 불명확한 주문은 새 주문을 차단하고 서버 이력과 대사하며, 손절 주문 복구 시에도 주문 태그와 접수일의 재매수 금지를 보존합니다. 호가별 예상 체결비용 계산은 아직 구현하지 않았습니다.
- 모의투자 환경에서 `--scan-only`와 DRY_RUN으로 검증한 뒤에만 `DRY_RUN=false`, `ENABLE_TRADING=true`로 변경하세요.

뉴스 모듈의 상세 설정과 평가는 [기능 안내](docs/NEWS_GUIDE_V5.md), 점수 계산은 [판단 규칙](docs/NEWS_DECISION_V4.md), API 경로는 [API 매핑](docs/API_MAPPING.md)을 참고하세요.
DART 인증키 설정과 대조 조건은 [공시·재무정보 안내](docs/DART_GUIDE.md)를 참고하세요.
경제사건 추출, 실제 뉴스 정답 검토 및 기능별 비교는 [분석·평가 안내](docs/EVENT_RESEARCH.md)를 참고하세요.
기업 귀속·공시 원문·재무 해석·사건 이력은 [기업 분석 안내](docs/COMPANY_RESEARCH.md)를 참고하세요.

## 저장 공간 관리

실습 발표에 필요한 누적 활동은 암호화 DB 안의 `activity_log`에 별도로 압축 보존합니다. 최근 120건의 조회용 테이블이나 Gemini 캐시가 정리되어도 활동 이력은 유지됩니다. 자료→판단→주문 흐름, 모델 호출·토큰·오류의 보관 범위와 청구 금액 관련 한계는 [활동 기록 안내](docs/ACTIVITY_RECORDS.md)를 참고하세요.

`aqua-team-5-state`에는 현재 암호화 상태 파일 두 개만 유지합니다. `AQuA state maintenance`가 매일 한국 시간 01:31에 상태 전용 브랜치의 누적 이력을 정리합니다. 최신 파일의 바이트와 해시는 유지하며, 그 사이 자동매매가 상태를 저장하면 원자적 비교 후 갱신으로 충돌을 감지하고 최신 상태에서 재시도합니다. 개발 코드와 기여 기록이 있는 `main`의 이력은 변경하지 않습니다. GitHub의 실제 저장 용량 표시는 서버의 정리 작업 이후 반영될 수 있습니다.
