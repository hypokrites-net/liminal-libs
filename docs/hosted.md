# Serving clients with the D61 guards

These guards ship before hosted sessions. Keep public access off until Login
and Platform enforce them on every route and the host provides isolation.

## Startup

Call `deployment.start_serving(address=bind_ip, scope_kind=scope.kind, log=log)`
before constructing the app, opening stores, loading plugins or starting
background work. Pass the actual bind address and Login scope, including for a
login held by another app. The app frame and `web.Server` check again before
binding. Root is refused even for a loopback server. Native applications skip
server startup entirely and keep the launching account's permissions.

The process reads `LIMINAL_DEPLOYMENT` once. The user's rule (D61,
2026-12-12, "opt-in + inferred", as Xiu's Rust side reads it):

* Unset or exactly `desktop`: desktop, unless something infers hosted.
* Any other value, empty, `hosted`, a different case or spacing: hosted.
* Inferred hosted: a listener on anything but a numeric loopback address
  (hostnames and wildcard binds fail closed), a Login scope that is not local,
  or an outside front's forwarding headers on any request (below).

Set `LIMINAL_DEPLOYMENT=hosted` for every service that serves other people.
Tunnels and remote shells (Tailscale, SSH) are not hosting evidence by
themselves: never expose a desktop listener through one.

`Forwarded`, any `X-Forwarded-*`, `Via`, `X-Real-IP` or `CF-Connecting-IP`,
even empty, switches the process to hosted until restart. The switch precedes
any cached peer check. An untrusted sender can cause this loss of availability.
Liminal's own mark, `X-Liminal-Front`, which `apps.binding.forward` sets on
every linked-app request, does not switch the mode: the receiver serves it, but
`this_account` and `from_this_machine` are false for it, because the socket
names the forwarding app, never the browser's account. A hosted receiver needs
a separate authenticated ingress.

Read `deployment.mode()` or `deployment.hosted()` at each decision. Pages receive
`deployment` in `/api/app` and `/api/ui`. The theme exposes it as
`document.documentElement.dataset.deployment` and labels hosted tabs.

## Plugin and route contract

Declare tuples of hook names in `ROOT_HOOKS`, `ENGINE_HOOKS`,
`SPAWNS_USER_PROGRAM_HOOKS` and `FETCHES_URL_HOOKS`. They accumulate across
bases. Use `("*",)` when every hook needs that capability. Require admin on
reads, jobs, RPC and direct calls as well as writes. Keep existing audience
checks and confirmations inside the authorization block.

```python
with self.authorize_hook(handler, plugin, hook):
    with asking.asking(asking.PAGE):
        return self.ask(plugin.name, hook, *args)
```

For routes without a plugin call, require
`self.present(handler, flags=(asking.SPAWNS_USER_PROGRAM,)) is True` before
starting work. Only Login's verified admin session can authorize a flagged
action. The page marker and a bearer token cannot do this. Hosted servers
currently grant no root, engine or user program access, even to admins.

Bind a `machines.terminal.WorkRegistry` to each app. Obtain a request view with
`registry.for_user(user_id, is_admin=verified)` while Login still holds a live
session. A verified admin must explicitly name another `owner` to access that
user's work. Only trusted server code calls `registry.sign_out(user_id)` or
`registry.shutdown()`. Use a fresh output per operation and keep it out of
shared logs. Cancellation is cooperative and terminal close is graceful.

Use `Plugin.held_login()` inside the authenticated `as_user` scope. Hosted
settings use only that user's vault. Call `deployment.check_setting(field, value)`
at both validation and use for programs, paths, contexts, SQL, SSH targets and
URL settings that would act as the service. This raises `PermissionError` in
hosted mode even for empty defaults. Pass a fixed field label.

For a permitted public fetch use `egress.safe_fetch(url, timeout=...)`.
It returns a requests response, pins the numeric destination and retains the
original TLS name. Reject redirects or explicitly reauthorize each new URL and
fetch it separately without forwarding credentials. Close streamed responses.
`egress.check_url(url)` is for inspection only. Passing the original URL to a
different client after checking it would resolve the name again.

## AI plugins in 1.122.0

Authorize reads and services too. `SPAWNS_USER_PROGRAM` covers host inspection
and preparation of a launch. An AI plugin's `status` can look for programs, inspect
folders or check running processes. `refresh` can run a version probe. A harness's
`command` can write configuration files while preparing the lines it returns.
Each requires a desktop admin. Hosted calls refuse even a blank folder that
would select the last project. `present` checks the library version only.

For a model list, authorize `ask_models` and keep the authorization active
through the call to `models_of`. Both require `FETCHES_URL`. A hosted admin
can query a public remote instance already in their vault. Enter
`authorization.as_user(login)` for the request so the instance, key, model
filters and masking values belong to that request. Local and found instances
are desktop-only. Hosted `Endpoint` calls use `egress.safe_fetch` at send time
and refuse custom transports. Keep the same protections for `try_it`.

The Models tab also probes the GPU. The tab, `serving`, logs and instance
management need a desktop admin, including forms that accept both remote
and local instances. A subclass can inspect a models folder before calling
the base method. Preserve the existing page and log audience checks.

Assistant `settings` validates supplied values and `build` constructs a client.
Only `scan` contacts the vendor. The standard HTTP scan requires an admin.
The base conservatively treats overrides of `Assistant.connect`, `models`
or `answer` as desktop-only scans. Cursor and Copilot start SDK programs
there. Guard any direct SDK use, evaluation routes and extra plugin hooks
separately. Constructing an assistant grants no permission to run it.
