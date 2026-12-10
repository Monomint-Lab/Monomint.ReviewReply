# ClauseGuard v2.0 — 계약서 안전 검토 (독소조항 체크)

`Monomint-Lab/Monomint.ReviewReply` 저장소의 페이지. 2026-12-11에 기존 리뷰 답글 생성기(v1.2)를 대체했고,
같은 날 v1.0 체크기를 상용 서비스 수준(v2.0)으로 확장했다.

- 라이브: https://monomint-lab.github.io/Monomint.ReviewReply/
- 서버·로그인·외부 전송 없음. 붙여넣은 문구는 브라우저 안의 규칙 엔진에서만 검사하고, 파일도 `FileReader`로 기기에서만 읽는다.
- 카테고리 3종: 전·월세 특약 / 프리랜서·외주 용역 / 근로·알바. 규칙 34개 + 카테고리별 필수 보호 조항 6개.

## v2.0 기능

1. **검토 리포트**
   - 계약서 안전 점수(0~100) SVG 원형 게이지 + 고위험·주의·안전 등급 배지
   - 카테고리별 리스크 분포(법적 불균형·금전 손실·권리 침해) 바
   - 점수식: 100 − (위험 14점 × 건수) − (주의 7점 × 건수) − (빠진 보호 3점 × 건수), 90↑ 안전 / 60↑ 주의 / 그 아래 고위험
2. **원문 자동 안전 치환**
   - 조항 카드의 `✨ 이 조항 안전 문구로 교체` → 입력 원문의 해당 문구를 표준 문구로 즉시 교체 후 재검사
   - `📄 수정 완료된 계약서 전체 복사`, `수정본 .txt 저장`
3. **인쇄 / PDF 리포트**
   - `#print-doc`에 흰 배경 A4 보고서를 생성하고 `@media print`로 앱 화면을 숨긴다. 버튼은 `window.print()`.
4. **입력·이력·협상**
   - `.txt`/`.md` 불러오기(서버 업로드 0, 3MB·20,000자 제한)
   - 검토 이력 최근 5건 `localStorage`(`clauseguard.history.v1`) 저장·불러오기
   - 조항별 법적 근거 상세 토글(국가법령정보센터 검색 링크) + 협상 메시지 톤 2종(부드러운 요청 / 단호한 수정 요구)
- GA4 `G-SLP33NQ8TS` (MonoMint 공용 속성). 이벤트: `view_tool`, `clause_check`, `run_click`, `select_preset`,
  `copy_fix`, `copy_full`, `safe_fix`, `tone_switch`, `print_report`, `download_txt`, `load_file`, `history_load`, `checklist_toggle`.

## 검증

```bash
python3 tools/qa.py           # 로컬 서버로 390·320·1280px 검사 (62개 체크)
python3 tools/qa.py --live    # 배포본 검사
```

P0: HTTP 200 · 콘솔/JS 에러 0 · 가로 스크롤 없음 · 44px 탭 · 9개 프리셋 판정 회귀 · 복사 동작 · 체크리스트 유지 ·
FAQ JSON-LD 6문항 · 법적 고지 문구 · 가이드 2,500자 이상.
v2.0: 안전 점수 게이지 · 등급 배지 · 리스크 분포 3종 · 법적 근거 토글 · 톤 전환과 톤별 복사 · 원문 실시간 치환 ·
수정본 전체 복사 · `.txt` 불러오기 · 이력 저장/유지/재불러오기 · 인쇄 리포트 생성 · 인쇄 모드에서 앱 숨김 · PDF 렌더.

산출물: `downloads/monomint-reviewreply-v2-390.png`(390px 전체), `downloads/monomint-reviewreply-v2-report.pdf`(인쇄 리포트).

## 수정할 때

- 규칙·문구는 `index.html`의 `DB` 객체에 모여 있다. 각 규칙은 `re`(정규식, 한 줄 단위 `[^\n]`), 필요 시 `scan`(숫자 판정),
  `risk`(balance·money·rights), `basis`(법령 요지), `ask`(부드러운 요청), `demand`(단호한 수정 요구), `fix`(교체 문구)를 가진다.
- `fix`에 `○`를 남기면 사용자가 금액·기한을 채우는 자리로 안내된다.
- 프리셋(`presets`)을 바꾸면 `tools/qa.py`의 `CASES` 기대값도 함께 고친다.
- 문구를 추가하면 화면의 법적 고지(“본 도구는 일반적 체크리스트 참고용이며 법률 자문을 대신하지 않습니다”)를 유지한다.
