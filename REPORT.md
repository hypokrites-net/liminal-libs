BASE=fe651f3cb4d4922014146927e7fd822659b50889

# T82 clean stops in liminal-libs 1.122.0

The supplied worktree and its origin/main were already at 1a374d1. T125d there also uses 1.122.0 and REPORT.md. These commits use the requested fe651f3 base in a private copy on codex/T82-clean-stop. Reconcile both release entries, the version pin and the reports before landing on a newer base. Nothing was pushed.

Source references below are relative to src/liminal_libs. The new regression file is tests/test_clean_stop_contract.py unless another file is named. The behavior changes below apply to importers in the platform, integrator, charts, login apps and plugins. No dependency was added.

## 1. Holders and mixed process groups (cx-core-a-08, cx2-libs-17)

At `lifecycle.py:490` and `stop.py:362`, direct PID stops of data holders are refused even with `--kill`. List mode stays read-only. Stop the owning service instead. During tree shutdown a surviving holder is reported as left after grace. The legacy force and named parameters cannot override this. TERM and KILL target individual verified processes. `OsKiller.end_job` at `lifecycle.py:373` refuses unverified jobs. A process that registers during grace is protected by the ledger lock at the final force decision. `end_trees` accepts an optional ledger for this check.

Tests include `test_mixed_group_never_forces_child` and `test_holder_registering_during_grace_is_left`. See also `test_clean_shutdowns.py` (`test_a_data_holder_named_by_pid_refuses_force`, `test_with_kill_what_holds_no_data_is_forced_and_a_data_holder_never_is`) and `test_shutdown.py` (`test_the_stop_command_never_forces_an_unverified_job`).

## 2. Registration before database work

At `lifecycle.py:723,748,918,1389`, registration preserves the launcher's metadata and protects the process for its lifetime. A first database open can now fail when the process cannot be identified or the ledger cannot be updated. Driver calls go through `open_database` in `baseline.py:392`, `hostbook.py:613`, `netbook.py:94`, `splitfeeds.py:56`, `machines/composite.py:117`, `machines/infrastore.py:296`, `storage/admin.py:98`, `storage/link.py:240,1159`, `storage/history.py:205,349` and `mongo.py:83`. Plugin nodes launch as holders (`nodes.py:344`). A known MongoDB owner is protected even if the caller omits the flag. On Windows, a suspended holder is registered before resume and a failed resume is reported with its PID and left suspended. Passing a kill-on-close job for a holder raises ValueError.

Tests include `test_registered_before_driver` for all three drivers and `test_holder_is_registered_before_resume_and_left_on_resume_failure` in `test_clean_shutdowns.py`.

## 3. Runtime stops (cx-platform-infra-19)

At `machines/containerhost.py:846,991,2997,3571`, `Runtime.stop` retains its signature. An implementation must request graceful shutdown and raise on timeout. A false return, live instance or unconfirmed post-stop state fails the operation. Failed stops block swaps, restarts and release of the hold, including during rollback. `DockerRuntime.stop` at `machines/dockerruntime.py:553` and `Docker.stop` at `docker.py:214` request TERM with an unlimited daemon wait and a bounded client wait. The daemon cannot escalate on expiry. `Docker.remove(force=True)` now stops gracefully before plain removal. Missing containers still return False from `Docker.stop`. External runtime implementations need the same contract.

Tests include `test_restart_rechecks_silent_stop`, `test_docker_never_arms_a_force_timeout`, `test_update_stop_timeout_blocks_swap_and_restart` in `test_service_containers.py` and `test_the_driver_runs_the_docker_command_on_this_machine_or_where_a_context_says` in `test_docker.py`.

## 4. Page services

At `machines/containerhost.py:4172`, the current part uses its `stop_s` or the matching part in the hosted specification. Older metadata defaults to 30 seconds. Page stop and `release_owned` now propagate `StopFailed` for unconfirmed stops and keep the service hold. See `test_page_grace_and_hold_on_timeout`.

## 5. Plugin claims (cx2-libs-18)

At `nodes.py:158`, `apps/app.py:538` and `sources/plugin.py:402`, the node joins its shutdown worker before releasing claims. A late worker continues under supervision. A failure keeps claims and allows another stop request. KILL runs the plugin stop hook and uses normal node teardown. Failed or late hooks no longer cause immediate detachment. Timed delivery now uses non-daemon workers. Generic delivery also calls `app_stopping` or close on KILL when there is no signal method. `App.signal_plugin` accepts an optional within keyword. A node can stay alive indefinitely if closure cannot be confirmed.

