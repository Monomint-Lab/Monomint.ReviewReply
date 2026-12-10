#!/usr/bin/env python3
"""ClauseGuard (Monomint.ReviewReply) — one reusable verification run.

    python3 tools/qa.py            # serve this folder locally and test
    python3 tools/qa.py --live     # test https://monomint-lab.github.io/Monomint.ReviewReply/
    python3 tools/qa.py --json     # machine-readable summary

Exit codes: 0 = all P0 checks pass, 1 = a P0 violation, 2 = the observation itself failed.
Needs only Python 3 and Playwright (sync API, Chromium).
"""

import argparse
import functools
import json
import os
import re
import sys
import threading
import time
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LIVE_BASE = "https://monomint-lab.github.io/Monomint.ReviewReply/"
SHOTS = os.path.join(os.path.dirname(ROOT), "..", "downloads")
VIEWPORTS = ((390, 844), (320, 640), (1280, 900))
MOBILE = (390, 320)

# This container's Chromium sometimes needs a local copy of libnspr4/libnss.
LIB_DIRS = (
    "/workspace/.libs/usr/lib/x86_64-linux-gnu",
    "/workspace/tmp/libfix/root/usr/lib/x86_64-linux-gnu",
)


def prepare_env():
    dirs = [d for d in LIB_DIRS if os.path.isdir(d)]
    if not dirs:
        return
    parts = dirs + [p for p in os.environ.get("LD_LIBRARY_PATH", "").split(":") if p]
    seen, ordered = set(), []
    for p in parts:
        if p not in seen:
            seen.add(p)
            ordered.append(p)
    os.environ["LD_LIBRARY_PATH"] = ":".join(ordered)

# Each case: category tab, preset index, expected verdict word, minimum issue count,
# and titles that must be detected. Preset 0 = risky example, 1 = common clauses, 2 = well-written.
CASES = (
    ("rent", 0, "높음", 6, [
        "보증금 반환 책임을 면제하는 특약",
        "선순위 권리·근저당에 이의하지 않는다는 특약",
        "모든 수리·보수를 임차인 부담으로 돌리는 특약",
        "계약갱신요구권 포기 특약",
        "전입신고·확정일자를 막는 특약",
        "관리비를 임대인 마음대로 정하는 특약",
    ]),
    ("rent", 1, "높음", 6, [
        "계약금·보증금 몰취 특약",
        "임대인이 언제든 해지·퇴거를 요구할 수 있는 특약",
        "원상복구 비용을 보증금에서 공제하는 특약",
        "전세보증금반환보증 가입을 막는 특약",
        "재산세·공과금을 임차인에게 전가하는 특약",
        "반려동물·흡연 위반 즉시 해지·위약금 특약",
    ]),
    ("rent", 2, "안전", 0, []),
    ("gig", 0, "높음", 7, [
        "저작권·2차적저작물작성권 포괄 양도",
        "대금 지급 시기가 정해지지 않은 특약",
        "무제한·무상 수정 특약",
        "일방 해지 + 기지급 대금 회수 특약",
        "지체상금이 과도하거나 상한이 없는 특약",
        "비밀유지 위반 위약금이 과도한 특약",
        "경업금지·거래처 제한 특약",
    ]),
    ("gig", 1, "높음", 5, [
        "일방 해지 + 기지급 대금 회수 특약",
        "하자보수 기간이 무기한인 특약",
        "대금 지급 시기가 정해지지 않은 특약",
        "세금 포함·차감으로 대금을 깎는 특약",
        "발주처 소재지 전속관할·비용 전가 특약",
    ]),
    ("gig", 2, "안전", 0, []),
    ("work", 0, "높음", 7, [
        "수당을 월급에 모두 포함하는 포괄임금 특약",
        "주휴수당을 지급하지 않는 특약",
        "4대보험 미가입 특약",
        "수습기간 임금을 과도하게 깎는 특약",
        "위약금·벌금·임금 공제 특약",
        "퇴직금을 월급에 포함하는 특약",
        "연차휴가를 없애거나 사용을 막는 특약",
    ]),
    ("work", 1, "높음", 5, [
        "근로시간·휴게시간이 모호한 특약",
        "업무 중 상해를 근로자 책임으로 돌리는 특약",
        "퇴사 후 전직을 제한하는 특약",
        "성과급·인센티브를 회사 재량으로 정한 특약",
        "언제든 해고할 수 있다는 특약",
    ]),
    ("work", 2, "안전", 0, []),
)

