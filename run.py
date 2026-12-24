import asyncio
import csv
import os
import re
import ssl
import sys
import time
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp
import certifi
import httpx
from dotenv import load_dotenv

HERE = Path(__file__).resolve().parent
if len(sys.argv) != 2:
    raise SystemExit("usage: python3 run.py <file>  (.txt with one domain per line, or .csv with rank,domain rows)")
INPUT = Path(sys.argv[1])
RESULTS = HERE / "output" / f"{INPUT.stem}_results.csv"
SENT = HERE / "output" / f"{INPUT.stem}_sent.csv"  # every lookup: when, DNS status, error
LOG = HERE / "output" / f"{INPUT.stem}.log"  # each domain as it's sent and categorized
SKIPPED = HERE / "output" / f"{INPUT.stem}_skipped.csv"  # input lines that aren't domains
CATEGORIES = HERE / "output" / f"categories_{date.today()}.csv"  # Cloudflare's category list

LIMIT = None         # only the first this many domains; None: all of them
BATCH_SIZE = 50_000
CONCURRENT = 200     # lookups at once
WAIT_SECONDS = 60    # time for the lookups to show up in Gateway's logs
ROUNDS = 3           # tries per batch for domains that don't show up
DEFER = 1000         # this many or fewer missing from a batch: retry them together at the end
PAGE_SIZE = 500      # log entries per API request

load_dotenv(HERE / ".env")
try:
    TOKEN = os.environ["CLOUDFLARE_API_TOKEN"]
    ACCOUNT_ID = os.environ["CLOUDFLARE_ACCOUNT_ID"]
    DOH_URL = os.environ["GATEWAY_DOH_URL"]
except KeyError as e:
    raise SystemExit(f"{e} is not set: add it to {HERE / '.env'}")

API = f"https://api.cloudflare.com/client/v4/accounts/{ACCOUNT_ID}"


def api_get(path, **params):
    for attempt in range(1, 6):
        try:
            resp = httpx.get(f"{API}/{path}", params=params, timeout=60,
                             headers={"Authorization": f"Bearer {TOKEN}"})
            data = resp.json()
            if data.get("success"):
                return data["result"]
            error = f"{resp.status_code} {data.get('errors')}"
            if resp.status_code in (401, 403):
                raise SystemExit(f"{path} failed: {error}\ncheck CLOUDFLARE_API_TOKEN and its permissions")
        except (httpx.HTTPError, ValueError) as e:
            error = repr(e)
        print(f"  {path} failed: {error}")
        if attempt < 5:
            time.sleep(10 * attempt)
    raise SystemExit("Cloudflare API keeps failing, stopping")


def load_categories():
    names = {}
    for parent in api_get("gateway/categories"):
        names[parent["id"]] = (parent["name"], "")
        for sub in parent.get("subcategories") or []:
            names[sub["id"]] = (parent["name"], sub["name"])
    with open(CATEGORIES, "w", newline="") as f:
        out = csv.writer(f)
        out.writerow(["id", "category", "subcategory"])
        out.writerows([i, *name] for i, name in sorted(names.items()))
    return names


async def send(domains):
    """Look every domain up through Gateway, which logs its categories."""
    limit = asyncio.Semaphore(CONCURRENT)
    count = failed = 0

    async def lookup(domain):
        nonlocal count, failed
        async with limit:
            sent_at, status, error = int(time.time()), "", ""
            try:
                async with client.get(DOH_URL, params={"name": domain, "type": "A"}) as resp:
                    resp.raise_for_status()
                    status = (await resp.json(content_type=None))["Status"]  # 0: fine, 3: the domain doesn't exist
            except aiohttp.ClientResponseError as e:
                error = f"HTTP {e.status}"
            except Exception as e:  # one bad lookup shouldn't stop the batch
                error = type(e).__name__
        count += 1
        failed += bool(error)
        out.writerow([domain, sent_at, status, error])
        log.write(f"{time.strftime('%F %T')} [{count}/{len(domains)}] {domain} {f'FAILED ({error})' if error else 'sent'}\n")
        print(f"\r  sent {count}/{len(domains)}, {failed} failed", end="", flush=True)

    with open(SENT, "a", newline="") as f, open(LOG, "a") as log:
        out = csv.writer(f)
        if f.tell() == 0:
            out.writerow(["domain", "sent_at", "dns_status", "error"])
        # aiohttp, not httpx: httpx is many times slower with this many lookups at once
        connector = aiohttp.TCPConnector(limit=CONCURRENT, ssl=ssl.create_default_context(cafile=certifi.where()))
        async with aiohttp.ClientSession(connector=connector, timeout=aiohttp.ClientTimeout(total=10),
                                         headers={"accept": "application/dns-json"}) as client:
            await asyncio.gather(*map(lookup, domains))
    print()
    if failed == len(domains) > 10:
        raise SystemExit("every lookup failed, stopping: check GATEWAY_DOH_URL and your connection")


