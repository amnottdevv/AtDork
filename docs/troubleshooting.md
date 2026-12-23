# Operational Troubleshooting Manual

Resolution protocols for common failure vectors encountered during large-scale network scanning sweeps.

---

## 1. Engine Backend Returning HTTP Code 429 (Rate-Limited)

* **Symptom:** Logs emit repetitive `429 Too Many Requests` notifications, and result vectors drop to zero.
* **Mitigation Actions:**
    * Increase your standard processing delay footprint: `--delay 4`.
    * Inject dynamic spacing algorithms into the engine loop: `--adaptive-delay`.
    * Deploy an expansive distribution pool of network targets: `--proxy-file proxies.txt`.
    * Shift target focus over to alternative data indexing platforms: `--backend startpage` or `--backend yandex`.

## 2. Proxies Falling Out of Pool Sync

* **Symptom:** Runtime outputs show extensive proxy failures, or execution hangs inside connection timeouts.
* **Mitigation Actions:**
    * Verify proxy routing string schema declaration definitions. Format must strictly align to: `scheme://user:pass@host:port`.
    * Ensure that you deploy SOCKS5h variants (`socks5h://`) when leveraging Tor networks to force DNS lookups down the remote proxy pipeline rather than parsing local leak nodes.

## 3. CSV Output Rendering Corrupt or Displaying Security Warnings

* **Symptom:** Spreadsheet processors (Microsoft Excel, LibreOffice Calc) display warning flags regarding executable expressions or broken formatting blocks upon opening exported maps.
* **Mitigation Actions:**
    * Update to the latest release: `pip install --upgrade atdork` (current: `1.4.3`).
    * Distribution builds since `1.3.8` incorporate a parsing pass (`lib/storage.py`) that strips or prefixes symbols (`+`, `=`, `-`, `@`) to block Formula Injection attacks.

## 4. "Atdork-DB repository not found"

* **Symptom:** `atdork search`, `atdork install`, or `--database-dork` exits with `Atdork-DB repository not found. Looked in: ...`
* **Cause:** The dork database is a separate checkout that hasn't been cloned (or discovered) yet.
* **Mitigation Actions:**
    * Clone it once: `git clone https://github.com/amnottdevv/Atdork-DB.git ~/Atdork-DB`
    * Or point AtDork at an existing checkout: `--db-repo /path/to/Atdork-DB` or `export ATDORK_DB_REPO=/path/to/Atdork-DB`.
    * Docker users: the image bundles the database at `/opt/atdork-db` — this error should never occur; if it does, you overrode `ATDORK_DB_REPO` with a bad path.

## 5. "No package matches '<ref>'" or Ambiguous Shorthand