See `test_node_waits_for_worker_before_detach_and_release` and `test_kill_secures_plugins_and_ends_nonholder_trees` in `test_lifecycle.py`.

## 6. WSL (cx2-libs-19)

At `machines/wsl.py:187,521,974`, `Wsl.terminate` now asks guest containers and systemd services to close, syncs and waits for a confirmed natural stop. It accepts a drained callback for releasing idle sessions after guest success. It never issues distribution-wide termination. A failed drain blocks stop, rename, configuration and unregister. Without systemd the guest must become idle on its own. External sessions or a restarting service can keep the distribution running and require intervention.

See `test_guest_drain_failure_blocks_changes` in `test_wsl_installs.py` for all four operations and `test_stopping_a_held_distribution_is_asked_twice` in `test_network_196.py`.

## 7. Recorder (cx2-libs-20)

At `live.py:600,610`, admission waits at the existing estimated byte budget, including the batch in flight. Shutdown refuses new admission, closes receives, joins producers, then flushes. Failed final writes mark open pulls cut. The recorder retains accepted trades in memory and retries with its store open. A permanent storage failure can keep shutdown pending indefinitely. This protects orderly shutdown and does not provide crash recovery for unflushed RAM.

See `test_recorder_joins_and_retries_final_write` and `test_recorder_budget_includes_pending_write`.

## 8. MongoDB keeper (cx2-libs-21)

At `mongo.py:253,361`, a ping alone confers no ownership. The keeper observes an existing server without adopting it. The keeper's default shutdown requires the original launch record and verifies the responding PID, executable, database directory and process start time. A missing or changed identity leaves the server running. Explicit administrative stop APIs remain available.

See `test_keeper_rechecks_original_process`, `test_shutdown_checks_port_ownership` and `test_an_orphan_server_is_never_adopted` in `test_shutdown.py` for the last case.

## 9. Writer exclusion (cx2-libs-22)

At `proc.py:132` and `lifecycle.py:661,687`, the OS holds an exclusive lock on a persistent .guard file through stale recovery and update. The file remains after unlock. A live owner never expires by age. Lock errors and invalid ledger contents propagate. `Ledger.forget` accepts a start time to avoid deleting a replacement's row.

See `test_lock_error_preserves_rows`, `test_stale_process_lock_has_one_winner`, `test_stale_cleanup_does_not_erase_reused_pid` and `test_a_lock_file_is_taken_only_from_a_holder_gone_and_a_hold_removes_only_its_own` in `test_lifecycle.py` for the long wait.

## Undo check

In a disposable checkout I changed `group=False` to `group=True` on the KILL send at `lifecycle.py:537`. Both TERM escalation and explicit KILL cases of `test_mixed_group_never_forces_child` failed. The committed code passes both.

## Verification

The Windows run used Python 3.12.14, pytest 9.2.0 and forward-slash drive paths. The default Python installation was inaccessible, so the bundled interpreter loaded pytest from the installed development packages. CI in .github/workflows/ci.yml defines pytest only, with no linter step. Git diff --check passed. No external process, database, guest or server was required for the new tests.

Focused result for lifecycle, shutdown, clean shutdowns, clean stop contract, Docker, WSL, WSL installs, service containers, imports and network 196 was 472 passed, 3 skipped, 3 deselected in 19.19s. The three deselections require SQLite and were included in the whole-suite run. The skips were two plugin availability cases and one Windows FIFO case.

The whole suite ran with `PYTHONPATH=src` and `python -m pytest -q`. A temporary, uncommitted startup guard blocked SQLite, DuckDB and MongoDB opens, socket binds and connections, subprocess launches and `os.kill`. Without it several existing tests would violate the required isolation. No real engine behavior was exercised.

Whole-suite summary (exit 1)

    354 failed, 4019 passed, 23 skipped, 274 errors in 490.16s (0:08:10)

The suite is red under the isolation rules. Examples include denied SQLite opens, blocked socket binds, checkout-layout assumptions and a watcher left active during teardown. I checked the affected modules against an export of fe651f3 with the same guard. All 354 failed test IDs and 197 of the 274 error IDs also failed or errored in the same category on that base. The other 77 errors were watcher teardown checks in the world-view modules. The three world-view modules alone produced 81 passes and one failure on each revision. Running the affected earlier modules before five world tests reproduced the watcher leak on the base. The baseline comparison covered affected modules only.

No changes were made to other repositories or external runtimes. Live platform behavior and a green unrestricted suite remain unverified.
