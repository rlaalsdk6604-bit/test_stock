# 가치투자 랭킹 (『가치투자의 비밀』 기준)

크리스토퍼 브라운 『가치투자의 비밀』(The Little Book of Value Investing)의 종목 선정 기준으로 코스피·코스닥 종목을 매 영업일 걸러 내고 점수 순으로 보여 주는 웹 대시보드입니다.

## 구조
- `scripts/build_ranking.py`: 시세(공공데이터포털)와 재무·배당·임원 소유(DART)를 받아 `docs/data/ranking.json` 생성
- `docs/index.html`: GitHub Pages로 서비스되는 대시보드 (폰·PC)
- `.github/workflows/daily.yml`: 평일 16:00 KST 자동 실행
- `config.json`: 기준값과 가중치. `profile`을 `strict`(책 원문) 또는 `proposal`(한국 시장 보정)로 전환

## 설정 (1회)
1. API 키 발급 (무료)
   - DART: https://opendart.fss.or.kr → 인증키 신청
   - 공공데이터포털: https://www.data.go.kr → '금융위원회_주식시세정보' 활용신청 → 일반 인증키(Decoding)
2. 저장소 Settings → Secrets and variables → Actions → New repository secret
   - `DART_API_KEY`, `DATA_GO_KR_KEY`
3. Settings → Pages → Source: Deploy from a branch, `main` / `/docs`
4. Actions → daily-ranking → Run workflow 로 첫 실행

## 책 기준 (strict)
- PBR 1.0 이하, PER 시장 중앙값의 2/3 이하
- 부채비율 100% 이하, 유동비율 200% 이상
- 최근 3년 연속 흑자
- 시가총액 ≤ 순유동자산(유동자산 - 총부채)의 2/3
- 매수: 주가 ≤ 내재가치의 2/3, 매도: 내재가치 도달
- 점수: 저PBR 25, 저PER 25, 재무건전성 20, 임원·주요주주 매수 10, 배당 10, 52주 저점 근접 10

## 한계
- 재무는 연간 사업보고서 기준(분기 실적 미반영), 당기순이익은 지배주주 귀속이 아닌 연결 전체 기준
- 관리종목·거래정지 여부는 아직 걸러 내지 않음
- 내재가치는 단순 추정식이며 책의 정성 기준(노조, 연금 부담, 경쟁 등)은 반영하지 않음

투자 판단의 참고 자료이며 매수·매도 권유가 아닙니다.
