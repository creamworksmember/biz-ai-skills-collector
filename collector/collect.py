#!/usr/bin/env python3
"""주간 수집기 (파이썬 기본 기능만 사용).

하는 일
  1. 공식 조직(anthropics, openai)의 공개 저장소를 읽어 카탈로그 CSV에 후보로 추가한다.
  2. 커뮤니티 2곳을 순찰하고, 거르는 기준을 통과한 것만 후보로 추가한다.
  3. 이미 있는 줄은 지우거나 덮어쓰지 않는다. 확인일, 별 수, 최근 변경만 갱신한다.
  4. 결과 요약을 collection-runs/날짜-weekly.md 에 남긴다.

하지 않는 일
  설치, 삭제, 적용. 상태와 내 메모 칸 수정.

사용법
  python collector/collect.py              # 실제 실행 (파일을 씀)
  python collector/collect.py --dry-run    # 파일을 쓰지 않고 요약만 출력
  python collector/collect.py --selftest   # 인터넷 없이 내부 로직만 시험
환경변수 GITHUB_TOKEN 이 있으면 조회 한도가 커진다. 없어도 동작한다.
"""
import argparse
import csv
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CATALOG = ROOT / "catalog"
RUNS = ROOT / "collection-runs"
KST = timezone(timedelta(hours=9))
API = "https://api.github.com"

OFFICIAL_COLS = ["이름", "종류", "대상 도구", "출처 URL", "한 줄 설명", "용도 분류",
                 "라이선스", "최근 확인일", "최근 변경", "상태", "내 메모"]
GITHUB_COLS = ["이름", "종류", "대상 도구", "출처 URL", "소유자", "한 줄 설명", "용도 분류",
               "라이선스", "별 수", "마지막 업데이트일", "스크립트 포함 여부",
               "최근 확인일", "최근 변경", "상태", "내 메모"]
CHANGE_COLS = ["날짜", "탭", "대상", "구분", "내용"]

SCRIPT_EXT = (".sh", ".py", ".js", ".mjs", ".cjs", ".ts", ".ps1", ".bat")
RESERVED_OWNERS = {"topics", "sponsors", "features", "orgs", "marketplace", "apps", "settings",
                   "about", "pricing", "login", "join", "collections", "trending", "search",
                   "enterprise", "site", "customer-stories", "readme", "security", "explore"}
KEY_HINT = re.compile(r"api[_ -]?key|API 키|access[_ -]?token|secret", re.I)

ERRORS = []


class RateLimited(Exception):
    pass


# ---------------------------------------------------------------- 인터넷 조회
def api_get(path, accept="application/vnd.github+json", raw=False):
    """GitHub API 조회. 없으면 None, 한도 초과면 RateLimited."""
    url = path if path.startswith("http") else API + path
    headers = {"Accept": accept, "User-Agent": "ai-skills-collection-collector",
               "X-GitHub-Api-Version": "2022-11-28"}
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                body = r.read()
            time.sleep(0.15)
            return body.decode("utf-8", "replace") if raw else json.loads(body)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if e.code in (403, 429):
                if e.headers.get("X-RateLimit-Remaining") == "0" or e.code == 429:
                    raise RateLimited(url)
                ERRORS.append(f"접근 거부(403): {url}")
                return None
            if e.code >= 500 and attempt < 2:
                time.sleep(2 * (attempt + 1))
                continue
            ERRORS.append(f"오류 {e.code}: {url}")
            return None
        except urllib.error.URLError as e:
            if attempt < 2:
                time.sleep(2 * (attempt + 1))
                continue
            ERRORS.append(f"연결 실패: {url} ({e.reason})")
            return None
    return None


def list_org_repos(org):
    repos, page = [], 1
    while page <= 10:
        data = api_get(f"/orgs/{org}/repos?type=public&per_page=100&page={page}")
        if not data:
            if page == 1:
                ERRORS.append(f"{org} 조직의 저장소 목록을 가져오지 못함")
            break
        repos += data
        if len(data) < 100:
            break
        page += 1
    return repos


