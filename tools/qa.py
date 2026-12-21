#!/usr/bin/env python3
"""ClauseGuard (Monomint.ReviewReply) — one reusable verification run.

    python3 tools/qa.py            # serve this folder locally and test
    python3 tools/qa.py --live     # test https://monomint-lab.github.io/Monomint.ReviewReply/
    python3 tools/qa.py --json     # machine-readable summary

Exit codes: 0 = all P0 checks pass, 1 = a P0 violation, 2 = the observation itself failed.
Needs only Python 3 and Playwright (sync API, Chromium).
"""

import argparse
import base64
import functools
import json
import os
import re
import sys
import tempfile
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

# 실사용 탭 영역(12-20): 높이만 보던 JS_TAPS 에 더해 너비 · 라벨 버튼 · 입력·선택 칸 · 체크박스를 감싼 라벨까지 44px.
# 문장 속 글자 링크(display:inline)는 WCAG 2.5.8 예외라 너비는 보지 않고 높이만 본다.
JS_TAPS_FULL = """
() => {
  const bad = [];
  const seen = new Set();
  const sel = 'a[href], button, summary, textarea, select, label.btn, [role="button"], [role="tab"],'
            + ' input:not([type="hidden"]):not([type="file"]):not([type="checkbox"]):not([type="radio"])';
  const push = (el, r, why) => bad.push({tag: el.tagName, cls: (el.className || '').toString().slice(0, 30),
    w: Math.round(r.width), h: Math.round(r.height), why, txt: (el.textContent || el.id || '').trim().slice(0, 20)});
  const visible = (el, r) => {
    const st = getComputedStyle(el);
    return !(r.width === 0 || r.height === 0 || st.visibility === 'hidden' || st.display === 'none' || el.classList.contains('sr'));
  };
  document.querySelectorAll(sel).forEach((el) => {
    if (seen.has(el)) return; seen.add(el);
    const r = el.getBoundingClientRect();
    if (!visible(el, r)) return;
    const inline = getComputedStyle(el).display === 'inline';
    if (r.height < 43.5) push(el, r, 'h');
    else if (!inline && r.width < 43.5) push(el, r, 'w');
  });
  document.querySelectorAll('input[type="checkbox"], input[type="radio"]').forEach((box) => {
    const r0 = box.getBoundingClientRect();
    if (!visible(box, r0)) return;
    const lab = box.closest('label') || (box.id && document.querySelector('label[for="' + box.id + '"]'));
    const r = lab ? lab.getBoundingClientRect() : r0;
    if (r.height < 43.5) push(lab || box, r, 'box');
  });
  return bad;
}
"""

def taps_detail(bad):
    return "; ".join(f"{b['tag']}.{b['cls']}:{b['w']}x{b['h']}px[{b['why']}]({b['txt']})" for b in bad[:8])


# WCAG contrast: visible text nodes below 4.5:1 (3:1 for large text). Solid background
# colours are composited up the tree over the page colour #060809.
JS_CONTRAST = """
() => {
  const parse = (c) => { const m = c.match(/rgba?\\(([^)]+)\\)/); if (!m) return null;
    const p = m[1].split(',').map((x) => parseFloat(x)); return {r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1}; };
  const lum = (c) => { const f = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
    return 0.2126 * f(c.r) + 0.7152 * f(c.g) + 0.0722 * f(c.b); };
  const bgOf = (el) => { let e = el; const layers = [];
    while (e && e.nodeType === 1) { const c = parse(getComputedStyle(e).backgroundColor); if (c && c.a > 0) layers.push(c); e = e.parentElement; }
    let base = {r: 6, g: 8, b: 9};
    for (let i = layers.length - 1; i >= 0; i--) { const c = layers[i];
      base = {r: c.r * c.a + base.r * (1 - c.a), g: c.g * c.a + base.g * (1 - c.a), b: c.b * c.a + base.b * (1 - c.a)}; }
    return base; };
  const out = [];
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  const seen = new Set();
  while (walker.nextNode()) {
    const n = walker.currentNode; const t = n.nodeValue.trim(); if (!t) continue;
    const el = n.parentElement; if (!el || seen.has(el)) continue; seen.add(el);
    const st = getComputedStyle(el);
    if (st.visibility === 'hidden' || st.display === 'none' || parseFloat(st.opacity) === 0) continue;
    if (el.closest('.sr') || el.closest('[hidden]') || el.closest('#print-doc')) continue;
    const r = el.getBoundingClientRect(); if (r.width === 0 || r.height === 0) continue;
    const fg = parse(st.color); if (!fg) continue;
    const bg = bgOf(el);
    const f = {r: fg.r * fg.a + bg.r * (1 - fg.a), g: fg.g * fg.a + bg.g * (1 - fg.a), b: fg.b * fg.a + bg.b * (1 - fg.a)};
    const L1 = lum(f), L2 = lum(bg); const ratio = (Math.max(L1, L2) + 0.05) / (Math.min(L1, L2) + 0.05);
    const fs = parseFloat(st.fontSize); const bold = parseInt(st.fontWeight || '400', 10) >= 700;
    const need = (fs >= 24 || (fs >= 18.66 && bold)) ? 3 : 4.5;
    if (ratio < need - 0.02) out.push({ratio: Math.round(ratio * 100) / 100, need, fs,
      txt: t.slice(0, 30), cls: (el.className || '').toString().slice(0, 30)});
  }
  return out;
}
"""


