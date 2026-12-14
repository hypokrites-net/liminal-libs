BASE=08a9403749e96fd87326cb925499af6913f8982d

# T153 ? Light Rust terminal (T39 part 1)

The new 0BSD workspace uses edition 2024 and Rust 1.89. It exports the crate as
liminal_terminal and through its terminal alias. The default and reserved net
features are empty. No Python release or Xiu files changed.

The worktree index is outside the write sandbox. Git add failed with exit 128
and elevation requests returned "approval request failed". No commit or push.
The numbered diffs in patches/ are the fallback specified by AGENTS.md. Apply in
order to the base only, or use the files already in this worktree.

## Dependencies (D21)

Direct dependencies are log (MIT OR Apache-2.0), serde (MIT OR Apache-2.0),
serde_json (MIT OR Apache-2.0), windows-sys (MIT OR Apache-2.0, Windows only)
and libc (MIT OR Apache-2.0, Unix only). Cargo.lock includes their transitive
dependencies. Generated offline, then built with --locked.

## Behavior and scope

- stamp.rs matches the Xiu original byte for byte. Record serialization recomputes
  at from t and tz. The fixture is the seq 7 line from test_logbook_at.py,
  verified directly with records.make and records.dumps.
- Explicit registration uses HIDE_MIN 4. Automatic register_known uses Python's
  minimum 8 because the shared corpus explicitly leaves a seven-character value
  visible. All 42 text cases and 28 field names run from the repository corpus.
- The queue counts encoded bytes. A contended enqueue counts as a drop.
  drain numbers survivors and masks them. The console masks its copy before writing.
  Flush and drop release the batch immediately since there is no worker to wait for.
  The first logger installation lasts for the process.
- Browser builds have no native clock or pid. Use stamp::format with the page's
  clock. Native log workers, shipping, persistence and saved-variable backends
  remain for part 2. The injected reader supplies expanded saved values.
  LogAnalyst leaves the lease and summary types to the implementing host.

## Windows acceptance

| Command in rust/ | Exit | Result |
| --- | --- | --- |
| cargo fmt --all --check | 0 | Clean |
| cargo clippy --workspace --all-targets --locked -- -D warnings | 0 | Clean |
| cargo test --workspace --locked | 0 | 24 passed |
| cargo build -p liminal-terminal --target wasm32-unknown-unknown --locked | 0 | Built |
| cargo +1.89 check --workspace --locked | 0 | Passed on 1.89.0 |

From the root, `.venv\Scripts\python -m pytest tests -q -k "logbook or redact"`
exited 0 with 180 passed, 3 skipped and 4576 deselected. The worktree had no
venv. The local ignored venv uses Python 3.12, this checkout's src and existing
installed packages, with TMP and TEMP under rust/target for sandbox access.
Earlier setup attempts failed on unavailable Python, mismatched NumPy and temp
permissions. No Python sources changed.

## Undo checks

One isolated copy with the following mutations together gave cargo test exit
101, 16 failures. The original tree passed all tests.

| Mutation | Failing test |
| --- | --- |
| Zero microseconds | a_time_is_written_local_with_microseconds_and_its_offset |
| Omit at or raise exception cap | python_round_trip, caps_and_escapes |
| Remove indentation | safe_lines |
| Disable registered masks | shared_corpus, register_limits, redacts_before_delivery_and_warns_once |
| Bypass threshold | threshold_and_guard |
| Remove reserve or double byte allowance | reserve_and_priority, byte_limit |
| Skip guard flush | macro_tee_and_flush |
| Ignore named home | workspace_and_log_folder |
| Change pin, expiry boundary and unit scale | saved_and_pinned, raised_level_expires, units |

The analyst_contract test requires the trait and its method at compile time.
Removing the workspace or target support breaks the build checks. CI and
changelog edits were inspected directly. GitHub Actions was not run locally.

## Linux commands for Claude

```bash
cd rust
cargo fmt --all --check
cargo clippy --workspace --all-targets --locked -- -D warnings
cargo test --workspace --locked
rustup target add wasm32-unknown-unknown
cargo build -p liminal-terminal --target wasm32-unknown-unknown --locked
cargo +1.89 check --workspace --locked
cd ..
.venv/bin/python -m pytest tests -q -k "logbook or redact"
```

---

BASE=3f7928b7e6d23cc21e5f783940f1186fbe0c8025

# T140 Codebase

Group linked checkouts by common Git directory and independent clones by origin.
Prefer a shallow main checkout, breaking ties by path. Only that checkout contributes files.

Forks supplied as URLs or owner/name are cached for KEEP_S. The attached GitHub plugin
currently exposes a partial cached reading through _kept() (30 recent repositories).
Codebase never requests a refresh. An upstream remote flags origins outside that reading.

The clone total includes each independent Git checkout. Each row lists additional clones
and linked worktrees. Selecting any of their paths fetches once from the main checkout.

## Checks and handoff

