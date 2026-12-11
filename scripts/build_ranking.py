"""『가치투자의 비밀』(Christopher Browne) 기준 한국 주식 일일 랭킹 생성기.

데이터 (전부 무료 공식 API)
  - 시세: 공공데이터포털 '금융위원회_주식시세정보' (env DATA_GO_KR_KEY)
  - 재무·배당·임원 소유: 금융감독원 DART OpenAPI (env DART_API_KEY)

출력: docs/data/ranking.json, docs/data/history/YYYY-MM-DD.json
"""
from __future__ import annotations

import io
import json
import os
import statistics
import sys
import time
import zipfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field, asdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parent.parent
KST = timezone(timedelta(hours=9))
DART = "https://opendart.fss.or.kr/api"
FIN_CHUNK = 20  # DART 다중회사 조회는 한 번에 많이 보내면 오류 페이지를 돌려줌
PRICE_API = "https://apis.data.go.kr/1160100/GetStockSecuritiesInfoService_V2/getStockPriceInfo_V2"


# ---------------------------------------------------------------- helpers
def num(v) -> float | None:
    if v is None:
        return None
    s = str(v).replace(",", "").strip()
    if s in ("", "-", "N/A"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def pct_rank(values: dict[str, float], higher_is_better: bool) -> dict[str, float]:
    """0~1 percentile (1 = best)."""
    items = sorted(values.items(), key=lambda kv: kv[1], reverse=higher_is_better)
    n = len(items)
    if n == 1:
        return {items[0][0]: 1.0}
    return {k: 1 - i / (n - 1) for i, (k, _) in enumerate(items)}


def get_json(url: str, params: dict, retries: int = 5) -> dict:
    last = None
    for i in range(retries):
        # 공공데이터포털은 해외(GitHub 서버)에서 https 연결이 간헐적으로 끊겨 http로도 시도
        u = url.replace("https://", "http://") if (i % 2 == 1 and "data.go.kr" in url) else url
        try:
            r = requests.get(u, params=params, timeout=(20, 60))
            if r.status_code != 200 or not r.text.lstrip().startswith("{"):
                # 키는 출력하지 않고 응답 본문 앞부분만 보여 줌
                raise RuntimeError(f"HTTP {r.status_code}: {r.text[:3000]}")
            return r.json()
        except requests.RequestException as e:
            last = e
            print(f"  재시도 {i + 1}/{retries}: {type(e).__name__}")
            time.sleep(5 * (i + 1))
    raise last


# ---------------------------------------------------------------- data sources
class Sources:
    """실제 API 호출부. 테스트에서는 이 클래스를 가짜로 바꿔 끼웁니다."""

    def __init__(self, dart_key: str, price_key: str):
        self.dart_key = dart_key.strip()
        # 공공데이터포털 '인코딩' 키를 넣어도 동작하도록 한 번 디코딩
        self.price_key = unquote(price_key.strip())

    # 공공데이터포털 시세
    def prices(self, bas_dt: str) -> list[dict]:
        out, page = [], 1
        while True:
            d = get_json(PRICE_API, {"serviceKey": self.price_key, "resultType": "json",
                                     "numOfRows": 1000, "pageNo": page, "basDt": bas_dt})
            body = d.get("response", {}).get("body", {})
            items = body.get("items", {}) or {}
            rows = items.get("item", []) if isinstance(items, dict) else []
            if isinstance(rows, dict):
                rows = [rows]
            out += rows
            if not rows or len(out) >= int(body.get("totalCount", 0)):
                return out
            page += 1

    def price_history(self, isin: str, begin: str, end: str) -> list[dict]:
        d = get_json(PRICE_API, {"serviceKey": self.price_key, "resultType": "json", "numOfRows": 400,
                                 "pageNo": 1, "isinCd": isin, "beginBasDt": begin, "endBasDt": end})
        items = d.get("response", {}).get("body", {}).get("items", {}) or {}
        rows = items.get("item", []) if isinstance(items, dict) else []
        return [rows] if isinstance(rows, dict) else rows

    # DART
    def corp_codes(self) -> dict[str, str]:
        r = requests.get(f"{DART}/corpCode.xml", params={"crtfc_key": self.dart_key}, timeout=60)
        r.raise_for_status()
        with zipfile.ZipFile(io.BytesIO(r.content)) as z:
            root = ET.fromstring(z.read(z.namelist()[0]))
        m = {}
        for el in root.iter("list"):
            sc = (el.findtext("stock_code") or "").strip()
            if sc:
                m[sc] = el.findtext("corp_code").strip()
        return m

    def financials(self, corp_codes: list[str], year: int, reprt: str = "11011") -> list[dict]:
        """다중회사 주요계정. 오류 시 묶음을 반씩 줄여 재시도, 1건도 실패하면 건너뜀."""
        try:
            d = get_json(f"{DART}/fnlttMultiAcnt.json", {"crtfc_key": self.dart_key, "corp_code": ",".join(corp_codes),
                                                        "bsns_year": str(year), "reprt_code": reprt})
            return d.get("list", []) if d.get("status") == "000" else []
        except RuntimeError as e:
            if not getattr(self, "_fin_err_shown", False):
                import re
                txt = re.sub(r"<[^>]+>|\s+", " ", str(e))
                print(f"  DART 다중회사 조회 오류({len(corp_codes)}건): {txt[-400:]}")
                self._fin_err_shown = True
            if len(corp_codes) == 1:
                return []
            h = len(corp_codes) // 2
            return self.financials(corp_codes[:h], year, reprt) + self.financials(corp_codes[h:], year, reprt)

    def company(self, corp_code: str) -> dict:
        return get_json(f"{DART}/company.json", {"crtfc_key": self.dart_key, "corp_code": corp_code})

    def insider_reports(self, corp_code: str) -> list[dict]:
        d = get_json(f"{DART}/elestock.json", {"crtfc_key": self.dart_key, "corp_code": corp_code})
        return d.get("list", []) if d.get("status") == "000" else []

    def dividends(self, corp_code: str, year: int) -> list[dict]:
        d = get_json(f"{DART}/alotMatter.json", {"crtfc_key": self.dart_key, "corp_code": corp_code,
                                                 "bsns_year": str(year), "reprt_code": "11011"})
        return d.get("list", []) if d.get("status") == "000" else []


# ---------------------------------------------------------------- model
@dataclass
class Stock:
    code: str
    name: str
    market: str
    isin: str
    price: float
    shares: float
    market_cap: float
    corp_code: str = ""
    fin_year: int | None = None
    current_assets: float | None = None
    current_liabilities: float | None = None
    total_liabilities: float | None = None
    equity: float | None = None
    net_income: list[float | None] = field(default_factory=list)  # 연간 [당기, 전기, 전전기]
    ttm_net_income: float | None = None  # 최근 4개 분기 순이익 합계
    fin_basis: str = ""  # 재무 기준 시점 (예: 2026.09 3분기)
    per: float | None = None
    pbr: float | None = None
    debt_ratio: float | None = None
    current_ratio: float | None = None
    ncav: float | None = None
    industry: str = ""
    insider_net_shares: float = 0
    dividend_yield: float | None = None
    low_52w: float | None = None
    high_52w: float | None = None
    intrinsic_value: float | None = None
    margin_of_safety: float | None = None
    buy_zone: bool = False
    fail_reasons: list[str] = field(default_factory=list)
    scores: dict = field(default_factory=dict)
    total_score: float = 0


FIN_ACCOUNTS = {"유동자산": "current_assets", "유동부채": "current_liabilities",
                "부채총계": "total_liabilities", "자본총계": "equity"}


def apply_financials(stocks_by_corp: dict[str, Stock], rows: list[dict], year: int):
    # 연결(CFS) 우선, 없으면 별도(OFS)
    by_corp: dict[str, dict[str, list[dict]]] = {}
    for r in rows:
        by_corp.setdefault(r["corp_code"], {}).setdefault(r.get("fs_div", "OFS"), []).append(r)
    for cc, divs in by_corp.items():
        s = stocks_by_corp.get(cc)
        if not s or s.fin_year:
            continue
        lst = divs.get("CFS") or divs.get("OFS") or []
        for r in lst:
            nm = r.get("account_nm", "").replace(" ", "")
            if nm in FIN_ACCOUNTS and r.get("sj_div") == "BS":
                setattr(s, FIN_ACCOUNTS[nm], num(r.get("thstrm_amount")))
            if nm.startswith(NI_NAMES) and r.get("sj_div") in ("IS", "CIS") and not s.net_income:
                s.net_income = [num(r.get("thstrm_amount")), num(r.get("frmtrm_amount")), num(r.get("bfefrmtrm_amount"))]
        if s.equity is not None:
            s.fin_year = year
            s.fin_basis = f"{year}.12 사업보고서"


NI_NAMES = ("당기순이익", "분기순이익", "반기순이익")
QUARTER_LABEL = {"11013": ("03", "1분기"), "11012": ("06", "반기"), "11014": ("09", "3분기")}


def latest_quarter(today: date) -> tuple[int, str] | None:
    """가장 최근에 공시가 끝난 분기·반기 보고서 (분기 종료 후 45일 이내 제출)."""
    y, md = today.year, (today.month, today.day)
    if md >= (11, 20):
        return y, "11014"
    if md >= (8, 20):
        return y, "11012"
    if md >= (5, 20):
        return y, "11013"
    return None


def apply_quarter(stocks_by_corp: dict[str, Stock], rows: list[dict], year: int, reprt: str):
    """분기 재무상태표로 교체, 순이익은 TTM = 직전 연간 + 올해 누적 - 작년 같은 기간 누적."""
    by_corp: dict[str, dict[str, list[dict]]] = {}
    for r in rows:
        by_corp.setdefault(r["corp_code"], {}).setdefault(r.get("fs_div", "OFS"), []).append(r)
    mm, label = QUARTER_LABEL[reprt]
    for cc, divs in by_corp.items():
        s = stocks_by_corp.get(cc)
        if not s or s.fin_year != year - 1:
            continue  # 직전 연도 사업보고서가 있어야 TTM 계산 가능
        lst = divs.get("CFS") or divs.get("OFS") or []
        bs, cur, prev = {}, None, None
        for r in lst:
            nm = r.get("account_nm", "").replace(" ", "")
            if nm in FIN_ACCOUNTS and r.get("sj_div") == "BS":
                bs[FIN_ACCOUNTS[nm]] = num(r.get("thstrm_amount"))
            if nm.startswith(NI_NAMES) and r.get("sj_div") in ("IS", "CIS") and cur is None:
                cur = num(r.get("thstrm_add_amount")) if reprt != "11013" else None
                cur = cur if cur is not None else num(r.get("thstrm_amount"))
                prev = num(r.get("frmtrm_add_amount")) if reprt != "11013" else None
                prev = prev if prev is not None else num(r.get("frmtrm_amount"))
        if not bs.get("equity"):
            continue
        for k, v in bs.items():
            setattr(s, k, v)
        annual = s.net_income[0] if s.net_income else None
        if annual is not None and cur is not None and prev is not None:
            s.ttm_net_income = annual + cur - prev
        s.fin_basis = f"{year}.{mm} {label}"


def latest_annual_year(today: date) -> int:
    # 사업보고서는 결산 다음 해 3월 말까지 제출
    return today.year - 1 if today.month >= 4 else today.year - 2


def enrich(src: "Sources", cfg: dict, s: "Stock", today: date, bas_dt: str):
    """업종(금융 제외), 임원·주요주주 매매, 배당, 52주 고저."""
    cutoff = (today - timedelta(days=cfg["insider_lookback_days"])).strftime("%Y%m%d")
    begin = (today - timedelta(days=365)).strftime("%Y%m%d")
    comp = src.company(s.corp_code)
    s.industry = comp.get("induty_code", "") or ""
    if any(s.industry.startswith(p) for p in cfg["exclude_industry_prefixes"]):
        s.fail_reasons.append("금융업")
        return
    for r in src.insider_reports(s.corp_code):
        if (r.get("rcept_dt") or "").replace("-", "").replace(".", "") >= cutoff:
            s.insider_net_shares += num(r.get("sp_stock_lmp_irds_cnt")) or 0
    for r in src.dividends(s.corp_code, s.fin_year):
        if "현금배당수익률" in (r.get("se") or "") and (r.get("stock_knd") or "보통주") == "보통주":
            s.dividend_yield = num(r.get("thstrm"))
            break
    hist = src.price_history(s.isin, begin, bas_dt)
    if hist:
        highs = [num(h.get("hipr")) for h in hist if num(h.get("hipr"))]
        lows = [num(h.get("lopr")) for h in hist if num(h.get("lopr"))]
        s.high_52w = max(highs) if highs else None
        s.low_52w = min(lows) if lows else None
    time.sleep(0.05)


def value_stock(s: "Stock", median_per: float, cfg: dict):
    """내재가치 = (주당순자산 + 주당순이익 x 시장 중앙 PER) / 2. 매수구간 = 안전마진 1/3 이상."""
    bvps = s.equity / s.shares
    ni = s.ttm_net_income if s.ttm_net_income is not None else (s.net_income[0] if s.net_income and s.net_income[0] else 0)
    s.intrinsic_value = (bvps + max(ni, 0) / s.shares * median_per) / 2
    s.margin_of_safety = 1 - s.price / s.intrinsic_value if s.intrinsic_value > 0 else None
    s.buy_zone = bool(s.margin_of_safety is not None and s.margin_of_safety >= cfg["buy_margin_of_safety"])


def score(group: list["Stock"], w: dict):
    if not group:
        return
    big = 1e9
    r_pbr = pct_rank({s.code: s.pbr if s.pbr is not None else big for s in group}, False)
    r_per = pct_rank({s.code: s.per if s.per is not None else big for s in group}, False)
    r_debt = pct_rank({s.code: s.debt_ratio if s.debt_ratio is not None else big for s in group}, False)
    r_cur = pct_rank({s.code: s.current_ratio or 0 for s in group}, True)
    r_div = pct_rank({s.code: s.dividend_yield or 0 for s in group}, True)
    for s in group:
        pos = None
        if s.low_52w and s.high_52w and s.high_52w > s.low_52w:
            pos = min(max((s.price - s.low_52w) / (s.high_52w - s.low_52w), 0), 1)
        ins = 1.0 if s.insider_net_shares > 0 else (0.5 if s.insider_net_shares == 0 else 0.0)
        sc = {
            "low_pbr": w["low_pbr"] * r_pbr[s.code],
            "low_per": w["low_per"] * r_per[s.code],
            "financial_health": w["financial_health"] * (r_debt[s.code] + r_cur[s.code]) / 2,
            "insider_buying": w["insider_buying"] * ins,
            "dividend_yield": w["dividend_yield"] * r_div[s.code],
            "near_52w_low": w["near_52w_low"] * (1 - pos if pos is not None else 0.5),
        }
        s.scores = {k: round(v, 1) for k, v in sc.items()}
        s.total_score = round(sum(sc.values()), 1)
    group.sort(key=lambda s: s.total_score, reverse=True)


# ---------------------------------------------------------------- pipeline
def build(src: Sources, cfg: dict, today: date) -> dict:
    prof = cfg["profiles"][cfg["profile"]]

    # 1) 최근 영업일 시세
    rows, bas_dt = [], None
    for back in range(0, 10):
        d = (today - timedelta(days=back)).strftime("%Y%m%d")
        rows = src.prices(d)
        if rows:
            bas_dt = d
            break
    if not rows:
        raise SystemExit("시세 데이터를 찾지 못했습니다 (최근 10일).")
    sys.stdout.reconfigure(line_buffering=True)
    print(f"시세 기준일 {bas_dt}: {len(rows)}종목")

    stocks: dict[str, Stock] = {}
    for r in rows:
        code = str(r.get("srtnCd", "")).lstrip("A")
        mkt = r.get("mrktCtg") or r.get("mrktCls")
        if mkt not in ("KOSPI", "KOSDAQ") or not code:
            continue
        price, shares, cap = num(r.get("clpr")), num(r.get("lstgStCnt")), num(r.get("mrktTotAmt"))
        if not price or not shares or not cap:
            continue
        stocks[code] = Stock(code, r.get("itmsNm", ""), mkt, r.get("isinCd", ""), price, shares, cap)

    # 2) 1차 제외: 우선주·스팩·리츠·소형주
    for s in stocks.values():
        if not s.code.endswith("0"):
            s.fail_reasons.append("우선주")
        if any(k in s.name for k in cfg["exclude_name_keywords"]):
            s.fail_reasons.append("스팩/리츠")
        if s.market_cap < prof["min_market_cap_krw"]:
            s.fail_reasons.append("시가총액 미달")

    # 3) DART 재무
    cache_dir = ROOT / "cache"
    cache_dir.mkdir(exist_ok=True)
    cc_file = cache_dir / "corp_codes.json"
    cc = json.loads(cc_file.read_text(encoding="utf-8")) if cc_file.exists() else {}
    if not cc or cc.get("fetched", "") < (today - timedelta(days=7)).isoformat():
        print("DART 고유번호 목록 다운로드 중")
        cc = {"fetched": today.isoformat(), "map": src.corp_codes()}
        cc_file.write_text(json.dumps(cc, ensure_ascii=False), encoding="utf-8")
    cmap = cc["map"]
    print(f"DART 고유번호 {len(cmap)}건")
    for s in stocks.values():
        s.corp_code = cmap.get(s.code, "")
    alive = [s for s in stocks.values() if not s.fail_reasons and s.corp_code]
    by_corp = {s.corp_code: s for s in alive}
    year = latest_annual_year(today)
    # 연간 재무는 1년에 한 번 바뀌므로 캐시. 데이터 없던 회사는 7일마다 다시 조회
    stale = (today - timedelta(days=7)).isoformat()
    for y in (year, year - 1):
        f = cache_dir / f"financials_{y}.json"
        fin = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
        pending = [c for c, s in by_corp.items() if not s.fin_year]
        need = [c for c in pending if c not in fin or (not fin[c]["rows"] and fin[c]["fetched"] < stale)]
        print(f"{y}년 재무: 대상 {len(pending)}개사, 새로 조회 {len(need)}개사")
        for i in range(0, len(need), FIN_CHUNK):
            chunk = need[i:i + FIN_CHUNK]
            rows = src.financials(chunk, y)
            for c in chunk:
                fin[c] = {"fetched": today.isoformat(), "rows": [r for r in rows if r.get("corp_code") == c]}
            if i % (FIN_CHUNK * 10) == 0:
                print(f"  {i}/{len(need)}")
                f.write_text(json.dumps(fin, ensure_ascii=False), encoding="utf-8")
            time.sleep(0.2)
        f.write_text(json.dumps(fin, ensure_ascii=False), encoding="utf-8")
        apply_financials(by_corp, [r for c in pending if c in fin for r in fin[c]["rows"]], y)

    # 3-2) 최신 분기 보고서 (재무상태표·TTM 순이익)
    q = latest_quarter(today)
    if q and q[0] == year + 1:
        qy, qr = q
        f = cache_dir / f"financials_{qy}_{qr}.json"
        fin = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
        pending = [c for c, s in by_corp.items() if s.fin_year == year]
        need = [c for c in pending if c not in fin or (not fin[c]["rows"] and fin[c]["fetched"] < stale)]
        print(f"{qy}년 {QUARTER_LABEL[qr][1]} 재무: 대상 {len(pending)}개사, 새로 조회 {len(need)}개사")
        for i in range(0, len(need), FIN_CHUNK):
            chunk = need[i:i + FIN_CHUNK]
            rows = src.financials(chunk, qy, qr)
            for c in chunk:
                fin[c] = {"fetched": today.isoformat(), "rows": [r for r in rows if r.get("corp_code") == c]}
            if i % (FIN_CHUNK * 10) == 0:
                print(f"  {i}/{len(need)}")
                f.write_text(json.dumps(fin, ensure_ascii=False), encoding="utf-8")
            time.sleep(0.2)
        f.write_text(json.dumps(fin, ensure_ascii=False), encoding="utf-8")
        apply_quarter(by_corp, [r for c in pending if c in fin for r in fin[c]["rows"]], qy, qr)
        print(f"  분기 자료 반영: {sum(1 for s in by_corp.values() if s.ttm_net_income is not None)}개사")

    # 4) 지표 계산
    for s in alive:
        if not s.fin_year or not s.equity or s.equity <= 0:
            s.fail_reasons.append("재무 데이터 없음/자본잠식")
            continue
        ni = s.ttm_net_income if s.ttm_net_income is not None else (s.net_income[0] if s.net_income else None)
        s.pbr = s.market_cap / s.equity
        s.per = s.market_cap / ni if ni and ni > 0 else None
        if s.total_liabilities is not None:
            s.debt_ratio = s.total_liabilities / s.equity * 100
        if s.current_assets and s.current_liabilities:
            s.current_ratio = s.current_assets / s.current_liabilities * 100
        if s.current_assets is not None and s.total_liabilities is not None:
            s.ncav = s.current_assets - s.total_liabilities

    pers = [s.per for s in alive if s.per and 0 < s.per < 200]
    median_per = statistics.median(pers) if pers else 15.0
    per_cap = median_per * prof["max_per_vs_market_median"]

    # 5) 책 기준 필터
    for s in alive:
        if s.fail_reasons:
            continue
        f = s.fail_reasons
        yrs = prof["min_profit_years"]
        if len(s.net_income) < yrs or any(v is None or v <= 0 for v in s.net_income[:yrs]):
            f.append(f"최근 {yrs}년 연속 흑자 아님")
        if s.pbr is None or s.pbr > prof["max_pbr"]:
            f.append(f"PBR {prof['max_pbr']} 초과")
        if s.per is None or s.per > per_cap:
            f.append(f"PER {per_cap:.1f} 초과")
        if s.debt_ratio is None or s.debt_ratio > prof["max_debt_ratio_pct"]:
            f.append(f"부채비율 {prof['max_debt_ratio_pct']}% 초과")
        if s.current_ratio is None or s.current_ratio < prof["min_current_ratio_pct"]:
            f.append(f"유동비율 {prof['min_current_ratio_pct']}% 미만")
        if prof.get("require_price_below_two_thirds_ncav") and (s.ncav is None or s.market_cap > s.ncav * 2 / 3):
            f.append("순유동자산 2/3 초과")

    cands = [s for s in alive if not s.fail_reasons]
    # 관찰 목록: 책 기준 중 1개만 미달 (PBR 낮은 순 상위)
    near = [s for s in alive if len(s.fail_reasons) == 1 and "재무" not in s.fail_reasons[0]]
    near = sorted(near, key=lambda s: s.pbr or 99)[: cfg.get("watch_n", 20)]
    print(f"필터 통과 후보: {len(cands)}종목, 관찰 목록: {len(near)}종목")

    print("후보 상세 조회(업종·임원 매매·배당·52주 고저)")
    for s in cands:
        enrich(src, cfg, s, today, bas_dt)
    cands = [s for s in cands if not s.fail_reasons]
    for s in near:
        enrich(src, cfg, s, today, bas_dt)
    near = [s for s in near if not any(r == "금융업" for r in s.fail_reasons)]
    for group in (cands, near):
        for s in group:
            value_stock(s, median_per, cfg)
        score(group, cfg["weights"])

    fail_count: dict[str, int] = {}
    for s in stocks.values():
        for reason in s.fail_reasons[:1]:
            key = reason.split(" ")[0] if reason.startswith(("PBR", "PER")) else reason
            fail_count[key] = fail_count.get(key, 0) + 1

    def view(s: Stock, rank: int) -> dict:
        d = asdict(s)
        for k in ("corp_code", "isin", "industry"):
            d.pop(k)
        d["rank"] = rank
        return d

    return {
        "generated_at": datetime.now(KST).isoformat(timespec="minutes"),
        "price_date": bas_dt,
        "financial_year": year,
        "quarter_basis": (f"{q[0]}.{QUARTER_LABEL[q[1]][0]} {QUARTER_LABEL[q[1]][1]}" if q and q[0] == year + 1 else None),
        "profile": cfg["profile"],
        "criteria": prof | {"per_cap": round(per_cap, 2), "market_median_per": round(median_per, 2)},
        "weights": cfg["weights"],
        "universe": len(stocks),
        "passed": len(cands),
        "excluded_by_first_reason": dict(sorted(fail_count.items(), key=lambda kv: -kv[1])),
        "ranking": [view(s, i + 1) for i, s in enumerate(cands[: cfg["top_n"]])],
        "watchlist": [view(s, i + 1) for i, s in enumerate(near)],
    }


def main():
    dart_key, price_key = os.environ.get("DART_API_KEY"), os.environ.get("DATA_GO_KR_KEY")
    if not dart_key or not price_key:
        sys.exit("DART_API_KEY, DATA_GO_KR_KEY 환경변수가 필요합니다.")
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    today = datetime.now(KST).date()
    out = build(Sources(dart_key, price_key), cfg, today)
    data_dir = ROOT / "docs" / "data"
    (data_dir / "history").mkdir(parents=True, exist_ok=True)
    text = json.dumps(out, ensure_ascii=False, indent=1)
    (data_dir / "ranking.json").write_text(text, encoding="utf-8")
    (data_dir / "history" / f"{out['price_date']}.json").write_text(text, encoding="utf-8")
    print(f"완료: 후보 {out['passed']}종목, 상위 {len(out['ranking'])}개 저장")


if __name__ == "__main__":
    main()
