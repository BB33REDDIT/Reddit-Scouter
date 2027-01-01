let profileData = null;
let rawSubmissions = [];
let rawComments = [];
let rawSubreddits = {};
let metadata = null;

let combinedItems = [];
let filteredItems = [];

let currentKeyword = "";
let currentType = "all";
let selectedSubreddits = new Set();
let dateStart = null;
let dateEnd = null;
let minScore = null;
let sortBy = "date-newest";

const rowsPerStep = 25;

const FIRST_TARGET = 500; // posts and comments together

let target = 0; // keep loading until this many are loaded; Infinity means everything
let shownCount = 0; // rows on screen
let legacy = false; // turned on by clicking the moon, see handleMoonClick()
let older = null; // what is left to fetch for the profile on screen, see loadOlder()

let timelineChart = null;

const STOP_WORDS = new Set([
    'the', 'a', 'and', 'to', 'of', 'in', 'is', 'that', 'it', 'for', 'on', 'with', 'as', 'this', 'was', 'at', 'by',
    'an', 'be', 'are', 'from', 'or', 'you', 'i', 'my', 'but', 'not', 'have', 'your', 'we', 'they', 'he', 'she',
    'his', 'her', 'me', 'them', 'about', 'just', 'more', 'out', 'up', 'so', 'can', 'if', 'like', 'how', 'what',
    'who', 'when', 'where', 'why', 'has', 'had', 'been', 'would', 'should', 'could', 'will', 'do', 'does', 'did',
    'make', 'get', 'go', 'into', 'some', 'than', 'then', 'its', 'their', 'only', 'other', 'new', 'no', 'yes', 'now',
    'any', 'very', 'too', 'also', 'people', 'reddit', 'post', 'comment', 'http', 'https', 'www', 'com', 'amp', 'deleted', 'removed'
]);

const RUDE_WORDS = [
    "idiot", "moron", "imbecile", "stupid", "dumbass", "jackass", "clown", "loser", "pathetic", "scum", "scumbag", "retard", "retarded",
    "asshole", "arsehole", "bitch", "bastard", "cunt", "twat", "wanker", "prick", "dickhead", "douche", "douchebag", "whore", "slut", "faggot",
    "fuck you", "fuck off", "fuck u", "screw you", "shut up", "stfu", "gtfo", "piece of shit", "go to hell", "kys", "kill yourself", "kill urself", "go die",
    "chutiya", "chutiye", "madarchod", "bhenchod", "behenchod", "bhosdike", "bhosadike", "gandu", "harami", "lodu", "lavde"
];

const $ = (id) => document.getElementById(id);

// Math.min(...list) crashes on very long lists
const lowest = (list) => list.reduce((a, b) => Math.min(a, b), Infinity);
const highest = (list) => list.reduce((a, b) => Math.max(a, b), -Infinity);

function escapeHtml(str) {
    if (str === null || str === undefined) return "";
    return String(str)
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#39;");
}

