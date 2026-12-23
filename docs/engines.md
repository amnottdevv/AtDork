# Engines & Providers

AtDork searches through these kinds of engines:

1. **Built-in `ddgs` engines** — provided by the `ddgs` library, no account
   needed (`-m ddgs`, default). Includes Google, Bing, Brave, Wikipedia, ...
2. **Atgne native engines** — AtDork's own scrapers (`-m Atgne`), implemented
   with `primp` (browser TLS/HTTP2 impersonation) and `lxml` (XPath parsing).
   Supported: **DuckDuckGo**, **Mojeek**, **Startpage**.
3. **SearXNG** — your own self-hosted metasearch instance (`-m searxng`),
   reached through its JSON API. One stable target you control; the engines
   behind it are SearXNG's business, not AtDork's.
4. **Dark-web engines** — five `.onion` indexes reached through Tor
   (`-m atgne-dark`): Ahmia, Torch, Excavator, DuckDuckGo's onion endpoint
   and Haystak. Separate method because the transport is a requirement, not
   a preference.
5. **Third-party API providers** — official paid/free search APIs
   (**Serper.dev**, **SerpApi**, **Brave Search API**), configured under
   `engines:` in `atdork.yml`. Deterministic results, higher reliability, but
   they consume your API credits.

All kinds are selected the same way — with `--backend`, `search.backend`, or
a `profiles:` chain — and feed the identical downstream pipeline
(validation, filtering, dedupe, cache, resume, output formats). The
`-m/--method` flag chooses the scraping implementation; API providers keep
working with either method.

---

## Built-in engines (scraping)

| Backend | Notes |
|---------|-------|
| `auto` | Default: ddgs picks its best source per query. |
| `google` | Google via ddgs. |
| `bing` | Bing via ddgs. |
| `duckduckgo` | DuckDuckGo (first entry of the default fallback chain). |
| `brave` | Brave **scraping** backend — unless overridden by `engines.brave` (API). |
| `mojeek` | Mojeek — light scraping footprint. |
| `startpage` | Startpage. |
| `wikipedia` | Wikipedia (last default fallback). |
| `yandex`, `yahoo` | Available via ddgs. |

The **default fallback chain** (when `search.fallback` is not configured) is:

```
duckduckgo → bing → brave → mojeek → startpage → wikipedia
```

With `-m Atgne`, the native default chain is
`duckduckgo → mojeek → startpage` (ddgs-only names in a custom
`search.fallback` are skipped).

```bash
atdork -q "inurl:admin"                    # auto
atdork -q "inurl:admin" --backend google   # force one scraping backend
atdork -q "test" --no-fallback-backends    # single backend only, no chain
```

No API key, no account, no config required.

---

## Atgne native engines (`-m Atgne`)

Atgne is AtDork's own scrape layer. It parses the engines directly instead of
calling `ddgs`:

| Backend | Endpoint | Notes |
|---------|----------|-------|
| `duckduckgo` | `html.duckduckgo.com/html/` | POST, no JavaScript required. |
| `mojeek` | `www.mojeek.com/search` | Independent index, GET. |
| `startpage` | `www.startpage.com/sp/search` | Google-backed, one-time `sc` token. |

```bash
atdork -q "inurl:admin" -m Atgne                    # fan-out over all three
atdork -q "inurl:admin" -m Atgne --backend mojeek   # one native engine
atdork -q "inurl:admin" -m Atgne --backend duckduckgo,startpage
atdork -q "inurl:admin" -m ddgs --backend bing      # ddgs-only engine
```

Validation happens before any request is made. Atgne rejects engines it does
not implement instead of silently returning no results:

```text
Error: backend 'bing' is not supported by -m Atgne
(supported: duckduckgo, mojeek, startpage).
Try -m ddgs — 'bing' is delegated to ddgs.
```

`search.fallback` is shared with `-m ddgs`, so it may legitimately name
engines Atgne does not implement. Those are skipped rather than failing the
run — but never silently: the first time it happens you get

