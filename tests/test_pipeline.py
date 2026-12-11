"""가짜 API 응답으로 파이프라인 전체를 돌려보는 테스트 (네트워크 불필요)."""
import json
import random
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import build_ranking as br  # noqa: E402
from build_ranking import num  # noqa: E402

random.seed(7)


def fmt(v):
    return f"{int(v):,}"


class FakeSources:
    def __init__(self, n=300):
        self.rows, self.fin, self.cmap = [], {}, {}
        for i in range(n):
            code = f"{100000 + i * 10:06d}"
            if i % 50 == 0:
                code = code[:-1] + "5"  # 우선주
            shares = random.randint(5, 100) * 1_000_000
            equity = random.uniform(1e11, 3e12)
            ca = random.uniform(0.3, 1.2) * equity
            cl = ca / random.uniform(0.8, 4.0)
            tl = cl + random.uniform(0, 0.8) * equity
            ni = [random.uniform(-0.05, 0.2) * equity for _ in range(3)]
            pbr = random.uniform(0.2, 3.0)
            cap = equity * pbr
            price = cap / shares
            self.rows.append({"srtnCd": code, "isinCd": f"KR7{code}003", "itmsNm": f"테스트{i}",
                              "mrktCtg": "KOSPI" if i % 2 else "KOSDAQ", "clpr": str(round(price)),
                              "lstgStCnt": str(shares), "mrktTotAmt": str(round(cap))})
            cc = f"{i:08d}"
            self.cmap[code] = cc
            self.fin[cc] = [
                {"corp_code": cc, "fs_div": "CFS", "sj_div": "BS", "account_nm": "유동자산", "thstrm_amount": fmt(ca)},
                {"corp_code": cc, "fs_div": "CFS", "sj_div": "BS", "account_nm": "유동부채", "thstrm_amount": fmt(cl)},
                {"corp_code": cc, "fs_div": "CFS", "sj_div": "BS", "account_nm": "부채총계", "thstrm_amount": fmt(tl)},
                {"corp_code": cc, "fs_div": "CFS", "sj_div": "BS", "account_nm": "자본총계", "thstrm_amount": fmt(equity)},
                {"corp_code": cc, "fs_div": "CFS", "sj_div": "IS", "account_nm": "당기순이익",
                 "thstrm_amount": fmt(ni[0]), "frmtrm_amount": fmt(ni[1]), "bfefrmtrm_amount": fmt(ni[2])},
            ]
        self.price_by_isin = {r["isinCd"]: float(r["clpr"]) for r in self.rows}

    def prices(self, d):
        return self.rows if d == "20261210" else []

    def price_history(self, isin, b, e):
        p = self.price_by_isin[isin]
        return [{"hipr": str(p * 1.6), "lopr": str(p * random.uniform(0.7, 1.0))}]

    def corp_codes(self):
        return self.cmap

    def financials(self, ccs, year, reprt="11011"):
        if year == 2025 and reprt == "11011":
            return [r for cc in ccs for r in self.fin.get(cc, [])]
        if year == 2026 and reprt == "11014":
            out = []
            for cc in ccs[::2]:  # 절반만 분기 자료가 있다고 가정
                for r in self.fin.get(cc, []):
                    r = dict(r)
                    if r["sj_div"] == "BS":
                        r["thstrm_amount"] = fmt(num(r["thstrm_amount"]) * 1.05)
                    else:
                        r["account_nm"] = "분기순이익"
                        r["thstrm_add_amount"] = fmt(num(r["thstrm_amount"]) * 0.8)
                        r["frmtrm_add_amount"] = fmt(num(r["thstrm_amount"]) * 0.7)
                    out.append(r)
            return out
        return []

    def company(self, cc):
        return {"induty_code": "641" if int(cc) % 13 == 0 else "264"}

    def insider_reports(self, cc):
        return [{"rcept_dt": "20261101", "sp_stock_lmp_irds_cnt": random.choice(["1,000", "-500", "0"])}]

    def dividends(self, cc, y):
        return [{"se": "현금배당수익률(%)", "stock_knd": "보통주", "thstrm": f"{random.uniform(0, 6):.2f}"}]


def run(profile):
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    cfg["profile"] = profile
    br.time.sleep = lambda *_: None
    import tempfile
    br.ROOT = Path(tempfile.mkdtemp())  # 실제 cache/ 를 건드리지 않도록 격리
    return br.build(FakeSources(), cfg, date(2026, 12, 11))


def test_strict_and_proposal():
    for prof in ("strict", "proposal"):
        out = run(prof)
        assert out["price_date"] == "20261210"
        assert out["financial_year"] == 2025
        c = out["criteria"]
        for s in out["ranking"]:
            assert s["pbr"] <= c["max_pbr"]
            assert s["per"] <= c["per_cap"]
            assert s["debt_ratio"] <= c["max_debt_ratio_pct"]
            assert s["current_ratio"] >= c["min_current_ratio_pct"]
            assert all(v > 0 for v in s["net_income"])
            assert not s["code"].endswith("5")
            assert 0 <= s["total_score"] <= 100
            assert s["fail_reasons"] == []
            if c["require_price_below_two_thirds_ncav"]:
                assert s["market_cap"] <= s["ncav"] * 2 / 3
        scores = [s["total_score"] for s in out["ranking"]]
        assert scores == sorted(scores, reverse=True)
        for s in out["watchlist"]:
            assert len(s["fail_reasons"]) == 1
        assert out["quarter_basis"] == "2026.09 3분기"
        bases = {s["fin_basis"] for s in out["ranking"] + out["watchlist"]}
        for s in out["ranking"]:
            if s["ttm_net_income"] is not None:
                assert abs(s["market_cap"] / s["ttm_net_income"] - s["per"]) < 1e-6
                assert abs(s["ttm_net_income"] - s["net_income"][0] * 1.1) < 2
        print(prof, "bases", bases, "universe", out["universe"], "passed", out["passed"], "watch", len(out["watchlist"]))


if __name__ == "__main__":
    test_strict_and_proposal()
    out = run("strict")
    (ROOT / "docs" / "data" / "sample.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print("ok")
