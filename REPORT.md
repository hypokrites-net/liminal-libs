BASE=fe651f3cb4d4922014146927e7fd822659b50889

# T125d · D61 AI hook permissions · liminal-libs 1.122.0

## Reading

I read planning/AGENTS.md first, D61 and the user's answers in
planning/liminal-project-plan.md, the AI and egress sections of the hosted
isolation design and critique, docs/hosted.md and the T125b handoff at the base.
I followed the library code below, Platform's list-argument dispatch and the
concrete Python implementations in the sibling plugin repositories. The
offline census imported the 16 classes below with this checkout first,
blocked process starts and network access and read internal.hook_flags on
every HOOKS name. No sibling repository was edited.

## Requirements by plugin

Each flag requires a verified Login admin. **P** means SPAWNS_USER_PROGRAM
and currently requires desktop. It covers host probes and preparation as
well as starts. **F** means FETCHES_URL. A hook in both columns needs both.
The audience rules still apply. This table lists effective flags, including
inherited ones. The contract can name hooks absent from a concrete interface.

| Plugins | P | F |
| --- | --- | --- |
| aider, codex-cli, opencode, goose, pi, continue | setup, run, status, refresh, install, uninstall, use, open, command | install, ask_models |
| cursor, copilot | scan | scan |
| claude, codex, grok | none | scan |
| llamacpp, ollama, vllm, lmdeploy | setup, run, status, refresh, install, uninstall, add_instance, change_instance, remove_instance, set_key, forget_key, share, start, stop, boot, log_of, models, serving | install, add_instance, change_instance, models, models_of, try_it |
| mcp (also inherits AiPlugin) | setup, run, status, refresh, rpc, add_command, change_server, remove_server, set_secret, forget_secret, look_tools, approve_tools, start_server, stop_server, install_server, uninstall_server | add_address, look_tools, start_server, install_server |

## Per-hook decisions and call paths

Paths in the library are relative to src/liminal_libs. Plugin references
use the package under the corresponding plugin-platform-*/src directory.

### Shared reads and harnesses

* `Plugin.ask` checks the offered interface and `asking.check_closed`.
  `App.ask` also checks the audience. `App.authorize_hook` establishes admin
  proof only for a flagged request. An outer hook that calls a protected
  service needs a flag too. Both `Harness` asks use `AiPlugin._ask_app` to
  pass a list to Platform and separate arguments to the library's App.
* `AiPlugin.present → too_old → version_tuple` compares the library's version
  with LIBS_FLOOR. No host inspection. `MachinePlugin.instances` returns
  the empty tuple. This is the Docker contract, distinct from a model
  server's kept instances. `Plugin.scan` and `Plugin.settings` are
  NotImplementedError stubs here. The contract omits all three from
  the AI machine interfaces. No scan program, folder argument or URL
  exists on these paths. Leave those names and present unflagged.
* `Harness.refresh → _forget_servers → AiPlugin.refresh → installed →
  _keep_version → read_version`. The five plain harnesses inherit the
  empty version reader. They inspect app/CURRENT and files. Aider checks
  the virtual environment, Codex CLI its binary, OpenCode the binary and
  rg, Goose its executable and Pi Node, rg and package metadata. The
  shared hook really can execute a discovered program. llama.cpp's
  release.py:450–465 calls short with version or --version and
  --list-devices. Ollama's release.py:240–256,269–274 calls stream with
  -v. P on AiPlugin. Check the installation folder including the implicit
  default before discovery or the version reader's error handling.
* `Harness.status → AiPlugin.base_status` inspects the install, mounts,
  downloads and running windows. `running` polls tracked children and
  can end expired MCP launch tokens. `_served` asks other plugins for
  `serving`. `_terminal` searches PATH and follows the terminal link
  on Linux. Windows checks the interactive desktop. Aider's main_more
  (618–620) and Goose's (747–751) inspect the saved project for steering
  files or plugins and skills. P on status. The existing `_steady`
  wrapper returns an unavailable page before subclass code or the
  fallback can probe the host during a direct hosted draw.
* `command → _ready → installed, _kept, _folder, serving_of → _prepared
  → _launch → launch → _shown`. The path passes through mounts.foreign
  and isdir. Command returns start lines and host paths with placeholders,
  issues no MCP token and starts no window. Launch preparation itself
  can write configuration. Aider calls _write_config (535), Codex CLI
  write_config (570), OpenCode _write on opencode.json (488), Goose
  write_provider (654) and Pi write_files and place_tools (547–548).
  Aider and Goose delegate their command overrides to the base. This
  warrants desktop admin access. Check the folder before any inspection,
  including None or blank, and recheck the effective path after reading
  the login in case the process has switched to hosted.