```text
[warnings] Atgne: 'bing' ignored in the fallback chain — not supported by
-m Atgne. Run them with -m ddgs, or drop them from search.fallback.
```

API providers configured under `engines:` (serper/serpapi/brave) stay in the
chain; only ddgs-only scraping names are dropped. With no `search.fallback`
configured nothing is dropped, so there is nothing to warn about.

`-m Atgne` is case-insensitive, and `auto` fans out over all three native
engines concurrently, merging duplicate URLs by engine agreement. Anti-bot
challenge pages are reported as `blocked` (and the normal fallback chain is
used) rather than treated as an empty result.

### Automatic paging

Atgne keeps requesting the next page until `--max-results` is met, an empty
page appears, or the endpoint stops producing new URLs:

- hard ceiling of **10 pages per engine**, **0.3 s** apart (`MAX_PAGES` /
  `PAGE_DELAY_SECONDS` in `core/atgne/search.py`);
- duplicate URLs across pages are dropped, so an engine that ignores the page
  parameter terminates after page 2 instead of burning the whole budget;
- a failure on **page 1** fails the query as usual, but a failure on a later
  page **keeps the results already collected** — a CAPTCHA on page 3 does not
  throw away two good pages;
- an engine whose capability flag says `pagination: False` is requested once.

### Parameter support matrix (`-m Atgne`)

The three endpoints do **not** implement the same filters:

| Parameter | `duckduckgo` | `mojeek` | `startpage` |
|-----------|--------------|----------|-------------|
| `region` (`us-en`) | ✅ `l=` | ✅ `arc`/`lb` cookies | ✅ `qsr=` |
| `safesearch` | ⚪ ignored | ✅ `safe=1` | ✅ `qadf=` |
| `timelimit` (`d`/`w`/`m`/`y`) | ✅ `df=` | ⚪ ignored | ✅ `with_date=` |
| pagination (`page`) | ✅ `s=` | ✅ `s=` | ✅ `page=` |

When you ask for an option the engine cannot apply, AtDork still sends the
value (harmless) but prints a `[warnings]` notice instead of pretending the
filter worked:

```text
[warnings] Atgne/mojeek: timelimit='d' is not supported by this engine and
was ignored — results are not filtered by it. Pick a backend that supports
it, or use -m ddgs.
```

Options left at their default never warn: `--safesearch moderate` on
DuckDuckGo is quiet, `--safesearch on` is not. The matrix is declared as one
flag per engine in `BaseEngine.supports_*` (`core/atgne/base.py`), so adding
an engine means declaring its capabilities there — and the dork operators
(`site:`, `filetype:`, `inurl:`, `intitle:`) are covered by tests that assert
they reach each endpoint byte-for-byte.

> **Dependencies:** `primp` and `lxml` are now direct dependencies. Atgne still
> scrapes the upstream engines — it is not a self-hosted index. Expect the same
> IP-based blocking as any scraper; use `--proxy` or a residential egress when
> an engine serves a CAPTCHA.

### Engine health

The unit tests and golden fixtures prove the *parsers* work; they cannot tell
you whether an endpoint is usable **from this network, right now**. That is
what `atdork engines status` is for:

```bash
atdork engines status                    # probe all three, save the report
atdork engines status -e mojeek --timeout 5
atdork engines status --proxy socks5://127.0.0.1:9050
atdork engines status --offline          # replay the last report, no request
atdork engines status --json | jq '.records[] | {engine, status}'
atdork engines capabilities              # the offline parameter matrix
```

One short query per engine (`--query`, default `test`), sent concurrently —
**no paging, no retries, no fallback chain**, so a probe never looks like a
scrape and health data never leaks into the search path. Each record carries:

