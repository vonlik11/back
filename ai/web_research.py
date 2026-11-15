from __future__ import annotations

import html
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser


HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; MarkEditorialBot/1.0)"}


def _plain(value: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", value or ""))).strip()


class _Results(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.items = []
        self.current = None
        self.capture = None
        self.capture_tag = None
        self.depth = 0

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        classes = attrs.get("class", "").split()
        if tag == "div" and "result" in classes and self.current is None:
            self.current = {"title": "", "url": "", "snippet": ""}
            self.depth = 1
        elif self.current is not None and tag == "div":
            self.depth += 1
        if self.current is not None and tag == "a" and "result__a" in classes:
            self.current["url"] = attrs.get("href", "")
            self.capture = "title"
            self.capture_tag = "a"
        if self.current is not None and "result__snippet" in classes:
            self.capture = "snippet"
            self.capture_tag = tag

    def handle_data(self, data):
        if self.current is not None and self.capture in ("title", "snippet"):
            self.current[self.capture] += data

    def handle_endtag(self, tag):
        if self.current is None:
            return
        if tag == self.capture_tag and self.capture == "title":
            self.capture = None
            self.capture_tag = None
        elif tag == self.capture_tag and self.capture == "snippet":
            self.capture = None
            self.capture_tag = None
        if tag == "div" and self.current is not None:
            self.depth -= 1
        if tag == "div" and self.current and self.depth == 0:
            if self.current.get("title") and self.current.get("url"):
                self.items.append(self.current)
            self.current = None
            self.capture = None
            self.capture_tag = None


def _result_url(value: str) -> str:
    parsed = urllib.parse.urlsplit(html.unescape(value or ""))
    if parsed.hostname and parsed.hostname.endswith("duckduckgo.com"):
        target = urllib.parse.parse_qs(parsed.query).get("uddg", [""])[0]
        return urllib.parse.unquote(target)
    return value


def search_web(query: str, limit: int = 5) -> list[dict[str, str]]:
    query = re.sub(r"\s+", " ", query or "").strip()[:240]
    if not query:
        return []
    url = "https://html.duckduckgo.com/html/?" + urllib.parse.urlencode({"q": query})
    request = urllib.request.Request(url, headers=HEADERS)
    try:
        with urllib.request.urlopen(request, timeout=8) as response:
            body = response.read(1_500_000).decode("utf-8", "replace")
    except (urllib.error.URLError, TimeoutError, OSError):
        return []
    parser = _Results()
    parser.feed(body)
    results = []
    seen = set()
    for item in parser.items:
        title = _plain(item["title"])
        snippet = _plain(item["snippet"])
        target = _result_url(item["url"])
        parsed = urllib.parse.urlsplit(target)
        if parsed.scheme not in ("https", "http") or not parsed.hostname or parsed.username or parsed.password:
            continue
        if parsed.hostname.endswith("duckduckgo.com") or target in seen:
            continue
        seen.add(target)
        results.append({"title": title[:180], "url": target[:800], "snippet": snippet[:600]})
        if len(results) >= max(1, min(limit, 8)):
            break
    if not results:
        params = urllib.parse.urlencode({
            "action": "query", "list": "search", "srsearch": query,
            "format": "json", "utf8": "1", "srlimit": str(max(1, min(limit, 8))),
        })
        fallback = urllib.request.Request("https://ru.wikipedia.org/w/api.php?" + params, headers=HEADERS)
        try:
            with urllib.request.urlopen(fallback, timeout=6) as response:
                data = json.load(response)
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            return []
        for hit in data.get("query", {}).get("search", []):
            title = _plain(hit.get("title", ""))
            if not title:
                continue
            results.append({
                "title": title[:180],
                "url": "https://ru.wikipedia.org/wiki/" + urllib.parse.quote(title.replace(" ", "_")),
                "snippet": _plain(hit.get("snippet", ""))[:600],
            })
    return results


def format_research(results: list[dict[str, str]]) -> str:
    if not results:
        return ""
    return "\n".join(
        f"[{i}] {item['title']}\n{item['snippet']}\nИсточник: {item['url']}"
        for i, item in enumerate(results, 1)
    )
