import http.client
import json
import os
import tempfile
import threading
import unittest
import urllib.parse
from unittest import mock

import server


class Test(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        patch = mock.patch.object(server, "CONFIG_FILE", os.path.join(folder.name, "config.json"))
        patch.start()
        self.addCleanup(patch.stop)
        self.httpd = server.ReusableThreadingHTTPServer(("127.0.0.1", 0), server.RequestHandler)
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        threading.Thread(target=self.httpd.serve_forever, args=(0.05,), daemon=True).start()

    def request(self, method, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=5)
        self.addCleanup(conn.close)
        conn.request(method, path, body and json.dumps(body))
        return conn.getresponse().read()

    def test_only_public_files_are_served(self):
        index = self.request("GET", "/")
        self.assertIn(b"Reddit Scouter", index)
        self.assertIn(b".band", self.request("GET", "/style.css?v=2"))
        self.assertIn(b".band", self.request("GET", "/public/style.css"))
        for path in ("/../server.py", "/..%2fserver.py", "/public/..%2fserver.py", "/public/../server.py",
                     "/..%5cserver.py", "/public/..%5cserver.py", "/%2e%2e/server.py",
                     "/" + server.BASE_DIR.replace("\\", "/") + "/server.py"):
            self.assertEqual(self.request("GET", path), index, path)

    def test_blank_secret_is_kept_until_the_client_id_is_cleared(self):
        def save(client_id, secret):
            self.request("POST", "/api/settings", {"client_id": client_id, "client_secret": secret, "user_agent": ""})
            return server.load_config()["client_secret"]

        self.assertEqual(save("id", "secret"), "secret")
        self.assertEqual(save("id", ""), "secret")
        self.assertEqual(save("", ""), "")

    def test_only_the_app_itself_can_use_the_api(self):
        own = f"localhost:{self.httpd.server_port}"
        keys = json.dumps({"client_id": "id", "client_secret": "secret", "user_agent": ""})

        def status(method, path, host=own, origin=None, site=None):
            conn = http.client.HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=5)
            self.addCleanup(conn.close)
            conn.request(method, path, keys if method == "POST" else None, {"Host": host, **({"Origin": origin} if origin else {}), **({"Sec-Fetch-Site": site} if site else {})})
            reply = conn.getresponse()
            self.assertIsNone(reply.getheader("Access-Control-Allow-Origin"))
            return reply.status

        for path in ("/api/settings", "/api/older", "/api/analyze?username=bob"):
            self.assertEqual(status("GET", path, origin="https://evil.example"), 403, path)
            self.assertEqual(status("GET", path, host="evil.example"), 403, path)
            self.assertEqual(status("GET", path, site="cross-site"), 403, path)
        for origin in ("https://evil.example", "null", "http://localhost:1"):
            self.assertEqual(status("POST", "/api/settings", origin=origin), 403, origin)
        self.assertEqual(server.load_config(), {})

        for host in (own, own.replace("localhost", "127.0.0.1")):
            self.assertEqual(status("GET", "/api/settings", host=host), 200)
            self.assertEqual(status("GET", "/api/settings", host=host, site="same-origin"), 200)
            self.assertEqual(status("POST", "/api/settings", host=host, origin=f"http://{host}"), 200)
        self.assertEqual(server.load_config()["client_id"], "id")

    def test_browsers_check_for_newer_files(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=5)
        self.addCleanup(conn.close)
        conn.request("GET", "/app.js")
        self.assertEqual(conn.getresponse().getheader("Cache-Control"), "no-cache")

    def test_a_live_score_of_zero_is_kept(self):
        def copy(source, score):
            return {"id": "a", "body": "hi", "score": score, "created_utc": 5.0, "sources": [source]}

        merge = server.RedditScraper._merge_item
        self.assertEqual(merge(copy("Reddit", 0), copy("PullPush", 1), "comment")["score"], 0)
        self.assertEqual(merge(copy("Arctic Shift", 0), copy("PullPush", 7), "comment")["score"], 7)

    def test_an_answer_that_is_a_list_counts_as_a_failure(self):
        scraper = server.RedditScraper()
        with mock.patch.object(scraper, "fetch_url", return_value=([], 200)):
            self.assertIn("PullPush", scraper.analyze_user("bob", 100)["metadata"]["archive_errors"])
            self.assertIsNone(scraper.fetch_older("bob", "comment", "archive"))
            self.assertIsNone(scraper.fetch_older("bob", "comment", "reddit"))

    def test_older_tells_the_end_of_a_history_from_a_failure(self):
        ask = "/api/older?username=bob&kind=comment&source=archive&before=1700000000"
        for answer, expected in [
            (({"data": []}, 200), {"items": []}),
            ((None, 500), {"error": "No answer"}),
            (({"data": [{"id": "a", "body": "hi"}]}, 200), None),
        ]:
            with mock.patch.object(server.RedditScraper, "fetch_url", return_value=answer) as fetch:
                reply = json.loads(self.request("GET", ask))
            self.assertIn("comment/?author=bob&size=100&before=1700000000", fetch.call_args[0][0])
            if expected:
                self.assertEqual(reply, expected)
            else:
                self.assertEqual(reply["items"][0]["body"], "hi")

    def test_older_rejects_odd_parameters(self):
        with mock.patch.object(server.RedditScraper, "fetch_url") as fetch:
            for bad in ("kind=comment&source=archive", "username=b&kind=x&source=archive", "username=b&kind=comment&source=x",
                        "username=b&kind=comment&source=archive&before=1%26size=9", "username=b&kind=comment&source=reddit&after=t1_a%26b"):
                self.assertEqual(json.loads(self.request("GET", "/api/older?" + bad)), {"error": "Bad request"}, bad)
            fetch.assert_not_called()

    def test_older_survives_single_archive_failure(self):
        def fake_fetch(url, headers, max_retries=3, timeout=30):
            if "arctic-shift.photon-reddit.com" in url:
                return None, 500
            return {"data": [{"id": "c1", "body": "archived body", "created_utc": 1700000000, "subreddit": "test", "link_id": "t3_p1"}]}, 200

        with mock.patch.object(server.RedditScraper, "fetch_url", side_effect=fake_fetch):
            reply = json.loads(self.request("GET", "/api/older?username=bob&kind=comment&source=archive&before=1700000100"))
        self.assertEqual(len(reply["items"]), 1)
        self.assertEqual(reply["items"][0]["body"], "archived body")
        self.assertEqual(reply["items"][0]["permalink"], "/r/test/comments/p1/_/c1/")
        self.assertIn("Arctic Shift", reply["warnings"])

    def test_analyze_merges_archives_and_reports_partial_error(self):
        def fake_fetch(url, headers, max_retries=3, timeout=30):
            if "reddit.com" in url:
                return None, 403
            if "arctic-shift.photon-reddit.com" in url:
                return None, 500
            if "search/submission" in url:
                return {"data": [{"id": "s1", "title": "Post", "selftext": "Hello", "created_utc": 1700000100, "subreddit": "pics", "score": 5}]}, 200
            if "search/comment" in url:
                if "before=" not in url:
                    # Page 1 full page of 100 items, two sharing the oldest second
                    page1 = [
                        {"id": f"c{i}", "body": f"msg {i}", "created_utc": 1700000200 - i, "subreddit": "pics", "score": 1}
                        for i in range(99)
                    ]
                    page1.append({"id": "c99", "body": "same sec 1", "created_utc": 1700000101, "subreddit": "pics", "score": 1})
                    return {"data": page1}, 200
                # Page 2 fails partway
                return None, 504
            return None, 404

        with mock.patch.object(server.RedditScraper, "fetch_url", side_effect=fake_fetch), mock.patch("time.sleep"):
            reply = json.loads(self.request("GET", "/api/analyze?username=bob&limit=200"))

        meta = reply["metadata"]
        self.assertTrue(meta["submissions_complete"])
        self.assertFalse(meta["comments_complete"])
        self.assertEqual(meta["submissions_total"], 1)
        self.assertEqual(meta["comments_total"], 100)
        self.assertIn("Arctic Shift", meta["archive_errors"])
        self.assertIn("PullPush", meta["archive_errors"])

    def test_analyze_recovers_removed_and_deleted_items_when_reddit_works(self):
        def fake_fetch(url, headers, max_retries=3, timeout=30):
            if "about.json" in url:
                return {"data": {"name": "alice", "created_utc": 1600000000, "link_karma": 10, "comment_karma": 20}}, 200
            if "submitted.json" in url:
                return {"data": {"children": [
                    {"data": {"id": "p1", "title": "Removed post", "selftext": "[removed]", "is_self": True, "created_utc": 1700000500, "subreddit": "news", "score": 12, "removed_by_category": "moderator"}},
                ], "after": None}}, 200
            if "comments.json" in url:
                return {"data": {"children": [
                    {"data": {"id": "c_live", "body": "still here", "created_utc": 1700000400, "subreddit": "news", "score": 3}},
                ], "after": None}}, 200
            if "arctic-shift.photon-reddit.com/api/posts" in url:
                return {"data": [
                    {"id": "p1", "title": "Removed post", "selftext": "Original post body", "is_self": True, "created_utc": 1700000500, "subreddit": "news", "score": 10},
                ]}, 200
            if "arctic-shift.photon-reddit.com/api/comments" in url:
                return {"data": [
                    {"id": "c_live", "body": "still here", "created_utc": 1700000400, "subreddit": "news", "score": 2},
                    {"id": "c_deleted", "body": "user deleted this later", "created_utc": 1700000450, "subreddit": "news", "score": 7},
                ]}, 200
            if "api.pullpush.io" in url:
                return {"data": []}, 200
            return None, 404

        with mock.patch.object(server.RedditScraper, "fetch_url", side_effect=fake_fetch), mock.patch("time.sleep"):
            reply = json.loads(self.request("GET", "/api/analyze?username=alice&limit=100&include_archives=1"))

        subs = {s["id"]: s for s in reply["submissions"]}
        coms = {c["id"]: c for c in reply["comments"]}
        self.assertEqual(subs["p1"]["selftext"], "Original post body")
        self.assertEqual(subs["p1"]["archived_status"], "recovered")
        self.assertEqual(subs["p1"]["score"], 12)
        self.assertEqual(coms["c_deleted"]["archived_status"], "deleted_or_removed")
        self.assertEqual(coms["c_deleted"]["body"], "user deleted this later")