| Field | Meaning |
| :--- | :--- |
| `status` | `ok`, `empty`, `blocked`, `rate_limit`, `network`, `parse`, `http_error`, `error`, `unsupported`. |
| `latency_ms` | Wall time for the whole probe, including Startpage's token fetch. |
| `http_status` | The HTTP status that decided the outcome — `202` for DuckDuckGo's challenge, `200` when a challenge marker was found in a normal page. |
| `results` | How many results the parser extracted. |
| `error` | The failure message (secrets redacted), or `null`. |

The exit code is the contract for automation: **`0`** when every probed engine
is usable, **`1`** when any is `blocked` / `rate_limit` / `network` / `parse` /
`http_error` / `error`. `empty` is reported but does not fail the run, so a
cron health check does not flap on an odd query.

Reports are written to `<env>/state/engines/engines.json` (or
`~/.atdork/state/engines/engines.json` without an environment) together with
the capability matrix, which is what `--offline` replays. `--no-save` skips
the write; `--json` keeps stdout machine-readable (no progress lines).

A typical run from a data-centre IP — exactly the signal you want before
blaming a dork:

```text
┌────────────┬─────────┬─────────┬──────┬─────────┬──────────────────────────┐
│ Engine     │ Status  │ Latency │ HTTP │ Results │ Detail                   │
├────────────┼─────────┼─────────┼──────┼─────────┼──────────────────────────┤
│ duckduckgo │ blocked │  317 ms │  202 │       0 │ Atgne: HTTP 202          │
│ mojeek     │ blocked │  769 ms │  200 │       0 │ Atgne/mojeek: anti-bot   │
│ startpage  │ blocked │ 1098 ms │  200 │       0 │ Atgne/startpage: …       │
└────────────┴─────────┴─────────┴──────┴─────────┴──────────────────────────┘
3 engine(s) unusable right now. Retry later, use --proxy, or run -m ddgs.
```

---

## SearXNG backend (`-m searxng`)

`-m Atgne` scrapes DuckDuckGo, Mojeek and Startpage **directly**, so every
query faces the anti-bot machinery those sites run against data-centre IPs.
A SearXNG instance moves that scraping onto a host you control and answers
with a stable JSON document — AtDork talks to your endpoint, and the engines
behind it keep rotating the way SearXNG's maintainers intend.

> This is **not** a self-hosted index. SearXNG still delegates to
> Google/Bing/… upstream; AtDork simply stops talking to them itself.

### Quick start

```bash
docker run -d -p 8888:8080 -v searxng:/etc/searxng searxng/searxng

# JSON API must be enabled — AtDork asks for `format=json`:
#   in searxng/settings.yml →  formats: [html, json]
atdork -m searxng --searxng-url http://localhost:8888 -q "site:example.com"
```

The URL comes from the first source that has one:

| Order | Source |
| :--- | :--- |
| 1 | `--searxng-url URL` (this run only) |
| 2 | `searxng.url` in `atdork.yml` |
| 3 | `ATDORK_SEARXNG_URL` or `SEARXNG_URL` |

An unset URL fails **before any request is sent**:

```text
Error: SearXNG: no instance URL configured — set `searxng.url` in atdork.yml,
export SEARXNG_URL, or pass --searxng-url http://localhost:8888 (docker run -d
-p 8888:8080 searxng/searxng).
```

### `--backend` means something different here

Under `-m searxng`, `--backend` selects the instance's **upstream** engines
(the `engines=` query parameter), not AtDork's own backends:

```bash
atdork -m searxng --backend google,bing -q "..."   # ask for those two
atdork -m searxng -q "..."                         # auto: instance defaults
```

So `--backend bing` **works** under `-m searxng` even though it fails fast
under `-m Atgne` — the same string, two different meanings. AtDork cannot
validate engine names offline, because only your instance knows which
engines it runs; an unknown name simply yields no results.

### Parameter mapping

