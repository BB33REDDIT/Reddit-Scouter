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
    def __init__(self, config=None):
        self.config = config or {}
        self.ssl_context = ssl.create_default_context()
        self.keys_failed = False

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

    def fetch_url(self, url, headers, max_retries=3):
        for attempt in range(max_retries):
            req = urllib.request.Request(url, headers=headers)
            try:
                with urllib.request.urlopen(req, context=self.ssl_context, timeout=30) as response:
                    return json.loads(response.read().decode("utf-8")), response.getcode()
            except urllib.error.HTTPError as e:
                print(f"HTTP Error for {url} (attempt {attempt + 1}/{max_retries}): {e.code} - {e.reason}")
                if e.code in (429, 500, 502, 503, 504):
                    time.sleep(1.5 * (attempt + 1))
                    continue
                try:
                    body = e.read().decode("utf-8", errors="replace")
                    print(f"Response Body: {body[:150]}")
                except Exception:
                    pass
                return None, e.code
            except Exception as e:
                print(f"Connection error for {url} (attempt {attempt + 1}/{max_retries}): {e}")
                time.sleep(1.5 * (attempt + 1))
        return None, 500

    @staticmethod
    def _parse_submission(d):
        return {
            "id": d.get("id"),
            "title": d.get("title", ""),
            "url": d.get("url", ""),
            "selftext": d.get("selftext", ""),
            "score": d.get("score", 0),
            "num_comments": d.get("num_comments", 0),
            "created_utc": d.get("created_utc"),
            "subreddit": d.get("subreddit") or "unknown",
            "permalink": d.get("permalink", ""),
            "is_self": d.get("is_self", False),
            "thumbnail": d.get("thumbnail"),
            "over_18": d.get("over_18", False),
        }

    @staticmethod
    def _parse_comment(d):
        return {
            "id": d.get("id"),
            "link_title": d.get("link_title", d.get("title", "")),
            "link_url": d.get("link_url", ""),
            "body": d.get("body", ""),
            "score": d.get("score", 0),
            "created_utc": d.get("created_utc"),
            "subreddit": d.get("subreddit") or "unknown",
            "permalink": d.get("permalink", ""),
            "parent_id": d.get("parent_id"),
        }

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
        after = ""
        page = 0

        while len(items) < max_items:
            page += 1
            url = f"https://{host}/user/{urllib.parse.quote(username)}/{endpoint}.json?limit=100&after={after}"
            print(f"Fetching {endpoint} page {page}: {url}")
            res, _ = self.fetch_url(url, headers)
            if not res or "data" not in res or "children" not in res["data"]:
                break

            children = res["data"]["children"]
            if not children:
                break

            items.extend(parser(child["data"]) for child in children if "data" in child)

            after = res["data"].get("after")
            if not after:
                break
            time.sleep(0.5)

        return items[:max_items]

    def _scrape_listing_pullpush(self, username, endpoint, parser, max_items=1000):
        items = []
        before = None
        page = 0
        headers = {"User-Agent": "python:reddit_user_analyzer:v1.0.0 (fallback)"}

        while len(items) < max_items:
            page += 1
            url = f"https://api.pullpush.io/reddit/search/{endpoint}/?author={urllib.parse.quote(username)}&size=100"
            if before is not None:
                url += f"&before={before}"

            print(f"Fetching Pullpush {endpoint} page {page}: {url}")
            res, _ = self.fetch_url(url, headers)
            if not res or not res.get("data"):
                break

            data = res["data"]
            items.extend(parser(d) for d in data)

            oldest_created = data[-1].get("created_utc")
            if not oldest_created or int(oldest_created) == before:
                break
            before = int(oldest_created)

            if len(data) < 100:
                break
            time.sleep(1.0)

        return items[:max_items]

    def fetch_older(self, username, kind, source, before=None, after=None):
        """One page of items older than those already loaded, or None if the source didn't answer."""
        user = urllib.parse.quote(username)
        parser = self._parse_submission if kind == "submission" else self._parse_comment

        if source == "archive":
            url = f"https://api.pullpush.io/reddit/search/{kind}/?author={user}&size=100"
            if before:
                url += f"&before={before}"
            res, _ = self.fetch_url(url, {"User-Agent": DEFAULT_USER_AGENT}, max_retries=2)
            items = res.get("data") if res else None
        else:
            token = self.get_oauth_token()
            host = "oauth.reddit.com" if token else "www.reddit.com"
            endpoint = "submitted" if kind == "submission" else "comments"
            url = f"https://{host}/user/{user}/{endpoint}.json?limit=100&after={after or ''}"
            res, _ = self.fetch_url(url, self.get_headers(token), max_retries=2)
            children = res.get("data", {}).get("children") if res else None
            items = None if children is None else [child["data"] for child in children if "data" in child]

        return None if items is None else [parser(d) for d in items]

    def analyze_user(self, username, limit=1000):
        token = self.get_oauth_token()
        profile = None
        submissions = []
        comments = []
        source = "Reddit (OAuth API)" if token else "Reddit (Public API)"

        print(f"Using {source}...")
        profile = self.scrape_profile_direct(username, token)
        if profile:
            submissions = self._scrape_listing_direct(username, "submitted", self._parse_submission, token, limit)
            comments = self._scrape_listing_direct(username, "comments", self._parse_comment, token, limit)

        if not profile or (not submissions and not comments):
            print("Direct Reddit scraping failed or blocked (403/429). Falling back to Pullpush API...")
            source = "Pullpush API Archive"
            submissions = self._scrape_listing_pullpush(username, "submission", self._parse_submission, limit)
            comments = self._scrape_listing_pullpush(username, "comment", self._parse_comment, limit)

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
                "submissions_total": len(submissions),
                "comments_total": len(comments),
                "items_analyzed": total_actions,
            },
        }


class RequestHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=PUBLIC_DIR, **kwargs)

    def _send_json(self, status_code, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def end_headers(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        super().end_headers()

    def do_OPTIONS(self):
        self.send_response(200)
        self.end_headers()

    def do_GET(self):
        parsed_path = urllib.parse.urlparse(self.path)
        path = parsed_path.path
        query = urllib.parse.parse_qs(parsed_path.query)

        if path == "/api/analyze":
            username = query.get("username", [""])[0].strip()
            raw_limit = query.get("limit", ["1000"])[0]

            try:
                limit = int(raw_limit)
                if limit <= 0 or limit > 1000:
                    limit = 1000
            except ValueError:
                limit = 1000

            if not username:
                self._send_json(400, {"error": "Username parameter is required"})
                return

            print(f"API request: analyze user '{username}' (limit: {limit})")
            scraper = RedditScraper(load_config())

            try:
                analysis = scraper.analyze_user(username, limit)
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
            before, after = param("before"), param("after")
            if (not username or kind not in ("submission", "comment") or source not in ("reddit", "archive")
                    or not re.fullmatch(r"\d*", before, re.ASCII) or not re.fullmatch(r"(t[13]_\w+)?", after, re.ASCII)):
                self._send_json(400, {"error": "Bad request"})
                return
            items = RedditScraper(load_config()).fetch_older(username, kind, source, before, after)
            if items is None:
                self._send_json(502, {"error": "No answer"})
            else:
                self._send_json(200, {"items": items})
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