// Reddit sends &, < and > HTML-escaped, and its editor leaves &#x200B; and &nbsp; in the text.
function decodeReddit(str) {
    return str && str
        .replace(/&(amp|lt|gt);/g, (_, name) => ({ amp: "&", lt: "<", gt: ">" })[name])
        .replace(/&#x200B;|&nbsp;/gi, " ");
}

document.addEventListener("DOMContentLoaded", initApp);

function initApp() {
    const dialog = $("settings-dialog");
    $("btn-settings-open").addEventListener("click", () => {
        $("settings-error").hidden = true;
        loadSettingsToForm();
        dialog.showModal();
    });
    $("btn-settings-cancel").addEventListener("click", () => dialog.close());
    $("settings-form").addEventListener("submit", handleSettingsSubmit);
    $("search-form").addEventListener("submit", handleSearchSubmit);

    document.querySelectorAll(".tab-btn").forEach(btn => {
        btn.addEventListener("click", () => showTab(btn.getAttribute("aria-controls")));
    });

    $("filter-keyword").addEventListener("input", (e) => {
        currentKeyword = e.target.value.trim().toLowerCase();
        applyFiltersAndRender();
    });
    $("filter-type").addEventListener("change", (e) => {
        currentType = e.target.value;
        applyFiltersAndRender();
    });
    $("filter-score").addEventListener("input", (e) => {
        minScore = e.target.value === "" ? null : Number(e.target.value);
        applyFiltersAndRender();
    });
    $("filter-date-start").addEventListener("change", (e) => {
        dateStart = e.target.value ? new Date(`${e.target.value}T00:00:00`).getTime() / 1000 : null;
        applyFiltersAndRender();
    });
    $("filter-date-end").addEventListener("change", (e) => {
        dateEnd = e.target.value ? new Date(`${e.target.value}T23:59:59`).getTime() / 1000 : null;
        applyFiltersAndRender();
    });
    $("sort-select").addEventListener("change", (e) => {
        sortBy = e.target.value;
        applyFiltersAndRender();
    });
    $("sub-select-all").addEventListener("click", () => {
        selectAllSubreddits();
        applyFiltersAndRender();
    });
    $("sub-clear-all").addEventListener("click", () => {
        selectedSubreddits.clear();
        updateSubredditCheckboxes();
        applyFiltersAndRender();
    });

    $("load-form").addEventListener("submit", (e) => {
        e.preventDefault();
        loadUpTo(visibleItems().length + Math.max(1, Math.floor(Number($("load-amount").value)) || 0));
    });
    $("btn-load-all").addEventListener("click", () => loadUpTo(Infinity));
    $("btn-stop").addEventListener("click", () => {
        target = 0;
        renderLoader();
    });
    $("btn-retry").addEventListener("click", () => loadUpTo(Math.max(target, visibleItems().length + 1))); // even past the target
    setInterval(() => { if (older?.busy) renderLoader(); }, 1000); // the running seconds
    addEventListener("scroll", fillHistory, { passive: true });
    addEventListener("resize", fillHistory);
    document.addEventListener("visibilitychange", fillHistory);

    $("btn-export-csv").addEventListener("click", exportToCSV);
    $("btn-export-json").addEventListener("click", exportToJSON);

    // The open/close toggle only exists on narrow screens, so wide ones must always be open
    const narrow = matchMedia("(max-width: 860px)");
    const fitFilters = () => { $("filters").open = !narrow.matches; };
    narrow.addEventListener("change", fitFilters);
    fitFilters();

    document.querySelector(".band").addEventListener("click", handleMoonClick);

    // Read from the canvas itself: the chart's own click event can arrive late or not at all
    $("chart-timeline").addEventListener("click", (e) => {
        if (!legacy || !timelineChart) return;
        const [hit] = timelineChart.getElementsAtEventForMode(e, "nearest", { intersect: true }, true);
        const item = hit ? timelineChart.data.datasets[hit.datasetIndex].data[hit.index].item : null;
        pickStar(item === picked ? null : item); // the same star again, or empty sky, unselects
    });
    $("btn-investigate").addEventListener("click", () => investigate(picked.subreddit));
    $("btn-back").addEventListener("click", () => history.back());
    $("picked-close").addEventListener("click", () => pickStar(null));
    $("legacy-views").addEventListener("click", (e) => {
        const button = e.target.closest("button");
        if (button) setLegacyView(button.dataset.view === legacyView ? "all" : button.dataset.view); // the same one again unselects it
    });
    const saved = localStorage.getItem("rudeWords");
    useRudeWords(saved === null ? RUDE_WORDS : saved.split("\n"));
    $("rude-words").addEventListener("change", (e) => {
        localStorage.setItem("rudeWords", e.target.value);
        useRudeWords(e.target.value.split("\n"));
        refreshLegacy();
    });
    $("rude-reset").addEventListener("click", () => {
        localStorage.removeItem("rudeWords");
        useRudeWords(RUDE_WORDS);
        refreshLegacy();
    });

    checkSettingsConfigured();
}

/* Easter egg: five quick clicks on the moon turn it into a blood moon and bring back the items whose
   text is gone everywhere, and the list and star chart single out everything that was deleted, removed
   or recovered. Five more put it all back. A cat in the moon says which way it went. */
let moonClicks = 0;
let moonTimer = 0;

function handleMoonClick(e) {
    if (e.target.closest("button, input, label, a, select")) return;
    const moon = $("moon").getBoundingClientRect();
    const fromCenter = Math.hypot(e.clientX - moon.left - moon.width / 2, e.clientY - moon.top - moon.height / 2);
    if (fromCenter > moon.width / 2) return;

    clearTimeout(moonTimer);
    moonClicks++;
    if (moonClicks === 5) setLegacy(!legacy);
    else moonTimer = setTimeout(() => { moonClicks = 0; showBlood(); }, 1500);
    if (moonClicks === 5) moonClicks = 0;
    showBlood();
}

// The moon reddens, or fades back, a little with every click
function showBlood() {
    bloodTo(legacy ? 1 - moonClicks / 5 : moonClicks / 5);
}

// On the home screen the cat appears in the moon; on results it rises as a moon behind the star chart
function playLegacyClip(on) {
    const cat = $("legacy-cat"), clip = $("legacy-clip"), moon = $("moon");
    const inMoon = !document.body.matches(".loaded, .waiting");
    cat.className = inMoon ? "in-moon" : "";
    cat.removeAttribute("style");
    if (inMoon) {
        const m = moon.getBoundingClientRect(), band = moon.parentElement.getBoundingClientRect();
        Object.assign(cat.style, { left: `${m.left - band.left}px`, top: `${m.top - band.top}px`, width: `${m.width}px`, height: `${m.height}px` });
        moon.after(cat);
    } else {
        document.querySelector(".timeline").append(cat);
    }

    const leave = () => cat.classList.remove("shown");
    clip.onended = clip.onerror = leave;
    clip.setAttribute("aria-label", on ? "Legacy mode on" : "Legacy mode off");
    clip.src = on ? "legacy-on.mp4" : "legacy-off.mp4";
    cat.getBoundingClientRect(); // settle the start position first, so it fades in from there
    cat.classList.add("shown");
    clip.play().catch((e) => { if (e.name !== "AbortError") leave(); }); // aborted only means the other clip took over
}

function setLegacy(on) {
    legacy = on;
    document.body.classList.toggle("legacy", on);
    playLegacyClip(on);
    stopInvestigating();
    pickStar(null);
    if (on) meteorShower();
    else endShower?.();
    setMoonPhase(on ? 0.5 : moonTonight()); // eclipses only happen at full moon
    if (!profileData) return;

    const allSelected = Object.keys(rawSubreddits).every(sub => selectedSubreddits.has(sub));
    rawSubreddits = tallySubreddits();
    if (allSelected) Object.keys(rawSubreddits).forEach(sub => selectedSubreddits.add(sub));
    renderTotals(true);
    updateSubredditCheckboxes();
    applyFiltersAndRender();
}

/* What legacy mode singles out, in the list and on the star chart */
const LEGACY_VIEWS = {
    // No filter: lists everything, and the red stars are the ones taken down
    all: { test: () => true, stars: wasTakenDown, label: "Missing, removed or recovered", none: "Nothing here so far." },
    gone: { test: wasTakenDown, label: "Missing, removed or recovered", none: "Nothing deleted, removed or recovered so far." },
    recovered: { test: (item) => item.archived_status === "recovered", label: "Recovered", none: "Nothing recovered so far." },
    rude: { test: isRude, label: "Rude", none: "No rude words so far." },
    both: { test: (item) => wasTakenDown(item) && isRude(item), label: "Rude and taken down", none: "Nothing rude was taken down so far." }
};
let legacyView = "gone";

const isRedStar = (item) => (LEGACY_VIEWS[legacyView].stars ?? LEGACY_VIEWS[legacyView].test)(item);

// The one subreddit being investigated: its constellation alone on the chart, and all of it in the list
let investigating = null;
let beforeInvestigating = null; // what Back returns to

function investigate(sub) {
    if (!investigating) {
        beforeInvestigating = { view: legacyView, scroll: scrollY };
        history.pushState({ investigating: true }, ""); // so the phone's or browser's back works too
    }
    investigating = sub;
    legacyView = "all";
    showInvestigating();
    showTab("tab-history");
    refreshLegacy();
    const timeline = document.querySelector(".timeline");
    timeline.scrollIntoView({ behavior: "instant" });
    // Start at the picked star, or else at the newest one
    const from = timelineChart?.$joined?.points.find(p => p.item === picked)?.x ?? timeline.scrollWidth;
    timeline.scrollLeft = from - timeline.clientWidth / 2;
}

// Puts the view back without drawing it, for callers that redraw anyway
function stopInvestigating() {
    if (!investigating) return;
    investigating = null;
    legacyView = beforeInvestigating.view;
    showInvestigating();
}

function showInvestigating() {
    $("investigating").hidden = !investigating;
    document.querySelector(".timeline").classList.toggle("spread", Boolean(investigating));
    $("investigating-name").textContent = investigating ? `r/${investigating}` : "";
}

addEventListener("popstate", () => {
    if (!investigating) return;
    stopInvestigating();
    refreshLegacy();
    scrollTo({ top: beforeInvestigating.scroll, behavior: "instant" });
});

function setLegacyView(view) {
    legacyView = view;
    refreshLegacy();
}

function refreshLegacy() {
    if (!legacy || !profileData) return;
    pickStar(picked); // its highlighted words may have changed
    renderLegacyViews();
    renderTimeline(false);
    applyFiltersAndRender();
}

function renderLegacyViews() {
    if (!legacy) return;
    const items = visibleItems().filter(item => !investigating || item.subreddit === investigating);
    document.querySelectorAll("#legacy-views button").forEach(button => {
        button.setAttribute("aria-pressed", button.dataset.view === legacyView);
        button.querySelector("span").textContent = items.filter(LEGACY_VIEWS[button.dataset.view].test).length.toLocaleString();
    });
}

let rudePattern = null; // source of a regular expression, or null when the list is empty
let rudeItems = new WeakMap(); // remembers the answer for each item until the words change

function useRudeWords(words) {
    words = words.map(word => word.trim()).filter(Boolean);
    $("rude-words").value = words.join("\n");
    // Longest first, whole words only ("class" holds no insult), with an optional plural ending
    const choices = [...words].sort((a, b) => b.length - a.length).map(word => escapeRegex(word).replace(/\s+/g, "\\s+"));
    rudePattern = choices.length ? `(?<![\\p{L}\\p{M}\\p{N}])(?:${choices.join("|")})(?:e?s)?(?![\\p{L}\\p{M}\\p{N}])` : null;
    rudeItems = new WeakMap();
}

// Lines starting with > quote somebody else
const isQuote = (line) => /^\s*>/.test(line);

function isRude(item) {
    if (!rudeItems.has(item)) {
        const own = [item.title, item.selftext, item.body].filter(Boolean).join("\n").split("\n").filter(line => !isQuote(line)).join("\n");
        rudeItems.set(item, rudePattern !== null && new RegExp(rudePattern, "iu").test(own));
    }
    return rudeItems.get(item);
}

// Items whose text is gone are only shown in legacy mode
function isGone(item) {
    return [item.title, item.selftext, item.body].some(text => /^\[\s*(deleted|removed)\b[^\]]*\]$/i.test((text || "").trim()));
}

function visibleItems() {
    return legacy ? combinedItems : combinedItems.filter(item => !isGone(item));
}

function showTab(paneId) {
    document.querySelectorAll(".tab-btn").forEach(btn => {
        btn.setAttribute("aria-selected", btn.getAttribute("aria-controls") === paneId);
    });
    document.querySelectorAll(".tab-pane").forEach(pane => { pane.hidden = pane.id !== paneId; });
    fillHistory();
}

async function checkSettingsConfigured() {
    try {
        const settings = await (await fetch("/api/settings")).json();
        $("btn-settings-open").textContent = settings.client_id && settings.has_secret ? "API keys saved" : "API keys";
    } catch (e) {
        console.error("Error checking settings:", e);
    }
}