* **Symptom:** `install`/`uninstall` fails with `No package matches ...` (optionally with a `Did you mean:` line), or `Ambiguous shorthand`.
* **Mitigation Actions:**
    * Find the exact ref: `atdork search <keyword>` or browse the [web catalog](https://amnottdevv.github.io/Atdork-DB/).
    * Use the canonical form `@folder/file.txt` when a shorthand prefix matches several folders.
    * Stale refs after manual DB edits? Rebuild the manifest inside the checkout: `atdork index --build`.

## 6. Stale Dork Data

* **Symptom:** New folders or files (e.g. fresh GHDB sync) don't show up in `atdork search` / `atdork index`.
* **Mitigation Actions:**
    * Refresh the checkout: `atdork update` (a `git pull --ff-only` on Atdork-DB).
    * Verify you're reading the checkout you think: the discovery order is `--db-repo` → `ATDORK_DB_REPO` → config `db_repo` → `~/Atdork-DB` → sibling → `./Atdork-DB`.

## 7. Docker: Installed Packages Don't Persist

* **Symptom:** `atdork install ...` succeeds, but the next `docker run` shows an empty `atdork installed`.
* **Cause:** The container filesystem is ephemeral — each `docker run` starts fresh.
* **Mitigation Actions:**
    * Mount a volume over the store: `-v atdork-store:/home/atdork/.atdork`.
    * Or skip the store entirely and run refs straight from the bundled database: `--database-dork @cve` (works without `install`).

See [Docker](docker.md) for volumes, bind mounts, and compose examples.

## 8. Environment: "… is not an AtDork environment" or "outside the environment"

* **Symptom:** `--env`/`ATDORK_ENV` fails with `missing .atdork-env`, or a path is rejected with `resolves to '…' which is outside the environment`.
* **Mitigation Actions:**
    * Create the workspace first: `atdork env create <path>` — an environment is a plain folder with a marker, not any directory.
    * While an environment is active all writes must stay inside its root; relative paths already resolve **against the root** (`results/x.json` → `<root>/results/x.json`), so prefer those.
    * Output still appearing in `./results/`? No environment is actually active — verify with `atdork env which`.
    * Full guide: [Environment](features/environment.md).

## 9. Workflow: "'<name>' not found" or Validation Errors

* **Symptom:** `atdork workflow run <name>` / `--run-workflow` exits with `Workflow '…' not found`, or `workflow validate` prints schema errors.
* **Cause:** The definition isn't in the merged sources (config `workflows:` + discovered files), or it violates the schema.
* **Mitigation Actions:**
    * List what AtDork actually sees: `atdork workflow list` (each entry shows its source — config or file path).
    * Discovery looks for `workflow.yaml` / `workflows.yaml` (etc.) in the **active environment root** and the **current directory** only — not in parent folders. `atdork env which` tells you which root is active.
    * Fix schema errors with `atdork workflow validate` — errors are prefixed with the exact path (`workflows.<name>.steps[2]: …`) and exit non-zero (CI-friendly).
    * `{target}` errors mean a query uses the token but neither the workflow nor `--target` provides one.
    * Full reference: [Workflows](features/workflows.md).

## 10. Workflow: Step "below_threshold" / "failed" / Resuming

* **Symptom:** A step reports `below_threshold`, or the run stops with `failed … (on_error: stop)` and remaining steps never ran.
* **Cause:** `below_threshold` simply means fewer **unique** results than `when_results_below` after the `retry_with` queries merged (often normal for small targets). `failed` means every query of that step errored out (backends exhausted).
* **Mitigation Actions:**
    * Preview the exact queries first: `--dry-run` (or `--workflow-dry-run`) — no searches, no credits.
    * Inspect the step's `retry_with` list — alternate, broader dorks are the intended fix for thin results.
    * After fixing the definition (or after a rate-limit cooldown), continue where the run stopped: `atdork workflow run <name> --resume` — completed steps are skipped under the same `run_id`.
    * Force a single step in isolation: `--step <name>`.
    * State lives in `<env>/state/workflows/<name>.json` (or `~/.atdork/state/workflows/` without an environment) — delete it for a truly fresh start.

## 11. Plugin: Flag "unrecognized arguments" or Plugin Won't Run

* **Symptom:** `atdork --dorkbuilder-... ` exits with `unrecognized arguments`, or a plugin listed by `plugins list` doesn't fire.
* **Cause:** The plugin isn't installed in the *active* package store (each environment has its own store), it's disabled in config, or its `PLUGIN` metadata is invalid.
* **Mitigation Actions:**
    * List what the current environment actually sees: `atdork plugins list` — `ready` means the flags are registered.
    * Install into the active store: `atdork install @plugins/<tool>` (use `atdork env which` to confirm which store is active).
    * Check you're using the mandatory format `--<plugin>-<option>` — a fully spelled flag with the wrong prefix is rejected at registration.
    * An `invalid` entry prints the exact contract error (bad `name`, wrong option prefix, missing `run()`); fix the `.py` and reinstall.
    * Config defaults alone (`plugins.options`) never launch a plugin — a real `--<plugin>` or `--<plugin>-*` argument is required.
    * Full reference: [Plugins](features/plugins.md).

## 12. Plugin: Installing From a URL, Git Repo or Custom Source Fails

* **Symptom:** `git is required to install from a repository URL …`, `contains N plugins; pick one with '#<subpath>'`, `checksum mismatch … refusing to install`, or `unknown plugin source '<name>'`.
* **Cause:** Missing git binary, an ambiguous repo layout, a registry whose files drifted from its `Index.idn`, or a source that isn't declared in the active config layer.
* **Mitigation Actions:**
    * Install git (`apt install git` / `brew install git`) — a single `.py` URL needs no git, repository installs do.
    * Point at one tool inside a multi-plugin repo: `atdork install https://github.com/user/repo#my-tool`.
    * A checksum mismatch means the registry index and its files disagree — re-run `atdork plugins publish @plugins/<tool> --repo . --write` in that registry, push it, then retry.
    * Check what the active layer sees with `atdork plugins sources`; `--env` uses the **environment's** config (`<env>/.config/config.yml`), not the working-directory file.
    * Share a registry safely by pinning it to a tag: `ref: v1.2.0` under `plugins.sources`, or `--git-ref v1.2.0` for a URL install.
    * Full reference: [Plugins](features/plugins.md).

## 13. Plugin: Execution Error or Output Rejected by Environment Guard

* **Symptom:** `Plugin error: …`, `Plugin '<name>' crashed: …`, or `output escapes the environment root`.
* **Cause:** The plugin raised an exception, returned a non-integer, or tried to write a path outside the active environment root.
* **Mitigation Actions:**
    * Run it directly for the full traceback: `atdork plugins run <name> --opt k=v`, or add `--debug`.
    * A `run()` must return an `int` exit code (`None` counts as 0) — a string/bool return is a contract violation.
    * The environment guard forces every write under the root — use `ctx.guard_write()` and a relative path (`results/report.html`), or run without `--env`.
    * Silence a misbehaving plugin without uninstalling: add it to `plugins.disabled` in config.

## 14. Watch: Nothing New, Wrong Findings, or No Notification

* **Symptom:** `watch run` always reports `0 new`, every result is reported as new on every run, or the webhook never fires.
* **Cause:** The first run is a baseline by design; a changed dork target re-keys results; and quiet cycles (nothing new) never notify.
* **Mitigation Actions:**
    * The very first `watch run <name>` records a **baseline** and reports nothing as new — that is expected. Run it twice to see the delta.
    * Every run without new findings stays quiet (no notification). Only the baseline and real findings notify.
    * Check what the watch holds: `atdork watch show <name>` lists the dorks, stored options, run counter and the last new URLs.
    * Verify the dorks resolve before spending time/credits: `atdork watch run <name> --dry-run`.
    * A different backend can return a different result set (so URLs may look "new"); pin the search options on `add` (`--max-results`, `--region`, `--backend`) so cycles are comparable.
    * Reset the history by deleting `<env>/state/watch/<name>.json` (or `watch remove` + `watch add`) — the next run becomes a fresh baseline.
    * Confirm the watch state file is the one you think it is: environments keep their own (`atdork --env <path> watch list`).
    * Full guide: [Watch Mode](features/watch.md).

## 15. Atgne: "backend 'bing' is not supported by -m Atgne"

* **Symptom:** `-m Atgne --backend bing` exits immediately with a hint to use `-m ddgs`.
* **Cause:** The native Atgne layer only implements DuckDuckGo, Mojeek and Startpage. ddgs-only engines (Google, Bing, Brave, Wikipedia, Yandex, Yahoo) are rejected instead of silently returning empty results.
* **Mitigation Actions:**
    * Use a native engine: `-m Atgne --backend duckduckgo`, `mojeek`, `startpage`, or `auto`.
    * Use the ddgs implementation for other engines: `-m ddgs --backend bing`.
      Delegation is left to ddgs: some ddgs releases mark Bing/Yandex as
      disabled and fall back to `auto`, so check ddgs's own warning if Bing
      results stay empty.
    * If Atgne returns `blocked: anti-bot challenge page`, the engine served a CAPTCHA/challenge — rotate `--proxy` or retry later. This is an IP reputation issue, not a parser failure.

## 16. SearXNG: "no instance URL configured"

* **Symptom:** `-m searxng` exits with code 2 before sending any request:

  ```
  Error: SearXNG: no instance URL configured — set `searxng.url` in atdork.yml,
  export SEARXNG_URL, or pass --searxng-url http://localhost:8888 (docker run -d
  -p 8888:8080 searxng/searxng).
  ```
* **Cause:** `-m searxng` targets one instance you run; nothing is assumed, so a missing URL fails fast instead of failing query-by-query.
* **Mitigation Actions:**
    * Start one: `docker run -d -p 8888:8080 -v searxng:/etc/searxng searxng/searxng`.
    * Enable the JSON API in `searxng/settings.yml` — `formats: [html, json]`. Without it AtDork gets HTML back and reports `formats: [json]` in the error.
    * Supply the URL with `--searxng-url`, `searxng.url` in `atdork.yml`, or `SEARXNG_URL` / `ATDORK_SEARXNG_URL`.
    * `atdork engines status -e searxng` reports `unconfigured` (exit 1) when there is no URL, and `ok`/`empty`/`blocked`/... once there is.

## 17. SearXNG answers, but every result is missing or empty

* **Symptom:** The instance is reachable (`engines status -e searxng` says `ok`) yet queries return nothing, or fail with `upstream engine(s) unresponsive: ...`.
* **Cause:** SearXNG delegates upstream — Google/Bing/... — and those may be blocked from the host running the instance, rate-limited, or disabled in `settings.yml`.
* **Mitigation Actions:**
    * Read the instance's own log; the warning names the engines that did not answer.
    * Pick engines that work from your IP: `atdork -m searxng --backend mojeek,brave -q "..."`.
    * A response where *every* upstream is dead with zero results fails on purpose — that is not "this query has no hits".

## 18. Atgne/dark: "no Tor SOCKS proxy available"

* **Symptom:** `-m atgne-dark` exits before sending anything:

  ```
  Error: Atgne/dark: no Tor SOCKS proxy available — start Tor so 127.0.0.1:9050
  is listening, pass --tor, set `dark.proxy` in atdork.yml, or export
  ATDORK_TOR_PROXY=socks5h://127.0.0.1:9050.
  ```
* **Cause:** Four of the five dark engines are `.onion` services. An HTTP
  proxy cannot resolve them, so AtDork refuses to pretend the query would work.
  Resolution order: `--proxy socks5h://…` → `dark.proxy` → `ATDORK_TOR_PROXY`
  → the default `socks5h://127.0.0.1:9050` when that port is listening.
* **Mitigation Actions:**
    * Start Tor and confirm the port: `ss -ltn | grep 9050`, then
      `systemctl start tor` (or start the daemon your distribution uses).
    * Or point at an existing SOCKS endpoint:
      `atdork -m atgne-dark --tor -q "..."`, `--proxy socks5h://127.0.0.1:9050`,
      `dark.proxy` in `atdork.yml`, or `ATDORK_TOR_PROXY=socks5h://127.0.0.1:9050`.
    * If you configured an **HTTP** proxy and a local Tor *is* listening, AtDork
      uses Tor for the query and says so at `--verbose` — `.onion` names are
      never resolved through the HTTP proxy.
    * `--backend ahmia` alone needs no Tor: Ahmia's index is served from the
      clearnet. Use it to check that the rest of your pipeline works.
    * `atdork engines status -e torch` reports `unconfigured` (not `network`)
      when no Tor is reachable — that is the transport missing, not the engine.

## 19. Haystack/Haystak does not answer

* **Symptom:** `Atgne/dark/haystack: host unreachable`, or
  `engines status -e haystack` → `network`, even though Tor itself works.
* **Cause:** The Haystak onion service is not accepting connections (Tor
  error 4: host unreachable). This is the endpoint's state, not AtDork's
  parser — the engine is implemented and its HTML is parsed by the same code
  as the others.
* **Mitigation Actions:**
    * Leave it out of the query: `auto` runs `ahmia,torch,excavator` for this
      reason. `haystack`/`haystak` is opt-in via `--backend`.
    * Check your own Tor path first with a known-good engine
      (`-m atgne-dark --backend ahmia,torch`) so you can tell "my Tor is
      broken" apart from "Haystak is down".
    * Retry later; onion services of this age come and go.

## 20. DuckDuckGo onion answers HTTP 202

* **Symptom:** `Atgne/dark/duckduckgo-onion: blocked` (or
  `engines status -e duckduckgo-onion` → `blocked`), often intermittently —
  one run works, the next does not.
* **Cause:** The DuckDuckGo onion endpoint serves its anti-bot challenge with
  HTTP 202 instead of the HTML results page. From data-centre egress it is
  the common answer; it is not a parse failure.
* **Mitigation Actions:**
    * Treat `blocked` as a normal status: the query is reported as blocked and
      the other dark engines still answer (`auto` includes this one only when
      you name it).
    * Retry later, or from a different exit — Tor circuits differ per run.
    * This engine carries DuckDuckGo's **clearnet** index over Tor: it buys
      query anonymity, not `.onion` coverage. For dark-web results use
      `ahmia`, `torch` and `excavator`.
    * `kl` (region) and `df` (date) are honoured; safe search is not — the
      capability matrix says so and AtDork warns instead of pretending.

## 21. Atgne/dark: "backend 'bing' is not supported"

* **Symptom:** `-m atgne-dark --backend bing` (or `google`, `mojeek`, …)
  exits with code 2 and prints the supported list.
* **Cause:** The dark family implements exactly five indexes. Names are
  validated before the first request so a typo cannot turn into an empty run.
* **Mitigation Actions:**
    * Use a dark token: `ahmia`, `torch`, `excavator`, `duckduckgo-onion`
      (aliases `ddgonion`, `ddg-onion`, `duckduckgo onion`), `haystack`
      (alias `haystak`), or `auto`.
    * For clearnet engines use `-m Atgne` / `-m ddgs`; for a self-hosted
      instance `-m searxng`. Names are case-insensitive and spaces count as
      `-`, so `--backend DDG-Onion` is valid.