### Model servers

* `Harness.ask_models → split_server → app.ask → ModelServer.models_of
  → instance → asked(fresh=True) → look(endpoint(instance), instance)`.
  F on both entry and service so authorization survives the handoff.
  The harness passes an instance name. Only the model plugin builds
  the address and reads its key. Reject local and found instances before
  _live can read a pidfile or a subclass can inspect a local server.
  `try_it → endpoint.chat` has the same restriction.
* The base look uses GET /v1/models. The four server.py implementations
  use the same Endpoint. llama.cpp checks /health and /props then /models
  or /v1/models. Ollama reads /api/version, /api/tags, /api/ps and
  optionally /api/status and POST /api/show. vLLM uses /version,
  /v1/models and /health. LMDeploy uses /v1/models and /health. Its local
  path can inspect logs and stop a fallback process.
* `Endpoint._send → requests_transport → egress.safe_fetch` in hosted
  mode keeps the watchdog active and streams raw bounded reads. The
  existing public adapter checks all DNS answers at connect, dials by
  number and keeps the HTTP and TLS host. No redirect is followed.
  A custom transport is refused hosted, including on a client made
  before a front appeared. Desktop keeps its transport and loopback.
* Hosted `AiPlugin._login → held_login → lent_login` uses the current
  request vault for instance definitions and keys. An instance name
  alone cannot identify its owner. `authorization.as_user` scopes model
  readings and the plugin's masking list to the request and thread.
  The same request can still call `seen` after super().models_of as
  Ollama's cloud_ids and llama.cpp's _servable do to filter results.
  The desktop caches stay separate.
* `status → _reading → _table, _live, _boot_states` inspects processes
  and pidfiles and can schedule autostart.read. `serving → _row →
  _reading(boot=False)` skips the boot command but still reads sockets
  and processes. LMDeploy can call stop_fallbacks before super().serving.
  Both hooks need P. `models → _models_page → asked` can fetch on a
  cache miss and `_gpus → gpu.kept → read` can run nvidia-smi. Both P
  and F apply. `choose` selects an existing name for the page in memory
  and contacts no server. It keeps its ordinary audience.
* Add and change select the address, ask other servers' protected
  inventories and may test the local port via conflict(ask=True).
  Ollama can check a models folder before calling the base. Require both
  flags and reject local choices at the base. Remove and stop can end a
  child or remove a boot task. Share and the key changes check running
  children and pidfiles via _runs. log_of reads host files. P applies to
  these hooks and LOG_HOOKS still applies to log_of. These mixed forms
  are desktop-only even when managing a remote definition. Hosted admins
  can ask public remote instances already present in their own vault.

### Assistants

* `AssistantPlugin.settings → plan_of, model_of, allows, _int_cap,
  KeyVar.value` validates supplied values against tables and constructs
  AssistantSettings. `build → Settings.plugin` or the settings fallback
  constructs an Assistant, lazy MachineLedger objects, RateLimiter and
  HTTP client. Cursor and Copilot construct SdkRuntime and derive its
  home with Path arithmetic. There is no editor command, executable
  search, directory creation, send or process launch in either hook.
  Neither needs a flag. The returned client conveys no admin proof.
* `scan → connect(light=False)` is F. The standard path calls models
  and optionally answer through AssistantClient, HttpClient._request
  and egress.fetch. Claude, Codex and Grok keep this path. Cursor's
  connect opens SdkRuntime, discovers a bridge, creates its workspace
  and state, launches the bridge and connects the SDK. Copilot opens
  SdkRuntime, creates its home and event loop and starts the SDK's CLI
  via Connection.start. Both query the vendor. Add P for assistants
  replacing connect, models or answer and check the actual client at
  scan time, including run_scan after a deployment switch. This treats
  custom HTTP implementations conservatively too.

## Changes

* `f16ecb7` updates the AI bases, assistant scan classification, request
  scope, Endpoint and regression tests. Existing audience, version-floor,
  port-conflict and command tests now supply verified desktop admin proof
  where needed. The concurrent inventory test hands proof to each worker.
* `d1186e6` sets 1.122.0 in pyproject.toml and the package, checks the
  release metadata, and updates CHANGELOG.md and docs/hosted.md.
  No dependency changes.