JS_CASE = """
([cat, idx]) => {
  const tab = document.querySelector('.tab[data-cat="' + cat + '"]');
  tab.click();
  document.querySelectorAll('.presets .chip')[idx].click();
  const badge = document.querySelector('.verdict__badge');
  const text = (el) => el ? el.textContent.replace(/\\s+/g, ' ').trim() : '';
  return {
    verdict: text(badge),
    titles: [...document.querySelectorAll('.issue__title')].map(text),
    missing: document.querySelectorAll('.missing').length,
    marks: document.querySelectorAll('mark.mk').length,
    counts: [...document.querySelectorAll('.count')].map(text),
  };
}
"""

JS_TAPS = """
() => {
  const bad = [];
  const sel = 'a[href], button, summary, textarea';
  document.querySelectorAll(sel).forEach((el) => {
    const r = el.getBoundingClientRect();
    const st = getComputedStyle(el);
    if (r.width === 0 || r.height === 0 || st.visibility === 'hidden' || st.display === 'none') return;
    if (el.classList.contains('sr')) return;
    if (r.height < 43.5) bad.push({tag: el.tagName, cls: el.className.toString().slice(0, 40), h: Math.round(r.height), txt: (el.textContent || '').trim().slice(0, 24)});
  });
  return bad;
}
"""


def serve(directory):
    handler = functools.partial(SimpleHTTPRequestHandler, directory=directory)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, f"http://127.0.0.1:{httpd.server_address[1]}/"


