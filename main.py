import time

import pywikibot
from pywikibot import config, pagegenerators
from pywikibot.data import api

from templates_and_editing import apply_edits, parse_unresolved_articles

DRY_RUN = True

if DRY_RUN:
    config.simulate = True
config.maxlag = 5
config.user_agent_format = "AICleanupHelperBot/1.0 (https://en.wikipedia.org/wiki/User:DVRTed) {pwb} {http_backend}"

BATCH_SIZE = 50  # todo: change this after bot flag
MAX_CATEGORY_FILTER = 50  # todo: change this after bot flag
# all of these are in seconds
REQUEST_BATCH_PAGE_INFO_PAUSE = 2
CYCLE_PAUSE = 20 * 60
ARTICLE_RECHECK_AFTER = 6 * 3600


SITE = pywikibot.Site("test", "wikipedia")

NOTICEBOARD = "Wikipedia:AI noticeboard/"
AI_PARENT_CATEGORY = "Category:Articles containing suspected AI-generated texts"


case_cache = {}
article_cache = {}


def login():
    if SITE.logged_in():
        return
    SITE.login()
    pywikibot.info(f"Logged in as {SITE.user()}")


def split_into_batches(items, batch_size=BATCH_SIZE):
    items = list(items)
    for start in range(0, len(items), batch_size):
        yield items[start : start + batch_size]


def fetch_ai_categories():
    response = api.Request(
        site=SITE,
        parameters={
            "action": "query",
            "list": "categorymembers",
            "cmtitle": AI_PARENT_CATEGORY,
            "cmtype": "subcat",
            "cmlimit": "max",
            "formatversion": 2,
        },
    ).submit()
    time.sleep(REQUEST_BATCH_PAGE_INFO_PAUSE)

    categories = []
    for member in response["query"]["categorymembers"]:
        categories.append(member["title"])

    if len(categories) > MAX_CATEGORY_FILTER:
        raise RuntimeError(
            f"found {len(categories)} categories (max {MAX_CATEGORY_FILTER})"
        )

    return categories


def fetch_pages_info(titles, categories=None, fetching_cases=False):
    # fetches page w/out wikitext, only for the revids
    info_by_title = {}

    for batch in split_into_batches(sorted(titles)):
        parameters = {
            "action": "query",
            "prop": "info",
            "titles": "|".join(batch),
            "formatversion": 2,
        }
        if categories:
            parameters["prop"] = "info|categories"
            parameters["clcategories"] = "|".join(categories)
            parameters["cllimit"] = "max"

        response = api.Request(site=SITE, parameters=parameters).submit()
        query = response["query"]

        normalized = {}
        for entry in query.get("normalized", []):
            normalized[entry["from"]] = entry["to"]

        info_by_returned_title = {}
        for page_info in query["pages"]:
            info_by_returned_title[page_info["title"]] = page_info

        for requested_title in batch:
            returned_title = normalized.get(requested_title, requested_title)
            info_by_title[requested_title] = info_by_returned_title.get(returned_title)

        pywikibot.info(
            f"Fetched info for {len(batch)} {'cases' if fetching_cases else 'articles'}."
        )
        time.sleep(REQUEST_BATCH_PAGE_INFO_PAUSE)

    return info_by_title


def classify_article(page_info):
    if page_info.get("missing"):
        return "deleted"
    if page_info.get("redirect"):
        return "redirect"
    return "ok"


def refresh_cases():
    print()
    pywikibot.info(f"{len(case_cache)} cases cached")
    pywikibot.info(f"{len(article_cache)} articles cached")
    print()
    case_titles = [
        page.title()
        for page in pagegenerators.PrefixingPageGenerator(
            NOTICEBOARD,
            site=SITE,
        )
    ]

    pywikibot.info(f"Found {len(case_titles)} cases to check.")

    info_by_title = fetch_pages_info(case_titles, fetching_cases=True)

    changed_titles = []
    for title in case_titles:
        page_info = info_by_title[title]
        if page_info is None:
            continue

        cached = case_cache.get(title)
        cached_revid = cached["revid"] if cached else None
        if cached_revid != page_info.get("lastrevid"):
            changed_titles.append(title)

    pywikibot.info(f"Found {len(changed_titles)} changed cases to process.")
    print()

    for batch in split_into_batches(changed_titles):
        pages = [pywikibot.Page(SITE, title) for title in batch]
        loaded_pages = pagegenerators.PreloadingGenerator(pages, groupsize=BATCH_SIZE)

        for page in loaded_pages:
            title = page.title()
            case_cache[title] = {
                "revid": info_by_title[title]["lastrevid"],
                "titles": parse_unresolved_articles(page.text),
            }

        time.sleep(REQUEST_BATCH_PAGE_INFO_PAUSE)

    for cached_title in list(case_cache):
        if cached_title not in case_titles:
            del case_cache[cached_title]

    return changed_titles


def refresh_articles():
    now = time.time()

    wanted = set()
    for case in case_cache.values():
        for title in case["titles"]:
            normalized = pywikibot.Page(SITE, title).title()
            wanted.add(normalized)

    due = []
    for title in wanted:
        cached = article_cache.get(title)
        if cached is None or now - cached["checked"] > ARTICLE_RECHECK_AFTER:
            due.append(title)

    if due:
        ai_categories = fetch_ai_categories()
        results = fetch_pages_info(due, categories=ai_categories)
    else:
        results = {}

    for title, page_info in results.items():
        if page_info is None or page_info.get("invalid"):
            continue
        article_cache[title] = {
            "state": classify_article(page_info),
            "tagged": bool(
                page_info.get("categories")
            ),  # has one of those monthly ai cats
            "checked": now,
        }

    for cached_title in list(article_cache):
        if cached_title not in wanted:
            del article_cache[cached_title]

    return len(due)


def print_summary(changed_cases, checked_articles, stats):
    counts = {
        "cases": len(case_cache),
        "articles": len(article_cache),
        "changed_cases": len(changed_cases),
        "checked_articles": checked_articles,
    }

    print()
    pywikibot.info(
        f"cycle summary: {counts['cases']} cases (incl. cached), "
        f"{counts['articles']} articles"
    )

    if (
        counts["cases"] != counts["changed_cases"]
        and counts["changed_cases"] + counts["checked_articles"] > 0
    ):
        pywikibot.info(
            f"{counts['changed_cases']} cases changed and "
            f"{counts['checked_articles']} articles were re-fetched"
        )

    pywikibot.info(
        f"edited: {stats['pages_edited']} pages, "
        f"{stats['completed']} marked completed, {stats['tagged']} marked tagged, "
        f"{stats['failed']} failed"
    )


def main():
    pywikibot.info("cold starting AICleanupHelperBot...")
    i = 0
    while True:
        try:
            i += 1
            print(f"\n=================== cycle start ({i}) ===================")
            if not DRY_RUN:
                login()
            changed_cases = refresh_cases()
            checked_articles = refresh_articles()
            print()
            stats = apply_edits(
                case_cache,
                article_cache,
                SITE,
                DRY_RUN,
                REQUEST_BATCH_PAGE_INFO_PAUSE,
            )
            print_summary(changed_cases, checked_articles, stats)
        except Exception as error:
            pywikibot.error(f"Cycle failed: {error}")

        time.sleep(CYCLE_PAUSE)


if __name__ == "__main__":
    main()