# ---------------------------------------------------------------- 판단 로직
def parse_date(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def passes_filter(repo, crit, now):
    """거르는 기준(엄격). (통과 여부, 탈락 이유)"""
    lic = (repo.get("license") or {}).get("spdx_id")
    if crit.get("require_license") and (not lic or lic == "NOASSERTION"):
        return False, "라이선스 없음"
    if repo.get("archived"):
        return False, "보관됨"
    if now - parse_date(repo["pushed_at"]) > timedelta(days=crit["max_age_days"]):
        return False, "업데이트 오래됨"
    if repo.get("stargazers_count", 0) < crit["min_stars"]:
        return False, "별 수 부족"
    return True, ""


def classify_paths(paths):
    """저장소 파일 경로 목록으로 종류와 스크립트 여부를 판단."""
    has_skill = any(p.split("/")[-1] == "SKILL.md" for p in paths)
    has_plugin = any(p.startswith(".claude-plugin/") or "/.claude-plugin/" in p for p in paths)
    has_script = any(("/" + p).find("/scripts/") >= 0 or p.lower().endswith(SCRIPT_EXT) for p in paths)
    kind = "스킬" if has_skill else ("플러그인" if has_plugin else "코드·도구")
    return {"kind": kind, "scripts": "있음" if has_script else "없음", "has_skill": has_skill}


def guess_kind_from_name(name, desc):
    text = f"{name} {desc or ''}".lower()
    if "cookbook" in text or "tutorial" in text:
        return "학습자료"
    if "plugin" in text:
        return "플러그인"
    if "skill" in text:
        return "스킬"
    return "코드·도구"


def extract_links(markdown, skip_owners=(), skip_repo=None):
    """README 안의 github.com/소유자/저장소 링크를 중복 없이 뽑는다."""
    found, seen = [], set()
    for m in re.finditer(r"https://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)", markdown):
        owner, repo = m.group(1), m.group(2)
        repo = re.sub(r"(\.git)?[.]*$", "", repo)
        if not repo or owner.lower() in RESERVED_OWNERS or owner.lower() in skip_owners:
            continue
        key = f"{owner}/{repo}".lower()
        if key in seen or key == (skip_repo or "").lower():
            continue
        seen.add(key)
        found.append(f"{owner}/{repo}")
    return found


# ---------------------------------------------------------------- CSV 입출력
def read_csv(path, cols):
    if not path.exists():
        return []
    with open(path, encoding="utf-8-sig", newline="") as f:
        return [{c: row.get(c, "") for c in cols} for row in csv.DictReader(f)]


def write_csv(path, cols, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)


def merge(existing, new_rows, update_cols, today, tab, changes):
    """기존 줄은 보존하고 새 줄만 추가. 상태와 내 메모는 절대 바꾸지 않는다."""
    index = {r["출처 URL"].lower(): r for r in existing}
    added, updated = [], []
    for nr in new_rows:
        key = nr["출처 URL"].lower()
        cur = index.get(key)
        if cur is None:
            existing.append(nr)
            index[key] = nr
            added.append(nr)
            changes.append({"날짜": today, "탭": tab, "대상": nr["이름"], "구분": "신규",
                            "내용": "후보로 등록"})
            continue
        before = dict(cur)
        for c in update_cols:
            if nr.get(c) and (c != "라이선스" or before.get(c) in ("", "미확인")):
                cur[c] = nr[c]
        cur["최근 확인일"] = today
        old_change = before.get("최근 변경", "")
        if old_change not in ("", "미확인") and nr.get("최근 변경", "") > old_change:
            updated.append(cur)
            changes.append({"날짜": today, "탭": tab, "대상": cur["이름"], "구분": "업데이트",
                            "내용": f"최근 변경 {old_change} -> {nr['최근 변경']}"})
    return added, updated


# ---------------------------------------------------------------- 행 만들기
def official_row(repo, today):
    desc = repo.get("description") or ""
    lic = (repo.get("license") or {}).get("spdx_id") or "미확인"
    note = "보관됨(archived)" if repo.get("archived") else ""
    return {"이름": repo["name"], "종류": guess_kind_from_name(repo["name"], desc),
            "대상 도구": "미확인", "출처 URL": repo["html_url"], "한 줄 설명": desc or "설명 없음",
            "용도 분류": "미확인", "라이선스": "미확인" if lic == "NOASSERTION" else lic,
            "최근 확인일": today, "최근 변경": repo["pushed_at"][:10],
            "상태": "보류" if repo.get("archived") else "후보", "내 메모": note}


def community_row(repo, info, readme_hint, today):
    lic = (repo.get("license") or {}).get("spdx_id") or "미확인"
    notes = []
    if readme_hint:
        notes.append("README에 API 키·토큰 언급, 사용 전 확인 필요")
    return {"이름": repo["name"], "종류": info["kind"], "대상 도구": "미확인",
            "출처 URL": repo["html_url"], "소유자": repo["owner"]["login"],
            "한 줄 설명": repo.get("description") or "설명 없음", "용도 분류": "미확인",
            "라이선스": lic, "별 수": str(repo.get("stargazers_count", 0)),
            "마지막 업데이트일": repo["pushed_at"][:10], "스크립트 포함 여부": info["scripts"],
            "최근 확인일": today, "최근 변경": repo["pushed_at"][:10], "상태": "후보",
            "내 메모": "; ".join(notes)}


# ---------------------------------------------------------------- 수집 단계
def collect_official(cfg_item, today, changes, digest):
    path = CATALOG / cfg_item["file"]
    existing = read_csv(path, OFFICIAL_COLS)
    known = {r["출처 URL"].lower() for r in existing}
    repos = [r for r in list_org_repos(cfg_item["org"]) if not r.get("fork")]
    repos.sort(key=lambda r: r.get("stargazers_count", 0), reverse=True)
    rows, skipped, new_count = [], 0, 0
    for r in repos:
        url = r["html_url"].lower()
        if url in known:
            rows.append(official_row(r, today))
        elif new_count < cfg_item["max_new_per_run"]:
            rows.append(official_row(r, today))
            new_count += 1
        else:
            skipped += 1
    added, updated = merge(existing, rows, ["최근 변경", "라이선스"], today, cfg_item["tab"], changes)
    digest.append((cfg_item["tab"], added, updated, skipped,
                   f"조회한 공개 저장소 {len(repos)}개" if repos else "조회 실패"))
    return path, existing, OFFICIAL_COLS


def inspect_candidate(owner_repo, crit, now, require_kind):
    """저장소 하나를 조회해 기준 통과 여부를 판단. (행 정보, 탈락 이유)"""
    repo = api_get(f"/repos/{owner_repo}")
    if not repo:
        return None, "조회 실패"
    ok, why = passes_filter(repo, crit, now)
    if not ok:
        return None, why
    tree = api_get(f"/repos/{owner_repo}/git/trees/{repo['default_branch']}?recursive=1")
    if not tree:
        return None, "파일 목록 조회 실패"
    paths = [t["path"] for t in tree.get("tree", [])]
    info = classify_paths(paths)
    if tree.get("truncated"):
        info["scripts"] = "확인 불가"
    if require_kind and info["kind"] == "코드·도구":
        return None, "스킬·플러그인 아님"
    readme = api_get(f"/repos/{owner_repo}/readme", accept="application/vnd.github.raw", raw=True)
    hint = bool(readme and KEY_HINT.search(readme[:20000]))
    return (repo, info, hint), ""


def collect_community(sources, crit, today, now, changes, digest, seen, recheck_days):
    path = CATALOG / "github-others.csv"
    existing = read_csv(path, GITHUB_COLS)
    known = {r["출처 URL"].lower() for r in existing}
    official_owners = {"anthropics", "openai"}
    rows, rejected = [], []
    for src in sources:
        repo_name = src["repo"]
        if src["mode"] == "self":
            candidates = [repo_name]
            require_kind = False
        else:
            md = api_get(f"/repos/{repo_name}/readme", accept="application/vnd.github.raw", raw=True)
            if md is None:
                ERRORS.append(f"{repo_name} README를 읽지 못함")
                continue
            candidates = extract_links(md, official_owners, repo_name)
            require_kind = True
        budget = src.get("max_links_per_run", 999)
        checked = 0
        for cand in candidates:
            url = f"https://github.com/{cand}".lower()
            if url in known:
                continue
            prev = seen.get(url)
            if prev and not prev["pass"]:
                age = (now - parse_date(prev["date"] + "T00:00:00+00:00")).days
                if age < recheck_days:
                    continue
            if checked >= budget:
                break
            checked += 1
            try:
                result, why = inspect_candidate(cand, crit, now, require_kind)
            except RateLimited:
                ERRORS.append("조회 한도 초과로 중단. 다음 실행에서 이어서 확인")
                result, why = None, "한도 초과"
                budget = 0
            if result is None:
                # 조회 실패와 한도 초과는 일시적일 수 있으니 '탈락'으로 기록하지 않는다.
                if why in ("조회 실패", "파일 목록 조회 실패", "한도 초과"):
                    rejected.append((cand, f"{why} (다음 실행에서 다시 확인)"))
                else:
                    seen[url] = {"date": today, "pass": False}
                    rejected.append((cand, why))
                continue
            repo, info, hint = result
            seen[url] = {"date": today, "pass": True}
            rows.append(community_row(repo, info, hint, today))
    update_cols = ["별 수", "마지막 업데이트일", "최근 변경", "스크립트 포함 여부", "라이선스"]
    added, updated = merge(existing, rows, update_cols, today, "깃허브 (그 외)", changes)
    digest.append(("깃허브 (그 외)", added, updated, 0, f"기준 탈락 {len(rejected)}건"))
    return path, existing, GITHUB_COLS, rejected


# ---------------------------------------------------------------- 요약 문서
def render_digest(today, digest, rejected, errors):
    lines = [f"# 주간 수집 결과 ({today})", ""]
    total_new = sum(len(a) for _, a, _, _, _ in digest)
    total_upd = sum(len(u) for _, _, u, _, _ in digest)
    lines += [f"새로 등록 {total_new}건, 업데이트 {total_upd}건.", ""]
    for tab, added, updated, skipped, note in digest:
        lines += [f"## {tab}", f"- {note}"]
        if skipped:
            lines.append(f"- 이번 실행 한도를 넘어 다음 주로 미룬 새 항목 {skipped}건")
        if added:
            lines.append("- 새로 등록:")
            for r in added:
                lines.append(f"  - {r['이름']} ({r['출처 URL']}): {r['한 줄 설명'][:80]}")
        if updated:
            lines.append("- 업데이트됨:")
            for r in updated:
                lines.append(f"  - {r['이름']} (최근 변경 {r['최근 변경']})")
        if not added and not updated:
            lines.append("- 변경 없음")
        lines.append("")
    if rejected:
        lines += ["## 기준 탈락 (이번 실행)", ""]
        for name, why in rejected[:40]:
            lines.append(f"- {name}: {why}")
        if len(rejected) > 40:
            lines.append(f"- 외 {len(rejected) - 40}건")
        lines.append("")
    if errors:
        lines += ["## 오류와 막힌 부분", ""] + [f"- {e}" for e in errors[:30]] + [""]
    lines += ["새 항목의 대상 도구, 용도 분류는 '미확인'이다. 채팅에서 검토 후 시트에 반영한다."]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- 실행
def run(dry_run):
    cfg = json.loads((ROOT / "collector" / "sources.json").read_text(encoding="utf-8"))
    now = datetime.now(timezone.utc)
    today = now.astimezone(KST).strftime("%Y-%m-%d")
    seen_path = CATALOG / "seen.json"
    seen = json.loads(seen_path.read_text(encoding="utf-8")) if seen_path.exists() else {}
    changes, digest, outputs, rejected = [], [], [], []
    try:
        for item in cfg["official"]:
            outputs.append(collect_official(item, today, changes, digest))
        path, rows, cols, rej = collect_community(cfg["community"], cfg["criteria"], today, now,
                                                 changes, digest, seen,
                                                 cfg["recheck_rejected_after_days"])
        outputs.append((path, rows, cols))
        rejected = rej
    except RateLimited:
        ERRORS.append("조회 한도 초과로 일부만 처리함")
    text = render_digest(today, digest, rejected, ERRORS)
    if dry_run:
        print(text)
        return 0
    for path, rows, cols in outputs:
        write_csv(path, cols, rows)
    log_path = CATALOG / "change-log.csv"
    log = read_csv(log_path, CHANGE_COLS) + changes
    write_csv(log_path, CHANGE_COLS, log)
    seen_path.write_text(json.dumps(seen, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
    RUNS.mkdir(parents=True, exist_ok=True)
    (RUNS / f"{today}-weekly.md").write_text(text, encoding="utf-8")
    print(text)
    return 0


# ---------------------------------------------------------------- 자체 시험
def selftest():
    now = datetime(2026, 11, 29, tzinfo=timezone.utc)
    crit = {"max_age_days": 180, "min_stars": 500, "require_license": True}
    base = {"license": {"spdx_id": "MIT"}, "pushed_at": "2026-10-01T00:00:00Z",
            "stargazers_count": 900, "archived": False}
    assert passes_filter(base, crit, now) == (True, "")
    assert passes_filter({**base, "license": None}, crit, now)[1] == "라이선스 없음"
    assert passes_filter({**base, "license": {"spdx_id": "NOASSERTION"}}, crit, now)[1] == "라이선스 없음"
    assert passes_filter({**base, "pushed_at": "2026-01-01T00:00:00Z"}, crit, now)[1] == "업데이트 오래됨"
    assert passes_filter({**base, "stargazers_count": 499}, crit, now)[1] == "별 수 부족"
    assert passes_filter({**base, "archived": True}, crit, now)[1] == "보관됨"

    info = classify_paths(["README.md", "skills/pdf/SKILL.md", "skills/pdf/scripts/a.py"])
    assert info == {"kind": "스킬", "scripts": "있음", "has_skill": True}
    assert classify_paths([".claude-plugin/plugin.json", "x.md"])["kind"] == "플러그인"
    assert classify_paths(["README.md", "docs/a.md"]) == {"kind": "코드·도구", "scripts": "없음", "has_skill": False}

    md = ("[a](https://github.com/foo/bar) [b](https://github.com/foo/bar.git) "
          "https://github.com/anthropics/skills https://github.com/topics/ai "
          "https://github.com/self/list https://github.com/baz/qux.")
    assert extract_links(md, {"anthropics"}, "self/list") == ["foo/bar", "baz/qux"]

    existing = [{c: "" for c in OFFICIAL_COLS}]
    existing[0].update({"이름": "skills", "출처 URL": "https://github.com/anthropics/skills",
                        "상태": "적용", "내 메모": "내가 쓴 메모", "최근 변경": "2026-11-01",
                        "라이선스": "미확인", "한 줄 설명": "내가 다듬은 설명"})
    incoming = [
        {**{c: "" for c in OFFICIAL_COLS}, "이름": "skills", "출처 URL": "https://github.com/anthropics/skills",
         "최근 변경": "2026-11-20", "라이선스": "MIT", "상태": "후보", "내 메모": "덮어쓰면 안 됨",
         "한 줄 설명": "덮어쓰면 안 됨"},
        {**{c: "" for c in OFFICIAL_COLS}, "이름": "new", "출처 URL": "https://github.com/anthropics/new",
         "최근 변경": "2026-11-21", "상태": "후보"}]
    changes = []
    added, updated = merge(existing, incoming, ["최근 변경", "라이선스"], "2026-11-29", "앤트로픽 공식", changes)
    assert [r["이름"] for r in added] == ["new"]
    assert [r["이름"] for r in updated] == ["skills"]
    cur = existing[0]
    assert cur["상태"] == "적용" and cur["내 메모"] == "내가 쓴 메모" and cur["한 줄 설명"] == "내가 다듬은 설명"
    assert cur["최근 변경"] == "2026-11-20" and cur["라이선스"] == "MIT" and cur["최근 확인일"] == "2026-11-29"
    assert len(existing) == 2 and len(changes) == 2
    print("자체 시험 통과")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()
    sys.exit(selftest() if args.selftest else run(args.dry_run))
