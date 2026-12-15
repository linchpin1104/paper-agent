---
name: frontier
description: 탑저널 후속제언 지도 — 상위 저널(예: JBV·ETP·SEJ)의 최근 논문을 모두 모아 연구 설계와 저자의 후속연구 제언을 원문 인용·쪽으로 뽑고, 그 제언에 응답하는 논문 아이디어와 하위 저널 투고 전략을 정리한다. "탑저널 후속제언", "최근 1년 탑저널 분석", "응답 논문 전략", "후속제언 지도" 요청과 월 1회 정기 실행에 사용.
argument-hint: "[프로젝트 영문 약칭]"
allowed-tools: Bash("${CLAUDE_PLUGIN_ROOT}/bin/pa" *), Bash(ls *), Bash(mkdir *), Read, Write, Edit
---

# 탑저널 후속제언 지도

탑저널 논문의 질문·측정·식별 전략은 이미 심사를 통과한 설계이다. 응답 논문은 이 설계에서 한 요소(맥락·자료·수준·조절변수·방법)를 바꾸고, 바꾼 이유를 원논문의 이론으로 설명한다. 이 명령은 그 재료(설계·한계·후속제언)를 저널 단위로 모으고 응답 후보를 정리한다.

- 아래의 `pa` 는 `"${CLAUDE_PLUGIN_ROOT}/bin/pa"` 를 줄인 것이다. Bash 에서는 전체 경로를 따옴표째 쓴다.
- 데이터: 작업 폴더의 `projects/{slug}/` (작업 산출물은 `frontier/`, 보고서는 `gaps/frontier.md`).
- 말투: 한국어 존댓말. 보고서는 문서체, 단정·과장 없이. 수치는 집계 출력에서만 가져온다.

## 1. 프로젝트
- 인자로 slug 를 받았고 `projects/{slug}/frontier/config.json` 이 있으면 **다시 실행**이다. 2번부터 하고, collect 는 인자 없이 돌린다.
- 새로 만들 때 사용자에게 세 가지를 묻는다: 수집 저널(상위 저널), 기간(기본 최근 1년), 대상 저널(응답 논문 투고처). 쓸 수 있는 자료(보유·접근 가능한 데이터)도 있으면 받는다.
  - 저널마다 `pa journals.py find --query "이름 또는 ISSN"` → 후보를 보여주고 **사용자가 고른다**(S 로 시작하는 id).
  - `mkdir -p projects/{slug}` 후 `${CLAUDE_PLUGIN_ROOT}/templates/brief.md` 형식으로 `projects/{slug}/brief.md` 를 쓰고 아래 줄을 더한다.
    ```
    - 수집 저널: Journal of Business Venturing (S66201313), … (2025-12-01 ~ 2026-12-12)
    - 대상 저널: (응답 논문 투고처) ISBJ, JSBM, …
    - 쓸 수 있는 자료: (선택)
    - 목적: 상위 저널의 방법론·후속제언을 정리하고, 그 제언에 응답하는 논문을 하위 저널에 내는 전략
    ```

## 2. 수집과 원문
1. `pa frontier.py collect --project {slug} --source S1,S2,S3 --from YYYY-MM-DD` — 저널별 논문 전부와 초록 보충(Semantic Scholar·Crossref). 다시 실행이면 `--source`·`--from` 없이.
2. `pa fulltext.py fetch --project {slug}` — 무료 공개본 자동 받기. 편수가 많으면 백그라운드로 돌린다.
   - 출판사가 프로그램 접속을 막은 원문(접속 차단)은 우회하지 않는다. 사람이 받는 목록으로 넘긴다(3번의 원문_받을_목록.csv).

## 3. 발췌
`pa frontier.py cut --project {slug}` → 추출할 논문 id(원문·초록), 제목만 있어 건너뛴 논문, `frontier/원문_받을_목록.csv`.
- 처음 실행은 전부, 다시 실행은 아직 추출하지 않은 논문과 새로 원문이 생긴 논문만 나온다. 0편이면 5번으로 간다.

## 4. 추출 (에이전트 나눠 맡기기)
- 추출할 id 를 최대 5묶음으로 나눈다. 원문 논문은 묶음마다 고르게 섞는다. general-purpose 에이전트를 묶음마다 하나씩 동시에 백그라운드로 띄운다.
- 프롬프트(경로는 작업 폴더 기준 절대 경로로):
  "`${CLAUDE_PLUGIN_ROOT}/skills/frontier/extract.md` 를 읽고 그대로 따른다. 프로젝트 brief: `{작업 폴더}/projects/{slug}/brief.md`. 대상 논문 id: {목록}. 입력 `{작업 폴더}/projects/{slug}/frontier/exc/{id}.txt`, 출력 `{작업 폴더}/projects/{slug}/frontier/out/{id}.json`. 다른 파일은 고치지 않는다."
- 모두 끝날 때까지 기다린다. 결과를 미리 짐작해 쓰지 않는다.