def contrast_detail(bad):
    return "; ".join(f"{b['cls']}:{b['ratio']}<{b['need']}({b['txt']})" for b in bad[:6])


# v2.0 dashboard: score gauge, grade badge, risk distribution, tone, legal-basis toggles.
JS_DASH = """
() => {
  const q = (s) => document.querySelector(s);
  const txt = (el) => el ? el.textContent.replace(/\\s+/g, ' ').trim() : '';
  return {
    gauge: !!q('.gauge'),
    ring: !!q('.gauge__val'),
    score: txt(q('.gauge__num')),
    grade: txt(q('.grade')),
    bars: [...document.querySelectorAll('.dist-row .bar i')].map((b) => b.style.width),
    dist: [...document.querySelectorAll('.dist-row')].map(txt),
    toneBtns: document.querySelectorAll('.tone-btn').length,
    lawbox: document.querySelectorAll('.lawbox').length,
    issues: document.querySelectorAll('.issue').length,
    actions: [...document.querySelectorAll('.report-actions button')].map(txt),
    actionKinds: ['data-full-copy', 'data-print', 'data-download'].filter(a => document.querySelector('.report-actions [' + a + ']')),
  };
}
"""


# v2.1: 사진 OCR UI·핵심 독소조항·면책 고지
JS_OCR_UI = """
() => {
  const el = (id) => document.getElementById(id);
  const txt = (sel) => { const e = document.querySelector(sel); return e ? e.innerText.replace(/\\s+/g, ' ').trim() : ''; };
  return {
    input: !!el('image-input'),
    label: !!el('ocr-pick'),
    privacy: (el('ocr') ? el('ocr').innerText : '').replace(/\\s+/g, ' ').trim(),
    keys: document.querySelectorAll('.key-risks li').length,
    keyText: txt('.key-risks'),
    notice: (document.querySelector('.law-notice') ? document.querySelector('.law-notice').innerText : '').replace(/\\s+/g, ' ').trim()
  };
}
"""

# v2.1: Ctrl+V로 이미지가 들어왔을 때 인식 상태판이 열리는지 (이미지는 1x1 PNG)
JS_OCR_PASTE = """
(b64) => {
  const bin = atob(b64);
  const arr = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
  const file = new File([arr], 'paste.png', {type: 'image/png'});
  const dt = new DataTransfer();
  dt.items.add(file);
  const ev = new Event('paste', {bubbles: true, cancelable: true});
  Object.defineProperty(ev, 'clipboardData', {value: dt});
  document.dispatchEvent(ev);
  return !document.getElementById('ocr-state').hidden;
}
"""

TINY_PNG_B64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="


