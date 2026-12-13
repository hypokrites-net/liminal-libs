BASE=141e229ef1bffbb44f194436405ad3c693985008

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