## 5. 합치기
`pa frontier.py merge --project {slug}` → 분석 노트 저장(인용 자동 대조), `frontier/논문별_정리.csv`, `frontier/combined.json`, 논문별 후속제언 목록(`gaps/frontier_future.md` — 모아보기 탭 "탑저널 후속제언 목록(논문별)", 고르기용 `frontier/후속제언_목록.csv`), 집계 출력.
- `인용 대조 실패` 가 있으면 그 논문의 out JSON 에서 인용을 `pa db.py text --project {slug} --paper ID` 의 그 쪽 원문 그대로 고치고 다시 merge 한다. 0 이 될 때까지.
- `확인:` 줄(JSON 오류, 건너뛴 항목)도 고친다. "화면·심층 분석에서 더한 노트가 있어" 는 사람이 고친 노트를 지킨 것이니 그대로 둔다.
- merge 는 바뀐 JSON 만 다시 넣는다. 여러 번 돌려도 된다.

## 6. 보고서 — `projects/{slug}/gaps/frontier.md`
화면 '모아보기' 탭에 "탑저널 후속제언 지도"로 나온다. 재료는 merge 집계와 `frontier/combined.json`.

1. **범위와 근거**: 저널별 수집·원문·초록·제목만 편수 표. 후속제언은 원문이 있는 논문에서만 뽑았다는 점, 초록 기반 내용은 확인 전 가설이라는 점을 밝힌다.
2. **저널별 성격**: 주제 묶음(주제×저널 편수), 방법 흐름(method_tags), 특집으로 보이는 묶음.
3. **후속제언 지도**: 유형별 개수와 유형마다 대표 제언 2~3개(#id, 쪽, 짧은 원문 인용). 연구 유형별 경향(질적 → 양적 검증 요청 등)이 보이면 적는다.
4. **응답 논문 전략**
   - 응답 유형 표: 아래 R1~R6 마다 이번 표본의 대상 논문(#id)과 맞는 투고처.

     | 유형 | 바꾸는 것 |
     | --- | --- |
     | R1 질적 → 양적 검증 | 방법 |
     | R2 개념·형식 모형 → 첫 실증 | 증거 |
     | R3 이론적 이유가 있는 맥락 이전 | 맥락 |
     | R4 방법 이전(텍스트 분석·자연실험을 새 자료로) | 자료 |
     | R5 재현·확장 | 표본 |
     | R6 측정 개발·한국어 타당화 | 측정 |
   - 우선 후보 3~5건: 응답 대상 #id, 바꾸는 것과 그 이론적 이유, 설계(변수·자료·식별 전략), 투고처, 위험. brief 의 '쓸 수 있는 자료'와 사용자의 다른 프로젝트(`ls projects`)에 닿는 것을 앞에 둔다.
   - 투고처 표: brief 의 대상 저널마다 맞는 응답 유형과 열려 있는 특집호 공모. 공모는 웹에서 확인한 것만 링크와 마감일을 함께 쓰고, 확인하지 못하면 쓰지 않는다.
   - 주의할 점: 같은 원논문에 기댄 원고 쪼개기(중복 게재), 원논문 척도·자극물 사용 허락, 초록 기반 아이디어의 한계, 같은 제언을 읽는 다른 연구자.
5. **다음 할 일**: 표로, 담당(사람·에이전트)을 적는다.

## 7. 알리기
- 원문/초록/제목만 편수, 후속제언 수, 인용 대조 결과, 우선 후보 한 줄씩, 파일 경로(`gaps/frontier.md`, `gaps/frontier_future.md`, `frontier/후속제언_목록.csv`, `frontier/논문별_정리.csv`, `frontier/원문_받을_목록.csv`).
- 원문_받을_목록.csv 의 무료 공개본은 브라우저로 받고, 도서관 경유는 학교 계정으로 받는다. 받은 뒤 화면 '읽기' 탭의 '다운로드 폴더에서 가져오기'로 넣고 `/paper-agent:frontier {slug}` 를 다시 실행하면 새로 원문이 생긴 논문만 다시 추출한다고 안내한다.

## 8. 후보를 연구로 넘기기 (사용자가 후보를 고르면)
1. `/paper-agent:start` 의 순서로 새 프로젝트를 만든다. brief 의 대상 저널은 후보의 투고처로 쓴다.
2. 응답 대상 논문을 `pa fetch_openalex.py add --project {new} --query "DOI"` 로 넣고 `pa db.py anchor --project {new} --paper ID` 로 기준 논문으로 지정한다. 원문 PDF 가 `projects/{slug}/pdf/` 에 있으면 `pa fulltext.py attach --project {new} --paper ID --file ...` 로 붙인다.
3. 이어서 `/paper-agent:start 차별화`(가장 가까운 선행연구) → 문헌 수집 → `/paper-agent:analyze 설계`(이론·방법론 추천).

## 정기 실행
월 1회 `/paper-agent:frontier {slug}`: collect(새 논문) → fetch → cut(새 논문·새 원문만) → 추출 → merge → 보고서 갱신. 보고서 첫 줄에 갱신 날짜와 새로 더한 편수를 적는다.
