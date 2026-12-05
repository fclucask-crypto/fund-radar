# Fund Radar

**Turn new SEC Form D filings into a ranked list of sales prospects.**

Every private fund and startup that raises money in the US must file a
[Form D](https://www.sec.gov/resources-small-businesses/exempt-offerings/filing-form-d-notice)
with the SEC within 15 days of its first sale. The filings are public and
structured: who is raising, how much, how much is left, when the first close
happened, the investor type, and the executives behind it.

![Fund Radar report: new private funds raising in New York, one week of real SEC filings](docs/report.png)

*A real week of SEC filings (Nov 29 – Dec 5, 2026): 903 Form Ds narrowed to 31
New York fund leads, ranked, with the reasons behind each score.*

Sales teams that sell to new funds (fund administrators, fund banking, LP
portals, cap-table and research software, data providers, law and audit firms)
mostly read these by hand. Fund Radar reads every new filing, keeps the ones
that fit a target profile, scores them, and explains each lead in plain English.

```
$ python -m fundradar profiles/new-funds-ny.toml --days 7

   94  Hudson Line Capital Fund I, L.P.        Private Equity Fund   $250M  New York
       first fund (Fund I): a new manager building its back office
       $190M still to raise · first close 2026-11-20 · institutional investors (3(c)(7))
       placement agent: Park Lane Placement LLC · 2 vehicles (main fund + offshore feeder)
   51  Bowery Macro Master Fund Ltd.           Hedge Fund       Indefinite  New York
       open-ended raise · new fund vehicle · pre-launch: no sales yet
```

*(Example uses the fictional fund in the test fixtures.)*

## Why a new fund is a good lead

A fund that just held its first close has to stand up its whole back office in
the following months: administrator, bank accounts, audit, LP reporting,
compliance, research tools. Fund Radar weights the signals that say *this one
is buying now*:

| Signal | Why it matters |
|---|---|
| **Fund I** (or a newly formed vehicle) | First-time managers have no incumbent vendors |
| **First close in the last 120 days** | The buying window is open |
| **Money still to raise** | Actively fundraising; needs investor-facing tools |
| **3(c)(7) or $1M+ minimum** | Institutional investors expect institutional infrastructure |
| **Placement agent** | A serious, marketed raise |
| **Raise size** (log scale) | Bigger funds, bigger contracts |

## Who's behind the fund

Each fund lead is matched to the firm that runs it, from two more free SEC
sources:

- **Investment adviser rosters** (Form ADV, published monthly): the manager's
  website, when it registered with the SEC, staff count, assets under
  management, and how many private funds it already runs, of what kind.
- **Fund history** (EDGAR company search): the manager's earlier funds and
  what each set out to raise, so a lead can say *"Fund II was $150M; this one
  targets $400M."*

That changes the score:

| Finding | Effect |
|---|---|
| This fund is 1.5x+ the last one | **+8**, "growing manager" |
| Registered with the SEC in the last two years | **+6**, "new firm" |
| 15 staff or fewer | **+4**, likely to outsource its back office |
| 500+ staff or $20B+ AUM | **−15**, an established firm that already has its vendors |

Matching is strict: a firm must share the fund's name (or the management
company named on the filing) and either be in the same state or already run
the same kind of fund. When it can't tell firms apart, it leaves the manager
blank rather than guess. Expect a match for roughly half of new fund leads;
brand-new managers often aren't on the roster yet. Skip this step with
`--no-enrich`.

Feeder, parallel and offshore vehicles of the same fund (`Fund I`, `Fund I-A`,
`Fund I (Offshore)`) are folded into one lead so the list isn't padded.

## Output

Each run writes three files to `output/`:

- **`<profile>.html`**: a filterable report. Each lead expands to show why it
  scored, the people named on the filing, and a link to the SEC filing.
- **`<profile>.csv`**: CRM-ready (score, fund, type, raise, remaining, first
  close, key people, placement agent, reasons, SEC link, plus the manager's
  name, website, founding year, staff, AUM, fund mix, earlier funds and SEC
  profile link).
- **`<profile>.md`**: a short brief of the top leads.

## Profiles

A profile is a small TOML file that says who counts as a lead:

```toml
[filters]
states = ["NY"]
kinds = ["Private Equity Fund", "Venture Capital Fund", "Hedge Fund"]
min_offering = 10_000_000
max_first_sale_age_days = 180
exclude_name_keywords = ["real estate", "co-invest", "spv"]

[kind_bonus]
"Private Equity Fund" = 5
```

Two are included:

- `profiles/new-funds-ny.toml`: new PE, VC and hedge funds in New York.
- `profiles/startups-raising-ny.toml`: NYC startups that just closed a round
  (for selling banking, payroll, HR or security software).

## Setup

Python 3.11+, standard library only. No API key needed.

The SEC asks automated tools to identify themselves with a contact email and
to stay under 10 requests a second. Set the email once:

```bash
export SEC_USER_AGENT="Fund Radar you@example.com"
```

Then run:

```bash
python -m fundradar profiles/new-funds-ny.toml --days 7
```

Downloads are cached in `.cache/`, so re-running or widening the window only
fetches what's new. A week of filings is roughly 1,000–2,000 documents, and
the first run takes a few minutes at the SEC's rate limit.

## Run it on GitHub (no install)

The workflow in `.github/workflows/weekly.yml` runs Fund Radar on GitHub's
servers:

- **Every Monday morning** it reads the past week's filings and emails the top
  leads, with the full reports attached.
- **Any time:** on the **Actions** tab, choose **Fund Radar → Run workflow**,
  pick how many days to read, and download the reports from the finished run
  (under *Artifacts*).

Repository secrets it uses (**Settings → Secrets and variables → Actions**):

| Secret | What it is |
|---|---|
| `SEC_CONTACT_EMAIL` | Contact email the SEC requires from automated tools (required) |
| `SMTP_USER` | Gmail address that sends the email (optional; no email without it) |
| `SMTP_PASSWORD` | A Gmail [app password](https://myaccount.google.com/apppasswords) |
| `DIGEST_TO` | Where to send it, if not `SMTP_USER` (optional) |

## How it works

1. **Index.** Reads EDGAR's daily form index for each business day in the
   window and keeps `D` filings (`D/A` amendments optional).
2. **Parse.** Downloads each filing's `primary_doc.xml` and extracts the
   issuer, fund type, offering amounts, dates, exemptions, related persons
   and placement agents (`fundradar/formd.py`).
3. **Filter and score.** Applies the profile, scores each filing, and writes a
   reason for every point it awards (`fundradar/score.py`).
4. **Fold.** Merges sibling vehicles into one lead.
5. **Enrich.** Matches each fund to its adviser and earlier funds, and
   adjusts the score (`fundradar/enrich.py`).
6. **Report.** Writes the HTML, CSV and Markdown (`fundradar/report.py`).

## Tests

```bash
python -m pytest -q
```

The tests use fictional Form D filings in `tests/fixtures/` and a fake SEC
client, so they run offline.

## Notes

Form D data is self-reported by the filer and public. "Indefinite" offering
sizes are common for hedge funds. Scores are a starting point for research,
not investment advice.