* `ceb099c` keeps the logbook registration path compatible with a
  standalone run state. The logbook regression test passes without
  changing its stand-in.

## Undo table

Running the new test module and the release assertion against untouched
1.121.1 gave 16 expected failures and 5 passes. The unchanged cases cover
contract stubs, the HTTP-only assistant and desktop preparation. I also
ran three groups of in-memory reversions against the 20 new cases.
Restoring the old transport and dropping selected consumer checks caused
10 failures. Removing the outer fetch and SDK flags plus selected cache
and folder checks caused 11. Reverting status, tab, filter and argument
handling caused 5. Dropping only same-request model storage caused 1.
Names below are test substrings in tests/test_ai_hook_guards.py unless noted.

| Undo | Test that catches it |
| --- | --- |
| Drop a required flag, weaken inheritance or gate a pure read | inherited_requirements_and_admin_proof, contract_stubs_and_present |
| Let a hosted status, refresh or command inspect the host | hosted_direct_reads_stop_before_discovery_and_launch |
| Omit the second check of the saved path | front_during_login_read_refuses_the_kept_folder |
| Break desktop admin preparation, version execution or nested dispatch | desktop_admin_prepares_lines, desktop_admin_asks_loopback, test_who_asks_ai.py and test_harness.py |
| Let a custom scan start hosted or restrict ordinary HTTP clients | settings_and_build_are_lazy, custom_steps_of_the_standard_scan |
| Probe local servers, inventory or GPUs before refusal | hosted_refuses_local_servers_before_any_probe |
| Use a shared login or model cache, lose the pin, deadline, Host or close | hosted_model_lookup_uses_request_vault_and_one_pinned_fetch |
| Retain masking values across user scopes, contexts or threads | hosted_masking_is_scoped_to_one_request_and_thread |
| Accept mixed DNS answers or use a custom transport after a front | model_endpoint_rechecks_mode, test_egress.py |
| Require a complete plugin to register a masking value | test_logbook_review.py, the_secrets_a_service_or_a_run_is_given_are_registered |
| Break concurrent admin conflict checks | test_modelserver.py, two_servers_asking_each_other_from_two_threads_end |
| Revert the package version, project version or release entry | test_imports.py, the_version_and_the_thread_setting |

## Per-plugin follow-ups

* Platform routes must authorize the actual hook around dispatch and supply
  the request vault. Direct callers outside the hook dispatcher still own
  their authorization. Public hosting still requires the wider D61 isolation work.
* Continue has separate extension_install, extension_remove and editor_config
  hooks. Verify their editor, folder and download checks in that plugin.
* Cursor and Copilot also open their runtimes from models and answer outside
  these hooks. Guard SDK open and evaluation routes there, including clients
  created before the mode changed.
* Review the model plugins' additional find, clear_found, pull and delete_model hooks,
  llama.cpp and Ollama load, unload and details, and llama.cpp build.
  Plugin-owned caches and direct host operations need their own checks.
  The five plain harnesses need no per-plugin changes for the hooks here.

## Checks and handoff

* `python -m pytest -q` passed with **4,593 passed, 19 skipped** in
  239.95 seconds. The skip report includes two Python 3.14+ cases for
  tar.zst and deferred annotations. No skips added.
* Windows Python 3.12.14 imported this checkout's src first, with its
  runtime packages, the app venv's site-packages and Integrator sources
  available. The app's Python 3.15 launcher was inaccessible in the
  sandbox and the approval request failed. Each run used a fresh
  temporary directory.
* 496 focused tests passed. After the logbook compatibility change the
  20 new cases and the logbook regression passed together. The new
  tests use no_outside, with fake runners, SDK, login, DNS and sockets.
  No new live calls or process starts were added.
* Offline checks with the concrete classes passed. Simulated safe_fetch
  replies exercised all four models_of implementations, including
  Ollama's cloud-only and llama.cpp's incomplete-model filters.
  Cursor and Copilot settings and build succeeded with empty credentials
  and both hosted run_scan calls refused before SDK use.
* `git diff --check` and the planning secret scan passed.
* The shared worktree refused Git's index.lock and the approval request
  failed. Commits use the authorized private copy at target/T125d-private
  on codex/T125d-libs-harness-flags. The original worktree retains the
  same edits. target/T125d-handoff holds the format-patches from BASE
  and a copy of this report. Nothing was pushed.
