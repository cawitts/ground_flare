# ground_flare

Looks up the Cloudflare Gateway categories (Technology, Shopping, ...) of a list of domains.

It sends each domain as a DNS lookup through your own Cloudflare Gateway, then reads the categories Gateway assigned from your Gateway logs.

## Setup

### 1. Turn on Cloudflare Zero Trust

1. [Sign up for Cloudflare](https://dash.cloudflare.com/sign-up), or log in.
2. In the dashboard, open **Zero Trust** and choose a team name (any name works).
3. Pick a plan. Cloudflare asks for payment details even on the Free plan, but doesn't charge you for it.

### 2. Create a DNS location

This gives you your own DNS address, so Gateway sees and logs the lookups.

1. Go to **Zero Trust > Traffic controls > Resolver endpoints** and select **Add a location**.
2. Give it a name and turn on the DNS over HTTPS (DoH) endpoint. Don't require a user token for it: the script doesn't send one.
3. Finish the steps, then open the location and copy its DNS over HTTPS address. It looks like `https://<your subdomain>.cloudflare-gateway.com/dns-query`. This is your `GATEWAY_DOH_URL`.

### 3. Check that DNS logging is on

Go to **Zero Trust > Traffic controls > Traffic settings**. Under **Log traffic activity**, DNS must be set to log everything, not only blocks. That's the default.

### 4. Get your account ID

In the Cloudflare dashboard, press Ctrl+K (Cmd+K on a Mac), type `Copy account ID` and select it. This is your `CLOUDFLARE_ACCOUNT_ID`.

### 5. Create an API token

1. Go to your profile icon **> Settings > User settings > API credentials > API tokens** and select **Create token**.
2. Start from scratch with an account policy for your account, and add the **Zero Trust Read** permission.
3. Create the token and copy it right away: it's only shown once. This is your `CLOUDFLARE_API_TOKEN`.

If the script says `gateway-analytics/activities failed` with a 403 error, the token isn't allowed to read the logs. Cloudflare doesn't document which permission that endpoint needs.

### 6. Install the script

You need Python 3.9 or newer.

```
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Open `.env` and fill in the three values from the steps above. Keep that file private.

## Input

Either of these:

- a `.txt` file with one domain or URL per line
- a [Tranco](https://tranco-list.eu) `.csv`: `rank,domain` rows with no header

## Run

For a first try, set `LIMIT = 100` near the top of `run.py`. Every domain is a real lookup on your Cloudflare account.

```
python3 run.py domains.txt
```

Domains are sent in batches of 50,000. After each batch, the script waits a minute for Gateway's logs to catch up, reads the categories and saves them. A list of 1 million is 20 batches, so expect it to take a while. If many lookups fail, lower `CONCURRENT` near the top of `run.py`.

You can stop it with Ctrl+C. Run the same command again to continue: it skips the domains it already has. Continue within 24 hours, or the domains it had sent but not saved yet are sent again.

## Output

Everything is saved in `output/`, named after your input file. For `domains.txt`:

| File | What's in it |
|---|---|
| `domains_results.csv` | The categories of each domain |
| `domains_sent.csv` | Every lookup: time, DNS status (0: fine, 3: the domain doesn't exist) and any error |
| `domains_skipped.csv` | Input lines that aren't valid domains |
| `domains.log` | Each domain as it's sent and categorized; watch it with `tail -f output/domains.log` |
| `categories_<date>.csv` | Cloudflare's full list of category IDs and names |

The results look like this:

```
rank,domain,categories,subcategories,category_ids
1,google.com,Technology,Search Engines,26;145
4,facebook.com,Society & Lifestyle,Social Networks,149;24
```

`rank` is empty for a `.txt`. Several categories are separated by `;`, and they're empty if Cloudflare has none for the domain.

## Good to know

The script reads the logs from an endpoint that isn't in Cloudflare's public API docs, so it may break without notice.
