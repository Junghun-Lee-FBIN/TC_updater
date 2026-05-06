"""
testrail_updater.py
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

폴더 구조:
    Run_Creator/
    ├── config_loader.py   ← 이 파일에서 읽기(READ) 전용으로만 참조
    ├── .env
    └── tc_updater/
        └── testrail_updater.py  ← 본 파일

config_loader.py 에서 가져오는 것 (읽기 전용):
    - BASE_URL, AUTH, PROJECT_ID   (연결 정보)
    - api_get()                    (GET 래퍼)
    - load_field_map_auto()        (Multi-select 필드 자동 탐색)

쓰기 작업은 본 파일이 직접 처리:
    - update_case()  →  POST /api/v2/update_case/{id}
    - add_case()     →  POST /api/v2/add_case/{section_id}

동작 규칙:
    ID 있음 + 변경 없음  →  SKIP   (API 호출 없음)
    ID 있음 + 변경 있음  →  UPDATE
    ID 없음              →  CREATE  (CSV의 Section 컬럼으로 section_id 자동 조회)

사용법:
    cd Run_Creator/tc_updater
    python testrail_updater.py --csv ../Reset_wID.csv [옵션]

옵션:
    --csv          입력 CSV 경로
    --dry-run      API 호출 없이 변경 내용만 출력
    --verbose      SKIP 항목도 로그 출력
    --log          로그 파일 경로 (기본: testrail_update.log)
    --delay        API 호출 간격(초, 기본 0.3)
    --show-fields  발견된 필드 레지스트리 출력 후 종료
    --show-sections  프로젝트 전체 Section 목록 출력 후 종료
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import os
import re as _re
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import requests
import urllib3
from dotenv import load_dotenv

# InsecureRequestWarning 만 억제 (config_loader.py 에서도 동일 설정)  [v2 개선 #9]
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# config_loader 참조 설정
# Run_Creator/.env 를 먼저 로드한 뒤 config_loader import
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
_HERE = Path(__file__).resolve().parent          # v2 디렉터리  [v2 개선]
_ROOT = _HERE.parent.parent.parent               # Run_Creator 디렉터리 (v2→tc_updater→Run_Creator)
load_dotenv(_ROOT / ".env")                      # Run_Creator/.env 로드

sys.path.insert(0, str(_ROOT))                   # Run_Creator/config_loader.py 탐색 경로
sys.path.insert(0, str(_HERE))                   # v2/config_loader.py 우선 사용  [v2 개선]

try:
    from config_loader import (   # v2: v2/config_loader.py 우선 사용
        BASE_URL,
        AUTH,
        PROJECT_ID,
        api_get,                  # GET 래퍼 (429·5xx retry·timeout 포함)  [v2 개선 #1·#2·#4·#5]
        api_post,                 # POST 래퍼 (429 retry·timeout 포함)      [v2 개선 #1·#4·#5]
    )
except (ValueError, ImportError) as _e:
    print(f"\n[ERROR] config_loader 로드 실패: {_e}")
    print("        Run_Creator/.env 에 아래 항목을 확인하세요:")
    print("          TESTRAIL_URL / TESTRAIL_USER / TESTRAIL_API_KEY / TESTRAIL_PROJECT_ID")
    sys.exit(1)


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# Section 자동 조회 (읽기 전용 — api_get 사용)
# CSV의 'Section' 컬럼 값으로 section_id를 자동 매핑
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
def load_section_map() -> dict[str, int]:
    """
    프로젝트의 모든 Suite → Section 을 순회하여
    { section_name_lower: section_id } 딕셔너리 반환.

    사용하는 API (읽기 전용):
        GET /api/v2/get_suites/{project_id}
        GET /api/v2/get_sections/{project_id}&suite_id={suite_id}
    """
    suites_resp = api_get(f"get_suites/{PROJECT_ID}")
    suites = suites_resp if isinstance(suites_resp, list) else suites_resp.get("suites", [])

    section_map: dict[str, int] = {}
    for suite in suites:
        resp = api_get(f"get_sections/{PROJECT_ID}&suite_id={suite['id']}")
        sections = resp.get("sections", resp) if isinstance(resp, dict) else resp
        for sec in (sections if isinstance(sections, list) else []):
            name = sec.get("name", "").strip()
            if name:
                section_map[name.lower()] = sec["id"]

    logging.info(f"Section 맵 로드 완료: {len(section_map)}개")
    return section_map


def print_section_map(section_map: dict[str, int]) -> None:
    print(f"\n{'='*55}")
    print("  프로젝트 Section 목록")
    print(f"{'='*55}")
    print(f"  {'Section 이름':<35} ID")
    print(f"  {'-'*35} ----")
    for name, sid in sorted(section_map.items()):
        print(f"  {name:<35} {sid}")
    print(f"{'='*55}\n")


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# TC 조회·쓰기 API 함수
# v2: api_get / api_post 래퍼 통일 — 직접 requests 호출 제거  [v2 개선 #6]
#     Session·429·timeout 효과 자동 적용
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def get_case(case_id: int) -> dict | None:
    """기존 TC 조회. 404 → None.

    v2: raw requests.get → api_get() 래퍼 사용  [v2 개선 #6]
        429·5xx retry·timeout 자동 적용
    """
    try:
        return api_get(f"get_case/{case_id}")
    except RuntimeError as e:
        if "404" in str(e):
            return None
        raise


def _bulk_fetch_existing(
    case_ids: list[int],
    delay: float = 0.3,
) -> dict[int, dict | None]:
    """
    CSV의 케이스 ID 목록을 2-Phase Hybrid 방식으로 사전 조회.

    Phase 1: 첫 TC로 suite_id 자동 감지 → get_cases 벌크 조회 (페이지네이션)
             → 프로젝트 내 해당 Suite의 전체 케이스를 한 번에 캐싱
    Phase 2: 벌크 결과에 없는 ID만 get_case 개별 조회 (Multi-Suite 대응)
             → 다른 Suite 소속 TC 또는 suite_id 감지 실패 시 사용

    최선 (단일 Suite) : API ~2회 (페이지 수만큼)
    최악 (전부 다른 Suite): API = N + 1회 (현재와 동일)
    현실적 케이스     : 대부분 벌크 처리 + 미매칭 소수만 개별 조회

    Returns:
        {case_id(int): case_dict or None}
        None = TC 없음 (404 → CREATE 대상)
    """
    if not case_ids:
        return {}

    existing_map: dict[int, dict | None] = {}

    # ── Phase 1: 첫 TC로 suite_id 감지 → 벌크 조회 ──────────────
    first_id  = case_ids[0]
    suite_id: int | None = None
    try:
        first_case = get_case(first_id)
        if first_case:
            suite_id = first_case.get("suite_id")
            existing_map[first_id] = first_case
        else:
            existing_map[first_id] = None          # 404
    except RuntimeError as e:
        logging.warning(f"  첫 TC 조회 실패 (C{first_id}): {e} → 개별 조회 모드로 전환")

    if suite_id:
        logging.info(f"  Suite ID 감지: {suite_id} → 벌크 조회 시작")
        PAGE     = 250
        offset   = 0
        page_num = 0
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
                logging.warning(f"  벌크 조회 실패 (offset={offset}): {e} → 중단")
                break

            if isinstance(resp, list):
                cases    = resp
                has_next = False
            else:
                cases    = resp.get("cases", [])
                has_next = bool(resp.get("_links", {}).get("next"))

            for c in cases:
                existing_map[c["id"]] = c

            logging.info(
                f"  벌크 페이지 {page_num}: {len(cases)}개 수신 "
                f"(누적 {len(existing_map)}개)"
            )
            if not cases or not has_next or len(cases) < PAGE:
                break
            offset += PAGE
            if delay:
                time.sleep(delay)

        logging.info(f"  Phase 1 완료: {len(existing_map)}개 케이스 캐시")
    else:
        logging.warning("  suite_id 감지 실패 → 전체 개별 조회 모드(Phase 2)")

    # ── Phase 2: 미매칭 TC 개별 조회 ────────────────────────────
    unmatched = [cid for cid in case_ids if cid not in existing_map]
    if unmatched:
        logging.info(f"  Phase 2: 미매칭 {len(unmatched)}개 → 개별 조회")
        for cid in unmatched:
            try:
                existing_map[cid] = get_case(cid)
            except RuntimeError as e:
                logging.warning(f"    get_case(C{cid}) 실패: {e}")
                existing_map[cid] = None
            if delay:
                time.sleep(delay * 0.5)

    matched   = sum(1 for v in existing_map.values() if v is not None)
    not_found = sum(1 for v in existing_map.values() if v is None)
    logging.info(
        f"  사전 조회 완료: 총 {len(case_ids)}개 → "
        f"매칭 {matched}개 / 없음(CREATE 대상) {not_found}개"
    )
    return existing_map


def update_case(case_id: int, payload: dict) -> dict:
    """TC 업데이트.

    v2: raw requests.post → api_post() 래퍼 사용  [v2 개선 #3·#6]
        429·timeout 자동 적용 / 실패 시 명시적 RuntimeError
    """
    r = api_post(f"update_case/{case_id}", payload)
    if r.status_code not in (200, 201):
        raise RuntimeError(
            f"update_case({case_id}) HTTP {r.status_code}: {r.text[:200]}"
        )
    return r.json()


def add_case(section_id: int, payload: dict, template_id: int = 6) -> dict:
    """신규 TC 추가.

    Args:
        section_id  : 추가할 Section ID
        payload     : TC 필드 dict
        template_id : TestRail 템플릿 ID — 고정값 6 사용
                      기존 TC의 template_id와 맞춰야 HTTP 500(refs 오류) 방지

    Notes:
        - refs=None (null) 로 전송 — empty string 대비 TestRail PHP 버그 우회율 높음
        - 기존 payload가 template_id 를 이미 포함한 경우 그 값이 우선

    v2: raw requests.post → api_post() 래퍼 사용  [v2 개선 #3·#6]
    ⚠️  5xx 자동 재시도 미적용: 중복 생성 방지 (api_post 설계 의도)
    """
    defaults: dict = {
        "template_id": template_id,
        "refs":        None,
    }
    body = {**defaults, **payload}   # payload 값 우선
    r = api_post(f"add_case/{section_id}", body)
    if r.status_code not in (200, 201):
        raise RuntimeError(
            f"add_case(section={section_id}) HTTP {r.status_code}: {r.text[:200]}"
        )
    return r.json()


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 필드 레지스트리 (config_loader.api_get + load_field_map_auto 활용)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

# Priority 맵 — build_priority_map() 호출 후 채워짐 (하드코딩 제거)
PRIORITY_MAP: dict[str, int] = {}

# API 실패 시 사용하는 fallback (순위 기반: rank1=highest, rank4=lowest)
# ※ 실제 TestRail 인스턴스 ID와 다를 수 있으므로 API 성공 시에만 이 값이 사용되지 않음
_PRIORITY_FALLBACK: dict[str, int] = {
    "highest": 4, "critical": 4, "p1": 4,
    "high":    3, "p2": 3,
    "medium":  2, "low": 2,    "p3": 2,   # Low → P3
    "lowest":  1,              "p4": 1,
}

# 순위별 일반 용어 별칭 (P-number 기준 정렬 시 rank1=P1=최고 우선순위)
# CSV 에서 'Highest', 'High', 'Low' 등 일반 용어를 쓸 경우 자동 매핑
# ※ 사용자 지정 매핑: Highest→P1, High→P2, Low→P3
_RANK_ALIASES: list[list[str]] = [
    ["highest", "critical"],   # rank 1 (P1 = 최고 우선순위)
    ["high"],                  # rank 2 (P2)
    ["medium", "low"],         # rank 3 (P3) ← 'low' 는 P3 매핑
    ["lowest"],                # rank 4 (P4 = 최저 우선순위)
]


def build_priority_map() -> dict[str, int]:
    """
    GET /api/v2/get_priorities 로 실제 TestRail priority {name_lower: id} 맵 반환.

    3단계 키 생성:
        1) 전체 이름 (소문자)         'p1 - must test' → id
        2) 짧은 prefix               'p1'             → id
        3) 순위 기반 일반 용어 별칭   'highest'        → id  (P1 기준)

    API 실패 시 _PRIORITY_FALLBACK 사용.
    """
    try:
        result = api_get("get_priorities")
        priorities = result if isinstance(result, list) else []
        if priorities:
            # 1) 전체 이름 맵
            pmap: dict[str, int] = {p["name"].lower(): p["id"] for p in priorities}

            # 2) 짧은 prefix ("p1 - must test" → "p1")
            for p in priorities:
                short = p["name"].lower().split(" - ")[0].strip()
                pmap.setdefault(short, p["id"])

            # 3) 순위 기반 별칭 — P-number 정렬(오름차순)로 순위 결정
            #    예: [(1,id4),(2,id3),(3,id2),(4,id1)] → rank1='highest', rank4='low'
            p_numbered: list[tuple[int, int]] = []
            for p in priorities:
                short = p["name"].lower().split(" - ")[0].strip()
                m = _re.match(r'^p(\d+)$', short)
                if m:
                    p_numbered.append((int(m.group(1)), p["id"]))
            p_numbered.sort()   # P-number 오름차순 = 높은 우선순위부터

            for rank_idx, (pnum, pid) in enumerate(p_numbered):
                if rank_idx < len(_RANK_ALIASES):
                    for alias in _RANK_ALIASES[rank_idx]:
                        pmap.setdefault(alias, pid)
                        logging.debug(f"  Priority alias: '{alias}' → P{pnum} (id={pid})")

            logging.info(
                "Priority 맵 로드 완료: "
                + ", ".join(f"'{k}'={v}" for k, v in sorted(pmap.items(), key=lambda x: x[1]))
            )
            return pmap
    except Exception as e:
        logging.warning(f"get_priorities 조회 실패: {e} — fallback 사용")
    logging.warning(f"Priority fallback 사용: {_PRIORITY_FALLBACK}")
    return dict(_PRIORITY_FALLBACK)

MULTISELECT_TYPE_ID = 12

# ──────────────────────────────────────────────────────────────────────
# CSV 컬럼 → TestRail system_name 직접 매핑 (keyword 탐색 미사용)
#
# | CSV 헤더        | TestRail system_name                          |
# |-----------------|-----------------------------------------------|
# | Title           | title                                         |
# | Model           | custom_case_custom_model       (multiselect)  |
# | Lock_Type       | custom_case_custom_lock_type   (multiselect)  |
# | Operating Mode  | custom_case_custom_operating_mode (multiselect)|
# | Module          | custom_case_custom_module      (multiselect)  |
# | Priority        | priority_id                                   |
# | Edge Case       | custom_case_custom_edge_case   (text)         |
# | Checkpoint      | custom_case_custom_check_point (text)         |
# | Specification   | custom_case_custom_specification (text)       |
# | Korean Step     | custom_case_custom_korean_step (text)         |
# | Steps           | custom_steps                   (text/steps)  |
# | Korean Result   | custom_case_custom_korean_expected_result (text)|
# | Expected Result | custom_expected                (text)         |
# ──────────────────────────────────────────────────────────────────────
CSV_DISCOVERY: dict[str, dict] = {
    "Title":           {"type": "standard",    "system_name": "title"},
    "Priority":        {"type": "priority",    "system_name": "priority_id"},
    # ── HTML/Rich Text 에디터 필드 ────────────────────────────────────────
    # TestRail 이 HTML 포맷(is_converted=1)으로 저장하는 필드.
    # plain text 로 보내면 <p> 한 블록으로 감싸져 줄바꿈 소실 → html_text 타입 사용.
    # _text_to_html() 이 \n → <br />, 단락 → <p>...</p> 변환 수행.
    "Steps":           {"type": "html_text",   "system_name": "custom_steps"},
    "Expected Result": {"type": "html_text",   "system_name": "custom_expected"},
    "Checkpoint":      {"type": "html_text",   "system_name": "custom_case_custom_check_point"},
    "Specification":   {"type": "html_text",   "system_name": "custom_case_custom_specification"},
    "Korean Result":   {"type": "html_text",   "system_name": "custom_case_custom_korean_expected_result"},
    # ── Plain Text → HTML 변환 필드 ──────────────────────────────────────
    # snapshot 분석 결과: plain text(\n)로 저장 시 TestRail Rich Text 렌더러가
    # 첫 번째 줄만 들여쓰기처럼 표시하는 현상 확인 (2026-04-30).
    # HTML 포맷(<p>...<br />...</p>)으로 전송 시 다른 html_text 필드와 동일하게
    # 좌측 정렬 렌더링 → html_text 타입으로 변경.
    "Korean Step":     {"type": "html_text",   "system_name": "custom_case_custom_korean_step"},
    # ── 메타 필드 ────────────────────────────────────────────────────────
    "Model":           {"type": "multiselect", "system_name": "custom_case_custom_model"},
    "Lock_Type":       {"type": "multiselect", "system_name": "custom_case_custom_lock_type"},
    "Operating Mode":  {"type": "multiselect", "system_name": "custom_case_custom_operating_mode"},
    "Module":          {"type": "multiselect", "system_name": "custom_case_custom_module"},
    "Edge Case":       {"type": "dropdown",    "system_name": "custom_case_custom_edge_case"},
}


def _parse_ms_items(field_def: dict) -> dict[int, str]:
    """Multi-select 필드 정의 → {id: name}."""
    try:
        raw = field_def["configs"][0]["options"].get("items", "")
        result: dict[int, str] = {}
        for line in raw.strip().split("\n"):
            line = line.strip()
            if "," in line:
                idx, name = line.split(",", 1)
                result[int(idx.strip())] = name.strip()
        return result
    except Exception:
        return {}


def _rev_map(id_name: dict[int, str]) -> dict[str, int]:
    return {v.lower(): k for k, v in id_name.items()}


def build_field_registry(case_fields: list) -> dict[str, dict]:
    """
    CSV_DISCOVERY 의 system_name 을 직접 사용하여 레지스트리 구성.

    - standard / priority / text : system_name 그대로 등록
    - multiselect                : case_fields 에서 system_name 으로 매칭,
                                   옵션 ID 맵(id_map / rev_map) 추출

    읽기(api_get)만 사용 — 쓰기 없음.
    """
    # system_name → field_def 인덱스
    field_by_sname: dict[str, dict] = {
        f.get("system_name", ""): f for f in case_fields
    }

    registry: dict[str, dict] = {}

    for col, strategy in CSV_DISCOVERY.items():
        ftype = strategy["type"]
        sname = strategy["system_name"]

        if ftype in ("standard", "priority", "text", "html_text"):
            registry[col] = {"system_name": sname, "type": ftype}

        elif ftype in ("multiselect", "dropdown"):
            # multiselect : 복수 정수 ID 리스트 전송
            # dropdown    : 단일 정수 ID 전송 (TestRail type_id=6)
            field_def = field_by_sname.get(sname)
            if field_def:
                id_map = _parse_ms_items(field_def)
                if id_map:
                    registry[col] = {
                        "system_name": sname,
                        "type":        ftype,
                        "id_map":      id_map,
                        "rev_map":     _rev_map(id_map),
                    }
                else:
                    logging.warning(
                        f"[옵션 없음] '{col}' system_name='{sname}' "
                        f"— {ftype} 옵션 파싱 결과 0건, SKIP"
                    )
            else:
                logging.warning(
                    f"[필드 미발견] '{col}' system_name='{sname}' "
                    f"— get_case_fields 응답에 없음, SKIP\n"
                    f"             (--show-all-fields 로 전체 필드 목록 확인 가능)"
                )

    found = len(registry)
    total = len(CSV_DISCOVERY)
    logging.info(f"필드 레지스트리 구성 완료: {found}/{total}개 매핑 성공")
    return registry


def _print_all_fields(case_fields: list) -> None:
    """
    get_case_fields 전체 원시 결과 출력.
    필드 탐색 실패 시 system_name / label / type_id 를 확인하는 진단용.
    """
    w = 80
    TYPE_NAME = {
        1: "String", 2: "Integer", 3: "Text", 4: "URL", 5: "Checkbox",
        6: "Dropdown", 7: "User", 8: "Date", 9: "Milestone", 10: "Steps",
        12: "Multi-select",
    }
    print(f"\n{'='*w}")
    print(f"  TestRail get_case_fields 전체 목록  ({len(case_fields)}개)")
    print(f"{'='*w}")
    print(f"  {'system_name':<35} {'label':<28} type_id(name)")
    print(f"  {'-'*35} {'-'*28} {'-'*18}")
    for f in sorted(case_fields, key=lambda x: x.get("system_name", "")):
        sname  = f.get("system_name", "")
        label  = f.get("label", "")
        tid    = f.get("type_id", "?")
        tname  = TYPE_NAME.get(tid, f"type_{tid}")
        print(f"  {sname:<35} {label:<28} {tid}({tname})")
    print(f"{'='*w}")
    print()
    print("  ▶ Steps/Expected Result 탐색 실패 시:")
    print("    → system_name 또는 label에 'step'/'expected' 포함 여부 확인")
    print("    → type_id=10(Steps) 필드는 아래 CSV_DISCOVERY 에서 type='steps' 로 지정 필요")
    print()
    print("  ▶ 한국어 커스텀 필드 탐색 실패 시:")
    print("    → label이 한국어인 경우 keyword를 한국어로 변경하거나 system_name 직접 지정")
    print(f"{'='*w}\n")


def print_registry(registry: dict[str, dict]) -> None:
    w = 70
    print(f"\n{'='*w}")
    print("  발견된 필드 레지스트리  (config_loader.api_get 기반)")
    print(f"{'='*w}")
    print(f"  {'CSV 컬럼':<22} {'system_name':<42} {'type'}")
    print(f"  {'-'*22} {'-'*42} {'-'*14}")
    for col, info in registry.items():
        sname = info.get("system_name", "(미발견)")
        ftype = info.get("type", "?")
        note  = f"  [{len(info.get('id_map', {}))}개 옵션]" if ftype in ("multiselect", "dropdown") else ""
        print(f"  {col:<22} {sname:<42} {ftype}{note}")
    print(f"{'='*w}\n")


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# CSV 행 → TestRail 페이로드 변환
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 정규화 정책 — Option C (No Normalization / WYSIWYG)
#
#  ┌─ 쓰기용 (_normalize_for_write) ─────────────────────────────┐
#  │  CSV 셀 내용을 그대로 TestRail 에 저장                        │
#  │  - \r\n → \n 변환만 수행 (Windows CSV 줄바꿈 호환)           │
#  │  - 공백/들여쓰기/빈 줄 등 일체 변환 없음                      │
#  │  → CSV 에 적힌 내용 = TestRail 에 저장되는 내용              │
#  └──────────────────────────────────────────────────────────────┘
#
#  ┌─ 비교용 (_normalize_for_compare) ───────────────────────────┐
#  │  has_changed() 에서만 사용 — 내용 동등성 판단 전용           │
#  │  - HTML 태그 제거 (_strip_html 선적용 — TestRail old 값)    │
#  │  - \r\n → \n 변환                                           │
#  │  - 앞/뒤 빈 줄만 제거 (TestRail 저장 시 추가되는 개행 무시) │
#  │  - 줄 끝 공백 제거 (trailing space 차이 무시)               │
#  │  - 줄 앞 공백 및 내용 일체 변환 없음                         │
#  └──────────────────────────────────────────────────────────────┘
#
#  ┌─ HTML 처리 정책 (Option A) ──────────────────────────────────┐
#  │  TestRail 에 HTML 포맷(is_converted=1)으로 저장된 케이스를  │
#  │  플레인 텍스트로 덮어쓰기.                                   │
#  │                                                              │
#  │  비교 시 : old_val(HTML) → _strip_html → 플레인 텍스트로    │
#  │            정규화 후 new_val(플레인)과 비교                   │
#  │  쓰기 시 : CSV 내용을 그대로 플레인 텍스트로 저장            │
#  │            TestRail 이 HTML → 플레인 텍스트로 자동 전환      │
#  └──────────────────────────────────────────────────────────────┘
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def _strip_html(val: str) -> str:
    """
    TestRail HTML 포맷(is_converted=1) → 플레인 텍스트 변환.
    has_changed() 비교 전용 — old_val(TestRail 저장값)에만 적용.

    변환 규칙:
      <br />, <br/>, <br>  →  \\n
      </p>                 →  \\n  (단락 끝 줄바꿈)
      나머지 HTML 태그     →  제거
      HTML 엔티티          →  원래 문자로 치환
    """
    if not val or "<" not in val:
        return val
    v = val
    v = _re.sub(r'<br\s*/?>', '\n', v, flags=_re.IGNORECASE)   # <br /> → \n
    v = _re.sub(r'</p\s*>',   '\n', v, flags=_re.IGNORECASE)   # </p>   → \n
    v = _re.sub(r'<[^>]+>',   '',   v)                          # 나머지 태그 제거
    v = (v.replace('&amp;',  '&')
          .replace('&lt;',   '<')
          .replace('&gt;',   '>')
          .replace('&nbsp;', ' ')
          .replace('&#39;',  "'")
          .replace('&quot;', '"'))
    return v


def _normalize_for_write(val: str) -> str:
    """
    Option C — CSV 셀 내용을 그대로 저장.

    ▸ \r\n → \n 변환만 수행 (Windows CSV 호환)
    ▸ 공백·들여쓰기·빈 줄 등 내용 변환 없음
    ▸ CSV 에 적힌 값 = TestRail 에 저장되는 값
    """
    if not val:
        return ""
    return "\n".join(val.splitlines())


def _text_to_html(val: str) -> str:
    """
    Plain text → TestRail Rich Text(HTML) 포맷 변환.

    csv_row_to_payload() 에서 html_text 타입 필드(Specification, Checkpoint 등)에만 적용.
    Rich Text(HTML) 에디터 필드에 플레인 텍스트를 그대로 보내면 TestRail이
    전체 내용을 <p> 한 블록으로 감싸 줄바꿈이 사라지는 문제를 방지.

    변환 규칙:
      - 이미 표준 HTML 태그 포함 시 그대로 반환 (재변환 방지)
        ※ <Handing lock_Fail> 같은 pseudo-tag 는 HTML로 간주하지 않음  [v2 Type-A 수정]
      - 모든 줄바꿈(\\n, \\n\\n 포함)을 단일 <br /> 로 변환 — 단일 <p> 블록
      - 빈 줄(\\n\\n)도 <br /> 로 처리하여 다중 <p> 생성 방지
        (다중 <p> 는 일부 TestRail 템플릿에서 태그가 그대로 노출되는 문제 발생)

    예시:
      "line1\\nline2\\n\\nline3"  → "<p>line1<br />line2<br />line3</p>\\n"
      "line1\\nline2"             → "<p>line1<br />line2</p>\\n"
      "single line"               → "<p>single line</p>\\n"
      "1) <Handing lock_Fail>\\ntext" → "<p>1) <Handing lock_Fail><br />text</p>\\n"
    """
    if not val:
        return ""
    # 표준 HTML 태그 포함 여부로 재변환 방지 판단  [v2 Type-A 수정]
    # 기존: "<" in val and ">" in val  → <Handing lock_Fail> 등 pseudo-tag 도 HTML 로 오인
    # 개선: 실제 HTML 표준 태그(p, br, b, i, u, ul, li, span 등)가 있을 때만 HTML 로 간주
    _HTML_TAG_RE = _re.compile(
        r'</?(?:p|br|b|i|u|s|strong|em|ul|ol|li|span|div|table|tr|td|th|a|h[1-6])\b',
        _re.IGNORECASE
    )
    if _HTML_TAG_RE.search(val):
        return val
    # \r\n 정규화 후 모든 줄을 단일 리스트로 수집
    lines = val.splitlines()
    # 앞뒤 빈 줄 제거
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    if not lines:
        return ""
    # 모든 줄바꿈(빈 줄 포함) → <br /> — 단일 <p> 블록으로 감싸기
    inner = '<br />'.join(lines)
    return f'<p>{inner}</p>\n'


def _normalize_for_compare(val: str) -> str:
    """
    Option C — 비교용 최소 정규화. has_changed() 전용.

    ▸ \xa0 → 일반 공백 변환  [v2 Type-B 수정]
        TestRail 리치 텍스트 에디터가 연속 공백을 NBSP(\xa0)로 자동 변환하므로
        비교 시 동일 문자로 취급해 false-positive UPDATE 방지
    ▸ \r\n → \n 변환
    ▸ 앞/뒤 빈 줄 제거 (TestRail 저장 시 추가되는 여분 개행 흡수)
    ▸ 줄 끝 공백 제거 (trailing space 차이 무시)
    ▸ 줄 앞 공백(들여쓰기) 및 내용 일체 변환 없음
    """
    if not val:
        return ""
    val = val.replace('\xa0', ' ')   # NBSP → 일반 공백  [v2 Type-B 수정]
    lines = val.splitlines()
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(line.rstrip() for line in lines)


def _rev_lookup(token: str, rev: dict[str, int], col: str) -> int | None:
    """
    rev_map에서 token 에 해당하는 ID 검색.
    1순위: 정확히 일치 (대소문자 무시)
    2순위: 전방 일치 — 'Normal' → 'Normal - Standard flow test' (TestRail 긴 라벨 대응)
    """
    key = token.lower().strip()

    # 1순위: 정확히 일치
    val = rev.get(key)
    if val is not None:
        return val

    # 2순위: rev_map 키가 token으로 시작하는 경우
    for rkey, rid in rev.items():
        if rkey.startswith(key):
            logging.debug(f"  [{col}] prefix match: {token!r} → '{rkey}' (id={rid})")
            return rid

    # 3순위: token이 rev_map 키의 앞부분(dash 기준 첫 단어)인 경우
    #         예: 'Normal' ↔ 'Normal - Standard flow test'
    for rkey, rid in rev.items():
        short = rkey.split(" - ")[0].strip()
        if short == key:
            logging.debug(f"  [{col}] short-label match: {token!r} → '{rkey}' (id={rid})")
            return rid

    logging.warning(
        f"  [{col}] 알 수 없는 값 {token!r} — 건너뜀\n"
        f"          유효 값: {list(rev.keys())}"
    )
    return None


def _ms_to_ids(raw: str, rev: dict[str, int], col: str) -> list[int]:
    ids: list[int] = []
    for token in [t.strip() for t in raw.replace("\n", ",").split(",") if t.strip()]:
        matched = _rev_lookup(token, rev, col)
        if matched is not None:
            ids.append(matched)
    return ids


def csv_row_to_payload(row: dict, registry: dict[str, dict]) -> dict:
    # 대소문자 무관 조회를 위해 row 키를 소문자로 정규화한 맵 생성
    row_lower = {k.lower(): v for k, v in row.items()}
    payload: dict = {}
    for col, info in registry.items():
        # 1순위: 원본 키 그대로, 2순위: 소문자 정규화 키
        raw = row.get(col, row_lower.get(col.lower(), "")).strip()
        ftype = info["type"]
        sname = info["system_name"]

        if not raw:
            # 빈 셀 처리:
            #   text/html_text  → "" 로 payload 포함 → TestRail 필드 비우기
            #   multiselect     → [] 로 payload 포함 → 선택 항목 전체 해제
            #   dropdown        → None 으로 payload 포함 → 선택 해제
            #   standard        → SKIP (Title 등 필수 필드 의도치 않은 초기화 방지)
            #   priority        → SKIP (의도치 않은 초기화 방지)
            if ftype in ("text", "html_text"):
                payload[sname] = ""
            elif ftype == "multiselect":
                payload[sname] = []
            elif ftype == "dropdown":
                payload[sname] = None
            continue

        if ftype in ("standard", "text"):
            payload[sname] = _normalize_for_write(raw)   # 줄 앞 공백 보존
        elif ftype == "html_text":
            payload[sname] = _text_to_html(raw)          # \n → <br />, <p> 단락 감싸기
        elif ftype == "priority":
            mapped = PRIORITY_MAP.get(raw.lower())
            if mapped:
                payload[sname] = mapped
            else:
                logging.warning(f"  알 수 없는 Priority {raw!r} — 건너뜀")
        elif ftype == "multiselect":
            ids = _ms_to_ids(raw, info["rev_map"], col)
            if ids:
                payload[sname] = ids
        elif ftype == "dropdown":
            # 단일 텍스트 → 단일 정수 ID (TestRail Dropdown 필드)
            val = _rev_lookup(raw, info["rev_map"], col)
            if val is not None:
                payload[sname] = val
    return payload


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 변경 감지
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
def has_changed(existing: dict, payload: dict) -> tuple[bool, dict]:
    diff: dict = {}
    for key, new_val in payload.items():
        old_val = existing.get(key)
        if isinstance(new_val, list):
            # multiselect: [] = 전체 해제 포함 비교
            if set(old_val or []) != set(new_val):
                diff[key] = {"old": sorted(old_val or []), "new": sorted(new_val)}
        elif new_val is None:
            # dropdown/None: 초기화 요청 — old가 None/빈값이면 SKIP, 아니면 UPDATE
            old_is_empty = old_val is None or old_val == "" or old_val == 0
            if not old_is_empty:
                diff[key] = {"old": old_val, "new": None}
        elif isinstance(new_val, int):
            if old_val != new_val:
                diff[key] = {"old": old_val, "new": new_val}
        else:
            # ┌─ 비교용 정규화 — _normalize_for_compare 양쪽 적용 ────────────┐
            # │  목적 1: \r\n vs \n false-positive 차단                      │
            # │    old=' [Keypad]\r\nOK'  new=' [Keypad]\nOK'  → SKIP ✓     │
            # │                                                               │
            # │  목적 2: 앞뒤 빈 줄 차이 false-positive 차단                  │
            # │    old='\n\ntext'  new='text'  → SAME → SKIP ✓              │
            # │                                                               │
            # │  목적 3: HTML → 플레인 텍스트 변환 (양쪽 모두 적용)          │
            # │    old='<p>text<br /> [Keypad]</p>'                          │
            # │    → _strip_html → 'text\n [Keypad]'                        │
            # │    new='<p>text<br /> [Keypad]</p>' (html_text 필드)         │
            # │    → _strip_html → 'text\n [Keypad]'                        │
            # │    → _normalize_for_compare 양쪽 동일 → SKIP ✓              │
            # │                                                               │
            # │  ※ new_val 도 _strip_html 적용:                             │
            # │     html_text 타입 필드는 payload에 HTML이 담기므로          │
            # │     비교 시 동일하게 플레인 텍스트로 변환 후 비교해야        │
            # │     false-positive UPDATE 방지 가능                          │
            # │                                                               │
            # │  목적 4: 포맷 마이그레이션 감지 (plain text → HTML)          │
            # │    old = 'line1\nline2'  (TestRail에 plain text로 저장됨)    │
            # │    new = '<p>line1<br />line2</p>' (html_text 필드 업데이트) │
            # │    내용은 같지만 포맷이 다름 → 반드시 UPDATE 해야 함         │
            # │    _strip_html 이 <br/>→\n 변환하므로 내용 비교 시 SKIP됨   │
            # │    → old에 HTML 태그 없고 new에 있으면 포맷 변경으로 판단   │
            # └───────────────────────────────────────────────────────────────┘
            old_has_html = "<" in str(old_val or "")
            new_has_html = "<" in str(new_val or "")
            if not old_has_html and new_has_html and new_val:
                # 포맷 마이그레이션: old = plain text, new = HTML
                # 내용 비교 없이 UPDATE 확정 (plain → HTML 형식 교정)
                old_stripped = str(old_val or "")
                diff[key] = {"old": old_stripped[:100], "new": str(new_val)[:100]}
            else:
                old_stripped = _strip_html(str(old_val or ""))   # HTML → 플레인 텍스트
                new_stripped = _strip_html(str(new_val))          # html_text 필드도 스트립
                old_norm = _normalize_for_compare(old_stripped)
                new_norm = _normalize_for_compare(new_stripped)
                if old_norm != new_norm:
                    diff[key] = {"old": old_stripped[:100], "new": str(new_val)[:100]}
    return bool(diff), diff


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 결과 집계
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
@dataclass
class SyncResult:
    updated: list[str]  = field(default_factory=list)
    created: list[str]  = field(default_factory=list)
    skipped: list[str]  = field(default_factory=list)
    failed:  list[dict] = field(default_factory=list)
    # per-case 변경 상세: [{id, title, diff: {field_key: {old, new}}}]
    changes: list[dict] = field(default_factory=list)

    def summary(self) -> str:
        return (f"[결과] UPDATED={len(self.updated)}  "
                f"CREATED={len(self.created)}  "
                f"SKIPPED={len(self.skipped)}  "
                f"FAILED={len(self.failed)}")


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 메인 동기화
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# [v2 개선 #7] _detect_template_id() 삭제 — template_id=6 하드코딩으로 고정,
#              호출부 0곳 확인 후 dead code 제거


def _read_csv_rows(csv_path: Path) -> list[dict]:
    """
    CSV 파일을 읽어 행 리스트 반환.

    인코딩 자동 감지 순서:
        1) UTF-8-SIG  — NUL 문자 없으면 그대로 사용
        2) UTF-16     — Excel이 'Unicode Text'로 저장한 경우
        3) Fallback   — UTF-8로 읽되 NUL 문자(\x00)를 제거 후 파싱

    UTF-16 파일을 UTF-8로 읽으면 모든 ASCII 문자 사이에 \x00 이 삽입되어
    _csv.Error: line contains NUL 발생 및 셀 값 오염(앞뒤 공백 등) 원인이 됨.
    """
    import io

    encodings = [("utf-8-sig", False), ("utf-16", False)]

    for enc, _strip_nul in encodings:
        try:
            with open(csv_path, encoding=enc, newline="") as f:
                content = f.read()
            if '\x00' in content:
                logging.debug(f"  인코딩 '{enc}': NUL 문자 발견 → 다음 인코딩 시도")
                continue
            rows = list(csv.DictReader(io.StringIO(content)))
            logging.info(f"CSV 인코딩: {enc}  ({len(rows)}행 파싱 성공)")
            return rows
        except (UnicodeDecodeError, UnicodeError):
            logging.debug(f"  인코딩 '{enc}': 디코딩 실패 → 다음 시도")
            continue
        except csv.Error as e:
            logging.debug(f"  인코딩 '{enc}': CSV 파싱 오류 ({e}) → 다음 시도")
            continue

    # Fallback: UTF-8-SIG로 읽되 NUL 문자 제거
    logging.warning(
        f"UTF-8/UTF-16 모두 실패. NUL 문자 제거 후 재시도: {csv_path.name}"
    )
    with open(csv_path, encoding="utf-8-sig", errors="replace", newline="") as f:
        content = f.read().replace('\x00', '')
    rows = list(csv.DictReader(io.StringIO(content)))
    logging.info(f"CSV (NUL 제거 fallback): {len(rows)}행 파싱 완료")
    return rows


def sync_cases(
    csv_path:    Path,
    registry:    dict[str, dict],
    template_id: int   = 6,
    delay:       float = 0.3,
    dry_run:     bool  = False,
    verbose:     bool  = False,
) -> SyncResult:
    result = SyncResult()

    # Section 맵은 CREATE 행이 처음 나타날 때 1회만 로드 (Lazy)
    _section_map: dict[str, int] | None = None

    def _get_section_map() -> dict[str, int]:
        nonlocal _section_map
        if _section_map is None:
            logging.info("Section 맵 조회 중... (CREATE 행 발생)")
            _section_map = load_section_map()
        return _section_map

    def _resolve_section(sec_name: str) -> int | None:
        """
        CSV 의 Section 컬럼 값을 section_id(int) 로 변환.

        처리 순서:
            1) 숫자 값  → section_id 직접 사용 (예: '2138691')
            2) 문자 값  → Section 이름 맵에서 탐색 (대소문자 무시)

        반환: section_id(int) 또는 None(찾지 못한 경우)
        """
        if not sec_name:
            return None
        if sec_name.isdigit():
            sid = int(sec_name)
            logging.info(f"Section 숫자 ID 직접 사용: {sid}")
            return sid
        return _get_section_map().get(sec_name.lower())

    all_rows = _read_csv_rows(csv_path)

    # 완전 빈 행 사전 제거 (Excel 저장 시 생성되는 빈 셀 행 제외)
    rows = [r for r in all_rows if any(v.strip() for v in r.values())]
    dropped = len(all_rows) - len(rows)
    if dropped:
        logging.info(f"빈 행 {dropped}건 제거  ({len(all_rows)}→{len(rows)}행)")

    total = len(rows)
    logging.info(f"CSV 로드 완료: {total}행  |  dry_run={dry_run}")

    # ── 사전 벌크 조회 (2-Phase Hybrid) ──────────────────────────
    # CREATE 대상(ID 없음/헤더행)을 제외한 유효 케이스 ID 목록 구성
    valid_ids: list[int] = []
    for r in rows:
        rid = r.get("ID", "").strip()
        if not rid or rid.lower() == "id":
            continue
        numeric = rid.lstrip("Cc")
        if numeric.isdigit():
            valid_ids.append(int(numeric))

    logging.info(f"사전 벌크 조회 시작: {len(valid_ids)}개 ID (CREATE 제외)")
    existing_map = _bulk_fetch_existing(valid_ids, delay=delay)
    logging.info("=" * 65)

    for idx, row in enumerate(rows, start=1):
        raw_id = row.get("ID", "").strip()
        title  = row.get("Title", "").strip() or f"(no title) row={idx}"

        # ── 2행 헤더 자동 스킵 ────────────────────────────────────
        # TestRail CSV export 시 1행=표시명, 2행=system_name 구조인 경우
        # DictReader가 2행(id, title, custom_...)을 데이터로 읽음
        if raw_id.lower() == "id" and title.lower() == "title":
            logging.warning(f"[{idx:>3}/{total}] system_name 헤더행 감지 → SKIP (ID='{raw_id}')")
            continue
        label  = f"[{idx:>3}/{total}] {raw_id or 'NEW':>12} | {title[:50]}"

        payload = csv_row_to_payload(row, registry)
        if not payload:
            logging.warning(f"{label} → 페이로드 비어있음, SKIP")
            result.skipped.append(raw_id or f"row_{idx}")
            continue

        # ── ID 없음 → CREATE ──────────────────────────────────────
        if not raw_id:
            sec_name = row.get("Section", "").strip()
            sec_id   = _resolve_section(sec_name)

            if not sec_id:
                logging.error(
                    f"{label} → Section '{sec_name}' 을 TestRail에서 찾을 수 없음, SKIP\n"
                    f"             숫자 ID 직접 입력 또는 --show-sections 로 유효 목록 확인"
                )
                result.failed.append({"row": idx, "title": title,
                                       "error": f"Section '{sec_name}' 없음"})
                continue

            if dry_run:
                logging.info(
                    f"{label} → [DRY-RUN] CREATE 예정  "
                    f"section='{sec_name}'(id={sec_id})  keys={list(payload.keys())}"
                )
                result.created.append("(dry-run)")
            else:
                try:
                    resp   = add_case(sec_id, payload, template_id=template_id)
                    new_id = f"C{resp.get('id', '?')}"
                    logging.info(
                        f"{label} → CREATE 완료 → {new_id}  "
                        f"(section='{sec_name}', id={sec_id})"
                    )
                    result.created.append(new_id)
                except Exception as e:
                    logging.error(f"{label} → CREATE 실패: {e}")
                    result.failed.append({"row": idx, "title": title, "error": str(e)})
            continue

        # ── ID → 숫자 파싱 ────────────────────────────────────────
        numeric = raw_id.lstrip("Cc")
        if not numeric.isdigit():
            logging.error(f"{label} → ID 파싱 불가 {raw_id!r}, SKIP")
            result.failed.append({"row": idx, "id": raw_id, "error": "ID 파싱 불가"})
            continue
        case_id = int(numeric)

        # ── 기존 TC 조회 (벌크 캐시) ─────────────────────────────
        # _bulk_fetch_existing() 에서 Phase 1(벌크) + Phase 2(미매칭 개별)로
        # 사전 수집한 캐시에서 조회 — 이 시점에서 추가 API 호출 없음.
        # None = 404(TC 없음) → 아래 CREATE fallback 으로 처리됨.
        existing = existing_map.get(case_id)

        # ── 404 → CREATE fallback ─────────────────────────────────
        if existing is None:
            logging.warning(f"{label} → 404. CREATE fallback")
            sec_name = row.get("Section", "").strip()
            sec_id   = _resolve_section(sec_name)
            if not sec_id:
                logging.error(
                    f"{label} → Section '{sec_name}' 없음, SKIP  "
                    f"(숫자 ID 직접 입력 또는 --show-sections 로 유효 목록 확인)"
                )
                result.failed.append({"row": idx, "id": raw_id,
                                       "error": f"Section '{sec_name}' 없음"})
                continue
            if dry_run:
                logging.info(f"{label} → [DRY-RUN] CREATE 예정 (404 fallback)  "
                             f"section='{sec_name}'(id={sec_id})")
                result.created.append("(dry-run)")
            else:
                try:
                    resp   = add_case(sec_id, payload, template_id=template_id)
                    new_id = f"C{resp.get('id', '?')}"
                    logging.info(f"{label} → CREATE(fallback) → {new_id}  (section='{sec_name}')")
                    result.created.append(new_id)
                except Exception as e:
                    logging.error(f"{label} → CREATE(fallback) 실패: {e}")
                    result.failed.append({"row": idx, "id": raw_id, "error": str(e)})
            time.sleep(delay)
            continue

        # ── 변경 감지 ─────────────────────────────────────────────
        changed, diff = has_changed(existing, payload)
        if not changed:
            if verbose:
                logging.info(f"{label} → SKIP (변경 없음)")
            result.skipped.append(raw_id)
            continue

        # ── DRY-RUN: 변경 내역만 출력 (API 쓰기 미호출) ─────────────
        if dry_run:
            logging.info(
                f"{label} → [DRY-RUN] UPDATE 예정  변경={list(diff.keys())}"
            )
            for fname, v in diff.items():
                logging.info(f"    {fname}: {repr(v['old'])[:80]} → {repr(v['new'])[:80]}")
            result.updated.append(raw_id)
            result.changes.append({
                "id":    raw_id,
                "title": title,
                "diff":  diff,
            })
            continue

        # ── UPDATE (쓰기) — 변경된 필드만 선택 전송 ─────────────────
        # payload 전체가 아닌 diff 에 포함된 키만 전송.
        # → TestRail 이 unchanged 필드를 '\r\n vs \n' 차이로 history에 기록하는 문제 방지
        update_payload = {key: payload[key] for key in diff if key in payload}
        try:
            update_case(case_id, update_payload)
            logging.info(f"{label} → UPDATE 완료  변경={list(diff.keys())}")
            for fname, v in diff.items():
                logging.debug(f"    {fname}: {v['old']!r} → {v['new']!r}")
            result.updated.append(raw_id)
            # History 리포트용: per-case 변경 내역 저장
            result.changes.append({
                "id":    raw_id,
                "title": title,
                "diff":  diff,   # {system_name: {"old": ..., "new": ...}}
            })
        except Exception as e:
            logging.error(f"{label} → UPDATE 실패: {e}")
            result.failed.append({"row": idx, "id": raw_id, "error": str(e)})

        time.sleep(delay)

    return result


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# History 리포트 생성 (TXT)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
def write_history_report(
    result:    SyncResult,
    registry:  dict[str, dict],
    csv_path:  Path,
    run_at:    datetime,
    dry_run:   bool,
    out_path:  Path,
) -> None:
    """
    TestRail History 탭과 동일한 형식의 변경 내역 TXT 리포트 생성.

    출력 예시:
        ● C10675996 | Lock_002
          ──────────────────────────────────────────────
          ■ Korean Step
              이전 │ 1) 메뉴모드 진입
                   │ 2) Setup waiting mode 설정
              이후 │ 1) 메뉴모드 진입
                   │ 2) Setup waiting mode 설정
                   │ Test 2
    """
    # system_name → CSV 컬럼 이름 역맵
    sname_to_col: dict[str, str] = {
        info["system_name"]: col for col, info in registry.items()
    }

    W   = 62   # 구분선 너비
    SEP = "─" * W

    def _fmt_val(key: str, val) -> str:
        """필드 값을 사람이 읽기 좋은 문자열로 변환."""
        if val is None or val == "":
            return "(없음)"
        if isinstance(val, list):
            # multiselect: ID 리스트 → 이름 복원
            col  = sname_to_col.get(key, "")
            info = registry.get(col, {})
            id_map: dict[str, str] = {str(k): v for k, v in info.get("id_map", {}).items()}
            names = [id_map.get(str(i), str(i)) for i in val]
            return ", ".join(names) if names else "(없음)"
        if isinstance(val, int):
            # priority_id: 숫자 → 이름 복원 (PRIORITY_MAP 역방향)
            rev_priority = {v: k for k, v in PRIORITY_MAP.items()}
            return rev_priority.get(val, str(val))
        return str(val)

    def _multiline(text: str, prefix: str, cont_prefix: str) -> list[str]:
        """여러 줄 텍스트를 prefix/cont_prefix 붙여 라인 리스트로 변환."""
        lines = text.splitlines() or [""]
        result_lines = []
        for i, ln in enumerate(lines):
            pfx = prefix if i == 0 else cont_prefix
            result_lines.append(f"{pfx}{ln}")
        return result_lines

    lines: list[str] = []

    # ── 헤더 ──────────────────────────────────────────────────────
    lines += [
        "=" * W,
        f"  TC Update History Report",
        f"  실행 시각 : {run_at.strftime('%Y-%m-%d %H:%M:%S')}",
        f"  대상 CSV  : {csv_path.name}",
        f"  프로젝트  : {PROJECT_ID}  ({BASE_URL})",
        f"  Dry-run   : {dry_run}",
        "=" * W,
        "",
    ]

    # ── 변경 케이스 없음 ──────────────────────────────────────────
    if not result.changes:
        lines.append("  변경된 TC가 없습니다.")
        lines.append("")
    else:
        for entry in result.changes:
            case_id = entry["id"]
            title   = entry["title"]
            diff    = entry["diff"]  # {system_name: {old, new}}

            lines.append(f"● {case_id} | {title}")
            lines.append(f"  {SEP}")

            for sname, chg in diff.items():
                col_label = sname_to_col.get(sname, sname)   # 사람 가독 컬럼 이름
                old_str   = _fmt_val(sname, chg["old"])
                new_str   = _fmt_val(sname, chg["new"])

                lines.append(f"  ■ {col_label}")
                # 이전 값
                old_lines = old_str.splitlines() or ["(없음)"]
                lines += _multiline(
                    old_str,
                    prefix      = "      이전 │ ",
                    cont_prefix = "           │ ",
                )
                # 이후 값
                lines += _multiline(
                    new_str,
                    prefix      = "      이후 │ ",
                    cont_prefix = "           │ ",
                )
                lines.append("")

            lines.append("")

    # ── CREATE 목록 ───────────────────────────────────────────────
    if result.created:
        lines.append(f"[ 신규 생성 ]")
        for cid in result.created:
            lines.append(f"  + {cid}")
        lines.append("")

    # ── 실패 목록 ─────────────────────────────────────────────────
    if result.failed:
        lines.append(f"[ 실패 목록 ]")
        for item in result.failed:
            row_no = item.get("row", "?")
            fid    = item.get("id", item.get("title", "?"))
            err    = item.get("error", "")
            lines.append(f"  ✗ row={row_no}  {fid}  →  {err}")
        lines.append("")

    # ── 요약 ──────────────────────────────────────────────────────
    lines += [
        "=" * W,
        f"  요약  UPDATED={len(result.updated)}  CREATED={len(result.created)}"
        f"  SKIPPED={len(result.skipped)}  FAILED={len(result.failed)}",
        "=" * W,
        "",
    ]

    with open(out_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))

    logging.info(f"History 리포트: {out_path.resolve()}")


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 진입점
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
_STARTUP_LOG = Path(__file__).parent / "testrail_update.log"


def _setup_logging(log_path: Path, verbose: bool) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    fmt   = "%(asctime)s [%(levelname)s] %(message)s"
    logging.basicConfig(
        level    = level,
        format   = fmt,
        handlers = [
            logging.StreamHandler(sys.stdout),
            logging.FileHandler(str(log_path), encoding="utf-8"),
        ],
        force = True,
    )


def _abort(msg: str) -> None:
    """에러 메시지를 로그 파일에 기록하고 종료. Windows에서도 내용 확인 가능."""
    # 로그 파일에 반드시 기록
    try:
        with open(_STARTUP_LOG, "a", encoding="utf-8") as f:
            f.write(f"\n[{datetime.now().isoformat()}] [ERROR] {msg}\n")
    except Exception:
        pass
    print(f"\n[ERROR] {msg}", file=sys.stderr)
    print(f"        → 상세 내용: {_STARTUP_LOG}", file=sys.stderr)
    sys.exit(1)


def main() -> None:
    ap = argparse.ArgumentParser(
        description = "TestRail TC 일괄 동기화 — tc_updater",
        formatter_class = argparse.RawDescriptionHelpFormatter,
        epilog = (
            "예시:\n"
            "  python testrail_updater.py --csv Reset_wID.csv --dry-run\n"
            "  python testrail_updater.py --show-all-fields       ← 필드 탐색 실패 진단\n"
            "  python testrail_updater.py --show-fields\n"
            "  python testrail_updater.py --show-sections\n"
            "  python testrail_updater.py --csv Reset_wID.csv\n"
        ),
    )
    ap.add_argument("--csv",           default=None,                 help="입력 CSV 경로 (필수)")
    ap.add_argument("--dry-run",       action="store_true",          help="변경 내용만 출력 (API 쓰기 미호출)")
    ap.add_argument("--verbose",       action="store_true",          help="SKIP 항목도 로그 출력")
    ap.add_argument("--log",           default=str(_STARTUP_LOG),    help="로그 파일 경로")
    ap.add_argument("--delay",         type=float, default=0.3,      help="API 쓰기 호출 간격(초, 기본 0.3)")
    ap.add_argument("--show-fields",     action="store_true", help="필드 레지스트리 출력 후 종료")
    ap.add_argument("--show-sections",   action="store_true", help="Section 목록 출력 후 종료")
    ap.add_argument("--show-all-fields", action="store_true",
                    help="TestRail get_case_fields 원시 결과 전체 출력 (필드 탐색 실패 진단용)")
    args = ap.parse_args()

    # ── 로깅은 argparse 직후 즉시 설정 ────────────────────────────
    log_path = Path(args.log)
    _setup_logging(log_path, args.verbose)
    logging.info(f"testrail_updater 시작  |  {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    logging.info(f"  URL        : {BASE_URL}")
    logging.info(f"  PROJECT_ID : {PROJECT_ID}")
    logging.info(f"  .env 경로  : {_ROOT / '.env'}")

    # ── --show-* 옵션은 CSV 없어도 실행 가능 ────────────────────
    need_csv = not (args.show_fields or args.show_sections or args.show_all_fields)

    # ── CSV 경로 검증 ────────────────────────────────────────────
    # 파일명만 입력 시 스크립트와 같은 폴더(_HERE)에서 우선 탐색
    _HERE = Path(__file__).resolve().parent

    if need_csv and not args.csv:
        _abort(
            "--csv 인수가 없습니다.\n"
            "        사용법: python testrail_updater.py --csv <파일명> [옵션]\n"
            f"        CSV 파일은 스크립트와 같은 폴더에 두면 파일명만 입력 가능: {_HERE}\n"
            "        옵션 목록: python testrail_updater.py --help"
        )

    def _resolve_csv(raw: str) -> Path:
        """
        1순위: 입력값 그대로 (절대경로 or 명시적 상대경로)
        2순위: 스크립트와 같은 폴더(_HERE)에서 탐색
        """
        p = Path(raw)
        if p.is_absolute() or p.exists():
            return p
        candidate = _HERE / p
        if candidate.exists():
            return candidate
        return p   # 존재하지 않으면 원본 반환 (이후 에러 처리)

    csv_path = _resolve_csv(args.csv) if args.csv else None
    if csv_path and not csv_path.exists():
        _abort(
            f"CSV 파일을 찾을 수 없습니다: {args.csv}\n"
            f"        탐색한 경로:\n"
            f"          1) {Path(args.csv).resolve()}\n"
            f"          2) {_HERE / args.csv}"
        )

    # ── TestRail 읽기 전용 초기화 ────────────────────────────────
    try:
        logging.info("get_case_fields 조회 중...")
        case_fields = api_get("get_case_fields")
        if not isinstance(case_fields, list):
            _abort(f"get_case_fields 응답 오류: {case_fields}")

        # ── --show-all-fields: 원시 데이터 전체 출력 (진단용) ──────
        if args.show_all_fields:
            _print_all_fields(case_fields)
            return

        # Priority 맵 동적 로드 (get_priorities API 기반)
        logging.info("get_priorities 조회 중...")
        PRIORITY_MAP.update(build_priority_map())

        registry = build_field_registry(case_fields)

        if args.show_fields:
            print_registry(registry)
            return

        # template_id 고정값 6 사용 (자동 감지 불필요)
        template_id = 6
        logging.info(f"  template_id : {template_id} (CREATE 시 사용 — 고정)")

        if args.show_sections:
            section_map = load_section_map()
            print_section_map(section_map)
            return

    except RuntimeError as e:
        _abort(f"TestRail API 조회 실패: {e}")
    except Exception as e:
        _abort(f"초기화 중 예외 발생: {type(e).__name__}: {e}")

    # ── 동기화 실행 ──────────────────────────────────────────────
    logging.info("=" * 65)
    logging.info(f"  CSV        : {csv_path.resolve()}")
    logging.info(f"  감지 필드  : {len(registry)}개")
    logging.info(f"  Dry-run    : {args.dry_run}")
    logging.info(f"  Section 맵 : CREATE 행 발생 시 자동 로드")
    logging.info("=" * 65)

    try:
        result = sync_cases(
            csv_path    = csv_path,
            registry    = registry,
            template_id = template_id,
            delay       = args.delay,
            dry_run     = args.dry_run,
            verbose     = args.verbose,
        )
    except Exception as e:
        _abort(f"sync_cases 실행 중 예외: {type(e).__name__}: {e}")

    logging.info("=" * 65)
    logging.info(result.summary())

    if result.failed:
        logging.warning(f"실패 목록 ({len(result.failed)}건):")
        for item in result.failed:
            logging.warning(f"  {item}")

    run_at = datetime.now()

    # ── JSON 결과 리포트 ─────────────────────────────────────────
    report = Path(args.log).with_suffix(".report.json")
    with open(report, "w", encoding="utf-8") as rp:
        rp.truncate(0)
        json.dump({
            "run_at":   run_at.isoformat(),
            "dry_run":  args.dry_run,
            "base_url": BASE_URL,
            "project":  PROJECT_ID,
            "summary":  {
                "updated": len(result.updated),
                "created": len(result.created),
                "skipped": len(result.skipped),
                "failed":  len(result.failed),
            },
            "field_registry": {
                col: {k: v for k, v in info.items() if k != "rev_map"}
                for col, info in registry.items()
            },
            "updated": result.updated,
            "created": result.created,
            "failed":  result.failed,
            # per-case 변경 상세 (old 값은 최대 300자 저장)
            "changes": [
                {
                    "id":    c["id"],
                    "title": c["title"],
                    "diff": {
                        k: {"old": str(v["old"])[:300], "new": str(v["new"])[:300]}
                        for k, v in c["diff"].items()
                    },
                }
                for c in result.changes
            ],
        }, rp, ensure_ascii=False, indent=2)
    logging.info(f"결과 리포트: {report.resolve()}")

    # ── TXT History 리포트 ───────────────────────────────────────
    history_path = Path(args.log).with_suffix(".history.txt")
    write_history_report(
        result   = result,
        registry = registry,
        csv_path = csv_path,
        run_at   = run_at,
        dry_run  = args.dry_run,
        out_path = history_path,
    )


if __name__ == "__main__":
    main()
