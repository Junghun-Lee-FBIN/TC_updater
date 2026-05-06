"""
inspect_custom_fields.py
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
TestRail 프로젝트의 커스텀 필드 및 템플릿 정보 조회.

조회 항목:
    1) 프로젝트에 적용된 커스텀 필드 목록 (get_case_fields)
       - system_name, label, type_id, 허용 가능한 옵션 값
    2) 프로젝트 템플릿 목록 (get_templates)
       - id, name — template_id=6 의 실제 이름 확인용

사용법:
    cd C:\\Users\\ljunghun\\Desktop\\Run_Creator\\tc_updater
    python inspect_custom_fields.py
    python inspect_custom_fields.py --raw          # JSON raw 덤프 포함
    python inspect_custom_fields.py --field Steps  # 특정 필드 상세 출력
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_ROOT = _HERE.parent.parent  # Run_Creator (v2→tc_updater→Run_Creator)  [v2 개선]

sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_HERE))   # v2/config_loader.py 우선 사용  [v2 개선]

from dotenv import load_dotenv
load_dotenv(_ROOT / ".env")

from config_loader import api_get, PROJECT_ID

# ── 필드 type_id → 이름 매핑 ─────────────────────────────────────────
FIELD_TYPE = {
    1:  "String",
    2:  "Integer",
    3:  "Text",
    4:  "URL",
    5:  "Checkbox",
    6:  "Dropdown",
    7:  "User",
    8:  "Date",
    9:  "Milestone",
    10: "Steps",
    12: "Multi-select",
}

W = 72


def _hr(ch="─"):
    print(ch * W)


def _section(title: str):
    print(f"\n{'='*W}")
    print(f"  {title}")
    print(f"{'='*W}")


def fetch_case_fields() -> list[dict]:
    """get_case_fields API — 프로젝트 커스텀 필드 전체 반환."""
    raw = api_get("get_case_fields")
    if isinstance(raw, list):
        return raw
    return raw.get("case_fields", [])


def fetch_templates() -> list[dict]:
    """get_templates/{project_id} API — 프로젝트 템플릿 목록 반환."""
    raw = api_get(f"get_templates/{PROJECT_ID}")
    if isinstance(raw, list):
        return raw
    return raw.get("templates", [])


def is_project_field(field: dict) -> bool:
    """해당 필드가 현재 프로젝트에 적용됐는지 확인."""
    configs = field.get("configs", [])
    if not configs:
        return True  # 전역 필드
    for cfg in configs:
        ctx = cfg.get("context", {})
        # is_global=True 이거나 project_ids에 현재 프로젝트 포함
        if ctx.get("is_global"):
            return True
        if PROJECT_ID in (ctx.get("project_ids") or []):
            return True
    return False


def print_fields(fields: list[dict], show_raw: bool, filter_name: str | None):
    _section(f"커스텀 필드 목록  (프로젝트 ID: {PROJECT_ID})")

    target = [f for f in fields if is_project_field(f)]
    print(f"  총 {len(target)}개 필드 (전체 {len(fields)}개 중 프로젝트 적용 필드)\n")

    for f in sorted(target, key=lambda x: x.get("label", "")):
        label       = f.get("label", "")
        system_name = f.get("system_name", "")
        type_id     = f.get("type_id", 0)
        type_name   = FIELD_TYPE.get(type_id, f"unknown({type_id})")
        desc        = f.get("description", "") or ""
        is_required = f.get("is_required", False)

        # 필터
        if filter_name and filter_name.lower() not in label.lower() \
                       and filter_name.lower() not in system_name.lower():
            continue

        _hr()
        print(f"  [{label}]")
        print(f"    system_name : {system_name}")
        print(f"    type        : {type_id} — {type_name}"
              + ("  ★ rich text" if type_id in (3, 10) else ""))
        print(f"    required    : {is_required}")
        if desc:
            print(f"    description : {desc[:80]}")

        # configs 내 허용 값(옵션) 출력
        for cfg in f.get("configs", []):
            opts = cfg.get("options", {})
            # Dropdown / Multi-select 허용 값
            items_raw = opts.get("items", "")
            if items_raw:
                lines = [l.strip() for l in str(items_raw).splitlines() if l.strip()]
                print(f"    options ({len(lines)}개):")
                for line in lines[:20]:
                    print(f"      {line}")
                if len(lines) > 20:
                    print(f"      ... 외 {len(lines)-20}개")

            # default value
            default = opts.get("default_value", "")
            if default:
                print(f"    default     : {default}")

        if show_raw:
            print(f"    [raw JSON]")
            print("    " + json.dumps(f, ensure_ascii=False, indent=2)
                  .replace("\n", "\n    ")[:800])

    _hr("─")


def print_templates(templates: list[dict]):
    _section("템플릿 목록")
    if not templates:
        print("  ⚠ 템플릿 정보를 가져올 수 없습니다 (API 권한 부족 가능).")
        return

    print(f"  {'ID':>4}  {'이름':<40}  {'is_default'}")
    _hr()
    for t in sorted(templates, key=lambda x: x.get("id", 0)):
        tid     = t.get("id", "?")
        name    = t.get("name", "")
        default = "✅" if t.get("is_default") else ""
        marker  = "  ← 현재 updater 고정값" if tid == 6 else ""
        print(f"  {tid:>4}  {name:<40}  {default}{marker}")
    _hr("─")


def main():
    ap = argparse.ArgumentParser(description="TestRail 커스텀 필드 및 템플릿 조회")
    ap.add_argument("--raw",   action="store_true", help="각 필드 JSON raw 덤프 포함")
    ap.add_argument("--field", metavar="NAME",      help="특정 필드명 필터 (부분 일치)")
    args = ap.parse_args()

    print(f"\nTestRail 커스텀 필드 조회")
    print(f"  프로젝트 ID : {PROJECT_ID}")

    # ① 커스텀 필드
    print("\n  get_case_fields 조회 중...")
    try:
        fields = fetch_case_fields()
    except Exception as e:
        print(f"  ❌ 필드 조회 실패: {e}")
        fields = []

    # ② 템플릿
    print("  get_templates 조회 중...")
    try:
        templates = fetch_templates()
    except Exception as e:
        print(f"  ❌ 템플릿 조회 실패: {e}")
        templates = []

    print_templates(templates)
    print_fields(fields, show_raw=args.raw, filter_name=args.field)


if __name__ == "__main__":
    main()
