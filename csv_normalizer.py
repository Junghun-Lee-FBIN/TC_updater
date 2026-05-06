"""
csv_normalizer.py
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

[Option C — WYSIWYG 정책]

CSV 셀 내용 = TestRail 에 저장되는 내용.
복잡한 공백 변환 없음. 경량 클리너 역할만 수행.

수행하는 작업:
    1) 줄바꿈 정규화   : \\r\\n / \\r → \\n
    2) 줄 끝 공백 제거  : 'text   ' → 'text'   (trailing space/tab)
    3) 앞/뒤 빈 줄 제거 : 셀 앞뒤의 빈 줄만 제거

수행하지 않는 작업:
    - 줄 앞 공백(들여쓰기) 변경 금지  →  ' [키패드]' 보존
    - 중간 빈 줄 제거 금지             →  의도적 단락 구분 보존
    - 내용 자체 변경 금지

CSV 작성 규칙 (사용자 준수 사항):
    ① 셀 내용 = TestRail 에 표시되길 원하는 내용 그대로
    ② 들여쓰기가 필요한 서브항목은 공백 포함하여 작성
       예) ' [키패드] 키패드 시계방향으로 회전'
    ③ 줄 끝에 불필요한 공백 미입력

사용법:
    python csv_normalizer.py --csv Lock_wID_10_normalized.csv
    python csv_normalizer.py --csv 파일.csv --dry-run   ← 변경 내역만 확인
    python csv_normalizer.py --csv 파일.csv --overwrite ← 원본 덮어쓰기
"""

from __future__ import annotations

import argparse
import csv
import io
import sys
from datetime import datetime
from pathlib import Path


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 경량 클리너 — Option C
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
def _clean_cell(val: str) -> str:
    """
    Option C 경량 클리너.

    ▸ \\r\\n → \\n  (줄바꿈 통일)
    ▸ 줄 끝 공백 제거  (trailing space/tab)
    ▸ 셀 앞/뒤 빈 줄 제거

    ▸ 변경하지 않는 것:
        - 줄 앞 공백(들여쓰기)  →  ' [키패드] 회전' 보존
        - 중간 빈 줄            →  의도적 단락 보존
        - 내용 자체
    """
    if not val:
        return val
    lines = val.splitlines()                   # \r\n → \n 통일
    lines = [ln.rstrip() for ln in lines]      # 줄 끝 공백 제거
    while lines and not lines[0].strip():      # 앞 빈 줄 제거
        lines.pop(0)
    while lines and not lines[-1].strip():     # 뒤 빈 줄 제거
        lines.pop()
    return "\n".join(lines)


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 헤더 정규화 규칙
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# CSV 헤더(소문자 기준) → 업데이터 registry 표준 키
# 대소문자 불일치 및 별칭(alias) 모두 포함
HEADER_CANONICAL: dict[str, str] = {
    # 식별자
    "id":                   "ID",
    "title":                "Title",
    # 메타 필드
    "model":                "Model",
    "lock_type":            "Lock_Type",
    "operating mode":       "Operating Mode",
    "module":               "Module",
    "priority":             "Priority",
    "edge case":            "Edge Case",
    # 섹션
    "section":              "Section",
    # 텍스트 필드
    "checkpoint":           "Checkpoint",
    "check point":          "Checkpoint",   # 공백 변형
    "specification":        "Specification",
    "korean step":          "Korean Step",
    "steps":                "Steps",
    "korean result":        "Korean Result",
    "korean expected result": "Korean Result",  # export alias
    "expected result":      "Expected Result",
}


