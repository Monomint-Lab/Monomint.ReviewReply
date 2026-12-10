# ClauseGuard — 계약서 독소조항 체크기

`Monomint-Lab/Monomint.ReviewReply` 저장소의 페이지. 2026-12-11에 기존 리뷰 답글 생성기(v1.2)를 대체했다.

- 라이브: https://monomint-lab.github.io/Monomint.ReviewReply/
- 서버·로그인·외부 전송 없음. 붙여넣은 문구는 브라우저 안의 규칙 엔진에서만 검사한다.
- 카테고리 3종: 전·월세 특약 / 프리랜서·외주 용역 / 근로·알바.
- 결과: 위험도(높음·주의·안전), 위험 문구 하이라이트, 법적·실무 리스크 설명, 수정 요청 카톡 문구 1클릭 복사, 빠진 보호 조항 제안, 카테고리별 체크리스트(localStorage).
- GA4 `G-SLP33NQ8TS` (MonoMint 공용 속성). 이벤트: `view_tool`, `clause_check`, `run_click`, `select_preset`, `copy_fix`, `checklist_toggle`.

## 검증

```bash
python3 tools/qa.py           # 로컬 서버로 390·320·1280px 검사
python3 tools/qa.py --live    # 배포본 검사
```

P0: HTTP 200 · 콘솔/JS 에러 0 · 가로 스크롤 없음 · 44px 탭 · 9개 프리셋 판정 회귀 · 복사 동작 · 체크리스트 유지 · FAQ JSON-LD 6문항 · 법적 고지 문구 · 가이드 2,500자 이상.

## 수정할 때

- 규칙·문구는 `index.html`의 `DB` 객체에 모여 있다. `rules[].re`(정규식)는 한 줄 단위(`[^\n]`)로 매칭하고, `scan`은 숫자(지체상금률 등)처럼 정규식만으로 판정하기 어려운 항목에 쓴다.
- 프리셋(`presets`)을 바꾸면 `tools/qa.py`의 `CASES` 기대값도 함께 고친다.
- 문구를 추가하면 화면의 법적 고지(“본 도구는 일반적 체크리스트 참고용이며 법률 자문을 대신하지 않습니다”)를 유지한다.