NOW = 1_700_000_000


def comments(numbers, gap=1000, **extra):
    """c0 is the newest; each later number is one gap older."""
    return [{"id": f"c{n}", "body": f"text {n}", "created_utc": NOW - n * gap, "subreddit": "x", "score": 1, **extra} for n in numbers]


class HistoryTest(unittest.TestCase):
    """Whole lookups against a pretend Reddit and two pretend archives, read to the end like the page does."""

    def sources(self, arctic, pullpush, reddit=None):
        def fetch(_, url, headers, max_retries=3, timeout=30):
            query = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
            for host, data in (("arctic-shift", arctic), ("pullpush", pullpush)):
                if host in url:
                    if "/posts/" in url or "/submission/" in url:
                        return {"data": []}, 200
                    size = int(query.get("limit") or query.get("size"))
                    return {"data": [dict(d) for d in data if d["created_utc"] < int(query.get("before") or NOW + 9)][:size]}, 200
            if reddit is None:
                return None, 403
            if "about.json" in url:
                return {"data": {"name": "bob", "created_utc": 1}}, 200
            if "submitted.json" in url:
                return {"data": {"children": [], "after": None}}, 200
            listing = reddit[:1000]
            start = next((i + 1 for i, d in enumerate(listing) if "t1_" + d["id"] == query.get("after")), 0)
            page = listing[start:start + 100]
            after = "t1_" + page[-1]["id"] if page and start + 100 < len(listing) else None
            return {"data": {"children": [{"data": dict(d)} for d in page], "after": after}}, 200

        for patch in (mock.patch.object(server.RedditScraper, "fetch_url", fetch), mock.patch("time.sleep"), mock.patch("builtins.print")):
            patch.start()
            self.addCleanup(patch.stop)

    def read_everything(self, limit=100):
        result = server.RedditScraper().analyze_user("bob", limit)
        meta = result["metadata"]
        found = {c["id"]: c for c in result["comments"]}
        on_reddit = meta["comments_on_reddit"]
        source = "archive" if result["profile"].get("synthesized") or on_reddit else "reddit"
        done = meta["comments_complete"]
        while not done:
            scraper = server.RedditScraper()
            before = int(min(c["created_utc"] for c in found.values())) + 1
            listed = [c for c in found.values() if "Reddit" in c["sources"]]
            after = "t1_" + min(reversed(listed), key=lambda c: c["created_utc"])["id"] if listed else None
            page = scraper.fetch_older("bob", "comment", source, before, after, listed=len(listed), reddit_complete=on_reddit)
            fresh = {c["id"]: c for c in page if c["id"] not in found}
            found.update(fresh)
            if scraper.older_reddit and scraper.older_reddit["reddit_done"]:
                source, on_reddit = "archive", scraper.older_reddit["reddit_complete"]
            elif not fresh and source == "reddit":
                source = "archive"
            elif not fresh:
                done = True
        return found

    def marked(self, found, status="deleted_or_removed"):
        return {id for id, c in found.items() if c.get("archived_status") == status}

    def test_items_past_reddits_listing_limit_are_not_called_deleted(self):
        everything = comments(range(1400))
        self.sources(everything[:600] + everything[990:], [], reddit=everything[:990])
        found = self.read_everything(limit=1000)
        self.assertEqual(len(found), 1400)
        self.assertEqual(self.marked(found), set())

    def test_items_posted_in_the_same_second_are_not_called_deleted(self):
        everything = comments(range(300), gap=0)
        for n, c in enumerate(everything):
            c["created_utc"] -= n // 3 * 50  # threes share a second, so pages of 100 split one
        self.sources(everything, [], reddit=everything)
        self.assertEqual(self.marked(self.read_everything()), set())

    def test_scrolling_finds_what_only_one_archive_has(self):
        sparse = comments(range(60), gap=10_000)
        for c in sparse:
            c.update(id="p" + c["id"], created_utc=c["created_utc"] - 500)
        self.sources(comments(range(600)), sparse)
        self.assertEqual(len(self.read_everything()), 660)

    def test_without_reddit_one_archive_can_show_what_the_other_saw_removed(self):
        for gone_first in (True, False):
            pair = [comments([0], body="[removed]"), comments([0], body="rude words")]
            self.sources(*(pair if gone_first else reversed(pair)))
            comment = self.read_everything()["c0"]
            self.assertEqual((comment["body"], comment.get("archived_status")), ("rude words", "recovered"))

    def test_deletions_are_marked_in_every_batch(self):
        everything = comments(range(500))
        deleted = {c["id"] for c in everything[::10]}
        self.sources(everything, [], reddit=[c for c in everything if c["id"] not in deleted])
        found = self.read_everything()
        self.assertEqual(len(found), 500)
        self.assertEqual(self.marked(found), deleted)

    def test_a_first_load_cut_off_at_the_limit_is_not_complete(self):
        second = comments(range(80))
        for c in second:
            c.update(id="p" + c["id"], created_utc=c["created_utc"] - 500)
        self.sources(comments(range(60)), second)
        self.assertEqual(len(self.read_everything()), 140)

    def test_a_wiped_account_has_everything_marked(self):
        self.sources(comments(range(250)), comments(range(0, 250, 2)), reddit=[])
        result = server.RedditScraper().analyze_user("bob", 100)
        self.assertTrue(result["metadata"]["reddit_empty"])
        self.assertEqual(result["profile"]["created_utc"], 1)  # the real join date, not a guess from the archives
        found = self.read_everything()
        self.assertEqual(len(found), 250)
        self.assertEqual(self.marked(found), set(found))

    def test_reddit_failing_is_not_mistaken_for_a_wiped_account(self):
        self.sources(comments(range(50)), [], reddit=[])
        answer = server.RedditScraper.fetch_url
        for failing in ("submitted.json", "comments.json", ".json?"):
            def fetch(scraper, url, *args, **kwargs):
                return (None, 503) if failing in url else answer(scraper, url, *args, **kwargs)
            with mock.patch.object(server.RedditScraper, "fetch_url", fetch):
                result = server.RedditScraper().analyze_user("bob", 100)
            self.assertFalse(result["metadata"]["reddit_empty"], failing)
            self.assertEqual(len(result["comments"]), 50)
            self.assertEqual(self.marked({c["id"]: c for c in result["comments"]}), set(), failing)

    def test_missing_or_text_numbers_from_an_archive_do_not_crash(self):
        odd = comments(range(4))
        odd[0]["score"] = None
        odd[1]["score"] = "7"
        odd[2]["created_utc"] = str(odd[2]["created_utc"])
        odd[3]["created_utc"] = None
        scraper = server.RedditScraper()
        with mock.patch.object(scraper, "fetch_url", lambda url, *a, **k: (None, 403) if "reddit.com/user" in url else ({"data": [] if "submission" in url or "posts" in url else odd}, 200)), \
                mock.patch("builtins.print"), mock.patch("time.sleep"):
            found = {c["id"]: c for c in scraper.analyze_user("bob", 100)["comments"]}
        self.assertEqual([found[f"c{n}"]["score"] for n in range(4)], [0, 7, 1, 1])
        self.assertEqual(found["c2"]["created_utc"], NOW - 2000)

    def test_an_archive_is_read_past_the_overlap_between_pages(self):
        self.sources(comments(range(700)), [])
        self.assertEqual(len(self.read_everything(limit=250)), 700)

    def test_comments_still_load_when_an_archive_fails_on_posts(self):
        def fake_fetch(url, headers, max_retries=3, timeout=30):
            if "pullpush" in url and "/comment/" in url:
                return {"data": [{"id": "c1", "body": "hi", "created_utc": NOW, "subreddit": "test", "score": 1}]}, 200
            return None, 403 if "www.reddit.com" in url else 500

        with mock.patch.object(server.RedditScraper, "fetch_url", side_effect=fake_fetch), mock.patch("time.sleep"), mock.patch("builtins.print"):
            res = server.RedditScraper().analyze_user("bob", limit=100)

        self.assertEqual([c["id"] for c in res["comments"]], ["c1"])
        self.assertIn("PullPush", res["metadata"]["archive_errors"])
        self.assertFalse(res["metadata"]["submissions_complete"])

    def test_dead_backend_is_asked_once_for_each_kind(self):
        calls = []

        def fake_fetch(url, headers, max_retries=3, timeout=30):
            calls.append(url)
            if "arctic-shift.photon-reddit.com" in url:
                return None, 500
            if "reddit.com" in url:
                return None, 403
            rows = [{"id": f"x{i}", "title": f"t{i}", "body": f"b{i}", "created_utc": NOW - i, "subreddit": "test", "score": 1} for i in range(50)]
            return {"data": rows}, 200

        with mock.patch.object(server.RedditScraper, "fetch_url", side_effect=fake_fetch), mock.patch("time.sleep"), mock.patch("builtins.print"):
            res = server.RedditScraper().analyze_user("bob", limit=100)

        arctic_calls = [u for u in calls if "arctic-shift" in u]
        self.assertEqual(len(arctic_calls), 2)  # once for posts and once for comments, no further pages
        self.assertEqual(len(res["submissions"]), 50)
        self.assertEqual(len(res["comments"]), 50)

    def test_duplicate_page_in_one_archive_does_not_skip_items_when_both_archives_answer(self):
        # 153 items: Arctic Shift page 1 has 5 duplicate IDs inside its newest 100 rows; PullPush misses
        # items c95..c140 so its page 1 reaches past Arctic Shift's page 1 floor.
        everything = comments(range(153))
        arctic_with_dups = everything[:95] + everything[:5] + everything[95:]
        pullpush_sparse = everything[:95] + everything[141:]
        self.sources(arctic_with_dups, pullpush_sparse)
        found = self.read_everything(limit=100)
        self.assertEqual(len(found), 153)

    def test_history_slightly_over_the_limit_is_not_complete(self):
        for limit, total, duplicates in ((250, 290, 0), (500, 560, 0), (100, 150, 1)):
            newest_first = comments(range(total))
            self.sources([], newest_first[:duplicates] + newest_first)
            self.assertEqual(len(self.read_everything(limit=limit)), total, limit)

    def test_repeated_items_do_not_cost_another_page(self):
        newest_first = comments(range(150))
        self.sources([], newest_first[:2] + newest_first)
        with mock.patch.object(server.RedditScraper, "fetch_url", autospec=True, side_effect=server.RedditScraper.fetch_url) as fetch:
            found = server.RedditScraper().analyze_user("bob", 100)["comments"]
        self.assertEqual(len(found), 98)
        self.assertEqual(sum("search/comment" in call.args[1] for call in fetch.call_args_list), 1)
        self.assertEqual(len(self.read_everything()), 150)  # the rest still arrives

    def test_251_to_300_live_items_at_limit_250_are_not_marked_deleted(self):
        everything = comments(range(260))
        self.sources(everything, [], reddit=everything)
        found = self.read_everything(limit=250)
        self.assertEqual(len(found), 260)
        self.assertEqual(self.marked(found), set())

    def test_pinned_post_is_kept_and_never_marked_deleted(self):
        posts = [
            {"id": f"p{n}", "title": f"Post {n}", "selftext": f"Body {n}", "created_utc": NOW - n * 100, "subreddit": "test", "score": 1}
            for n in range(150)
        ]
        pinned = {"id": "p_pin", "title": "Pinned", "selftext": "Old pinned", "pinned": True, "created_utc": NOW - 50000, "subreddit": "u_alice", "score": 10}
        archive_posts = sorted([*posts, {k: v for k, v in pinned.items() if k != "pinned"}], key=lambda d: d["created_utc"], reverse=True)

        for duplicate_at_normal_date in (False, True):
            reddit_posts = [pinned, *posts] + ([dict(pinned)] if duplicate_at_normal_date else [])

            def fake_fetch(url, headers, max_retries=3, timeout=30):
                query = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
                if "arctic-shift" in url:
                    return None, 500
                if "pullpush" in url:
                    if "/comment/" in url:
                        return {"data": []}, 200
                    before = int(query.get("before") or NOW + 9)
                    return {"data": [dict(d) for d in archive_posts if d["created_utc"] < before][:100]}, 200
                if "about.json" in url:
                    return {"data": {"name": "alice", "created_utc": 1}}, 200
                if "comments.json" in url:
                    return {"data": {"children": [], "after": None}}, 200
                start = next((i + 1 for i, d in enumerate(reddit_posts) if "t3_" + d["id"] == query.get("after")), 0)
                page = reddit_posts[start:start + 100]
                after = "t3_" + page[-1]["id"] if page and start + 100 < len(reddit_posts) else None
                return {"data": {"children": [{"data": dict(d)} for d in page], "after": after}}, 200

            with mock.patch.object(server.RedditScraper, "fetch_url", side_effect=fake_fetch), mock.patch("time.sleep"), mock.patch("builtins.print"):
                result = server.RedditScraper().analyze_user("alice", 100)
                found = {s["id"]: s for s in result["submissions"]}
                self.assertIn("p_pin", found)
                on_reddit = result["metadata"]["submissions_on_reddit"]
                source = "archive" if on_reddit else "reddit"
                done = result["metadata"]["submissions_complete"]
                while not done:
                    scraper = server.RedditScraper()
                    unpinned = [s for s in found.values() if not s.get("pinned")]
                    before = int(min(s["created_utc"] for s in unpinned)) + 1
                    listed = [s for s in found.values() if "Reddit" in s["sources"] and not s.get("pinned")]
                    after = "t3_" + min(reversed(listed), key=lambda s: s["created_utc"])["id"] if listed else None
                    page = scraper.fetch_older("alice", "submission", source, before, after, listed=len(listed), reddit_complete=on_reddit)
                    fresh = {s["id"]: s for s in page if s["id"] not in found}
                    found.update(fresh)
                    if scraper.older_reddit and scraper.older_reddit["reddit_done"]:
                        source, on_reddit = "archive", scraper.older_reddit["reddit_complete"]
                    elif not fresh and source == "reddit":
                        source = "archive"
                    elif not fresh:
                        done = True
            self.assertEqual(len(found), 151)
            self.assertEqual(self.marked(found), set())

    def test_pinned_post_and_partial_archive_below_limit_keep_floor_accurate(self):
        def fake_fetch(url, headers, max_retries=3, timeout=30):
            if "about.json" in url:
                return {"data": {"name": "alice", "created_utc": 1}}, 200
            if "submitted.json" in url:
                return {"data": {"children": [
                    {"data": {"id": "pinned_old", "title": "Pinned", "selftext": "Hi", "pinned": True, "created_utc": NOW - 50000, "subreddit": "u_alice", "score": 1}},
                    {"data": {"id": "recent", "title": "Recent", "selftext": "New", "created_utc": NOW - 10, "subreddit": "test", "score": 2}},
                ], "after": None}}, 200
            if "comments.json" in url:
                return {"data": {"children": [], "after": None}}, 200
            if "arctic-shift" in url:
                return None, 500
            if "search/submission" in url:
                if "before=" not in url:
                    # 100 items on page 1, then fails on page 2 (below limit=250)
                    return {"data": [{"id": f"a{i}", "title": f"A{i}", "selftext": "txt", "created_utc": NOW - 100 - i, "subreddit": "test", "score": 1} for i in range(100)]}, 200
                return None, 504
            return {"data": []}, 200

        with mock.patch.object(server.RedditScraper, "fetch_url", side_effect=fake_fetch), mock.patch("time.sleep"), mock.patch("builtins.print"):
            res = server.RedditScraper().analyze_user("alice", limit=250)

        # Pinned post at NOW-50000 stayed kept; partial archive failure did not clear floor.
        sub_ids = {s["id"] for s in res["submissions"]}
        self.assertIn("recent", sub_ids)
        self.assertFalse(res["metadata"]["submissions_complete"])


if __name__ == "__main__":
    unittest.main()