- Bundled Python 3.12 with local development packages and this checkout first on PYTHONPATH.
- python -m pytest tests -k codebase -q passed 22 tests.
- Full suite once, 4733 passed, 20 skipped, 3 failed and one teardown error.
  My temporary process guard intercepted simulated subprocess audit events. With the
  guard at Windows process creation, all 44 tests in test_no_outside.py, test_traffic.py
  and test_codebase.py passed on rerun. No repository changes for the rerun.
- Node syntax and rendering checks passed with 89 repositories, 245 worktrees and 102 clones.
- Ruff was unavailable and installation approval failed.
- Shared Git index writes were denied and approval failed. The commits are on the same
  branch in build/private. Apply build/T140-handoff/*.patch once to the clean base.
  The dispatched checkout contains the edits uncommitted. Nothing was pushed.

## Earlier reports

BASE=b96d5e56bfecbec614c6a82ba07c1a305994bb3a

# T82b clean-stop review for liminal-libs 1.123.0

Paths below start at `src/liminal_libs/`. Tests without a filename are in `tests/test_clean_stop_contract.py`. All engine and process tests use stand-ins. No app or dependency changes. Git refused the shared index lock, so the commits and patches come from a private copy of `codex/T82b-clean-stop-fixes` at the requested base.

## cx2-libs-19-drain-restart-always

`machines/wsl.py:234` queues one asynchronous systemd stop transaction including activation sockets. The fake models a Docker restart if the script merely signals the main process. See `tests/test_wsl.py::test_drain_restart_always`.

## T82-N1

`nodes.py:396` schedules another TERM after a failed close while serving. Only the same failed attempt can trigger the retry. The supervisor never releases claims on a failed close. See `test_failed_close_retried_while_listening` and `tests/test_lifecycle.py::test_node_waits_for_worker_before_detach_and_release`.

## T82-N2

`machines/wsl.py:187` checks containers first. The systemd phase suppresses automatic SIGKILL with runtime overrides, polls up to 60 rounds and reports remaining units and states. It removes the overrides after a successful stop. A failed drain may leave them in /run until reboot. The outer guest command has a 600 second timeout. See `tests/test_wsl.py::test_drain_restart_always` and `tests/test_wsl_installs.py::test_guest_drain_failure_blocks_changes`.

## tied-holder-still-in-kill-on-close-job

`lifecycle.py:73` and `lifecycle.py:988` treat Charts spawns as holders before launch, including scan and derive. A supplied kill-on-close job or refused breakaway fails the launch. See `test_charts_cannot_supply_kill_on_close` and `tests/test_clean_shutdowns.py::test_a_data_holder_whose_starters_job_allows_no_breakaway_is_refused`.

## ledger-read-fails-closed-everywhere

`lifecycle.py:740` reports unreadable discovery data. Registration failures record a separate PID veto where possible. The final force check at `lifecycle.py:540` needs a readable ledger under the writer lock. See `test_bad_ledger_allows_open_and_resume_but_vetoes_force` and `test_repaired_ledger_protects_unrecorded_holder_but_not_reused_pid`.

## stopfailed-skips-undo-of-earlier-parts

`machines/containerhost.py:3672` undoes earlier swaps even on StopFailed. A replacement that itself refuses to stop stays in place with its predecessor set aside and reported. Rollback with backup restoration, expose, remove and restart recover only the confirmed stops at lines 3815, 4038, 4080 and 3010. Update backups precede the swaps. See `tests/test_service_containers.py::test_second_stop_failure_restores_only_clean_parts`.

## cx2-libs-21-over-correction

`mongo.py:252` also looks for a surviving host:mongo launch with a matching port, folder, PID and birth after its keeper is gone. The answering server must match the recorded executable, dbPath, PID and birth at shutdown. See `test_verified_orphan_and_transient_birth` and `test_shutdown_checks_port_ownership`.

## integrator-fetcher-forces-child

`lifecycle.py:540` vetoes force after a feed registers, including during grace. See `test_holder_registering_during_grace_is_left` and `test_repaired_ledger_protects_unrecorded_holder_but_not_reused_pid`. The direct Popen call in the integrator remains outside libs. Its removal and app regression test belong in T91.

## external-runtimes-still-force

`machines/containerhost.py:994` refuses undeclared runtimes before calling stop. Docker opts in at `machines/dockerruntime.py:155`. See `test_external_runtime_requires_clean_stop` and `test_restart_rechecks_silent_stop`. The declaration is a trust boundary for engine implementers.

## T82-N3

`machines/wsl.py:562` releases matching idle keepers when no callback is supplied. A caller with its own session inventory can supply drained. An unknown state or unrelated active session still prevents unregister, rename and other unsafe changes. Close attached shells and apps before retrying. See `tests/test_wsl.py::test_direct_drain_closes_idle_session_only`.

## T82-N4

`lifecycle.py:197` allows ordinary timed delivery workers to exit with the interpreter. Workers for known file holders and the node's supervised close remain non-daemon to protect pending writes. See `test_timed_delivery_workers_do_not_pin_exit`.

## T82-N5

`stop.py:167` excludes standalone database registration as grounds for targeting an arbitrary process. A Liminal command remains independently identifiable. See `test_database_registration_does_not_make_foreign_process_a_target` and `test_unknown_birth_allows_open_and_vetoes_force`.

## T82-N6

`lifecycle.py:658` validates rows and syncs replacement data before publication. Empty files and invalid records stay intact for diagnosis. See `test_bad_ledger_allows_open_and_resume_but_vetoes_force`.

## T82-N7

`lifecycle.py:692` and `proc.py:132` bound legacy marker and OS guard contention without stealing live locks. See `test_live_marker_times_out_without_stealing` and `test_unreadable_force_guard_reports_left`.

## T82-N8

`lifecycle.py:988` resumes after a reported registration failure. A suspended child that cannot be identified, tied due to an exception or resumed is discarded before any application code runs. See `test_unstarted_holder_cleanup` and `tests/test_clean_shutdowns.py::test_holder_is_registered_before_resume_and_discarded_on_resume_failure`.

## T82-N9

`live.py:611` shares a 30 second join budget across producers and reports late ones. After three failed writes, `live.py:656` syncs a pending-trades JSON file beside the store and raises with its location. Recovery is manual. If both destinations fail, the recorder keeps the only copy in memory and retries. See `test_late_producer_reported`, `test_failed_final_flush_keeps_recovery_copy` and `test_recorder_retains_only_copy_if_recovery_disk_full`.

## T82-N10

`mongo.py:252` and `mongo.py:385` retry missing birth information and refuse a changed identity. See `test_verified_orphan_and_transient_birth` and `test_keeper_rechecks_original_process`.

## T82-N11

`machines/containerhost.py:4246` runs parent cleanup even when page shutdown raises. The service hold survives a failed stop. See `test_parent_still_stops_after_page_failure` and `tests/test_service_containers.py::test_second_stop_failure_restores_only_clean_parts`.

## T82-C1

`live.py:601` retains admission backpressure including in-flight writes. See `test_recorder_budget_includes_pending_write`. The old Charts assertion for discarded trades must change.

## node-serve-unbounded-wait

`nodes.py:407` retries failed closes after the listener returns and reports pending work every five seconds. An active close is never duplicated. Permanent refusal or a hung holder can still keep claims and the node alive. See `test_secure_retries_failed_close_after_listener_returns`.

## holder-registration-over-broad

`lifecycle.py:1456` excludes in-memory SQLite and DuckDB stores. MongoDB clients at `mongo.py:82`, `mongo.py:98` and `mongo.py:394` own no server files. See `test_registered_before_driver` and `test_memory_uri_is_not_a_holder`.

## report-stale

`REPORT.md:1` identifies the T82 base. This report describes the release in `CHANGELOG.md:3`. The T125d report remains available via `git show 1a374d1:REPORT.md`. Checked by `test_report_metadata` in the handoff validation and `tests/test_imports.py::test_the_version_and_the_thread_setting`.

## T82-C2

`proc.py:161` returns False on lock errors. The stable guard file remains so competing writers lock the same inode. See `test_guard_unavailable_returns_false` and `test_stale_process_lock_has_one_winner`.

## T82-C3

`docker.py:26` checks client and engine versions. Older or unidentified versions use a TERM-only signal and a bounded wait. Both adapters still check state. See `test_legacy_docker_uses_only_term` and `test_docker_never_arms_a_force_timeout`.

## Caller changes

- Charts should explicitly pass holds_data=True for store writers. Update `test_a_backlog_kept_while_writes_fail_is_bounded_and_not_claimed` to exercise admission and retry without dropped trades or a coverage advance.
- Integrator T91 must remove the unconditional child.kill() in `fetcher.py:831`, declare feed writers before launch, respect the tree result and report survivors. A direct OS kill bypasses library checks.
- LXD must remove its force fallback. Kubernetes must avoid deletion with a grace period that eventually sends SIGKILL. External runtimes must implement graceful-only stop, report timeout, expose verifiable state and then declare graceful_stop=True. Until then the host refuses their stops.
- WSL callers with private keepers should supply drained or use the distribution drain helper. Hosts must handle refused Windows job breakaway and Docker removal failures.
- Repair an unreadable ledger only after checking active holders. If the processes directory itself cannot be written, even the fallback marker can fail. Both errors are logged. Do not assume registration survived a permissions outage.

## Undo check

At `machines/wsl.py:234` substitute `systemctl kill --kill-whom=main --signal=TERM "$@"` for the stop job. In the private copy `tests/test_wsl.py::test_drain_restart_always` then failed with `docker.service left (activating)` and passed again after restoration.

## Verification

With PYTHONPATH=src, the bundled Python 3.12 interpreter used existing development packages and forward-slash Windows paths. An uncommitted startup guard denied SQLite, DuckDB, MongoDB, network binds and connections, subprocess starts and os.kill. Existing tests that require these operations can fail. No live services were exercised.

The focused run covered the clean-stop contract, clean shutdowns, lifecycle, shutdown, service containers, Docker, WSL, WSL installs, imports and two WSL ownership tests in network_196. It finished with 524 passed, 1 skipped in 23.86s. Including the entire network_196 module in an earlier focused run also exposed three failures requiring SQLite.

The reviewed raw launch count in `tests/test_child_env.py:140` fell from five to three when the no-breakaway fallback was removed. All six child environment tests passed in 4.01s. The report metadata check validated all 24 finding headings, line references and named tests. Git diff --check passed.

Full `python -m pytest -q` summary under isolation (failed)

    355 failed, 4113 passed, 20 skipped, 1 warning, 274 errors in 483.00s (0:08:02)

The warning came from the traffic-watcher thread. The same isolation guard on an export of 141e229 with `python -m pytest -q --tb=no` gave

    354 failed, 4039 passed, 23 skipped, 274 errors in 463.41s (0:07:43)

All 628 base failure and error IDs recurred in the same categories. The sole additional failure was `tests/test_store_instances.py::test_the_real_postgres_plugin_opens_for_a_pick`. The base export skips that case without the adjacent plugin. Here the guard denies the stand-in's SQLite memory database at `tests/test_store_instances.py:34` before the plugin opens anything. Separate runs reproduced the skip and the refusal. The guard and raw logs are excluded from the patches. An unrestricted green suite and behavior on real engines remain unverified.

## T82c clean-stop review

This section supersedes the T82b behavior above. The release remains 1.123.0. Source paths start at `src/liminal_libs/`. Unqualified test names are in `tests/test_clean_stop_contract.py`.

### new-bugs-1

`lifecycle.Ledger.report_error` raises if it cannot write the holder veto. The driver is never called and a suspended child is discarded before it runs. A damaged ledger with a writable veto still permits both operations. Memory opens and discovery remain independent. See `test_double_failure_refuses_only_unprotected_holder` and `test_bad_ledger_allows_open_and_resume_but_vetoes_force`.

### new-bugs-2

Both timed delivery paths use a non-daemon `_CloseWorker`, including plugins that write without opening a libs database. See `test_timed_close_protects_writes_and_reports_survivors` with and without a registered database.

### findings-1-12-11-N4-exemption-never-applies-to-apps

Delivery reports late objects at the shared deadline and grace. On CPython the pre-join callback gives surviving workers one additional shared 2.5-second budget and logs their names. The same test holds two closes open across both reports.

**Exit rule confirmed for T82d.** Python waits indefinitely for possible writers after reporting their names. A blocked writer can prevent exit. The deadline controls reporting only.

### new-bugs-3

`machines/wsl.py` checks every target, including activation sockets, before submitting any stop. Refuse configured stop hooks, unapproved KillMode values, non-TERM signals or a missing no-KILL setting. This deliberately rejects even harmless custom hooks because libs cannot prove their behavior. See `tests/test_wsl_drain.py::test_unsafe_stop`.

### new-bugs-4

Install an EXIT trap before the first drop-in write. Failures identify the override that may remain until reboot. Clear the trap only after removal and reload. See `test_drain_reports_retained_overrides` in the drain tests.

### findings-1-12-1-drain-failed-state-not-accepted

Accept inactive and failed targets only after their stop job clears. The drain tests cover both terminal states and `test_failed_with_outstanding_job_is_not_done`.

### findings-1-12-1-test-matches-script-text

`tests/test_wsl_drain.py` interprets the script's shell subset in Python. Its fake manager tracks sockets, jobs, successive states, files and reloads. `test_drain_restart_always` requires the expected polls and removal of the overrides. A stuck activating unit exhausts the simulated 60 seconds. No shell or guest runs.

### new-bugs-9

Removed the source-based success decision from `FakeWsl`. In the separate script runner, the simulated Docker client and server select TERM-only or an indefinite daemon wait. `test_legacy_guest` varies each version independently. The runner exercises the actual control flow but cannot validate a real guest's shell or systemd version.

### findings-1-12-4-tied-holder-only-charts

A Windows kill-on-close tie now requires an explicit `holds_data=False` declaration. Known holders including integrator writers override it. Unclassified children get a non-killing job so a later open is safe. See `test_future_writers_never_tied` and the explicit nonwriter job tests.

### new-bugs-7

On denied breakaway, retry without that flag only when suspension is available. Check the child's actual job membership before assignment and resume. Silent breakaway can succeed. A launcher that really confines the child to an outside job still requires a launcher change, since libs cannot rule out an inherited kill-on-close limit. See `test_breakaway_retry_checks_suspended_membership`.

### findings-1-12-8-integrator-direct-kill-open

`lifecycle.end_child` requires a matching live launch and applies the locked tree veto. See `test_child_helper_obeys_late_holder_registration`. T82d now guards the returned handle. Removing the redundant call remains a T91 change.

### findings-1-12-10-N3-own-kept-session-gentoo

`Wsl.keep_running` records idle keepers and holds for direct terminate calls. Uninstall now uses one drain and checks again after failure. A confirmed natural exit permits removal. For ambiguous states require a matching installed name and a consistent running-only inventory that excludes it. A live guest still blocks deletion. See `tests/test_wsl.py` direct drain and unregister tests and `tests/test_wsl_installs.py::test_guest_drain_failure_blocks_changes`.

### findings-13-24-T82-N7-own-marker-never-recovers

Remember the exact completed token after a failed unlink across Ledger instances. Reclaim it under the OS lock. Other live writers retain their markers. See `test_exact_abandoned_marker_reclaimed_by_next_ledger` and `test_live_marker_times_out_without_stealing`.

### findings-13-24-T82-N10-birth-retry-and-rowless-orphan

Birth probes now wait 25 and 100 ms between attempts. MongoDB startup keeps independent launch evidence in `mongo-launch.json` under the data directory. Adoption still checks the owner, process birth, port and folder. Shutdown verifies executable and server identity. Without trustworthy evidence an existing server remains unowned. See `test_verified_orphan_and_transient_birth`, `test_shutdown_checks_port_ownership` and the rowless test below.

### new-bugs-6

Keep the exclusive `mongo-adoption.lock` claim through the shutdown attempt. A concurrent observer cannot adopt the same orphan. See `test_rowless_mongo_launch_has_only_one_adopter`.

### findings-13-24-T82-C3-legacy-kill-on-stopped-container

After a refused legacy TERM, inspect the current state. Only created, exited or dead confirms success. See `test_legacy_term_race_requires_confirmed_exit`.

### new-bugs-5

Stop, restart, rollback, recreate, remove and update undo leave dependents down after an unconfirmed stop. Update undo can restore names without restarting the old containers. See `tests/test_service_containers.py::test_second_stop_failure_leaves_dependents_down`.

### new-bugs-8

Replay the store's pending batches oldest first before starting producers. Delete each file only after its write succeeds. Claim no coverage across the gap. For a feed disabled since the previous session, restore raw ticks and log that bars could not be rebuilt without its feed metadata. See `test_pending_replay_keeps_failed_copy_and_skips_other_store` and `tests/test_cache_live_publications.py::test_pending_replay_restores_ticks_without_claiming_the_gap`.

### findings-13-24-T82-C1-charts-test-still-fails

Keep backpressure and all admitted trades. `test_refused_flush_preserves_admitted_trades_and_coverage` covers the 18-trade scenario and `test_recorder_budget_includes_pending_write` checks admission.

## Caller changes

- `app/tests/test_review_fixes.py:29-49` must replace the old Charts shedding assertion with admission blocking, retry and unchanged coverage. Libs cannot change the app's test or safely discard accepted trades.
- T91 should remove the redundant direct `child.kill()` at `store/src/liminal_integrator/fetcher.py:831` in `_kill` (825-835). Use the guarded helper and respect survivors. Declare writers explicitly at line 1006. T82d guards holder handles returned by spawn. Only the app can change its retry and survivor reporting.
- `incoming/plugin-platform-wsl-gentoo/src/plugin_platform_wsl_gentoo/__init__.py:390` can use `self._drain(name)` for distribution-level hold bookkeeping. The existing direct call now closes this Wsl object's own idle sessions. Libs cannot update the plugin's setup step.

## Undo checks

Each mutation below was run independently in the private copy and restored. Each produced the expected pytest failure.

1. In `lifecycle.py` replace the raise containing `cannot mark holder` with `return`. The double-failure test fails.
2. Set `_CloseWorker` to `daemon=True`. Both registered and unregistered variants fail.
3. In `machines/wsl.py` remove `$stop` from `$pre$stop$post`. The ExecStop case fails. Replacing the stop command with `systemctl kill --kill-whom=main --signal=TERM $targets` or reversing the empty-left break condition independently fails both restart cases.

## T82c verification and handoff

The shared worktree refused the Git index lock. Commits are on the same named branch in `target/private`, starting at c044551. No push. The patch series is in `target/T82c-handoff/`.

Used the bundled Python 3.12 with existing development packages and `src` first on PYTHONPATH. An uncommitted startup guard blocked actual Windows process creation and network access. SQLite worked. The autouse test environment now routes holder registrations into the test's own temporary folder because the default ledger pointed into an installed app outside the workspace. No engine or guest was started.

- Focused tests covering all changed modules finished with 633 passed, 1 skipped in 37.52 s. This included lifecycle, shutdown, child environment, service containers, both Docker suites, WSL, WSL installs, the script runner, imports, network_196, the environment guard and live cache tests.
- The recorder and fetch-cache suites together passed all 90 tests. A preliminary direct replay test had left a pull open. Running through recorder startup and finalization closed it.
- The five mutation checks above failed as expected. Git diff whitespace checks and the 19-heading comparison passed.
- Claude's T82b result was 4,663 passed, 17 skipped, 0 failed. T82c under isolation with `python -m pytest -q` finished with 4,640 passed, 20 skipped, 42 failed and 4 errors in 247.13 s. This is not a green full suite.
- Reran the affected cases against an export of `c044551` source with the same harness. All 42 failures and 4 errors matched by test ID and result category. Causes include blocked socket binds, name lookup and helper startup, plus discovery of the enclosing Git workspace and login configuration. The scope and codebase subset without the server test passed all 13 cases with temporary directories outside the checkout. The base comparison covered selected tests only. No unrestricted full run or live Windows job, WSL, Docker or MongoDB check was performed.

## T82d clean-stop review

The following decisions supersede the historical T82b and T82c entries above. Version stays 1.123.0. No dependencies changed.

### regressions-linux-double-failure-abandons-running-holder

When the ledger and veto writes both fail, spawn logs the error, records the running child in `_MINE` and returns its handle. The owner can request clean shutdown again while a holder survives. The last force check consults local identity even when the caller supplies an empty row list. A never-resumed Windows launch still fails closed. See `test_linux_double_failure_keeps_running_holder` and `test_double_failure_refuses_only_unprotected_holder`. During a double storage failure the owner has the only new record. An independent process cannot read that memory.

### regressions-drain-refusal-leaves-overrides

The drain checks all targets before the first write. Its EXIT cleanup removes the invocation's files and reloads on setup or verification failure. If stop returns an error, outstanding jobs can indicate partial submission. Retain and report protection while such jobs exist or their state cannot be read. With no jobs, clean up. See `test_unsafe_stop`, `test_unsubmitted_drain_cleans_up` and `test_partial_submission_keeps_protection_for_live_job`.

### regressions-killsignal-check-self-satisfied

The drain never sets KillSignal. Guest applies loaded settings in filename order, including numeric signal conversion, and honors shell error exits. A configured signal 9 fails before a write. A later socket override that restores SendSIGKILL fails after reload and survives cleanup itself. See `test_unsafe_stop[KillSignal-9]` and `test_later_override_blocks_stop_and_drain_removes_only_its_files`.

### new-bugs-drain-overrides-unit-stop-signal

Preserve custom graceful signals, mixed mode and ordinary hooks. Check signals and visible escalation instructions before and after reload. Require effective SendSIGKILL=no after reload. The hook check recognizes explicit force arguments in the command text. It cannot inspect the behavior of an opaque external program. See `test_graceful_hooks_and_custom_signal_survive_reload`.

### new-bugs-pending-replay-blocks-recorder-start

Validate each pending file before writing. Report and rename unreadable or malformed input beside the original with a unique .bad suffix. If rename fails, report it and leave the file intact. Continue to the next file. Close partial replay pulls as cut on a store failure. See `test_replay_failure_still_starts_stream` in `tests/test_cache_live_publications.py`.

### rest-2

A busy store leaves its pending file in place. Defer later files too so corrections stay ordered, then start the streams. Successful writes precede unlink. See the locked variant above and `test_pending_replay_keeps_failed_copy_and_skips_other_store`.

### new-bugs-pending-replay-whole-gap-read

For each symbol, rebuild only distinct affected minutes, including original timestamps returned by withdrawals. Both invalidation and tick reads use whole minute windows. Replay supplies no coverage across the outage. See `test_replay_windows_only_affected_minutes`.

### regressions-N4-exit-still-unbounded

Data safety takes precedence. The shared 2.5 seconds determines when CPython logs surviving close workers by name. Exit waits without a time limit for writers, even if a close blocks forever. See `test_timed_close_protects_writes_and_reports_survivors`.

### new-bugs-closeworker-exit-hang-nonholders

A registered process, a current database claim or an object declaring `holds_data` requires a non-daemon close. A nonholder with no such writer can detach. Plugins writing outside libs must declare that before delivery. If first registration happens during close, the exit hook joins earlier daemon workers too. A detached close cannot race past that decision to open its first database. See `test_exit_joins_initial_nonwriter_after_first_open` and `test_first_open_cannot_race_past_exit_join`.

### regressions-all-windows-spawns-refused-under-confining-job

Default helpers, including ordinary integrator helpers, retain the owner's shared kill-on-close job and request no breakaway. Callers must declare future writers before launch. Explicit holders and recognized writers always stay untied. See `test_confined_helper_stays_tied`.

### new-bugs-undeclared-spawns-untied-breakaway

Only untied launches request breakaway. A private non-killing job's creator handle closes on success and error. The OS keeps the job while members remain. Shared and caller-supplied handles remain with their owners. See `test_a_data_holder_is_never_in_a_kill_on_close_job_and_other_children_stay_tied` in `tests/test_clean_shutdowns.py`.

### rest-4

Treat mongod, audit and extras kinds, Charts and host:mongo owners, and integrator audit or sync commands (including --extras-only) as writers. Apply the same rule to older rows. If a launcher forbids breakaway, a suspended retry may proceed only when outside all jobs. Actual integrator writers still require a compatible launcher because inherited job termination can interrupt their writes. See `test_breakaway_retry_checks_suspended_membership` and `test_integrator_writer_handle_refuses_force`.

### rest-1

After successful launch, the holder's returned Popen refuses and logs direct kill and Windows terminate calls. Linux terminate remains available for TERM. This guards the fetcher's fallback in libs. The guard does not intercept arbitrary OS calls. See `test_integrator_writer_handle_refuses_force`.

### rest-3

T82d treated three-part tokens as abandoned under the OS lock. T82e corrects this assumption because main writes the same tokens without the guard.

### new-bugs-unregister-after-failed-drain-keeps-holds

Uninstall clears both hold maps after successful unregister, including when the drain failed and the guest then stopped on its own. See `test_uninstall_after_natural_exit_clears_service_holds`.

### Caller changes

In `store/src/liminal_integrator/fetcher.py:825-835`, T91 should remove the redundant force call at line 831 and report the shutdown result, including survivors. If a direct call remains, catch `lifecycle.HolderForceRefused`, report the child as left, and retain the handle until exit. As of T82f, `except OSError` guards no longer swallow this refusal. Do not record it as killed or call `_forget_child` on refusal. At line 1006 declare writers explicitly. Libs controls its returned holder handle, while the app owns which work it schedules and how it handles a survivor. A launcher confining the writer must allow safe breakaway before that writer can run. No application files were changed.

### Undo checks

All three mutations were exercised on a separate source copy. Each failed its named test.

1. In `lifecycle.spawn`, re-raise the marker OSError unconditionally, including for running children. This fails `test_linux_double_failure_keeps_running_holder`.
2. In `machines/wsl.py`, remove the first loop calling check_stop before override creation. The post-reload refusal is too late for `test_unsafe_stop[KillSignal-9]`, which detects the writes.
3. In `Recorder._recover_pending`, re-raise the decode error in place of quarantine and continue. This fails `test_replay_failure_still_starts_stream[invalid]`.

### T82d verification and handoff

The shared worktree refused index.lock. The private copy at `target/private` uses the same branch, `codex/T82d-clean-stop-final`, at the base on line one. The patch series is in `target/T82d-handoff/`. No push.

Used bundled Python 3.12 and existing development packages, with src first on PYTHONPATH. An uncommitted startup guard blocked process creation, connections, binds and name resolution. No live guest, Docker engine or Windows job was used. The host-start fake now returns a simulated process handle instead of None.

- Focused run in the original worktree covered the clean-stop contract, clean shutdowns, lifecycle, shutdown, WSL, WSL installs and drain, live cache, child environment, fetch cache, stop event scope and host tests. **345 passed, 2 skipped** in 22.32 seconds. Both skips require POSIX sockets.

| Full suite | Passed | Skipped | Failed | Errors |
| --- | ---: | ---: | ---: | ---: |
| Claude's T82c review | 4,696 | 17 | 0 | 0 |
| T82d isolated worktree, python -m pytest -q | 4,664 | 20 | 36 | 4 |

The isolated full run took 263.84 seconds. It was not green. Socket binds and name resolution were blocked. The results above use the original worktree with a fresh temporary directory outside the checkout. A preliminary private-copy run discovered fewer plugin cases. A preliminary worktree run also exposed the missing host fake handle, since corrected.

I reran 48 selected cases against an export of fed4a3e source with the same final guard and temporary directory setup. All 36 failures and 4 errors matched the final run by test ID and result category. The other eight passed. This comparison covers those cases only. An unrestricted full run remains for Claude.

The three undo checks failed as expected. A second set of nine changes reversed together produced 11 expected failing cases, including both helper owners and both integrator commands. All 15 finding headings and 25 test references were checked, and git diff --check passed.

## T82e clean-stop rules for 1.123.0

1. Ledger writers wait for live main-format markers. An empty or unidentifiable marker stays in place on timeout. Only the same process's exact abandoned token, a missing PID or a confirmed birth mismatch permits reclamation.
2. The WSL drain refuses any ExecStopPre, ExecStop or ExecStopPost before writing drop-ins and checks again after reload. It names the unit and suggests stopping it inside the guest first.
3. Only control-group passes the KillMode check. For inactive or failed units with no pending job, a reported ControlGroup must have readable, empty cgroup.procs. A populated or unreadable group keeps the unit in the poll and produces a left report on timeout. The fake models both a released group and an existing group with process IDs.
4. Holder kill and Windows terminate log and raise `lifecycle.SignalRefused`. T91 must keep surviving children tracked as described in the integrator note above. No app code changed.
5. The drain fake returns after the EXIT trap. A failing trap can no longer hide a script assertion. The SyntaxWarning check is compilation with `-W error::SyntaxWarning` on Python versions that emit it.

### Undo checks

1. In `lifecycle.py`, allow `re.fullmatch(r"\d+ (?:\d+|None) \d+-\d+", said or "")` as an additional reason to unlink in `Ledger._held`. This fails `tests/test_clean_stop_contract.py::test_live_main_marker_blocks_until_release`.
2. In `machines/wsl.py`, remove `$stop` from `$pre$stop$post`. This fails `tests/test_wsl_drain.py::test_any_stop_hook_refused_before_drop_ins[ExecStop]`.
3. In the same check remove `[ "$mode" != control-group ] ||`. This fails all four `test_only_control_group_before_drop_ins` cases. Separately, changing the group test from `-n` to `-z` fails both `test_terminal_unit_with_survivors_is_left` cases.

Verified these reversals in a separate source copy. Removing the SignalRefused raise also failed both integrator handle cases.

### Checks and handoff

| Full suite | Passed | Skipped | Failed | Warnings |
| --- | ---: | ---: | ---: | ---: |
| Claude's T82d run | 4,714 | 17 | 0 | 1 |
| T82e | 4,715 | 20 | 0 | 0 |

Ran `python -m pytest -q -W error::SyntaxWarning` in 231.42 seconds with bundled Python 3.12, src first on PYTHONPATH, existing development packages and a temporary startup guard blocking subprocess creation. System Python was inaccessible. No real WSL was used. Test discovery differed from Claude's environment. The drain file grew from 16 to 27 cases, while total cases across the two runs increased by four. The seven-case difference has not been attributed.

All 175 tests in the three edited test files passed. The combined undo run produced 12 expected failures, including the failed trap and unreadable cgroup cases. `git diff --check` passed.

The shared worktree index was read-only and the escalation request failed. Commits and patches use a private copy of `codex/T82e-clean-stop-rules` at the requested base under `target/private`. The original worktree retains the same edits. Apply the patches in `target/T82e-handoff/` once to a clean d9e3533 base.

## T82f clean-stop markers for 1.123.0

1. Under the ledger guard, an unreadable marker still blocks. A readable marker with no parseable PID and birth pair expires at a wall-clock age of two seconds. Parsed markers keep T82e's identity checks. Reclamation rechecks the observed text with `_unlink_if`.
2. Writes now flush, fsync and close before the body runs. A publication failure permits cleanup of an exact prefix of the token, including an empty file. A published token still requires an exact match.
3. Release tries the unlink up to five times with 20 ms between attempts. On exhaustion the ledger remembers its leftover and propagates the original body or publication error, or the cleanup error if the body succeeded.
4. Holder `kill()` and Windows `terminate()` raise `lifecycle.HolderForceRefused(RuntimeError)`. See the updated T91 integrator caller note above. Plugin signal checks retain `SignalRefused`.
5. The WSL drain uses the cgroup2 root or the hybrid unified mount. If neither exists when a group needs checking, it reports the unit as left immediately. The shell fake models both mounts and a v1-only guest.

### T82f undo checks

Each edit below is in `src/liminal_libs/lifecycle.py`. Tests are in `tests/test_clean_stop_contract.py`.

| Rule | Single change | Failing test |
| --- | --- | --- |
| 1 | Replace the mtime comparison in `_holder_gone` with `return False`. | `test_incomplete_marker_expires_by_mtime` |
| 2 | Replace `mark.startswith(partial)` with `mark == partial`. | `test_failed_marker_publication_removes_prefix[flush]` |
| 3 | Replace `if completed:` with `if True:` in release cleanup. | `test_marker_cleanup_retries_preserve_body_error[True]` |
| 4 | Change the base of `HolderForceRefused` to `OSError`. | `test_holder_refusal_escapes_oserror_guard` and both integrator handle cases |

In a separate source copy I applied all four reversals and changed the hybrid fallback in `machines/wsl.py` to use the root mount. The combined run produced 13 expected failures, including `test_hybrid_cgroup_mount` and `test_legacy_cgroup_layout_stops_polling` in `tests/test_wsl_drain.py`. The fsync failure and transient unlink cases still passed.

### T82f checks and handoff

| Full suite with SyntaxWarning as an error | Passed |
| --- | ---: |
| Claude's T82e run | 4,725 |
| T82f | 4,728 |

`python -m pytest -q -W error::SyntaxWarning` passed in 210.70 seconds with 20 skipped and no failures. The three focused files passed all 188 cases. T82f added 13 cases relative to the local T82e run of 4,715. The ten-pass difference between the two T82e environments remains unexplained.

System Python was unavailable. I used bundled Python with `src` first on PYTHONPATH and a temporary startup guard that loaded existing development packages and blocked subprocess creation. Tests used no real WSL. Running with temporary files inside the worktree initially caused seven failures. A fresh system temporary directory resolved all seven without code changes.

Git could not write the shared index and the approval request failed. The commits are on a private copy of `codex/T82f-clean-stop-markers` under `target/private`. The original worktree has the same edits, uncommitted. Apply the patches in `target/T82f-handoff/` once to a clean b96d5e5 base.