async function loadSettingsToForm() {
    try {
        const settings = await (await fetch("/api/settings")).json();
        $("set-client-id").value = settings.client_id || "";
        $("set-user-agent").value = settings.user_agent || "";
        $("set-client-secret").value = "";
        $("secret-hint").textContent = settings.has_secret ? "A secret is saved. Leave blank to keep it, or clear the client ID to remove both." : "";
    } catch (e) {
        console.error("Error loading settings:", e);
    }
}

async function handleSettingsSubmit(e) {
    e.preventDefault();
    const btnSubmit = e.submitter;
    const errorText = $("settings-error");
    btnSubmit.disabled = true;
    errorText.hidden = true;

    try {
        const res = await fetch("/api/settings", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                client_id: $("set-client-id").value,
                client_secret: $("set-client-secret").value,
                user_agent: $("set-user-agent").value
            })
        });
        if (!res.ok) throw new Error(`Server returned ${res.status}`);
        $("settings-dialog").close();
        checkSettingsConfigured();
    } catch (err) {
        console.error("Error saving settings:", err);
        errorText.textContent = "Keys weren't saved. Check that server.py is running and can write config.json.";
        errorText.hidden = false;
    } finally {
        btnSubmit.disabled = false;
    }
}

async function handleSearchSubmit(e) {
    e.preventDefault();
    const username = $("search-username").value.trim().replace(/^\/?u\//i, "");
    if (!username) return;
    $("search-username").value = username;

    const started = Date.now();
    const showElapsed = () => {
        $("load-elapsed").textContent = `${Math.round((Date.now() - started) / 1000)}s`;
    };
    $("btn-search-submit").disabled = true;
    $("search-error").hidden = true;
    $("load-status").textContent = `Loading u/${username}. This can take a minute or two.`;
    $("search-loading").hidden = false;
    showElapsed();
    const stopMoon = spinMoon($("loading-moon"));
    const timer = setInterval(showElapsed, 1000);
    const gameTimer = setTimeout(openGame, 1500); // quick lookups skip the game

    try {
        const data = await lookUp(username).finally(() => {
            clearInterval(timer);
            clearTimeout(gameTimer);
            stopMoon();
        });
        await playerReady(`u/${username} is ready.`, "Show results");
        closeGame();
        renderDashboard(data);
    } catch (error) {
        console.error("Lookup failed:", error);
        const message = `Couldn't load u/${username}: ${error.message}`;
        await playerReady(message, "Close game");
        closeGame();
        showSearchError(message);
    } finally {
        $("search-loading").hidden = true;
        $("btn-search-submit").disabled = false;
        if (older) loadNext(); // it paused for the lookup
    }
}

// Fetches the newest batch only, so there is something to read while the rest loads
async function lookUp(username) {
    let response;
    try {
        response = await fetch(`/api/analyze?username=${encodeURIComponent(username)}&limit=100`);
    } catch {
        throw new Error("can't reach the local server. Check that server.py is still running.");
    }
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || `server returned ${response.status}`);
    if (data.metadata.items_analyzed === 0) {
        const archErrs = Object.values(data.metadata.archive_errors || {});
        if (archErrs.length) {
            throw new Error(`archives didn't answer (${archErrs.join("; ")}). Try again in a moment.${keysNote(data.metadata)}`);
        }
        throw new Error(`no posts or comments found. Check the spelling. The source may also be refusing requests right now.${keysNote(data.metadata)}`);
    }
    return data;
}

let gameTouched = false;

function openGame() {
    const frame = $("game");
    gameTouched = false;
    if (!frame.src) {
        frame.addEventListener("load", () => {
            for (const type of ["pointerdown", "keydown"]) {
                frame.contentWindow.addEventListener(type, () => { gameTouched = true; });
            }
        });
        frame.src = "game.html";
    }
    $("wait").hidden = false;
    document.body.classList.add("waiting");
}

// Hidden, not unloaded: the game pauses itself and can be picked up on the next lookup.
function closeGame() {
    if ($("wait").hidden) return;
    $("wait").hidden = true;
    document.body.classList.remove("waiting");
    if (!document.body.classList.contains("loaded")) startSky();
}

// Never pull the screen away from someone who is mid-game.
async function playerReady(message, buttonLabel) {
    if ($("wait").hidden || !gameTouched) return;
    $("load-status").textContent = message;
    $("load-elapsed").textContent = "";
    const button = $("leave-game");
    button.textContent = buttonLabel;
    button.hidden = false;
    await new Promise(resolve => button.addEventListener("click", resolve, { once: true }));
    button.hidden = true;
}

function showSearchError(message) {
    $("search-error").textContent = message;
    $("search-error").hidden = false;
}

function keysNote(meta) {
    return meta.keys_failed ? " Your saved API keys didn't work. Check them under API keys." : "";
}

function renderDashboard(data) {
    profileData = data.profile;
    rawSubmissions = data.submissions || [];
    rawComments = data.comments || [];
    metadata = data.metadata;
    combinedItems = [
        ...rawSubmissions.map(s => cleanItem(s, "submission")),
        ...rawComments.map(c => cleanItem(c, "comment"))
    ];
    rawSubreddits = tallySubreddits();
    // onReddit: everything Reddit has is loaded, so whatever else an archive holds is missing there
    const paging = (onReddit, done) => ({ source: profileData.synthesized || onReddit ? "archive" : "reddit", onReddit, done });
    older = {
        submission: paging(Boolean(metadata.submissions_on_reddit), Boolean(metadata.submissions_complete)),
        comment: paging(Boolean(metadata.comments_on_reddit), Boolean(metadata.comments_complete)),
        busy: false,
        failed: new Set() // types whose source didn't answer; the other type keeps loading
    };

    stopInvestigating();
    pickStar(null);
    document.body.classList.add("loaded");
    $("profile").hidden = false;
    $("results").hidden = false;

    renderAvatar();
    target = FIRST_TARGET;
    renderTotals(true);
    resetFilters();
    showTab("tab-history");
}

function cleanItem(item, type) {
    const clean = { ...item, type };
    ["title", "selftext", "body", "link_title", "url"].forEach(key => { clean[key] = decodeReddit(clean[key]); });
    return clean;
}

function tallySubreddits() {
    const subs = {};
    const items = visibleItems();
    items.forEach(item => {
        const sub = subs[item.subreddit] ??= { submissions_count: 0, comments_count: 0, total_score: 0 };
        sub[item.type === "submission" ? "submissions_count" : "comments_count"]++;
        sub.total_score += item.score || 0;
    });
    Object.values(subs).forEach(sub => {
        sub.percentage = Math.round((sub.submissions_count + sub.comments_count) / items.length * 10000) / 100;
    });
    return subs;
}

// Everything that sums up the loaded items, redrawn whenever more arrive
function renderTotals(animate) {
    renderProfile();
    renderSubredditFilter();
    renderTimeline(animate);
    renderWords();
    renderSubredditsTable();
}

function renderAvatar() {
    const avatar = $("profile-avatar-img");
    $("profile-initial").textContent = profileData.name.charAt(0).toUpperCase();
    avatar.hidden = true;
    avatar.removeAttribute("src");
    if (profileData.profile_img) {
        avatar.onload = () => { avatar.hidden = false; };
        // The image host rejects this URL without its signed query string
        avatar.src = decodeReddit(profileData.profile_img);
    }
}

function renderArchiveStatus() {
    const status = $("profile-archive-status");
    const errs = Object.values(metadata?.archive_errors || {});
    if (errs.length) {
        status.textContent = `Archive notice: ${errs.join(" · ")}`;
        status.hidden = false;
    } else {
        status.textContent = "";
        status.hidden = true;
    }
}

