# Architecture & Refactor Plan

This page records the current shape of AtDork and a **safe, incremental** path
toward a more modular codebase. It is intentionally a map, not a rewrite
proposal: every step below can be shipped independently with the existing test
suite as a guardrail.

## Current snapshot

| Area | Size / hotspot |
|---|---|
| Python source | ~15.2k LOC across 72 files (excluding build output) |
| CLI entrypoint | `atdork.py` — 2,924 lines |
| Largest function | `atdork.cli_mode()` — 581 lines |
| Other hotspots | `core/batch_runner.py` (609), `core/scanner.py` (542), `core/package_manager.py` (978), `core/workflow.py` (859) |
| Nested executor | `core/batch_runner.build_query_executor()` — 349 lines with `execute()` (273 lines) nested inside |
| Broad handlers | ~121 `except Exception` / bare-except handlers |

The newest subsystem, `core/atgne/`, is already split into `base.py`,
`engines.py`, `search.py`, and `__init__.py`. It is the model to follow for
the older search code.

## What is actually tangled

### 1. `atdork.py` is both entrypoint and application

`cli_mode()` currently owns:

- validation and early exits;
- database dork extraction / listing / preview;
- template listing and preview;
- history, export, and resume;
- query collection from every source;
- proxy manager and IP Guard setup;
- cache setup;
- scanner/batch dispatch;
- result filtering, saving, and display;
- post-run IP Guard verification;
- cleanup.

`build_parser()` is another 274-line function in the same file. This is why the
entrypoint is the main source of accidental coupling: almost every feature
must edit it.

### 2. `core/scanner.py` mixes five layers

`search_dork()` (336 lines) combines:

1. the error hierarchy;
2. backend queue/profile resolution;
3. provider selection;
4. proxy/retry/backoff execution;
5. result normalization and final error translation.

The ddgs and Atgne branches also make the function grow every time a backend is
added.

### 3. `build_query_executor()` hides a state machine in closures

`core/batch_runner.py` builds one closure per query, then nests `execute()`,
`_fetch_results()`, `_do_search()`, `_on_retry()`, `_on_giveup()`, and
`_record_backend_failure()`. The logic is correct but hard to test in isolation
because state is captured rather than passed explicitly.

### 4. Dicts are used as implicit interfaces

Search options, case modules, cache parameters, workflow steps, and result
objects are passed as plain dictionaries. Typos fail late, and refactors cannot
rely on the type checker.

### 5. Warnings were scattered

`lib/warnings.py` now provides one shape:

```text
[warnings] <message> <optional hint>
```

Use `emit_warning()` for one-off notices and `warn_proxy_safety()` for the
"proxies without `--ip-guard`" advisory. New cross-cutting safety messages
should go through this module instead of adding another `console.print(...)`.

## Target structure

The goal is not a big-bang package rename. The goal is a thin entrypoint and
small modules with explicit inputs:

```text
atdork.py                    # main() -> cli.dispatch()
core/
  cli/
    parser.py                # build_cli_parser()
    dispatch.py              # command selection
    options.py               # SearchRequest, OutputOptions, ...
    commands/
      search.py              # former cli_mode search path
      database.py            # extract/list/preview/history/export/resume
      package.py
      workflow.py
      watch.py
      plugins.py
      env.py
  search/
    errors.py                # SearchError hierarchy
    models.py                # SearchRequest, SearchResult
    queue.py                 # profiles / fallback chain
    executor.py              # QueryExecutor + retry policies
    backends.py              # ddgs / API provider adapters
  config/                    # schema + loader
  atgne/                     # keep as-is for now
```

`core/scanner.py` and `atdork.py` can keep **compatibility shims** during the
migration, so external imports and tests do not break.

## Migration order

Do these one at a time, with no behavior changes per step:

1. **Characterization tests first.** Add tests around `cli_mode()` early exits
   and the single-query path before moving code.
2. **Extract the parser.** Move `build_parser()` to `core/cli/parser.py`; leave
   `atdork.build_parser = build_cli_parser`.
3. **Extract early-exit commands.** Database dork, template preview, history,
   export, and list commands are self-contained and safe to move first.
4. **Introduce `SearchRequest`.** Replace the growing `scanner_kwargs` dict with
   a dataclass, then pass it to the search command.
5. **Split `core/scanner.py`.** Move errors to `search/errors.py`, queue logic
   to `search/queue.py`, and keep `core.scanner` re-exporting the public names.
6. **Replace the executor closure.** Make `QueryExecutor` a class with small
   policy objects (`CachePolicy`, `RetryPolicy`, `CircuitPolicy`). This is the
   highest-risk step; do it behind the existing `build_query_executor()`
   wrapper.
7. **Type the configuration.** Convert validated config sections to dataclasses
   only after the CLI and scanner have stable interfaces.
8. **Reduce broad catches.** Keep them only in the resilience layer where a
   failure must not stop a batch; elsewhere catch the expected exceptions and
   log the unexpected ones with context.

## Guardrails

- Keep `search_dork()` and `build_query_executor()` signatures stable until all
  callers are migrated.
- Do not move `core/atgne/` while its engine work is still active.
- Prefer one extracted module per change; keep the diff reviewable.
- Run the targeted tests plus `pytest tests -q --import-mode=importlib` after
  each step.
- Keep the flake8 gate (`E9,F63,F7,F82`), bandit, and
  `mkdocs build --strict` green.
- Treat `AtDork/`, `build/`, `site/`, and caches as local artifacts; never
  commit them.

## Success metrics

| Metric | Current | Target |
|---|---|---|
| `atdork.py` | 2,924 lines | under 500 |
| Largest function | 581 lines | under 100 |
| Search modules with mixed concerns | 2 | 0 |
| New warnings bypassing `lib/warnings.py` | ad hoc | 0 |
| Public compatibility shims | n/a | kept until callers migrate |

The practical first win is steps 1–3: they remove most of the "every feature
touches `atdork.py`" pressure without changing search behavior.