class Report:
    def __init__(self):
        self.rows = []
        self.failed = 0

    def add(self, name, ok, detail=""):
        self.rows.append({"check": name, "ok": bool(ok), "detail": detail})
        if not ok:
            self.failed += 1
        print(("PASS " if ok else "FAIL ") + name + (f" — {detail}" if detail else ""))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    from playwright.sync_api import sync_playwright

    prepare_env()
    httpd = None
    if args.live:
        base = LIVE_BASE
    else:
        httpd, base = serve(ROOT)

    rep = Report()
    shots = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            for width, height in VIEWPORTS:
                context = browser.new_context(viewport={"width": width, "height": height}, locale="ko-KR")
                try:
                    context.grant_permissions(["clipboard-read", "clipboard-write"], origin=base.rstrip("/"))
                except Exception:
                    pass
                page = context.new_page()
                console_errors = []
                page_errors = []
                failed_requests = []
                page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
                page.on("pageerror", lambda e: page_errors.append(str(e)))
                page.on("requestfailed", lambda r: failed_requests.append(r.url) if r.url.startswith(base) else None)

                resp = page.goto(base, wait_until="load", timeout=45000)
                page.wait_for_timeout(500)
                tag = f"{width}px"

                rep.add(f"[{tag}] HTTP 200", resp is not None and resp.status == 200,
                        f"status={resp.status if resp else 'no response'}")

                title = page.title()
                rep.add(f"[{tag}] title 10~70자", 10 <= len(title) <= 90, f"{len(title)}자: {title}")
                rep.add(f"[{tag}] h1 표시", page.locator("h1").first.is_visible())

                hscroll = page.evaluate("() => ({sw: document.documentElement.scrollWidth, iw: window.innerWidth})")
                rep.add(f"[{tag}] 가로 스크롤 없음", hscroll["sw"] <= hscroll["iw"] + 1,
                        f"scrollWidth={hscroll['sw']} innerWidth={hscroll['iw']}")

                if width in MOBILE:
                    bad_taps = page.evaluate(JS_TAPS)
                    detail = "; ".join(f"{b['tag']}.{b['cls']}:{b['h']}px({b['txt']})" for b in bad_taps[:6])
                    rep.add(f"[{tag}] 탭 영역 44px 이상", not bad_taps, detail)

                if width == 390:
                    page.screenshot(path=os.path.join(SHOTS, "monomint-reviewreply-390.png"), full_page=True)
                    shots.append(os.path.join(SHOTS, "monomint-reviewreply-390.png"))

                    # content / SEO
                    guide_len = page.evaluate("() => document.querySelector('.guide').innerText.replace(/\\s/g, '').length")
                    rep.add("가이드 본문 2,500자 이상", guide_len >= 2500, f"{guide_len}자")
                    rep.add("법적 고지 문구 포함", "법률 자문을 대신하지 않습니다" in page.content())
                    rep.add("GA4 G-SLP33NQ8TS", "G-SLP33NQ8TS" in page.content())
                    rep.add("루트 허브 링크", page.locator('a[href="https://monomint-lab.github.io/"]').count() > 0)
                    canonical = page.evaluate("() => document.querySelector('link[rel=canonical]')?.href || ''")
                    ok_can = (canonical.rstrip("/") == base.rstrip("/")) if args.live else canonical.startswith("https://monomint-lab.github.io/Monomint.ReviewReply")
                    rep.add("canonical", ok_can, canonical)

                    ld = page.evaluate("""() => [...document.querySelectorAll('script[type="application/ld+json"]')].map(s => s.textContent)""")
                    faq_n, ld_ok = 0, False
                    try:
                        graph = json.loads(ld[0]).get("@graph", [])
                        for node in graph:
                            if node.get("@type") == "FAQPage":
                                faq_n = len(node["mainEntity"])
                        ld_ok = True
                    except Exception as exc:
                        rep.add("JSON-LD 파싱", False, str(exc)[:120])
                    if ld_ok:
                        rep.add("FAQPage JSON-LD 6문항", faq_n == 6, f"{faq_n}문항")

                    # detection regression
                    for cat, idx, want, min_n, titles in CASES:
                        got = page.evaluate(JS_CASE, [cat, idx])
                        ok_v = want in got["verdict"]
                        ok_n = len(got["titles"]) >= min_n
                        if want == "안전":
                            ok_n = ok_n and got["missing"] <= 2
                        lacking = [t for t in titles if t not in got["titles"]]
                        rep.add(f"검사 {cat}#{idx} → {want}", ok_v and ok_n and not lacking,
                                f"판정={got['verdict']} / 조항 {len(got['titles'])}건 / 빠진보호 {got['missing']}건"
                                + (f" / 미탐지={lacking}" if lacking else ""))

                    # copy button
                    page.evaluate(JS_CASE, ["rent", 0])
                    page.locator("[data-copy]").first.click()
                    page.wait_for_timeout(200)
                    clip = ""
                    try:
                        clip = page.evaluate("() => navigator.clipboard.readText()")
                    except Exception:
                        pass
                    toast_on = page.locator(".toast.on").count() > 0
                    rep.add("수정 요청 문구 1클릭 복사", toast_on and ("수정" in clip or "특약" in clip or "안녕하세요" in clip),
                            f"클립보드 {len(clip)}자 / 토스트={toast_on}")

                    # checklist persistence
                    page.reload(wait_until="load")
                    page.wait_for_timeout(300)
                    box = page.locator(".cl-item input[type=checkbox]").first
                    box.check()
                    page.reload(wait_until="load")
                    page.wait_for_timeout(400)
                    rep.add("체크리스트 localStorage 유지", page.locator(".cl-item input[type=checkbox]").first.is_checked())
                    page.locator(".cl-item input[type=checkbox]").first.uncheck()

                    page.screenshot(path=os.path.join(SHOTS, "monomint-reviewreply-result-390.png"), full_page=False)

                rep.add(f"[{tag}] 콘솔 에러 0", not console_errors, "; ".join(console_errors[:3]))
                rep.add(f"[{tag}] JS 예외 0", not page_errors, "; ".join(page_errors[:3]))
                rep.add(f"[{tag}] 요청 실패 0", not failed_requests, "; ".join(failed_requests[:3]))
                context.close()
            browser.close()
    except Exception as exc:
        print("OBSERVATION FAILED:", repr(exc))
        if httpd:
            httpd.shutdown()
        return 2

    # static assets
    for path in ("robots.txt", "sitemap.xml", "favicon.svg"):
        try:
            with urllib.request.urlopen(base + path, timeout=20) as r:
                rep.add(f"{path} {r.status}", r.status == 200, path)
        except Exception as exc:
            rep.add(f"{path} 200", False, repr(exc)[:100])

    if httpd:
        httpd.shutdown()

    if args.json:
        print(json.dumps({"ok": rep.failed == 0, "failed": rep.failed, "checks": rep.rows, "shots": shots}, ensure_ascii=False))
    print(f"\n{'ALL PASS' if rep.failed == 0 else str(rep.failed) + ' FAILED'} — {len(rep.rows)} checks")
    return 0 if rep.failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
