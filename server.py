import base64
import http.server
import json
import os
import re
import ssl
import sys
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request

PORT = 8000
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PUBLIC_DIR = os.path.join(BASE_DIR, "public")
CONFIG_FILE = os.path.join(BASE_DIR, "config.json")
DEFAULT_USER_AGENT = "python:reddit_user_analyzer:v1.0.0 (by /u/reddit_analyzer_app)"
RETRYABLE_STATUS_CODES = {408, 429, 500, 502, 503, 504, 520, 521, 522, 523, 524}
# Reddit stops listing at about 1,000 items per type, so a listing this long may not be the whole history
REDDIT_LISTING_CAP = 900
GONE_TEXT_RE = re.compile(r"^\[\s*(deleted|removed)\b[^\]]*\]$", re.IGNORECASE)


def load_config():
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def save_config(config):
    try:
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(config, f, indent=4)
        return True
    except Exception as e:
        print(f"Error saving config: {e}")
        return False


class RedditScraper:
    ARCHIVE_BACKENDS = ("arctic_shift", "pullpush")
    ARCHIVE_LABELS = {
        "arctic_shift": "Arctic Shift",
        "pullpush": "PullPush",
    }
    ARCHIVE_TIMEOUTS = {
        "arctic_shift": 15,
        "pullpush": 100,  # it often needs over a minute
    }

    def __init__(self, config=None):
        self.config = config or {}
        self.ssl_context = ssl.create_default_context()
        self.keys_failed = False
        self.last_older_errors = {}
        self.older_reddit = None
        self._last_error_detail = None
        self._dead_backends = {}  # (backend, kind): error. One kind can fail while the other still works.

    def get_headers(self, token=None):
        user_agent = self.config.get("user_agent") or DEFAULT_USER_AGENT
        headers = {"User-Agent": user_agent}
        if token:
            headers["Authorization"] = f"bearer {token}"
        return headers

    def get_oauth_token(self):
        client_id = self.config.get("client_id")
        client_secret = self.config.get("client_secret")
        if not client_id or not client_secret:
            return None

        print(f"Attempting to obtain Reddit OAuth token for Client ID: {client_id}")
        url = "https://www.reddit.com/api/v1/access_token"
        data = urllib.parse.urlencode({"grant_type": "client_credentials"}).encode("utf-8")

        req = urllib.request.Request(url, data=data, method="POST")
        encoded_auth = base64.b64encode(f"{client_id}:{client_secret}".encode("utf-8")).decode("utf-8")
        req.add_header("Authorization", f"Basic {encoded_auth}")
        req.add_header("User-Agent", self.config.get("user_agent") or DEFAULT_USER_AGENT)

        self.keys_failed = True
        try:
            with urllib.request.urlopen(req, context=self.ssl_context, timeout=10) as response:
                res_data = json.loads(response.read().decode("utf-8"))
                token = res_data.get("access_token")
                self.keys_failed = not token
                return token
        except Exception as e:
            print(f"OAuth token generation failed: {e}")
            return None

    def fetch_url(self, url, headers, max_retries=3, timeout=30):
        last_code = 500
        self._last_error_detail = None
        for attempt in range(max_retries):
            req = urllib.request.Request(url, headers=headers)
            try:
                with urllib.request.urlopen(req, context=self.ssl_context, timeout=timeout) as response:
                    return json.loads(response.read().decode("utf-8")), response.getcode()
            except urllib.error.HTTPError as e:
                last_code = e.code
                body = ""
                try:
                    body = e.read().decode("utf-8", errors="replace")
                except Exception:
                    pass
                print(f"HTTP Error for {url} (attempt {attempt + 1}/{max_retries}): {e.code} - {e.reason}")
                if body:
                    print(f"Response Body: {body[:150]}")
                # Fail fast when an archive explicitly reports an outage (e.g. "Technical difficulties").
                if "technical difficulties" in body.lower():
                    self._last_error_detail = "Technical difficulties"
                    return None, e.code
                if e.code in RETRYABLE_STATUS_CODES:
                    if attempt + 1 < max_retries:
                        time.sleep(1.5 * (attempt + 1))
                    continue
                return None, e.code
            except Exception as e:
                last_code = 504 if "timed out" in str(e).lower() else 502
                print(f"Connection error for {url} (attempt {attempt + 1}/{max_retries}): {e}")
                if attempt + 1 < max_retries:
                    time.sleep(1.5 * (attempt + 1))
        return None, last_code

    @staticmethod
    def _is_gone_text(text):
        return bool(GONE_TEXT_RE.match((text or "").strip()))

    @classmethod
    def _says_gone(cls, item):
        return any(cls._is_gone_text(item.get(field)) for field in ("title", "selftext", "body"))

    @staticmethod
    def _oldest_time(items):
        unpinned = [it["created_utc"] for it in items if it.get("created_utc") and not it.get("pinned")]
        if unpinned:
            return min(unpinned)
        return min((it["created_utc"] for it in items if it.get("created_utc")), default=None)

    @staticmethod
    def _not_below(floor, items):
        return [it for it in items if floor is None or not it.get("created_utc") or it["created_utc"] >= floor]

    @classmethod
    def _has_usable_body(cls, item, kind):
        if kind == "submission":
            title_ok = bool(item.get("title")) and not cls._is_gone_text(item.get("title"))
            text = item.get("selftext")
            return title_ok and (not item.get("is_self") or (bool(text) and not cls._is_gone_text(text)))
        body = item.get("body")
        return bool(body) and not cls._is_gone_text(body)

    @staticmethod
    def _build_archive_url(backend, username, kind, before=None, size=100):
        user = urllib.parse.quote(username)
        if backend == "arctic_shift":
            endpoint = "posts" if kind == "submission" else "comments"
            url = f"https://arctic-shift.photon-reddit.com/api/{endpoint}/search?author={user}&limit={size}"
            if before is not None and before != "":
                url += f"&before={before}"
            return url + "&sort=desc"
        url = f"https://api.pullpush.io/reddit/search/{kind}/?author={user}&size={size}"
        if before is not None and before != "":
            url += f"&before={before}"
        return url + "&sort=desc&sort_type=created_utc"

    @staticmethod
    def _number(value):
        """Archives sometimes send null, or a number as text."""
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _parse_submission(d, source_label=None):
        item = {
            "id": d.get("id"),
            "title": d.get("title", ""),
            "url": d.get("url", ""),
            "selftext": d.get("selftext", ""),
            "score": int(RedditScraper._number(d.get("score")) or 0),
            "num_comments": d.get("num_comments", 0),
            "created_utc": RedditScraper._number(d.get("created_utc")),
            "subreddit": d.get("subreddit") or "unknown",
            "permalink": d.get("permalink", ""),
            "is_self": d.get("is_self", False),
            "thumbnail": d.get("thumbnail"),
            "over_18": d.get("over_18", False),
            "pinned": bool(d.get("pinned") or d.get("stickied")),
            "removed_by_category": d.get("removed_by_category"),
        }
        if source_label:
            item["sources"] = [source_label]
        return item

    @staticmethod
    def _parse_comment(d, source_label=None):
        permalink = d.get("permalink", "")
        if not permalink and d.get("id") and d.get("subreddit"):
            link_id = d.get("link_id") or ""
            post_id = link_id[3:] if link_id.startswith("t3_") else link_id
            if post_id:
                permalink = f"/r/{d.get('subreddit')}/comments/{post_id}/_/{d.get('id')}/"
        item = {
            "id": d.get("id"),
            "link_title": d.get("link_title", d.get("title", "")),
            "link_url": d.get("link_url", ""),
            "body": d.get("body", ""),
            "score": int(RedditScraper._number(d.get("score")) or 0),
            "created_utc": RedditScraper._number(d.get("created_utc")),
            "subreddit": d.get("subreddit") or "unknown",
            "permalink": permalink,
            "parent_id": d.get("parent_id"),
        }
        if source_label:
            item["sources"] = [source_label]
        return item

    def scrape_profile_direct(self, username, token=None):
        headers = self.get_headers(token)
        host = "oauth.reddit.com" if token else "www.reddit.com"
        url = f"https://{host}/user/{urllib.parse.quote(username)}/about.json"

        print(f"Fetching user profile: {url}")
        res, _ = self.fetch_url(url, headers)
        if res and "data" in res:
            d = res["data"]
            link_karma = d.get("link_karma", 0)
            comment_karma = d.get("comment_karma", 0)
            return {
                "name": d.get("name", username),
                "created_utc": d.get("created_utc"),
                "link_karma": link_karma,
                "comment_karma": comment_karma,
                "total_karma": link_karma + comment_karma,
                "profile_img": d.get("icon_img"),
                "is_employee": d.get("is_employee", False),
                "is_gold": d.get("is_gold", False),
                "verified": d.get("verified", False),
                "has_verified_email": d.get("has_verified_email", False),
            }
        return None

    def _scrape_listing_direct(self, username, endpoint, parser, token=None, max_items=1000):
        headers = self.get_headers(token)
        host = "oauth.reddit.com" if token else "www.reddit.com"
        items = []
        seen_ids = set()
        after = ""
        page = 0
        reached_end = False

        while len(items) < max_items:
            page += 1
            url = f"https://{host}/user/{urllib.parse.quote(username)}/{endpoint}.json?limit=100&after={after}"
            print(f"Fetching {endpoint} page {page}: {url}")
            res, _ = self.fetch_url(url, headers)
            if not res or "data" not in res or "children" not in res["data"]:
                break

            children = res["data"]["children"]
            if not children:
                reached_end = True
                break

            for child in children:
                if "data" not in child:
                    continue
                parsed = parser(child["data"], "Reddit")
                item_id = parsed.get("id")
                if item_id and item_id in seen_ids:
                    continue
                if item_id:
                    seen_ids.add(item_id)
                items.append(parsed)

            after = res["data"].get("after")
            if not after:
                reached_end = True
                break
            time.sleep(0.5)

        return items[:max_items], reached_end and len(items) <= max_items and len(items) < REDDIT_LISTING_CAP

    def _scrape_listing_archive(self, backend, username, kind, parser, max_items=1000):
        """Fetch up to max_items from one archive backend. Returns (items, reached_end, error)."""
        label = self.ARCHIVE_LABELS.get(backend, backend)
        if (backend, kind) in self._dead_backends:
            return [], False, self._dead_backends[backend, kind]

        items = []
        seen_ids = set()
        before = None
        page = 0
        reached_end = False
        error = None
        headers = self.get_headers()
        timeout = self.ARCHIVE_TIMEOUTS.get(backend, 30)

        # Counts PullPush's repeats too, so results show after one slow page; the next batch fetches the rest
        rows = 0
        while rows < max_items:
            page += 1
            size = 100  # always a full page: a shorter one can hold nothing but the one-second overlap
            url = self._build_archive_url(backend, username, kind, before=before, size=size)
            print(f"Fetching {label} {kind} page {page}: {url}")
            res, code = self.fetch_url(url, headers, max_retries=2, timeout=timeout)
            if not isinstance(res, dict) or not isinstance(res.get("data"), list):
                detail = self._last_error_detail or (
                    res.get("error") if isinstance(res, dict) and res.get("error") else f"HTTP {code}"
                )
                error = f"{label}: {detail}"
                if not items and (self._last_error_detail == "Technical difficulties" or code == 500):
                    self._dead_backends[backend, kind] = error
                break

            data = res["data"]
            if not data:
                reached_end = True
                break

            rows += len(data)
            new_count = 0
            oldest_created = None
            for d in data:
                parsed = parser(d, label)
                item_id = parsed.get("id")
                ts = parsed.get("created_utc")
                if ts is not None:
                    oldest_created = ts if oldest_created is None else min(oldest_created, ts)
                if item_id and item_id in seen_ids:
                    continue
                if item_id:
                    seen_ids.add(item_id)
                items.append(parsed)
                new_count += 1

            if new_count == 0 or oldest_created is None:
                reached_end = True
                break

            # Add +1s overlap so items sharing the same second aren't skipped; seen_ids deduplicates.
            next_before = int(oldest_created) + 1
            if next_before == before and new_count < size:
                reached_end = True
                break
            before = next_before

            if len(data) < size:
                reached_end = True
                break
            time.sleep(0.8)

        # Cutting the list down to max_items means its end wasn't reached after all
        return items[:max_items], reached_end and len(items) <= max_items, error

    @classmethod
    def _merge_item(cls, existing, incoming, kind):
        """Merge two copies of the same item, preferring non-deleted/removed content."""
        merged = dict(existing)
        merged_sources = list(dict.fromkeys([*(existing.get("sources") or []), *(incoming.get("sources") or [])]))
        merged["sources"] = merged_sources

        existing_ok = cls._has_usable_body(existing, kind)
        incoming_ok = cls._has_usable_body(incoming, kind)

        if not existing_ok and incoming_ok:
            for field in ("title", "selftext", "body", "link_title", "url", "permalink"):
                if incoming.get(field):
                    merged[field] = incoming[field]
            if "Reddit" in merged_sources or cls._says_gone(existing):
                merged["archived_status"] = "recovered"
        elif existing_ok and cls._says_gone(incoming) and "Reddit" not in merged_sources:
            # Another archive saw it removed. (A live Reddit copy would prove that it wasn't.)
            merged["archived_status"] = "recovered"

        if not merged.get("permalink") and incoming.get("permalink"):
            merged["permalink"] = incoming["permalink"]
        # An archive may not know the score, but a 0 from Reddit is real
        if "Reddit" not in (existing.get("sources") or []) and (merged.get("score") or 0) == 0 and (incoming.get("score") or 0) != 0:
            merged["score"] = incoming["score"]
        return merged

    def _scrape_all_archives(self, username, kind, parser, max_items=1000):
        """Query all configured archives, merging items and reporting per-backend status."""
        by_id = {}
        fallback_items = []
        any_success = False
        all_answering_reached_end = True
        floor = None
        errors = {}
        active_sources = []

        for backend in self.ARCHIVE_BACKENDS:
            label = self.ARCHIVE_LABELS[backend]
            items, reached_end, err = self._scrape_listing_archive(backend, username, kind, parser, max_items)
            if err:
                errors[label] = err
                if items:
                    # Failed partway after returning some items => incomplete.
                    all_answering_reached_end = False
            else:
                any_success = True
                if not reached_end:
                    all_answering_reached_end = False
                    # Below this only the other archive was heard from, so that waits for the next page
                    floor = max(filter(None, (floor, self._oldest_time(items))), default=None)
            if items:
                active_sources.append(label)

            for item in items:
                item_id = item.get("id")
                if not item_id:
                    fallback_items.append(item)
                elif item_id in by_id:
                    by_id[item_id] = self._merge_item(by_id[item_id], item, kind)
                else:
                    by_id[item_id] = item

        merged = self._not_below(floor, list(by_id.values()) + fallback_items)
        merged.sort(key=lambda it: it.get("created_utc") or 0, reverse=True)
        complete = any_success and all_answering_reached_end and len(merged) <= max_items
        return merged[:max_items], complete, errors, active_sources

    @classmethod
    def _merge_reddit_and_archives(cls, reddit_items, archive_items, kind, reddit_complete):
        """Combine live Reddit items with archived items to surface deleted/removed content."""
        reddit_oldest = cls._oldest_time(reddit_items)
        by_id = {}
        fallback_items = []

        for item in reddit_items:
            item_id = item.get("id")
            if item_id:
                by_id[item_id] = dict(item)
            else:
                fallback_items.append(item)

        for arch in archive_items:
            item_id = arch.get("id")
            if not item_id:
                fallback_items.append(arch)
                continue
            if item_id in by_id:
                by_id[item_id] = cls._merge_item(by_id[item_id], arch, kind)
                continue

            tagged = dict(arch)
            ts = tagged.get("created_utc")
            # Missing from Reddit within Reddit's window => deleted by user or removed from listing.
            # The oldest second itself doesn't count: its other items may be on Reddit's next page.
            if reddit_complete or (reddit_oldest is not None and ts is not None and ts > reddit_oldest):
                tagged.setdefault("archived_status", "deleted_or_removed")
            else:
                tagged.setdefault("archived_status", "archived_older")
            by_id[item_id] = tagged

        combined = list(by_id.values()) + fallback_items
        combined.sort(key=lambda it: it.get("created_utc") or 0, reverse=True)
        return combined

    @classmethod
    def _combine(cls, reddit_items, reddit_complete, archive_items, archive_floor, kind):
        """Merge Reddit with the archives over the stretch of time both cover. Returns (items, trimmed).

        Older items are left for the next page, where both sides can be compared again. trimmed says
        whether any of those came from Reddit.
        """
        merged = cls._merge_reddit_and_archives(reddit_items, archive_items, kind, reddit_complete)
        reddit_floor = None if reddit_complete else cls._oldest_time(reddit_items)
        floor = max((f for f in (archive_floor, reddit_floor) if f is not None), default=None)
        kept = [
            it for it in merged
            if (it.get("pinned") and "Reddit" in (it.get("sources") or []))
            or (
                (floor is None or not it.get("created_utc") or it["created_utc"] >= floor)
                and (
                    "Reddit" in (it.get("sources") or []) or reddit_floor is None
                    or not it.get("created_utc") or it["created_utc"] > reddit_floor
                )
            )
        ]
        kept_ids = {it.get("id") for it in kept}
        return kept, any(it.get("id") not in kept_ids for it in reddit_items)

    def _archive_page(self, username, kind, parser, before):
        """One page from every archive, merged. Returns (items, floor, answered).

        Archives reach back different distances in one page. Below the floor only some of them have been
        heard from, so those items are left for the next page; otherwise the rest would be skipped.
        """
        by_id = {}
        fallback_items = []
        answered = False
        floor = None

        for backend in self.ARCHIVE_BACKENDS:
            label = self.ARCHIVE_LABELS[backend]
            if (backend, kind) in self._dead_backends:
                self.last_older_errors[label] = self._dead_backends[backend, kind]
                continue
            url = self._build_archive_url(backend, username, kind, before=before, size=100)
            timeout = self.ARCHIVE_TIMEOUTS.get(backend, 30)
            res, code = self.fetch_url(url, self.get_headers(), max_retries=2, timeout=timeout)
            if not isinstance(res, dict) or not isinstance(res.get("data"), list):
                detail = self._last_error_detail or (
                    res.get("error") if isinstance(res, dict) and res.get("error") else f"HTTP {code}"
                )
                self.last_older_errors[label] = detail
                if self._last_error_detail == "Technical difficulties":
                    self._dead_backends[backend, kind] = f"{label}: {detail}"
                continue
            answered = True
            page = [parser(d, label) for d in res["data"]]
            oldest = self._oldest_time(page)
            if len(page) >= 100 and oldest is not None:
                floor = oldest if floor is None else max(floor, oldest)
            for parsed in page:
                item_id = parsed.get("id")
                if not item_id:
                    fallback_items.append(parsed)
                elif item_id in by_id:
                    by_id[item_id] = self._merge_item(by_id[item_id], parsed, kind)
                else:
                    by_id[item_id] = parsed

        merged = self._not_below(floor, list(by_id.values()) + fallback_items)
        merged.sort(key=lambda it: it.get("created_utc") or 0, reverse=True)
        return merged, floor, answered

    def fetch_older(self, username, kind, source, before=None, after=None,
                    listed=0, include_archives=True, reddit_complete=False):
        """One page of items older than those already loaded, or None if the source didn't answer.

        listed: how many items Reddit itself has given so far, to recognise its listing limit.
        reddit_complete: everything on Reddit is loaded, so anything else an archive has is missing there.
        """
        parser = self._parse_submission if kind == "submission" else self._parse_comment
        self.last_older_errors = {}
        self.older_reddit = None

        if source == "archive":
            items, _, answered = self._archive_page(username, kind, parser, before)
            if not answered:
                return None
            return self._merge_reddit_and_archives([], items, kind, True) if reddit_complete else items

        user = urllib.parse.quote(username)
        token = self.get_oauth_token()
        host = "oauth.reddit.com" if token else "www.reddit.com"
        endpoint = "submitted" if kind == "submission" else "comments"
        url = f"https://{host}/user/{user}/{endpoint}.json?limit=100&after={after or ''}"
        res, _ = self.fetch_url(url, self.get_headers(token), max_retries=2)
        children = res.get("data", {}).get("children") if isinstance(res, dict) else None
        if children is None:
            return None
        items = [parser(child["data"], "Reddit") for child in children if "data" in child]
        last_page = not items or not res["data"].get("after")
        # An empty page proves nothing (the item we continued from may be gone), so it never counts as complete.
        complete = bool(items) and last_page and listed + len(items) < REDDIT_LISTING_CAP

        trimmed = False
        archive_answered = False
        if include_archives:
            archived, floor, archive_answered = self._archive_page(username, kind, parser, before)
            if archive_answered:
                items, trimmed = self._combine(items, complete, archived, floor, kind)
        self.older_reddit = {
            "reddit_done": last_page and not trimmed,
            "reddit_complete": complete and not trimmed,
            "archive_answered": archive_answered,
        }
        return items

    def analyze_user(self, username, limit=1000, include_archives=True):
        token = self.get_oauth_token()
        profile = None
        submissions = []
        comments = []
        source = "Reddit (OAuth API)" if token else "Reddit (Public API)"
        submissions_complete = False
        comments_complete = False
        archive_errors = {}
        archive_sources = []

        print(f"Using {source}...")
        profile = self.scrape_profile_direct(username, token)
        if profile:
            submissions, submissions_complete = self._scrape_listing_direct(
                username, "submitted", self._parse_submission, token, limit
            )
            comments, comments_complete = self._scrape_listing_direct(
                username, "comments", self._parse_comment, token, limit
            )

        # Both lists answered and are empty: the account was wiped or its history is hidden. That is an
        # answer, unlike a request that failed, so whatever the archives have is missing from Reddit.
        reddit_empty = bool(profile and not submissions and not comments and submissions_complete and comments_complete)
        reddit_ok = bool(profile and (submissions or comments)) or reddit_empty
        # Whether everything Reddit has is loaded, which scrolling needs to know to spot missing items
        submissions_on_reddit = reddit_ok and submissions_complete
        comments_on_reddit = reddit_ok and comments_complete
        if not reddit_ok:
            print("Direct Reddit scraping failed or blocked (403/429). Falling back to all archives...")
            submissions, submissions_complete, sub_errs, sub_srcs = self._scrape_all_archives(
                username, "submission", self._parse_submission, limit
            )
            comments, comments_complete, com_errs, com_srcs = self._scrape_all_archives(
                username, "comment", self._parse_comment, limit
            )
            archive_errors = {**sub_errs, **com_errs}
            archive_sources = list(dict.fromkeys([*sub_srcs, *com_srcs]))
            source = " + ".join(archive_sources) + " Archive" if archive_sources else "Archives (unavailable)"

            timestamps = [
                item["created_utc"]
                for item in (*submissions, *comments)
                if item.get("created_utc")
            ]
            created_utc = min(timestamps) if timestamps else None
            total_sub_score = sum(s["score"] for s in submissions)
            total_com_score = sum(c["score"] for c in comments)

            profile = {
                "name": username,
                "created_utc": created_utc,
                "link_karma": total_sub_score,
                "comment_karma": total_com_score,
                "total_karma": total_sub_score + total_com_score,
                "profile_img": None,
                "is_employee": False,
                "is_gold": False,
                "verified": True,
                "has_verified_email": True,
                "synthesized": True,
            }
        elif include_archives or reddit_empty:
            print("Reddit API succeeded; checking archives for deleted/removed content...")
            arch_subs, arch_sub_done, sub_errs, sub_srcs = self._scrape_all_archives(
                username, "submission", self._parse_submission, limit
            )
            arch_coms, arch_com_done, com_errs, com_srcs = self._scrape_all_archives(
                username, "comment", self._parse_comment, limit
            )
            archive_errors = {**sub_errs, **com_errs}
            archive_sources = list(dict.fromkeys([*sub_srcs, *com_srcs]))
            if arch_subs:
                floor = self._oldest_time(arch_subs) if not arch_sub_done else None
                submissions, trimmed = self._combine(submissions, submissions_complete, arch_subs, floor, "submission")
                submissions_on_reddit = submissions_complete and not trimmed
            submissions_complete = submissions_on_reddit and arch_sub_done
            if arch_coms:
                floor = self._oldest_time(arch_coms) if not arch_com_done else None
                comments, trimmed = self._combine(comments, comments_complete, arch_coms, floor, "comment")
                comments_on_reddit = comments_complete and not trimmed
            comments_complete = comments_on_reddit and arch_com_done
            if archive_sources:
                source = f"{source} + {' + '.join(archive_sources)}"

        subreddits = {}
        for s in submissions:
            sub = s["subreddit"]
            entry = subreddits.setdefault(sub, {
                "submissions_count": 0,
                "comments_count": 0,
                "submissions_score": 0,
                "comments_score": 0,
                "total_score": 0,
            })
            entry["submissions_count"] += 1
            entry["submissions_score"] += s["score"]
            entry["total_score"] += s["score"]

        for c in comments:
            sub = c["subreddit"]
            entry = subreddits.setdefault(sub, {
                "submissions_count": 0,
                "comments_count": 0,
                "submissions_score": 0,
                "comments_score": 0,
                "total_score": 0,
            })
            entry["comments_count"] += 1
            entry["comments_score"] += c["score"]
            entry["total_score"] += c["score"]

        total_actions = len(submissions) + len(comments)
        for data in subreddits.values():
            sub_actions = data["submissions_count"] + data["comments_count"]
            data["percentage"] = round((sub_actions / total_actions) * 100, 2) if total_actions > 0 else 0

        sorted_subreddits = dict(
            sorted(
                subreddits.items(),
                key=lambda item: item[1]["submissions_count"] + item[1]["comments_count"],
                reverse=True,
            )
        )

        return {
            "profile": profile,
            "submissions": submissions,
            "comments": comments,
            "subreddits": sorted_subreddits,
            "metadata": {
                "scrape_time": time.time(),
                "source": source,
                "archive_sources": archive_sources,
                "archive_errors": archive_errors,
                "submissions_total": len(submissions),
                "comments_total": len(comments),
                "submissions_complete": submissions_complete,
                "comments_complete": comments_complete,
                "submissions_on_reddit": submissions_on_reddit,
                "comments_on_reddit": comments_on_reddit,
                "include_archives": include_archives,
                "reddit_empty": reddit_empty,
                "items_analyzed": total_actions,
            },
        }


class RequestHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=PUBLIC_DIR, **kwargs)

    def end_headers(self):
        # Every version runs on the same address, so the browser must check for newer files
        self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def _send_json(self, status_code, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _refuse_other_sites(self):
        """Any website open in the browser can send requests here, so the API answers only this app's own page."""
        host = self.headers.get("Host", "")
        origin = self.headers.get("Origin")
        # The host check stops a foreign domain that has been pointed at this computer
        # Browsers leave Origin out for images and links, but still say which kind of site is asking
        other_site = self.headers.get("Sec-Fetch-Site") in ("cross-site", "same-site")
        if not other_site and host.rsplit(":", 1)[0] in ("localhost", "127.0.0.1") and origin in (None, f"http://{host}"):
            return False
        self._send_json(403, {"error": "Only the app itself can use this"})
        return True

    def do_GET(self):
        parsed_path = urllib.parse.urlparse(self.path)
        path = parsed_path.path
        query = urllib.parse.parse_qs(parsed_path.query)

        if path.startswith("/api/") and self._refuse_other_sites():
            return

        if path == "/api/analyze":
            username = query.get("username", [""])[0].strip()
            raw_limit = query.get("limit", ["1000"])[0]
            raw_include_archives = query.get("include_archives", ["1"])[0].strip().lower()
            include_archives = raw_include_archives not in ("0", "false", "no")

            try:
                limit = int(raw_limit)
                if limit <= 0 or limit > 1000:
                    limit = 1000
            except ValueError:
                limit = 1000

            if not username:
                self._send_json(400, {"error": "Username parameter is required"})
                return

            print(f"API request: analyze user '{username}' (limit: {limit}, include_archives: {include_archives})")
            scraper = RedditScraper(load_config())

            try:
                analysis = scraper.analyze_user(username, limit, include_archives=include_archives)
                analysis["metadata"]["keys_failed"] = scraper.keys_failed
                self._send_json(200, analysis)
            except Exception as e:
                print(f"Analysis failed for {username}: {e}")
                traceback.print_exc()
                self._send_json(500, {"error": str(e)})
            return

        if path == "/api/older":
            param = lambda name: query.get(name, [""])[0].strip()
            username, kind, source = param("username"), param("kind"), param("source")
            before, after, listed = param("before"), param("after"), param("listed")
            if (not username or kind not in ("submission", "comment") or source not in ("reddit", "archive")
                    or not re.fullmatch(r"\d*", before, re.ASCII)
                    or not re.fullmatch(r"\d{0,9}", listed, re.ASCII) or not re.fullmatch(r"(t[13]_\w+)?", after, re.ASCII)):
                self._send_json(400, {"error": "Bad request"})
                return
            scraper = RedditScraper(load_config())
            items = scraper.fetch_older(
                username, kind, source, before, after, listed=int(listed or 0),
                include_archives=param("include_archives") != "0", reddit_complete=param("reddit_complete") == "1",
            )
            if items is None:
                if scraper.last_older_errors:
                    print(f"/api/older failed for {username} ({kind}): {scraper.last_older_errors}")
                self._send_json(502, {"error": "No answer"})
            else:
                payload = {"items": items, **(scraper.older_reddit or {})}
                if scraper.last_older_errors:
                    payload["warnings"] = scraper.last_older_errors
                self._send_json(200, payload)
            return

        if path == "/api/settings":
            config = load_config()
            self._send_json(200, {
                "client_id": config.get("client_id", ""),
                "has_secret": bool(config.get("client_secret")),
                "user_agent": config.get("user_agent", ""),
            })
            return

        return super().do_GET()

    def translate_path(self, path):
        # The base class drops ".." parts, so nothing outside PUBLIC_DIR (config.json!) can be served.
        if path.startswith("/public/"):
            path = path[len("/public"):]
        resolved = super().translate_path(path)
        return resolved if os.path.isfile(resolved) else os.path.join(PUBLIC_DIR, "index.html")

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path

        if self._refuse_other_sites():
            return

        if path == "/api/settings":
            content_length = int(self.headers.get("Content-Length", 0))
            post_data = self.rfile.read(content_length)
            try:
                data = json.loads(post_data.decode("utf-8"))
                current_config = load_config()

                client_id = data.get("client_id", "").strip()
                client_secret = data.get("client_secret", "").strip()
                user_agent = data.get("user_agent", "").strip()

                config = {
                    "client_id": client_id,
                    # A blank secret keeps the saved one; a blank client ID removes both.
                    "client_secret": (client_secret or current_config.get("client_secret", "")) if client_id else "",
                    "user_agent": user_agent or DEFAULT_USER_AGENT,
                }

                success = save_config(config)
                self._send_json(200 if success else 500, {"success": success})
            except Exception as e:
                self._send_json(400, {"error": str(e)})
            return

        self.send_response(404)
        self.end_headers()


class ReusableThreadingHTTPServer(http.server.ThreadingHTTPServer):
    # On Windows this flag lets a second copy share the port, so either one may answer.
    allow_reuse_address = os.name != "nt"


def run():
    try:
        httpd = ReusableThreadingHTTPServer(("127.0.0.1", PORT), RequestHandler)
    except OSError as e:
        sys.exit(f"Can't use port {PORT} ({e}). Reddit Scouter may already be running at http://localhost:{PORT}")
    print(f"Reddit User Analyzer server started on http://localhost:{PORT}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping server...")
        httpd.server_close()
        sys.exit(0)


if __name__ == "__main__":
    run()
