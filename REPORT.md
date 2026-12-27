BASE=4632c21aa2a9657825967f5abd28a14513443c61

# T2774 · World Wide Web latency

## What the stand-ins reproduced

The first 11 regression cases failed on the base. Opening an adapter held both the watcher and the view locks.
Opening the GeoIP file held the view lock. The World Wide Web plugin's status calls `view.describe()` twice,
so either open could hold it up. The API card also called `HostsVia.describe()` through Netstat and read the
layers database again. The common status paths now use already published facts.

A 60 s firewall call, a 30 s capture open, a slow file, a hosts query, a route read and a layers read each
delayed the original page by their full simulated time. The socket reading includes the firewall's database
flush. It preceded the capture. Port queries queued behind one another. DNS already ran independently.
A missing DNS answer now gets a message after one poll. A poll can spend at most 1.5 s waiting across all
parts. Each source has a smaller limit and keeps one outstanding read, with up to ten independent port reads.
A blocked system call can outlive a poll. The next poll can collect its result without queuing another call.

The Windows plugin's `rules_covering` used its cached snapshot with no wait. Its separate status could join
the PowerShell reader for 8 s and then another 32 s through `list_rules`. A fake reader recorded both joins
with a stale snapshot, and only the first without a snapshot. The exact cause of the observed 179 s is
unknown. No live platform, network, capture or PowerShell firewall query was used to diagnose it.

## Checks

- `python -m pytest -q tests -k "world or netstat or hostsvia or firewall"` exited 1 before and after.
  The base had 229 passes and the final run had 247. Both had only the known `KeyError: '81.2.69.142'`
  at `tests/test_netstat.py:1119`.
- `python -m pytest -q tests/test_world_latency.py tests/test_traffic_book.py tests/test_worldweb.py`
  exited 0 with 55 passes.
- Ruff 0.17.7 lint and format checks exited 0 for the new tests. Both exited 1 across all touched Python
  files. The same six existing modules need formatting, and lint reported 43 findings compared with 47
  on the base, with no new findings by module, rule and message. Ruff E4, E7, E9 and F checks exited 0.
- `git diff --check` and both `git apply --check` runs on temporary copies exited 0.
  No dependencies or version changes. No build or deployment.

## Companion patches for review only

Neither plugin repository was edited. I exercised the affected Python methods in memory with stand-ins.
The Windows patch eliminated both joins. The dated call distinguishes a missing snapshot from zero rules
and gives the actual reading time. With older plugins the tab can date only its own rule query.

### plugin-platform-firewall-windows

```diff
--- a/src/plugin_platform_firewall_windows/__init__.py
+++ b/src/plugin_platform_firewall_windows/__init__.py
@@ -576,3 +576,3 @@

-    def rules_covering(self, port, proto="tcp") -> list[dict]:
+    def rules_covering(self, port, proto="tcp", dated=False) -> list[dict] | dict:
         """The rules covering a port, for the World Wide Web tab's port picked (a read another plugin asks).
@@ -589,4 +589,9 @@
             raise ValueError(f"not for this machine: {here}")
-        with self._rt.lock:
-            snap = self._rt.snap
+        if dated:
+            snap = self.snapshot()
+            if snap is None:
+                return {"at": None, "rules": None}
+        else:
+            with self._rt.lock:
+                snap = self._rt.snap
         number = "6" if proto == "tcp" else "17"
@@ -596,5 +601,6 @@
         why = {0: f"port {port}/{proto}", 1: f"a range holding {port}", 2: "every port"}
-        return [{"name": r.id, "label": r.name, "direction": r.direction, "action": r.action, "enabled": r.enabled,
+        rows = [{"name": r.id, "label": r.name, "direction": r.direction, "action": r.action, "enabled": r.enabled,
                  "owned": r.owned, "group": r.group, "why": why[r.cover_rank(port)], "program": r.program,
                  "service": r.service} for r in found[:200]]
+        return {"at": snap.at, "rules": rows} if dated else rows

@@ -678,3 +684,6 @@
     def list_rules(self, owned_only: bool = True) -> list[Rule]:
-        snap = self._snap()
+        return self._listed(self._snap(), owned_only)
+
+    @staticmethod
+    def _listed(snap, owned_only=True):
         out = []
@@ -959,3 +968,3 @@
                     "why": "not present: Windows Defender Firewall is Windows'"}
-        snap = self.snapshot(wait=FIRST_WAIT_S)
+        snap = self.snapshot()
         if snap is None:
@@ -978,3 +987,3 @@
             wanted = []
-        have = {r.name for r in self.list_rules()}
+        have = {r.name for r in self._listed(snap)}
         missing = [w.name for w in wanted if w.name not in have]
@@ -1001,3 +1010,3 @@
             "readAt": f"{when(snap.at)} in {snap.took:.1f} s",
-            "tables": [self._networks_table(snap), self._profiles_table(snap), self._rules_table()],
+            "tables": [self._networks_table(snap), self._profiles_table(snap), self._rules_table(snap)],
             "forms": self._forms(snap),
@@ -1047,3 +1056,3 @@

-    def _rules_table(self) -> dict:
+    def _rules_table(self, snap=None) -> dict:
         """The rules shown, in their groups (0.3.0): System, Application, Other and the user's labels; in System and
@@ -1052,3 +1061,3 @@
         turned on, marked for the page to show it dimmed."""
-        snap = self._rt.snap
+        snap = snap if snap is not None else self._rt.snap
         q, found = self.rules_shown(snap)
```

### plugin-platform-worldwideweb

Status also repeats discovery and the reader availability check. A spy recorded these calls during a page
read and none after this patch. Whether those calls contributed to the measured wait is unknown.

```diff
--- a/src/plugin_platform_worldwideweb/__init__.py
+++ b/src/plugin_platform_worldwideweb/__init__.py
@@ -97,3 +97,5 @@
         serving = self.firewall()
-        named = self._named()
+        view = self.world_view(make=False)
+        busy = bool(getattr(view, "_asking", None) or getattr(view, "_pending", None))
+        named = (self.__dict__.get("_firewall_named") or (None, ""))[1] if busy else self._named()
         facts = [[SERVING, serving or "none yet: chosen at the tab's first ask among those attached"]]
@@ -101,5 +103,7 @@
             facts.append(["Named by LIMINAL_WWW_FIREWALL", named])
-        offered = self.firewalls()
-        facts.append(["Firewalls attached that can serve it", ", ".join(offered) or "none"])
-        view = self.world_view(make=False)
+        if busy:
+            offered = self.__dict__.get("_offered", {})
+            facts.append(["Firewalls last seen", ", ".join(offered) or "not known yet"])
+        else:
+            facts.append(["Firewalls attached that can serve it", ", ".join(self.firewalls()) or "none"])
         capture = self._capture_words(view) if isinstance(view, WorldView) else "not started: the tab is not shown yet"
@@ -154,2 +158,4 @@
             return str(geoip.get("file") or "") + (f", {built}" if built else "") + ": looked up on this machine"
+        if getattr(view, "_asking", None) or getattr(view, "_pending", None):
+            return "no file reported yet"
         readable, why = geo.available()
```
