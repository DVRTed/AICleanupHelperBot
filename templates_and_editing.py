import re
import time

import pywikibot

ARTICLE_ROW = re.compile(
    r"\{\{\s*[aA]IC article row\s*\|\s*(?:article=)?\s*(?P<title>[^|}]+?)\s*"
    r"(?:\|\s*(?:status=)?\s*(?P<status>[^|}]*))?(?:\||\}\})"
)
COMMENTS = re.compile(r"<!--.*?(?:-->|\Z)", re.DOTALL)

RESOLVED_STATUSES = {
    "completed",
    "c",
    "unnecessary",
    "u",
    "unneeded",
    "tagged",
    "tag",
    "tg",
}


def parse_unresolved_articles(case_text):
    unresolved = set()
    uncommented = COMMENTS.sub("", case_text)

    for row in ARTICLE_ROW.finditer(uncommented):
        status = (row["status"] or "").strip().lower()
        if status in RESOLVED_STATUSES:
            continue
        unresolved.add(row["title"])

    return unresolved


def apply_edits(case_cache, article_cache, site, dry_run, request_pause):
    stats = {"pages_edited": 0, "completed": 0, "tagged": 0, "failed": 0}

    for case_title in list(case_cache):
        page = pywikibot.Page(site, case_title)
        text = page.text

        # mask comments to preserve offsets
        masked = COMMENTS.sub(lambda m: " " * len(m.group(0)), text)

        edits = []
        for row in ARTICLE_ROW.finditer(masked):
            status = (row["status"] or "").strip().lower()
            if status in RESOLVED_STATUSES:
                continue

            cached = article_cache.get(pywikibot.Page(site, row["title"]).title())
            if not cached:
                continue
            if cached["state"] != "ok":
                new_status = "completed"
            elif cached["tagged"]:
                new_status = "tagged"
            else:
                continue

            end = row.end() - (
                2 if masked[row.start() : row.end()].endswith("}}") else 1
            )
            edits.append((row.end("title"), end, new_status))

        if not edits:
            continue

        new_text = text
        for start, end, new_status in reversed(edits):
            new_text = new_text[:start] + f"|status={new_status}" + new_text[end:]

        counts = {"completed": 0, "tagged": 0}
        for _, _, new_status in edits:
            counts[new_status] += 1
        parts = [f"{n} {name}" for name, n in counts.items() if n]
        summary = f"Bot: marked {', '.join(parts)}"

        if dry_run:
            pywikibot.info(f"[DRY RUN] {case_title}: {summary}")
            pywikibot.showDiff(text, new_text, context=1)
        else:
            try:
                page.text = new_text
                page.save(summary=summary)
                time.sleep(request_pause)
            except Exception as error:
                pywikibot.error(f"Failed to save {case_title}: {error!r}")
                stats["failed"] += 1
                continue

        stats["pages_edited"] += 1
        stats["completed"] += counts["completed"]
        stats["tagged"] += counts["tagged"]

    return stats