function renderProfile() {
    $("profile-username").textContent = `u/${profileData.name}`;
    $("profile-source").textContent = (metadata?.source ? `Source: ${metadata.source}.` : "")
        + (metadata?.reddit_empty ? " Reddit lists nothing for this account: its history was deleted or is hidden." : "")
        + keysNote(metadata);
    renderArchiveStatus();
    renderGoneCount();
    renderLegacyViews();
    const user = encodeURIComponent(profileData.name);
    $("link-reddit").href = `https://www.reddit.com/user/${user}/`;
    $("link-undelete-pullpush").href = `https://undelete.pullpush.io/user/${user}`;
    $("link-search-pullpush").href = `https://search.pullpush.io/?author=${user}`;
    $("link-ihsoyct-pullpush").href = `https://ihsoyct.github.io/?backend=pullpush&mode=comments&author=${user}&limit=100&sort=desc`;
    $("link-ihsoyct-arctic").href = `https://ihsoyct.github.io/?backend=artic_shift&mode=comments&author=${user}&limit=100&sort=desc`;
    $("link-arctic-shift").href = `https://arctic-shift.photon-reddit.com/search?fun=comments_search&author=${user}`;
    $("link-reveddit").href = `https://www.reveddit.com/y/${user}/`;
    $("link-wayback").href = `https://web.archive.org/web/*/https://www.reddit.com/user/${user}/*`;

    // Without a Reddit profile the server fills these in from the oldest archived item and summed scores.
    const fromArchive = profileData.synthesized;
    const since = profileData.created_utc
        ? new Date(profileData.created_utc * 1000).toLocaleDateString(undefined, { year: "numeric", month: "long", day: "numeric" })
        : "unknown";
    $("profile-since").textContent = `${fromArchive ? "Oldest item loaded:" : "Joined"} ${since}`;

    const oneDecimal = (n) => (Math.round(n * 10) / 10).toLocaleString();
    const items = visibleItems();
    const posts = items.filter(item => item.type === "submission").length;
    const comments = items.length - posts;
    const totalScore = items.reduce((acc, item) => acc + (item.score || 0), 0);
    const facts = [
        [fromArchive ? "Total score" : "Karma", profileData.total_karma.toLocaleString()],
        ["Posts loaded", posts.toLocaleString()],
        [fromArchive ? "Post score" : "Post karma", profileData.link_karma.toLocaleString()],
        ["Comments loaded", comments.toLocaleString()],
        [fromArchive ? "Comment score" : "Comment karma", profileData.comment_karma.toLocaleString()],
        ["Comments per post", posts ? oneDecimal(comments / posts) : "No posts"],
        ["Average score", oneDecimal(totalScore / (items.length || 1))]
    ];
    $("profile-facts").innerHTML = facts.map(([label, value]) => `<div><dt>${label}</dt><dd>${value}</dd></div>`).join("");
}

// Sorted here because JS objects always list all-number names such as r/196 first.
function subredditsByActivity() {
    const total = ([, d]) => d.submissions_count + d.comments_count;
    return Object.entries(rawSubreddits).sort((a, b) => total(b) - total(a));
}

function renderSubredditFilter() {
    const list = $("filter-subreddit-list");
    list.innerHTML = "";

    subredditsByActivity().forEach(([subName, subData]) => {
        const safeSub = escapeHtml(subName);
        const item = document.createElement("label");
        item.className = "sub-item";
        item.innerHTML = `
            <input type="checkbox" data-sub="${safeSub}" checked>
            <span>r/${safeSub}</span>
            <span>${(subData.submissions_count + subData.comments_count).toLocaleString()}</span>
        `;
        item.querySelector("input").addEventListener("change", (e) => {
            if (e.target.checked) selectedSubreddits.add(subName);
            else selectedSubreddits.delete(subName);
            applyFiltersAndRender();
        });
        list.appendChild(item);
    });

    const timestamps = combinedItems.map(item => Number(item.created_utc)).filter(Boolean);
    if (timestamps.length > 0) {
        // en-CA formats as YYYY-MM-DD, which is what date inputs take
        const toInputDate = (t) => new Date(t * 1000).toLocaleDateString("en-CA");
        const first = toInputDate(lowest(timestamps));
        const last = toInputDate(highest(timestamps));
        [$("filter-date-start"), $("filter-date-end")].forEach(input => {
            input.min = first;
            input.max = last;
        });
    }
}

function updateSubredditCheckboxes() {
    document.querySelectorAll("#filter-subreddit-list input[data-sub]").forEach(chk => {
        chk.checked = selectedSubreddits.has(chk.getAttribute("data-sub"));
    });
}

function selectAllSubreddits() {
    Object.keys(rawSubreddits).forEach(sub => selectedSubreddits.add(sub));
    updateSubredditCheckboxes();
}

function showOnlySubreddit(subName) {
    if (investigating) return investigate(subName);
    selectedSubreddits.clear();
    selectedSubreddits.add(subName);
    updateSubredditCheckboxes();
    showTab("tab-history");
    applyFiltersAndRender();
}

function resetFilters() {
    currentKeyword = "";
    currentType = "all";
    dateStart = null;
    dateEnd = null;
    minScore = null;
    ["filter-keyword", "filter-date-start", "filter-date-end", "filter-score"].forEach(id => { $(id).value = ""; });
    $("filter-type").value = "all";
    selectedSubreddits.clear();
    selectAllSubreddits();
    applyFiltersAndRender();
}

// In legacy mode, picking a star shows its post or comment and joins its subreddit's stars into a constellation.
// The list and its filters stay as they are.
let picked = null;
let lit = { sub: null, at: 0 };

function pickStar(item) {
    picked = item;
    $("picked").hidden = !item;
    $("btn-investigate").hidden = !item || item.subreddit === investigating;
    $("btn-investigate").textContent = item ? `Investigate r/${item.subreddit}` : "";
    $("picked-item").replaceChildren(...(item ? [renderItem(item)] : []));
    timelineChart?.draw();
}

const constellation = {
    id: "constellation",
    beforeDatasetsDraw(chart) {
        const sub = investigating ?? picked?.subreddit ?? null;
        if (sub !== lit.sub) lit = { sub, at: performance.now() };
        if (!sub) return;

        const key = `${sub} ${chart.width} ${chart.height}`;
        if (chart.$joined?.key !== key) {
            const { x, y } = chart.scales;
            const points = chart.data.datasets.flatMap(set => set.data).filter(s => s.item.subreddit === sub)
                .map(s => ({ x: x.getPixelForValue(s.x), y: y.getPixelForValue(s.y), item: s.item, found: isRedStar(s.item) }));
            chart.$joined = { key, points, lines: joinStars(points) };
        }
        const { ctx } = chart, { lines } = chart.$joined;
        const progress = calmMotion.matches ? 1 : Math.min(1, (performance.now() - lit.at) / 1200);
        ctx.save();
        ctx.strokeStyle = getComputedStyle(document.documentElement).getPropertyValue("--ink");
        ctx.globalAlpha = 0.6;
        ctx.beginPath();
        lines.slice(0, Math.ceil(lines.length * progress)).forEach(([a, b]) => { ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y); });
        ctx.stroke();
        ctx.restore();
        if (progress < 1) requestAnimationFrame(() => { if (chart === timelineChart) chart.draw(); });
    },
    // Its stars turn white, except the ones already red
    afterDatasetsDraw(chart) {
        if (!lit.sub) return;
        const { ctx } = chart;
        ctx.save();
        const css = getComputedStyle(document.documentElement);
        const dots = (points, radius) => {
            ctx.beginPath();
            points.forEach(p => { ctx.moveTo(p.x + radius, p.y); ctx.arc(p.x, p.y, radius, 0, Math.PI * 2); });
            ctx.fill();
        };
        const searching = investigating && currentKeyword;
        ctx.fillStyle = css.getPropertyValue("--ink");
        ctx.globalAlpha = searching ? 0.25 : 1;
        dots(chart.$joined.points.filter(p => !p.found), 3);
        ctx.globalAlpha = 1;
        if (searching) {
            ctx.fillStyle = ctx.shadowColor = css.getPropertyValue("--searched");
            ctx.shadowBlur = 14;
            dots(chart.$joined.points.filter(p => hasKeyword(p.item)), 5.5);
            ctx.shadowBlur = 0;
            // A taken down star stays red inside
            ctx.fillStyle = css.getPropertyValue("--gone");
            dots(chart.$joined.points.filter(p => p.found && hasKeyword(p.item)), 3);
            ctx.fillStyle = css.getPropertyValue("--ink");
        }
        const ringed = chart.$joined.points.find(p => p.item === picked);
        if (!ringed) return ctx.restore();
        ctx.strokeStyle = ctx.fillStyle;
        ctx.lineWidth = 2;
        ctx.beginPath();
        ctx.arc(ringed.x, ringed.y, 9, 0, Math.PI * 2);
        ctx.stroke();
        ctx.restore();
    }
};

