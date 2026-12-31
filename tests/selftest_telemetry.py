"""WO-H100: 직접 selftest 실행 관측 텔레메트리 모듈.

하네스 selftest_runner의 opt-in 실행 이벤트를 검증하고 reports/events.jsonl에 기록한다.
"""

from __future__ import annotations

import json
import math
import re
from datetime import datetime
from pathlib import Path
from typing import Any

WO_PATTERN = re.compile(r"([A-Za-z][A-Za-z0-9]*-[A-Za-z]*\d+[a-z]?|(?:S\d+|\d{2,})-[a-z0-9-]+)")
RUN_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
SHA1_PATTERN = re.compile(r"^[0-9a-f]{40}$")
FILE_NAME_PATTERN = re.compile(r"^[A-Za-z0-9._-]+$")
SHARD_PATTERN = re.compile(r"^(\d+)/(\d+)$")


def _validate_first(first: Any) -> None:
    if not isinstance(first, dict):
        raise ValueError(f"first는 dict여야 합니다: {first!r}")
    for req_k in ("status", "rc", "seconds", "summary"):
        if req_k not in first:
            raise ValueError(f"first 필수 키 누락: {req_k}")

    f_status = first["status"]
    if f_status not in ("FAIL", "TIMEOUT"):
        raise ValueError(f"유효하지 않은 first status: {f_status!r}")

    f_rc = first["rc"]
    if f_status == "FAIL":
        if type(f_rc) is not int or f_rc == 0:
            raise ValueError(f"first FAIL의 rc는 0이 아닌 int여야 합니다: {f_rc!r}")
    elif f_status == "TIMEOUT":
        if f_rc is not None and type(f_rc) is not int:
            raise ValueError(f"first TIMEOUT의 rc는 int 또는 None이어야 합니다: {f_rc!r}")

    f_sec = first["seconds"]
    if not isinstance(f_sec, (int, float)) or isinstance(f_sec, bool) or math.isnan(f_sec) or math.isinf(f_sec) or f_sec < 0:
        raise ValueError(f"유효하지 않은 first seconds: {f_sec!r}")

    f_sum = first["summary"]
    if f_sum is not None and (not isinstance(f_sum, str) or isinstance(f_sum, bool)):
        raise ValueError(f"first summary는 str 또는 None이어야 합니다: {f_sum!r}")


