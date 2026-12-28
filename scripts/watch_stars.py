#!/usr/bin/env python3
"""监控 GitHub 公开标星仓库的新 Release，并通过 PushPlus 推送到微信。

用法：
    python scripts/watch_stars.py             # Actions 中运行：检查 -> 推送 -> 保存状态
    python scripts/watch_stars.py --dry-run   # 仅查看当前公开标星仓库的 Release，不推送、不写状态
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

API = "https://api.github.com"
PUSHPLUS_URL = "https://www.pushplus.plus/send"

USER = os.environ.get("GITHUB_USER", "pklfc898").strip()
PUSHPLUS_TOKEN = os.environ.get("PUSHPLUS_TOKEN", "").strip()
API_TOKEN = os.environ.get("API_TOKEN", "").strip()
STATE_FILE = Path(os.environ.get("STATE_FILE", "state.json"))

RELEASES_PER_REPO = 30
MAX_RECORDED_IDS = 100
MAX_MESSAGE_BYTES = 3000
REQUEST_TIMEOUT = 30


class RateLimitError(RuntimeError):
    """GitHub API 触发限流；本轮应停止继续查询，保留原有状态。"""


def api_headers() -> dict[str, str]:
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "pklfc898-star-watch",
    }
    if API_TOKEN:
        headers["Authorization"] = f"Bearer {API_TOKEN}"
    return headers


def api_get(url: str, allow: tuple[int, ...] = ()) -> Any:
    req = urllib.request.Request(url, headers=api_headers())
    try:
        with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
            raw = resp.read()
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as exc:
        remaining = exc.headers.get("X-RateLimit-Remaining", "") if exc.headers else ""
        retry_after = exc.headers.get("Retry-After", "") if exc.headers else ""
        if exc.code in allow:
            return None
        if exc.code in (403, 429) and (remaining == "0" or retry_after):
            raise RateLimitError(f"GET {url} -> HTTP {exc.code}（限流）") from exc
        detail = exc.read().decode("utf-8", "replace")[:300]
        raise RuntimeError(f"GET {url} -> HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"GET {url} 失败: {exc.reason}") from exc


def list_starred(user: str) -> list[dict[str, Any]]:
    """列出用户的公开标星仓库（/users/{user}/starred 不包含私有标星）。"""
    repos: list[dict[str, Any]] = []
    seen: set[str] = set()
    page = 1
    while True:
        url = f"{API}/users/{urllib.parse.quote(user)}/starred?per_page=100&page={page}"
        batch = api_get(url)
        if not isinstance(batch, list):
            raise RuntimeError(f"GitHub 返回了无法识别的 Star 列表: {type(batch).__name__}")
        for repo in batch:
            full = repo.get("full_name") if isinstance(repo, dict) else None
            if isinstance(full, str) and full not in seen:
                seen.add(full)
                repos.append(repo)
        if len(batch) < 100:
            break
        page += 1
        if page > 200:
            raise RuntimeError("Star 列表页数异常，停止翻页")
    return repos


def fetch_releases(full_name: str) -> list[dict[str, Any]]:
    """返回仓库最近的正式/预发布 Release（过滤草稿）。"""
    url = f"{API}/repos/{full_name}/releases?per_page={RELEASES_PER_REPO}"
    data = api_get(url, allow=(404, 409))
    if data is None:
        return []
    if not isinstance(data, list):
        raise RuntimeError(f"{full_name} 的 Release 响应格式异常")
    return [r for r in data if isinstance(r, dict) and not r.get("draft")]


def load_state(path: Path) -> dict[str, Any]:
    if not path.exists() or not path.read_text(encoding="utf-8").strip():
        return {"version": 1, "repos": {}}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("repos", {}), dict):
        raise ValueError(f"状态文件格式异常: {path}")
    data.setdefault("repos", {})
    return data


def save_state(path: Path, repos: dict[str, Any]) -> None:
    payload = {"version": 1, "repos": repos}
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    tmp.replace(path)


def release_event(full_name: str, release: dict[str, Any]) -> dict[str, Any]:
    tag = str(release.get("tag_name") or "").strip() or "(无标签)"
    name = str(release.get("name") or "").strip()
    return {
        "kind": "release",
        "repo": full_name,
        "tag": tag[:80],
        "name": name[:120],
        "url": str(release.get("html_url") or ""),
        "prerelease": bool(release.get("prerelease")),
    }


def render_event(event: dict[str, Any]) -> str:
    flag = "（预发布）" if event["prerelease"] else ""
    lines = [f"📦 {event['repo']} 发布 {event['tag']}{flag}"]
    if event["name"] and event["name"] != event["tag"]:
        lines.append(event["name"])
    if event["url"]:
        lines.append(event["url"])
    return "\n".join(lines)


def chunk_events(events: list[dict[str, Any]], limit: int = MAX_MESSAGE_BYTES) -> list[list[dict[str, Any]]]:
    """按 UTF-8 字节数把事件分成多条消息，避免单条 PushPlus 内容超限。"""
    chunks: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    current_size = 0
    for event in events:
        block_size = len(render_event(event).encode("utf-8")) + 2  # "\n\n" 分隔符
        if current and current_size + block_size > limit:
            chunks.append(current)
            current = []
            current_size = 0
        current.append(event)
        current_size += block_size
    if current:
        chunks.append(current)
    return chunks


def post_pushplus(payload: dict[str, Any]) -> tuple[int, str]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        PUSHPLUS_URL,
        data=data,
        headers={"Content-Type": "application/json; charset=utf-8", "User-Agent": "pklfc898-star-watch"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")[:300]
        raise RuntimeError(f"PushPlus HTTP {exc.code}: {body}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"PushPlus 请求失败: {exc.reason}") from exc


def notify(events: list[dict[str, Any]]) -> None:
    if not PUSHPLUS_TOKEN:
        raise RuntimeError("未配置 PUSHPLUS_TOKEN，无法推送")
    chunks = chunk_events(events)
    for index, chunk in enumerate(chunks, 1):
        if len(chunks) == 1:
            title = f"GitHub Star 更新：{len(events)} 个新 Release"
        else:
            title = f"GitHub Star 更新（{index}/{len(chunks)}）：{len(events)} 个新 Release"
        content = "\n\n".join(render_event(e) for e in chunk)
        payload = {
            "token": PUSHPLUS_TOKEN,
            "title": title,
            "content": content,
            "template": "markdown",
        }
        status, body = post_pushplus(payload)
        try:
            result = json.loads(body)
        except json.JSONDecodeError:
            result = {}
        if status != 200 or result.get("code") != 200:
            raise RuntimeError(f"PushPlus 推送失败: HTTP {status} {body[:300]}")
        print(f"[pushplus] 已发送第 {index}/{len(chunks)} 条：{result.get('msg', 'ok')}")


def check_all(old_repos: dict[str, Any], starred: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """对比旧状态与最新 Release，返回 (新事件列表, 新状态)。"""
    events: list[dict[str, Any]] = []
    new_repos: dict[str, Any] = {}
    for index, repo in enumerate(starred):
        full = repo["full_name"]
        old = old_repos.get(full)
        try:
            releases = fetch_releases(full)
        except RateLimitError as exc:
            print(f"[warn] GitHub API 限流，本轮停止继续查询：{exc}", file=sys.stderr)
            if old is not None:
                new_repos[full] = old
            for rest in starred[index + 1:]:
                rest_full = rest["full_name"]
                if rest_full in old_repos:
                    new_repos[rest_full] = old_repos[rest_full]
            break
        except Exception as exc:  # 单个仓库失败不影响其他仓库
            print(f"[warn] 跳过 {full}: {exc}", file=sys.stderr)
            if old is not None:
                new_repos[full] = old
            continue

        release_ids = [str(r["id"]) for r in releases if r.get("id") is not None]
        if old is not None:
            seen = {str(x) for x in old.get("releases", [])}
            for release in releases:
                if release.get("id") is None:
                    continue
                rid = str(release["id"])
                if rid not in seen:
                    events.append(release_event(full, release))
        old_ids = [str(x) for x in (old or {}).get("releases", [])]
        merged = release_ids + [i for i in old_ids if i not in release_ids]
        new_repos[full] = {"releases": merged[:MAX_RECORDED_IDS]}
        time.sleep(0.05)  # 轻微节流，避免突发请求
    return events, new_repos


def dry_run() -> None:
    if not USER:
        sys.exit("GITHUB_USER 为空")
    try:
        starred = list_starred(USER)
    except Exception as exc:
        sys.exit(f"获取公开 Star 列表失败: {exc}")
    print(f"公开标星仓库（{USER}）：{len(starred)} 个")
    for repo in starred:
        full = repo["full_name"]
        try:
            releases = fetch_releases(full)
        except Exception as exc:
            print(f"- {full}: 查询失败（{exc}）")
            continue
        latest = releases[0] if releases else None
        if latest:
            flag = "（预发布）" if latest.get("prerelease") else ""
            print(f"- {full}: 最新 {latest.get('tag_name', '')}{flag}")
        else:
            print(f"- {full}: 暂无 Release")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="监控公开标星仓库的新 Release 并推送到 PushPlus")
    parser.add_argument("--dry-run", action="store_true", help="只查询并打印最新 Release，不推送、不写状态")
    args = parser.parse_args(argv)

    if args.dry_run:
        dry_run()
        return

    if not USER:
        sys.exit("GITHUB_USER 为空")
    if not PUSHPLUS_TOKEN:
        sys.exit("未配置 PUSHPLUS_TOKEN：请在仓库 Settings -> Secrets and variables -> Actions 中添加")

    try:
        state = load_state(STATE_FILE)
    except Exception as exc:
        sys.exit(f"读取状态文件失败: {exc}")
    old_repos: dict[str, Any] = state["repos"]

    try:
        starred = list_starred(USER)
    except Exception as exc:
        sys.exit(f"获取公开 Star 列表失败: {exc}")

    print(f"公开标星仓库：{len(starred)} 个；已有状态：{len(old_repos)} 个；每仓库保留最近 {RELEASES_PER_REPO} 个 Release")
    events, new_repos = check_all(old_repos, starred)

    if events:
        notify(events)  # 推送失败会抛异常并退出，状态不落盘，下次重试
        print(f"已推送 {len(events)} 条新 Release")
    else:
        print("没有发现新 Release")

    save_state(STATE_FILE, new_repos)
    print(f"状态已保存：{len(new_repos)} 个仓库")


if __name__ == "__main__":
    main()