// Joins every star to its nearest neighbours with the least line (Prim's algorithm), then drops the long
// jumps, so stars far apart form separate constellations.
// shortcut: time grows with the square of the count, so only the first 3,000 stars are joined
function joinStars(points) {
    const waiting = points.slice(0, 3000).map(p => ({ p, from: null, distance: Infinity }));
    const lines = [];
    let last = waiting.pop()?.p;
    while (waiting.length) {
        let nearest = 0;
        waiting.forEach((w, i) => {
            const distance = Math.hypot(w.p.x - last.x, w.p.y - last.y);
            if (distance < w.distance) Object.assign(w, { distance, from: last });
            if (w.distance < waiting[nearest].distance) nearest = i;
        });
        const [next] = waiting.splice(nearest, 1);
        lines.push([next.from, next.p, next.distance]);
        last = next.p;
    }
    const middle = lines.map(line => line[2]).sort((a, b) => a - b)[lines.length >> 1];
    return lines.filter(line => line[2] <= Math.max(60, middle * 4)).sort((a, b) => a[0].x - b[0].x);
}

// Star chart: one star per post or comment, across by date and up by time of day.
function renderTimeline(animate) {
    const chartLoaded = typeof Chart !== "undefined";
    $("chart-timeline").hidden = !chartLoaded;
    $("timeline-missing").hidden = chartLoaded;
    if (!chartLoaded) return;
    if (timelineChart) timelineChart.destroy();

    const star = (item) => {
        const d = new Date(item.created_utc * 1000);
        return { x: d.getTime(), time: d.getTime(), y: d.getHours() + d.getMinutes() / 60, item };
    };
    const stars = (type) => visibleItems()
        .filter(item => item.created_utc && item.type === type && (!investigating || item.subreddit === investigating)).map(star);
    const all = [...stars("comment"), ...stars("submission")];
    // One subreddit is often a few busy weeks between empty years, so its stars stand in order at equal
    // distances instead, on a sky that grows with them and scrolls sideways
    if (investigating) all.sort((a, b) => a.time - b.time).forEach((s, i) => { s.x = i; });
    $("star-strip").style.width = investigating ? `max(100%, ${Math.min(all.length * 14, 8000)}px)` : "";
    const times = all.map(s => s.x);
    timelineChart = null;
    if (times.length === 0) return;
    const first = lowest(times);
    const last = highest(times);
    const span = Math.max(last - first, investigating ? 1 : 86400000);

    const css = getComputedStyle(document.documentElement);
    const color = (name) => css.getPropertyValue(name).trim();
    const text = { color: color("--dim"), font: { family: "Reddit Sans", size: 13 } };
    // Bigger score, bigger star; all smaller on narrow screens so they don't pile up
    const size = (ctx, scale) => scale * (1.6 + Math.log10(Math.abs(ctx.raw?.item.score || 0) + 1) * 1.5)
        * Math.min(1, Math.max(0.5, ctx.chart.width / 900));
    const series = (label, data, fill, scale = 1) => ({
        label, data, backgroundColor: fill, borderWidth: 0, pointHitRadius: investigating ? 12 : 6,
        pointRadius: (ctx) => size(ctx, scale), pointHoverRadius: (ctx) => size(ctx, scale) + 3
    });
    const dateLabel = (x) => investigating
        ? all[x] && new Date(all[x].time).toLocaleDateString(undefined, { dateStyle: "medium" })
        : new Date(x).toLocaleDateString(undefined,
        span > 120 * 86400000 ? { year: "numeric", month: "short" } : { month: "short", day: "numeric" });

    timelineChart = new Chart($("chart-timeline"), {
        type: "scatter",
        data: {
            datasets: legacy
                ? [
                    series(LEGACY_VIEWS[legacyView].label, all.filter(s => isRedStar(s.item)), color("--gone"), 1.6),
                    series("Everything else", all.filter(s => !isRedStar(s.item)), color("--quiet-star"))
                ]
                : [
                    series("Comments", all.filter(s => s.item.type === "comment"), color("--comments")),
                    series("Posts", all.filter(s => s.item.type === "submission"), color("--posts"))
                ]
        },
        plugins: [constellation],
        options: {
            responsive: true,
            maintainAspectRatio: false,
            // Stars come out from the oldest to the newest
            animation: !animate || calmMotion.matches ? false : {
                duration: 500,
                delay: (ctx) => ctx.type === "data" && ctx.mode === "default" && ctx.raw ? (ctx.raw.x - first) / span * 1400 : 0
            },
            animations: { x: false, y: false, radius: { from: 0 } },
            scales: {
                x: {
                    min: first - span * 0.015, max: last + span * 0.015,
                    grid: { display: false }, border: { color: color("--rule") },
                    ticks: { ...text, maxRotation: 0, maxTicksLimit: investigating ? 60 : 11, autoSkipPadding: 24, includeBounds: false, callback: dateLabel }
                },
                y: {
                    min: 0, max: 24,
                    grid: { color: color("--tint") }, border: { display: false },
                    ticks: { ...text, stepSize: 6, callback: (h) => ["12 am", "6 am", "Noon", "6 pm", "12 am"][h / 6] }
                }
            },
            plugins: {
                legend: { align: "end", labels: { ...text, usePointStyle: true, pointStyle: "circle", boxHeight: 7 } },
                tooltip: {
                    backgroundColor: color("--tint"), borderColor: color("--field-edge"), borderWidth: 1,
                    titleColor: color("--ink"), bodyColor: color("--ink"), footerColor: color("--dim"),
                    titleFont: text.font, bodyFont: text.font, footerFont: { ...text.font, weight: "normal" },
                    padding: 10, cornerRadius: 4, displayColors: false,
                    callbacks: {
                        title: ([hit]) => `r/${hit.raw.item.subreddit}, score ${(hit.raw.item.score || 0).toLocaleString()}`,
                        label: ({ raw }) => {
                            const words = raw.item.title || raw.item.body || "";
                            return words.length > 60 ? `${words.slice(0, 60)}…` : words;
                        },
                        footer: ([hit]) => new Date(hit.raw.time).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" })
                    }
                }
            }
        }
    });
}