| AtDork flag | SearXNG parameter | Notes |
| :--- | :--- | :--- |
| `--region us-en` | `language` | Language subtag only (`us-en` → `en`) — SearXNG has no country filter. Set `searxng.language: all` to stop sending it. |
| `--safesearch off/moderate/on` | `safesearch` `0/1/2` | |
| `--timelimit d/w/m/y` | `time_range` `day/week/month/year` | |
| `--max-results N` | `pageno` pages | Walks pages until met, an empty page appears, or a page repeats itself (same rules as Atgne: 10 pages, 0.3 s apart). |
| `--backend` | `engines` | Only sent when set explicitly. |
| `--timeout` | — | Per-request timeout on AtDork's side. |

Everything the caller asked for is sent **including defaults**: a
self-hosted instance carries its own `safesearch` and language, so honouring
AtDork's declared values is the point rather than letting the instance guess.

### Fallback

The instance is the primary target. Because SearXNG fans out upstream
itself, there is no client-side list of scraping engines to try — but API
providers named in `search.fallback` (serper/serpapi/brave) **are** appended
and still run when the instance is down. ddgs-only names cannot run here and
are reported once through the `[warnings]` channel:

```text
[warnings] SearXNG: 'bing' ignored in the fallback chain — SearXNG delegates
to its own upstream engines. Use -m ddgs to run them directly, or drop them
from search.fallback.
```

### Degraded instances

A response that reaches AtDork but forwards to nothing is **not** reported
as "no results":

```text
[warnings] SearXNG: upstream engine(s) unresponsive: brave, google The
instance answered but those engines did not — check the instance's own log,
or retry later.
```

and if every upstream is dead with zero results, the query fails outright
instead of returning an empty success. `atdork engines status` shows the
same thing as a row:

| Status | Meaning |
| :--- | :--- |
| `ok` | Answered and returned results. |
| `empty` | Reachable and parseable, but no results. |
| `unconfigured` | No instance URL — asked for, not available. |
| `blocked` | HTTP 401/403 (auth or reverse-proxy refusal). |
| `network` / `rate_limit` / `parse` / `error` | Same meanings as the Atgne rows. |

```bash
atdork engines status                       # probes the instance when one is configured
atdork engines status -e searxng            # probe only the instance (exit 1 if unconfigured)
atdork engines capabilities                 # includes the searxng row
```

---

## Dark-web engines (`-m atgne-dark`)

The other side of the same coin: `-m Atgne` scrapes the clearnet, `-m
atgne-dark` queries the **.onion indexes** through Tor. It is a separate
family rather than five more `-m Atgne` backends, because the transport is a
hard requirement there — four of the five engines are onion services, so a
query without a Tor SOCKS proxy is a configuration error, not a slow request.

```bash
# Tor must be listening on 127.0.0.1:9050 (or say where it is — see below)
atdork -m atgne-dark -q "privacy"                  # auto: ahmia, torch, excavator
atdork -m atgne-dark --backend torch -q "privacy"  # one engine
atdork -m atgne-dark --backend ahmia,excavator -q "privacy"
```

### The engines