def read_logs(since):
    found, page, now = {}, 1, int(time.time())
    while True:
        # undocumented dashboard endpoint
        logs = api_get("gateway-analytics/activities", page=page, limit=PAGE_SIZE,
                       to=now, fields="datetime,query,initial_category_ids", **{"from": since})["logs"]
        for entry in logs:
            found[(entry.get("query") or "").lower().rstrip(".")] = entry.get("initial_category_ids") or []
        print(f"\r  read {page} pages of logs", end="", flush=True)
        if len(logs) < PAGE_SIZE:
            print()
            return found
        page += 1


def clean(value):
    """https://www.x.com/page -> x.com; empty if it isn't a domain."""
    value = value.strip().lower()
    try:
        host = urlsplit(value if "://" in value else "https://" + value).hostname or ""
    except ValueError:
        return ""
    host = host.rstrip(".")
    if host.startswith("www.") and host.count(".") > 1:  # but www.com is a domain itself
        host = host[4:]
    return host if "." in host and re.fullmatch(r"[a-z0-9.-]+", host) else ""


def read_input():
    """{domain: rank}, in the file's order."""
    if not INPUT.exists():
        raise SystemExit(f"{INPUT} not found")
    ranks, skipped = {}, []
    with open(INPUT, newline="", encoding="utf-8-sig") as f:
        for row in csv.reader(f):
            if not row or not row[-1].strip():
                continue
            domain = clean(row[-1])
            if domain:
                # a .txt has no ranks; listed twice: keep the better rank
                ranks.setdefault(domain, row[0] if len(row) > 1 else "")
            else:
                skipped.append(row)
    if skipped:
        with open(SKIPPED, "w", newline="") as f:
            csv.writer(f).writerows(skipped)
        print(f"skipped {len(skipped)} lines that aren't domains, saved to output/{SKIPPED.name}")
    return ranks


def print_summary(domains):
    with open(RESULTS, newline="") as f:
        results = {row["domain"]: row["category_ids"] for row in csv.DictReader(f)}
    missing = [d for d in domains if d not in results]
    done = len(domains) - len(missing)
    empty = sum(1 for d in domains if results.get(d) == "")
    print(f"\n{done}/{len(domains)} done, {empty} uncategorized, {len(missing)} missing")
    if missing:
        print("missing: " + ", ".join(missing[:10]) + (", ..." if len(missing) > 10 else ""))


def main():
    RESULTS.parent.mkdir(exist_ok=True)
    ranks = read_input()
    domains = list(ranks)[:LIMIT]

    done = set()
    if RESULTS.exists():
        with open(RESULTS, newline="") as f:
            done = {row["domain"] for row in csv.DictReader(f)}
    todo = [d for d in domains if d not in done]
    print(f"{len(domains)} domains, {len(todo)} to do")

    names = load_categories()
    with open(RESULTS, "a", newline="") as f:
        out = csv.writer(f)

        def save(domains, found):
            """Write the domains that were found, return the ones that weren't."""
            hits = [d for d in domains if d in found]
            with open(LOG, "a") as log:
                for n, d in enumerate(hits, 1):
                    known = [names.get(c, (f"unknown {c}", "")) for c in found[d]]
                    categories = ";".join(sorted({parent for parent, _ in known}))
                    subcategories = ";".join(sorted(sub for _, sub in known if sub))
                    out.writerow([ranks[d], d, categories, subcategories, ";".join(map(str, found[d]))])
                    log.write(f"{time.strftime('%F %T')} [{n}/{len(hits)}] {d}: {categories or 'no category'}"
                              + (f" ({subcategories})" if subcategories else "") + "\n")
            f.flush()
            return [d for d in domains if d not in found]

        if f.tell() == 0:
            out.writerow(["rank", "domain", "categories", "subcategories", "category_ids"])
            f.flush()
        elif todo:
            # pick up what an interrupted run sent but didn't get to save
            print("checking the logs for domains sent by the last run")
            last_save = int(RESULTS.stat().st_mtime)
            count = len(todo)
            todo = save(todo, read_logs(max(last_save - 60, int(time.time()) - 24 * 3600)))
            print(f"  got {count - len(todo)}, {len(todo)} left to send")

        def run_rounds(missing, defer):
            """Send, wait, read the logs, and again for the ones still missing. Returns those left."""
            start = int(time.time()) - 60
            for _ in range(ROUNDS):
                print(f"sending {len(missing)}")
                asyncio.run(send(missing))
                print(f"  waiting {WAIT_SECONDS}s for the logs")
                time.sleep(WAIT_SECONDS)
                sent = len(missing)
                missing = save(missing, read_logs(start))
                print(f"  got {sent - len(missing)}/{sent}")
                if len(missing) <= defer:
                    break
            return missing

        deferred = []
        for i in range(0, len(todo), BATCH_SIZE):
            left = run_rounds(todo[i:i + BATCH_SIZE], DEFER)
            deferred += left
            print(f"batch done, {len(left)} left for the end, {min(i + BATCH_SIZE, len(todo))}/{len(todo)} overall")
        if deferred:
            print(f"retrying the {len(deferred)} left over")
            run_rounds(deferred, 0)

    print_summary(domains)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        raise SystemExit("\nstopped: run the same command again to continue")