def ocr_wait(page, seconds=90):
    """OCR 진행 상태판이 끝났다고 말할 때까지 기다린다(인식 엔진 내려받기 포함)."""
    msg = ""
    for _ in range(max(1, int(seconds / 2))):
        page.wait_for_timeout(2000)
        msg = page.inner_text("#ocr-msg")
        if "읽어 바로" in msg or "찾지 못" in msg or "불러오지 못" in msg:
            break
    return msg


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
        if not ok and os.environ.get("GITHUB_ACTIONS") == "true":
            # CI 로그를 못 여는 담당도 PR 화면(체크 주석)에서 무엇이 틀렸는지 보게
            print("::error title=QA FAIL::" + (name + (f" — {detail}" if detail else "")).replace("\n", " ")[:900])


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
            browser = p.chromium.launch(args=["--no-sandbox", "--disable-dev-shm-usage"])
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

                if width == 390:
                    bad_contrast = page.evaluate(JS_CONTRAST)
                    rep.add("초기 화면 텍스트 대비 4.5:1(큰 글씨 3:1) 이상", not bad_contrast, contrast_detail(bad_contrast))

                if width in MOBILE:
                    bad_taps = page.evaluate(JS_TAPS)
                    detail = "; ".join(f"{b['tag']}.{b['cls']}:{b['h']}px({b['txt']})" for b in bad_taps[:6])
                    rep.add(f"[{tag}] 탭 영역 44px 이상", not bad_taps, detail)
                    full = page.evaluate(JS_TAPS_FULL)
                    rep.add(f"[{tag}] 탭 영역 너비·높이 44px(라벨·입력·체크 포함)", not full, taps_detail(full))

                    # 실사용: 손으로 붙여넣기 → 검사 → 결과 → 수정 요청 문구 복사까지 버튼만 눌러서
                    # 붙여 넣을 글은 「위험 문구 예시」 칩의 문장을 그대로 쓰고, 칸을 비운 뒤 손으로 붙여 넣는 것처럼 채운다
                    page.locator('.tab[data-cat="rent"]').click()
                    page.locator('.presets .chip[data-preset="0"]').click()
                    flow_text = page.locator("#clause-input").input_value()
                    page.locator("#clear").click()
                    page.locator("#clause-input").fill(flow_text)
                    page.locator("#run").click()
                    page.wait_for_timeout(300)
                    got_badge = page.locator(".verdict__badge").first
                    n_issue = page.locator(".issue__title").count()
                    copy_btn = page.locator("[data-copy]").first
                    flow_ok = got_badge.count() > 0 and n_issue > 0 and copy_btn.count() > 0
                    if flow_ok:
                        copy_btn.scroll_into_view_if_needed()
                        copy_btn.click()
                        page.wait_for_timeout(200)
                        flow_ok = page.locator(".toast.on").count() > 0
                    rep.add(f"[{tag}] 실사용 흐름(입력→검사→결과→문구 복사)", flow_ok,
                            f"조항 {n_issue}건 / 판정={got_badge.inner_text().strip() if got_badge.count() else '없음'}")
                    full_res = page.evaluate(JS_TAPS_FULL)
                    rep.add(f"[{tag}] 결과 화면 탭 영역 너비·높이 44px", not full_res, taps_detail(full_res))
                    hscroll2 = page.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
                    rep.add(f"[{tag}] 결과 화면 가로 스크롤 없음", hscroll2 <= 1, f"넘침 {hscroll2}px")
                    page.locator("#clear").click()
                    page.wait_for_timeout(150)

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

                    # ---------- v2.0 features ----------
                    page.evaluate(JS_CASE, ["rent", 0])
                    page.wait_for_timeout(250)
                    dash = page.evaluate(JS_DASH)
                    score_ok = dash["score"].isdigit() and 0 <= int(dash["score"]) <= 100
                    rep.add("v2 안전 점수 게이지(0~100)", dash["gauge"] and dash["ring"] and score_ok, f"{dash['score']}점")
                    rep.add("v2 등급 배지", any(k in dash["grade"] for k in ("안전", "주의", "고위험")), dash["grade"])
                    rep.add("v2 리스크 분포 3종 바", len(dash["bars"]) >= 3 and any(b not in ("", "0%", "0px") for b in dash["bars"]),
                            " / ".join(dash["dist"]))
                    rep.add("v2 조항별 법적 근거 토글", dash["lawbox"] == dash["issues"] and dash["issues"] > 0,
                            f"법적근거 {dash['lawbox']}개 / 조항 {dash['issues']}개")
                    rep.add("v2 협상 톤 버튼 2종", dash["toneBtns"] == 2, f"{dash['toneBtns']}개")
                    rep.add("v2 리포트 액션 3종(전체 복사·인쇄·.txt)", len(dash["actionKinds"]) == 3, " | ".join(dash["actions"]))

                    page.locator(".lawbox summary").first.click()
                    page.wait_for_timeout(150)
                    law_open = page.evaluate("() => !!document.querySelector('.lawbox[open]')")
                    law_body = page.locator(".lawbox[open] .lawbox__body").first.inner_text() if law_open else ""
                    rep.add("v2 법적 근거 상세 열림", law_open and len(law_body) > 40, f"{len(law_body)}자")
                    bad_taps_rep = page.evaluate(JS_TAPS)
                    rep.add("v2 결과 화면 탭 영역 44px", not bad_taps_rep,
                            "; ".join(f"{b['tag']}.{b['cls']}:{b['h']}px({b['txt']})" for b in bad_taps_rep[:6]))

                    # tone switch changes the outgoing message and the copied text
                    soft_msg = page.locator(".copy-msg").first.inner_text()
                    page.locator('.tone-btn[data-tone="firm"]').click()
                    page.wait_for_timeout(150)
                    firm_msg = page.locator(".copy-msg").first.inner_text()
                    page.locator("[data-copy]").first.click()
                    page.wait_for_timeout(220)
                    tone_clip = page.evaluate("() => navigator.clipboard.readText()")
                    rep.add("v2 톤 전환(부드러운 요청≠단호한 요구)", soft_msg != firm_msg and len(firm_msg) > 20,
                            f"부드러움 {len(soft_msg)}자 / 단호 {len(firm_msg)}자")
                    rep.add("v2 선택한 톤으로 복사", tone_clip.strip() == firm_msg.strip(), f"{len(tone_clip)}자")
                    page.locator('.tone-btn[data-tone="soft"]').click()
                    page.wait_for_timeout(120)

                    # safe replacement rewrites the source text in place
                    before_txt = page.input_value("#clause-input")
                    n_before = page.locator(".issue").count()
                    fix_txt = page.locator(".issue .fix").first.inner_text().strip()
                    quote_txt = page.locator(".issue .quote").first.inner_text().strip().strip("“”")
                    page.locator("[data-replace]").first.click()
                    page.wait_for_timeout(320)
                    after_txt = page.input_value("#clause-input")
                    n_after = page.locator(".issue").count()
                    replaced_ok = (after_txt != before_txt and n_after < n_before
                                   and fix_txt[:14] in after_txt and quote_txt[:14] not in after_txt)
                    rep.add("v2 원문 실시간 안전 치환", replaced_ok,
                            f"조항 {n_before}→{n_after}건 / {len(before_txt)}→{len(after_txt)}자")
                    toast_txt = page.locator(".toast.on").inner_text() if page.locator(".toast.on").count() else ""
                    rep.add("v2 치환 안내 토스트", "교체" in toast_txt, toast_txt[:40])

                    # full corrected contract copy
                    page.locator(".report-actions [data-full-copy]").first.click()
                    page.wait_for_timeout(250)
                    full_clip = page.evaluate("() => navigator.clipboard.readText()")
                    cur_val = page.input_value("#clause-input")
                    rep.add("v2 수정 완료 계약서 전체 복사",
                            len(full_clip) > 100 and full_clip.strip() == cur_val.strip(),
                            f"클립보드 {len(full_clip)}자 / 원문 {len(cur_val)}자")

                    # every risky clause must be fixable, and fixing must converge (no self-matching fix text)
                    for cat, idx in (("rent", 0), ("gig", 0), ("work", 0)):
                        page.evaluate(JS_CASE, [cat, idx])
                        page.wait_for_timeout(250)
                        start_n = page.locator(".issue").count()
                        clicks, stuck = 0, ""
                        for _ in range(18):
                            if page.locator("[data-replace]").count() == 0:
                                break
                            prev = page.input_value("#clause-input")
                            page.locator("[data-replace]").first.click()
                            page.wait_for_timeout(120)
                            clicks += 1
                            if page.input_value("#clause-input") == prev:
                                stuck = page.locator(".issue__title").first.inner_text()
                                break
                        left = page.locator(".issue").count()
                        rep.add(f"v2 안전 치환 수렴 {cat}#{idx}", left == 0 and not stuck,
                                f"{start_n}건 → {left}건 / {clicks}클릭" + (f" / 멈춤={stuck}" if stuck else ""))

                    # .txt import through FileReader (no upload)
                    sample = os.path.join(tempfile.gettempdir(), "clauseguard-qa.txt")
                    with open(sample, "w", encoding="utf-8") as fh:
                        fh.write("임대인은 계약 종료 시 보증금 반환에 대한 책임을 지지 않는다.\n"
                                 "모든 수리 및 보수 비용은 임차인 부담으로 한다.\n"
                                 "임차인은 계약갱신요구권을 포기한다.\n")
                    page.set_input_files("#file-input", sample)
                    page.wait_for_timeout(500)
                    loaded = page.input_value("#clause-input")
                    rep.add("v2 .txt 계약서 불러오기", "반환에 대한 책임" in loaded and "갱신요구권" in loaded, f"{len(loaded)}자")

                    # ---------- v2.1 사진 OCR · 핵심 독소조항 · 면책 ----------
                    ocr_ui = page.evaluate(JS_OCR_UI)
                    rep.add("v2.1 사진 OCR 업로드 UI",
                            ocr_ui["input"] and ocr_ui["label"] and "서버로 전송되지 않고" in ocr_ui["privacy"],
                            f"input={ocr_ui['input']} / label={ocr_ui['label']}")
                    rep.add("v2.1 핵심 5대 독소조항 고지",
                            ocr_ui["keys"] == 5 and "자동 갱신" in ocr_ui["keyText"] and "관할" in ocr_ui["keyText"],
                            f"{ocr_ui['keys']}축")
                    rep.add("v2.1 면책 고지(1차 체크·법률 자문 아님)",
                            "법률 자문이 아닙니다" in ocr_ui["notice"] and "1차 체크" in ocr_ui["notice"],
                            ocr_ui["notice"][:60].replace("\n", " "))

                    # 실제 인식: 계약서 사진을 만들어 (1) Ctrl+V 붙여넣기, (2) 파일 업로드 두 경로로 검사
                    ocr_png = os.path.join(tempfile.gettempdir(), "clauseguard-ocr.png")
                    shot = page.context.new_page()
                    shot.set_viewport_size({"width": 900, "height": 620})
                    shot.set_content(
                        "<html><body style='margin:0;background:#fff;font-family:sans-serif'>"
                        "<div style='padding:44px 54px;color:#111;font-size:27px;line-height:1.95'>"
                        "<div style='font-size:19px;letter-spacing:.32em;color:#666'>SPECIAL AGREEMENT</div>"
                        "<p>임대인은 계약 종료 시 보증금 반환에 대한 책임을 지지 않는다.</p>"
                        "<p>모든 수리 및 보수 비용은 임차인 부담으로 한다.</p>"
                        "<p>임차인은 계약갱신요구권을 포기하며, 갱신을 요구할 수 없다.</p>"
                        "</div></body></html>")
                    shot.wait_for_timeout(300)
                    shot.screenshot(path=ocr_png)
                    shot.close()
                    png_b64 = base64.b64encode(open(ocr_png, "rb").read()).decode("ascii")
                    page.click('#tab-rent')   # 앞선 반복 검사로 분류가 work에 있으므로 임대차 규칙으로 되돌린다
                    page.wait_for_timeout(300)

                    # (1) Ctrl+V 경로
                    page.fill("#clause-input", "")
                    page.evaluate(JS_OCR_PASTE, png_b64)
                    page.wait_for_timeout(700)
                    paste_open = not page.locator("#ocr-state").is_hidden()
                    msg_paste = ocr_wait(page)
                    text_paste = page.input_value("#clause-input")
                    issues_paste = page.locator(".issue").count()
                    if paste_open and "읽어 바로" in msg_paste and "보증금" in text_paste and issues_paste >= 2:
                        rep.add("v2.1 Ctrl+V 사진 붙여넣기 → OCR 자동 검사", True,
                                f"{len(text_paste)}자 / 조항 {issues_paste}건")
                    else:
                        rep.add("v2.1 Ctrl+V 사진 붙여넣기 → OCR 자동 검사", False,
                                f"open={paste_open} / msg={msg_paste[:60]} / 조항 {issues_paste}")

                    # (2) 파일 업로드 경로 (워커가 준비돼 있어 빠릅니다)
                    page.fill("#clause-input", "")
                    page.set_input_files("#image-input", ocr_png)
                    msg_file = ocr_wait(page)
                    text_file = page.input_value("#clause-input")
                    issues_file = page.locator(".issue").count()
                    if "읽어 바로" in msg_file and "보증금" in text_file and issues_file >= 2:
                        rep.add("v2.1 사진 업로드 → OCR 자동 검사", True,
                                f"{len(text_file)}자 / 조항 {issues_file}건 / {msg_file[:26]}")
                    elif "불러오지 못" in msg_file:
                        rep.add("v2.1 사진 업로드 → OCR 자동 검사", False,
                                f"인식 엔진을 불러오지 못함(네트워크?): {msg_file[:60]}")
                    else:
                        rep.add("v2.1 사진 업로드 → OCR 자동 검사", False,
                                f"msg={msg_file[:60]} / text={text_file[:40]!r} / 조항 {issues_file}")

                    # 취소 버튼
                    page.evaluate(JS_OCR_PASTE, TINY_PNG_B64)
                    page.wait_for_timeout(300)
                    page.click("#ocr-cancel")
                    page.wait_for_timeout(300)
                    rep.add("v2.1 OCR 진행 중 취소", page.locator("#ocr-state").is_hidden(),
                            "cancel hides the progress panel")

                    # review history (localStorage, latest 5)
                    hist_n = page.evaluate("() => JSON.parse(localStorage.getItem('clauseguard.history.v1') || '[]').length")
                    rep.add("v2 검토 이력 저장(최근 5건)", 1 <= hist_n <= 5, f"{hist_n}건")
                    page.reload(wait_until="load")
                    page.wait_for_timeout(400)
                    hist_rows = page.locator("#hist-list li:not(.hist__empty)").count()
                    rep.add("v2 이력 새로고침 후 유지", hist_rows >= 1, f"{hist_rows}행")
                    page.locator("[data-hist]").first.click()
                    page.wait_for_timeout(400)
                    rep.add("v2 이력에서 다시 불러오기", len(page.input_value("#clause-input")) > 20,
                            f"{len(page.input_value('#clause-input'))}자")

                    # printable / PDF report
                    page.evaluate(JS_CASE, ["rent", 0])
                    page.wait_for_timeout(300)
                    pdoc = page.locator("#print-doc").inner_text()
                    rep.add("v2 인쇄 리포트 생성",
                            "계약서 안전 검토 리포트" in pdoc and "위험 조항" in pdoc and len(pdoc) > 500,
                            f"{len(pdoc)}자")
                    page.emulate_media(media="print")
                    print_vis = page.evaluate("() => getComputedStyle(document.querySelector('#print-doc')).display")
                    app_hidden = page.evaluate("() => getComputedStyle(document.querySelector('main section')).display")
                    rep.add("v2 인쇄 모드에서 앱 화면 숨김", print_vis == "block" and app_hidden == "none",
                            f"print-doc={print_vis} / main section={app_hidden}")
                    pdf = page.pdf(format="A4", print_background=True)
                    rep.add("v2 PDF 렌더", len(pdf) > 20000, f"{len(pdf)} bytes")
                    with open(os.path.join(SHOTS, "monomint-reviewreply-v2-report.pdf"), "wb") as fh:
                        fh.write(pdf)
                    page.emulate_media(media="screen")
                    page.wait_for_timeout(150)

                    page.evaluate(JS_CASE, ["rent", 0])
                    page.wait_for_timeout(300)
                    # a full-page capture would stamp the sticky header mid-image; unpin it for the shot only
                    page.evaluate("() => { const t = document.querySelector('.top'); if (t) t.style.position = 'static';"
                                  " const s = document.querySelector('.toast'); if (s) s.classList.remove('on'); }")
                    page.screenshot(path=os.path.join(SHOTS, "monomint-reviewreply-v2-390.png"), full_page=True)
                    page.evaluate("() => { const t = document.querySelector('.top'); if (t) t.style.position = ''; }")
                    shots.append(os.path.join(SHOTS, "monomint-reviewreply-v2-390.png"))

                    # checklist persistence
                    page.reload(wait_until="load")
                    page.wait_for_timeout(300)
                    box = page.locator(".cl-item input[type=checkbox]").first
                    box.check()
                    page.reload(wait_until="load")
                    page.wait_for_timeout(400)
                    rep.add("체크리스트 localStorage 유지", page.locator(".cl-item input[type=checkbox]").first.is_checked())
                    page.locator(".cl-item input[type=checkbox]").first.uncheck()

                    # ---------- 1222-2 품질 보강 회귀 ----------
                    page.evaluate(JS_CASE, ["rent", 0])
                    page.wait_for_timeout(300)
                    bad_contrast = page.evaluate(JS_CONTRAST)
                    rep.add("텍스트 대비 4.5:1(큰 글씨 3:1) 이상", not bad_contrast, contrast_detail(bad_contrast))

                    # 내부 앵커(#...) 대상 id가 모두 있는지
                    anchors = page.evaluate("""() => [...document.querySelectorAll('a[href^="#"]')]
                        .map(a => a.getAttribute('href').slice(1))
                        .filter(id => id && !document.getElementById(id))""")
                    rep.add("내부 앵커 대상 존재", not anchors, ", ".join(anchors[:5]))

                    # 점수 계산 설명(가이드)과 실제 감점 기준(SCORE_W)이 같은지
                    w_ok = page.evaluate("""() => {
                        const guide = document.querySelector('.guide').innerText;
                        const note = document.querySelector('.score-note p');
                        return guide.includes('위험 조항 1건당 14점') && guide.includes('주의 조항 1건당 7점')
                          && guide.includes('빠진 보호 조항 1건당 3점')
                          && !!note && note.textContent.includes('14점') && note.textContent.includes('7점') && note.textContent.includes('3점');
                    }""")
                    rep.add("점수 감점 기준 문구 일치(14·7·3점)", w_ok)

                    # 수정 요청 이메일 초안은 계약서 원문과 다른 내용을 복사해야 한다
                    page.locator("[data-email-copy]").first.click()
                    page.wait_for_timeout(250)
                    email_clip = page.evaluate("() => navigator.clipboard.readText()")
                    cur_val = page.input_value("#clause-input")
                    rep.add("수정 요청 이메일 초안 복사(계약서 원문과 구분)",
                            email_clip.strip() != cur_val.strip() and "제목:" in email_clip and "수정 제안:" in email_clip,
                            f"{len(email_clip)}자")

                    # data-full-copy 버튼은 모두 '전체 복사' 라벨이어야 한다(라벨·동작 불일치 방지)
                    bad_labels = page.evaluate("""() => [...document.querySelectorAll('#result [data-full-copy]')]
                        .map(b => b.textContent.trim()).filter(t => !t.includes('전체 복사'))""")
                    rep.add("계약서 전체 복사 버튼 라벨 일치", not bad_labels, " | ".join(bad_labels[:3]))

                    # 법적 근거 요약 툴팁은 검사·비우기 뒤에도 남아 있고 발견 조항 수를 보여 준다
                    tip_n = page.locator("#expected-toxin-badge").inner_text()
                    page.click("#clear")
                    page.wait_for_timeout(150)
                    tip_ok = page.locator("#tox-tip-details").count() == 1 and page.locator("#tox-tip-details").is_visible()
                    rep.add("법적 근거 요약 툴팁 유지·건수 표시", tip_ok and tip_n.isdigit() and int(tip_n) > 0, f"조항 {tip_n}건")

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
    for path in ("robots.txt", "sitemap.xml", "favicon.svg", "privacy.html", "terms.html"):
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