function renderWords() {
    const wordFreq = Object.create(null); // a plain {} already has a "constructor" entry
    const textData = visibleItems().flatMap(item => [item.title, item.selftext, item.body]).filter(Boolean);

    textData.forEach(text => {
        const cleanText = text
            .replace(/https?:\/\/[^\s]+/g, "")
            .replace(/[.,\/#!$%\^&\*;:{}=\-_`~()?"'’]/g, " ")
            .toLowerCase();

        cleanText.split(/\s+/).forEach(word => {
            if (word.length > 2 && !STOP_WORDS.has(word) && /^[a-z0-9]+$/.test(word)) {
                wordFreq[word] = (wordFreq[word] || 0) + 1;
            }
        });
    });

    const topWords = Object.entries(wordFreq).sort((a, b) => b[1] - a[1]).slice(0, 60);
    const list = $("word-list");
    list.innerHTML = topWords.length ? "" : "<li>There isn't enough text to count.</li>";

    topWords.forEach(([word, count]) => {
        const item = document.createElement("li");
        item.innerHTML = `
            <button type="button" class="link">
                <span class="row"><span>${escapeHtml(word)}</span><span>${count.toLocaleString()}</span></span>
                <span class="bar" style="width: ${(count / topWords[0][1]) * 100}%"></span>
            </button>
        `;
        item.querySelector("button").addEventListener("click", () => {
            $("filter-keyword").value = word;
            currentKeyword = word;
            showTab("tab-history");
            applyFiltersAndRender();
        });
        list.appendChild(item);
    });
}

function renderSubredditsTable() {
    const tbody = $("subreddit-table-body");
    tbody.innerHTML = "";
    const maxTotal = Math.max(0, ...Object.values(rawSubreddits).map(d => d.submissions_count + d.comments_count));

    subredditsByActivity().forEach(([subName, data]) => {
        const total = data.submissions_count + data.comments_count;
        const average = Math.round((data.total_score / total) * 10) / 10;

        const tr = document.createElement("tr");
        tr.innerHTML = `
            <td>
                <button type="button" class="link">r/${escapeHtml(subName)}</button>
                <span class="bar" style="width: ${(total / maxTotal) * 100}%"></span>
            </td>
            <td>${data.submissions_count.toLocaleString()}</td>
            <td>${data.comments_count.toLocaleString()}</td>
            <td>${total.toLocaleString()}</td>
            <td>${data.percentage}%</td>
            <td>${data.total_score.toLocaleString()}</td>
            <td>${average.toLocaleString()}</td>
        `;
        tr.addEventListener("click", () => showOnlySubreddit(subName));
        tbody.appendChild(tr);
    });
}

function wasTakenDown(item) {
    return ["recovered", "deleted_or_removed"].includes(item.archived_status) || Boolean(item.removed_by_category) || isGone(item);
}

function renderGoneCount() {
    const line = $("gone-count"), items = visibleItems(), down = items.filter(wasTakenDown);
    const recovered = down.filter(item => item.archived_status === "recovered").length;
    const missing = down.filter(item => item.archived_status === "deleted_or_removed").length;
    const parts = [
        [missing, "not found on Reddit"],
        [recovered, "removed but recovered"],
        [down.length - missing - recovered, "removed with no text left"]
    ].filter(([count]) => count).map(([count, label]) => `${count.toLocaleString()} ${label}`);
    line.hidden = !legacy;
    line.textContent = `${down.length.toLocaleString()} of ${items.length.toLocaleString()} are missing or removed`
        + (parts.length ? `: ${parts.join(", ")}.` : " so far.")
        // Without Reddit's own list there is nothing to compare with, so a low number proves nothing
        + (profileData.synthesized ? " Reddit didn't answer, so most deletions can't be seen." : "");
}

function applyFiltersAndRender() {
    filterItems();
    renderHistoryList();
    if (investigating && timelineChart) {
        timelineChart.draw();
        showSearchedStar();
    }
}

// Scrolls the constellation to the newest star that matches the search, unless one is already in view
function showSearchedStar() {
    const timeline = document.querySelector(".timeline");
    const found = currentKeyword ? (timelineChart.$joined?.points ?? []).filter(p => hasKeyword(p.item)) : [];
    const inView = (p) => p.x > timeline.scrollLeft && p.x < timeline.scrollLeft + timeline.clientWidth;
    if (found.length && !found.some(inView)) timeline.scrollLeft = highest(found.map(p => p.x)) - timeline.clientWidth / 2;
}

function hasKeyword(item) {
    return !currentKeyword || [item.title, item.selftext, item.body].some(text => text?.toLowerCase().includes(currentKeyword));
}

function filterItems() {
    const items = visibleItems();
    filteredItems = items.filter(item => {
        if (currentType === "submissions" && item.type !== "submission") return false;
        if (currentType === "comments" && item.type !== "comment") return false;

        if (!hasKeyword(item)) return false;

        if (investigating ? item.subreddit !== investigating : !selectedSubreddits.has(item.subreddit)) return false;

        if (item.created_utc) {
            if (dateStart && item.created_utc < dateStart) return false;
            if (dateEnd && item.created_utc > dateEnd) return false;
        }

        if (minScore !== null && (item.score || 0) < minScore) return false;

        if (legacy && !LEGACY_VIEWS[legacyView].test(item)) {
            return false;
        }

        return true;
    });

    filteredItems.sort((a, b) => {
        if (sortBy === "date-newest") return (b.created_utc || 0) - (a.created_utc || 0);
        if (sortBy === "date-oldest") return (a.created_utc || 0) - (b.created_utc || 0);
        if (sortBy === "score-highest") return (b.score || 0) - (a.score || 0);
        if (sortBy === "score-lowest") return (a.score || 0) - (b.score || 0);
        return 0;
    });

    const total = items.length.toLocaleString();
    const all = `${total} posts and comments`;
    $("result-count").textContent = filteredItems.length === items.length
        ? all
        : `${filteredItems.length.toLocaleString()} of ${all}`;
    $("tab-records-count").textContent = filteredItems.length.toLocaleString();
    $("tab-subreddit-count").textContent = Object.keys(rawSubreddits).length.toLocaleString();
    $("btn-export-csv").disabled = $("btn-export-json").disabled = filteredItems.length === 0;

    renderFilterBadges();
}

function renderFilterBadges() {
    const container = $("active-filter-badges");
    container.innerHTML = "";

    const addBadge = (text, clear) => {
        const badge = document.createElement("button");
        badge.type = "button";
        badge.textContent = `${text} ×`;
        badge.setAttribute("aria-label", `Remove filter: ${text}`);
        badge.addEventListener("click", () => {
            clear();
            applyFiltersAndRender();
        });
        container.appendChild(badge);
    };

    if (currentKeyword) {
        addBadge(`Contains “${currentKeyword}”`, () => {
            $("filter-keyword").value = "";
            currentKeyword = "";
        });
    }
    if (currentType !== "all") {
        addBadge(currentType === "submissions" ? "Posts only" : "Comments only", () => {
            $("filter-type").value = "all";
            currentType = "all";
        });
    }
    const totalSubs = Object.keys(rawSubreddits).length;
    // Subreddits only red moon mode lists can still be selected after it is turned off
    const selected = Object.keys(rawSubreddits).filter(sub => selectedSubreddits.has(sub));
    if (!investigating && selected.length < totalSubs) {
        const label = selected.length === 1
            ? `r/${selected[0]}`
            : `${selected.length} of ${totalSubs} subreddits`;
        addBadge(label, selectAllSubreddits);
        if (legacy && selected.length === 1) {
            const sub = selected[0];
            const open = document.createElement("button");
            open.type = "button";
            open.className = "open-constellation";
            open.textContent = `Open r/${sub} constellation`;
            open.addEventListener("click", () => investigate(sub));
            container.appendChild(open);
        }
    }
    if (dateStart || dateEnd) {
        const from = $("filter-date-start").value;
        const to = $("filter-date-end").value;
        addBadge(from && to ? `${from} to ${to}` : from ? `From ${from}` : `Up to ${to}`, () => {
            $("filter-date-start").value = "";
            $("filter-date-end").value = "";
            dateStart = null;
            dateEnd = null;
        });
    }
    if (minScore !== null) {
        addBadge(`Score ${minScore} or higher`, () => {
            $("filter-score").value = "";
            minScore = null;
        });
    }
}

function renderHistoryList(atLeast = 0) {
    $("posts-list-container").innerHTML = "";
    shownCount = 0;

    if (filteredItems.length === 0) {
        const nothingGone = legacy && !$("active-filter-badges").childElementCount;
        $("posts-list-container").innerHTML = `
            <div class="empty">
                <p>${nothingGone ? LEGACY_VIEWS[legacyView].none : "Nothing matches these filters."}</p>
                ${nothingGone ? "" : '<button type="button">Clear all filters</button>'}
            </div>
        `;
        $("posts-list-container").querySelector("button")?.addEventListener("click", resetFilters);
    } else {
        appendItems(filteredItems.slice(0, atLeast));
    }
    fillHistory();
}

function appendItems(items) {
    const listContainer = $("posts-list-container");
    listContainer.querySelector(".empty")?.remove();
    const rows = items.map(renderItem);
    listContainer.append(...rows);
    shownCount += items.length;

    // Measured after insertion: only text that really overflows gets a toggle.
    // All are clamped first and measured second, which keeps it to one layout pass.
    const bodies = rows.flatMap(row => [...row.querySelectorAll(".item-body")]);
    bodies.forEach(body => body.classList.add("clamped"));
    const long = bodies.filter(body => body.scrollHeight > body.clientHeight + 1);
    bodies.forEach(body => body.classList.toggle("clamped", long.includes(body)));
    long.forEach(body => {
        const toggle = document.createElement("button");
        toggle.type = "button";
        toggle.className = "link expand";
        toggle.textContent = "Show all";
        toggle.addEventListener("click", () => {
            toggle.textContent = body.classList.toggle("clamped") ? "Show all" : "Show less";
        });
        body.after(toggle);
    });
}

const itemTime = (item) => Number(item.created_utc) || 0;

// The oldest loaded unpinned item of a type (ignoring pinned profile posts with old timestamps)
function oldestItem(type) {
    return combinedItems.reduce((oldest, item) =>
        item.type === type && !item.pinned && itemTime(item) && (!oldest || itemTime(item) < itemTime(oldest)) ? item : oldest, undefined);
}

const unfinishedTypes = () => ["submission", "comment"].filter(type => !older[type].done);

/* Posts and comments load separately, so one can reach further back than the other. Rows older than
   that point wait, otherwise the next batch would push in above what you're reading. A filtered list
   shows every match at once: with only a few, waiting looks like nothing was found. */
function readyItems() {
    if (sortBy !== "date-newest" || filteredItems.length < visibleItems().length) return filteredItems;
    const reached = Math.max(...unfinishedTypes().map(oldestItem).filter(Boolean).map(itemTime), 0);
    return filteredItems.filter(item => itemTime(item) >= reached);
}

function nearEnd() {
    return !$("tab-history").hidden && !$("results").hidden && !document.hidden
        && $("load-more").getBoundingClientRect().top < innerHeight + 800;
}

// Adds rows until the screen is full
function fillHistory() {
    if (!older || document.body.classList.contains("waiting")) return;
    const ready = nearEnd() ? readyItems() : [];
    while (shownCount < ready.length && nearEnd()) {
        appendItems(ready.slice(shownCount, shownCount + rowsPerStep));
    }
    renderLoader();
}

function loadUpTo(count) {
    target = count;
    older.failed.clear();
    loadNext();
    renderLoader();
}

const loadableTypes = () => unfinishedTypes().filter(type => !older.failed.has(type));
const wantsMore = () => visibleItems().length < target && loadableTypes().length > 0;

// Keeps going batch by batch, on any tab, until the target or the end. A new lookup pauses it.
function loadNext() {
    if (wantsMore() && !$("btn-search-submit").disabled) loadOlder();
}

async function loadOlder() {
    const state = older;
    if (state.busy || !loadableTypes().length) return;
    // Whichever type has reached back least goes next, so both move through time together
    const reach = (type) => { const item = oldestItem(type); return item ? itemTime(item) : Infinity; };
    const type = loadableTypes().sort((a, b) => reach(b) - reach(a))[0];

    state.busy = true;
    state.since = Date.now();
    state.type = type;
    const stopMoon = spinMoon($("older-moon"));
    renderLoader();
    const page = state[type], oldest = oldestItem(type);
    const params = new URLSearchParams({ username: profileData.name, kind: type, source: page.source });
    // One second of overlap, so items posted in the same second aren't skipped
    if (oldest) params.set("before", Math.floor(itemTime(oldest)) + 1);
    if (page.source === "archive" && page.onReddit) params.set("reddit_complete", 1);
    if (page.source === "reddit") {
        // Reddit can only continue from an item it still lists itself, not from one an archive added
        // (and ignore pinned posts, which sit at the top of a profile with old timestamps).
        const listed = combinedItems.filter(item => item.type === type && item.sources?.includes("Reddit") && !item.pinned);
        const last = listed.reduce((a, b) => !a || itemTime(b) <= itemTime(a) ? b : a, null);
        if (last) params.set("after", `${type === "submission" ? "t3" : "t1"}_${last.id}`);
        params.set("listed", listed.length);
    }

    try {
        const response = await fetch(`/api/older?${params}`);
        if (!response.ok) throw new Error(`Server returned ${response.status}`);
        const { items, warnings, reddit_done, reddit_complete, archive_answered } = await response.json();
        if (state !== older) return; // another profile was opened meanwhile
        if (warnings && Object.keys(warnings).length) {
            metadata.archive_errors = { ...(metadata.archive_errors || {}), ...warnings };
            renderArchiveStatus();
        }
        if (page.source === "reddit") page.redditFailed = false;
        const known = new Set(combinedItems.filter(item => item.type === type).map(item => item.id));
        const fresh = items.filter(item => !known.has(item.id));
        if (fresh.length) {
            addItems(type, fresh);
            if (reddit_done) {
                page.source = "archive";
                page.onReddit = Boolean(reddit_complete);
            }
        }
        // If Reddit reached its ceiling or returned nothing new, continue from the archives
        // (unless the archives already answered empty for this stretch).
        else if (page.source === "reddit" && !(archive_answered && items.length === 0)) {
            page.source = "archive";
            if (reddit_done) page.onReddit = Boolean(reddit_complete);
        } else {
            page.done = true;
            filterItems();
        }
        fillHistory();
        await new Promise(resolve => setTimeout(resolve, 1000)); // be gentle with the source
    } catch (error) {
        console.error("Loading older items failed:", error);
        // "Try again" asks Reddit once more; if that fails too, the archives take over
        if (page.source === "reddit" && page.redditFailed) {
            page.source = "archive";
        } else {
            page.redditFailed ||= page.source === "reddit";
            state.failed.add(type);
        }
    } finally {
        stopMoon();
        state.busy = false;
        if (state === older) {
            loadNext();
            fillHistory();
        }
    }
}

function addItems(type, fresh) {
    const allSelected = Object.keys(rawSubreddits).every(sub => selectedSubreddits.has(sub));
    // The rows on screen are always the first ones of filteredItems
    const rowTop = (index) => $("posts-list-container").children[index].getBoundingClientRect().top;
    const lastShown = filteredItems[shownCount - 1];
    const firstInView = filteredItems.slice(0, shownCount).findIndex((_, index) => rowTop(index) >= 0);
    const reading = filteredItems[firstInView], top = reading && rowTop(firstInView);
    const items = fresh.map(item => cleanItem(item, type));
    (type === "submission" ? rawSubmissions : rawComments).push(...fresh);
    combinedItems.push(...items);

    metadata.submissions_total = rawSubmissions.length;
    metadata.comments_total = rawComments.length;
    metadata.items_analyzed = combinedItems.length;
    if (profileData.synthesized) {
        const score = (list) => list.reduce((sum, item) => sum + (item.score || 0), 0);
        profileData.link_karma = score(rawSubmissions);
        profileData.comment_karma = score(rawComments);
        profileData.total_karma = profileData.link_karma + profileData.comment_karma;
        profileData.created_utc = lowest(combinedItems.map(itemTime).filter(Boolean));
    }

    rawSubreddits = tallySubreddits();
    if (allSelected) Object.keys(rawSubreddits).forEach(sub => selectedSubreddits.add(sub));
    const subList = $("filter-subreddit-list"), scrolled = subList.scrollTop;
    renderTotals(false);
    updateSubredditCheckboxes();
    subList.scrollTop = scrolled;
    filterItems();

    // New items that belong between the rows on screen: draw those again, without moving what you're reading
    const shown = filteredItems.indexOf(lastShown) + 1;
    if (shown > shownCount) {
        renderHistoryList(shown);
        if (firstInView > 0) scrollBy({ top: rowTop(filteredItems.indexOf(reading)) - top, behavior: "instant" });
    }
}

function renderLoader() {
    const count = visibleItems().length;
    const ended = unfinishedTypes().length === 0;
    const stuck = !ended && !loadableTypes().length;
    const loading = !ended && !stuck && (older.busy || wantsMore());
    const toTarget = loading && count < target && target !== Infinity;

    $("older-moon").hidden = !older.busy;
    $("loader-count").textContent = toTarget
        ? `${count.toLocaleString()} of ${target.toLocaleString()} loaded`
        : `${count.toLocaleString()} loaded`;
    $("loader-bar").hidden = !toTarget;
    $("loader-bar").max = toTarget ? target : 1;
    $("loader-bar").value = toTarget ? count : 0;

    // How far back the history is complete: as far as the type that reaches back least
    const reached = Math.max(...unfinishedTypes().map(oldestItem).filter(Boolean).map(itemTime), 0);
    const since = reached ? `Complete back to ${new Date(reached * 1000).toLocaleDateString(undefined, { dateStyle: "medium" })}.` : "";
    const missing = (Object.keys(metadata.archive_errors || {}).length ? " Some may be missing: see the archive notice." : "")
        + ([older.submission, older.comment].some(page => page.redditFailed) ? " Reddit stopped answering, so some of its items may be missing." : "");
    const place = [...older.failed].some(type => older[type].source === "archive") ? "The archives" : "Reddit";
    const held = filteredItems.length - readyItems().length;
    const waiting = held ? ` ${held.toLocaleString()} older waiting.` : "";
    const text = ended ? `That's everything the sources have.${missing}`
        : stuck ? `${place} didn't answer.`
        : older.failed.size ? `${older.failed.has("submission") ? "Posts" : "Comments"} didn't load.${waiting}`
        : since + waiting + (loading && count >= target ? " Stopping…" : "");
    if ($("loader-text").textContent !== text) $("loader-text").textContent = text;
    $("loader-seconds").textContent = older.busy
        ? `Fetching ${older.type === "submission" ? "posts" : "comments"}, ${Math.round((Date.now() - older.since) / 1000)}s`
        : "";

    $("load-form").hidden = loading || ended || stuck;
    $("btn-stop").hidden = !loading || count >= target;
    $("btn-retry").hidden = !older.failed.size || ended;
}

function itemArchiveLinks(permalink) {
    if (!permalink) return "";
    const norm = permalink.startsWith("/") ? permalink : `/${permalink}`;
    const safeNorm = escapeHtml(norm);
    const encodedReddit = escapeHtml(`https://www.reddit.com${norm}`);
    return `
        <div class="item-archives">
            <span>Archives:</span>
            <a href="https://undelete.pullpush.io${safeNorm}" target="_blank" rel="noopener noreferrer">Undelete PullPush</a>
            <a href="https://ihsoyct.github.io${safeNorm}" target="_blank" rel="noopener noreferrer">ihsoyct</a>
            <a href="https://www.reveddit.com${safeNorm}" target="_blank" rel="noopener noreferrer">Reveddit</a>
            <a href="https://web.archive.org/web/*/${encodedReddit}" target="_blank" rel="noopener noreferrer">Wayback</a>
        </div>
    `;
}

function renderItem(item) {
    const isPost = item.type === "submission";
    const score = item.score || 0;
    // Reddit starts everything at 1, so 1 is neutral
    const scoreClass = score > 1 ? "up" : score < 1 ? "down" : "";
    const date = item.created_utc
        ? new Date(item.created_utc * 1000).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" })
        : "date unknown";
    const text = isPost ? item.selftext : item.body;
    const link = (label, className) => `<a class="${className}" href="https://www.reddit.com${escapeHtml(item.permalink || "")}" target="_blank" rel="noopener noreferrer">${label}</a>`;
    const sub = `<button type="button" class="link">r/${escapeHtml(item.subreddit)}</button>`;
    const statusBadge = item.archived_status === "recovered"
        ? '<span class="item-badge">Recovered from archive</span>'
        : item.archived_status === "deleted_or_removed"
        ? '<span class="item-badge">Not found on Reddit</span>'
        : item.removed_by_category
        ? `<span class="item-badge">Removed (${escapeHtml(item.removed_by_category)})</span>`
        : isGone(item)
        ? '<span class="item-badge">Deleted/removed</span>'
        : "";
    const sourceText = Array.isArray(item.sources) && item.sources.length ? ` · via ${escapeHtml(item.sources.join(" + "))}` : "";

    const row = document.createElement("article");
    row.className = `item ${isPost ? "post" : "comment"}`;
    row.innerHTML = `
        <div class="score ${scoreClass}" title="Score">${score.toLocaleString()}</div>
        <div>
            ${isPost ? link(highlightKeyword(item.title, currentKeyword), "item-title") : ""}
            <p class="item-meta">${statusBadge}${isPost
                ? `Posted in ${sub}, ${escapeHtml(date)}`
                : `Commented in ${sub}, ${escapeHtml(date)}, ${item.link_title ? `on ${link(escapeHtml(item.link_title), "")}` : link("view on Reddit", "")}`}${sourceText}</p>
            ${isPost && /^https?:\/\//i.test(item.url) && !item.is_self ? `<a class="item-out" href="${escapeHtml(item.url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(item.url)}</a>` : ""}
            ${text ? `<div class="item-body">${highlightKeyword(text, currentKeyword)}</div>` : ""}
            ${itemArchiveLinks(item.permalink)}
        </div>
    `;
    row.querySelector(".item-meta button").addEventListener("click", () => showOnlySubreddit(item.subreddit));
    return row;
}

function highlightKeyword(text, keyword) {
    const rude = legacy && ["rude", "both"].includes(legacyView) && rudePattern;
    if (!text || (!keyword && !rude)) return escapeHtml(text);

    // Split the raw text and escape each piece, so a match can't land inside an entity like &amp;
    return text.split("\n").map(line => {
        const wanted = [keyword && escapeRegex(keyword), !isQuote(line) && rude].filter(Boolean);
        if (!wanted.length) return escapeHtml(line);
        return line.split(new RegExp(`(${wanted.join("|")})`, "giu"))
            .map((part, i) => i % 2 ? `<mark>${escapeHtml(part)}</mark>` : escapeHtml(part)).join("");
    }).join("\n");
}

// Only what the "u" flag allows to be escaped
const escapeRegex = (text) => text.replace(/[\/\\^$*+?.()|[\]{}]/g, "\\$&");

function triggerDownload(blob, filename) {
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = filename;
    link.style.visibility = "hidden";
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    URL.revokeObjectURL(url);
}

function csvCell(val) {
    // Excel runs text starting with these characters as a formula; a leading ' stops that
    const text = typeof val === "string" && /^[=+\-@\t\r]/.test(val) ? `'${val}` : String(val ?? "");
    return `"${text.replace(/"/g, '""')}"`;
}

function exportToCSV() {
    if (filteredItems.length === 0) return;

    const headers = ["Type", "Subreddit", "Date (UTC)", "Score", "Title/Context", "Content Body", "Reddit URL"];
    const rows = filteredItems.map(item => {
        const isSub = item.type === "submission";
        return [
            isSub ? "Submission" : "Comment",
            item.subreddit,
            item.created_utc ? new Date(item.created_utc * 1000).toISOString() : "",
            item.score,
            isSub ? item.title : (item.link_title || "Comment"),
            isSub ? item.selftext : item.body,
            `https://www.reddit.com${item.permalink}`
        ].map(csvCell).join(",");
    });

    // Excel needs the byte-order mark to read the file as UTF-8
    const blob = new Blob(["\uFEFF" + [headers.join(","), ...rows].join("\n")], { type: "text/csv;charset=utf-8;" });
    triggerDownload(blob, `reddit_scout_${profileData.name}_filtered.csv`);
}

function exportToJSON() {
    if (filteredItems.length === 0) return;

    const dataStr = JSON.stringify({
        profile: profileData,
        scraped_metadata: metadata,
        filtered_records: filteredItems
    }, null, 4);

    const blob = new Blob([dataStr], { type: "application/json;charset=utf-8;" });
    triggerDownload(blob, `reddit_scout_${profileData.name}_filtered.json`);
}
