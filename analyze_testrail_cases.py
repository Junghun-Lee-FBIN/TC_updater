"""
analyze_testrail_cases.py
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

TestRail에 현재 저장된 케이스 내용을 조회하여 포맷 분석.

분석 항목:
    1) 각 텍스트 필드의 현재 저장 값 (raw)
    2) 줄바꿈 타입 (CRLF / CR / LF)
    3) 줄 끝 공백 (trailing space)
    4) 앞/뒤 빈 줄
    5) 들여쓰기(줄 앞 공백) 존재 여부
    6) plain text vs HTML 저장 형식 (B-1 위험 감지)
    7) CSV 파일과의 diff
    8) template_id 분포 (updater CREATE 시 올바른 값 확인용)

사용법:
    cd C:\\Users\\ljunghun\\Desktop\\Run_Creator\\tc_updater

    # 스위트 선택 → 전체 케이스 자동 조회 (신규)
    python analyze_testrail_cases.py --suite

    # 스위트 선택 + CSV 비교
    python analyze_testrail_cases.py --suite --csv Lock_wID_normalized.csv

    # 기존: 단일 케이스
    python analyze_testrail_cases.py --case C10683705

    # 기존: 하드코딩 ID 목록 (기본)
    python analyze_testrail_cases.py
    python analyze_testrail_cases.py --csv Lock_wID_10_normalized.csv
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import sys
import time
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_ROOT = _HERE.parent.parent  # Run_Creator (v2→tc_updater→Run_Creator)  [v2 개선]

sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_HERE))   # v2/config_loader.py 우선 사용  [v2 개선]

from dotenv import load_dotenv
load_dotenv(_ROOT / ".env")

from config_loader import api_get, PROJECT_ID

# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 분석 대상 케이스 ID (--suite 미사용 시 기본값)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
DEFAULT_CASE_IDS = [
    "C10683741", "C10683740", "C10683739", "C10683738", "C10683737",
    "C10683736", "C10683735", "C10683734", "C10683733", "C10683756",
    "C10683760", "C10683759", "C10683758", "C10683757", "C10683742",
    "C10683755", "C10683754", "C10683753", "C10683752", "C10683751",
    "C10683750", "C10683749", "C10683748", "C10683747", "C10683746",
    "C10683745", "C10683744", "C10683743",
]

# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# Suite 선택 및 전체 케이스 조회
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
def select_suite() -> tuple[int, str]:
    """
    프로젝트의 Suite 목록을 출력하고 사용자가 선택하면 (suite_id, suite_name) 반환.
    """
    print("Suite 목록 조회 중...")
    try:
        raw = api_get(f"get_suites/{PROJECT_ID}")
    except Exception as e:
        print(f"  ❌ Suite 목록 조회 실패: {e}")
        sys.exit(1)

    # API 응답 형식 통일 (v1: list, v2: {"suites": [...]})
    if isinstance(raw, list):
        suites = raw
    elif isinstance(raw, dict):
        suites = raw.get("suites", [])
    else:
        suites = []

    if not suites:
        print("  ❌ 프로젝트에 Suite가 없습니다.")
        sys.exit(1)

    print()
    print("=" * 55)
    print("  사용 가능한 Suite 목록")
    print("=" * 55)
    for idx, suite in enumerate(suites, 1):
        desc = f"  — {suite.get('description', '')[:40]}" if suite.get("description") else ""
        print(f"  [{idx:>2}] {suite['name']:<35} (ID: {suite['id']}){desc}")
    print("=" * 55)
    print()

    while True:
        try:
            raw = input("  번호 또는 Suite ID 입력: ").strip()
            if not raw:
                continue
            # 숫자만 입력 → 번호로 처리
            if raw.isdigit():
                num = int(raw)
                if 1 <= num <= len(suites):
                    chosen = suites[num - 1]
                    break
                # 번호 범위 밖이면 Suite ID로 재시도
                matched = [s for s in suites if s["id"] == num]
                if matched:
                    chosen = matched[0]
                    break
                print(f"  ⚠ '{raw}' 는 유효한 번호나 Suite ID가 아닙니다.")
            else:
                print("  ⚠ 숫자를 입력해 주세요.")
        except (KeyboardInterrupt, EOFError):
            print("\n취소됨.")
            sys.exit(0)

    print(f"\n  ✅ 선택: [{chosen['name']}]  (ID: {chosen['id']})\n")
    return chosen["id"], chosen["name"]


def fetch_all_cases(suite_id: int, delay: float = 0.3) -> list[dict]:
    """
    get_cases API (페이지네이션) 로 Suite 내 전체 케이스 객체 목록 반환.

    [방안 1 적용] ID 목록이 아닌 케이스 객체 전체를 반환 — get_case 재조회 불필요.

    TestRail API:
        GET /get_cases/{project_id}&suite_id={suite_id}&limit=250&offset={offset}
    응답 형식:
        {"cases": [...], "_links": {"next": "...", "prev": null}}  (v2 신형)
        [...]                                                       (v1 구형)
    """
    PAGE = 250
    offset = 0
    all_cases: list[dict] = []
    page_num = 0

    print(f"케이스 목록 조회 중 (Suite ID: {suite_id}) ...")

    while True:
        page_num += 1
        endpoint = (
            f"get_cases/{PROJECT_ID}"
            f"&suite_id={suite_id}"
            f"&limit={PAGE}"
            f"&offset={offset}"
        )
        try:
            resp = api_get(endpoint)
        except Exception as e:
            print(f"  ❌ 케이스 조회 실패 (offset={offset}): {e}")
            break

        # 응답 형식 통일
        if isinstance(resp, list):
            cases = resp
            has_next = False
        else:
            cases = resp.get("cases", [])
            has_next = bool(resp.get("_links", {}).get("next"))

        all_cases.extend(cases)
        print(f"  페이지 {page_num}: {len(cases)}개 수신 (누적 {len(all_cases)}개)")

        if not cases or not has_next or len(cases) < PAGE:
            break

        offset += PAGE
        if delay:
            time.sleep(delay)

    print(f"\n  총 {len(all_cases)}개 케이스 수집 완료\n")
    return all_cases


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 분석 함수
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
def analyze_text(val) -> dict:
    """텍스트 값의 포맷 특성을 상세 분석."""
    if val is None:
        return {"raw": None, "line_count": 0, "issues": ["null 값"], "indented_lines": []}
    if val == "" or val == []:
        return {"raw": "", "line_count": 0, "issues": [], "indented_lines": []}

    # steps_separated 타입 처리 (list of dict) — multiselect(int 배열)와 구분
    if isinstance(val, list):
        if val and isinstance(val[0], dict):
            combined = "\n".join(
                (s.get("content", "") or "") + "\n" + (s.get("expected", "") or "")
                for s in val
            )
            val = combined.strip()
        else:
            return {"raw": str(val), "line_count": 0, "issues": [], "indented_lines": []}

    raw = str(val)
    lines = raw.splitlines()
    issues = []

    has_crlf = "\r\n" in raw
    has_cr   = "\r" in raw and not has_crlf
    trailing_space_lines = [i + 1 for i, ln in enumerate(lines) if ln != ln.rstrip()]

    leading_blank = 0
    for ln in lines:
        if not ln.strip(): leading_blank += 1
        else: break
    trailing_blank = 0
    for ln in reversed(lines):
        if not ln.strip(): trailing_blank += 1
        else: break

    indented_lines = [(i + 1, ln) for i, ln in enumerate(lines) if ln and ln[0] == " "]

    # ── B-1 위험 감지: multi-paragraph HTML 저장 형식 ──────────────────
    # TestRail UI에서 Enter 두 번 입력 시 <p>...</p><p>...</p> 형태로 저장됨.
    # updater가 <p>...<br/>...</p> 형태로 덮어쓰므로 단락→줄바꿈 변환 발생.
    import re as _re
    is_html        = "<" in raw and ">" in raw
    is_multi_para  = bool(_re.search(r'</p\s*>[\s\S]*?<p', raw, _re.IGNORECASE))
    is_plain_text  = not is_html
    multi_para_cnt = len(_re.findall(r'<p[\s>]', raw, _re.IGNORECASE))

    if has_crlf:                      issues.append("CRLF 포함")
    if has_cr:                        issues.append("CR 포함")
    if trailing_space_lines:          issues.append(f"줄 끝 공백 {len(trailing_space_lines)}곳 (줄번호: {trailing_space_lines[:5]})")
    if leading_blank:                 issues.append(f"앞 빈 줄 {leading_blank}개")
    if trailing_blank:                issues.append(f"뒤 빈 줄 {trailing_blank}개")
    if is_multi_para:                 issues.append(f"⚠ B-1위험: 다중<p> {multi_para_cnt}단락 (updater 실행 시 단락→줄바꿈 변환)")
    if is_plain_text and len(lines) > 1:
        issues.append("plain text 저장 (멀티라인) → 포맷 마이그레이션 대상")

    return {
        "raw":                  raw,
        "line_count":           len(lines),
        "has_crlf":             has_crlf,
        "is_html":              is_html,
        "is_plain_text":        is_plain_text,
        "is_multi_para":        is_multi_para,
        "multi_para_count":     multi_para_cnt if is_multi_para else 0,
        "trailing_space_lines": trailing_space_lines,
        "leading_blank":        leading_blank,
        "trailing_blank":       trailing_blank,
        "indented_lines":       indented_lines,
        "issues":               issues,
    }


def _norm_compare(val: str) -> str:
    """비교용 최소 정규화 (Option C 기준)."""
    if not val:
        return ""
    lines = val.splitlines()
    while lines and not lines[0].strip(): lines.pop(0)
    while lines and not lines[-1].strip(): lines.pop()
    return "\n".join(ln.rstrip() for ln in lines)


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# TestRail 개별 케이스 조회
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
def fetch_case(case_id: str) -> dict:
    numeric_id = case_id.lstrip("Cc")
    try:
        return api_get(f"get_case/{numeric_id}")
    except Exception as e:
        return {"_error": str(e), "id": numeric_id}


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# CSV 로드 (비교용)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
def load_csv(csv_path: Path) -> dict[str, dict]:
    """CSV → {case_id: row_dict}"""
    for enc in ("utf-8-sig", "utf-16"):
        try:
            content = csv_path.read_text(encoding=enc)
            if "\x00" in content:
                continue
            reader = csv.DictReader(io.StringIO(content))
            rows = list(reader)
            if not rows:
                continue
            if rows and rows[0].get("ID", "").lower() in ("id", ""):
                rows = rows[1:]
            return {r["ID"].strip(): r for r in rows if r.get("ID", "").strip().startswith("C")}
        except Exception:
            continue
    return {}


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 메인
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
def main():
    ap = argparse.ArgumentParser(description="TestRail 케이스 포맷 분석기")
    ap.add_argument("--suite",  action="store_true",
                    help="Suite 선택 → 전체 케이스 자동 조회")
    ap.add_argument("--csv",    default=None,  help="비교할 CSV 파일 경로")
    ap.add_argument("--case",   default=None,  help="단일 케이스 ID (예: C10683705)")
    ap.add_argument("--out",    default=None,  help="JSON 출력 경로 (기본: testrail_snapshot.json)")
    ap.add_argument("--delay",  type=float, default=0.2, help="API 호출 간격(초)")
    args = ap.parse_args()

    # ── 케이스 ID 목록 결정 ────────────────────────────────────────────
    suite_name = ""
    prefetched_map: dict[str, dict] = {}   # suite 모드 사전 조회 캐시

    if args.case:
        case_ids = [args.case]
    elif args.suite:
        suite_id, suite_name = select_suite()
        all_cases = fetch_all_cases(suite_id, delay=args.delay)
        if not all_cases:
            print("❌ 케이스를 찾을 수 없습니다.")
            sys.exit(1)
        # [방안 1] 사전 조회 캐시 구성 — 이후 get_case 재호출 없음
        prefetched_map = {f"C{c['id']}": c for c in all_cases}
        case_ids = list(prefetched_map.keys())
        # ► 중복 ID 감지: all_cases > prefetched_map 이면 dict 덮어쓰기 발생
        if len(all_cases) != len(prefetched_map):
            print(f"  ⚠ 중복 케이스 ID 감지: API 응답 {len(all_cases)}개 → "
                  f"중복 제거 후 {len(prefetched_map)}개 (차이 {len(all_cases)-len(prefetched_map)}개)")
    else:
        case_ids = DEFAULT_CASE_IDS

    # ── CSV 로드 ────────────────────────────────────────────────────────
    csv_rows: dict[str, dict] = {}
    if args.csv:
        csv_path = Path(args.csv)
        if not csv_path.is_absolute():
            csv_path = _HERE / csv_path
        csv_rows = load_csv(csv_path)
        print(f"[CSV 로드] {len(csv_rows)}개 케이스 | {csv_path.name}\n")

    print(f"케이스 상세 분석 중 ({len(case_ids)}개) ...\n")

    W = 68
    results         = []
    all_custom_keys: set[str] = set()
    issue_summary:   list[dict] = []
    indent_summary:  list[dict] = []
    diff_summary:    list[dict] = []
    b1_summary:      list[dict] = []   # B-1 위험 케이스
    plain_summary:   list[dict] = []   # plain text 저장 케이스 (마이그레이션 대상)
    template_summary: dict[int, list] = {}  # {template_id: [case_id, ...]}

    total = len(case_ids)
    for idx, case_id in enumerate(case_ids, 1):
        # suite 모드: 사전 조회 캐시 사용 (API 재호출 없음)
        # 그 외: 개별 API 조회 후 delay
        if prefetched_map:
            data = prefetched_map.get(
                case_id,
                {"_error": f"{case_id} 캐시 미포함", "id": case_id.lstrip("Cc")},
            )
        else:
            data = fetch_case(case_id)
            if args.delay:
                time.sleep(args.delay)

        if "_error" in data:
            print(f"  ❌ [{idx:>4}/{total}] {case_id}  오류: {data['_error']}")
            results.append({"id": case_id, "error": data["_error"]})
            continue

        title = data.get("title", "")
        case_result = {
            "id":         case_id,
            "numeric_id": data.get("id"),
            "title":      title,
            "section_id":   data.get("section_id"),
            "template_id": data.get("template_id"),
            "fields":     {}
        }

        for k, v in data.items():
            if not (k.startswith("custom_") or k == "title"):
                continue
            all_custom_keys.add(k)
            analysis = analyze_text(v)
            case_result["fields"][k] = analysis

            if analysis["issues"]:
                for iss in analysis["issues"]:
                    if "B-1위험" in iss:
                        b1_summary.append({
                            "id": case_id, "title": title, "field": k,
                            "para_count": analysis["multi_para_count"],
                            "preview": (analysis["raw"] or "")[:80],
                        })
                    elif "plain text" in iss:
                        plain_summary.append({
                            "id": case_id, "title": title, "field": k,
                            "lines": analysis["line_count"],
                        })
                issue_summary.append({
                    "id": case_id, "title": title, "field": k,
                    "issues": analysis["issues"]
                })
            if analysis["indented_lines"]:
                indent_summary.append({
                    "id": case_id, "title": title, "field": k,
                    "indented": analysis["indented_lines"]
                })

        # ── CSV 비교 ────────────────────────────────────────────────────
        if csv_rows and case_id in csv_rows:
            csv_row = csv_rows[case_id]
            COL_MAP = {
                "custom_case_custom_specification":         ["Specification"],
                "custom_case_custom_check_point":          ["Checkpoint"],
                "custom_steps":                            ["Steps"],
                "custom_expected":                         ["Expected Result"],
                "custom_case_custom_korean_step":          ["Korean Step"],
                "custom_case_custom_korean_expected_result": ["Korean Result"],
            }
            for sys_name, csv_cols in COL_MAP.items():
                tr_val  = case_result["fields"].get(sys_name, {}).get("raw") or ""
                csv_val = ""
                for col in csv_cols:
                    if col in csv_row and csv_row[col].strip():
                        csv_val = csv_row[col]
                        break
                tr_norm  = _norm_compare(str(tr_val))
                csv_norm = _norm_compare(csv_val)
                if tr_norm != csv_norm:
                    diff_summary.append({
                        "id":       case_id,
                        "title":    title[:40],
                        "field":    sys_name,
                        "csv_col":  csv_cols[0],
                        "testrail": tr_val[:120],
                        "csv":      csv_val[:120],
                    })

        # ► template_id 수집
        tid = data.get("template_id")
        if tid is not None:
            template_summary.setdefault(tid, []).append(case_id)

        results.append(case_result)
        # 진행 상황: 10개마다 또는 마지막
        if idx % 10 == 0 or idx == total:
            print(f"  [{idx:>4}/{total}] 완료...")

    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    # 리포트 출력
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    print(f"\n{'='*W}")
    if suite_name:
        print(f"  TestRail 저장값 포맷 분석 리포트  [{suite_name}]")
    else:
        print(f"  TestRail 저장값 포맷 분석 리포트")
    print(f"{'='*W}")
    ok   = len([r for r in results if "error" not in r])
    fail = len([r for r in results if "error" in r])
    print(f"  조회: {ok}개 성공 / {fail}개 실패\n")

    # ① B-1 위험 케이스
    print(f"[① B-1 위험: 다중 <p> 단락 저장 필드: {len(b1_summary)}개]")
    if b1_summary:
        print(f"  → updater 실행 시 단락 간격이 줄바꿈으로 변환됩니다.")
        for item in b1_summary:
            print(f"  ● {item['id']} | {item['title'][:40]}")
            print(f"    필드: {item['field']}  ({item['para_count']}단락)")
            print(f"    미리보기: {item['preview']!r}")
    else:
        print("  없음 — 다중 단락 저장 케이스 없음 ✅")

    # ② plain text 마이그레이션 대상
    print(f"\n[② plain text 저장 (포맷 마이그레이션 대상): {len(plain_summary)}개 필드]")
    if plain_summary:
        # TC별 집계
        from collections import defaultdict
        by_tc: dict[str, list] = defaultdict(list)
        for item in plain_summary:
            by_tc[f"{item['id']} | {item['title'][:30]}"].append(
                f"{item['field']} ({item['lines']}줄)"
            )
        for tc_label, fields in list(by_tc.items())[:20]:
            print(f"  ● {tc_label}")
            print(f"    {', '.join(fields)}")
        if len(by_tc) > 20:
            print(f"  ... 외 {len(by_tc)-20}개 TC")
    else:
        print("  없음 — 모두 HTML 형식으로 저장됨 ✅")

    # ③ 기타 포맷 이슈
    other_issues = [
        x for x in issue_summary
        if not any("B-1위험" in iss or "plain text" in iss for iss in x["issues"])
    ]
    print(f"\n[③ 기타 포맷 이슈 (CRLF/공백/빈줄): {len(other_issues)}개]")
    if other_issues:
        for item in other_issues[:30]:
            print(f"  ● {item['id']} | {item['title'][:40]}")
            print(f"    필드: {item['field']}")
            for iss in item["issues"]:
                print(f"      ⚠ {iss}")
        if len(other_issues) > 30:
            print(f"  ... 외 {len(other_issues)-30}개")
    else:
        print("  없음 ✅")

    # ④ 들여쓰기
    print(f"\n[④ 들여쓰기(줄 앞 공백) 감지: {len(indent_summary)}개 필드]")
    if indent_summary:
        for item in indent_summary[:20]:
            print(f"  ● {item['id']} | {item['title'][:40]}  [{item['field']}]")
            for line_no, line_val in item["indented"][:3]:
                print(f"      줄{line_no:2}: {line_val!r}")
        if len(indent_summary) > 20:
            print(f"  ... 외 {len(indent_summary)-20}개")
    else:
        print("  없음 ✅")

    # ⑤ CSV diff
    if csv_rows:
        print(f"\n[⑤ CSV vs TestRail 내용 차이: {len(diff_summary)}개]")
        if diff_summary:
            for item in diff_summary[:30]:
                print(f"  ● {item['id']} | {item['title']}")
                print(f"    필드: {item['field']} (CSV 컬럼: {item['csv_col']})")
                print(f"    TestRail : {item['testrail'][:80]!r}")
                print(f"    CSV      : {item['csv'][:80]!r}")
            if len(diff_summary) > 30:
                print(f"  ... 외 {len(diff_summary)-30}개")
        else:
            print("  없음 — TestRail = CSV 완전 일치 ✅")


    # ⑥ template_id 분포
    TEMPLATE_NAME = {1: "Test Case (Text)", 2: "Test Case (Steps)"}
    print(f"\n[⑥ template_id 분포  (updater CREATE 시 올바른 값 확인용)]")
    if template_summary:
        collected = sum(len(v) for v in template_summary.values())
        none_count = sum(
            1 for c in prefetched_map.values() if c.get("template_id") is None
        ) if prefetched_map else 0
        for tid, cids in sorted(template_summary.items()):
            tname = TEMPLATE_NAME.get(tid, f"unknown({tid})")
            print(f"  template_id={tid}  ({tname}) : {len(cids)}개 케이스")
        print(f"  집계 합계: {collected}개 / 전체 조회: {len(case_ids)}개"
              + (f"  (template_id=None 미집계: {none_count}개)" if none_count else ""))
        if len(template_summary) > 1:
            print(f"  ⚠ 복수 template_id 감지 — updater 실행 시 CREATE 오류 가능")
        else:
            tid_val = next(iter(template_summary))
            print(f"  → updater --template-id {tid_val} 사용 권장 ✅")
    else:
        print("  template_id 정보 없음 (케이스 조회 결과 없음)")

    # ⑥ 케이스별 상세 (--suite 사용 시 요약만, 아니면 상세)
    if not args.suite:
        print(f"\n{'='*W}")
        print(f"  케이스별 상세 내용")
        print(f"{'='*W}")
        for r in results:
            if "error" in r:
                continue
            print(f"\n{'─'*W}")
            print(f"  {r['id']}  |  {r['title']}")
            print(f"{'─'*W}")
            for field_name in sorted(r["fields"].keys()):
                analysis = r["fields"][field_name]
                raw = analysis.get("raw") or ""
                if not raw:
                    continue
                lines = raw.splitlines()
                issue_str  = f"  ⚠ {', '.join(analysis['issues'])}" if analysis.get("issues") else ""
                indent_str = f"  ↳ 들여쓰기 {len(analysis.get('indented_lines',[]))}곳" if analysis.get("indented_lines") else ""
                print(f"  [{field_name}] {analysis['line_count']}줄{issue_str}{indent_str}")
                for i, ln in enumerate(lines[:6], 1):
                    print(f"    {i:2}: {ln!r}")
                if len(lines) > 6:
                    print(f"    ... ({len(lines)-6}줄 생략)")

    # JSON 저장
    out_path = Path(args.out) if args.out else (_HERE / "testrail_snapshot.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)

    print(f"\n{'='*W}")
    print(f"  완료  {ok}개 성공 / {fail}개 실패")
    print(f"  JSON 저장 → {out_path.name}")
    print(f"{'='*W}\n")


if __name__ == "__main__":
    main()
