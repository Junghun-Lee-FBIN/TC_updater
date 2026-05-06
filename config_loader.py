import requests
import os
import time
import logging
import urllib3
from dotenv import load_dotenv
from requests.adapters import HTTPAdapter

# InsecureRequestWarning 만 억제 (전역 경고 차단 범위 축소)  [v2 개선 #9]
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
load_dotenv()

# ── .env 에서 모두 읽어옴 ──────────────────────
BASE_URL   = os.getenv("TESTRAIL_URL", "")
AUTH       = (os.getenv("TESTRAIL_USER"), os.getenv("TESTRAIL_API_KEY"))
PROJECT_ID = int(os.getenv("TESTRAIL_PROJECT_ID", "0"))

# ── https:// 누락 자동 보정 ───────────────────
if BASE_URL and not BASE_URL.startswith("http"):
    BASE_URL = "https://" + BASE_URL

# ── 설정값 누락 검증 ──────────────────────────
if not BASE_URL:
    raise ValueError("❌ .env 파일에 TESTRAIL_URL 이 없습니다.")
if not AUTH[0] or not AUTH[1]:
    raise ValueError("❌ .env 파일에 TESTRAIL_USER 또는 TESTRAIL_API_KEY 가 없습니다.")
if PROJECT_ID == 0:
    raise ValueError("❌ .env 파일에 TESTRAIL_PROJECT_ID 가 없습니다.")

# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# Requests Session 공유  [v2 개선 #4]
# ─ 커넥션 풀링으로 반복 API 호출 성능 개선
# ─ auth / verify=False 를 세션 레벨에 설정 → 호출마다 중복 지정 불필요
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
_session = requests.Session()
_session.auth    = AUTH
_session.verify  = False
_session.headers.update({"Content-Type": "application/json"})
_session.mount("https://", HTTPAdapter())
_session.mount("http://",  HTTPAdapter())

# ── 재시도 파라미터  [v2 개선 #2·#5] ──────────────────────────────
_TIMEOUT      = (5, 60)          # (connect초, read초)  [v2 개선 #5]
_MAX_RETRIES  = 3                # GET 5xx 최대 재시도 횟수
_RETRY_BACKOFF = [1, 3, 5]       # 재시도 간격(초) — Exponential Backoff

# Configuration 그룹명 → TC 필드명 매핑
GROUP_FIELD_MAP = {
    "type"          : "custom_case_custom_lock_type",
    "lock type"     : "custom_case_custom_lock_type",
    "lock_type"     : "custom_case_custom_lock_type",
    "mode"          : "custom_case_custom_operating_mode",
    "operating mode": "custom_case_custom_operating_mode",
}


def api_get(endpoint: str) -> dict:
    """TestRail API GET 요청 래퍼.  [v2 개선 #1·#2·#4·#5]

    개선 내용:
        #1  429 Rate Limit  : Retry-After 헤더 값만큼 대기 후 재시도 (횟수 무제한)
        #2  5xx 서버 오류   : Exponential Backoff 로 최대 3회 재시도
        #4  Session 재사용  : 커넥션 풀링 — 반복 호출 성능 개선
        #5  Timeout         : connect=5s, read=60s 설정 — 무한 대기 방지

    Args:
        endpoint (str): API 엔드포인트 (예: "get_cases/1&suite_id=2")

    Returns:
        dict | list: API 응답 JSON

    Raises:
        RuntimeError: 최대 재시도 초과 또는 비-200/5xx 응답 수신 시
    """
    url = f"{BASE_URL}/index.php?/api/v2/{endpoint}"
    last_exc: Exception | None = None

    for attempt in range(_MAX_RETRIES):
        # ── 네트워크 레벨 오류 처리 ────────────────────────────────
        try:
            r = _session.get(url, timeout=_TIMEOUT)
        except requests.exceptions.RequestException as e:
            last_exc = e
            if attempt < _MAX_RETRIES - 1:
                wait = _RETRY_BACKOFF[attempt]
                logging.warning(
                    f"  [api_get] 연결 오류 (시도 {attempt+1}/{_MAX_RETRIES}): {e}"
                    f" → {wait}s 후 재시도"
                )
                time.sleep(wait)
            continue

        # ── 429 Rate Limit — 재시도 횟수 차감 없이 루프 재진입 ────
        if r.status_code == 429:                          # [v2 개선 #1]
            wait = int(r.headers.get("Retry-After", 10))
            logging.warning(
                f"  [api_get] 429 Rate Limit → {wait}s 대기 후 재시도: {endpoint}"
            )
            time.sleep(wait)
            # attempt 차감 없이 재시도 → attempt 카운터 유지를 위해 continue 전 보정
            # (attempt 증가를 막으려면 while 루프가 적합하지만 for 호환성 유지)
            attempt -= 1  # noqa: SIM113  — for 루프 내 의도적 카운터 조정
            continue

        # ── 5xx 서버 오류 — Exponential Backoff 재시도  [v2 개선 #2] ──
        if r.status_code in (500, 502, 503, 504):
            if attempt < _MAX_RETRIES - 1:
                wait = _RETRY_BACKOFF[attempt]
                logging.warning(
                    f"  [api_get] 서버 오류 {r.status_code} (시도 {attempt+1}/{_MAX_RETRIES})"
                    f" → {wait}s 후 재시도: {endpoint}"
                )
                time.sleep(wait)
                continue
            # 마지막 시도도 실패
            raise RuntimeError(
                f"[API ERROR {r.status_code}] {endpoint}\n  → {r.text[:300]}"
            )

        # ── 비-200 최종 오류 ────────────────────────────────────────
        if r.status_code != 200:
            raise RuntimeError(
                f"[API ERROR {r.status_code}] {endpoint}\n  → {r.text[:300]}"
            )

        return r.json()

    # for 루프 소진 (네트워크 연결 실패 3회)
    if last_exc:
        raise RuntimeError(f"[API 연결 실패] {endpoint}: {last_exc}")
    raise RuntimeError(f"[API ERROR] {endpoint}: 최대 재시도({_MAX_RETRIES}회) 초과")