| `--backend` token | Aliases | Tor | Endpoint | Notes |
| :--- | :--- | :--- | :--- | :--- |
| `ahmia` | — | no (clearnet index) | `ahmia.fi/search/` | Reads its hidden anti-bot field first; every href is a `/search/redirect` wrapper that AtDork unwraps to the real onion URL. Filters its own blacklist. |
| `torch` | — | yes | `…torchdeedp…onion/search` | Parameter is `query`, not `q` (`/search?q=` answers 404). No pagination. |
| `excavator` | — | yes | `…excavator…onion/search` | Paginates (`&page=N`); sponsored rows (`listing-item--ad`) are dropped, and the real URL comes from the listing's URL block rather than its `/go.php?id=` tracker. |
| `duckduckgo-onion` | `ddgonion`, `ddg-onion`, `duckduckgo onion` | yes | `…duckduckgogg…onion/html/` | **DuckDuckGo's clearnet index served over Tor** — it buys an anonymous *query*, not .onion coverage. `kl` (region) and `df` (date) work; safe search does not. |
| `haystack` | `haystak` | yes | `…haystak…onion/` | Implemented, currently answering Tor error 4 ("host unreachable"). See [Troubleshooting](troubleshooting.md#19-haystackhaystak-does-not-answer). |

`--backend` accepts a comma list, a `profiles:` name, or `auto`. Names are
case-insensitive and spaces count as `-`, so `--backend "duckduckgo onion"`
and `--backend DDG-Onion` are the same engine.

### Which engines `auto` runs

`auto` fans out over **ahmia, torch and excavator** — the three confirmed
reachable, merged by how many of them returned each URL (the same agreement
ranking `-m Atgne` uses). The other two are opt-in:

* `duckduckgo-onion` serves the clearnet index, so it adds no dark-web
  coverage — it is there for query anonymity;
* `haystack` does not answer, so including it in `auto` would put a timeout
  on every query.

Set your own default with `dark.engines` in `atdork.yml`:

```yaml
dark:
  engines: ahmia,torch      # what `auto` means for you
```

### Tor: where the proxy comes from

Resolution order, decided **before** the first request:

| Order | Source |
| :--- | :--- |
| 1 | `--proxy socks5h://…` (a comma list keeps its SOCKS entry) |
| 2 | `dark.proxy` in `atdork.yml` |
| 3 | `ATDORK_TOR_PROXY` |
| 4 | Tor's default `socks5h://127.0.0.1:9050`, if that port is listening |

An HTTP proxy cannot open `.onion` links. If one is configured and a local
Tor *is* listening, AtDork uses Tor for the query and says so at `--verbose`;
if nothing can reach the onion network, it fails before sending anything:

```text
Error: Atgne/dark: no Tor SOCKS proxy available — start Tor so 127.0.0.1:9050
is listening, pass --tor, set `dark.proxy` in atdork.yml, or export
ATDORK_TOR_PROXY=socks5h://127.0.0.1:9050.
```

`--tor` is the short way to ask for it (it is added to the proxy pool by
`core/proxy_manager.py`, so the rest of AtDork rotates through it too).

An **ahmia-only** query needs no Tor at all: the index is served from the
clearnet, and the failure above is not raised for it.

### Parameter support

None of these indexes offer safe search or a date filter — the capability
matrix says so and AtDork warns instead of pretending the flag was applied:

```bash
atdork engines capabilities
```

| Engine | region | safesearch | timelimit | pagination |
| :--- | :---: | :---: | :---: | :---: |
| ahmia | no | no | no | no |
| torch | no | no | no | no |
| excavator | no | no | no | yes |
| duckduckgo-onion | yes | no | yes | no |
| haystack | no | no | no | no |

`--region`/`--timelimit` still travel with the request (harmless when
ignored); `--safesearch on` produces:

```text
[warnings] Atgne/dark/torch: safesearch='on' is not supported by this engine
and was ignored — results are not filtered by it. This dark-web engine cannot
apply the filter — use -m ddgs or -m Atgne if you need it.
```

### Health

```bash
atdork engines status -e torch -e ahmia --timeout 40
atdork engines capabilities        # dark rows are included
```

Dark engines are probed **only when named**: a health check must not depend
on Tor being up. Their rows use the same statuses as the rest, plus one
meaning-specific case — `unconfigured` here means *Tor is missing*, not that
the engine is broken.

| Status | Meaning |
| :--- | :--- |
| `ok` | Answered and returned results. |
| `unconfigured` | No Tor SOCKS proxy reachable (or an unusable `dark.proxy`). |
| `network` | The onion host did not answer (down, or Tor error 4). |
| `blocked` | An anti-bot page (DuckDuckGo serves HTTP 202 with a challenge). |

### Content

These indexes are unfiltered by design: a query as innocent as `forum` will
return adult and illegal material, and AtDork will print it. Use
`--no-snippet` to keep titles and URLs only, keep `max_results` small while
exploring, and remember that Ahmia — unlike Excavator — applies a blacklist
of its own. Nothing in AtDork moderates, downloads or follows what a result
points at; it only reports the link.

---

## API providers

Add them under `engines:` in `atdork.yml` (see
[Configuration](configuration.md#engines)):

```yaml
version: 2
engines:
  serper:
    type: api
    api_key: ${SERPER_API_KEY}
    qps: 1
  serpapi:
    type: api
    api_key: ${SERPAPI_KEY}
    qps: 1
  brave:
    type: api
    api_key: ${BRAVE_API_KEY}
    qps: 1
```

```bash
export SERPER_API_KEY=...     # or SERPAPI_KEY / BRAVE_API_KEY
atdork -q "site:github.com password" --backend serper
```

### Supported providers at a glance

| Engine | Endpoint | Key env var | Free tier* | Per-request cap | `qps` default |
|--------|----------|-------------|------------|-----------------|---------------|
| `serper` | `POST google.serper.dev/search` | `SERPER_API_KEY` | one-time credits (≈2,500) | 100 | 1.0 |
| `serpapi` | `GET serpapi.com/search` | `SERPAPI_KEY` | 100 searches/month | 100 | 1.0 |
| `brave` | `GET api.search.brave.com/res/v1/web/search` | `BRAVE_API_KEY` | 2,000 queries/month | **20** | 1.0 |

\* Free-tier figures are what the providers published last we checked —
always confirm on their pricing pages. `qps` is AtDork's **local** limiter
(minimum interval between your own requests); raise or lower it to match
your plan (`qps: 0` disables it).

### Parameter support matrix

How AtDork's common search parameters map per provider:

| Parameter | serper | serpapi | brave |
|-----------|--------|---------|-------|
| query + `max_results` | ✅ `q`, `num` | ✅ `q`, `num` | ✅ `q`, `count` (max 20) |
| `region` (`us-en`) | ✅ `gl`/`hl` | ✅ `gl`/`hl` | ✅ `country`/`search_lang` |
| `safesearch` | ⚪ ignored | ⚪ ignored (engine-dependent) | ✅ `safesearch` off/moderate/strict |
| `timelimit` (d/w/m/y) | ⚪ ignored | ✅ `tbs=qdr:d…` | ✅ `freshness=pd/pw/pm/py` |
| proxy + custom UA | ✅ applied per request | ✅ | ✅ |

Provider-specific options can be passed through `engines.<name>` and land in
the request (e.g. `engine: google-news` for serpapi, `location: Paris, France`
for serper, `offset: 20` for brave):

```yaml
engines:
  serpapi:
    type: api
    api_key: ${SERPAPI_KEY}
    engine: google
    tbs: ""            # extra query params via options
```

### Result normalisation

Every provider response is normalised to AtDork's internal shape —
`{title, href, body}` — so filters, dedupe, cache, resume and all output
formats behave identically to scraping results.

---

## Backend resolution & override rules

For every backend name AtDork tries, resolution order is:

1. **Registry** — is the name configured under `engines:`?
   → use the API provider. A configured name **overrides** a built-in backend
   with the same name (`engines.brave` → Brave Search API instead of
   ddgs scraping).
2. Otherwise → the scraping path selected by `-m`:
   `ddgs` (default) for all ddgs engines, or `Atgne` for DuckDuckGo, Mojeek
   and Startpage.

```bash
# API directly
atdork -q "inurl:test" --backend serper

# explicit chain: scraping first, API last
atdork -q "inurl:test" --backend google,serper

# profile from atdork.yml
atdork -q "inurl:test" --backend resilient
```

### The fallback chain

```yaml
search:
  backend: auto
  fallback: [google, serper, brave]   # or "google,serper,brave"
```

Behaviour:

| Situation | Queue |
|-----------|-------|
| `backend: auto` + chain configured | `auto` first, then the chain |
| single backend + chain | that backend, then the chain |
| comma list (`google,serper`) | used as-is |
| profile name | profile list as-is (even with `--no-fallback-backends`) |
| no chain configured | built-in ddgs chain, or the three Atgne engines under `-m Atgne` |

What happens on **provider errors**:

| Error kind | Detected from | Behaviour |
|------------|---------------|-----------|
| `quota` (credits exhausted) | HTTP 402/403, body keywords, serpapi `error` field | provider skipped, **next backend immediately**, no retry |
| `rate_limit` (429) | HTTP 429 | same as quota (treated as rate limit) |
| `auth` (bad key) | HTTP 401/403 | skipped, clear log line |
| `config` (key not set) | empty `api_key` | skipped; raised at the end if nothing was found |
| `network` / `parse` / `api` | timeouts, bad JSON, other 4xx/5xx | retried on the same backend with backoff, then next |

> **Credit caution:** a provider in the chain is queried for *every* query
> that reaches it — including queries that legitimately have **zero results**
> (an empty scraper result advances to the next backend). If API credits are
> precious, either keep API engines **out** of `fallback` and invoke them
> explicitly with `--backend serper`, or make them the **first** entry so
> you pay only one API call per query instead of chain-tail calls after every
> empty scrape.

---

## Configuration reference for `engines.<name>`

| Key | Default | Description |
|-----|---------|-------------|
| `type` | `api` | Only `api` is supported (validated at load). |
| `provider` | *(name)* | Implementation when the key differs from the class name (e.g. two serper accounts: `myserper: {provider: serper, ...}`). |
| `api_key` | — | `${ENV}` interpolation strongly recommended; unset `${ENV}` fails at load, empty value fails at query time with a clear error. |
| `qps` | `1.0` | Local rate limit (requests/second, `0` = unlimited). Shared across worker threads. |
| `timeout` | `10` | HTTP timeout in seconds. |
| *(extra)* | — | Passed to the provider as a request option (`engine`, `gl`, `hl`, `location`, `country`, `search_lang`, `offset`, ...). |

---

## Troubleshooting

| Symptom | Cause / fix |
|---------|-------------|
| `Config error: ... engines.serper.api_key: environment 'SERPER_API_KEY' is not set` | Export the variable, use `${SERPER_API_KEY:-}`, or remove the engine. |
| `engines.serper.api_key is not set — export SERPER_API_KEY...` at query time | Engine configured with an empty/literal-empty key; set the key. |
| `API quota exceeded (rate limit): ...` in logs | Out of credits — AtDork moves to the next backend automatically. Check your provider dashboard. |
| `Rate limited: ...` | Provider throttling — lower `qps`, or let the chain continue. |
| `Authentication failed: ...` | Key invalid/rotated — regenerate and update the env var. |
| `unknown provider 'x' (supported: brave, serpapi, serper)` | `provider:` / engine name typo in `engines:`. |
| Brave results stop at 20 | Free-tier per-request cap (`count ≤ 20`); paginate via `offset` option or use another provider for larger `max_results`. |
| `Atgne/dark: no Tor SOCKS proxy available` | Nothing can reach the onion network — see [Troubleshooting](troubleshooting.md#18-atgnedark-no-tor-socks-proxy-available). |
| `Atgne/dark/haystack: host unreachable` | Haystak is not answering over Tor — see [Troubleshooting](troubleshooting.md#19-haystackhaystak-does-not-answer). |
| `Atgne/dark/duckduckgo-onion: blocked` (HTTP 202) | DuckDuckGo's anti-bot challenge — see [Troubleshooting](troubleshooting.md#20-duckduckgo-onion-answers-http-202). |
| `backend 'bing' is not supported by -m atgne-dark` | The dark family implements five indexes only; supported list is printed with the error. |

**Keys never appear in logs**: requests/responses are passed through the
redactor (`api_key=***`, `***last4`, masked URL credentials), so it is safe to
run with `--debug` when diagnosing provider issues.