def validate_event(event: Any) -> None:
    """selftest_run 이벤트 스키마 및 의미론적 규칙을 검증한다.

    위반 시 ValueError를 발생시킨다.
    """
    if not isinstance(event, dict):
        raise ValueError("event는 dict여야 합니다")

    for req in (
        "schema", "kind", "wo", "run_id", "head", "started_at", "ended_at",
        "seconds", "planned", "executed", "files", "completed", "stopped", "exit_code",
    ):
        if req not in event:
            raise ValueError(f"필수 필드 누락: {req}")

    schema = event["schema"]
    if type(schema) is not int or schema != 1:
        raise ValueError(f"schema는 int 1이어야 합니다: {schema!r}")

    kind = event["kind"]
    if kind != "selftest_run":
        raise ValueError(f"kind는 'selftest_run'이어야 합니다: {kind!r}")

    wo = event["wo"]
    if not isinstance(wo, str) or isinstance(wo, bool) or not WO_PATTERN.fullmatch(wo):
        raise ValueError(f"유효하지 않은 wo 형식입니다: {wo!r}")

    run_id = event["run_id"]
    if not isinstance(run_id, str) or isinstance(run_id, bool) or not RUN_ID_PATTERN.fullmatch(run_id):
        raise ValueError(f"유효하지 않은 run_id 형식입니다: {run_id!r}")

    head = event["head"]
    if not isinstance(head, str) or isinstance(head, bool) or not SHA1_PATTERN.fullmatch(head):
        raise ValueError(f"head는 40자리 소문자 sha1이어야 합니다: {head!r}")

    for ts_name in ("started_at", "ended_at"):
        val = event[ts_name]
        if not isinstance(val, str) or isinstance(val, bool):
            raise ValueError(f"{ts_name}은 문자열이어야 합니다")
        try:
            dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                raise ValueError(f"{ts_name}에 timezone이 필요합니다")
        except Exception as ex:
            raise ValueError(f"{ts_name} 파싱 실패: {ex}") from ex

    sec = event["seconds"]
    if not isinstance(sec, (int, float)) or isinstance(sec, bool) or math.isnan(sec) or math.isinf(sec) or sec < 0:
        raise ValueError(f"seconds는 0 이상의 유한한 숫자여야 합니다: {sec!r}")

    planned = event["planned"]
    if type(planned) is not int or planned <= 0:
        raise ValueError(f"planned는 양의 정수여야 합니다: {planned!r}")

    executed = event["executed"]
    if type(executed) is not int or executed < 0:
        raise ValueError(f"executed는 0 이상의 정수여야 합니다: {executed!r}")

    files = event["files"]
    if not isinstance(files, list):
        raise ValueError("files는 list여야 합니다")
    if executed != len(files):
        raise ValueError(f"executed({executed})와 len(files)({len(files)})가 일치해야 합니다")
    if executed > planned:
        raise ValueError(f"executed({executed})가 planned({planned})를 초과할 수 없습니다")

    seen_names = set()
    for f in files:
        if not isinstance(f, dict):
            raise ValueError("file 항목은 dict여야 합니다")
        for req_k in ("name", "seconds", "rc", "status", "summary"):
            if req_k not in f:
                raise ValueError(f"file 필수 키 누락: {req_k}")

        name = f["name"]
        if not isinstance(name, str) or isinstance(name, bool) or not FILE_NAME_PATTERN.fullmatch(name):
            raise ValueError(f"유효하지 않은 파일 name: {name!r}")
        if name in seen_names:
            raise ValueError(f"중복된 check 파일 stem: {name!r}")
        seen_names.add(name)

        f_sec = f["seconds"]
        if not isinstance(f_sec, (int, float)) or isinstance(f_sec, bool) or math.isnan(f_sec) or math.isinf(f_sec) or f_sec < 0:
            raise ValueError(f"유효하지 않은 파일 seconds: {f_sec!r}")

        status = f["status"]
        if status not in ("OK", "FAIL", "TIMEOUT", "KILLED", "ENV"):
            raise ValueError(f"유효하지 않은 파일 status: {status!r}")

        rc = f["rc"]
        if status == "OK":
            if type(rc) is not int or rc != 0:
                raise ValueError(f"OK 상태의 rc는 0이어야 합니다: {rc!r}")
        elif status == "ENV":
            if type(rc) is not int or rc != 0:
                raise ValueError(f"ENV 상태의 rc는 0이어야 합니다: {rc!r}")
            if "first" not in f or not isinstance(f["first"], dict):
                raise ValueError(f"ENV 상태는 first 증거(dict)가 필수입니다: {f.get('first')!r}")
        elif status == "FAIL":
            if type(rc) is not int or rc == 0:
                raise ValueError(f"FAIL 상태의 rc는 0이 아닌 int여야 합니다: {rc!r}")
        elif status in ("TIMEOUT", "KILLED"):
            if rc is not None and type(rc) is not int:
                raise ValueError(f"{status} 상태의 rc는 int 또는 None이어야 합니다: {rc!r}")

        summary = f["summary"]
        if summary is not None and (not isinstance(summary, str) or isinstance(summary, bool)):
            raise ValueError(f"summary는 str 또는 None이어야 합니다: {summary!r}")

        if "first" in f:
            _validate_first(f["first"])

    completed = event["completed"]
    if type(completed) is not bool:
        raise ValueError(f"completed는 bool이어야 합니다: {completed!r}")

    stopped = event["stopped"]
    if type(stopped) is not bool:
        raise ValueError(f"stopped는 bool이어야 합니다: {stopped!r}")

    exit_code = event["exit_code"]
    if type(exit_code) is not int or exit_code not in (0, 1):
        raise ValueError(f"exit_code는 int 0 또는 1이어야 합니다: {exit_code!r}")

    if completed and stopped:
        raise ValueError("completed와 stopped가 동시에 True일 수 없습니다")

    if completed != (executed == planned and not stopped):
        raise ValueError("completed iff 전체 실행(executed == planned) 및 비중단(not stopped)이어야 합니다")

    all_ok = all(f["status"] in ("OK", "ENV") for f in files)
    expected_exit = 0 if (completed and all_ok) else 1
    if exit_code != expected_exit:
        raise ValueError(f"exit_code 불일치 (기대값 {expected_exit}, 실제값 {exit_code})")

    # WO-H103: shard 선택 필드 검증 (K/N 문자열, 1 <= K <= N <= 32)
    if "shard" in event:
        shard = event["shard"]
        if not isinstance(shard, str) or isinstance(shard, bool):
            raise ValueError(f"shard는 문자열이어야 합니다: {shard!r}")
        m = SHARD_PATTERN.fullmatch(shard)
        if not m:
            raise ValueError(f"유효하지 않은 shard 형식입니다: {shard!r}")
        try:
            if len(m.group(1)) > 4 or len(m.group(2)) > 4:
                raise ValueError("자릿수 초과")
            k, n = int(m.group(1)), int(m.group(2))
        except ValueError:
            raise ValueError(f"shard 범위 위반 (1 <= K <= N <= 32): {shard!r}")
        if not (1 <= k <= n <= 32):
            raise ValueError(f"shard 범위 위반 (1 <= K <= N <= 32): {shard!r}")


def record(root: Path | str, event: Any) -> bool:
    """selftest_run 이벤트를 검증하여 root/reports/events.jsonl 에 기록한다.

    - 유효성 검증은 중복 확인보다 먼저 수행된다.
    - 동일 run_id 및 동일 내용: 기록하지 않고 False 반환.
    - 동일 run_id 내용 충돌: ValueError 발생.
    - 기존 바이트 접두사를 보존하고 마지막 개행이 없으면 개행을 추가하여 append.
    - 성공 시 True 반환.
    """
    validate_event(event)

    r = Path(root).resolve()
    rep_dir = r / "reports"
    events_path = rep_dir / "events.jsonl"

    raw_bytes = b""
    if events_path.is_file():
        raw_bytes = events_path.read_bytes()
        text = raw_bytes.decode("utf-8", errors="replace")
        for line in text.splitlines():
            line_str = line.strip()
            if not line_str:
                continue
            try:
                prev = json.loads(line_str)
            except Exception:
                continue
            if isinstance(prev, dict) and prev.get("kind") == "selftest_run" and prev.get("run_id") == event["run_id"]:
                if prev == event:
                    return False
                raise ValueError(f"run_id 내용 충돌: {event['run_id']}")

    rep_dir.mkdir(parents=True, exist_ok=True)
    line_bytes = (json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8")

    with events_path.open("ab") as f:
        if raw_bytes and not raw_bytes.endswith(b"\n"):
            f.write(b"\n")
        f.write(line_bytes)

    return True