def normalize_headers(
    rows: list[dict],
    fieldnames: list[str],
) -> tuple[list[dict], list[str], list[dict]]:
    """
    CSV 헤더를 registry 표준 키로 정규화.

    Returns:
        (renamed_rows, new_fieldnames, header_changes)
        header_changes: [{"from": 원본헤더, "to": 표준키}]
    """
    header_changes: list[dict] = []
    rename_map: dict[str, str] = {}   # 원본헤더 → 표준키

    seen: set[str] = set()
    new_fieldnames: list[str] = []

    for h in fieldnames:
        canonical = HEADER_CANONICAL.get(h.lower().strip())

        if canonical and canonical != h:
            # 대소문자 불일치 또는 별칭 → 표준키로 변경
            if canonical not in seen:
                rename_map[h] = canonical
                new_fieldnames.append(canonical)
                seen.add(canonical)
                header_changes.append({"from": h, "to": canonical})
            else:
                # 이미 같은 표준키가 존재 → 중복 컬럼(Section + Section Hierarchy 등) 제거
                rename_map[h] = None   # None = 제거 대상
                header_changes.append({"from": h, "to": f"(중복 제거 — {canonical} 이미 존재)"})
        else:
            # 정규화 불필요 또는 매핑 없는 컬럼 → 그대로 유지
            if h not in seen:
                new_fieldnames.append(h)
                seen.add(h)

    # 행 데이터 재구성
    renamed_rows: list[dict] = []
    for row in rows:
        new_row: dict = {}
        for orig_h, new_h in rename_map.items():
            if new_h is None:
                continue   # 중복 제거
            new_row[new_h] = row.get(orig_h, "")
        # rename_map에 없는 컬럼은 그대로 유지
        for h in fieldnames:
            if h not in rename_map and h in new_fieldnames:
                new_row[h] = row.get(h, "")
        renamed_rows.append(new_row)

    return renamed_rows, new_fieldnames, header_changes


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 클리닝 제외 컬럼 (식별자 / 선택자)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
_SKIP_CLEAN = {
    "ID", "Section",
    "Model", "Lock_Type", "Operating Mode", "Module",
    "Priority", "Edge Case",
}


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# CSV 읽기
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
def _read_raw(csv_path: Path) -> tuple[list[dict], list[str]]:
    for enc in ("utf-8-sig", "utf-16"):
        try:
            with open(csv_path, encoding=enc, newline="") as f:
                content = f.read()
            if "\x00" in content:
                continue
            reader = csv.DictReader(io.StringIO(content))
            rows = list(reader)
            return rows, list(reader.fieldnames or [])
        except (UnicodeDecodeError, UnicodeError, csv.Error):
            continue

    print(f"[경고] NUL 문자 감지 → 제거 후 파싱: {csv_path.name}", file=sys.stderr)
    with open(csv_path, encoding="utf-8-sig", errors="replace", newline="") as f:
        content = f.read().replace("\x00", "")
    reader = csv.DictReader(io.StringIO(content))
    rows = list(reader)
    return rows, list(reader.fieldnames or [])


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 클리닝 실행
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
def clean_rows(
    rows: list[dict],
    fieldnames: list[str],
) -> tuple[list[dict], list[dict]]:
    """
    Returns:
        (cleaned_rows, changes)
    """
    cleaned: list[dict] = []
    changes: list[dict] = []

    for row_idx, row in enumerate(rows, start=2):
        new_row: dict = {}
        for col in fieldnames:
            raw = row.get(col, "") or ""

            if col in _SKIP_CLEAN:
                result = raw.strip()
            else:
                result = _clean_cell(raw)

            new_row[col] = result

            if result != raw:
                changes.append({
                    "row":    row_idx,
                    "id":     row.get("ID", "").strip() or f"(row {row_idx})",
                    "title":  row.get("Title", "").strip()[:40],
                    "col":    col,
                    "before": raw,
                    "after":  result,
                })

        cleaned.append(new_row)

    return cleaned, changes


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# CSV 쓰기
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
def _write_csv(rows: list[dict], fieldnames: list[str], out_path: Path) -> None:
    try:
        with open(out_path, "w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)
    except PermissionError:
        print(
            f"\n  ❌ 저장 실패: {out_path.name} 파일이 잠겨있습니다.\n"
            f"     Excel 등에서 해당 파일을 닫은 후 다시 실행하세요.",
            file=sys.stderr,
        )
        sys.exit(1)


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 리포트 생성
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
def _write_report(
    changes: list[dict],
    header_changes: list[dict],
    csv_path: Path,
    out_path: Path,
    report_path: Path,
    dry_run: bool,
) -> None:
    W   = 64
    SEP = "─" * W

    def _diff_lines(before: str, after: str) -> list[str]:
        b_lines = before.splitlines() or ["(빈 값)"]
        a_lines = after.splitlines()  or ["(빈 값)"]
        result  = []
        max_len = max(len(b_lines), len(a_lines))
        b_lines += [""] * (max_len - len(b_lines))
        a_lines += [""] * (max_len - len(a_lines))
        for b, a in zip(b_lines, a_lines):
            if b != a:
                result.append(f"    이전 │ {b!r}")
                result.append(f"    이후 │ {a!r}")
            else:
                result.append(f"         │ {b!r}  (공통)")
        return result

    lines = [
        "=" * W,
        "  CSV Cleaner 리포트  [Option C]",
        f"  실행 시각  : {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"  원본 CSV   : {csv_path.name}",
        f"  출력 CSV   : {out_path.name if not dry_run else '(dry-run)'}",
        f"  헤더 변경  : {len(header_changes)}개",
        f"  변경된 셀  : {len(changes)}개",
        "=" * W,
        "",
    ]

    if header_changes:
        lines.append("[헤더 정규화]")
        for hc in header_changes:
            lines.append(f"  {hc['from']!r:30} → {hc['to']!r}")
        lines.append("")

    if not changes:
        lines.append("  변경된 셀이 없습니다. CSV가 이미 정상 포맷입니다.")
        lines.append("")
    else:
        from collections import defaultdict
        grouped: dict = defaultdict(list)
        for c in changes:
            grouped[c["id"]].append(c)

        for case_id, items in grouped.items():
            title = items[0]["title"]
            lines.append(f"● {case_id} | {title}")
            lines.append(f"  {SEP}")
            for item in items:
                lines.append(f"  ■ {item['col']}")
                lines += _diff_lines(item["before"], item["after"])
                lines.append("")
            lines.append("")

    lines += [
        "=" * W,
        f"  요약: {len(changes)}개 셀 클리닝"
        + (" (dry-run)" if dry_run else f" → {out_path.name}"),
        "  [Option C] 줄끝공백 제거 / 앞뒤빈줄 제거 / 들여쓰기 보존",
        "=" * W,
        "",
    ]

    with open(report_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    print(f"  리포트 저장: {report_path.resolve()}")


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 진입점
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
def main() -> None:
    ap = argparse.ArgumentParser(
        description="TestRail CSV 경량 클리너 [Option C — WYSIWYG]",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "수행 작업: 줄끝 공백 제거 / \\r\\n → \\n / 앞뒤 빈 줄 제거\n"
            "보존 항목: 줄 앞 공백(들여쓰기) / 중간 빈 줄 / 내용 자체\n\n"
            "예시:\n"
            "  python csv_normalizer.py --csv 파일.csv --dry-run\n"
            "  python csv_normalizer.py --csv 파일.csv\n"
            "  python csv_normalizer.py --csv 파일.csv --overwrite\n"
        ),
    )
    ap.add_argument("--csv",       required=True,        help="입력 CSV 경로")
    ap.add_argument("--out",       default=None,         help="출력 CSV 경로 (기본: 원본명_normalized.csv)")
    ap.add_argument("--dry-run",   action="store_true",  help="변경 내역만 확인 (저장 안 함)")
    ap.add_argument("--overwrite", action="store_true",  help="원본 파일 덮어쓰기")
    args = ap.parse_args()

    _HERE    = Path(__file__).resolve().parent
    csv_path = Path(args.csv)
    if not csv_path.is_absolute() and not csv_path.exists():
        csv_path = _HERE / csv_path
    if not csv_path.exists():
        print(f"[오류] CSV 파일을 찾을 수 없음: {args.csv}", file=sys.stderr)
        sys.exit(1)

    if args.dry_run:
        out_path = csv_path
    elif args.out:
        out_path = Path(args.out)
        if not out_path.is_absolute():
            out_path = _HERE / out_path
    elif args.overwrite:
        out_path = csv_path
    else:
        out_path = csv_path.with_name(csv_path.stem + "_normalized" + csv_path.suffix)

    report_path = (csv_path if args.dry_run else out_path).with_suffix(".normalize_report.txt")

    print(f"\n[csv_normalizer / Option C]  원본: {csv_path.name}")
    rows, fieldnames = _read_raw(csv_path)
    if not fieldnames:
        print("[오류] CSV 헤더를 읽을 수 없습니다.", file=sys.stderr)
        sys.exit(1)

    print(f"  읽기 완료: {len(rows)}행  |  컬럼 {len(fieldnames)}개")

    # ── 헤더 정규화 ──────────────────────────────────────────────────
    rows, fieldnames, header_changes = normalize_headers(rows, fieldnames)
    if header_changes:
        print(f"  헤더 정규화: {len(header_changes)}개 변경")
        for hc in header_changes:
            print(f"    {hc['from']!r:30} → {hc['to']!r}")
    else:
        print(f"  헤더 정규화: 변경 없음 ✅")

    cleaned_rows, changes = clean_rows(rows, fieldnames)
    print(f"  클리닝 결과: {len(changes)}개 셀 변경")

    if changes:
        from collections import defaultdict
        grouped: dict = defaultdict(list)
        for c in changes:
            grouped[c["id"]].append(c["col"])
        print()
        for case_id, cols in grouped.items():
            title = next(c["title"] for c in changes if c["id"] == case_id)
            kinds = []
            for c in changes:
                if c["id"] != case_id:
                    continue
                b = c["before"]
                b_lines = b.splitlines()
                if any(ln != ln.rstrip() for ln in b_lines):
                    kinds.append("줄끝공백")
                if b != b.lstrip("\n\r") or b != b.rstrip("\n\r"):
                    kinds.append("앞뒤빈줄")
            kind_str = "/".join(dict.fromkeys(kinds)) or "포맷"
            print(f"  ⚠  {case_id} | {title}  → {', '.join(cols)}  [{kind_str}]")
        print()

    if args.dry_run:
        print("  [dry-run] CSV 저장 건너뜀")
    else:
        _write_csv(cleaned_rows, fieldnames, out_path)
        print(f"  저장 완료: {out_path.resolve()}")

    _write_report(
        changes=changes, header_changes=header_changes,
        csv_path=csv_path, out_path=out_path,
        report_path=report_path, dry_run=args.dry_run,
    )

    if not args.dry_run and not changes:
        print("\n  ✅ 이미 정상 포맷입니다. 업데이터 바로 실행 가능.")
    elif not args.dry_run:
        print(f"\n  ✅ 클리닝 완료.")
        print(f"     python testrail_updater.py --csv {out_path.name}")
    else:
        if changes:
            print(f"  → 적용: python csv_normalizer.py --csv {csv_path.name}")
        else:
            print(f"  ✅ 변경 없음.")


if __name__ == "__main__":
    main()