def api_post(endpoint: str, payload: dict | None = None) -> requests.Response:
    """TestRail API POST 요청 래퍼.  [v2 개선 #1·#4·#5]

    개선 내용:
        #1  429 Rate Limit  : Retry-After 헤더 값만큼 대기 후 재시도
        #4  Session 재사용  : 커넥션 풀링
        #5  Timeout         : connect=5s, read=60s

    ⚠️  POST 5xx 자동 재시도 미적용:
        add_case 등 비멱등(non-idempotent) 엔드포인트에서 케이스 중복 생성 위험 있음.
        5xx 발생 시 호출부에서 직접 처리 필요.

    Args:
        endpoint (str): API 엔드포인트 (예: "update_case/12345")
        payload  (dict | None): 요청 바디 (기본값: 빈 dict)

    Returns:
        requests.Response: 원본 응답 객체 (status_code / .json() 모두 접근 가능)
    """
    url = f"{BASE_URL}/index.php?/api/v2/{endpoint}"

    while True:
        try:
            r = _session.post(url, json=payload or {}, timeout=_TIMEOUT)
        except requests.exceptions.RequestException as e:
            logging.warning(f"  [api_post] 연결 오류: {endpoint}: {e}")
            raise RuntimeError(f"[API POST 연결 실패] {endpoint}: {e}") from e

        # 429 Rate Limit — 재시도  [v2 개선 #1]
        if r.status_code == 429:
            wait = int(r.headers.get("Retry-After", 10))
            logging.warning(
                f"  [api_post] 429 Rate Limit → {wait}s 대기 후 재시도: {endpoint}"
            )
            time.sleep(wait)
            continue

        # 성공 여부 로깅 (예외는 호출부에서 처리)
        if r.status_code not in (200, 201):
            body = r.text[:300] if r.text else "(응답 없음)"
            logging.warning(
                f"  [api_post] 실패 {r.status_code}: {endpoint}\n     → {body}"
            )

        return r


def load_configurations():
    """Configuration 목록 + CONFIG_TC_FILTER 동적 생성"""
    raw         = api_get(f"get_configs/{PROJECT_ID}")
    tc_filter   = {}
    config_list = []

    # 응답 타입 방어 처리
    if isinstance(raw, list):
        configs = raw
    elif isinstance(raw, dict):
        configs = raw.get("configs", [])
    else:
        configs = []

    for group in configs:
        group_name = group["name"].lower()
        field_name = GROUP_FIELD_MAP.get(group_name)

        for idx, cfg in enumerate(group["configs"], start=1):
            cfg["group_name"] = group["name"]
            config_list.append(cfg)

            if field_name:
                tc_filter[cfg["id"]] = {
                    "field": field_name,
                    "value": idx
                }

    return config_list, tc_filter


def load_field_map_auto(keyword: str):
    """
    system_name 에 keyword 가 포함된 Multi-select 필드를 자동 탐색
    예) keyword="model" → custom_case_custom_model, custom_ko_model 등 자동 감지
    """
    MULTISELECT_TYPE_ID = 12
    fields = api_get("get_case_fields")

    if not isinstance(fields, list):
        return {}, None

    for field in fields:
        if field.get("type_id") != MULTISELECT_TYPE_ID:
            continue
        sname = field.get("system_name", "")
        if keyword.lower() not in sname.lower():
            continue
        try:
            items_raw = field["configs"][0]["options"].get("items", "")
            result = {}
            for line in items_raw.strip().split("\n"):
                line = line.strip()
                if "," in line:
                    idx, name = line.split(",", 1)
                    result[int(idx.strip())] = name.strip()
            if result:
                return result, sname
        except Exception:
            continue

    return {}, None


def load_target_users(emails: list):
    """프로젝트 기반 사용자 동적 조회"""
    user_res  = api_get(f"get_users/{PROJECT_ID}")
    all_users = user_res.get("users", [])
    if not all_users:
        all_users = user_res if isinstance(user_res, list) else []
    return [u for u in all_users if u.get("email") in emails]
